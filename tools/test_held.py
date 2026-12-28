#!/usr/bin/env python3
"""tools/held.py on a small deal: `python3 tools/test_held.py` (tools/ci.sh runs it)."""
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import held


def step(kind, group, *classes, schedule=None):
    return {"type": kind, "groupNum": group, "structure": [{"tranche": c} for c in classes],
            **({"scheduleVariable": schedule} if schedule else {})}


def tranche(name, group, balance, **more):
    return {"trancheName": name, "groupNum": str(group), "originalBalance": balance,
            "firstPayDate": "2021-07-25", "firstSettleDate": "2021-06-01", "payDelay": 24,
            "payDay": 25, **more}


CHILD = {
    "dealName": "HELD", "closingDate": "2021-06-30", "cutoffDate": "2021-06-01",
    "firstPaymentDate": "2021-07-25", "groupFirstPayDates": {"1": "2021-07-25"},
    "tranches": [
        tranche("A", 1, 50.0), tranche("Z", 1, 50.0),
        tranche("DA", 3, 100.0), tranche("DV", 3, 20.0),
        tranche("IA", 3, 60.0, notionalReference="GROUP_3"),
        tranche("DM", 3, 120.0), tranche("AM", 1, 50.0), tranche("R", 1, 0.0),
    ],
    "exchangeShares": [
        {"exchangeTranche": "DM", "shares": [{"trancheName": "DA", "shareAmount": 100.0},
                                             {"trancheName": "DV", "shareAmount": 20.0}]},
        {"exchangeTranche": "AM", "shares": [{"trancheName": "A", "shareAmount": 50.0}]},
    ],
    # Numbered as the document numbers its groups: S3 is of engine group 3, whatever it says.
    "scheduledVariables": [{"groupNum": 3, "variableName": "S1"}, {"groupNum": 7, "variableName": "S3"}],
    "triggers": [],
    "unifiedWaterfall": {
        "steps": [step("INTEREST", 1, "A", "Z"), step("ACCRUAL", 1, "Z", schedule="S1")],
        "groups": [
            {"groupNum": "2", "steps": [step("INTEREST", 2, "B")]},
            {"groupNum": "3", "steps": [step("INTEREST", 3, "DA", "IA"), step("PRINCIPAL", 3, "DV", "DA", schedule="S3")]},
        ],
        "executionOrder": ["INTEREST", "PRINCIPAL", "ACCRUAL", "RESERVE"],
    },
}
POINTER = {
    "model": "agency/cmo/fannie/2021/HELD", "factorMonth": "2024-06",
    "collateralGroups": {"3": "2021-041:1"},
    "currentBalances": {"DA": 70.0, "DV": 0.0, "IA": 42.0},
    "holdings": [{"class": "DA", "fraction": 0.5}],
}


