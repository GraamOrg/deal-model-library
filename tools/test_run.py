#!/usr/bin/env python3
"""Tests of tools/run.py that need no engine: choosing a scenario, putting the caller's
assumptions over a scenario's own, the tables, and the pool by group.

    python tools/test_run.py
"""
from __future__ import annotations

import csv
import io
import tempfile
import unittest
from pathlib import Path

import run as runner

RUN = {
    "graamflowsRun": 1,
    "calcCollateral": {"assets": [{"assetId": "1"}], "assumptions": {"delinquency": 0.0}},
    "waterfall": {"deal": {"tranches": [{"trancheName": "A", "floaterIndex": "Sofr30Avg"},
                                         {"trancheName": "B"}]},
                  "marketRates": {"Sofr30Avg": [[0.0, 4.0]]}},
    "scenarios": [
        {"name": "walToMaturity 100 PSA",
         "calcCollateral": {"assumptions": {"cpr": 100.0, "cdr": 0.0, "severity": 0.0,
                                            "prepaymentType": "PSA"}}},
        {"name": "walToCall 1.5 ABS",
         "calcCollateral": {"assumptions": {"cpr": 0.0, "prepaymentType": "SMM"},
                            "assetAssumptions": {"1": {"cprVector": [1.0, 2.0], "wac": 5.0}}}},
    ],
}


class Pick(unittest.TestCase):
    def test_by_number_and_by_name(self):
        self.assertEqual(runner.pick(RUN, "2")["name"], "walToCall 1.5 ABS")
        self.assertEqual(runner.pick(RUN, "walToCall 1.5 ABS")["name"], "walToCall 1.5 ABS")
        self.assertEqual(runner.pick(RUN, "waltocall 1.5 abs")["name"], "walToCall 1.5 ABS")

    def test_a_scenario_the_deal_does_not_have_is_refused(self):
        for which in ("0", "3", "walToCall 9 ABS"):
            with self.assertRaises(SystemExit):
                runner.pick(RUN, which)


class Assumptions(unittest.TestCase):
    def test_none_given_leaves_the_scenario_as_printed(self):
        sc = RUN["scenarios"][0]
        out, changed = runner.with_assumptions(RUN, sc, None, None, None, None)
        self.assertIs(out, sc)
        self.assertEqual(changed, [])

    def test_each_one_given_replaces_only_its_own(self):
        sc = RUN["scenarios"][0]
        out, changed = runner.with_assumptions(RUN, sc, None, 2.0, 40.0, None)
        a = out["calcCollateral"]["assumptions"]
        self.assertEqual((a["cdr"], a["severity"]), (2.0, 40.0))
        self.assertEqual((a["cpr"], a["prepaymentType"]), (100.0, "PSA"))  # the scenario's own
        self.assertEqual(a["delinquency"], 0.0)                            # the file's own
        self.assertEqual(changed, ["defaults 2 CDR", "severity 40%"])
        self.assertEqual(sc["calcCollateral"]["assumptions"]["cdr"], 0.0)  # the model is untouched

    def test_a_speed_replaces_the_per_loan_curve(self):
        out, changed = runner.with_assumptions(RUN, RUN["scenarios"][1], 10.0, None, None, None)
        cc = out["calcCollateral"]
        self.assertEqual((cc["assumptions"]["cpr"], cc["assumptions"]["prepaymentType"]), (10.0, "CPR"))
        self.assertEqual(cc["assetAssumptions"]["1"], {"wac": 5.0})
        self.assertEqual(changed, ["prepayment 10 CPR"])

    def test_a_convention_needs_a_speed(self):
        with self.assertRaises(SystemExit):
            runner.with_assumptions(RUN, RUN["scenarios"][0], None, None, None, "PSA")

    def test_an_index_level_goes_over_the_models(self):
        out, changed = runner.with_assumptions(RUN, RUN["scenarios"][0], None, None, None, None,
                                               ["Sofr30Avg=4.5", "Prime=7"])
        self.assertEqual(out["waterfall"]["marketRates"],
                         {"Sofr30Avg": [[0.0, 4.5]], "Prime": [[0.0, 7.0]]})
        self.assertEqual(changed, ["Sofr30Avg 4.5%", "Prime 7%"])
        with self.assertRaises(SystemExit):
            runner.with_assumptions(RUN, RUN["scenarios"][0], None, None, None, None, ["Sofr30Avg"])


