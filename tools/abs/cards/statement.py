"""A trustee statement as the card readers build it, and what they share: a port of the pieces of
Graam harmony's ``graam.edgar.remittance`` (``ClassPayment``, ``Statement``, ``check_statement``),
``student_statement`` (``_amount``, ``_cells``), ``family_readers`` (``series_figure``) and
``card_common`` that the WF Card Issuance Trust reader needs, unchanged. Pure; no model is called.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

#: harmony ``family_readers``: the pool's balances at both ends, and a series' figure key.
POOL_BEGINNING = "beginning_pool_balance"
POOL_ENDING = "ending_pool_balance"
SERIES_SEPARATOR = "|"
#: harmony ``remittance.TOLERANCE``: the statements' own arithmetic, to the cent.
TOLERANCE = 0.015


def series_figure(series: str, key: str) -> str:
    """The ``Statement.collateral`` key of one series' monthly figure."""
    return f"{series}{SERIES_SEPARATOR}{key}"


def series_failure(series: str, failure: str) -> str:
    """A failure that is this series' and no other's."""
    return f"{series}: {failure}"


@dataclass
class ClassPayment:
    """One class's distribution in one month, as the statement prints it."""

    class_name: str
    cusip: str = ""
    notional: bool = False
    rate_pct: Optional[float] = None
    original_balance: Optional[float] = None
    beginning_balance: Optional[float] = None
    principal: Optional[float] = None
    interest: Optional[float] = None
    prepayment_penalties: Optional[float] = None
    realized_loss: Optional[float] = None
    total: Optional[float] = None
    ending_balance: Optional[float] = None
    current_credit_support_pct: Optional[float] = None
    original_credit_support_pct: Optional[float] = None
    # From the interest reconciliation table.
    accrual_period: Optional[str] = None
    accrual_days: Optional[float] = None
    accrued_interest: Optional[float] = None
    ppis: Optional[float] = None
    distributable_interest: Optional[float] = None
    #: This month's interest shortfall (negative = a payback of earlier shortfalls).
    shortfall: Optional[float] = None
    prior_shortfall: Optional[float] = None
    cumulative_shortfall: Optional[float] = None
    #: Interest paid as the interest reconciliation table prints it (checked against ``interest``).
    interest_table_paid: Optional[float] = None
    #: CTSLink's "Distributable Certificate Interest Adjustment": interest paid over (or under) what
    #: was distributable, printed apart from the shortfall — CSAIL 2018-CX11 F-RR 2021-04 was paid
    #: 287,704.34 back this way, its shortfall column 0.
    adjustment: Optional[float] = None
    #: CTSLink's "WAC Cap Shortfall".
    wac_cap_shortfall: Optional[float] = None
    #: CREFC's "Payback of Prior Realized Losses" and "Additional Interest Distribution Amount".
    loss_payback: Optional[float] = None
    additional_interest: Optional[float] = None
    #: Citi's "Non-Cash Balance Change" ("Deferred Interest" to 2022): what moved the class's
    #: balance with no cash paid (``graam.edgar.citi_statement``).
    balance_change: Optional[float] = None
    #: A floater's index and spread as printed (``graam.edgar.student_statement``).
    index: Optional[str] = None
    spread_pct: Optional[float] = None
    #: A master trust's series: one CIK, many series, each with its own Class A (harmony#6122).
    #: None on a trust that is one deal, and ``Statement.to_dict`` then leaves it out.
    series: Optional[str] = None

    @property
    def key(self) -> Tuple[Optional[str], str]:
        """What names the class within its trust."""
        return (self.series, self.class_name)

    @property
    def label(self) -> str:
        return f"{self.series} {self.class_name}" if self.series else self.class_name


