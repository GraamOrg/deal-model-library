"""Port of Graam harmony's ``graam.edgar.card_wells``, unchanged but for its imports and
:func:`read_10d`, which reads the exhibit's HTML as harmony's ``card_statement`` does.

WF Card Issuance Trust: the WFCardSeries Monthly Noteholders' Statement (10-D EX-99.1) → a checked
``Statement``.

De-linked notes (``graam.edgar.card_delinked``), named ``A2024-1``: the issuance is the series.

Checked, on top of the tranches': gross and net charge-offs / average principal × 12 at the digits
printed; default amounts − recoveries = net charge-offs; delinquency buckets; portfolio yield − base
rate = the excess available funds percentage.
"""

from __future__ import annotations

import re
from typing import Any, Sequence, Tuple

import delinked_notes as card_delinked
import html_pages
import statement as cc
from statement import Statement, series_figure

_DATE_RE = re.compile(r"Distribution\s+Date\s+([A-Za-z]+\s+\d{1,2}\s*,\s*\d{4})", re.I)


def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.I)


_FIRST: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("average_principal_receivables", _rx(r"^average principal receivables")),
    ("transferor_interest", _rx(r"^end of monthly period transferor interest")),
    ("principal_added", _rx(r"^increase in principal receivables")),
    ("principal_removed", _rx(r"^decrease in principal receivables")),
    ("principal_collections", _rx(r"^principal receivables collections")),
    ("finance_collections", _rx(r"^finance charge receivables collections excluding")),
    ("interchange", _rx(r"^interchange$")),
    ("defaulted_amount", _rx(r"^default amounts$")),
    ("recoveries", _rx(r"^less: recovery amounts")),
    ("net_charge_offs", _rx(r"^net charge-offs$")),
    ("gross_charge_off_pct", _rx(r"^gross charge-off rate")),
    ("net_charge_off_pct", _rx(r"^net charge-off rate")),
    ("yield_pct", _rx(r"^yield \(")),
    ("portfolio_yield_pct", _rx(r"^portfolio yield")),
    ("base_rate_pct", _rx(r"^base rate")),
    ("excess_funds_pct", _rx(r"^excess available funds percentage")),
    ("excess_funds_3m_pct", _rx(r"^quarterly excess available funds")),
    ("payment_rate_pct", _rx(r"^principal payment rate")),
)
_DELINQUENT: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("dq_30_59", _rx(r"^30 to 59 days")),
    ("dq_60_89", _rx(r"^60 to 89 days")),
    ("dq_90_119", _rx(r"^90 to 119 days")),
    ("dq_120_149", _rx(r"^120 to 149 days")),
    ("dq_150_179", _rx(r"^150 to 179 days")),
    ("dq_180_plus", _rx(r"^180 or more days")),
)


def _read_wells_pool(pages: Sequence[Any], st: Statement) -> None:
    lines = cc.marked_lines([t for p in pages for t in p.tables])
    c = st.collateral
    for label, cells in lines:
        if label == "principal receivables" and len(cells) >= 2:
            cc.set_pool(st, cc.amount(cells[0]), cc.amount(cells[1]))
            break
    for key, rx in _FIRST:
        hit = next((b for a, b in lines if rx.search(a) and b), None)
        value = cc.amount(hit[0]) if hit else None
        if value is not None:
            c[key] = value
    for key, rx in _DELINQUENT:
        hit = next((b for a, b in lines if rx.search(a) and len(b) >= 3), None)
        value = cc.dollars(hit[2:]) if hit else None  # accounts | % | total receivables | %
        if value is not None:
            c[key] = value
    total = cc.total_below(lines, _DELINQUENT[-1][1])
    if total is not None and len(total) >= 3 and cc.dollars(total[2:]) is not None:
        c["dq_total"] = cc.dollars(total[2:])


