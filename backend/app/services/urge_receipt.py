"""到站催办回执领域服务：核对每一轮催办提醒实际发给了谁、是否送达。

关键规则：
- 接收方必须是这票运单的实际承运人（沿 运单→调度单 解析），填错直接拒绝；
- 同一轮催办（同一催办编号）的「已送达」回执只落一条，重复登记幂等返回原记录，
  因此实际发出的提醒只累计一次；
- 失败重投通过「重投来源」追溯原催办编号，不新开催办、不重复计数；
- 其他运单的到站消息不会关掉本票回执，校验严格按「关联运单」隔离。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.waybill import WaybillService
from app.store import store


class UrgeReceiptService(BaseModuleService):
    MODULE = "urge_receipt"
    ENTITY = "到站催办回执"
    OPERATION_TERM = "确认回执"
    ACTION_HOLD = None
    LIST_FIELDS = ["催办编号", "关联运单", "接收方", "送达结果", "重投来源", "投递编号",
                   "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["催办编号", "关联运单", "接收方", "送达结果"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认回执": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    DELIVERED = "已送达"
    FAILED = "投递失败"
    VALID_RESULTS = {DELIVERED, FAILED}

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        result = str(values.get("送达结果", "")).strip()
        if result and result not in self.VALID_RESULTS:
            valid_str = "、".join(sorted(self.VALID_RESULTS))
            return f"送达结果必须为{valid_str}之一"

        waybill_id = str(values.get("关联运单", "")).strip()
        urge_no = str(values.get("催办编号", "")).strip()
        receiver = str(values.get("接收方", "")).strip()
        if not waybill_id or not urge_no or not receiver:
            return None

        urge = self.find_urge(urge_no)
        if urge is None:
            return f"催办编号「{urge_no}」不存在，无法登记回执"
        if str(urge.get("被催运单", "")).strip() != waybill_id:
            return "催办编号与关联运单不一致，不能用其他运单的催办登记本票回执"

        actual_carrier = WaybillService().actual_carrier(waybill_id)
        if actual_carrier and receiver != actual_carrier:
            return f"接收方必须是该运单实际承运人「{actual_carrier}」"
        return None

    def _create_entry(self, values):
        rows = store.rows(self.MODULE)
        urge_no = str(values.get("催办编号", "")).strip()
        result = str(values.get("送达结果", "")).strip()

        # 同一轮催办的成功送达只允许一条：重复登记幂等返回原回执，保证只累计一次。
        if result == self.DELIVERED:
            existing = next(
                (r for r in rows
                 if str(r.get("催办编号", "")).strip() == urge_no
                 and str(r.get("送达结果", "")).strip() == self.DELIVERED
                 and r.get("status") != "已撤回"),
                None,
            )
            if existing is not None:
                return dict(existing), []

        entry_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry: dict[str, Any] = {"id": entry_id}
        for field in self.LIST_FIELDS:
            entry[field] = values.get(field)
        entry.setdefault("重投来源", "")
        entry.setdefault("投递编号", None)
        entry["登记编号"] = values.get("登记编号") or f"UREC-{entry_id:04d}"
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = result == self.FAILED
        rows.append(entry)
        return entry, []

    def find_urge(self, urge_no: str) -> dict[str, Any] | None:
        """按催办登记编号（或催办记录 id）定位原催办。"""
        urge_no = str(urge_no).strip()
        for urge in store.rows("urge"):
            if str(urge.get("登记编号", "")).strip() == urge_no or str(urge.get("id", "")) == urge_no:
                return urge
        return None

    def find_delivered(self, urge_no: str) -> dict[str, Any] | None:
        """返回某轮催办已生效的送达回执；没有则 None。"""
        urge_no = str(urge_no).strip()
        return next(
            (r for r in store.rows(self.MODULE)
             if str(r.get("催办编号", "")).strip() == urge_no
             and str(r.get("送达结果", "")).strip() == self.DELIVERED
             and r.get("status") != "已撤回"),
            None,
        )

    def receipts_for_waybill(self, waybill_id: Any) -> list[dict[str, Any]]:
        """按运单隔离查询全部回执，其他运单消息不串号。"""
        return [
            r for r in store.rows(self.MODULE)
            if str(r.get("关联运单", "")) == str(waybill_id) and r.get("status") != "已撤回"
        ]

    def delivered_rounds(self, waybill_id: Any) -> int:
        """该运单已实际送达的催办轮次（按催办编号去重）。"""
        return len({
            str(r.get("催办编号", "")).strip()
            for r in self.receipts_for_waybill(waybill_id)
            if str(r.get("送达结果", "")).strip() == self.DELIVERED
        })