@dataclass
class Statement:
    """One distribution statement: its dates, its classes, and the checks it passed or failed."""

    distribution_date: Optional[str]
    determination_date: Optional[str] = None
    record_date: Optional[str] = None
    classes: List[ClassPayment] = field(default_factory=list)
    #: The statement's own subtotal / total rows ("Regular SubTotal", "Totals", "Deal Distribution
    #: Total" …) by label, and the classes each one sums (the rows above it, back to the previous
    #: subtotal — every class for a deal total).
    totals: Dict[str, Dict[str, Optional[float]]] = field(default_factory=dict)
    total_members: Dict[str, List[str]] = field(default_factory=dict)
    #: The collateral's principal this period, from the Cash Reconciliation (every layout prints
    #: it): ``scheduled_principal``, ``principal_prepayments``, ``collection_after_maturity``,
    #: ``liquidation_recoveries``, ``curtailments``, ``principal_adjustments``,
    #: ``interest_adjustments`` — the lines the statement printed. An adjustment corrects an
    #: earlier month: WFCM 2026-5C10 paid A-1 $1,488.68 of loan 11 principal in 2026-07 the loan
    #: did not owe, and took it back in 2026-08 as Principal Adjustments (1,488.68).
    collateral: Dict[str, float] = field(default_factory=dict)
    #: ``ok`` (every check passed), ``check_failed`` (read, with ``failures``), ``unreadable`` (no
    #: layout this reader knows), ``not_fetched`` (EDGAR did not serve it — worth asking again),
    #: ``reader_error`` (the reader crashed: a bug here, not the filing's) or ``foreign`` (another
    #: trust's statement filed under this CIK: ``assemble_history``).
    status: str = "ok"
    failures: List[str] = field(default_factory=list)
    #: Checks that could not run, as sentences: a figure one needs did not read, or the layout
    #: prints no such table. ``ok`` says no check failed, not that every check ran.
    skipped: List[str] = field(default_factory=list)
    #: Where it came from on EDGAR (set by ``trustee_history``).
    accession: Optional[str] = None
    form: Optional[str] = None
    filing_date: Optional[str] = None
    document: Optional[str] = None
    url: Optional[str] = None
    #: Every document read, when a shelf spreads a statement across several (Chase prints three);
    #: ``document`` is the first. Empty, and left out of ``to_dict``, for a one-document statement.
    documents: List[str] = field(default_factory=list)

    #: A month two filings fold into: each figure the later filing changed, ``{key: [was, now]}``
    #: (``family_readers.later_filing``). Said, not judged: nothing here can tell which is right.
    restated: Dict[str, List[float]] = field(default_factory=dict)

    @property
    def read(self) -> bool:
        return self.status in ("ok", "check_failed")

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        # A trust that is one deal stores no series, no documents and nothing restated. Its rows do
        # gain ``skipped`` and each class's ``index`` and ``spread_pct``, empty or None.
        for c in d["classes"]:
            if c["series"] is None:
                del c["series"]
        for key in ("documents", "restated"):
            if not d[key]:
                del d[key]
        return d

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Statement":
        known = set(cls.__dataclass_fields__)
        st = cls(**{k: v for k, v in d.items() if k in known and k != "classes"})
        payment_fields = set(ClassPayment.__dataclass_fields__)
        st.classes = [
            ClassPayment(**{k: v for k, v in c.items() if k in payment_fields})
            for c in d.get("classes") or []
        ]
        return st


def _close(a: Optional[float], b: Optional[float]) -> bool:
    return a is not None and b is not None and abs(a - b) < TOLERANCE


def _twin_of_notional(name: str, notionals: Set[str]) -> bool:
    """ "X-A (Cert)" and "X-A (Exch)" are X-A again: its notional falls with no principal of its own
    (CSAIL 2017-CX10, 2017-C8, CSMC 2016-NXSR, every month the classes below it amortize)."""
    return re.sub(r"\s*\((?:cert|exch|ec)\)$", "", name, flags=re.I) in notionals


