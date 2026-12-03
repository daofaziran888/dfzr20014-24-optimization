"""催单提醒领域服务：货主对超时未完成的运单发出催办，关联被催运单并累计催办次数。

到站同步规则：
- 催办次数按「轮」累计：同一运单每新登记一条未撤回催办 +1；失败重投追溯原催办编号，
  不新开记录、不重复计数；
- 「发出催办」时把提醒投递到调度投递队列（可失败重投），并自动生成到站催办回执，
  接收方为该票运单的实际承运人；
- 运单已确认到站后，禁止再按「在途延迟」开新一轮催办（登记和发出两个环节都拦截），
  历史已送达提醒仍保留可复核；
- 到站事实确认后，本票仍在途延迟的待办标记「可收尾」，其他运单不受影响。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.waybill import WaybillService
from app.store import store


class UrgeService(BaseModuleService):
    MODULE = "urge"
    ENTITY = "催办记录"
    OPERATION_TERM = "发出催办"
    ACTION_HOLD = None
    LIST_FIELDS = ["被催运单", "催办原因", "催办次数", "处置结果", "接收方", "关联投递",
                   "可收尾", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["被催运单", "催办原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"发出催办": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    URGE_REASONS = {"超时未发车", "在途延迟", "未及时签收", "对账未回", "其他"}
    IN_TRANSIT_REASON = "在途延迟"

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        reason = str(values.get("催办原因", "")).strip()
        if reason and reason not in self.URGE_REASONS:
            valid_str = "、".join(sorted(self.URGE_REASONS))
            return f"催办原因必须为{valid_str}之一"
        # 到站后不能继续按在途延迟开新一轮催办（登记环节先拦一道）。
        waybill_id = str(values.get("被催运单", "")).strip()
        if reason == self.IN_TRANSIT_REASON and waybill_id and WaybillService().is_arrived(waybill_id):
            return f"运单{waybill_id}已确认到站，不能再按在途延迟发起新一轮催办"
        return None

    def _on_created(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        """自动累计催办次数：读取该运单已有催办记录数（每条新催办算一轮）。"""
        rows = store.rows(self.MODULE)
        waybill = str(values.get("被催运单", ""))
        count = sum(1 for r in rows if str(r.get("被催运单")) == waybill and r.get("status") != "已撤回")
        entry["催办次数"] = str(count + 1)
        entry["登记编号"] = values.get("登记编号") or f"URGE-{entry['id']:04d}"
        entry["接收方"] = values.get("接收方") or WaybillService().actual_carrier(waybill) or None
        entry["关联投递"] = values.get("关联投递")
        entry["可收尾"] = False
        entry.setdefault("处置结果", "待处理")

    def _pre_action_check(self, entry: dict[str, Any], action: str) -> str | None:
        if action == "发出催办":
            waybill_id = str(entry.get("被催运单", "")).strip()
            if str(entry.get("催办原因", "")).strip() == self.IN_TRANSIT_REASON \
                    and waybill_id and WaybillService().is_arrived(waybill_id):
                return f"运单{waybill_id}已确认到站，在途延迟催办不得继续发出"
        return None

    def _cross_module_side_effect(self, entry: dict[str, Any], action: str) -> None:
        if action == "发出催办" and entry.get("status") == "已确认":
            self._dispatch_reminder(entry)

    # ── 投递联动与失败重投 ──

    @staticmethod
    def _delivery_message(urge_no: str, waybill_id: str, reason: str, receiver: str) -> str:
        return f"催办{urge_no}：运单{waybill_id}「{reason}」提醒承运人{receiver}处理"

    def _dispatch_reminder(self, entry: dict[str, Any]) -> None:
        """把这一轮催办作为一条投递送入调度队列，并登记到站催办回执。"""
        waybill_id = str(entry.get("被催运单", "")).strip()
        urge_no = str(entry.get("登记编号", "")).strip()
        receiver = str(entry.get("接收方", "")).strip() or WaybillService().actual_carrier(waybill_id)
        if receiver:
            entry["接收方"] = receiver

        # 延迟导入，避免与 dispatch_feature 的模块加载顺序耦合。
        from app.dispatch_feature import Delivery, enqueue

        delivery = enqueue(Delivery(
            reference=urge_no,
            message=self._delivery_message(urge_no, waybill_id, str(entry.get("催办原因", "")), receiver),
        ))
        entry["关联投递"] = delivery["id"]
        self._store_entry(entry)

        from app.services.urge_receipt import UrgeReceiptService
        receipt_svc = UrgeReceiptService()
        # 同一轮重复「发出」时，已送达回执幂等不新增（只累计一次）。
        if receipt_svc.find_delivered(urge_no) is None:
            receipt, _ = receipt_svc.create_entry({
                "催办编号": urge_no,
                "关联运单": waybill_id,
                "接收方": receiver,
                "送达结果": receipt_svc.DELIVERED,
                "投递编号": delivery["id"],
                "负责人": entry.get("负责人") or "系统",
                "备注说明": f"催办{urge_no}随发出动作投递，接收方{receiver}",
            })
            if receipt is not None and receipt.get("status") == "草稿":
                receipt_svc.run_action(receipt["id"], "确认回执")

        entry["处置结果"] = f"已向{receiver}发出提醒，待回执核对"
        self._store_entry(entry)

    def resend(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """失败重投：沿用原催办编号 reference 重入队列，可追溯到原投递，不新增催办次数。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") != "已确认":
            return None, "只有已发出的催办才能失败重投"
        urge_no = str(entry.get("登记编号", "")).strip()
        waybill_id = str(entry.get("被催运单", "")).strip()
        receiver = str(entry.get("接收方", "")).strip() or WaybillService().actual_carrier(waybill_id)

        from app.dispatch_feature import Delivery, enqueue
        # reference 与消息均与首轮相同：队列幂等返回原投递记录，重投始终追到原催办编号。
        delivery = enqueue(Delivery(
            reference=urge_no,
            message=self._delivery_message(urge_no, waybill_id, str(entry.get("催办原因", "")), receiver),
        ))

        from app.services.urge_receipt import UrgeReceiptService
        receipt_svc = UrgeReceiptService()
        retry, _ = receipt_svc.create_entry({
            "催办编号": urge_no,
            "关联运单": waybill_id,
            "接收方": receiver,
            "送达结果": receipt_svc.FAILED,
            "重投来源": urge_no,
            "投递编号": delivery["id"],
            "负责人": entry.get("负责人") or "系统",
            "备注说明": f"失败重投，追溯原催办编号{urge_no}，原投递{entry.get('关联投递')}",
        })
        if retry is not None and retry.get("status") == "草稿":
            receipt_svc.run_action(retry["id"], "确认回执")
        return entry, f"已按原催办编号{urge_no}重投，投递编号{delivery['id']}"

    def _store_entry(self, entry: dict[str, Any]) -> None:
        """把已在事务外修改的催办记录持久化。"""
        with store.edit(self.MODULE):
            for row in store.rows(self.MODULE):
                if row.get("id") == entry.get("id"):
                    row.update(entry)
                    break

    # ── 到站联动与货主复核 ──

    def close_in_transit_todos(self, waybill_id: Any, arrived_at: str = "") -> int:
        """到站确认后，把本票仍在途延迟的催办待办标记可收尾。只作用于本票运单。"""
        closed = 0
        with store.edit(self.MODULE):
            for row in store.rows(self.MODULE):
                if str(row.get("被催运单", "")) == str(waybill_id) \
                        and str(row.get("催办原因", "")).strip() == self.IN_TRANSIT_REASON \
                        and row.get("status") != "已撤回" and not row.get("可收尾"):
                    row["可收尾"] = True
                    note = f"运单{waybill_id}已于{arrived_at}确认到站，在途延迟催办收尾"
                    previous = str(row.get("备注说明") or "").strip()
                    row["备注说明"] = f"{previous} {note}".strip() if previous else note
                    closed += 1
        return closed

    def reconcile(self, waybill_id: Any) -> dict[str, Any]:
        """货主复核：这票运单哪些提醒已送达、哪些可以收尾。"""
        from app.services.urge_receipt import UrgeReceiptService
        waybill_svc = WaybillService()
        receipt_svc = UrgeReceiptService()
        urges = [
            r for r in store.rows(self.MODULE)
            if str(r.get("被催运单", "")) == str(waybill_id) and r.get("status") != "已撤回"
        ]
        receipts = receipt_svc.receipts_for_waybill(waybill_id)
        delivered_nos = {
            str(r.get("催办编号", "")).strip() for r in receipts
            if str(r.get("送达结果", "")).strip() == receipt_svc.DELIVERED
        }
        reminder_views = []
        for urge in urges:
            urge_no = str(urge.get("登记编号", "")).strip()
            related = [r for r in receipts if str(r.get("催办编号", "")).strip() == urge_no]
            reminder_views.append({
                "催办编号": urge_no,
                "催办原因": urge.get("催办原因", ""),
                "催办次数": urge.get("催办次数", ""),
                "接收方": urge.get("接收方", ""),
                "关联投递": urge.get("关联投递"),
                "是否送达": urge_no in delivered_nos,
                "可收尾": bool(urge.get("可收尾")),
                "回执": [
                    {
                        "登记编号": r.get("登记编号", ""),
                        "接收方": r.get("接收方", ""),
                        "送达结果": r.get("送达结果", ""),
                        "重投来源": r.get("重投来源", ""),
                        "投递编号": r.get("投递编号"),
                    }
                    for r in related
                ],
            })
        return {
            "关联运单": str(waybill_id),
            "到站状态": (waybill_svc.ARRIVED if waybill_svc.is_arrived(waybill_id) else waybill_svc.IN_TRANSIT),
            "实际承运人": waybill_svc.actual_carrier(waybill_id),
            "催办轮次": len(urges),
            "已送达轮次": receipt_svc.delivered_rounds(waybill_id),
            "待收尾": sum(1 for u in urges if u.get("可收尾")),
            "提醒明细": reminder_views,
        }