def _check_wells_pool(st: Statement) -> None:
    c = st.collateral
    fail = st.failures.append
    if cc.POOL_ENDING not in c:
        fail("pool: no principal receivables printed")
        return
    cc.check_delinquency(st, [key for key, _ in _DELINQUENT], "dq_total")
    defaults, recoveries, net = (
        c.get(k) for k in ("defaulted_amount", "recoveries", "net_charge_offs")
    )
    if None not in (defaults, recoveries, net) and not cc.close(defaults - abs(recoveries), net):
        fail(f"pool: defaults {defaults:,.2f} − recoveries {recoveries:,.2f} ≠ net {net:,.2f}")
    average = c.get("average_principal_receivables")
    if average:
        for dollars, rate in (
            ("defaulted_amount", "gross_charge_off_pct"),
            ("net_charge_offs", "net_charge_off_pct"),
        ):
            if dollars in c and rate in c:
                worked = c[dollars] / average * 1200
                if not cc.rate_prints_as(worked, c[rate], 2):
                    fail(f"pool: {rate} prints {c[rate]:.2f}, the dollars give {worked:.2f}")
    a, b, excess = (c.get(k) for k in ("portfolio_yield_pct", "base_rate_pct", "excess_funds_pct"))
    if None not in (a, b, excess) and not cc.rate_prints_as(a - b, excess, 2):
        fail(f"pool: excess funds prints {excess:.2f}, yield less base rate is {a - b:.2f}")
    if None not in (c.get("principal_collections"), defaults, c.get(cc.POOL_BEGINNING)):
        added = c.get("principal_added", 0.0) - c.get("principal_removed", 0.0)
        c["derived_new_receivables"] = (
            c[cc.POOL_ENDING] - c[cc.POOL_BEGINNING] - added + c["principal_collections"] + defaults
        )


# ---- WFCIT: what the de-linked note replay reads (#6122 Stage 7) ------------------------------

_N = r"\$?\s*\(?\s*(-?[\d,]+\.\d+)\s*\)?"
_P = r"(-?\d+(?:\.\d+)?)\s*%"


def _words(label: str) -> str:
    """A printed label as a pattern any spacing matches."""
    return r"\s*".join(re.escape(w) for w in label.split())


#: Section III, "Trust" then "Series Allocation": (trust key, series key, label). Each prints both.
_COLLECTIONS = (
    ("principal_collections", "series_principal", _words("Principal Receivables Collections")),
    (
        "finance_collections",
        "series_finance",
        _words(
            "Finance Charge Receivables Collections Excluding Interchange and Investment Earnings"
        ),
    ),
    # Not "Excluding Interchange and Investment Earnings" (finance's label), nor "Servicer
    # Interchange" (one figure).
    ("interchange", "series_interchange", r"(?<!Servicer )" + _words("Interchange")),
    (
        "investment_earnings",
        "series_investment_earnings",
        r"(?<!and )" + _words("Investment Earnings"),
    ),
    ("defaulted_amount", "series_default", _words("Default Amounts")),
    ("total_servicing_fee", "series_servicing_fee", _words("Total Servicing Fee")),
)
#: Section III's one-figure lines of the series.
_SERIES_ONE = (
    ("available_funds", _words("Available Funds") + r"\s*" + _N),
    ("servicer_interchange", _words("Servicer Interchange") + r"\s*" + _N),
    ("net_servicing_fee", _words("Net Servicing Fee") + r"\s*" + _N),
    (
        "weighted_allocation_amount",
        _words("Weighted Average Available Funds Allocation Amount") + r"\s*" + _N,
    ),
    ("principal_allocation_pct", _words("Average Principal Investor Percentage") + r"\s*" + _P),
    ("floating_allocation_pct", _words("Average Floating Investor Percentage") + r"\s*" + _P),
)
#: Section VI: each rate prints for this month, then the two before it.
_RATES = (
    ("investor_default_pct", _words("Less: Investor Default Amounts")),
    ("weighted_interest_pct", _words("Weighted Average Interest Rates")),
    ("servicer_interchange_pct", _words("Plus: Servicer Interchange")),
    ("net_servicing_fee_pct", _words("Plus: Net Servicing Fee")),
    # The 3-month test's seed and the forecast's, under the names the note replay reads.
    ("excess_spread_pct", r"(?<!Quarterly )" + _words("Excess Available Funds Percentage")),
    ("excess_spread_3m_pct", _words("Quarterly Excess Available Funds Percentage")),
)
#: Section VIII's tables of tranches, by their head, each row a tranche ("A2024-1") and its dollars:
#: (head, next head, the keys of its columns, None for one not kept).
_TABLES: Tuple[Tuple[str, str, Tuple[Any, ...]], ...] = (
    (
        "E. Principal Funding Sub-Accounts",
        "F. Class C Reserve Sub-Accounts",
        (
            "beginning:principal_funding",
            "principal_funding_shortfall",
            "principal_funding_target",
            "principal_funding_deposit",
            "principal_funding_paid",
            None,
            "principal_funding_earnings",
            "ending:principal_funding",
        ),
    ),
    (
        "H. Class A Unused Subordinated Amount",
        "I. Class B Unused Subordinated Amount",
        (
            "required_sub_b",
            "required_sub_c",
            "required_sub_d",
            "unused_sub_b",
            "unused_sub_c",
            "unused_sub_d",
            "cumulative_usage_b",
            "cumulative_usage_c",
            "cumulative_usage_d",
        ),
    ),
    (
        "I. Class B Unused Subordinated Amount",
        "J. Class C Unused Subordinated Amount",
        (
            "required_sub_c",
            "required_sub_d",
            "unused_sub_c",
            "unused_sub_d",
            "cumulative_usage_c",
            "cumulative_usage_d",
        ),
    ),
    (
        "J. Class C Unused Subordinated Amount",
        "Early Redemption Events",
        ("required_sub_d", "unused_sub_d", "cumulative_usage_d"),
    ),
)
_ROW_RE = re.compile(r"\b([A-D])(\d{4}-\d+)((?:\s*\$?\s*\(?-?[\d,]+\.\d{2}\)?)+)")
_DOLLARS_RE = re.compile(r"\(?-?[\d,]+\.\d{2}\)?")


