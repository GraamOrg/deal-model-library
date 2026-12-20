"""WFCIT's monthly trustee reports → ``POST /api/revolving`` requests and the printed figures each
is held to. A port of Graam harmony's de-linked note replay (``graam.edgar.delinked_replay``) for
this one trust: ``note_period``, ``terms_of``, ``tranche_request``, ``opening_request``,
``month_body``, ``seed_history`` and the figures ``_score_mapped_notes`` and ``_score_tranche``
compare, unchanged in what they send. Pure; no model is called.

A month is one request. Harmony runs a window of months as a chain, each month opening on the
engine's close of the month before (a floating tranche's rate is printed, not projected). A
library deal is a file of independent requests, so each month here is harmony's replay of a
window of that one statement: it opens on the printed state the statement before leaves (each
tranche's outstanding amount, its funding balance, its prior numerator) and the three printed
months before it seed the early redemption test. Every pool figure is printed and goes in as an
input; what comes out (the series' share of finance, principal and defaults, the servicing fee,
each tranche's interest, Nominal Liquidation Amount, funding account and required subordinated
amounts) is compared with the same statement.
"""
from __future__ import annotations

import copy
import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import delinked_notes as card_delinked
import wfcit_program as wp
from statement import ClassPayment, Statement, series_figure

# ---- dates -------------------------------------------------------------------------------------


def period_end(distribution: str) -> date:
    """The last day of the monthly period a distribution date pays: the month before it."""
    return date.fromisoformat(distribution).replace(day=1) - timedelta(days=1)


def period_start(distribution: str) -> date:
    return period_end(distribution).replace(day=1)


def month_end_before(distribution: str) -> date:
    """The statement date a run opens on: the close of the period before this distribution's."""
    return period_start(distribution) - timedelta(days=1)


# ---- a tranche as the statements print it -------------------------------------------------------

_NAMED_TRANCHE_RE = re.compile(r"\d{4}-([A-D])\d+")


def tranche_name(c: ClassPayment) -> str:
    """``Class A`` of ``2024-1`` as its 424B names it: ``A(2024-1)``."""
    m = _NAMED_TRANCHE_RE.fullmatch(c.series or "")
    if m and m[1] == c.class_name[-1]:
        return c.series or ""
    return f"{c.class_name[-1]}({c.series})"


def tranche_figure(st: Statement, c: ClassPayment, key: str) -> Optional[float]:
    slug = c.class_name.lower().replace(" ", "_")
    return st.collateral.get(f"{c.series}|{slug}_{key}")


def principal_funding(st: Statement, c: ClassPayment, side: str) -> Optional[float]:
    key = card_delinked.balance_key(side, c.class_name, "principal_funding")
    return st.collateral.get(series_figure(c.series or "", key))


def note_period(st: Statement) -> Dict[str, Any]:
    """One month's printed pool figures as ``actualPeriods`` takes them. WFCIT's recoveries are
    finance (its 424B): the printed finance collections already hold them, so what goes in is the
    part the engine does not add back. No new-receivables line prints: the roll gives it, and holds
    any account addition and dilution, which the statements net away."""
    c = st.collateral
    gross, recoveries = c[wp.GROSS_LOSSES], c.get("recoveries") or 0.0
    principal = c["principal_collections"]
    begin, end = c["beginning_principal_receivables"], c["ending_principal_receivables"]
    pe = period_end(st.distribution_date or "")
    return {
        "beginningBalance": begin,
        "newReceivables": end - begin + principal + gross,
        "principalCollections": principal,
        "financeCollections": c["finance_collections"] - recoveries,
        "recoveries": recoveries,
        "chargeOffs": gross,
        "dilution": 0.0,
        "endingBalance": end,
        "days": monthrange(pe.year, pe.month)[1],
        "allocationBalance": sum(c.get(k) or 0.0 for k in wp.ALLOCATION_BASE),
    }


@dataclass
class Terms:
    """A tranche as the window sees it."""

    name: str
    letter: str
    issuance: str
    balance: float
    first_month: str
    last_month: str
    source: str
    floating: bool
    rates: Dict[str, float] = field(default_factory=dict)
    deposits: List[Tuple[str, float]] = field(default_factory=list)
    first_pay: Optional[str] = None
    closing: Optional[str] = None
    expected: Optional[str] = None
    scheduled_start: Optional[str] = None
    required: Dict[str, float] = field(default_factory=dict)
    coupon: Optional[float] = None
    servicing_pct: Optional[float] = None
    accumulation_periods: Optional[int] = None


