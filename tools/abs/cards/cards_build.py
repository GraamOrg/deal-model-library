"""A WFCIT Class A tranche's library deal from its 424B read and the trust's read 10-D statements:
the run.json (route ``revolving``) and the manifest's identity. Pure: no download, no engine.

One deal per public tranche (each Class A tranche has its own 424B; no Class B, C or D note has
one). Its scenarios are the last ``months`` statements that print it, one request a month
(``wfcit_replay.month_request``), each held to the note series' printed figures and the tranche's
own. Every request carries the whole note series, as the engine allocates by it.
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Dict, List, Optional, Sequence

import statement as cc
import wfcit_program as wp
import wfcit_replay as wr
from statement import Statement

#: The statements a deal is held to: harmony's ``series_tieout.TIEOUT_MONTHS``.
WINDOW = 24
SHELF = "wfcit"
SUBSECTOR = "credit-card"


def deal_id(series: str) -> str:
    """``A(2024-1)`` → ``WFCIT-2024-A1``."""
    m = re.fullmatch(r"([A-D])\((\d{4})-(\d+)\)", series)
    if not m:
        raise ValueError(f"not a WFCIT tranche name: {series!r}")
    return f"WFCIT-{m[2]}-{m[1]}{int(m[3])}"


def deal_name(series: str) -> str:
    return f"{wp.TRUST_NAME} WFCardSeries Class {series} Notes"


def contiguous(earlier: str, later: str) -> bool:
    return cc.months_after(earlier, later) == 1


def month_refusal(st: Statement, history: Sequence[Statement]) -> Optional[str]:
    """Why a month cannot run as a one-month replay of its own statement, or ``None``: its
    statement did not read clean, or the three statements before it are not the three months
    before it (the opening state and the 3-month test come from them)."""
    if st.status != "ok":
        return f"{st.distribution_date}: the statement did not read clean ({st.status}: " \
               f"{'; '.join(st.failures)[:300]})"
    if len(history) < 3:
        return f"{st.distribution_date}: history only (fewer than three statements before it)"
    chain = [*history[-3:], st]
    for a, b in zip(chain, chain[1:]):
        if not contiguous(a.distribution_date or "", b.distribution_date or ""):
            return (f"{st.distribution_date}: no statement on file for the month between "
                    f"{a.distribution_date} and {b.distribution_date}")
        if a.status != "ok":
            return f"{st.distribution_date}: the statement of {a.distribution_date} before it did not read clean"
    return None


def build_run(
    series: str,
    statements: Sequence[Statement],
    reads: Sequence[Dict[str, Any]],
    required_transferor_pct: Optional[float],
    months: int = WINDOW,
) -> Dict[str, Any]:
    """One tranche's deal: ``run`` (the run.json), ``used`` (the statement dates it is held to),
    ``refused`` (each month left out, and why), and the months the builder can explain a break in
    (``moved``: the statement proves the share moved within the month; ``issued``: the tranche
    joined that month). ``statements`` is every statement of the trust on file; ``reads`` every
    Class A 424B read (the middle classes' terms are the Class A 424Bs' worked example)."""
    dated = sorted((s for s in statements if s.distribution_date), key=lambda s: s.distribution_date or "")
    printing = [i for i, s in enumerate(dated) if any(wr.tranche_name(c) == series for c in s.classes)]
    program = wp.engine_program(required_transferor_pct)
    scenarios: List[Dict[str, Any]] = []
    out: Dict[str, Any] = {"used": [], "refused": [], "moved": [], "issued": []}
    for i in printing[-months:]:
        st, history = dated[i], dated[:i]
        month = st.distribution_date or ""
        why = month_refusal(st, history)
        if why is None:
            try:
                body, terms = wr.month_request(st, history, reads, program)
            except ValueError as e:
                why = f"{month}: {e}"
        if why is not None:
            out["refused"].append(why)
            continue
        scenarios.append({
            "name": f"trustee {month}",
            "revolving": {k: body[k] for k in ("statementDate", "poolBalance", "actualPeriods", "series")},
            "expected": wr.expected_cells(st, terms, [series]),
        })
        out["used"].append(month)
        if wr.share_moved(st, history[-1]):
            out["moved"].append(month)
        own = next(s for s in body["series"] if s["name"] == series)
        if "priorNumerator" not in own["state"]:
            out["issued"].append(month)
    if not scenarios:
        raise ValueError("no month of the window can run: " + "; ".join(out["refused"][:5]))
    latest = scenarios[-1]["revolving"]
    out["run"] = {
        "graamflowsRun": 1,
        "route": "revolving",
        "dealName": deal_name(series),
        "revolving": {"program": program, "distributionDay": 15, **latest},
        "scenarios": scenarios,
    }
    return out


#: The note series' figures a share that moved within the month throws off.
SHARE_FIGURES = ("notes.numerator", "notes.financeAllocation", "notes.principalAllocation",
                 "notes.investorDefault", "notes.feesPaid")


def break_reasons(built: Dict[str, Any], series: str) -> List[Dict[str, Any]]:
    """Reasons the builder can prove for a break, by (class, metric), each with the months it
    explains: the note series' share-based figures in a month the statement proves its share moved
    within, and the tranche's opening Nominal Liquidation Amount in the month it was issued. A
    reason goes on the manifest only where every break of its (class, metric) falls in those months
    (``build_cards.explain``)."""
    out = []
    if built["moved"]:
        why = f"{wr.WHY_SHARE_MOVED}: {', '.join(built['moved'])}"
        out += [{"class": "program", "metric": f, "reason": why, "why": wr.WHY_SHARE_MOVED,
                 "months": built["moved"]} for f in SHARE_FIGURES]
    if built["issued"]:
        out.append({"class": series, "metric": "tranche.openingNominalLiquidation",
                    "reason": f"{wr.WHY_ISSUED}: {', '.join(built['issued'])}",
                    "why": wr.WHY_ISSUED, "months": built["issued"]})
    return out


def manifest(
    series: str, read: Dict[str, Any], sources: List[Dict[str, Any]], builder: str
) -> Dict[str, Any]:
    closing = dt.date.fromisoformat(read["closing_date"])
    return {
        "schema_version": 1,
        "deal_id": deal_id(series),
        "name": deal_name(series),
        "classification": {"sector": "consumer", "subsector": SUBSECTOR, "shelf": SHELF,
                           "vintage": closing.year, "collateral": ["credit-card", "de-linked-notes"]},
        "offering": {"type": "registered", "closing_date": closing},
        "sources": sources,
        "model": {"file": "run.json", "builder_version": builder},
        "history": [{"version": 1, "date": dt.date.today(), "change": "Initial model."}],
    }
