#!/usr/bin/env python3
"""Tests of tools/run.py that need no engine: choosing a scenario, putting the caller's
assumptions over a scenario's own, and the tables.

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


if __name__ == "__main__":
    unittest.main()
