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
# Engine releases before the auto ABS batch: ocTarget.targetPctOfPool (a share of the pool, not the
# Adjusted Pool Balance), reserveConfig.floorAmt and reserveConfig.stepDown.
AUTO_BATCH_TOO_OLD = OC_FORMS_TOO_OLD | {"2026.12.23-6a44909"}
# Engine releases before graam-flows#257 (reinvestment templates' ageMonths, ABS for bought collateral
# by its own age): they run a revolving period's purchases new and at a CPR.
# Indices a floating class may name (graam-flows MarketDataInstEnum): "SOFR Rate" defined as the
# 30-day average is Sofr30Avg; "one-month LIBOR" is Libor1M.
FLOATER_INDICES = {"Sofr30Avg", "Sofr90Avg", "Sofr180Avg", "SofrIndex", "TermSofr1M", "TermSofr3M", "Libor1M", "Libor3M"}
REINVEST_AGE_TOO_OLD = AUTO_BATCH_TOO_OLD | {"2026.12.23-9e31582"}
# Engine releases before ocTarget.afterDate (an OC target share for periods after a date: "during the
# amortization period").
OC_DATE_STEP_TOO_OLD = REINVEST_AGE_TOO_OLD | {"2026.12.24-dd4c576"}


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
    pc = f.get("pool_cashflows")
    if pc and (lease or f.get("replines") or f.get("scheduled_lines") or f.get("prefunded_lines")
               or f.get("revolving") or f.get("ppa_curve")):
        raise ValueError("pool_cashflows is the whole pool: not built with rep lines, scheduled_lines, a lease "
                         "schedule, pre-funding, a revolving period or ppa_curve")
    if (f.get("prepay_model") == "CPR" or f.get("cpr_curve")) and not pc:
        raise ValueError("CPR prepayment (prepay_model / cpr_curve) is built for a pool_cashflows pool only")
    first_month = (lease["first_month"] if lease else pc["first_month"] if pc
                   else min(r[2] for r in f["replines"]))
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
        if lease.get("sv"):
            # Leases each discounted at their own rate (GM Financial: "the greater of (1) 8.75%, and
            # (2) the implicit lease rate for that Lease Asset"): the printed Securitization Value
            # follows no one rate. The asset runs the printed path: in month t its rate is the one
            # that month's printed value and cash imply, r_t = ((SV_t + cash_t) / SV_t-1 - 1) x 12,
            # so it pays the printed cash and its balance is the printed value each month (principal
            # = SV_t-1 - SV_t); a prepaid share returns its share of that value. Month 1's rate is the
            # coupon; month t's (t >= 2) a step dated the month before its row (the engine pays a
            # step dated d from the row after d; the projection's first row is the projection month).
            sv = [float(x) for x in lease["sv"]]
            if len(sv) != len(cash):
                raise ValueError(f"lease_schedule.sv has {len(sv)} months, cash {len(cash)}")
            prev, rates = float(lease["balance"]), []
            for v, c in zip(sv, cash):
                rates.append(round(((v + c) / prev - 1) * 1200, 8))
                prev = v
            start = (proj.year - 1990) * 12 + proj.month - 1
            assets[-1].update(originalInterestRate=rates[0], currentInterestRate=rates[0],
                              stepDatesList=",".join(str(start + i - 1) for i in range(1, len(rates))),
                              stepRatesList=",".join(repr(r) for r in rates[1:]))
    if pc:
        # A pool the document gives only as its scheduled cash flows by month (Daimler Trucks:
        # "Receivables Pool - Scheduled Payments ... Principal ($) ; Interest ($)", "Assumes CPR of
        # 0%"; SMART: "Scheduled Cash Flows of the SMART Receivables Pool"): one asset whose balance
        # is the cut-off pool, whose stated payments are each month's principal plus interest and
        # whose rate in month t is the one that month's printed interest implies on the printed
        # balance, r_t = interest_t / B_t-1 x 12. It pays the printed cash, its balance follows the
        # printed principal (balloons included), and the printed interest (actual/365, actual payment
        # dates) is kept as printed, never recomputed. A receivable prepaid in full returns its
        # balance; the remaining payments scale by the pool that survives. Month 1's rate is the
        # coupon; month t's (t >= 2) a step dated the month before its row, as lease_schedule.sv.
        prin, intr = [float(x) for x in pc["principal"]], [float(x) for x in pc["interest"]]
        if len(prin) != len(intr):
            raise ValueError(f"pool_cashflows: {len(prin)} principal months, {len(intr)} interest months")
        bal = round(sum(prin), 2)
        if pc.get("balance") is not None and abs(bal - float(pc["balance"])) > 1.0:
            raise ValueError(f"pool_cashflows: the principal column sums to {bal:,.2f}, the cut-off pool is "
                             f"{float(pc['balance']):,.2f}")
        prev, rates = bal, []
        for p_, i_ in zip(prin, intr):
            rates.append(round(i_ / prev * 1200, 8) if prev > 0.005 else 0.0)
            prev -= p_
        age = int(pc.get("age", 0))
        start = (proj.year - 1990) * 12 + proj.month - 1
        assets.append({
            "assetName": "Receivables pool (scheduled cash flows)", "assetId": "1", "groupNum": "1",
            "interestRateType": "FRM",
            "originalDate": add_months(month_end(fy, fm), -(age + 1)).isoformat(),
            "originalBalance": bal, "currentBalance": bal,
            "originalInterestRate": rates[0], "currentInterestRate": rates[0],
            "originalAmortizationTerm": len(prin) + age, "serviceFee": 0.0, "dayCount": "30/360",
            "scheduledPayments": [round(p_ + i_, 2) for p_, i_ in zip(prin, intr)],
            "stepDatesList": ",".join(str(start + i - 1) for i in range(1, len(rates))),
            "stepRatesList": ",".join(repr(r) for r in rates[1:]),
        })
    # Subsequent receivables bought with the pre-funding account (`prefunded_lines`, 1-based rep line
    # numbers): the ABS Tables assume all of the account buys them, each line on its own subsequent
    # cut-off date (the month-end before its first scheduled payment). Until then the line earns
    # nothing ("investment income amounts equal zero"), pays nothing, prepays nothing and bears no
    # servicing fee. A line opens at its stated balance discounted at its APR over those months and
    # states no payment for them: the engine accretes a month's interest that is not paid into the
    # balance, so the line is its stated balance, with no cash, on its cut-off date.
    prefunded = {int(i) for i in f.get("prefunded_lines") or []}
    if prefunded and (lease or fold or not f.get("abs_from_origination", True)):
        raise ValueError("prefunded_lines on a lease pool, a folded first distribution or ABS counted from the "
                         "cut-off is not built")
    open_bal = {}
    for i, (bal, apr, first_pay, orig, rem) in enumerate([] if lease or pc else f["replines"], 1):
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
        if i in prefunded:
            if lag < 1 or orig != rem:
                raise ValueError(f"prefunded line {i} must be new receivables (original term = remaining) whose "
                                 f"first payment is after the pool's first payment month")
            level = bal * r / (1 - (1 + r) ** -rem) if r else bal / rem
            opening = round(bal / (1 + r) ** lag, 2)
            asset.update(currentBalance=opening, originalBalance=opening,
                         scheduledPayments=[0.0] * lag + [round(level, 6)] * rem)
            open_bal[i] = (opening, r, lag)
        elif lag > 0:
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
    # A hypothetical pool printed as scheduled payments by month, not as rep lines (Ally 2012-1 ..
    # 2012-3: "a pool of uniform receivables with aggregate remaining payments in each month ...
    # equal to those of the receivables ... with annual percentage rates ... less than or equal to
    # 3.50%", the "Schedule of Scheduled Payments by Month: Receivables Requiring Discounting", whose
    # "initial aggregate present value ... using a discount rate of 3.50% ... is equal to
    # $693,010,198.16"; "each discounted receivable has been outstanding for 10 months"): one asset
    # whose balance is the payments' present value at `rate`, whose coupon is `rate` and whose
    # stated payments are the printed totals, so it pays the printed cash and its balance stays the
    # PV of what remains; it prepays at ABS as a receivable `age` months old at the cut-off. With
    # `pv`, the printed present value, a PV that misses it by more than $1 is refused.
    sched = f.get("scheduled_lines") or []
    if sched and (lease or prefunded or not f.get("abs_from_origination", True)):
        raise ValueError("scheduled_lines with a lease pool, a folded first distribution or pre-funding is not built")
    for k, sl in enumerate(sched, len(f.get("replines") or []) + 1):
        if sl["first_month"] != first_month:
            raise ValueError(f"scheduled_lines[{k}] starts {sl['first_month']}, the pool {first_month}")
        pays, rate, age = [float(x) for x in sl["payments"]], float(sl["rate"]), int(sl["age"])
        j = rate / 1200.0
        pv = round(sum(p / (1 + j) ** (t + 1) for t, p in enumerate(pays)), 2)
        if sl.get("pv") is not None and abs(pv - float(sl["pv"])) > 1.0:
            raise ValueError(f"scheduled_lines[{k}]: the payments' PV at {rate}% is {pv:,.2f}, "
                             f"the document prints {float(sl['pv']):,.2f}")
        assets.append({
            "assetName": f"Pool {k} (scheduled payments)", "assetId": str(k), "groupNum": "1",
            "interestRateType": "FRM",
            "originalDate": add_months(month_end(fy, fm), -(age + 1)).isoformat(),
            "originalBalance": pv, "currentBalance": pv,
            "originalInterestRate": rate, "currentInterestRate": rate,
            "originalAmortizationTerm": len(pays) + age, "serviceFee": 0.0, "dayCount": "30/360",
            "scheduledPayments": [round(p, 2) for p in pays],
        })
    if prefunded - set(open_bal):
        raise ValueError(f"prefunded_lines names lines {sorted(prefunded - set(open_bal))}, which are not rep lines")
    # The pool the document states its percentages on: the stated balances, the subsequent
    # receivables' included ("the sum of (i) the Pool Balance as of the initial cut-off date and
    # (ii) each Subsequent Pool Balance").
    pool = round(sum(a["currentBalance"] for a in assets) if lease or pc or not prefunded
                 else sum(r_[0] for r_ in f["replines"]), 2)
    initial_pool = round(pool - sum(f["replines"][i - 1][0] for i in prefunded), 2)
    names = [c["name"] for c in f["classes"]]
    # A class the turbo does not build overcollateralization on (Exeter's and Carvana's Class N, paid
    # from what is left after the target: "principal will be paid on each class of the publicly
    # offered notes and the Class E Notes ... as necessary to build and maintain the required
    # overcollateralization"): the engine leaves it out of the notes the OC is measured on and pays
    # it, interest then principal, ahead of the certificate (graam-flows#241). The steps that pay the
    # notes do not name it. "A" in the OC classes stands for every Class A-n.
    oc_cls = f.get("oc_classes")
    outside = set() if not isinstance(oc_cls, list) else {
        n for n in names if n not in oc_cls and not ("A" in oc_cls and n.startswith("A"))}
    inside = [n for n in names if n not in outside]
    tranches = []
    fd_ = d(f["first_dist"])
    for order, c in enumerate(f["classes"]):
        if c.get("rate_index") is not None:
            # A floating class whose tables assume no index level (Honda: "SOFR Rate + 0.32%" and
            # "Prospective investors must make an independent decision as to the appropriate SOFR Rate
            # assumptions"): the model states the printed index and spread, and nothing else. The gate
            # runs it on the engine's assumed index (the response says so); pricing supplies the
            # curve. Built only where the tables do not depend on the coupon: no turbo of excess
            # interest (the OC target, if any, is met from principal) is the parser's to check.
            if c["rate_index"] not in FLOATER_INDICES:
                raise ValueError(f"class {c['name']}: rate_index {c['rate_index']!r} is not one of {sorted(FLOATER_INDICES)}")
            if c.get("rate") is not None or c.get("rate_step"):
                raise ValueError(f"class {c['name']}: a floating class states rate_index and spread, not rate")
            coupon = {"couponType": "Floating", "fixedCoupon": None, "floaterIndex": c["rate_index"],
                      "floaterSpread": float(c["spread"]), "floaterSpreadUnit": "percent",
                      **({"floor": float(c["floor"])} if c.get("floor") is not None else {}),
                      **({"cap": float(c["cap"])} if c.get("cap") is not None else {}),
                      "_indexLevel": "not stated: the document's tables assume no index level"}
        else:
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
            **({"outsideOvercollateralization": True} if c["name"] in outside else {}),
        })
    notes = sum(c["balance"] for c in f["classes"] if c["name"] not in outside)
    batch = [k for k in ("oc_excess_term", "reserve_pct_current", "reserve_floor_pct_cutoff", "reserve_step_down")
             if f.get(k) is not None]
    if batch and _engine_pin() in AUTO_BATCH_TOO_OLD:
        # An engine without targetPctOfPool / floorAmt / stepDown ignores them and runs a different
        # target: refuse, so a model is never tied on a target it does not state.
        raise ValueError(f"{', '.join(batch)} needs an engine with the auto ABS batch "
                         f"(ocTarget.targetPctOfPool, reserveConfig.floorAmt / stepDown); gate.yaml pins {_engine_pin()}")
    # The reserve's initial deposit: its share of the cut-off pool (on a pre-funded deal, of the
    # initial cut-off pool: "an initial amount equal to approximately 2.00% of the pool balance as of
    # the initial cut-off date"). Its required amount is the same share of the (whole) cut-off pool,
    # or, with `reserve_pct_current`, a share of the current pool.
    reserve_cfg = {"targetPct": f["reserve_pct_cutoff"] / 100, "targetBase": "CutoffPoolBalance",
                   "cutoffPoolBalance": pool, "capAtNoteBalance": True}
    if f.get("reserve_pct_current") is not None:
        # "the greater of 1.50% of the pool balance ... as of the last day of the immediately preceding
        # calendar month and 0.50% of the initial pool balance": the share of the current pool, with
        # `reserve_floor_pct_cutoff` as its least; the initial deposit stays reserve_pct_cutoff.
        reserve_cfg.update(targetPct=f["reserve_pct_current"] / 100, targetBase="CurrentPoolBalance")
    if f.get("reserve_target_pct_cutoff") is not None:
        # A reserve funded below its target and built up from what is left after principal (Ford
        # lease: "funded on the closing date at 1.00% of the initial total securitization value. On
        # each payment date, any amounts remaining after all higher priority payments have been made
        # will be deposited in the reserve account until the reserve account balance reaches the
        # targeted reserve amount of $34,124,443.61 which is 2.50%"): the opening deposit stays
        # reserve_pct_cutoff, the required amount is this share of the cut-off pool.
        if f.get("reserve_pct_current") is not None or f["reserve_target_pct_cutoff"] < f["reserve_pct_cutoff"]:
            raise ValueError("reserve_target_pct_cutoff is a cut-off share at or above the opening deposit, "
                             "without reserve_pct_current")
        reserve_cfg["targetPct"] = f["reserve_target_pct_cutoff"] / 100
    if f.get("reserve_floor_pct_cutoff") is not None:
        reserve_cfg["floorAmt"] = round(pool * f["reserve_floor_pct_cutoff"] / 100, 2)
    if f.get("reserve_step_down"):
        # "if the Adjusted Pool Balance ... is (i) greater than 50% of the Adjusted Pool Balance with
        # respect to the Closing Date, 1.00% of [it], or (ii) less than or equal to 50% ..., 0.50%":
        # once the Adjusted Pool Balance (the pool, without YSOC) is at or below at_or_below_pct_initial
        # % of its initial amount, the reserve is pct_cutoff % of the cut-off pool. The engine tests
        # the Adjusted Pool Balance against a share of the reserve's cut-off base, the pool.
        sd = f["reserve_step_down"]
        if f.get("reserve_pct_current") is not None:
            raise ValueError("reserve_step_down with reserve_pct_current is not built")
        initial_adj = pool - (f["ysoc"][0][1] if f.get("ysoc") else 0.0)
        reserve_cfg["stepDown"] = {"poolPctAtOrBelow": sd["at_or_below_pct_initial"] / 100 * initial_adj / pool,
                                   "targetPct": sd["pct_cutoff"] / 100}
    tranches.append({
        "trancheName": "RESERVE", "classReference": "RESERVE", "groupNum": "1",
        "originalBalance": round(initial_pool * f["reserve_pct_cutoff"] / 100, 2), "couponType": "None",
        "trancheType": "CapFundsReserve", "cashflowType": "Reserve", "kind": "reserve",
        "firstPayDate": f["first_dist"], "payDay": f["pay_day"], "payDelay": 0, "dayCount": "30/360",
        "subordinationOrder": len(names) + 1,
        "reserveConfig": reserve_cfg,
    })
    tranches.append({
        "trancheName": "CERTIFICATE", "classReference": "CERTIFICATE", "groupNum": "1",
        "originalBalance": round(pool - notes, 2), "couponType": "None", "trancheType": "Certificate",
        "cashflowType": "PI", "kind": "certificate", "firstPayDate": f["first_dist"],
        "payDay": f["pay_day"], "payDelay": 0, "dayCount": "30/360", "subordinationOrder": len(names),
    })
    seq = lambda xs: {"type": "SEQ", "children": [{"type": "SINGLE", "tranche": x} for x in xs]}
    # Class Target Balances (Carvana N-series: "to the extent necessary for the outstanding principal
    # amount of such class of Notes to reach or maintain its Target Balance"; "Target Balance" =
    # "(i) the Pool Balance at the end of the related Collection Period minus (ii) the sum of (x) the
    # Target Subordination Amount for such Class of Notes, (y) the Overcollateralization Target
    # Amount, and (z) the Senior Target Balance Amount", the Target Subordination Amount a share of
    # that Pool Balance by class): `class_target_sub_pcts` {class: %} in order of seniority. Each
    # target is a computed variable (never below zero), read by a TARGET structure in every
    # principal step and the turbo.
    # A key may stand for several classes taken as one for its target ("the Class A Notes will be
    # considered a single Class with respect to which the Target Subordination Percentage will
    # apply"): {"A": {"classes": ["A1", "A2"], "pct": 69.5}}, paid sequentially among themselves.
    class_targets = {k: (v if isinstance(v, dict) else {"classes": [k], "pct": v})
                     for k, v in (f.get("class_target_sub_pcts") or {}).items()}
    computed = []
    if class_targets:
        named = [n for v in class_targets.values() for n in v["classes"]]
        if named != inside or any(c.get("principal_group") for c in f["classes"]):
            raise ValueError(f"class_target_sub_pcts covers {named}; the classes inside the OC "
                             f"are {inside} (no principal groups)")
        if f.get("ysoc") or f.get("oc_formula", "max") != "max" or f.get("oc_base") == "initial" or any(
                f.get(k) for k in ("oc_after_paid", "oc_minus_reserve", "oc_cap_pct_cutoff", "oc_minimum_pct_cutoff",
                                   "oc_excess_term")):
            raise ValueError("class_target_sub_pcts is built with an OC target the greater of a share of the "
                             "current pool and a floor only")
        P = "VAR('collat_balance')"
        oct_ = (f"MAX({f['oc_target_pct'] / 100!r} * {P}, "
                f"{float(f['oc_floor_amt']) if f.get('oc_floor_amt') is not None else round(pool * f.get('oc_floor_pct_cutoff', 0.0) / 100, 2)!r})")
        seniors = []
        for n, v in class_targets.items():
            pct = v["pct"]
            senior = " + ".join(f"VAR('target_{x}')" for x in seniors) or "0"
            computed.append({"name": f"target_{n}", "rules": [
                {"formula": f"MAX(0, {P} * {1 - pct / 100!r} - {oct_} - ({senior}))"}]})
            seniors.append(n)

    def grouped(key: str, extra: list[str] = ()) -> dict:
        """Classes in priority, those sharing a `key` value (e.g. A-2a and A-2b) pro rata."""
        kids, seen = [], {}
        for c in f["classes"]:
            if c["name"] in outside:
                continue
            g = c.get(key)
            if g is None:
                kids.append({"type": "SINGLE", "tranche": c["name"]})
            elif g in seen:
                seen[g]["tranches"].append(c["name"])
            else:
                seen[g] = {"type": "PRORATA", "tranches": [c["name"]]}
                kids.append(seen[g])
        kids += [{"type": "SINGLE", "tranche": x} for x in extra]
        if key == "principal_group" and class_targets:
            # Each class paid only down to its own Target Balance, in order; past the last class's
            # target the rest goes to `extra` (the certificate), or, in the turbo, sequentially.
            node = {"type": "SEQ", "children": [{"type": "SINGLE", "tranche": x} for x in extra]
                    or [{"type": "SINGLE", "tranche": n} for n in inside]}
            for n, v in reversed(list(class_targets.items())):
                prim = ({"type": "SINGLE", "tranche": v["classes"][0]} if len(v["classes"]) == 1
                        else {"type": "SEQ", "children": [{"type": "SINGLE", "tranche": x} for x in v["classes"]]})
                node = {"type": "TARGET", "targetVariable": f"target_{n}", "primary": prim, "cap": node}
            return node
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
    base = "begin_balance"
    if open_bal:
        # The servicing fee skips a subsequent line before its cut-off date ("the servicing fee for
        # March 2013 for the assumed pool described in line 7 ... will be zero"): on the j-th payment
        # date of its lag, the pool's begin balance less the line's (accreting) balance then.
        lag_max = max(lag for _, _, lag in open_bal.values())
        terms = []
        for j in range(lag_max):
            off = sum(o * (1 + r) ** j for o, r, lag in open_bal.values() if j < lag)
            y, m = divmod(fd.year * 12 + fd.month - 1 + j, 12)
            terms.append((y, m + 1, round(off, 2)))
        expr = "0"
        for y, m, off in reversed(terms):
            expr = f"((curr_year == {y} && curr_month == {m}) ? {off} : {expr})"
        base = f"(begin_balance - {expr})"
    serv = f"{base} * {serv_pct / 100:.6f} * " + (
        f"((curr_year == {fd.year} && curr_month == {fd.month}) ? {first_frac}.0 / 360 : 1.0 / 12)"
        if first_frac else "1.0 / 12")
    # Other trust fees: `other_fees` a month; with `other_fees_first`, that amount on the first
    # Distribution Date instead (Carvana: "the Backup Servicing Fee is $2,383.33 for the first
    # Distribution Date and $2,750 for each Distribution Date thereafter"); with `other_fees_annual`,
    # each [amount, "YYYY-MM"] also on the Distribution Date in that month of every year from then
    # ("the Hired Rating Agencies fees equal $28,000 for each annual Distribution Date starting in
    # September 2027").
    trust_formula = f"{f['other_fees']}"
    trust_desc = f"Other trust fees: ${f['other_fees']:,} a month"
    if f.get("other_fees_first") is not None:
        trust_formula = (f"((curr_year == {fd.year} && curr_month == {fd.month}) ? "
                         f"{f['other_fees_first']} : {f['other_fees']})")
        trust_desc += f" (${f['other_fees_first']:,} on the first Distribution Date)"
    for amt, start in f.get("other_fees_annual") or []:
        y, m = (int(x) for x in start.split("-"))
        if not (1 <= m <= 12 and amt >= 0):
            raise ValueError(f"other_fees_annual entry {[amt, start]!r}: [dollars, \"YYYY-MM\"]")
        trust_formula += f" + ((curr_month == {m} && curr_year >= {y}) ? {amt} : 0)"
        trust_desc += f"; ${amt:,} each year from {start}"
    # Notes paid from an intermediate trust's secured notes (Ally AART SN: the leases sit in ACOLT,
    # which pays "(1) basic servicing fee, (2) secured note interest, (3) secured note principal, ...
    # (7) the remainder to the holder of the ACOLT certificates"; "The secured notes will bear interest
    # at a rate of 2.16%"; secured note principal = the secured notes over "the Aggregate ABS Value ...
    # minus the ACOLT Overcollateralization Amount", fixed dollars): the issuing entity gets all of
    # the pool's principal but, of its interest, only the secured note interest on (pool - ACOLT OC).
    # The rest of the pool's interest after the servicing fee is released to ACOLT's certificates
    # ahead of the notes: an expense line of exactly that amount (the engine's `wac` is the period's
    # interest x 1200 / its opening balance).
    acolt = []
    if f.get("secured_note_rate") is not None:
        if f.get("secured_note_oc_amt") is None:
            raise ValueError("secured_note_rate needs secured_note_oc_amt (the ACOLT overcollateralization, dollars)")
        # "Secured Note Monthly Accrued Interest" = the secured note balance after the previous
        # distribution ("with respect to the first distribution date, the initial Secured Note
        # Principal Balance") x 1/12 ("or, with respect to the first distribution date, 45 divided by
        # 360") x the Secured Note Rate. Secured note principal is paid only on distribution dates, so
        # at the first one the balance is still the initial one (the pool at the cut-off less the
        # ACOLT OC), also when that distribution carries two collection months; later, the pool at
        # the period's opening less the ACOLT OC. A first distribution of two collection months
        # (Fold) carries the first month's interest too, which the engine's `begin_balance * wac`
        # (the last month's: measured) does not: added from the printed value path. It accrues on the
        # cut-off pool, so it is the same on every prepayment path.
        oc_a = float(f["secured_note_oc_amt"])
        first_test = f"(curr_year == {fd.year} && curr_month == {fd.month})"
        extra = 0.0
        if fold:
            if k > 2 or not lease or not lease.get("sv"):
                raise ValueError("secured notes with a first distribution of more than two collection months, or "
                                 "without lease_schedule.sv, are not built")
            extra = round(lease["sv"][0] + lease["cash"][0] - lease["balance"], 2)
        sn_bal = f"({first_test} ? {round(pool - oc_a, 2)!r} : MAX(0, begin_balance - {oc_a!r}))"
        # The first interval is the closing to the first distribution on 30/360 ("45 divided by 360"
        # for a 5 March closing and a 20 April first distribution), stated, not the engine's own stub.
        cl = d(f["closing"])
        first_days = (fd.year - cl.year) * 360 + (fd.month - cl.month) * 30 + min(fd.day, 30) - min(cl.day, 30)
        years = f"({first_test} ? {first_days / 360!r} : 1.0 / 12)"
        acolt = [{"expenseName": "AcoltRelease", "groupNum": 1,
                  "formula": f"MAX(0, begin_balance * wac / 1200 + ({first_test} ? {extra!r} : 0) - ({serv}) - "
                             f"{f['secured_note_rate'] / 100!r} * {sn_bal} * {years})",
                  "description": f"Released to the intermediate trust's certificates: the pool's interest less the "
                                 f"servicing fee and the secured note interest ({f['secured_note_rate']}% on the pool "
                                 f"less ${f['secured_note_oc_amt']:,})"}]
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
    if f.get("oc_excess_term"):
        # Ford: "the sum of (1) the yield supplement overcollateralization amount, plus (2) 2.00% of the
        # initial adjusted pool balance, plus (3) the excess, if any, of (a) 1.50% of the current pool
        # balance over (b) 0.25% of the initial adjusted pool balance". The engine measures the OC on
        # the Adjusted Pool Balance, so the YSOC (1) is in the measure and the target is (2) + (3):
        # the greater of T% of the IAPB and 1.50% of the current POOL plus (T - r)% of the IAPB (r of
        # the initial pool when the document says so). The share is of the pool before the YSOC.
        et = f["oc_excess_term"]
        clash = [k for k in ("oc_after_paid", "oc_minus_reserve", "oc_cap_pct_cutoff", "oc_minimum_pct_cutoff",
                             "oc_floor_pct_cutoff", "oc_floor_amt") if f.get(k) is not None]
        if clash or f.get("oc_formula") not in (None, "max") or f.get("oc_base") not in (None, "initial"):
            raise ValueError(f"oc_excess_term with {clash or f.get('oc_formula') or f.get('oc_base')} is not built")
        iapb = pool - (f["ysoc"][0][1] if f.get("ysoc") else 0.0)
        if "less_pct_of_initial_adjusted_pool" in et:
            less = et["less_pct_of_initial_adjusted_pool"] / 100 * iapb
        elif "less_pct_of_initial_pool" in et:
            less = et["less_pct_of_initial_pool"] / 100 * pool
        else:
            raise ValueError(f"oc_excess_term names no base for the amount it is less: {sorted(et)}")
        fixed = f["oc_target_pct"] / 100 * iapb
        oc_target = {"targetPct": et["pct_of_current_pool"] / 100, "targetPctOfPool": True,
                     "cutoffBalance": oc_target["cutoffBalance"]}
        if fixed > 0:
            # T% x IAPB + max(0, s x pool - less) = max(s x pool + (T% x IAPB - less), T% x IAPB)
            if fixed < less:
                raise ValueError("oc_excess_term: the fixed share is below the amount the excess is over")
            oc_target.update(formulaType="sum_of", floorAmt=round(fixed - less, 2), minimumAmt=round(fixed, 2))
        else:
            # max(0, s x pool - less): the share less an amount, never below zero.
            oc_target.update(formulaType="max", floorAmt=0.0, subtractAmt=round(less, 2))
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
    # A class outside the OC goes last: the engine places a class the write-down does not name by
    # its place in this list, so listed among the notes it would move the reserve's place and the
    # notes' credit support.
    tranches = [t for t in tranches if not t.get("outsideOvercollateralization")] + \
               [t for t in tranches if t.get("outsideOvercollateralization")]
    # A revolving period (Ally CARAT: "the monthly periods from September 2015 through September
    # 2016"; "amounts otherwise available to make principal payments on the notes will be applied to
    # purchase additional receivables"): through `revolving.end` the pool's principal buys new
    # receivables up to the notes plus the OC target ("in the amount by which the aggregate principal
    # balance of the notes plus the overcollateralization target amount exceeds the aggregate
    # receivables principal balance"), each a level-pay pool as the tables assume ("an annual
    # percentage rate of 8.60%, original term to maturity of 69 months and an age of one month"),
    # prepaying at the scenario's ABS from its own age. The notes take no principal until then.
    # Excess interest also buys receivables when the pool is below that target; built only when the
    # pool starts at or above it (then principal alone keeps it there with no losses).
    rev = f.get("revolving")
    reinvestment = None
    if rev and _engine_pin() in REINVEST_AGE_TOO_OLD:
        raise ValueError(f"a revolving period needs an engine with graam-flows#257 (reinvestment ageMonths, ABS by "
                         f"the bought pool's own age); gate.yaml pins {_engine_pin()}")
    if rev:
        if lease or prefunded or f.get("scheduled_lines") or f.get("ppa_curve") or not f.get("abs_from_origination", True):
            raise ValueError("a revolving period is built for rep-line loan pools at ABS from origination only")
        if f.get("oc_base") != "initial" or f.get("ysoc") or any(f.get(k) for k in (
                "oc_after_paid", "oc_minus_reserve", "oc_cap_pct_cutoff", "oc_minimum_pct_cutoff", "oc_formula")):
            raise ValueError("a revolving period is built with an OC target of a share of the initial pool only")
        notes_in = sum(c["balance"] for c in f["classes"] if c["name"] in inside)
        target = round(notes_in + pool * f.get("oc_target_pct", 0.0) / 100, 2)
        # A shortfall of a few thousand dollars (the OC target rounded off a billion-dollar pool) is
        # bought from the first month's excess interest: left out, it moves no table.
        if pool < target - max(0.01, pool * 1e-5):
            raise ValueError(f"the pool ({pool:,.2f}) starts below the notes plus the OC target ({target:,.2f}): "
                             "excess interest would buy receivables, which is not built")
        ey, em = map(int, rev["end"].split("-"))
        if fold:
            # "the monthly periods from December 2013 through December 2014 and the related
            # distribution dates": one distribution date per monthly period. A first distribution
            # that carries k collection months spends k periods on one date, so the period's last
            # distribution date relates to the collection month k - 1 after the stated last one:
            # purchases (and the amortization share's start) run through that month. Measured on the
            # six folded CARAT deals: 13 periods counted as 13 distribution dates tie to 0.003y on
            # average; the stated month leaves every class 0.07y short.
            ey, em = add_months(dt.date(ey, em, 1), k - 1).year, add_months(dt.date(ey, em, 1), k - 1).month
        apr, term, age = float(rev["apr"]), int(rev["term"]), int(rev["age"])
        if not (0 < apr < 50) or term <= age or age < 0:
            raise ValueError(f"revolving pool apr {apr}, term {term}, age {age} out of range")
        after = rev.get("oc_target_pct_after")
        if after is not None and float(after) != float(f.get("oc_target_pct", 0.0)):
            # "0.75% of the initial aggregate receivables principal balance during the revolving
            # period ... 2.25% ... during the amortization period": the second share for every
            # period after the revolving period's last (the purchases' target keeps the first).
            if _engine_pin() in OC_DATE_STEP_TOO_OLD:
                raise ValueError(f"an OC target that steps when the revolving period ends needs an engine with "
                                 f"ocTarget.afterDate; gate.yaml pins {_engine_pin()}")
            if not (0 <= float(after) < 100):
                raise ValueError(f"revolving oc_target_pct_after {after} out of range")
            oc_target["afterDate"] = {"date": month_end(ey, em).isoformat(), "targetPct": float(after) / 100}
        reinvestment = {
            "reinvestEndDate": month_end(ey, em).isoformat(), "target": target,
            "reinvestScheduledPrincipal": True, "reinvestPrepayments": True, "reinvestRecoveries": False,
            "templates": [{"allocationPct": 100.0, "price": 100.0, "amortizationType": "Amortizing",
                           "couponRate": apr, "termMonths": term, "ageMonths": age, "dayCount": "30/360",
                           "serviceFee": 0.0}],
        }
    deal = {
        "dealName": f["name"], "dealType": "auto_abs", "cutoffDate": f["cutoff"],
        "closingDate": f["closing"], "firstPaymentDate": f["first_dist"],
        "balanceAtIssuance": pool, "collateralBalance": pool,
        "tranches": tranches,
        **({"firstPeriodCollateralPolicy": "Fold"} if fold else {}),
        **({"reinvestment": reinvestment} if reinvestment else {}),
        "expenses": [
            {"expenseName": "ServicingFee", "groupNum": 1, "formula": serv,
             "description": f"Servicing fee: 1/12 of {f['servicing_pct']}% of the Pool Balance"
                            + (f", with the administration fee (1/12 of {f['admin_pct']}%)"
                               if f.get("admin_pct") and admin_floor is None else "")},
            *acolt,
            *floored,
            {"expenseName": "TrustFees", "groupNum": 1, "formula": trust_formula,
             "description": trust_desc},
        ],
        "unifiedWaterfall": {
            **({"computedVariables": computed} if computed else {}),
            "steps": [
                {"type": "EXPENSE", "expenses": ["ServicingFee", *[e["expenseName"] for e in acolt + floored], "TrustFees"]},
                {"type": "INTEREST", "structure": grouped("interest_group")},
                {"type": "PRINCIPAL", "source": "scheduled", "default": grouped("principal_group", ["CERTIFICATE"])},
                {"type": "PRINCIPAL", "source": "unscheduled", "default": grouped("principal_group", ["CERTIFICATE"])},
                {"type": "PRINCIPAL", "source": "recovery", "default": grouped("principal_group", ["CERTIFICATE"])},
                {"type": "WRITEDOWN", "structure": seq(["CERTIFICATE"] + inside[::-1])},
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
        unit = ("PPA" if f.get("ppa_curve") or f.get("cpr_curve") else
                "CPR" if f.get("prepay_model") == "CPR" else "ABS")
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
            elif pc:
                # CPR on the pool's current balance: a flat CPR (prepay_model "CPR": "the
                # Receivables prepay in full at the specified CPR during each Collection Period"), or
                # s% of a CPR curve by month of a receivable's life (cpr_curve, CPR % at 100%: SMART
                # "a CPR of 0.00% per annum [in month one] ... increase by one-third of 1.00% per annum
                # in each subsequent month until reaching 20.00% per annum in month 61"), month n of
                # life = age + t. Monthly: SMM = 1 - (1 - CPR)^(1/12).
                curve = f.get("cpr_curve")
                v = []
                for t in range(1, len(pc["principal"]) + 1):
                    n = int(pc.get("age", 0)) + t
                    c = s / 100.0 * curve[min(n, len(curve)) - 1] if curve else s
                    v.append(100.0 * (1 - (1 - min(c, 100.0) / 100.0) ** (1 / 12)))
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
                    lag = (py - fy) * 12 + pm - fm
                    # A pre-funded line is not in the pool before its cut-off date: it prepays
                    # nothing then, and from its first payment month on as a receivable that age.
                    v = [0.0] * lag if i in prefunded else []
                    for t in range(1, rem + (0 if i in prefunded else lag) + 1):
                        den = 1 - a * (orig - rem + t - 1)
                        v.append(100.0 if den <= a else 100.0 * a / den)
                    vec[str(i)] = {"cprVector": v}
                for k, sl in enumerate(f.get("scheduled_lines") or [], len(f["replines"]) + 1):
                    # In month t a scheduled-payment line `age` months old at the cut-off is a
                    # receivable in month age + t of its life.
                    v = []
                    for t in range(1, len(sl["payments"]) + 1):
                        den = 1 - a * (int(sl["age"]) + t - 1)
                        v.append(100.0 if den <= a else 100.0 * a / den)
                    vec[str(k)] = {"cprVector": v}
                sc["calcCollateral"]["assumptions"].update(prepaymentType="SMM", cpr=0.0)
                sc["calcCollateral"]["assetAssumptions"] = vec
            if reinvestment:
                # The bought pools prepay at the scenario's ABS, each from its own age (the engine's
                # reinvestment assumptions; the rep lines keep their own vectors).
                sc["waterfall"]["assumptions"] = {"cpr": s, "cdr": 0.0, "severity": 0.0, "delinquency": 0.0,
                                                  "advancing": 0.0, "prepaymentType": "ABS"}
            if basis == "walToCall":
                sc["waterfall"] = {**sc["waterfall"], "triggerForecasts": [{"alwaysTrigger": True, "groupNum": 1,
                                                         "triggerName": "CleanUp"}]}
            if sc["expectedWal"]:
                scenarios.append(sc)
    return {
        "graamflowsRun": 1, "dealName": f["name"], "collateralDate": proj.isoformat(),
        "description": ("Auto lease trust; the pool's securitization value schedule as one asset" if lease
                        else "Receivables trust; the pool's printed scheduled cash flows as one asset" if pc
                        else "Auto loan trust; the prospectus's hypothetical pools as rep lines"),
        "calcCollateral": {"assets": assets, "projectionDate": proj.isoformat(), "settleDate": f["closing"]},
        "waterfall": {"deal": deal, "projectionDate": proj.isoformat(), "settleDate": f["closing"]},
        "walField": "balanceWal", "walTolerance": 0.15, "walDiffDecimals": 3, "scenarios": scenarios,
    }


if __name__ == "__main__":
    f = json.loads(Path(sys.argv[1]).read_text())
    Path(sys.argv[2]).write_text(json.dumps(build_run(f), indent=1))