def check_statement(st: Statement) -> List[str]:
    """The statement's internal arithmetic: what fails, as sentences. Pure."""
    failures: List[str] = []
    notionals = {c.class_name for c in st.classes if c.notional}
    for c in st.classes:
        begin, principal, end = c.beginning_balance, c.principal, c.ending_balance
        balance = not c.notional and not _twin_of_notional(c.class_name, notionals)
        if balance and begin is not None and principal is not None and end is not None:
            moved = c.realized_loss or 0.0
            if not _close(begin - principal - moved + (c.balance_change or 0.0), end):
                failures.append(
                    f"{c.class_name}: beginning {begin:,.2f} − principal {principal:,.2f} − loss "
                    f"{c.realized_loss or 0:,.2f} ≠ ending {end:,.2f}"
                )
        if principal is not None and c.interest is not None and c.total is not None:
            if not _close(principal + c.interest + (c.prepayment_penalties or 0.0), c.total):
                failures.append(
                    f"{c.class_name}: principal + interest + penalties ≠ total {c.total:,.2f}"
                )
        paid = c.interest_table_paid
        if paid is not None and c.interest is not None and not _close(paid, c.interest):
            failures.append(
                f"{c.class_name}: interest {c.interest:,.2f} ≠ the interest table's {paid:,.2f}"
            )
    by_name = {c.class_name: c for c in st.classes}
    for label, row in st.totals.items():
        if label.startswith("interest "):
            stated = row.get("interest_table_paid")
            table = [by_name[n] for n in st.total_members.get(label, []) if n in by_name]
            summed = sum(c.interest_table_paid or 0.0 for c in table or st.classes)
            if stated is not None and not _close(summed, stated):
                failures.append(
                    f"{label}: interest paid sums to {summed:,.2f}, the table prints {stated:,.2f}"
                )
            continue
        members = [by_name[n] for n in st.total_members.get(label, []) if n in by_name]
        for key in ("beginning_balance", "principal", "interest", "ending_balance", "total"):
            stated = row.get(key)
            if stated is None:
                continue
            summed = sum(getattr(c, key) or 0.0 for c in members)
            if not _close(summed, stated):
                failures.append(
                    f"{label}: the classes' {key} sum to {summed:,.2f}, the statement prints {stated:,.2f}"
                )
    return failures


_AMOUNT_RE = re.compile(r"^\(?-?\(?(?:\d{1,3}(?:,\d{3})+|\d*)(?:\.\d+)?%?\)?%?$")
_DASH_RE = re.compile(r"^\(?[-–—]+\)?$")


def _amount(cell: Any) -> Optional[float]:
    """``"$(134,928.56)"`` → -134928.56, ``"$-"`` → 0.0, ``"6.16%"`` → 6.16; else ``None``."""
    # "$$ 88,723,178.76" (Navient 2014-1 2025-05), "$(134,928.56)".
    text = re.sub(r"[$\s]", "", str(cell or ""))
    if not text:
        return None
    # These reports are keyed by hand. Groups of three then two cents is a dollar figure whatever
    # separates them: "$21,420,182,57" (Navient 2014-1 2026-02), "$1.025,989.85" (Navient 2015-2
    # 2022-10), "$1.182.781.727.51" (SLM 2010-1 2011-05), "$173,230.304.47" (SLM 2012-2 2024-04).
    # "$1,020,772.88-": a stray dash (Navient 2014-8 2022-10). "$35,000,000.00.": a stray point
    # (SLM 2013-1 2023-09).
    text = re.sub(r"(?<=\d)[-.]$", "", text).replace(",.", ".")  # "$611,314,.92" (2014-1 2021-01)
    if re.fullmatch(r"\(?\d{1,3}(?:[.,]\d{3})+[.,]\d{2}\)?", text):
        digits = re.sub(r"[.,]", "", text)
        text = (
            f"{digits[:-3]}.{digits[-3:]}"
            if digits.endswith(")")
            else f"{digits[:-2]}.{digits[-2:]}"
        )
    if _DASH_RE.match(text):
        return 0.0
    if not _AMOUNT_RE.match(text):
        return None
    if not re.search(r"\d", text):  # "%", ")", "-%": a figure's mask with nothing keyed in it
        return None
    negative = "(" in text
    value = float(re.sub(r"[()%,]", "", text))
    return -abs(value) if negative else value