class CallOrMaturity(unittest.TestCase):
    CALL = [{"alwaysTrigger": True, "groupNum": 1, "triggerName": "CleanUp"}]
    BOTH = {"graamflowsRun": 1, "waterfall": {"deal": {}}, "scenarios": [
        {"name": "walToMaturity 1 ABS", "basis": "walToMaturity", "waterfall": {}},
        {"name": "walToCall 1 ABS", "basis": "walToCall", "waterfall": {"triggerForecasts": CALL}},
    ]}

    def run_to(self, n, to):
        return runner.with_assumptions(self.BOTH, self.BOTH["scenarios"][n], None, None, None,
                                       None, None, to)

    def test_to_call_takes_the_call_the_model_states(self):
        out, changed = self.run_to(0, "call")
        self.assertEqual(out["waterfall"]["triggerForecasts"], self.CALL)
        self.assertEqual(changed, ["run to call"])

    def test_to_maturity_drops_the_call(self):
        out, changed = self.run_to(1, "maturity")
        self.assertEqual(out["waterfall"]["triggerForecasts"], [])
        self.assertEqual(changed, ["run to maturity"])
        self.assertEqual(self.BOTH["scenarios"][1]["waterfall"]["triggerForecasts"], self.CALL)

    def test_asking_for_what_the_scenario_already_does_changes_nothing_said(self):
        self.assertEqual(self.run_to(1, "call")[1], [])
        self.assertEqual(self.run_to(0, "maturity")[1], [])

    def test_a_model_with_no_call_refuses_to_call(self):
        self.assertIsNone(runner.call_of(RUN))
        with self.assertRaises(SystemExit):
            runner.with_assumptions(RUN, RUN["scenarios"][0], None, None, None, None, None, "call")


class Output(unittest.TestCase):
    RES = {
        "trancheCashflows": {
            "A": [{"period": 1, "cashflowDate": "2026-01-25T00:00:00", "beginBalance": 100.0,
                   "balance": 60.0, "scheduledPrincipal": 30.0, "unscheduledPrincipal": 10.0,
                   "interest": 0.5, "writedown": 0.0, "coupon": 6.0}],
            "B": [{"period": 1, "cashflowDate": "2026-01-25T00:00:00", "beginBalance": 20.0,
                   "balance": 15.0, "scheduledPrincipal": 0.0, "unscheduledPrincipal": 0.0,
                   "interest": 0.1, "writedown": 5.0, "coupon": 7.0, "extra": 1}],
        },
        "summary": {"tranchesSummary": {"A": {"balanceWal": 1.2345, "totalPrincipal": 100.0,
                                              "totalInterest": 3.0, "totalWritedown": 0.0}}},
    }

    def test_the_floating_indices_of_a_deal(self):
        self.assertEqual(runner.indices_of(RUN), ["Sofr30Avg"])

    def test_principal_is_scheduled_plus_unscheduled(self):
        lines = runner.table(self.RES["trancheCashflows"]["A"], runner.CLASS_COLUMNS).splitlines()
        self.assertEqual(lines[1].split(), ["1", "2026-01-25", "100.00", "40.00", "0.50", "0.00",
                                            "60.00", "6.000"])

    def test_summary_has_a_line_per_class(self):
        lines = runner.summary(self.RES).splitlines()
        self.assertEqual(lines[1].split(), ["A", "100.00", "1.234", "100.00", "3.00", "0.00"])
        self.assertEqual(lines[2].split()[:2], ["B", "20.00"])

    def test_csv_carries_every_class_and_every_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flows.csv"
            self.assertEqual(runner.write_csv(path, self.RES), 2)
            rows = list(csv.DictReader(io.StringIO(path.read_text())))
        self.assertEqual([r["class"] for r in rows], ["A", "B"])
        self.assertEqual((rows[0]["extra"], rows[1]["extra"]), ("", "1"))
        self.assertEqual(rows[1]["writedown"], "5.0")


def pool_row(group, period, balance, **more):
    return {"period": period, "cashflowDate": f"2026-{(period - 1) % 12 + 1:02d}-28T00:00:00",
            "groupNum": group, "beginBalance": balance, "balance": balance - 1.0,
            "scheduledPrincipal": 1.0, "unscheduledPrincipal": 0.0, "interest": 0.5, **more}


