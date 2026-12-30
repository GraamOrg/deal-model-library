"""classWalDefinitions: one class's WAL as its supplement defines it (docs/gate.md)."""
import unittest

import gate


def run(stated, principal=("ZA",)):
    step = {"type": "ACCRETING_PASS_THROUGH", "principalClasses": list(principal)}
    deal = {"unifiedWaterfall": {"steps": [], "groups": [{"steps": [step]}]}}
    return {"waterfall": {"deal": deal}, "classWalDefinitions": stated}


class ClassWal(unittest.TestCase):
    def test_only_a_class_an_accreting_step_pays_may_be_named(self):
        self.assertEqual(gate.class_wal_problems(run({"ZA": "net-reduction"})), [])
        self.assertEqual(gate.class_wal_problems({}), [])
        self.assertIn("no ACCRETING", gate.class_wal_problems(run({"A": "net-reduction"}))[0])
        self.assertIn("not one of", gate.class_wal_problems(run({"ZA": "paid"}))[0])

    def test_an_exchange_class_made_with_one_may_be_named(self):
        made = run({"ZY": "net-reduction"}, principal=("CZ",))
        deal = made["waterfall"]["deal"]
        shares = [{"trancheName": "CZ", "shareAmount": 1.0}, {"trancheName": "GZ", "shareAmount": 2.0}]
        deal["exchangeShares"] = [{"exchangeTranche": "ZY", "shares": shares}]
        self.assertEqual(gate.class_wal_problems(made), [])
        # One made of other classes alone keeps the engine's.
        deal["exchangeShares"][0]["shares"] = shares[1:]
        self.assertIn("no ACCRETING", gate.class_wal_problems(made)[0])

    def test_growth_is_no_reduction(self):
        # Grows from 100 to 110 in a year, then is paid off in the second.
        cfs = [
            {"cashflowDate": "2019-01-20", "beginBalance": 100.0, "balance": 110.0},
            {"cashflowDate": "2020-01-20", "beginBalance": 110.0, "balance": 0.0},
        ]
        self.assertAlmostEqual(gate.net_reduction_wal(cfs, "2018-01-20"), 2.0)


if __name__ == "__main__":
    unittest.main()
