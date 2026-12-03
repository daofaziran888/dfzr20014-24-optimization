"""确定性业务测试：覆盖18个模块的创建、校验、跨模块联动和业务规则。"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest


class TestServicesRealDB(unittest.TestCase):
    """每个测试方法使用独立临时数据库。"""

    @classmethod
    def setUpClass(cls):
        """Ensure store singleton is initialized with test DB path."""
        pass

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        db_path = str(Path(self.tmp.name) / "test.sqlite3")
        os.environ["WORKBENCH_DB"] = db_path
        # 投递队列同样落到独立临时库，避免催办投递测试相互串号。
        os.environ["DISPATCH_DB"] = str(Path(self.tmp.name) / "dispatch.sqlite3")
        # Directly modify the existing singleton (services hold a reference to it)
        from app.store import store, _txn_ctx
        _txn_ctx.set(None)
        store.path = Path(db_path)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        # Recreate the database with fresh seed data
        from contextlib import closing
        import json
        from app.seed import SEED_ROWS
        with closing(store.connect()) as db, db:
            db.execute("DROP TABLE IF EXISTS modules")
            db.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
            )

    def tearDown(self):
        from app.store import _txn_ctx
        _txn_ctx.set(None)
        self.tmp.cleanup()

    # ── 单模块创建与校验 ──

    def test_shipment_create(self):
        from app.services.shipment import ShipmentService
        svc = ShipmentService()
        entry, missing = svc.create_entry({
            "货物品名": "水泥", "起运地": "南京", "目的地": "合肥",
            "要求到达日期": "2027-06-15",
        })
        self.assertEqual(missing, [])
        self.assertIsNotNone(entry)
        self.assertEqual(entry["status"], "草稿")

    def test_shipment_past_date(self):
        from app.services.shipment import ShipmentService
        svc = ShipmentService()
        entry, missing = svc.create_entry({
            "货物品名": "水泥", "起运地": "南京", "目的地": "合肥",
            "要求到达日期": "2020-01-01",
        })
        self.assertIsNone(entry)
        self.assertIn("今天", missing[0])

    def test_shipment_missing(self):
        from app.services.shipment import ShipmentService
        svc = ShipmentService()
        entry, missing = svc.create_entry({"货物品名": "水泥"})
        self.assertIsNone(entry)
        self.assertIn("起运地", missing)
        self.assertIn("目的地", missing)

    def test_carrier_create(self):
        from app.services.carrier import CarrierService
        svc = CarrierService()
        entry, missing = svc.create_entry({
            "公司名称": "极速物流", "运力规模": "1000", "信用评级": "A"
        })
        self.assertEqual(missing, [])
        self.assertIsNotNone(entry)
        self.assertEqual(entry["status"], "草稿")

    def test_carrier_bad_rating(self):
        from app.services.carrier import CarrierService
        svc = CarrierService()
        entry, missing = svc.create_entry({
            "公司名称": "差评物流", "运力规模": "500", "信用评级": "Z"
        })
        self.assertIsNone(entry)
        self.assertIn("信用评级", missing[0])

    def test_carrier_rating_score(self):
        from app.services.carrier import CarrierService
        svc = CarrierService()
        svc.create_entry({"公司名称": "快马", "运力规模": "200", "信用评级": "B"})
        svc.create_entry({"公司名称": "慢牛", "运力规模": "200", "信用评级": "C"})
        self.assertEqual(svc.get_rating_score("快马"), 80.0)
        self.assertEqual(svc.get_rating_score("慢牛"), 65.0)
        self.assertEqual(svc.get_rating_score("不存在"), 50.0)

    def test_bid_create(self):
        from app.services.carrier import CarrierService
        from app.services.bid import BidService
        CarrierService().create_entry({"公司名称": "快马", "运力规模": "200", "信用评级": "B"})
        svc = BidService()
        entry, missing = svc.create_entry({
            "承运商": "快马", "投标运单": "1", "报价金额": 5000.0, "承诺时效": "3"
        })
        self.assertEqual(missing, [])
        self.assertIsNotNone(entry)

    def test_bid_unknown_carrier(self):
        from app.services.bid import BidService
        svc = BidService()
        entry, missing = svc.create_entry({
            "承运商": "幽灵物流", "投标运单": "1", "报价金额": 5000.0, "承诺时效": "3"
        })
        self.assertIsNone(entry)
        self.assertIn("不存在", missing[0])

    def test_bid_bad_price(self):
        from app.services.carrier import CarrierService
        from app.services.bid import BidService
        CarrierService().create_entry({"公司名称": "快马", "运力规模": "200", "信用评级": "B"})
        svc = BidService()
        entry, missing = svc.create_entry({
            "承运商": "快马", "投标运单": "1", "报价金额": 0, "承诺时效": "3"
        })
        self.assertIsNone(entry)
        self.assertIn("报价金额", missing[0])

    def test_match_confirm(self):
        from app.services.match import MatchService
        from app.store import store
        svc = MatchService()
        entry, m = svc.create_entry({
            "推荐承运商": "快捷货运", "综合评分": "88.5", "报价排名": "1/2"
        })
        self.assertEqual(m, [])
        entry_id = entry["id"]
        result, msg = svc.run_action(entry_id, "确认匹配")
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "已确认")

    def test_dispatch_create(self):
        from app.services.dispatch import DispatchService
        svc = DispatchService()
        entry, missing = svc.create_entry({
            "承运商": "快捷货运", "分配运单": "1", "车辆编号": "沪A12345",
            "发车时间": "2026-12-01 08:00",
        })
        self.assertEqual(missing, [])
        self.assertIsNotNone(entry)

    def test_waybill_create(self):
        from app.services.waybill import WaybillService
        svc = WaybillService()
        entry, missing = svc.create_entry({
            "调度单号": "DISP-001", "实际装车时间": "2026-12-01 09:00",
            "预计到达": "2026-12-05 18:00",
        })
        self.assertEqual(missing, [])
        self.assertIsNotNone(entry)

    def test_tracking_create_last(self):
        from app.services.tracking import TrackingService
        svc = TrackingService()
        entry, _ = svc.create_entry({
            "关联运单": "1", "当前坐标": "南京", "到达时间": "2026-12-02 10:00"
        })
        self.assertEqual(entry["status"], "草稿")
        last = svc.get_last_tracking(1)
        self.assertIsNotNone(last)
        self.assertEqual(last["当前坐标"], "南京")

    def test_receipt_create(self):
        from app.services.receipt import ReceiptService
        svc = ReceiptService()
        entry, missing = svc.create_entry({
            "运单号": "1", "收货人": "张三", "签收时间": "2026-12-10 14:00"
        })
        self.assertEqual(missing, [])
        self.assertIsNotNone(entry)

    def test_incident_type_validation(self):
        from app.services.incident import IncidentService
        svc = IncidentService()
        entry, _ = svc.create_entry({
            "事件类型": "延误", "关联运单": "1", "发生时间": "2026-12-03 08:00"
        })
        self.assertIsNotNone(entry)

        entry, missing = svc.create_entry({
            "事件类型": "车祸", "关联运单": "1", "发生时间": "2026-12-03 08:00"
        })
        self.assertIsNone(entry)
        self.assertIn("事件类型", missing[0])

    def test_incident_count(self):
        from app.services.incident import IncidentService
        svc = IncidentService()
        svc.create_entry({"事件类型": "延误", "关联运单": "99", "发生时间": "2026-12-01 08:00"})
        svc.create_entry({"事件类型": "货损", "关联运单": "99", "发生时间": "2026-12-02 08:00"})
        self.assertEqual(svc.count_incidents(99), 2)

    def test_settlement_compute(self):
        from app.services.contract_ship import ContractShipService
        from app.services.waybill import WaybillService
        from app.services.settlement import SettlementService
        ct_e, _ = ContractShipService().create_entry({
            "承运商": "快马", "合同期限": "2026-01至2026-12", "运费单价": "6000"
        })
        ContractShipService().run_action(ct_e["id"], "签订合同")
        wb_svc = WaybillService()
        for i in range(5):
            wb, _ = wb_svc.create_entry({
                "调度单号": f"D-{i}", "实际装车时间": "2026-12-01 09:00",
                "预计到达": "2026-12-05 18:00",
            })
            wb_svc.run_action(wb["id"], "核发运单")
        result = SettlementService().compute_settlement("快马", "2026-12")
        self.assertIsNotNone(result)
        self.assertIn("36000", str(result["运费总额"]))

    def test_rating_composite(self):
        from app.services.rating import RatingService
        svc = RatingService()
        svc.create_entry({"承运商": "快马", "准时率": "95.0", "完好率": "98.0"})
        score = svc.get_composite_score("快马")
        self.assertAlmostEqual(score, 91.5, places=1)

    def test_rating_out_of_range(self):
        from app.services.rating import RatingService
        svc = RatingService()
        entry, missing = svc.create_entry({
            "承运商": "某物流", "准时率": "120", "完好率": "95"
        })
        self.assertIsNone(entry)
        self.assertIn("准时率", missing[0])

    def test_route_lookup(self):
        from app.services.route import RouteService
        svc = RouteService()
        entry, _ = svc.create_entry({
            "起点城市": "北京", "终点城市": "天津", "标准里程": "120"
        })
        self.assertIsNotNone(entry)
        svc.run_action(entry["id"], "维护线路")
        info = svc.get_route_info("北京", "天津")
        self.assertIsNotNone(info)

    def test_cargo_audit(self):
        from app.services.cargo_audit import CargoAuditService
        svc = CargoAuditService()
        entry, _ = svc.create_entry({
            "运单号": "1", "品名对照": "一致", "数量核对": 100, "包装状况": "完好"
        })
        self.assertIsNotNone(entry)
        entry, missing = svc.create_entry({
            "运单号": "1", "品名对照": "一致", "数量核对": 100, "包装状况": "粉碎"
        })
        self.assertIsNone(entry)
        self.assertIn("包装状况", missing[0])
        entry, missing = svc.create_entry({
            "运单号": "1", "品名对照": "一致", "数量核对": 0
        })
        self.assertIsNone(entry)

    def test_insurance_premium(self):
        from app.services.insurance import InsuranceService
        svc = InsuranceService()
        self.assertEqual(svc.compute_premium(100000, 2.5), 250.0)
        self.assertEqual(svc.compute_premium(500000, 3.0), 1500.0)

    def test_insurance_create(self):
        from app.services.insurance import InsuranceService
        svc = InsuranceService()
        entry, _ = svc.create_entry({
            "运单号": "1", "货值金额": 500000, "保费费率": "2.5"
        })
        self.assertIsNotNone(entry)
        self.assertIn("INS-", entry["保单号"])

    def test_contract_ship(self):
        from app.services.contract_ship import ContractShipService
        svc = ContractShipService()
        entry, _ = svc.create_entry({
            "承运商": "快马", "合同期限": "2026-01至2027-12",
            "运费单价": "6500", "结算方式": "月结"
        })
        self.assertIsNotNone(entry)
        entry, missing = svc.create_entry({
            "承运商": "慢牛", "合同期限": "2026-01至2026-12",
            "运费单价": "5000", "结算方式": "周结"
        })
        self.assertIsNone(entry)
        self.assertIn("结算方式", missing[0])

    def test_contract_unit_price(self):
        from app.services.contract_ship import ContractShipService
        svc = ContractShipService()
        entry, _ = svc.create_entry({
            "承运商": "快马", "合同期限": "2026-01至2027-12", "运费单价": "6500"
        })
        eid = entry["id"]
        svc.run_action(eid, "签订合同")
        price = svc.get_unit_price("快马")
        self.assertEqual(price, 6500.0)

    def test_return_goods(self):
        from app.services.return_goods import ReturnGoodsService
        svc = ReturnGoodsService()
        entry, _ = svc.create_entry({
            "原运单号": "1", "退货原因": "运输损坏", "退货数量": 5
        })
        self.assertIsNotNone(entry)
        entry, missing = svc.create_entry({
            "原运单号": "1", "退货原因": "不想要了", "退货数量": 5
        })
        self.assertIsNone(entry)

    def test_performance_evaluate(self):
        from app.services.rating import RatingService
        from app.services.performance import PerformanceService
        RatingService().create_entry({"承运商": "快马", "准时率": "95.0", "完好率": "98.0"})
        result = PerformanceService().evaluate_carrier("快马", "2026-Q3")
        self.assertIsNotNone(result)
        self.assertGreaterEqual(result["综合得分"], 80)

    def test_urge_auto_count(self):
        from app.services.urge import UrgeService
        svc = UrgeService()
        e1, _ = svc.create_entry({"被催运单": "99", "催办原因": "超时未发车"})
        self.assertEqual(e1["催办次数"], "1")
        e2, _ = svc.create_entry({"被催运单": "99", "催办原因": "在途延迟"})
        self.assertEqual(e2["催办次数"], "2")

    def test_urge_invalid_reason(self):
        from app.services.urge import UrgeService
        svc = UrgeService()
        entry, missing = svc.create_entry({
            "被催运单": "1", "催办原因": "心情不好"
        })
        self.assertIsNone(entry)

    # ── 到站催办同步：同一轮只累计一次、到站拦截、回执与重投 ──

    def _send_urge(self, waybill_id="1", reason="在途延迟"):
        """登记并发出一轮催办，返回已确认的催办记录。"""
        from app.services.urge import UrgeService
        svc = UrgeService()
        entry, missing = svc.create_entry({
            "被催运单": waybill_id, "催办原因": reason, "负责人": "张明",
        })
        self.assertEqual(missing, [])
        sent, msg = svc.run_action(entry["id"], "发出催办")
        self.assertIsNotNone(sent, msg)
        return sent

    def test_urge_send_links_delivery_and_receipt(self):
        from app.services.urge import UrgeService
        from app.services.urge_receipt import UrgeReceiptService
        from app.dispatch_feature import jobs
        sent = self._send_urge()
        # 接收方必须是这票运单的实际承运人（运单1→调度单1→快捷货运）。
        self.assertEqual(sent["接收方"], "快捷货运")
        self.assertIsNotNone(sent["关联投递"])
        # 投递队列里能按原催办编号（reference）追到这一条投递。
        queued = {j["reference"]: j for j in jobs()}
        self.assertIn(sent["登记编号"], queued)
        self.assertEqual(queued[sent["登记编号"]]["id"], sent["关联投递"])
        # 自动生成一条已送达回执，接收方为实际承运人。
        receipt = UrgeReceiptService().find_delivered(sent["登记编号"])
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["接收方"], "快捷货运")
        self.assertEqual(receipt["送达结果"], "已送达")

    def test_urge_round_count_once_with_duplicate_receipt(self):
        from app.services.urge import UrgeService
        from app.services.urge_receipt import UrgeReceiptService
        svc = UrgeService()
        receipt_svc = UrgeReceiptService()
        before = len(receipt_svc.receipts_for_waybill("1"))
        sent = self._send_urge()
        self.assertEqual(sent["催办次数"], "3")  # 种子里运单1已有两轮未撤回催办
        # 同一轮重复登记「已送达」回执：幂等返回原记录，不新增、不重复计数。
        dup, missing = receipt_svc.create_entry({
            "催办编号": sent["登记编号"], "关联运单": "1",
            "接收方": "快捷货运", "送达结果": "已送达",
        })
        self.assertEqual(missing, [])
        self.assertEqual(dup["登记编号"], receipt_svc.find_delivered(sent["登记编号"])["登记编号"])
        self.assertEqual(len(receipt_svc.receipts_for_waybill("1")), before + 1)
        # 再开一轮才会把次数 +1。
        second = self._send_urge()
        self.assertEqual(second["催办次数"], "4")

    def test_arrival_tracking_marks_waybill_and_closes_todo(self):
        from app.services.tracking import TrackingService
        from app.services.waybill import WaybillService
        from app.services.urge import UrgeService
        sent = self._send_urge()
        self.assertFalse(sent["可收尾"])
        # 司机补报 15:20 已到达，定位节点确认后写入到站事实。
        node, _ = TrackingService().create_entry({
            "关联运单": "1", "当前坐标": "武汉仓库",
            "到达时间": "2026-12-03 15:20", "节点类型": "到站",
        })
        TrackingService().run_action(node["id"], "上报位置")
        wb = WaybillService().find_waybill(1)
        self.assertEqual(wb["到站状态"], WaybillService.ARRIVED)
        self.assertEqual(wb["到站时间"], "2026-12-03 15:20")
        # 本票在途延迟催办待办联动标记可收尾，历史记录仍保留可复核。
        self.assertTrue(UrgeService().get_entry(sent["id"])["可收尾"])
        self.assertEqual(UrgeService().get_entry(sent["id"])["status"], "已确认")

    def test_no_new_in_transit_urge_after_arrival(self):
        from app.services.tracking import TrackingService
        from app.services.urge import UrgeService
        node, _ = TrackingService().create_entry({
            "关联运单": "1", "当前坐标": "武汉仓库",
            "到达时间": "2026-12-03 15:20", "节点类型": "到站",
        })
        TrackingService().run_action(node["id"], "上报位置")
        # 已确认到站后，登记环节直接拒绝新的在途延迟催办。
        entry, missing = UrgeService().create_entry({
            "被催运单": "1", "催办原因": "在途延迟",
        })
        self.assertIsNone(entry)
        self.assertTrue(any("到站" in m for m in missing))
        # 其他催办原因不受影响，仍可登记。
        ok, missing2 = UrgeService().create_entry({
            "被催运单": "1", "催办原因": "未及时签收",
        })
        self.assertEqual(missing2, [])
        self.assertIsNotNone(ok)

    def test_in_transit_urge_cannot_be_sent_after_arrival(self):
        from app.services.tracking import TrackingService
        from app.services.urge import UrgeService
        # 到站前先登记好一轮在途延迟催办（草稿）。
        entry, _ = UrgeService().create_entry({
            "被催运单": "1", "催办原因": "在途延迟",
        })
        node, _ = TrackingService().create_entry({
            "关联运单": "1", "当前坐标": "武汉仓库",
            "到达时间": "2026-12-03 15:20", "节点类型": "到站",
        })
        TrackingService().run_action(node["id"], "上报位置")
        # 到站后再发出该在途延迟催办也被拦截，待办被关闭而不是继续追延迟。
        result, msg = UrgeService().run_action(entry["id"], "发出催办")
        self.assertIsNone(result)
        self.assertIn("到站", msg)
        self.assertTrue(UrgeService().get_entry(entry["id"])["可收尾"])

    def test_resend_traces_original_urge_without_new_count(self):
        from app.services.urge import UrgeService
        from app.services.urge_receipt import UrgeReceiptService
        svc = UrgeService()
        sent = self._send_urge()
        original_count = sent["催办次数"]
        original_delivery = sent["关联投递"]
        retried, msg = svc.resend(sent["id"])
        self.assertIsNotNone(retried, msg)
        # 重投不新增催办次数，并追到原投递编号。
        self.assertEqual(retried["催办次数"], original_count)
        self.assertEqual(retried["关联投递"], original_delivery)
        # 重投落一条失败回执，重投来源指向原催办编号。
        failed = [
            r for r in UrgeReceiptService().receipts_for_waybill("1")
            if str(r.get("催办编号")) == sent["登记编号"]
            and r.get("送达结果") == UrgeReceiptService().FAILED
        ]
        self.assertTrue(failed)
        self.assertEqual(failed[0]["重投来源"], sent["登记编号"])
        self.assertEqual(failed[0]["投递编号"], original_delivery)

    def test_receipt_receiver_must_be_actual_carrier(self):
        from app.services.urge_receipt import UrgeReceiptService
        sent = self._send_urge()
        entry, missing = UrgeReceiptService().create_entry({
            "催办编号": sent["登记编号"], "关联运单": "1",
            "接收方": "通运物流", "送达结果": "已送达",
        })
        self.assertIsNone(entry)
        self.assertTrue(any("实际承运人" in m for m in missing))

    def test_other_waybill_arrival_does_not_close_this_urge(self):
        from app.services.tracking import TrackingService
        from app.services.urge import UrgeService
        # 运单1的在途延迟催办。
        sent1 = self._send_urge(waybill_id="1")
        # 运单2到站（其实际承运人为顺达物流），不应关掉运单1的提醒。
        node2, _ = TrackingService().create_entry({
            "关联运单": "2", "当前坐标": "南京",
            "到达时间": "2026-12-03 16:00", "节点类型": "到站",
        })
        TrackingService().run_action(node2["id"], "上报位置")
        self.assertFalse(UrgeService().get_entry(sent1["id"])["可收尾"])
        # 运单1自己到站后才收尾。
        node1, _ = TrackingService().create_entry({
            "关联运单": "1", "当前坐标": "武汉仓库",
            "到达时间": "2026-12-03 15:20", "节点类型": "到站",
        })
        TrackingService().run_action(node1["id"], "上报位置")
        self.assertTrue(UrgeService().get_entry(sent1["id"])["可收尾"])

    def test_reconcile_view_for_cargo_owner(self):
        from app.services.tracking import TrackingService
        from app.services.urge import UrgeService
        sent = self._send_urge()
        UrgeService().resend(sent["id"])
        node, _ = TrackingService().create_entry({
            "关联运单": "1", "当前坐标": "武汉仓库",
            "到达时间": "2026-12-03 15:20", "节点类型": "到站",
        })
        TrackingService().run_action(node["id"], "上报位置")
        view = UrgeService().reconcile(1)
        self.assertEqual(view["关联运单"], "1")
        self.assertEqual(view["到站状态"], "已到站")
        self.assertEqual(view["实际承运人"], "快捷货运")
        self.assertGreaterEqual(view["已送达轮次"], 1)
        self.assertGreaterEqual(view["待收尾"], 1)
        target = next(r for r in view["提醒明细"] if r["催办编号"] == sent["登记编号"])
        self.assertTrue(target["是否送达"])
        self.assertTrue(target["可收尾"])
        # 该轮同时能查到送达回执与失败重投回执。
        results = {r["送达结果"] for r in target["回执"]}
        self.assertIn("已送达", results)
        self.assertIn("投递失败", results)

    def test_transit_tracking_still_updates_eta(self):
        from app.services.tracking import TrackingService
        from app.services.waybill import WaybillService
        from app.store import store
        # 用已持久化的种子运单1验证在途节点顺延预计到达（沿用原副作用）。
        original_eta = store.find("waybill", 1)["预计到达"]
        tr, _ = TrackingService().create_entry({
            "关联运单": "1", "当前坐标": "服务区A",
            "到达时间": "2026-12-03 14:00",
        })
        # 节点类型缺省为「在途」，不写到站事实。
        self.assertEqual(tr["节点类型"], "在途")
        TrackingService().run_action(tr["id"], "上报位置")
        wb_after = store.find("waybill", 1)
        self.assertNotEqual(wb_after["预计到达"], original_eta)
        self.assertEqual(wb_after["到站状态"], WaybillService.IN_TRANSIT)
        # 新建运单默认在途、无到站时间。
        wb, _ = WaybillService().create_entry({
            "调度单号": "D-001", "实际装车时间": "2026-12-01 09:00",
            "预计到达": "2026-12-05 18:00",
        })
        self.assertEqual(store.find("waybill", wb["id"])["到站状态"], "在途")
        # 非法节点类型被拒绝。
        bad, missing = TrackingService().create_entry({
            "关联运单": "1", "当前坐标": "X",
            "到达时间": "2026-12-03 14:00", "节点类型": "瞬移",
        })
        self.assertIsNone(bad)
        self.assertTrue(any("节点类型" in m for m in missing))

    # ── 跨模块业务流程 ──

    def test_full_bidding_workflow(self):
        from app.services.shipment import ShipmentService
        from app.services.carrier import CarrierService
        from app.services.bid import BidService
        from app.services.match import MatchService
        from app.services.dispatch import DispatchService
        from app.services.rating import RatingService
        from app.services.receipt import ReceiptService
        from app.store import store

        ship_svc = ShipmentService()
        shipment, _ = ship_svc.create_entry({
            "货物品名": "钢材", "起运地": "上海", "目的地": "武汉", "要求到达日期": "2027-06-15"
        })
        ship_svc.run_action(shipment["id"], "发布需求")

        carrier_svc = CarrierService()
        carrier_svc.create_entry({"公司名称": "顺达物流", "运力规模": "500", "信用评级": "A"})
        carrier_svc.create_entry({"公司名称": "快捷货运", "运力规模": "300", "信用评级": "B"})

        RatingService().create_entry({"承运商": "顺达物流", "准时率": "95.0", "完好率": "98.0"})
        RatingService().create_entry({"承运商": "快捷货运", "准时率": "88.0", "完好率": "92.0"})

        bid_svc = BidService()
        bid1, _ = bid_svc.create_entry({
            "承运商": "顺达物流", "投标运单": str(shipment["id"]),
            "报价金额": 10000.0, "承诺时效": "5",
        })
        bid_svc.run_action(bid1["id"], "提交报价")
        bid2, _ = bid_svc.create_entry({
            "承运商": "快捷货运", "投标运单": str(shipment["id"]),
            "报价金额": 8500.0, "承诺时效": "4",
        })
        bid_svc.run_action(bid2["id"], "提交报价")

        match_result = MatchService().run_matching(shipment["id"])
        self.assertIsNotNone(match_result)
        self.assertGreater(match_result["综合评分"], 0)
        MatchService().run_action(match_result["id"], "确认匹配")

        disp, _ = DispatchService().create_entry({
            "承运商": match_result["推荐承运商"],
            "分配运单": str(shipment["id"]),
            "车辆编号": "沪A12345",
            "发车时间": "2026-12-01 08:00",
        })
        DispatchService().run_action(disp["id"], "下发调度")

        waybill_rows = store.rows("waybill")
        self.assertGreater(len(waybill_rows), 0)

    def test_carrier_rating_affects_matching(self):
        from app.services.shipment import ShipmentService
        from app.services.carrier import CarrierService
        from app.services.bid import BidService
        from app.services.match import MatchService
        from app.services.rating import RatingService

        CarrierService().create_entry({"公司名称": "A级物流", "运力规模": "500", "信用评级": "A"})
        CarrierService().create_entry({"公司名称": "D级物流", "运力规模": "500", "信用评级": "D"})
        RatingService().create_entry({"承运商": "A级物流", "准时率": "95.0", "完好率": "98.0"})
        RatingService().create_entry({"承运商": "D级物流", "准时率": "60.0", "完好率": "70.0"})

        shipment, _ = ShipmentService().create_entry({
            "货物品名": "建材", "起运地": "杭州", "目的地": "南京", "要求到达日期": "2027-06-15"
        })

        bid_svc = BidService()
        bid1, _ = bid_svc.create_entry({
            "承运商": "A级物流", "投标运单": str(shipment["id"]),
            "报价金额": 5000.0, "承诺时效": "3",
        })
        bid_svc.run_action(bid1["id"], "提交报价")
        bid2, _ = bid_svc.create_entry({
            "承运商": "D级物流", "投标运单": str(shipment["id"]),
            "报价金额": 5000.0, "承诺时效": "3",
        })
        bid_svc.run_action(bid2["id"], "提交报价")

        result = MatchService().run_matching(shipment["id"])
        self.assertIsNotNone(result)
        self.assertEqual(result["推荐承运商"], "A级物流")

    def test_settlement_calculation(self):
        from app.services.contract_ship import ContractShipService
        from app.services.waybill import WaybillService
        from app.services.settlement import SettlementService

        ct_e, _ = ContractShipService().create_entry({
            "承运商": "快马", "合同期限": "2026全年", "运费单价": "6000"
        })
        ContractShipService().run_action(ct_e["id"], "签订合同")
        wb_svc = WaybillService()
        for i in range(5):
            wb, _ = wb_svc.create_entry({
                "调度单号": f"D-{i}", "实际装车时间": "2026-12-01 09:00",
                "预计到达": "2026-12-05 18:00",
            })
            wb_svc.run_action(wb["id"], "核发运单")
        result = SettlementService().compute_settlement("快马", "2026-12")
        self.assertIsNotNone(result)
        self.assertIn("36000", str(result["运费总额"]))

    def test_incident_marks_abnormal(self):
        from app.services.waybill import WaybillService
        from app.services.incident import IncidentService
        from app.store import store

        wb, _ = WaybillService().create_entry({
            "调度单号": "D-001", "实际装车时间": "2026-12-01 09:00",
            "预计到达": "2026-12-05 18:00",
        })
        inc, _ = IncidentService().create_entry({
            "事件类型": "货损", "关联运单": str(wb["id"]),
            "发生时间": "2026-12-03 10:00",
        })
        IncidentService().run_action(inc["id"], "提交事件")
        wb_after = store.find("waybill", wb["id"])
        self.assertTrue(wb_after.get("abnormal"))

    def test_tracking_updates_eta(self):
        from app.services.waybill import WaybillService
        from app.services.tracking import TrackingService
        from app.store import store

        wb, _ = WaybillService().create_entry({
            "调度单号": "D-001", "实际装车时间": "2026-12-01 09:00",
            "预计到达": "2026-12-05 18:00",
        })
        tr, _ = TrackingService().create_entry({
            "关联运单": str(wb["id"]), "当前坐标": "服务区A",
            "到达时间": "2026-12-03 14:00",
        })
        TrackingService().run_action(tr["id"], "上报位置")
        wb_after = store.find("waybill", wb["id"])
        self.assertNotEqual(wb_after["预计到达"], "2026-12-05 18:00")

    def test_return_marks_abnormal(self):
        from app.services.waybill import WaybillService
        from app.services.return_goods import ReturnGoodsService
        from app.store import store

        wb, _ = WaybillService().create_entry({
            "调度单号": "D-001", "实际装车时间": "2026-12-01 09:00",
            "预计到达": "2026-12-05 18:00",
        })
        ret, _ = ReturnGoodsService().create_entry({
            "原运单号": str(wb["id"]), "退货原因": "质量问题", "退货数量": 3,
        })
        ReturnGoodsService().run_action(ret["id"], "处理退货")
        wb_after = store.find("waybill", wb["id"])
        self.assertTrue(wb_after.get("abnormal"))

    def test_shipment_status_flow(self):
        from app.services.shipment import ShipmentService
        svc = ShipmentService()
        entry, _ = svc.create_entry({
            "货物品名": "水泥", "起运地": "南京", "目的地": "合肥",
            "要求到达日期": "2027-06-15",
        })
        self.assertEqual(entry["status"], "草稿")
        eid = entry["id"]
        svc.run_action(eid, "提交确认")
        entry2 = svc.get_entry(eid)
        self.assertIsNotNone(entry2)
        self.assertEqual(entry2["status"], "待确认")
        svc.run_action(eid, "发布需求")
        entry3 = svc.get_entry(eid)
        self.assertIsNotNone(entry3)
        self.assertEqual(entry3["status"], "已确认")
        svc.run_action(eid, "撤回记录")
        entry4 = svc.get_entry(eid)
        self.assertIsNotNone(entry4)
        self.assertEqual(entry4["status"], "已撤回")

    def test_discoverable_actions(self):
        from app.services.shipment import ShipmentService
        from app.services.carrier import CarrierService
        from app.services.bid import BidService
        from app.services.match import MatchService
        from app.services.dispatch import DispatchService
        from app.services.waybill import WaybillService
        from app.services.tracking import TrackingService
        from app.services.receipt import ReceiptService
        from app.services.incident import IncidentService
        from app.services.settlement import SettlementService
        from app.services.rating import RatingService
        from app.services.route import RouteService
        from app.services.cargo_audit import CargoAuditService
        from app.services.insurance import InsuranceService
        from app.services.contract_ship import ContractShipService
        from app.services.return_goods import ReturnGoodsService
        from app.services.performance import PerformanceService
        from app.services.urge import UrgeService
        from app.services.urge_receipt import UrgeReceiptService

        services = [
            ShipmentService(), CarrierService(), BidService(), MatchService(),
            DispatchService(), WaybillService(), TrackingService(), ReceiptService(),
            IncidentService(), SettlementService(), RatingService(), RouteService(),
            CargoAuditService(), InsuranceService(), ContractShipService(),
            ReturnGoodsService(), PerformanceService(), UrgeService(),
            UrgeReceiptService(),
        ]
        for svc in services:
            self.assertTrue(hasattr(svc, "ACTION_RULES"))
            self.assertTrue(hasattr(svc, "LIST_FIELDS"))
            self.assertTrue(len(svc.LIST_FIELDS) > 3)

    def test_urge_sync_router_endpoints(self):
        """同步路由以可调用对象方式验证：货主复核视图与失败重投接口。"""
        from app.routers import urge_sync
        from app.services.urge import UrgeService
        sent = self._send_urge()
        # GET /api/urge/reconcile/{waybill_id}
        view = urge_sync.reconcile(waybill_id=1)
        self.assertEqual(view["关联运单"], "1")
        self.assertIn(sent["登记编号"], [r["催办编号"] for r in view["提醒明细"]])
        # POST /api/urge/{urge_id}/resend
        result = urge_sync.resend(urge_id=sent["id"])
        self.assertTrue(result.ok)
        self.assertEqual(result.entry["催办次数"], sent["催办次数"])

    def test_intake_contracts_include_new_modules(self):
        """资料登记契约覆盖跟踪节点类型、催办接收方和到站催办回执。"""
        from app.intake_fields import PAYLOADS
        from pydantic import ValidationError
        self.assertIn("urge_receipt", PAYLOADS)
        # 回执必填字段齐全且禁止未知字段。
        model = PAYLOADS["urge_receipt"]
        payload = model(**{
            "催办编号": "URGE-0001", "关联运单": "1",
            "接收方": "快捷货运", "送达结果": "已送达",
        })
        self.assertEqual(payload.model_dump(by_alias=True)["接收方"], "快捷货运")
        with self.assertRaises(ValidationError):
            model(**{"催办编号": "URGE-0001", "未知字段": "无效"})
        # 跟踪契约接受可选节点类型，催办契约接受可选接收方。
        tracking = PAYLOADS["tracking"](**{
            "关联运单": "1", "当前坐标": "武汉", "到达时间": "2026-12-03 15:20",
            "节点类型": "到站",
        })
        self.assertEqual(tracking.model_dump(by_alias=True)["节点类型"], "到站")
        urge = PAYLOADS["urge"](**{
            "被催运单": "1", "催办原因": "在途延迟", "催办次数": "1", "接收方": "快捷货运",
        })
        self.assertEqual(urge.model_dump(by_alias=True)["接收方"], "快捷货运")