def _flat(pages: Sequence[Any]) -> str:
    text = " ".join(p.raw for p in pages)
    text = re.sub(r"\s*\|\s*", " ", text)
    text = re.sub(r"(\d)\s+,(\d)", r"\1,\2", text)  # a cell broken in two
    return re.sub(r"\s+", " ", text)


def _read_wfcit_tables(text: str, st: Statement) -> None:
    """Section VIII's principal funding (E), and the required subordinated amounts, unused amounts
    and usage of Classes A (H), B (I) and C (J), each row under its tranche's keys. A row whose
    figures do not fall one to a column is said, not guessed at."""
    c = st.collateral
    for head, end, keys in _TABLES:
        m = re.search(_words(head) + r"(.*?)(?:" + _words(end) + r"|$)", text)
        if not m:
            continue
        for letter, series, figures in _ROW_RE.findall(m[1]):
            values = [cc.amount(v) for v in _DOLLARS_RE.findall(figures)]
            if len(values) != len(keys):
                st.failures.append(
                    f"pool: {head}: {letter}{series} prints {len(values)} figures under "
                    f"{len(keys)} columns"
                )
                continue
            name = f"Class {letter}"
            for key, value in zip(keys, values):
                if key is None or value is None:
                    continue
                if ":" in key:
                    side, account = key.split(":")
                    c[series_figure(series, card_delinked.balance_key(side, name, account))] = value
                else:
                    c[series_figure(series, f"class_{letter.lower()}_{key}")] = value