def _cells(row: Sequence[Any]) -> List[str]:
    """The row's filled cells. A lone "$" is a cell's mark, not its value (SLM 2011-2 2022-04)."""
    cells = (re.sub(r"\s+", " ", str(c or "")).strip() for c in row)
    return [c for c in cells if c and c != "$"]



#: A printed rate is compared at the digits it prints, to one unit of the last digit: the filers
#: work rates from unrounded shares, and Amex's print a unit off the dollars in two months of 245.
RATE_DIGITS = 4


_FOOTNOTE_MARK_RE = re.compile(r"[†‡*]+|(?<=\d)\(\d\)$")


def amount(cell: Any) -> Optional[float]:
    """``"$(134,928.56)"`` → -134928.56, ``"6.16 %"`` → 6.16, ``"N/A"`` → None. A footnote's
    mark is not the figure's: ``"$14,090,552,384.80†"`` (BACCT 2022-01), ``"$206,063.96(1)"``
    (WFN 2014-07)."""
    return _amount(_FOOTNOTE_MARK_RE.sub("", str(cell or "").strip()))


def dollars(cells: Sequence[str]) -> Optional[float]:
    """The first figure in ``cells`` that is not a percentage. A delinquency line prints a
    percentage beside its dollars, before them in some years (Amex 2014-02: ``0.35%``,
    ``104,055,642``) and after them in others; some years print percentages alone."""
    figures = (amount(c) for c in cells if not str(c).rstrip().endswith("%"))
    return next((v for v in figures if v is not None), None)


def row_cells(row: Sequence[Any]) -> List[str]:
    """A table row's filled cells, a lone "%" or ")" being its neighbour's."""
    return [c for c in _cells(row) if c not in ("%", ")")]


def label_key(text: str) -> str:
    """A label lower-cased, its whitespace closed up."""
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        "january february march april may june july august september october november "
        "december".split()
    )
}
_LONG_DATE_RE = re.compile(r"([A-Za-z]+)\.?\s+(\d{1,2})\s*,\s*(\d{4})")
_SHORT_DATE_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{2,4})")


def long_date(text: str) -> Optional[str]:
    """``"October 15, 2026"`` → ``"2026-10-15"``; the first such date in ``text``, else None."""
    for m in _LONG_DATE_RE.finditer(text or ""):
        month = _MONTHS.get(m[1].lower())
        if month:
            return f"{int(m[3]):04d}-{month:02d}-{int(m[2]):02d}"
    return None


def short_date(text: str) -> Optional[str]:
    """``"10/15/26"`` → ``"2026-10-15"``; the first such date in ``text``, else None."""
    m = _SHORT_DATE_RE.search(text or "")
    if not m:
        return None
    year = int(m[3])
    return f"{year + 2000 if year < 100 else year:04d}-{int(m[1]):02d}-{int(m[2]):02d}"


def months_after(earlier: str, later: str) -> int:
    """Calendar months from one ISO date to another."""
    return (int(later[:4]) - int(earlier[:4])) * 12 + int(later[5:7]) - int(earlier[5:7])


def month_after(period_end: str) -> str:
    """The first of the month after a period's end: a statement's month when its own date line
    cannot be believed. A statement is keyed by month, so the day does not join to anything."""
    year, month = int(period_end[:4]), int(period_end[5:7])
    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return f"{year:04d}-{month:02d}-01"


def close(a: Optional[float], b: Optional[float], within: float = 0.015) -> bool:
    return a is not None and b is not None and abs(a - b) < within


def rate_prints_as(rate: float, printed: float, digits: int = RATE_DIGITS) -> bool:
    """Whether a rate worked from dollars rounds to the figure the statement prints."""
    return abs(rate - printed) <= 1.0 * 10 ** (-digits) + 1e-9


@dataclass
class SeriesChecks:
    """Collects one series' failures, named so ``series_view`` can tell them from the pool's."""

    st: Statement
    series: str

    def fail(self, text: str) -> None:
        self.st.failures.append(series_failure(self.series, text))

    def put(self, key: str, value: Optional[float]) -> None:
        if value is not None:
            self.st.collateral[series_figure(self.series, key)] = value

    def get(self, key: str) -> Optional[float]:
        return self.st.collateral.get(series_figure(self.series, key))


