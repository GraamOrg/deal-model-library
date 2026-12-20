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


def note_to_pool_ratio(f: dict, when: dt.date) -> float:
    """Notes / pool once the Specified OC binds (pct, not the floor), at the reserve level then."""
    step = f.get("reserve_step_date")
    res = f["reserve_pct"] if not step or when < d(step) else f["reserve_pct_after"]
    return (1 + res / 100) * (1 - f["spec_oc_pct"] / 100)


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
        pool = notes / note_to_pool_ratio(f, d(f["first_dist"]))
        if pool < f["pool"] * f["cleanup_pct"] / 100:
            continue
        ts.append(t)
        ps.append(pool)
    return np.array(ts), np.array(ps)


def fit_replines(f: dict, terms=range(3, 361, 3)) -> list[tuple[int, float]]:
    ts, ps = target_pool_path(f)
    terms = list(terms)
    A = np.stack([level_pay_balance(m, f["borrower_rate"], ts) for m in terms], axis=1)
    # Pin the starting balance hard.
    A = np.vstack([A, 50 * np.ones(len(terms))])
    b = np.concatenate([ps / f["pool"], [50.0]])
    w, _ = nnls(A, b)
    w = w / w.sum()
    return [(m, f["pool"] * wi) for m, wi in zip(terms, w) if wi * f["pool"] > 1.0]


def pool_yield(f: dict) -> float:
    lib = f["libor"] + f["sap_margin_libor"]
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
    for i, (term, bal) in enumerate(lines, 1):
        assets.append({
            "assetName": f"L{i:02d}-{term}m", "assetId": str(i), "groupNum": "1",
            "interestRateType": "FRM", "originalDate": f["cutoff"],
            "originalBalance": round(bal, 2), "currentBalance": round(bal, 2),
            "originalInterestRate": f["borrower_rate"], "currentInterestRate": f["borrower_rate"],
            "originalAmortizationTerm": term, "serviceFee": fee, "dayCount": "30/360",
        })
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
    waterfall = {
        "steps": [
            {"type": "EXPENSE", "expenses": ["ServicingFee", "AdministrationFee"]},
            {"type": "INTEREST", "structure": seq(names)},
            {"type": "PRINCIPAL", "source": "scheduled", "default": seq(names + ["CERTIFICATE"])},
            {"type": "PRINCIPAL", "source": "unscheduled", "default": seq(names + ["CERTIFICATE"])},
            {"type": "PRINCIPAL", "source": "recovery", "default": seq(names + ["CERTIFICATE"])},
            {"type": "WRITEDOWN", "structure": seq(["CERTIFICATE"] + names[::-1])},
            {"type": "RESERVE_DEPOSIT", "tranche": "RESERVE"},
            {"type": "EXCESS_TURBO", "ocTarget": {"targetPct": round(oc_pct, 8),
                                                   "floorAmt": f["spec_oc_floor"], "formulaType": "max",
                                                   "cutoffBalance": pool}, "structure": seq(names)},
            {"type": "EXCESS_RELEASE", "structure": {"type": "SINGLE", "tranche": "CERTIFICATE"}},
        ],
        "executionOrder": ["EXPENSE", "INTEREST", "PRINCIPAL_SCHEDULED", "PRINCIPAL_UNSCHEDULED",
                           "PRINCIPAL_RECOVERY", "WRITEDOWN", "RESERVE_DEPOSIT", "EXCESS_TURBO",
                           "EXCESS_RELEASE"],
    }
    serv_month = f["servicing_per_borrower"] * f["borrowers"]
    deal = {
        "dealName": f["name"], "dealType": "student_abs", "firstPeriodCollateralPolicy": "Fold", "cutoffDate": f["cutoff"],
        "closingDate": f["closing"], "firstPaymentDate": f["first_dist"],
        "balanceAtIssuance": pool, "collateralBalance": pool,
        "tranches": tranches, "unifiedWaterfall": waterfall,
        "expenses": [
            {"expenseName": "ServicingFee", "groupNum": 1,
             "formula": f"Math.Min(begin_balance / {pool:.2f} * {serv_month:.2f}, begin_balance * {f['servicing_cap_pct']/100:.6f} / 12)",
             "description": f"Primary servicing fee: ${f['servicing_per_borrower']:.2f} a month per borrower on {f['borrowers']:,} borrowers, running off with the pool, capped at 1/12 of {f['servicing_cap_pct']}% of the pool"},
            {"expenseName": "AdministrationFee", "groupNum": 1, "formula": f"{f['admin_fee']}",
             "description": f"Administration fee: ${f['admin_fee']:,} a month"},
        ],
        "triggers": [{"triggerName": "CleanUp", "triggerType": "COLLATERAL_VALUE", "groupNum": "1",
                      "isMandatory": False, "triggerParam": str(f["cleanup_pct"]),
                      "description": "Optional redemption when the pool falls to the clean-up threshold"}],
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
        "description": "FFELP student loan trust; rep lines fitted to the 0% CPR decrement tables",
        "calcCollateral": {"assets": assets, "projectionDate": proj, "settleDate": f["closing"]},
        "waterfall": {"deal": deal, "projectionDate": proj, "settleDate": f["closing"]},
        "walField": "balanceWal", "walTolerance": 0.15, "walDiffDecimals": 3,
        "scenarios": scenarios,
    }


if __name__ == "__main__":
    f = json.loads(Path(sys.argv[1]).read_text())
    Path(sys.argv[2]).write_text(json.dumps(build_run(f), indent=1))