def _juniors(letter: str) -> Tuple[str, ...]:
    return tuple(wp.CLASS_ORDER[wp.CLASS_ORDER.index(letter) + 1 :])


def _stated_servicing_fee(reads: Sequence[Dict[str, Any]]) -> Optional[float]:
    fees = {r.get("servicing_fee_pct") for r in reads if r.get("servicing_fee_pct") is not None}
    return fees.pop() if len(fees) == 1 else None


def junior_terms(reads: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """What a middle class requires of the classes below it, as every Class A 424B's worked example
    states it, and their servicing fee. Raises ``ValueError`` where no read states them or two
    differ: a stand-in would read as a tie."""
    seen = {
        tuple(sorted((k, tuple(sorted(v.items()))) for k, v in r["junior_required_pct"].items()))
        for r in reads
        if r.get("junior_required_pct")
    }
    if len(seen) != 1:
        raise ValueError(
            "no Class A prospectus read states what Class B and Class C require of the classes "
            "below them"
            if not seen
            else f"Class A prospectuses state different middle-class percentages: {seen}"
        )
    required = {k: dict(v) for k, v in seen.pop()}
    return {"servicing_pct": _stated_servicing_fee(reads), "required": {"A": {}, **required}}


def _read_terms(t: Terms, read: Optional[Dict[str, Any]], stated: Dict[str, Any]) -> None:
    """A tranche's terms from its 424B; one that did not read is refused by name."""
    if not read:
        return
    row = (read.get("classes") or [{}])[0]
    t.floating = row.get("coupon_type") == "floating"
    t.coupon = None if t.floating else row.get("coupon_pct")
    t.closing = read.get("closing_date")
    t.first_pay = read.get("first_payment_date") or row.get("first_payment_date")
    t.expected = row.get("expected_date")
    t.scheduled_start = read.get("accumulation_start")
    t.accumulation_periods = read.get("accumulation_periods")
    t.required = dict(read.get("required_subordination_pct") or {})
    t.servicing_pct = read.get("servicing_fee_pct")
    t.required = {**stated["required"].get(t.letter, {}), **t.required}
    if t.servicing_pct is None:
        t.servicing_pct = stated["servicing_pct"]
    unread = [
        name
        for name, value in (
            ("coupon", 0.0 if t.floating else t.coupon),
            ("closing date", t.closing),
            ("first payment date", t.first_pay),
            ("servicing fee", t.servicing_pct),
        )
        if value is None
    ]
    unread += [f"required subordinated percentage of Class {j}" for j in _juniors(t.letter)
               if j not in t.required]
    if unread:
        raise ValueError(f"{t.name}: its prospectus did not read: {', '.join(unread)}.")


def terms_of(
    statements: Sequence[Statement], reads: Iterable[Dict[str, Any]], window: Sequence[Statement]
) -> Dict[str, Terms]:
    """Every tranche the window prints: its 424B where there is one (each Class A), else what its
    statements print (every Class B, C and D note: none has a 424B), their required percentages
    from the Class A 424Bs' worked example. ``statements`` is the history up to the window, so a
    deposit before it still counts."""
    reads = list(reads)
    by_name = {r["series"]: r for r in reads if r.get("series")}
    stated = junior_terms(reads)
    names = {tranche_name(c) for st in window for c in st.classes}
    out: Dict[str, Terms] = {}
    for st in statements:
        month = st.distribution_date or ""
        for c in st.classes:
            name = tranche_name(c)
            if name not in names:
                continue
            read = by_name.get(name)
            t = out.get(name)
            if t is None:
                t = out[name] = Terms(
                    name=name,
                    letter=c.class_name[-1],
                    issuance=c.series or "",
                    balance=c.original_balance or 0.0,
                    first_month=month,
                    last_month=month,
                    source="424B" if read else "statements",
                    floating=False,
                )
                _read_terms(t, read, stated)
            t.last_month = month
            if t.source == "statements" and t.servicing_pct is None:
                t.servicing_pct = st.collateral.get("servicing_fee_pct")
            if c.rate_pct is not None:
                t.rates[month] = c.rate_pct
            deposit = tranche_figure(st, c, "principal_funding_deposit")
            if deposit:
                t.deposits.append((month, deposit))
            if t.first_pay is None and c.interest:
                t.first_pay = month
    for t in out.values():
        if t.source == "statements":
            t.floating = len(set(t.rates.values())) > 1
            own = stated["required"].get(t.letter, {})
            t.required = {j: own[j] for j in _juniors(t.letter) if j in own}
            if t.servicing_pct is None:
                t.servicing_pct = stated["servicing_pct"]
            if t.servicing_pct is None:
                raise ValueError(f"{t.name}: no statement prints the servicing fee rate.")
    return out


def _inferred_closing(t: Terms, statements: Sequence[Statement]) -> Optional[str]:
    """A statement-only tranche's closing date, worked back from its first printed interest on
    30/360. Its first interest month is then a tie by construction, so it is not compared."""
    for st in statements:
        if st.distribution_date != t.first_pay:
            continue
        for c in st.classes:
            if tranche_name(c) == t.name and c.interest and c.rate_pct:
                days = round(c.interest * 360.0 * 100.0 / (t.balance * c.rate_pct))
                pay = date.fromisoformat(t.first_pay[:8] + "15")
                back = pay.year * 360 + (pay.month - 1) * 30 + 15 - days
                return date(
                    back // 360, (back % 360) // 30 + 1, max((back % 360) % 30, 1)
                ).isoformat()
    return None


def rate_of(t: Terms, month: str) -> float:
    """A tranche with a prospectus stays on its own coupon; any other takes the rate printed this
    month. A month with no printed rate is refused."""
    if t.coupon is not None:
        return t.coupon
    if month in t.rates:
        return t.rates[month]
    raise ValueError(f"{t.name}: no rate printed for {month}.")


def _accumulation(request: Dict[str, Any], t: Terms) -> None:
    """``printed`` (:data:`wfcit_program.ACCUMULATION`): a tranche deposits in the months it printed
    one, by what it printed; one that printed none yet deposits once, in its expected month."""
    if t.deposits:
        request["accumulationStart"] = period_start(t.deposits[0][0]).isoformat()
        request["expectedDate"] = t.deposits[-1][0]
        request["controlledAmount"] = [amount for _, amount in t.deposits]
    elif t.expected:
        request["accumulationStart"] = period_start(t.expected).isoformat()
        request["expectedDate"] = t.expected
        request["controlledAmount"] = [t.balance]


def tranche_request(t: Terms, month: str) -> Dict[str, Any]:
    """A tranche as it joins: closing date, first pay date, its one class, its required amounts."""
    klass: Dict[str, Any] = {
        "key": t.letter,
        "balance": t.balance,
        "originalBalance": t.balance,
        "coupon": rate_of(t, month),
    }
    if t.floating:
        klass["dayCount"] = "Actual/360"
    request: Dict[str, Any] = {
        "name": t.name,
        "group": wp.NOTE_SERIES,
        "classes": [klass],
        "writedownOrder": [t.letter],
        "fundedClasses": [t.letter],
        "fees": [{"name": "servicing", "rate": t.servicing_pct}],
        "requiredSubordination": dict(t.required),
        "state": {"phase": "REVOLVING"},
    }
    if t.closing and t.first_pay:
        request["closingDate"], request["firstPayDate"] = t.closing, t.first_pay
    _accumulation(request, t)
    return request


def frozen_at_open(
    t: Terms, first: Statement, history: Sequence[Statement]
) -> Optional[Tuple[float, float]]:
    """A tranche already accumulating when the month opens: its frozen numerator and percent."""
    month = first.distribution_date or ""
    if not t.deposits or t.deposits[0][0] >= month:
        return None
    started = next(st for st in history if st.distribution_date == t.deposits[0][0])
    base = sum(started.collateral.get(k) or 0.0 for k in wp.ALLOCATION_BASE)
    return t.balance, t.balance / base * 100.0


def opening_request(
    t: Terms,
    first: Statement,
    prior: Statement,
    months_run: int,
    history: Dict[str, List[float]],
    freeze_values: Optional[Tuple[float, float]],
    history_before: Optional[Statement],
) -> Dict[str, Any]:
    """A tranche alive when the month opens, on the printed opening state: its outstanding amount
    on this statement, its funding balance as the statement before ends it."""
    held_before = (
        next((k for k in history_before.classes if tranche_name(k) == t.name), None)
        if history_before is not None
        else None
    )
    request = tranche_request(t, first.distribution_date or "")
    c = next(k for k in first.classes if tranche_name(k) == t.name)
    held = next((k for k in prior.classes if tranche_name(k) == t.name), None)
    outstanding = tranche_figure(first, c, "outstanding_principal")
    if outstanding is None:
        raise ValueError(f"{t.name}: no printed outstanding amount on {first.distribution_date}.")
    request["classes"][0]["balance"] = outstanding
    state = request["state"]
    state["fundingAccount"] = principal_funding(prior, held, "ending") if held else 0.0
    state["priorFunding"] = (
        principal_funding(history_before, held_before, "ending")
        if held and history_before is not None and held_before is not None
        else 0.0
    )
    state["priorNumerator"] = held.beginning_balance if held else t.balance
    state["history"] = history
    if freeze_values:
        state["phase"] = "ACCUMULATING"
        state["frozenNumerator"], state["frozenPrincipalPct"] = freeze_values
        state["accumulationMonthsRun"] = months_run
    month = first.distribution_date or ""
    if not (t.first_pay and t.first_pay[:7] >= month[:7]):
        # Paid before: a whole month. One whose first payment is still ahead keeps its closing date.
        request.pop("closingDate", None)
        request.pop("firstPayDate", None)
    return request


def seed_history(before: Sequence[Statement]) -> Dict[str, List[float]]:
    """The printed rates of the three months before, for the 3-month early redemption test."""
    tail = [st.collateral for st in before[-3:]]
    return {
        "portfolioYield": [c["portfolio_yield_pct"] for c in tail],
        "baseRate": [c["base_rate_pct"] for c in tail],
        "excessSpread": [c["excess_spread_pct"] for c in tail],
    }


def month_body(program: Dict[str, Any], series: Sequence[Dict[str, Any]], st: Statement) -> Dict[str, Any]:
    """One month through ``POST /api/revolving``. The series takes the trust's interchange whole:
    it joins the series' finance as the engine's account earnings do, never the trust's pool."""
    period = note_period(st)
    period["interestAccountEarnings"], period["principalAccountEarnings"] = 0.0, 0.0
    period["interestAccountEarnings"] += st.collateral.get(wp.SERIES_ONLY_FINANCE) or 0.0
    return {
        "program": program,
        "statementDate": month_end_before(st.distribution_date or "").isoformat(),
        "distributionDay": 15,
        "poolBalance": period["beginningBalance"],
        "actualPeriods": [period],
        "series": list(series),
    }


def month_request(
    st: Statement, history: Sequence[Statement], reads: Sequence[Dict[str, Any]],
    program: Dict[str, Any],
) -> Tuple[Dict[str, Any], Dict[str, Terms]]:
    """``(request, terms)`` for one statement: harmony's ``replay_notes`` over a window of this one
    month, ``history`` the statements before it, oldest first. Raises ``ValueError`` naming what a
    month cannot run without."""
    month = st.distribution_date or ""
    if len(history) < 3:
        raise ValueError(f"{month}: the early redemption test needs the three statements before it")
    missing = [k for k in wp.POOL_KEYS if st.collateral.get(k) is None]
    if missing:
        raise ValueError(f"{month}: the statement does not print {', '.join(missing)}")
    terms = terms_of([*history, st], reads, [st])
    seeded = seed_history(history)
    prior, before_prior = history[-1], (history[-2] if len(history) > 1 else None)
    live: Dict[str, Dict[str, Any]] = {}
    for t in terms.values():
        if t.first_month < month:
            frozen = frozen_at_open(t, st, history)
            live[t.name] = opening_request(
                t, st, prior, sum(1 for m, _ in t.deposits if m < month), seeded, frozen,
                before_prior,
            )
    for t in terms.values():
        if t.first_month == month and t.name not in live:
            live[t.name] = tranche_request(t, month)
            if t.closing is None:
                closing = _inferred_closing(t, [*history, st])
                if closing is None:
                    raise ValueError(f"{t.name}: joins and no closing date can be worked back.")
                live[t.name]["closingDate"] = closing
                live[t.name]["firstPayDate"] = t.first_pay
    requests = []
    for name, request in live.items():
        out = copy.deepcopy(request)
        out["classes"][0]["coupon"] = rate_of(terms[name], month)
        requests.append(out)
    return month_body(program, requests, st), terms


# ---- what each month is held to -----------------------------------------------------------------

#: The note series' printed figures the engine reports as one field of the month's program row
#: (``periods[].notes``): (metric, printed key, engine field). The floating and principal shares
#: print as percentages the engine does not report on its own; the numerator they are taken on is
#: compared instead.
NOTE_CELLS = (
    ("numerator", "weighted_allocation_amount", "notes.numerator"),
    ("series_finance", "series_finance", "notes.financeAllocation"),
    ("series_principal", "series_principal", "notes.principalAllocation"),
    ("series_default", "series_default", "notes.investorDefault"),
    ("series_fee", "series_servicing_fee", "notes.feesPaid"),
)


def usd(v: float) -> str:
    """A dollar figure as the statements print it: to the cent."""
    return f"{v:,.2f}"


def expected_cells(
    st: Statement, terms: Dict[str, Terms], tranches: Optional[Iterable[str]] = None
) -> List[Dict[str, Any]]:
    """The printed figures this month's request is held to (harmony ``_score_mapped_notes`` and
    ``_score_tranche`` for WFCIT), as library expected cells. ``tranches`` limits the tranche
    figures to those named (a deal's own); the note series' figures are always held."""
    month = st.distribution_date or ""
    c0 = st.collateral
    cells: List[Dict[str, Any]] = []

    def cell(figure: str, printed: Optional[float], series: Optional[str] = None,
             klass: Optional[str] = None) -> None:
        if printed is None:
            return  # nothing printed: nothing to hold the engine to
        out: Dict[str, Any] = {"date": month}
        if series:
            out["series"] = series
        if klass:
            out["class"] = klass
        out.update(figure=figure, unit="usd", printed=usd(printed), report="10-D")
        cells.append(out)

    for _metric, key, figure in NOTE_CELLS:
        cell(figure, c0.get(key))
    wanted = set(tranches) if tranches is not None else None
    for c in st.classes:
        name = tranche_name(c)
        if wanted is not None and name not in wanted:
            continue
        t = terms.get(name)
        letter = c.class_name[-1]
        cell("tranche.openingNominalLiquidation", c.beginning_balance, name)
        cell("adjustedInvested", c.ending_balance, name)
        # WFCIT prints a tranche's outstanding amount after the month's payment.
        cell("balance", tranche_figure(st, c, "outstanding_principal"), name, letter)
        cell("scheduledPrincipal", c.principal or 0.0, name, letter)
        cell("fundingDeposit", tranche_figure(st, c, "principal_funding_deposit"), name)
        cell("fundingAccount", principal_funding(st, c, "ending"), name)
        # A statement-only tranche's first interest gave its closing date: it tests nothing.
        derived = t is not None and t.source == "statements" and t.first_pay == month
        if not derived:
            cell("interest", c.interest or 0.0, name, letter)
        for junior in ("B", "C", "D"):
            if junior == "B" and c.class_name != "Class A":
                continue
            cell(f"tranche.requiredSubordination.{junior}",
                 tranche_figure(st, c, f"required_sub_{junior.lower()}"), name)
        # Usage of the classes below, where printed. The engine reports only a class it used, so a
        # printed 0 has no engine figure to meet and is not listed.
        for junior in ("B", "C", "D"):
            used = tranche_figure(st, c, f"cumulative_usage_{junior.lower()}")
            if used:
                cell(f"tranche.usage.{junior}", used, name)
    return cells


#: Why a month's share-based figures cannot tie: the statement proves its share moved within the
#: month (a tranche joined on its closing date, so the printed weighted allocation amount is not the
#: month's opening numerator, or accounts were added), and each day's collections took that day's
#: share, which a run on one share a month cannot (harmony ``WHY_WEIGHTED_SHARE``).
WHY_SHARE_MOVED = (
    "the share moved within the month (a tranche issued or accounts added: the statement's weighted "
    "allocation amount is not the month's opening numerator), and the engine runs one share a month"
)
#: harmony ``WHY_ISSUED_NLA``.
WHY_ISSUED = (
    "issued in the month: the statement prints its beginning Nominal Liquidation Amount as 0 and "
    "the issue as the month's increase, where the run opens it at its balance"
)


def share_moved(st: Statement, prior: Statement) -> bool:
    """The statement proves the note series' share moved within the month: accounts were added or
    removed, or the printed weighted allocation amount is not the numerator the month opened on
    (the Nominal Liquidation Amounts the statement before ended on)."""
    c = st.collateral
    if c.get("principal_added") or c.get("principal_removed"):
        return True
    opened = sum(k.ending_balance or 0.0 for k in prior.classes)
    weighted = c.get("weighted_allocation_amount")
    return weighted is not None and abs(weighted - opened) > 1.0
