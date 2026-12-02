import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import recovery_desk as desk  # noqa: E402


class RecoveryDeskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.simulation = desk.run_scenario(ROOT / "desk_scenario.json")
        cls.cases = {case["case_id"]: case for case in cls.simulation["cases"]}

    def order(self, case_id, order_id):
        return next(
            order
            for order in self.cases[case_id]["orders"]
            if order["order_id"] == order_id
        )

    @staticmethod
    def step(order_result, service, operation):
        return next(
            step
            for step in order_result["steps"]
            if step["service_id"] == service and step["operation"] == operation
        )

    def test_evidence_data_gate(self):
        gate = self.simulation["evidence"]["gates"]["water_pickup_reconciliation"]
        self.assertTrue(gate["ok"])
        self.assertEqual(gate["water_ready_crates"], 12)
        self.assertEqual(gate["collected_water_units"], 2)

    def test_normal_water_before_dispatch_and_two_benches(self):
        order = self.order("normal-two-lines", "O-NORMAL")
        self.assertTrue(order["accepted"])
        water_start = self.step(order, "water", "media_wait")["start_tick"]
        water_end = self.step(order, "water", "load")["end_tick"]
        dispatch_start = self.step(order, "dispatch", "media_wait")["start_tick"]
        dispatch_end = self.step(order, "dispatch", "load")["end_tick"]
        self.assertEqual((water_start, water_end), (0, 6))
        self.assertEqual((dispatch_start, dispatch_end), (6, 15))
        self.assertEqual(
            {plan["resource_id"] for plan in order["task_plans"]}, {"B1", "B2"}
        )
        self.assertLessEqual(dispatch_end, order["guarantees"][0]["deadline_tick"])

    def test_missing_dependency_blocks_dispatch_even_when_cabinet_ready(self):
        case = self.cases["missing-water-dependency"]
        order = self.order("missing-water-dependency", "O-MISSING-DISPATCH")
        self.assertFalse(order["accepted"])
        self.assertIn(
            "DEPENDENCY_MISSING",
            [blocker["code"] for blocker in order["blockers"]],
        )
        self.assertEqual(case["equipment"]["CAB-LOAD"]["status"], "available")
        self.assertEqual(order["steps"], [])

    def test_resource_conflict_does_not_reissue_ten_oclock(self):
        order = self.order("resource-conflict", "O-CONFLICT-NEW")
        self.assertFalse(order["accepted"])
        self.assertEqual(order["guarantees"], [])
        blocker = order["blockers"][0]
        self.assertEqual(blocker["code"], "NO_FEASIBLE_CONTINUOUS_WINDOW")
        self.assertEqual(blocker["alternative_earliest_end_tick"], 39)
        legacy = self.cases["resource-conflict"]["fixed_occupancy"][0]
        self.assertEqual((legacy["start_tick"], legacy["end_tick"]), (0, 24))

    def test_reserved_window_is_not_lent_to_phased_customer(self):
        holder = self.order("reserved-no-lending", "O-RESERVED-HOLDER")
        borrower = self.order("reserved-no-lending", "O-LEND-PHASED")
        self.assertTrue(holder["accepted"])
        self.assertEqual(
            holder["guarantees"][0]["exclusive_hold_until_tick"], 24
        )
        self.assertFalse(borrower["accepted"])
        self.assertIn(
            "NO_FEASIBLE_PHASE_WINDOW",
            [blocker["code"] for blocker in borrower["blockers"]],
        )

    def test_carrier_and_station_timelines(self):
        carrier = self.order("carrier-station-ok", "O-CARRIER-CONT")
        station = self.order("carrier-station-ok", "O-STATION-PHASED")

        self.assertTrue(carrier["accepted"])
        self.assertEqual(
            self.step(carrier, "water", "media_wait")["start_tick"], 8
        )
        self.assertEqual(self.step(carrier, "water", "load")["end_tick"], 14)
        self.assertEqual(
            self.step(carrier, "dispatch", "media_wait")["start_tick"], 14
        )
        self.assertEqual(self.step(carrier, "dispatch", "load")["end_tick"], 23)
        self.assertEqual(
            carrier["guarantees"][0]["proven_end_at"],
            "2026-12-02T09:55+08:00",
        )

        self.assertTrue(station["accepted"])
        self.assertEqual(
            self.step(station, "water", "media_wait")["start_tick"], 0
        )
        self.assertEqual(self.step(station, "water", "load")["end_tick"], 6)
        self.assertEqual(
            self.step(station, "dispatch", "media_wait")["start_tick"], 24
        )
        self.assertEqual(self.step(station, "dispatch", "load")["end_tick"], 33)

    def test_contention_identifies_station_first_window_shortage(self):
        carrier = self.order("carrier-station-contention", "O-CARRIER-CONT")
        station = self.order("carrier-station-contention", "O-STATION-PHASED")
        self.assertTrue(carrier["accepted"])
        self.assertFalse(station["accepted"])
        codes = [blocker["code"] for blocker in station["blockers"]]
        self.assertIn("NO_FEASIBLE_PHASE_WINDOW", codes)
        self.assertIn("DEPENDENCY_UNMET", codes)

    def test_entitlement_admission_gate(self):
        case = self.cases["entitlement-gate"]
        codes = {
            blocker["code"]
            for order in case["orders"]
            for blocker in order["blockers"]
        }
        self.assertIn("PHASED_CUSTOMER_NOT_ADMITTED", codes)
        self.assertIn("CONTINUOUS_WINDOW_REQUIRES_RESERVED", codes)


if __name__ == "__main__":
    unittest.main()
