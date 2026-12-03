"""在途跟踪领域服务：上报位置节点，更新对应运单的预计到达时间。

节点类型分为「在途」和「到站」：
- 在途节点确认后顺延运单预计到达时间（保留原规则）；
- 到站节点确认后写入运单到站事实，并联动关闭本票在途延迟催办待办，
  其他运单的到站消息不会影响各自的催办提醒。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.services.base import BaseModuleService
from app.services.waybill import WaybillService
from app.store import store


class TrackingService(BaseModuleService):
    MODULE = "tracking"
    ENTITY = "位置节点"
    OPERATION_TERM = "上报位置"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联运单", "当前坐标", "到达时间", "停留时长", "节点类型",
                   "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["关联运单", "当前坐标", "到达时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"上报位置": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    NODE_TRANSIT = "在途"
    NODE_ARRIVAL = "到站"
    VALID_NODE_TYPES = {NODE_TRANSIT, NODE_ARRIVAL}

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        node_type = str(values.get("节点类型", "")).strip()
        if node_type and node_type not in self.VALID_NODE_TYPES:
            valid_str = "、".join(sorted(self.VALID_NODE_TYPES))
            return f"节点类型必须为{valid_str}之一"
        return None

    def _create_entry(self, values):
        entry, missing = super()._create_entry(values)
        if entry is not None and not entry.get("节点类型"):
            entry["节点类型"] = self.NODE_TRANSIT
        return entry, missing

    def _cross_module_side_effect(self, entry: dict[str, Any], action: str) -> None:
        if action != "上报位置" or entry.get("status") != "已确认":
            return
        waybill_id = str(entry.get("关联运单", ""))
        arrival = entry.get("到达时间", "")
        if not waybill_id or not arrival:
            return
        try:
            arr_dt = datetime.strptime(str(arrival), "%Y-%m-%d %H:%M")
        except ValueError:
            arr_dt = datetime.now()
        stamp = arr_dt.strftime("%Y-%m-%d %H:%M")

        waybill_svc = WaybillService()
        if str(entry.get("节点类型", "")).strip() == self.NODE_ARRIVAL:
            wb = waybill_svc.mark_arrived(waybill_id, stamp)
            if wb is not None:
                # 到站事实确认后，关闭本票仍在途延迟的催办待办，历史记录保留可复核。
                from app.services.urge import UrgeService
                UrgeService().close_in_transit_todos(waybill_id, stamp)
            return

        new_eta = arr_dt + timedelta(hours=24)
        with store.edit("waybill"):
            for wb in store.rows("waybill"):
                if str(wb.get("id", "")) == waybill_id:
                    wb["预计到达"] = new_eta.strftime("%Y-%m-%d %H:%M")
                    break

    def get_last_tracking(self, waybill_id: int) -> dict[str, Any] | None:
        """返回指定运单的最新一条跟踪记录。"""
        rows = store.rows(self.MODULE)
        candidates = [r for r in rows if str(r.get("关联运单")) == str(waybill_id)]
        if not candidates:
            return None
        return max(candidates, key=lambda r: r.get("id", 0))
