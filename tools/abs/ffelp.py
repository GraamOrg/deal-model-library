#!/usr/bin/env python3
"""Build a graam-flows run file for a FFELP student loan trust from facts read off its prospectus.

Deterministic, no LLM. The prospectus prints no rep lines, so the pool is a set of level-pay lines
fitted (non-negative least squares) to the run-off the 0% CPR decrement tables imply; the other
printed speeds are the test.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np
from scipy.optimize import nnls


def d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def months_between(a: dt.date, b: dt.date) -> int:
    return (b.year - a.year) * 12 + (b.month - a.month)


def level_pay_balance(term: int, rate_pct: float, months: np.ndarray) -> np.ndarray:
    """Remaining balance fraction of a level-pay loan after k months."""
    r = rate_pct / 1200.0
    k = np.clip(months, 0, term)
    if r == 0:
        return 1 - k / term
    return ((1 + r) ** term - (1 + r) ** k) / ((1 + r) ** term - 1)


# Months a line pays interest only before it amortizes: a loan in school, grace, deferment or
# forbearance at the cutoff pays no principal until its status ends.
IO_MONTHS = (0, 3, 6, 12, 18, 24)


def line_balance(term: int, io: int, rate_pct: float, months: np.ndarray) -> np.ndarray:
    """Remaining balance fraction of a line that is interest-only for `io` months, then level-pay
    over the rest of its term (the engine's IOTerm)."""
    months = np.asarray(months, dtype=float)
    return np.where(months <= io, 1.0, level_pay_balance(term - io, rate_pct, months - io))


def candidate_lines(terms=range(3, 361, 3)) -> list[tuple[int, int]]:
    return [(m, io) for m in terms for io in IO_MONTHS if io < m - 2]


def note_to_pool_ratio(f: dict, when: dt.date) -> float:
    """Notes / pool once the Specified OC binds (pct, not the floor), at the reserve level then."""
    step = f.get("reserve_step_date")
    res = f["reserve_pct"] if not step or when < d(step) else f["reserve_pct_after"]
    return (1 + res / 100) * (1 - f["spec_oc_pct"] / 100)


def period_of(f: dict, ym: str) -> int:
    """The collection period (months after the cutoff) a distribution in month `ym` pays from."""
    y, m = map(int, ym.split("-"))
    return months_between(d(f["cutoff"]), dt.date(y, m, 1)) - 1


def cap_int_releases(f: dict) -> list[tuple[str, float]]:
    """(distribution month, amount) the capitalized interest account releases into Available
    Funds: down to each listed balance, then all that is left on its last date."""
    if not f.get("cap_int_initial"):
        return []
    out, bal = [], f["cap_int_initial"]
    for ym, after in f.get("cap_int_steps") or []:
        if after < bal:
            out.append((ym, bal - after))
            bal = after
    if bal > 0:
        out.append((f["cap_int_final"], bal))
    return out


def cap_int_after(f: dict, months) -> np.ndarray:
    """The capitalized interest account's balance after `months` collection months."""
    months = np.asarray(months, dtype=float)
    return sum((np.where(months < period_of(f, ym), amt, 0.0) for ym, amt in cap_int_releases(f)),
               np.zeros_like(months))


def target_pool_path(f: dict) -> tuple[np.ndarray, np.ndarray]:
    """(months after cutoff, pool balance) at 0% CPR, from the printed decrement tables."""
    cutoff = d(f["cutoff"])
    ts, ps = [], []
    for i, ym in enumerate(f["decrement_dates"]):
        y, m = map(int, ym.split("-"))
        dist = dt.date(y, m, f["pay_day"])
        notes = sum(c["balance"] * f["decrement"][c["name"]]["0"][i] / 100 for c in f["classes"])
        if notes <= 0:
            continue
        # The distribution on the 25th pays from collections through the previous month end.
        t = months_between(cutoff, dt.date(y, m, 1)) - 1
        # The engine holds one OC target, the one in force at the first distribution, so the
        # pool is read off the notes at that ratio throughout (the reserve's step-down is not run).
        # The notes stand against the loans and the capitalized interest account's cash.
        pool = notes / note_to_pool_ratio(f, d(f["first_dist"])) - float(cap_int_after(f, [t])[0])
        if pool < f["pool"] * f["cleanup_pct"] / 100:
            continue
        ts.append(t)
        ps.append(pool)
    return np.array(ts), np.array(ps)


def fit_replines(f: dict) -> list[tuple[int, int, float]]:
    """(term, interest-only months, balance) lines fitted to the 0% CPR pool path."""
    ts, ps = target_pool_path(f)
    cands = candidate_lines()
    A = np.stack([line_balance(m, io, f["borrower_rate"], ts) for m, io in cands], axis=1)
    # Pin the starting balance hard.
    A = np.vstack([A, 50 * np.ones(len(cands))])
    b = np.concatenate([ps / f["pool"], [50.0]])
    w, _ = nnls(A, b)
    w = w / w.sum()
    return [(m, io, f["pool"] * wi) for (m, io), wi in zip(cands, w) if wi * f["pool"] > 1.0]


def sap_index(f: dict) -> tuple[str, float, float]:
    """The index the special allowance is paid on, its Exhibit I level and the pool's spread to it:
    one-month LIBOR, or the three-month commercial paper rate on trusts that predate the switch."""
    if f.get("libor") is not None and f.get("sap_margin_libor") is not None:
        return "one-month LIBOR", f["libor"], f["sap_margin_libor"]
    return "three-month commercial paper", f["cp"], f["sap_margin_cp"]


def pool_yield(f: dict) -> float:
    _, level, margin = sap_index(f)
    lib = level + margin
    share = f.get("tbill_share") or 0.0
    if not share:
        return lib
    tb = f["tbill"] + f["sap_margin_tbill"]
    return (1 - share) * lib + share * tb


def build_run(f: dict) -> dict:
    cutoff = d(f["cutoff"])
    # The engine's first collateral row is the month ending on projectionDate: the first
    # collection month after the cutoff.
    nxt = dt.date(cutoff.year + (cutoff.month // 12), cutoff.month % 12 + 1, 1)
    proj = (dt.date(nxt.year + (nxt.month // 12), nxt.month % 12 + 1, 1) - dt.timedelta(days=1)).isoformat()
    lines = fit_replines(f)
    py = pool_yield(f)
    fee = round(f["borrower_rate"] - py, 6)
    assets = []
    for i, (term, io, bal) in enumerate(lines, 1):
        assets.append({
            "assetName": f"L{i:02d}-{term}m" + (f"-io{io}" if io else ""), "assetId": str(i), "groupNum": "1",
            **({"ioTerm": io} if io else {}),
            "interestRateType": "FRM", "originalDate": f["cutoff"],
            "originalBalance": round(bal, 2), "currentBalance": round(bal, 2),
            "originalInterestRate": f["borrower_rate"], "currentInterestRate": f["borrower_rate"],
            "originalAmortizationTerm": term, "serviceFee": fee, "dayCount": "30/360",
        })
    loans = sum(a["currentBalance"] for a in assets)
    # The capitalized interest account is cash in the Adjusted Pool Balance, released into Available
    # Funds on its dates: one line per release, earning the reinvestment rate, paying in full in the
    # collection period before its distribution date, never prepaying and charged no servicing.
    cap_int = []
    for ym, amt in cap_int_releases(f):
        t = period_of(f, ym)
        cap_int.append({
            "assetName": f"CapInt-{ym}", "assetId": str(len(assets) + len(cap_int) + 1), "groupNum": "1",
            **({"ioTerm": t - 1} if t > 1 else {}),
            "interestRateType": "FRM", "originalDate": f["cutoff"],
            "originalBalance": round(amt, 2), "currentBalance": round(amt, 2),
            "originalInterestRate": f.get("reinvest_rate") or 0.0,
            "currentInterestRate": f.get("reinvest_rate") or 0.0,
            "originalAmortizationTerm": t, "serviceFee": 0.0, "dayCount": "30/360",
        })
    assets += cap_int
    pool = sum(a["currentBalance"] for a in assets)
    first = d(f["first_dist"])
    tranches = []
    for order, c in enumerate(f["classes"]):
        tranches.append({
            "trancheName": c["name"], "classReference": c["name"], "groupNum": "1",
            "originalBalance": c["balance"], "couponType": "Fixed", "fixedCoupon": c["wal_rate"],
            "trancheType": "Offered", "cashflowType": "PI", "kind": "funded_note",
            "firstPayDate": f["first_dist"], "payDay": f["pay_day"], "payDelay": 0,
            "dayCount": "Actual/360", "subordinationOrder": order,
        })
    notes_total = sum(c["balance"] for c in f["classes"])
    cert = round(pool - notes_total, 2)
    tranches.append({
        "trancheName": "RESERVE", "classReference": "RESERVE", "groupNum": "1",
        "originalBalance": f["reserve_initial"], "couponType": "None", "trancheType": "CapFundsReserve",
        "cashflowType": "Reserve", "kind": "reserve", "firstPayDate": f["first_dist"],
        "payDay": f["pay_day"], "payDelay": 0, "dayCount": "30/360",
        "subordinationOrder": len(f["classes"]) + 1,
        "reserveConfig": {"targetPct": f["reserve_pct"] / 100, "targetBase": "CurrentPoolBalance",
                          "cutoffPoolBalance": pool, "capAtNoteBalance": True},
    })
    tranches.append({
        "trancheName": "CERTIFICATE", "classReference": "CERTIFICATE", "groupNum": "1",
        "originalBalance": cert, "couponType": "None", "trancheType": "Certificate",
        "cashflowType": "PI", "kind": "certificate", "firstPayDate": f["first_dist"],
        "payDay": f["pay_day"], "payDelay": 0, "dayCount": "30/360",
        "subordinationOrder": len(f["classes"]),
    })
    names = [c["name"] for c in f["classes"]]
    seq = lambda xs: {"type": "SEQ", "children": [{"type": "SINGLE", "tranche": x} for x in xs]}
    # Notes / pool held by the Specified OC (pre reserve step-down); OC target as a share of pool.
    oc_pct = 1 - note_to_pool_ratio(f, first)
    if f["spec_oc_pct"]:
        oc_target = {"targetPct": round(oc_pct, 8), "floorAmt": f["spec_oc_floor"], "formulaType": "max",
                     "cutoffBalance": pool}
    else:
        # A fixed Specified Overcollateralization Amount F on the Adjusted Pool Balance (the pool
        # plus the reserve at its percentage r): notes = pool (1 + r) - F, so the overcollateralization
        # on the pool is F - r x pool.
        oc_target = {"targetPct": round(oc_pct, 8), "floorAmt": f["spec_oc_floor"], "formulaType": "sum_of",
                     "cutoffBalance": pool}
    waterfall = {
        "steps": [
            {"type": "EXPENSE", "expenses": ["ServicingFee", "AdministrationFee"]},
            {"type": "INTEREST", "structure": seq(names)},
            {"type": "PRINCIPAL", "source": "scheduled", "default": seq(names + ["CERTIFICATE"])},
            {"type": "PRINCIPAL", "source": "unscheduled", "default": seq(names + ["CERTIFICATE"])},
            {"type": "PRINCIPAL", "source": "recovery", "default": seq(names + ["CERTIFICATE"])},
            {"type": "WRITEDOWN", "structure": seq(["CERTIFICATE"] + names[::-1])},
            {"type": "RESERVE_DEPOSIT", "tranche": "RESERVE"},
            {"type": "EXCESS_TURBO", "ocTarget": oc_target, "structure": seq(names)},
            {"type": "EXCESS_RELEASE", "structure": {"type": "SINGLE", "tranche": "CERTIFICATE"}},
        ],
        "executionOrder": ["EXPENSE", "INTEREST", "PRINCIPAL_SCHEDULED", "PRINCIPAL_UNSCHEDULED",
                           "PRINCIPAL_RECOVERY", "WRITEDOWN", "RESERVE_DEPOSIT", "EXCESS_TURBO",
                           "EXCESS_RELEASE"],
    }
    serv_month = f["servicing_per_borrower"] * f["borrowers"]
    # The servicing fee runs on the loans: the pool less the capitalized interest account's cash,
    # whose balance at the start of each collection month is a scheduled variable.
    loan_bal = "(begin_balance - VAR('CapitalizedInterest'))" if cap_int else "begin_balance"
    sched = []
    if cap_int:
        last = max(period_of(f, ym) for ym, _ in cap_int_releases(f))
        for t in range(1, last + 2):
            mo = dt.date(cutoff.year + (cutoff.month - 1 + t) // 12, (cutoff.month - 1 + t) % 12 + 1, 1)
            end = (dt.date(mo.year + mo.month // 12, mo.month % 12 + 1, 1) - dt.timedelta(days=1))
            sched.append({"variableName": "CapitalizedInterest", "beginDate": mo.isoformat(),
                          "endDate": (end if t <= last else dt.date(2099, 12, 31)).isoformat(),
                          "value": round(float(cap_int_after(f, [t - 1])[0]), 2) if t <= last else 0.0,
                          "groupNum": 1})
    deal = {
        "dealName": f["name"], "dealType": "student_abs", "firstPeriodCollateralPolicy": "Fold", "cutoffDate": f["cutoff"],
        "closingDate": f["closing"], "firstPaymentDate": f["first_dist"],
        "balanceAtIssuance": pool, "collateralBalance": pool,
        "tranches": tranches, "unifiedWaterfall": waterfall,
        "expenses": [
            {"expenseName": "ServicingFee", "groupNum": 1,
             "formula": f"Math.Min({loan_bal} / {loans:.2f} * {serv_month:.2f}, {loan_bal} * {f['servicing_cap_pct']/100:.6f} / 12)",
             "description": f"Primary servicing fee: ${f['servicing_per_borrower']:.2f} a month per borrower on {f['borrowers']:,} borrowers, running off with the pool, capped at 1/12 of {f['servicing_cap_pct']}% of the pool"
                            + (f" (the in-school ${f['servicing_tiers']['in_school']:.2f} and grace ${f['servicing_tiers']['grace']:.2f} tiers are run at the all-other rate)" if f.get("servicing_tiers") else "")
                            + (f" (the cap is {f['servicing_cap_split']['non_consolidation']}% on non-consolidation and {f['servicing_cap_split']['consolidation']}% on consolidation loans, weighted by their shares at the cutoff)" if f.get("servicing_cap_split") else "")},
            {"expenseName": "AdministrationFee", "groupNum": 1, "formula": f"{f['admin_fee']}",
             "description": f"Administration fee: ${f['admin_fee']:,} a month"},
        ],
        "triggers": [{"triggerName": "CleanUp", "triggerType": "COLLATERAL_VALUE", "groupNum": "1",
                      "isMandatory": False, "triggerParam": str(round(f["cleanup_pct"] * loans / pool, 10)),
                      "description": "Optional redemption when the pool falls to the clean-up threshold"
                                     + (f" ({f['cleanup_pct']:g}% of the loans at issuance; the capitalized interest account is"
                                        " released by then, so the threshold is stated on the pool with its cash)" if cap_int else "")}],
        **({"scheduledVariables": sched} if sched else {}),
    }
    scenarios = []
    for j, cpr in enumerate(f["cpr"]):
        scenarios.append({
            "name": f"walToCall {cpr:g} CPR", "basis": "walToCall", "speed": cpr,
            "prepaymentType": "CPR",
            "calcCollateral": {"assumptions": {"cpr": cpr, "cdr": 0.0, "severity": 0.0,
                                               "delinquency": 0.0, "advancing": 0.0,
                                               "prepaymentType": "CPR"}},
            "waterfall": {"triggerForecasts": [{"alwaysTrigger": True, "groupNum": 1,
                                                "triggerName": "CleanUp"}]},
            "expectedWal": {c: f["wal"][c][j] for c in f["wal"]},
        })
    return {
        "graamflowsRun": 1, "dealName": f["name"], "collateralDate": f["cutoff"],
        "description": "FFELP student loan trust; rep lines fitted to the 0% CPR decrement tables"
                       + ("; the capitalized interest account as cash lines (CapInt-*) released on its dates" if cap_int else ""),
        "calcCollateral": {"assets": assets, "projectionDate": proj, "settleDate": f["closing"],
                           **({"assetAssumptions": {a["assetId"]: {"cpr": 0.0} for a in cap_int}} if cap_int else {})},
        "waterfall": {"deal": deal, "projectionDate": proj, "settleDate": f["closing"]},
        "walField": "balanceWal", "walTolerance": 0.15, "walDiffDecimals": 3,
        "scenarios": scenarios,
    }


if __name__ == "__main__":
    f = json.loads(Path(sys.argv[1]).read_text())
    Path(sys.argv[2]).write_text(json.dumps(build_run(f), indent=1))