class Held(unittest.TestCase):
    def cut(self, **more):
        return held.cut(CHILD, {**POINTER, **more}, "2024-08-25", "2024-07-30", "2024-07-01")

    def test_only_the_held_group_runs_and_heads_the_waterfall(self):
        d = self.cut()
        self.assertEqual([t["trancheName"] for t in d["tranches"]], ["DA", "DV", "IA"])
        wf = d["unifiedWaterfall"]
        self.assertEqual([(s["type"], s["groupNum"]) for s in wf["steps"]],
                         [("INTEREST", 1), ("PRINCIPAL", 1)])
        self.assertEqual(wf["groups"], [])
        self.assertEqual(wf["executionOrder"], ["INTEREST", "PRINCIPAL", "RESERVE"])
        self.assertEqual(d["exchangeShares"], [])
        # The group's number keeps the type the model writes it in: the engine reads a number here.
        self.assertEqual([v["variableName"] for v in d["scheduledVariables"]], ["S3"])
        self.assertEqual(d["tranches"][2]["notionalReference"], "GROUP_1")

    def test_it_pays_first_on_the_parents_date_and_keeps_its_original_balances(self):
        d = self.cut()
        self.assertEqual(d["firstPaymentDate"], "2024-08-25")
        self.assertEqual({t["firstPayDate"] for t in d["tranches"]}, {"2024-08-25"})
        # 30 days, ended 24 days before August 25.
        self.assertEqual({t["firstSettleDate"] for t in d["tranches"]}, {"2024-07-01"})
        self.assertEqual(d["tranches"][0]["originalBalance"], 100.0)
        self.assertNotIn("groupFirstPayDates", d)

    def test_an_exchange_class_is_run_only_when_its_balance_is_stated(self):
        d = self.cut(currentBalances={**POINTER["currentBalances"], "DM": 70.0})
        self.assertEqual([x["exchangeTranche"] for x in d["exchangeShares"]], ["DM"])

    def test_a_class_the_waterfall_pays_must_state_its_balance(self):
        with self.assertRaisesRegex(held.PointerError, "no balance for class DV"):
            self.cut(currentBalances={"DA": 70.0, "IA": 42.0})

    def test_a_group_or_class_the_model_does_not_have_is_refused(self):
        with self.assertRaisesRegex(held.PointerError, "runs no group 9"):
            self.cut(collateralGroups={"9": "x"})
        with self.assertRaisesRegex(held.PointerError, "states no class Q"):
            self.cut(currentBalances={**POINTER["currentBalances"], "Q": 1.0})

    def test_resolving_checks_the_model_it_was_tied_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / POINTER["model"]
            folder.mkdir(parents=True)
            text = json.dumps({"waterfall": {"deal": CHILD}, "scenarios": [{}]})
            (folder / "run.json").write_text(text)
            pointer = {**POINTER, "modelSha256": hashlib.sha256(text.encode()).hexdigest()}
            parent = {"firstPaymentDate": "2024-08-25", "closingDate": "2024-07-30",
                      "cutoffDate": "2024-07-01",
                      "unifiedWaterfall": {"steps": [], "underlying": [pointer]}}
            before = copy.deepcopy(parent)
            entry = held.resolve(parent, Path(tmp))["unifiedWaterfall"]["underlying"][0]
            self.assertEqual(set(entry), {"deal", "collateralGroups", "currentBalances", "holdings"})
            self.assertEqual(entry["collateralGroups"], {"1": "2021-041:1"})
            self.assertEqual(parent, before)
            run = {"waterfall": {"deal": parent}}
            self.assertEqual(held.problems(run, [POINTER["model"]], Path(tmp)), [])
            self.assertIn("not in the manifest", held.problems(run, [], Path(tmp))[0])
            (folder / "run.json").write_text(text + " ")
            with self.assertRaisesRegex(held.PointerError, "has changed"):
                held.resolve(parent, Path(tmp))
            self.assertIn("has changed", held.problems(run, [POINTER["model"]], Path(tmp))[0])

    def test_a_held_models_scenarios_may_differ_only_in_what_they_say_of_the_tables(self):
        def resolve(*deals):
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp) / POINTER["model"]
                folder.mkdir(parents=True)
                text = json.dumps({"waterfall": {}, "scenarios": [{"waterfall": {"deal": d}} for d in deals]})
                (folder / "run.json").write_text(text)
                pointer = {**POINTER, "modelSha256": hashlib.sha256(text.encode()).hexdigest()}
                return held.resolve({"firstPaymentDate": "2024-08-25", "closingDate": "2024-07-30",
                                     "cutoffDate": "2024-07-01",
                                     "unifiedWaterfall": {"steps": [], "underlying": [pointer]}}, Path(tmp))
        psa = {**CHILD, "walScenarios": {"prepayConvention": "PSA"}}
        cpr = {**CHILD, "walScenarios": {"prepayConvention": "CPR"}}
        entry = resolve(psa, cpr)["unifiedWaterfall"]["underlying"][0]
        self.assertNotIn("walScenarios", entry["deal"])
        with self.assertRaisesRegex(held.PointerError, "not one deal"):
            resolve(psa, {**CHILD, "triggers": [{"triggerName": "X"}]})

    def test_a_held_group_paid_by_subgroup_runs_on_its_own_subgroup_names(self):
        # The parent's rows state each subgroup by the held deal's name for it ("3A").
        child = copy.deepcopy(CHILD)
        child["collateralSubgroups"] = {"3A": "3", "3B": "3"}
        next(t for t in child["tranches"] if t["trancheName"] == "IA")["notionalReference"] = "SUBGROUP_3A"
        deal = held.cut(child, POINTER, "2024-08-25", "2024-07-30", "2024-07-01")
        ia = next(t for t in deal["tranches"] if t["trancheName"] == "IA")
        self.assertEqual((ia["groupNum"], ia["notionalReference"]), ("1", "SUBGROUP_3A"))
        self.assertNotIn("collateralSubgroups", deal)

    def test_a_held_libor_class_is_on_its_replacement_after_june_2023(self):
        child = copy.deepcopy(CHILD)
        by = {t["trancheName"]: t for t in child["tranches"]}
        by["IA"].update(couponType="Formula", floaterIndex="Libor1M", floaterSpread=615.0, resetSlope=-1.0,
                        couponFormula="MIN(MAX(6.15 + -1 * libor_1m, 0), 6.15)")
        def ia(model, closing):
            deal = held.cut(child, {**POINTER, "model": model}, "2024-08-25", closing, "2024-07-01")
            return next(t for t in deal["tranches"] if t["trancheName"] == "IA")
        t = ia("agency/cmo/fannie/2021/HELD", "2024-07-30")
        self.assertEqual((t["floaterIndex"], t["floaterSpread"]), ("Sofr30Avg", 603.552))
        self.assertEqual(t["couponFormula"], "MIN(MAX(6.15 + -1 * (sofr_30avg + 0.11448), 0), 6.15)")
        self.assertEqual(ia("agency/cmo/ginnie/2021/HELD", "2023-07-28")["floaterIndex"], "TermSofr1M")
        # Before, it is on LIBOR as printed; a tenor with no replacement here is refused after.
        self.assertEqual(ia("agency/cmo/fannie/2021/HELD", "2023-06-30"), by["IA"] | {
            k: ia("agency/cmo/fannie/2021/HELD", "2023-06-30")[k] for k in ("groupNum", "firstPayDate",
                                                                           "firstSettleDate", "notionalReference")})
        by["IA"].update(floaterIndex="Libor12M", couponFormula="libor_12m")
        with self.assertRaises(held.PointerError):
            ia("agency/cmo/fannie/2021/HELD", "2024-07-30")

    def test_a_held_deal_that_holds_one_is_run_with_it_on_the_parents_month(self):
        # A chain: MIDDLE's group 1 holds HELD's DA; the parent holds MIDDLE's MA.
        with tempfile.TemporaryDirectory() as tmp:
            deals = Path(tmp).resolve()
            def put(name, deal):
                text = json.dumps({"waterfall": {"deal": deal}}).encode()
                folder = deals / f"agency/cmo/fannie/2021/{name}"
                folder.mkdir(parents=True)
                (folder / "run.json").write_bytes(text)
                return hashlib.sha256(text).hexdigest()
            own = {**POINTER, "modelSha256": put("HELD", CHILD)}
            middle = {
                "dealName": "MIDDLE", "closingDate": "2022-06-30", "cutoffDate": "2022-06-01",
                "firstPaymentDate": "2022-07-25", "tranches": [tranche("MA", 1, 50.0)],
                "unifiedWaterfall": {"steps": [step("PRINCIPAL", 1, "MA")], "groups": [], "underlying": [own]},
            }
            sha = put("MIDDLE", middle)
            now = {**own, "factorMonth": "2025-01", "currentBalances": {"DA": 40.0, "DV": 0.0, "IA": 24.0}}
            def parent(*below):
                pointer = {"model": "agency/cmo/fannie/2021/MIDDLE", "modelSha256": sha, "factorMonth": "2025-01",
                           "collateralGroups": {}, "currentBalances": {"MA": 20.0},
                           "holdings": [{"class": "MA", "fraction": 1.0}], "underlying": {"1": list(below)}}
                return {"closingDate": "2025-02-28", "cutoffDate": "2025-02-01", "firstPaymentDate": "2025-03-25",
                        "unifiedWaterfall": {"steps": [], "underlying": [pointer]}}
            (e,) = held.entries(held.resolve(parent(now), deals))
            self.assertEqual((e["deal"]["dealName"], e["collateralGroups"]), ("MIDDLE", {}))
            (below,) = held.entries(e["deal"])
            self.assertEqual((below["deal"]["dealName"], below["currentBalances"]["DA"]), ("HELD", 40.0))
            self.assertEqual(below["deal"]["firstPaymentDate"], "2025-03-25")
            self.assertEqual(below["collateralGroups"], {"1": "2021-041:1"})
            self.assertEqual(held.problems({"waterfall": {"deal": parent(now)}},
                                           ["agency/cmo/fannie/2021/MIDDLE"], deals),
                             ["held deal agency/cmo/fannie/2021/HELD is not in the manifest's underlying list"])
            # What the middle deal holds is its own model's to say.
            for wrong in ((), ({**now, "holdings": [{"class": "DA", "fraction": 1.0}]},)):
                with self.assertRaises(held.PointerError):
                    held.resolve(parent(*wrong), deals)

    def test_a_pointer_outside_the_library_is_refused(self):
        with self.assertRaisesRegex(held.PointerError, "not in the library"):
            held.model_file({"model": "../../etc"})


if __name__ == "__main__":
    unittest.main()
