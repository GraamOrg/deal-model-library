#!/usr/bin/env python3
"""Build a graam-flows run file for an auto loan trust from facts read off its prospectus.

Deterministic, no model. The prospectus prints the hypothetical pools (rep lines) its weighted
average life tables were run on, so the pool here is exactly those lines; every printed ABS speed
is a test.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path


def d(s):
    return dt.date.fromisoformat(s)


def month_end(y, m):
    nxt = dt.date(y + m // 12, m % 12 + 1, 1)
    return nxt - dt.timedelta(days=1)


def add_months(day: dt.date, n: int) -> dt.date:
    y, m = divmod(day.month - 1 + n, 12)
    return month_end(day.year + y, m + 1)


# Engine releases before the OC target forms (afterPaidInFull, capAmt, subtractAmt, minimumAmt).
OC_FORMS_TOO_OLD = {"2026.12.21-d81177a", "2026.12.23-3b777c1"}


def _engine_pin() -> str:
    """The engine release gate.yaml pins (the library root is two folders up)."""
    gy = Path(__file__).resolve().parents[2] / "gate.yaml"
    m = re.search(r"^\s*version:\s*(\S+)", gy.read_text(), re.M) if gy.exists() else None
    return m.group(1) if m else ""


def build_run(f: dict) -> dict:
    cut = d(f["cutoff"])
    proj = month_end(cut.year, cut.month)  # the first collection period ends with the cutoff month
    # When the first distribution date is k > 1 months after the first payment month of the
    # hypothetical pools (Ally: payments from February, first distribution in April), the first
    # distribution carries k collection months. The engine's Fold policy folds collateral rows
    # dated before the first distribution date into it, and rows are dated from the projection
    # date, so the projection date moves to the end of the month before the first distribution.
    fd0 = d(f["first_dist"])
    lease = f.get("lease_schedule")
    first_month = lease["first_month"] if lease else min(r[2] for r in f["replines"])
    fy, fm = map(int, first_month.split("-"))
    if lease:
        # A lease pool's schedule starts with the collection period the cutoff opens (cutoff January
        # 1: January's payments), so the projection date is the end of the month before.
        proj = add_months(dt.date(fy, fm, 1), -1)
    k = (fd0.year - fy) * 12 + fd0.month - fm
    fold = k > 1
    if fold:
        proj = add_months(dt.date(fd0.year, fd0.month, 1), -1)
    assets = []
    if lease:
        # A lease pool is its securitization value: the leases' remaining base monthly payments and
        # base residual values discounted at one rate. One asset whose balance is that value, whose
        # coupon is the rate and whose stated payments are the printed schedule's (payments plus
        # residuals) pays exactly the printed cash, and its balance follows the printed
        # securitization value; a prepaid lease returns its remaining value.
        cash, seas = lease["cash"], int(lease["seasoning"])
        first_end = month_end(fy, fm)
        assets.append({
            "assetName": "Lease pool", "assetId": "1", "groupNum": "1", "interestRateType": "FRM",
            "originalDate": add_months(first_end, -(seas + 1)).isoformat(),
            "originalBalance": lease["balance"], "currentBalance": lease["balance"],
            "originalInterestRate": lease["rate"], "currentInterestRate": lease["rate"],
            "originalAmortizationTerm": len(cash) + seas, "serviceFee": 0.0, "dayCount": "30/360",
            "scheduledPayments": [round(c, 2) for c in cash],
        })
    for i, (bal, apr, first_pay, orig, rem) in enumerate([] if lease else f["replines"], 1):
        y, m = map(int, first_pay.split("-"))
        nxt = month_end(y, m)
        age = orig - rem
        # Seasoning as of the first scheduled payment: payment number (age + 1) falls on `nxt`.
        orig_date = add_months(nxt, -(age + 1))
        # The engine's level payment is the original balance's over the original term. The
        # prospectus has each line's payment amortize its cutoff balance over its remaining term,
        # which is the same payment when the original balance is the one that amortizes to the
        # cutoff balance after `age` payments.
        r = apr / 1200.0
        # A 0% APR line amortizes straight-line.
        factor = ((1 + r) ** orig - (1 + r) ** age) / ((1 + r) ** orig - 1) if r else (orig - age) / orig
        orig_bal = round(bal / factor, 2)
        asset = {
            "assetName": f"Pool {i}", "assetId": str(i), "groupNum": "1", "interestRateType": "FRM",
            "originalDate": orig_date.isoformat(), "originalBalance": orig_bal, "currentBalance": bal,
            "originalInterestRate": apr, "currentInterestRate": apr,
            "originalAmortizationTerm": orig, "serviceFee": 0.0, "dayCount": "30/360",
        }
        # A line whose first scheduled payment is `lag` months after the pool's first payment month
        # (Hyundai: May and June 2026 lines) pays its interest only until then, and then the level
        # payment that amortizes its cutoff balance over its remaining term, as stated payments.
        lag = (y - fy) * 12 + m - fm
        if lag > 0:
            level = bal * r / (1 - (1 + r) ** -rem) if r else bal / rem
            asset["scheduledPayments"] = [round(bal * r, 6)] * lag + [round(level, 6)] * rem
        # A pool measured at a discounted balance (Ally: the "Receivables Principal Balance" is "the
        # present value of the scheduled monthly payments on the receivable ... discounted ... at
        # the greater of the Discount Rate or the APR"): a line whose APR is under the rate is the
        # PV of its level payments at the rate, and an asset whose balance is that PV, whose coupon
        # is the rate and whose stated payments are the line's pays exactly the line's scheduled
        # cash while its balance stays the PV of what remains, at any speed. The pool, the OC
        # target and reserve on the initial pool, the certificate and the clean-up call are then
        # all on the discounted balance, as the documents state them. A line at or above the rate
        # is its face. Two simplifications, both under the tables' print (13 Ally deals tie with
        # every WAL within 0.011 years): a prepaid line returns its PV, not its face, and the
        # servicing fee, stated on the face amount, is taken on the discounted pool.
        dr = f.get("discount_rate")
        if dr and dr > apr:
            level = bal * r / (1 - (1 + r) ** -rem) if r else bal / rem
            pays = [bal * r] * max(lag, 0) + [level] * rem
            j = dr / 1200.0
            pv = sum(p / (1 + j) ** (t + 1) for t, p in enumerate(pays))
            asset.update(originalBalance=round(pv, 2), currentBalance=round(pv, 2),
                         originalInterestRate=dr, currentInterestRate=dr,
                         scheduledPayments=[round(p, 6) for p in pays])
        assets.append(asset)
    pool = round(sum(a["currentBalance"] for a in assets), 2)
    names = [c["name"] for c in f["classes"]]
    tranches = []
    fd_ = d(f["first_dist"])
    for order, c in enumerate(f["classes"]):
        coupon = {"couponType": "Fixed", "fixedCoupon": c["rate"]}
        if c.get("rate_step"):
            # A coupon the tables assume steps on a payment date ("0.00% through and including the
            # interest accrual period for the twentieth payment date following the closing date and
            # 4.59% for each subsequent interest accrual period"): `rate` through payment date n,
            # then rate_step.rate. The engine evaluates a class's coupon formula on each payment date.
            n = int(c["rate_step"]["through_payment"])
            y, m = divmod(fd_.year * 12 + fd_.month - 1 + n - 1, 12)
            last = y * 12 + m + 1
            coupon = {"couponType": "Formula", "fixedCoupon": c["rate"],
                      "couponFormula": f"(curr_year * 12 + curr_month) <= {last} ? {c['rate']} : {c['rate_step']['rate']}"}
        tranches.append({
            "trancheName": c["name"], "classReference": c["name"], "groupNum": "1",
            "originalBalance": c["balance"], **coupon,
            "trancheType": "Offered", "cashflowType": "PI", "kind": "funded_note",
            "firstPayDate": f["first_dist"], "payDay": f["pay_day"], "payDelay": 0,
            "dayCount": c["dayCount"], "subordinationOrder": order,
        })
    notes = sum(c["balance"] for c in f["classes"])
    tranches.append({
        "trancheName": "RESERVE", "classReference": "RESERVE", "groupNum": "1",
        "originalBalance": round(pool * f["reserve_pct_cutoff"] / 100, 2), "couponType": "None",
        "trancheType": "CapFundsReserve", "cashflowType": "Reserve", "kind": "reserve",
        "firstPayDate": f["first_dist"], "payDay": f["pay_day"], "payDelay": 0, "dayCount": "30/360",
        "subordinationOrder": len(names) + 1,
        "reserveConfig": {"targetPct": f["reserve_pct_cutoff"] / 100, "targetBase": "CutoffPoolBalance",
                          "cutoffPoolBalance": pool, "capAtNoteBalance": True},
    })
    tranches.append({
        "trancheName": "CERTIFICATE", "classReference": "CERTIFICATE", "groupNum": "1",
        "originalBalance": round(pool - notes, 2), "couponType": "None", "trancheType": "Certificate",
        "cashflowType": "PI", "kind": "certificate", "firstPayDate": f["first_dist"],
        "payDay": f["pay_day"], "payDelay": 0, "dayCount": "30/360", "subordinationOrder": len(names),
    })
    seq = lambda xs: {"type": "SEQ", "children": [{"type": "SINGLE", "tranche": x} for x in xs]}

    def grouped(key: str, extra: list[str] = ()) -> dict:
        """Classes in priority, those sharing a `key` value (e.g. A-2a and A-2b) pro rata."""
        kids, seen = [], {}
        for c in f["classes"]:
            g = c.get(key)
            if g is None:
                kids.append({"type": "SINGLE", "tranche": c["name"]})
            elif g in seen:
                seen[g]["tranches"].append(c["name"])
            else:
                seen[g] = {"type": "PRORATA", "tranches": [c["name"]]}
                kids.append(seen[g])
        kids += [{"type": "SINGLE", "tranche": x} for x in extra]
        return {"type": "SEQ", "children": kids}
    fd = d(f["first_dist"])
    first_frac = f.get("first_period_servicing_days")
    # An administration fee charged on the same balance as the servicing fee (SDART: 0.05%) rides
    # in the same expense line.
    # A fee that is the greater of a share and a dollar amount ("the greater of (i) the product of
    # (1) 0.02%, (2) one-twelfth and (3) the Pool Balance as of the opening of business on the first
    # day of the related Collection Period ... and (ii) $4,000", Bridgecrest's standby servicer;
    # Harley's indenture trustee, 0.00225% and $200.00) is its own expense line: MAX of the two.
    admin_floor = f.get("admin_floor_amt")
    if admin_floor is not None and not f.get("admin_pct"):
        raise ValueError("admin_floor_amt is the least of the admin_pct fee: state admin_pct "
                         "(a dollar fee alone is other_fees)")
    serv_pct = f["servicing_pct"] + (f.get("admin_pct", 0.0) if admin_floor is None else 0.0)
    serv = f"begin_balance * {serv_pct / 100:.6f} * " + (
        f"((curr_year == {fd.year} && curr_month == {fd.month}) ? {first_frac}.0 / 360 : 1.0 / 12)"
        if first_frac else "1.0 / 12")
    floored = []
    if admin_floor is not None:
        floored = [{"expenseName": "FlooredFee", "groupNum": 1,
                    "formula": f"MAX(begin_balance * {f['admin_pct'] / 100:.8f} * 1.0 / 12, {float(admin_floor)})",
                    "description": f"The greater of 1/12 of {f['admin_pct']}% of the Pool Balance "
                                   f"and ${admin_floor:,} a month"}]
    # Overcollateralization target: a share of the current pool (or of the cutoff pool, when the
    # prospectus fixes it there), with a floor, and the yield supplement OC schedule when printed.
    floor = f.get("oc_floor_amt")
    if floor is None:
        floor = round(pool * f.get("oc_floor_pct_cutoff", 0.0) / 100, 2)
    # "max": the larger of the share and the floor (Exeter, CarMax); "sum_of": the share of the
    # current pool plus the floor (SDART: 10.15% of the pool plus 2.00% of the cutoff pool).
    new_forms = [k for k in ("oc_after_paid", "oc_minus_reserve", "oc_cap_pct_cutoff", "oc_minimum_pct_cutoff")
                 if f.get(k)] + (["oc_formula max_of_sum"] if f.get("oc_formula") == "max_of_sum" else [])
    if new_forms and _engine_pin() in OC_FORMS_TOO_OLD:
        # An engine without these fields ignores them and runs a different target: refuse, so a
        # model is never tied on a target it does not state.
        raise ValueError(f"{', '.join(new_forms)} needs an engine with the OC target forms; "
                         f"gate.yaml pins {_engine_pin()}")
    formula = f.get("oc_formula", "max")
    if formula == "max_of_sum":
        # "the greater of (a) the sum of 16.00% of the Pool Balance and 1.00% of the Pool Balance as
        # of the cut-off date and (b) 1.50% of the Pool Balance as of the cut-off date": the sum
        # (share + oc_add_pct_cutoff) with oc_floor_pct_cutoff as its least.
        formula = "sum_of"
        floor = round(pool * f["oc_add_pct_cutoff"] / 100, 2)
        f = {**f, "oc_minimum_pct_cutoff": f.get("oc_floor_pct_cutoff", 0.0)}
    elif f.get("oc_minus_reserve"):
        # "(1) 14.75% of the Pool Balance; minus (2) the amount required to be on deposit in the
        # reserve account", never stepping down below oc_floor_pct_cutoff of the initial pool: the
        # floor is the least of the result, not a term of the max.
        floor = 0.0
        f = {**f, "oc_minimum_pct_cutoff": f.get("oc_floor_pct_cutoff", 0.0)}
    oc_target = {"targetPct": f["oc_target_pct"] / 100, "floorAmt": floor,
                 "formulaType": formula,
                 "cutoffBalance": pool}
    if f.get("oc_base") == "initial":
        oc_target["useInitialBalance"] = True
    if f.get("oc_after_paid"):
        # A target share that steps down once named classes are paid in full ("for each payment
        # date after the payment date on which the Class A-2-B notes are paid in full, 13.00%"):
        # the classes, or one class / principal group ("A2" = A-2a and A-2b), and the new share.
        sd = f["oc_after_paid"]
        cls = sd.get("classes") or [c["name"] for c in f["classes"]
                                    if c["name"] == sd["class"] or c.get("principal_group") == sd["class"]]
        if not cls:
            raise ValueError(f"oc_after_paid names {sd.get('class')!r}, no class or principal group")
        oc_target["afterPaidInFull"] = {"classes": cls, "targetPct": sd["pct"] / 100}
    if f.get("oc_minus_reserve"):
        # "(1) 14.75% of the Pool Balance; minus (2) the amount required to be on deposit in the
        # reserve account": the reserve's required amount, its share of the cut-off pool. (Its cap
        # at the notes binds only once the notes are below it, when the target is below the OC
        # either way.)
        oc_target["subtractAmt"] = round(pool * f["reserve_pct_cutoff"] / 100, 2)
    if f.get("oc_cap_pct_cutoff") is not None:
        # "the lesser of (i) 8.00% of the pool balance ... and (ii) 4.50% of the initial pool balance"
        oc_target["capAmt"] = round(pool * f["oc_cap_pct_cutoff"] / 100, 2)
    if f.get("oc_minimum_pct_cutoff") is not None:
        # The least the target is: "the greater of (a) ... and (b) 1.50% of the Pool Balance as of
        # the cut-off date"; "will not be allowed to step down ... below 0.50% of the initial Pool
        # Balance".
        oc_target["minimumAmt"] = round(pool * f["oc_minimum_pct_cutoff"] / 100, 2)
    if f.get("ysoc"):
        oc_target["ysoc"] = {"schedule": [{"month": m, "amount": a} for m, a in f["ysoc"]]}
        sw = f.get("ysoc_after_paid")
        if not sw and f.get("ysoc_after_class"):
            # The same, naming one class or principal group ("A2" = A-2a and A-2b; World Omni).
            g = f["ysoc_after_class"]["class"]
            sw = {"classes": [c["name"] for c in f["classes"] if c["name"] == g or c.get("principal_group") == g],
                  "schedule": f["ysoc_after_class"]["schedule"]}
            if not sw["classes"]:
                raise ValueError(f"ysoc_after_class names {g!r}, no class or principal group")
        if sw:
            # A second YSOC schedule in force once every one of the named classes is paid in full
            # (GM Financial: the Required Rate steps down after the Class A-2-B notes are paid).
            oc_target["ysoc"]["afterPaidInFull"] = {
                "classes": list(sw["classes"]),
                "schedule": [{"month": m, "amount": a} for m, a in sw["schedule"]]}
        # On a YSOC deal the target's cutoff base is the Adjusted Pool Balance as of the cutoff:
        # the pool less the first (closing date) YSOC.
        oc_target["cutoffBalance"] = round(pool - f["ysoc"][0][1], 2)
    deal = {
        "dealName": f["name"], "dealType": "auto_abs", "cutoffDate": f["cutoff"],
        "closingDate": f["closing"], "firstPaymentDate": f["first_dist"],
        "balanceAtIssuance": pool, "collateralBalance": pool,
        "tranches": tranches,
        **({"firstPeriodCollateralPolicy": "Fold"} if fold else {}),
        "expenses": [
            {"expenseName": "ServicingFee", "groupNum": 1, "formula": serv,
             "description": f"Servicing fee: 1/12 of {f['servicing_pct']}% of the Pool Balance"
                            + (f", with the administration fee (1/12 of {f['admin_pct']}%)"
                               if f.get("admin_pct") and admin_floor is None else "")},
            *floored,
            {"expenseName": "TrustFees", "groupNum": 1, "formula": f"{f['other_fees']}",
             "description": f"Other trust fees: ${f['other_fees']:,} a month"},
        ],
        "unifiedWaterfall": {
            "steps": [
                {"type": "EXPENSE", "expenses": ["ServicingFee", *[e["expenseName"] for e in floored], "TrustFees"]},
                {"type": "INTEREST", "structure": grouped("interest_group")},
                {"type": "PRINCIPAL", "source": "scheduled", "default": grouped("principal_group", ["CERTIFICATE"])},
                {"type": "PRINCIPAL", "source": "unscheduled", "default": grouped("principal_group", ["CERTIFICATE"])},
                {"type": "PRINCIPAL", "source": "recovery", "default": grouped("principal_group", ["CERTIFICATE"])},
                {"type": "WRITEDOWN", "structure": seq(["CERTIFICATE"] + names[::-1])},
                {"type": "RESERVE_DEPOSIT", "tranche": "RESERVE"},
                {"type": "EXCESS_TURBO", "ocTarget": oc_target, "structure": grouped("principal_group")},
                {"type": "EXCESS_RELEASE", "structure": {"type": "SINGLE", "tranche": "CERTIFICATE"}},
            ],
            "executionOrder": ["EXPENSE", "INTEREST", "PRINCIPAL_SCHEDULED", "PRINCIPAL_UNSCHEDULED",
                               "PRINCIPAL_RECOVERY", "WRITEDOWN", "RESERVE_DEPOSIT", "EXCESS_TURBO",
                               "EXCESS_RELEASE"],
        },
        "triggers": [{"triggerName": "CleanUp", "triggerType": "COLLATERAL_VALUE", "groupNum": "1",
                      "isMandatory": False, "triggerParam": str(f["cleanup_pct"]),
                      # A call stated on the notes ("the principal amount of the notes is 10% or
                      # less of the initial principal amount of the notes") is tested on the notes.
                      **({"callBasis": "Notes"} if f.get("cleanup_basis") == "notes" else {}),
                      "description": "Clean-up call when the " + ("notes fall" if f.get("cleanup_basis") == "notes" else "pool falls")
                                     + " to the threshold"}],
    }
    scenarios = []
    for basis, key in (("walToCall", "wal_call"), ("walToMaturity", "wal_maturity")):
        unit = "PPA" if f.get("ppa_curve") else "ABS"
        for j, s in enumerate(f["abs"]):
            sc = {
                "name": f"{basis} {s:g} {unit}", "basis": basis, "speed": s, "prepaymentType": unit,
                "calcCollateral": {"assumptions": {"cpr": s, "cdr": 0.0, "severity": 0.0,
                                                   "delinquency": 0.0, "advancing": 0.0,
                                                   "prepaymentType": "ABS"}},
                "waterfall": {},
                "expectedWal": {c: v[j] for c, v in f.get(key, {}).items() if v[j] is not None},
            }
            if lease:
                # A prepayment assumption of ABS rates by month of a lease's life (Ford: "0.050%
                # ABS for month 1, ... 0.800% ABS in month 39"): at s% of it a lease in month n of
                # its life prepays s% x curve(n) ABS, as an SMM ABS / (1 - ABS * (n - 1)), n counted
                # from origination (the tables state the months passed at the cutoff).
                # A lease pool at plain ABS (no curve) is the flat curve.
                curve = f.get("ppa_curve") or [100.0]
                v = []
                for t in range(1, len(f["lease_schedule"]["cash"]) + 1):
                    n = int(f["lease_schedule"]["seasoning"]) + t
                    a = s / 100.0 * curve[min(n, len(curve)) - 1] / 100.0
                    den = 1 - a * (n - 1)
                    v.append(100.0 if den <= a else 100.0 * a / den)
                sc["calcCollateral"]["assumptions"].update(prepaymentType="SMM", cpr=0.0)
                sc["calcCollateral"]["assetAssumptions"] = {"1": {"cprVector": v}}
            elif f.get("abs_from_origination", True):
                # Every auto prospectus here defines ABS on the pool's original number of
                # receivables, so each hypothetical pool prepays from its own origination
                # (EART-2023-1, CARMS-2024-A, ALLYA-2026-1 all tie on it; EART's drift with speed
                # goes away). A shelf that counts from the cutoff sets abs_from_origination false.
                # ABS counted from each receivable's origination: in month n of its life a line
                # prepays ABS / (1 - ABS * (n - 1)) of its balance, all of it once that reaches 1.
                a = s / 100.0
                vec = {}
                for i, (_, _, first_pay, orig, rem) in enumerate(f["replines"], 1):
                    py, pm = map(int, first_pay.split("-"))
                    v = []
                    for t in range(1, rem + (py - fy) * 12 + pm - fm + 1):
                        den = 1 - a * (orig - rem + t - 1)
                        v.append(100.0 if den <= a else 100.0 * a / den)
                    vec[str(i)] = {"cprVector": v}
                sc["calcCollateral"]["assumptions"].update(prepaymentType="SMM", cpr=0.0)
                sc["calcCollateral"]["assetAssumptions"] = vec
            if basis == "walToCall":
                sc["waterfall"] = {"triggerForecasts": [{"alwaysTrigger": True, "groupNum": 1,
                                                         "triggerName": "CleanUp"}]}
            if sc["expectedWal"]:
                scenarios.append(sc)
    return {
        "graamflowsRun": 1, "dealName": f["name"], "collateralDate": proj.isoformat(),
        "description": ("Auto lease trust; the pool's securitization value schedule as one asset" if lease
                        else "Auto loan trust; the prospectus's hypothetical pools as rep lines"),
        "calcCollateral": {"assets": assets, "projectionDate": proj.isoformat(), "settleDate": f["closing"]},
        "waterfall": {"deal": deal, "projectionDate": proj.isoformat(), "settleDate": f["closing"]},
        "walField": "balanceWal", "walTolerance": 0.15, "walDiffDecimals": 3, "scenarios": scenarios,
    }


if __name__ == "__main__":
    f = json.loads(Path(sys.argv[1]).read_text())
    Path(sys.argv[2]).write_text(json.dumps(build_run(f), indent=1))
