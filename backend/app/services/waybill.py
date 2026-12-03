"""电子运单领域服务：承运商核发运单，管理装车时间和预计到达。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class WaybillService(BaseModuleService):
    MODULE = "waybill"
    ENTITY = "运单核发"
    OPERATION_TERM = "核发运单"
    ACTION_HOLD = None
    LIST_FIELDS = ["调度单号", "实际装车时间", "预计到达", "签收状态", "到站状态", "到站时间",
                   "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["调度单号", "实际装车时间", "预计到达"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"核发运单": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    ARRIVED = "已到站"
    IN_TRANSIT = "在途"

    def _create_entry(self, values):
        entry, missing = super()._create_entry(values)
        if entry is not None:
            if not entry.get("到站状态"):
                entry["到站状态"] = self.IN_TRANSIT
            if not entry.get("到站时间"):
                entry["到站时间"] = ""
        return entry, missing

    # ── 到站事实与实际承运人解析（供催办同步复用） ──

    def find_waybill(self, waybill_id: Any) -> dict[str, Any] | None:
        """按运单 id 查找运单；找不到返回 None。"""
        return next(
            (wb for wb in store.rows(self.MODULE) if str(wb.get("id", "")) == str(waybill_id)),
            None,
        )

    def is_arrived(self, waybill_id: Any) -> bool:
        """该运单是否已确认到站。其他运单的到站消息不会影响本票判断。"""
        wb = self.find_waybill(waybill_id)
        return bool(wb and wb.get("到站状态") == self.ARRIVED)

    def actual_carrier(self, waybill_id: Any) -> str:
        """沿 运单→调度单 解析这票运单的实际承运人。"""
        wb = self.find_waybill(waybill_id)
        if wb is None:
            return ""
        dispatch_ref = str(wb.get("调度单号", "")).strip()
        if not dispatch_ref:
            return ""
        for disp in store.rows("dispatch"):
            if str(disp.get("id", "")) == dispatch_ref or str(disp.get("登记编号", "")) == dispatch_ref:
                return str(disp.get("承运商", "")).strip()
        return ""

    def mark_arrived(self, waybill_id: Any, arrived_at: str) -> dict[str, Any] | None:
        """确认到站：写入到站事实，幂等且只作用于本票运单。返回更新后的运单。"""
        with store.edit(self.MODULE):
            wb = self.find_waybill(waybill_id)
            if wb is None:
                return None
            if wb.get("到站状态") != self.ARRIVED:
                wb["到站状态"] = self.ARRIVED
                wb["到站时间"] = arrived_at
            return dict(wb)