def check_delinquency(
    st: Statement, buckets: Sequence[str], total: str, within: float = 0.03
) -> None:
    """The delinquency buckets the statement printed sum to its total, in dollars. A percentage
    read as dollars cannot pass: the rest of the row is nine digits away."""
    c = st.collateral
    if total in c and any(k in c for k in buckets):
        summed = sum_of(c.get(k) for k in buckets)
        if not close(summed, c[total], within):
            st.failures.append(
                f"pool: delinquency buckets sum to {summed:,.2f}, not {c[total]:,.2f}"
            )


def check_classes(st: Statement, series: str, classes: Sequence[ClassPayment]) -> None:
    """``remittance.check_statement`` over one series' classes: they do not know each other's."""
    view = Statement(distribution_date=st.distribution_date, classes=list(classes))
    st.failures.extend(series_failure(series, f) for f in check_statement(view))


def issuance(label: str) -> str:
    """``"2010-01"`` and ``"2010-1"`` are one issuance: the shelves print both."""
    year, _, rest = label.strip().partition("-")
    return f"{year}-{int(rest)}" if rest.isdigit() else label.strip().upper()


def set_pool(st: Statement, beginning: Optional[float], ending: Optional[float]) -> None:
    if beginning is not None:
        st.collateral[POOL_BEGINNING] = beginning
    if ending is not None:
        st.collateral[POOL_ENDING] = ending


def with_status(st: Statement) -> Statement:
    st.status = "check_failed" if st.failures else "ok"
    return st


def unreadable(why: str, date: Optional[str] = None) -> Statement:
    return Statement(distribution_date=date, status="unreadable", failures=[why])


def foreign(why: str) -> Statement:
    return Statement(distribution_date=None, status="foreign", failures=[why])


def first_hit(
    lines: Iterable[Tuple[str, Sequence[str]]], pattern: "re.Pattern[str]"
) -> Optional[Sequence[str]]:
    """The cells of the first labelled line ``pattern`` finds."""
    for label, cells in lines:
        if pattern.search(label):
            return cells
    return None


def total_below(
    lines: Sequence[Tuple[str, Sequence[str]]], pattern: "re.Pattern[str]"
) -> Optional[Sequence[str]]:
    """The cells of the first ``Total`` under the line ``pattern`` finds."""
    start = next((i for i, (label, _) in enumerate(lines) if pattern.search(label)), None)
    if start is None:
        return None
    return next((b for a, b in lines[start + 1 : start + 4] if a == "total" and b), None)


def table_lines(tables: Sequence[Mapping[str, Any]]) -> List[Tuple[str, List[str]]]:
    """Every table row as ``(lower-case label, the cells after it)``."""
    out: List[Tuple[str, List[str]]] = []
    for table in tables:
        for row in table.get("rows") or []:
            cells = row_cells(row)
            if cells:
                out.append((label_key(cells[0]), cells[1:]))
    return out


_MARK_RE = re.compile(
    r"^(?:\(?[a-zA-Z]{1,2}\)|\(?[ivx]+\)|\(?\d{1,2}[a-z]?[.)]|[A-Z]\.|[a-z]{1,4}\.)\s*"
)


def marked_lines(tables: Sequence[Mapping[str, Any]]) -> List[Tuple[str, List[str]]]:
    """Like ``table_lines``, a row's ``(a)`` or ``1.`` off the front, in its own cell or not."""
    out: List[Tuple[str, List[str]]] = []
    for table in tables:
        for row in table.get("rows") or []:
            cells = row_cells(row)
            while len(cells) > 1 and _MARK_RE.fullmatch(cells[0]):
                cells = cells[1:]
            if cells:
                out.append((label_key(_MARK_RE.sub("", cells[0])), cells[1:]))
    return out


def sum_of(values: Iterable[Optional[float]]) -> float:
    return sum(v or 0.0 for v in values)


def of_dict(d: Mapping[str, float], *keys: str) -> Dict[str, float]:
    return {k: d[k] for k in keys if k in d}