def _read_wfcit_amounts(text: str, st: Statement) -> None:
    """Section VIII.A's three amounts a tranche, where its table's header was torn past reading
    (2024-10-15 prints the column labels interleaved): each is put only where the table left it
    unread, so a month the table read is unchanged."""
    m = re.search(
        _words("A. Principal Amounts as of the Distribution Date")
        + r"(.*?)(?:"
        + _words("B. Nominal Liquidation Amount")
        + r"|$)",
        text,
    )
    if not m:
        return
    by_name = {(k.class_name, k.series): k for k in st.classes}
    for letter, series, figures in _ROW_RE.findall(m[1]):
        values = [cc.amount(v) for v in _DOLLARS_RE.findall(figures)]
        k = by_name.get((f"Class {letter}", series))
        if len(values) != 3 or k is None:
            continue
        if k.original_balance is None:
            k.original_balance = values[0]
        for key, value in zip(("outstanding_principal", "adjusted_outstanding"), values[1:]):
            st.collateral.setdefault(series_figure(series, f"class_{letter.lower()}_{key}"), value)


def _read_wfcit_figures(text: str, st: Statement) -> None:
    """The lines the note replay reads that the tables do not keep, from the statement's text. Each
    is put only where it prints, so a line an older statement lacks stays unread, not 0:

    * the pool's principal receivables at the start and end of the month, under the names the note
      replay reads;
    * section III, the series' principal, finance (excluding interchange), interchange, investment
      earnings, defaults and total servicing fee (the trust's beside each), its available funds,
      servicer interchange and net servicing fee, its Weighted Average Available Funds Allocation
      Amount (the numerator, day-weighted where a tranche joins in the month) and its two shares;
    * section VI, this month's investor default rate, weighted interest rate, the two fee rates,
      excess available funds percentage and its quarterly average;
    * section VIII, each tranche's principal funding account and its required subordinated amounts
      and their usage (:func:`_read_wfcit_tables`), and its three amounts where the table's header
      was torn past reading (:func:`_read_wfcit_amounts`).

    The series takes 100% of the trust's interchange (section VI's footnote (8), 29 of 29 months
    print the two equal), so it is kept apart from the finance the share takes. Pure but for ``st``.
    """
    c = st.collateral
    if c.get(cc.POOL_BEGINNING) is not None:
        c["beginning_principal_receivables"] = c[cc.POOL_BEGINNING]
        c["ending_principal_receivables"] = c.get(cc.POOL_ENDING)
    section = re.search(_words("III. Collections and Allocations") + r"(.*?)" + r"IV\.", text)
    block = section[1] if section else ""
    for trust_key, series_key, label in _COLLECTIONS:
        # A footnote's mark can sit between the label and its figures: "... Earnings (4) $".
        m = re.search(label + r"\s*(?:\(\d\)\s*)?" + _N + r"\s*" + _N, block)
        if m:
            c.setdefault(trust_key, cc.amount(m[1]))
            c[series_key] = cc.amount(m[2])
    for key, pattern in _SERIES_ONE:
        m = re.search(pattern, block)
        if m:
            c[key] = cc.amount(m[1]) if not key.endswith("_pct") else float(m[1])
    for key, label in _RATES:
        m = re.search(label + r"\s*" + _P, text)
        if m:
            c[key] = float(m[1])
    _read_wfcit_tables(text, st)
    _read_wfcit_amounts(text, st)


def read_wells_statement(pages: Sequence[Any]) -> Statement:
    """A filing's statement, through the HTML layer, and the lines its note replay reads
    (:func:`_read_wfcit_figures`). Pure."""
    m = _DATE_RE.search(re.sub(r"\s+", " ", " ".join(p.raw[:800] for p in pages[:1])))
    date = cc.long_date(m[1]) if m else None
    if date is None:
        return cc.unreadable("no Distribution Date on the noteholders' statement")
    st = Statement(distribution_date=date)
    _read_wells_pool(pages, st)
    card_delinked.read_notes(pages, st)
    if not st.classes:
        return cc.unreadable("no tranches on the noteholders' statement", date)
    _read_wfcit_figures(_flat(pages), st)
    _check_wells_pool(st)
    return cc.with_status(st)


def read_10d(html: bytes | str) -> Statement:
    """A WFCIT 10-D's EX-99.1 (the WFCardSeries Monthly Noteholders' Statement), as HTML, read as
    harmony's ``card_statement`` reads it: the HTML layer's pages, then
    :func:`read_wells_statement`. Pure."""
    return read_wells_statement(html_pages.html_pages(html))