class Collateral(unittest.TestCase):
    #: The engine numbers periods on from group to group, and may return group 10 before group 2.
    ROWS = [pool_row("1", 1, 50.0), pool_row("1", 2, 49.0), pool_row("10", 3, 70.0),
            pool_row("2", 4, 30.0, subgroup="2A"), pool_row("2", 5, 20.0, subgroup="2B"),
            pool_row("3:X", 6, 900.0)]
    PAID = [pool_row("3", 1, 9.0)]
    #: Group 3 holds classes of two deals: the engine states its whole flow beside each of them.
    RES = {"underlyingCashflows": [
        {"holder": "P", "groupNum": "3", "dealName": "X", "collateralGroups": {"1": "3:X"},
         "holdings": [{"class": "A", "fraction": 0.25}, {"class": "B", "fraction": 1}],
         "groupCollateral": PAID},
        {"holder": "P", "groupNum": "3", "dealName": "Y", "collateralGroups": {},
         "holdings": [{"class": "C", "fraction": 0.5}], "groupCollateral": PAID},
        {"holder": "Y", "groupNum": "1", "dealName": "Z", "collateralGroups": {},
         "holdings": [{"class": "D", "fraction": 1}], "groupCollateral": [pool_row("1", 1, 5.0)]},
    ]}

    def pools(self, group=None):
        return runner.choose(runner.pools_of(self.ROWS, self.RES, "P"), group)

    def test_each_groups_rows_stand_together_in_group_order(self):
        self.assertEqual([(p.group, p.subgroup, len(p.rows)) for p in self.pools()],
                         [("1", "", 2), ("2", "2A", 1), ("2", "2B", 1), ("3", "", 1), ("10", "", 1)])

    def test_periods_count_from_one_in_every_pool(self):
        self.assertEqual([[r["period"] for r in p.rows] for p in self.pools()],
                         [[1, 2], [1], [1], [1], [1]])
        self.assertEqual(self.ROWS[2]["period"], 3)  # the engine's rows are untouched

    def test_a_group_holding_classes_shows_what_they_pay_it_once(self):
        [pool] = self.pools("3")
        self.assertEqual([r["beginBalance"] for r in pool.rows], [9.0])
        self.assertEqual(pool.title(), "group 3: 25% of X class A; 100% of X class B; 50% of Y class C")

    def test_the_loans_behind_a_held_class_print_only_when_named(self):
        self.assertNotIn("3:X", [p.group for p in self.pools()])
        [pool] = self.pools("3:x")
        self.assertEqual(pool.rows[0]["beginBalance"], 900.0)
        self.assertIn("in full", pool.title())

    def test_one_group_is_picked_with_all_its_subgroups(self):
        self.assertEqual([p.subgroup for p in self.pools("2")], ["2A", "2B"])
        self.assertEqual(self.pools("7"), [])

    def test_every_row_states_its_group(self):
        lines = runner.collateral(self.pools("2")).splitlines()
        self.assertEqual(lines[0], "group 2, subgroup 2A")
        self.assertEqual(lines[1].split()[:3], ["group", "subgroup", "period"])
        self.assertEqual(lines[2].split()[:4], ["2", "2A", "1", "2026-04-28"])

    def test_a_single_pool_prints_as_a_plain_table(self):
        pools = runner.pools_of(self.ROWS[:2], {}, "P")
        self.assertEqual(runner.collateral(pools), runner.table(self.ROWS[:2], runner.POOL_COLUMNS))
        self.assertTrue(runner.collateral(pools, picked=True).startswith("group 1\ngroup  period"))

    def test_the_csv_names_the_group_of_every_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pool.csv"
            self.assertEqual(runner.write_pool_csv(path, self.pools()), 6)
            rows = list(csv.DictReader(io.StringIO(path.read_text())))
        self.assertEqual([(r["group"], r["subgroup"], r["held_deals"]) for r in rows],
                         [("1", "", ""), ("1", "", ""), ("2", "2A", ""), ("2", "2B", ""),
                          ("3", "", "X; Y"), ("10", "", "")])
        self.assertNotIn("groupNum", rows[0])

    def test_it_says_when_the_pool_outlives_the_classes(self):
        pools = runner.pools_of(self.ROWS[:2], {}, "P")  # January and February
        self.assertEqual(runner.unpaid_after(pools, {"A": [{"cashflowDate": "2026-01-25T00:00:00"}]}),
                         "2026-01-25")
        self.assertIsNone(runner.unpaid_after(pools, {"A": [{"cashflowDate": "2026-02-20T00:00:00"}],
                                                      "R": []}))


class Recorded(unittest.TestCase):
    def test_the_pool_kept_is_the_one_posted_to_the_waterfall(self):
        """After the gate's subgroups and adjustments, not as first projected."""
        def post(engine, route, body):
            if route == "CalcCollateral":
                return {"cashflows": [pool_row("2A", 1, 50.0)]}
            return {}

        real, runner.gate.Engine.post = runner.gate.Engine.post, post
        try:
            engine = runner.Recorder("http://none")
            runner.gate.run_scenario(engine, {"collateralSubgroups": {"2A": "2"}}, {
                "collateralAdjustments": [{"row": 0, "add": {"interest": 1.0}}]})
        finally:
            runner.gate.Engine.post = real
        [row] = engine.collateral
        self.assertEqual((row["groupNum"], row["subgroup"], row["interest"]), ("2", "2A", 1.5))


if __name__ == "__main__":
    unittest.main()
