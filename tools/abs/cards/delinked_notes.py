"""Port of Graam harmony's ``graam.edgar.card_delinked``, unchanged but for its imports.

The note schedules of de-linked card issuers: BA, Chase, Capital One, Citibank and others print the
same tables under different names. Pure.

A tranche is ``Class A (2023-02)``: its issuance is the series, its class the class. Class B
(2010-01) and Class C (2010-01) are therefore one series, and a series can hold classes issued
together only. A class's balance is its Nominal Liquidation Amount, what the trust allocates by; the
dollars it owes are kept beside it (``<class>_outstanding_principal``), and the two part when
principal is deposited to fund a payment, or when a charge-off goes unreimbursed.

A table is known by its header, a column by its label. A table of tranches whose row does not fall
one value to a column is not guessed at: the statement says so.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import statement as cc
from statement import ClassPayment, Statement, series_failure, series_figure

#: "Class A (2023-02)", "CLASS B (2009-C)", "Class A(2014-3)", "Class C (2025-01", the bracket torn
#: into its own cell, "2016-A1" (Citibank's "Class 2016-A1 Notes", read in that reader).
TRANCHE_RE = re.compile(
    r"^Class\s+([A-D])\s*\(\s*([0-9]{4}\s*[- ]\s*[0-9A-Z-]+|[A-Z]+[- ][0-9A-Z-]+)\s*\)?", re.I
)
#: Wells Fargo's "A2024-1".
_LETTER_FIRST_RE = re.compile(r"([A-D])(\d{4}-\d+)")
_BARE_CLASS_RE = re.compile(r"^Class\s+([A-D])$")
_TOTAL_RE = re.compile(r"^(?:Total\s+Class\s+([A-D])|Class\s+([A-D])\s+Total|Total):?$", re.I)


def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.I)


#: What a table of tranches holds, from its header. The first hit wins.
_KINDS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    (
        "movement",
        _rx(
            r"nominal liquidation.*(?:increase|reimbursement|reduction)|liquidation amount for tranches"
        ),
    ),
    ("interest_paid", _rx(r"interest to be paid|amount of interest")),
    ("principal_paid", _rx(r"principal to be paid")),
    ("distributions", _rx(r"interest distribution.{0,10}principal distribution")),
    ("rates", _rx(r"^tranche amount interest rate$")),
    ("amounts", _rx(r"(?:initial|stated).*(?:outstanding|principal)|outstanding dollar principal")),
    ("interest_funding", _rx(r"(?:targeted|deposit).{0,60}interest funding")),
    ("principal_funding", _rx(r"(?:targeted|deposit).{0,60}principal funding")),
)


#: A section's own head, when the table's header has been torn into pieces over several rows.
_SECTIONS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("movement", _rx(r"^(?:beginning )?nominal liquidation")),
    ("interest_funding", _rx(r"^interest funding sub-?accounts?")),
    ("principal_funding", _rx(r"^principal funding sub-?accounts?")),
)


@dataclass
class Tranches:
    """One table of tranches: its kind, its column labels, its rows and its printed totals."""

    kind: str
    columns: List[str]
    rows: List[Tuple[str, str, List[str]]] = field(default_factory=list)
    totals: List[Tuple[str, List[str]]] = field(default_factory=list)
    #: The rows a printed total has already covered.
    counted: int = 0


def tranche_of(
    cells: Sequence[str], keys: "re.Pattern[str]" = TRANCHE_RE
) -> Optional[Tuple[str, str]]:
    """``(class, series)`` when the row is a tranche's."""
    m = (keys.match(cells[0]) or _LETTER_FIRST_RE.fullmatch(cells[0])) if cells else None
    if not m:
        return None
    return f"Class {m[1].upper()}", cc.issuance(re.sub(r"\s*-\s*|\s+", "-", m[2].strip()))


#: What a headless table holds, by its figures a row.
_WIDTHS = {4: "amounts", 8: "movement"}
#: The section heads above a table: "B.\nTargeted deposits to Interest Funding sub-Accounts:".
_HEADING_RE = re.compile(r"^\s*[A-Z]\.\s*\n?\s*(\S.*)$", re.M)
#: A table's columns when its header is not in the table: to 2022 BA prints it above, as text.
_ORDER: Mapping[Tuple[str, int], Tuple[str, ...]] = {
    ("amounts", 4): ("initial", "outstanding", "adjusted", "nominal"),
    ("interest_funding", 5): (
        "targeted",
        "actual deposit",
        "shortfall from earlier",
        "balance prior to withdrawals",
        "earnings",
    ),
    ("principal_funding", 5): (
        "targeted",
        "actual deposit",
        "shortfall from earlier",
        "balance prior to withdrawals",
        "earnings",
    ),
    ("interest_funding", 4): (
        "targeted",
        "actual deposit",
        "shortfall from earlier",
        "balance prior to withdrawals",
    ),
    ("principal_funding", 4): (
        "targeted",
        "actual deposit",
        "shortfall from earlier",
        "balance prior to withdrawals",
    ),
}


def _order(kind: str, n: int, text: str) -> List[str]:
    """Column labels when the header is prose above the table. A movement table's reductions
    are its last columns before the ending: the prose counts them."""
    known = _ORDER.get((kind, n))
    if known:
        return list(known)
    if kind == "movement" and n >= 2:
        # A table with nothing above it, over a page break: BA's three reductions.
        takes = len(re.findall(r"reductions?\b", text, re.I)) or 3
        grows = max(n - 2 - takes, 0)
        return ["beginning", *["increase"] * grows, *["reduction"] * (n - 2 - grows), "ending"]
    return []


def _sums_its_rows(cells: Sequence[str], rows: Sequence[Tuple[str, str, List[str]]]) -> bool:
    """Does a total's last figure add up the rows above it? A row's first figures can be blank.
    With nothing to add, it does: it is the class's by where it stands."""
    printed = cc.amount(cells[-1]) if len(cells) > 1 else None
    figures = [cc.amount(r[2][-1]) if r[2] else None for r in rows]
    if printed is None or None in figures:
        return True
    return cc.close(printed, cc.sum_of(figures), 0.03)


def read_tranche_table(
    table: Mapping[str, Any], context: str = "", carried: Optional["Tranches"] = None
) -> Optional[Tranches]:
    """A table of tranches, or None if it is not one. ``context`` is the text above it on its
    page. With no header there or in the table, ``carried`` is the table it continues."""
    head: List[List[str]] = []
    out: Optional[Tranches] = None
    for row in table.get("rows") or []:
        cells = cc.row_cells(row)
        if not cells:
            continue
        hit = tranche_of(cells)
        bare = _BARE_CLASS_RE.match(cells[0]) if len(cells) > 1 else None  # not a class's heading
        if hit is None and bare and _KINDS[0][1].search(" ".join(" ".join(h) for h in head)):
            hit = (f"Class {bare[1]}", "")  # its series left off: ``_name_the_bare_rows``
        total = _TOTAL_RE.match(cells[0])
        if hit is None and total is None:
            if out is None:
                head.append(cells)
            continue
        if out is None:
            own = re.sub(r"\s+", " ", " ".join(" ".join(h) for h in head))
            kind = next((k for k, rx in _KINDS if rx.search(own)), None)
            columns: List[str] = []
            if kind is not None:
                columns = [c for c in max(head, key=len) if c.lower() != "tranche"]
            else:
                headings = _HEADING_RE.findall(context)
                heading = headings[-1] if headings else ""
                kind = next((k for k, rx in _KINDS if rx.search(heading)), None)
                for text in (heading, own):
                    kind = kind or next((k for k, rx in _SECTIONS if rx.search(text)), None)
                if kind == "movement" and len(cells) < 6:
                    kind = None  # Synchrony's subordination tables open on the same words
                if kind is None and not headings and not head and hit is not None:
                    # A table over a page break: what it continues, by its width.
                    width = len(cells) - 1
                    if carried is not None and carried.rows and len(carried.rows[0][2]) == width:
                        kind, columns = carried.kind, carried.columns
                    else:
                        kind = _WIDTHS.get(width)
            if kind is None and hit is not None and cells[1:] and cells[1].endswith("%"):
                kind = "rates"  # Synchrony's page of a tranche's rate and what it paid per $1,000
            if kind is None:
                return None
            out = Tranches(kind, columns)
            if not columns:
                out.columns = _order(kind, len(cells) - 1, context + own)
        if hit is not None:
            # A torn bracket is its own cell: "(3,598,333.33", ")" is dropped by ``row_cells``.
            out.rows.append((hit[0], hit[1], cells[1:]))
        else:
            # A bare "Total" under a class's own rows is that class's: Wells Fargo prints them so.
            # One that does not sum them is the table's: Capital One has one note of Class D and
            # no row of its own.
            letter = out.rows[-1][0][-1] if out.rows else ""
            mine = out.rows[out.counted :]
            label = cells[0]
            bare = label.rstrip(":").lower() == "total"
            if bare and len({a for a, _, _ in mine}) == 1 and _sums_its_rows(cells, mine):
                label = f"Class {letter} Total"
            out.totals.append((label, cells[1:]))
            out.counted = len(out.rows)
    if out is None or not out.rows:
        return None
    width = len(out.rows[0][2])
    if len(out.columns) != width:  # a header the filing merged or split
        if (out.kind, width) in _ORDER:
            out.columns = list(_ORDER[(out.kind, width)])
        elif out.kind == "movement":
            out.columns = _order("movement", width, " ".join(out.columns))
    return out


def _money(cells: Sequence[str]) -> List[Optional[float]]:
    return [cc.amount(c) for c in cells]


def _check_totals(st: Statement, t: Tranches) -> None:
    """Each ``Class A Total`` and ``Total`` row against the tranches it sums, every column."""
    for label, cells in t.totals:
        m = _TOTAL_RE.match(label)
        letter = m[1] or m[2] if m else None
        chosen = [r for r in t.rows if not letter or r[0] == f"Class {letter.upper()}"]
        if len({len(r[2]) for r in chosen} | {len(cells)}) > 1:
            continue  # the rows print a column the total does not (a CUSIP, a rate)
        for j, printed in enumerate(_money(cells)):
            summed = cc.sum_of(cc.amount(r[2][j]) for r in chosen)
            if printed is not None and not cc.close(summed, printed, 0.05):
                st.failures.append(
                    f"pool: {t.kind}: {label} prints {printed:,.2f}, not {summed:,.2f}"
                )


def _slug(class_name: str, key: str) -> str:
    return f"{class_name.lower().replace(' ', '_')}_{key}"


def balance_key(side: str, class_name: str, account: str) -> str:
    """A tranche's ``beginning`` or ``ending`` account balance, named so it rolls month to month."""
    return f"{side}_{_slug(class_name, account)}"


class _Notes:
    """The classes and figures a statement's tables build up."""

    def __init__(self, st: Statement) -> None:
        self.st = st
        self.classes: Dict[Tuple[str, str], ClassPayment] = {}

    def row(self, name: str, series: str) -> ClassPayment:
        return self.classes.setdefault((series, name), ClassPayment(class_name=name, series=series))

    def put(self, series: str, name: str, key: str, value: Optional[float]) -> None:
        if value is not None:
            self.st.collateral[series_figure(series, _slug(name, key))] = value

    def step(self, series: str, name: str, side: str, account: str, value: Optional[float]) -> None:
        """An account's ``beginning`` or ``ending`` balance, named so it rolls month to month."""
        if value is not None:
            self.st.collateral[series_figure(series, balance_key(side, name, account))] = value

    def fail(self, series: str, text: str) -> None:
        self.st.failures.append(series_failure(series, text))


def _column(columns: Sequence[str], pattern: str) -> Optional[int]:
    rx = re.compile(pattern, re.I)
    return next((i for i, c in enumerate(columns) if rx.search(c)), None)


def _read_movement(notes: _Notes, t: Tranches) -> None:
    for name, series, cells in t.rows:
        values = _money(cells)
        if len(t.columns) != len(values) or len(values) < 2:
            notes.fail(series, f"{name}: {len(values)} figures under {len(t.columns)} columns")
            continue
        c = notes.row(name, series)
        c.beginning_balance, c.ending_balance = values[0], values[-1]
        worked = values[0] or 0.0
        for label, v in zip(t.columns[1:-1], values[1:-1]):
            # A printed reduction can be signed or not: it takes away either way.
            worked += -abs(v or 0.0) if "reduc" in label.lower() else (v or 0.0)
        # Capital One's retained Class D is sized to the stack: when Class A pays down it falls
        # with no column to say so, and nothing here can tell that from a slip, so it is not asked.
        retained = name == "Class D" and not any(values[1:-1])
        if not retained and values[-1] is not None and not cc.close(worked, values[-1], 0.03):
            notes.fail(
                series,
                f"{name}: nominal liquidation moves to {worked:,.2f}, ends {values[-1]:,.2f}",
            )


def _read_amounts(notes: _Notes, t: Tranches) -> None:
    initial = _column(t.columns, r"initial|stated")
    outstanding = _column(t.columns, r"^(?!.*adjusted).*outstanding")
    adjusted = _column(t.columns, r"adjusted")
    nominal = _column(t.columns, r"nominal")
    for name, series, cells in t.rows:
        values = _money(cells)
        if initial == 0 and len(values) == len(t.columns) - 1:
            values = [None, *values]  # Capital One's retained Class D leaves its initial blank
        if len(values) != len(t.columns):
            notes.fail(series, f"{name}: {len(values)} figures under {len(t.columns)} columns")
            continue

        def at(i: Optional[int]) -> Optional[float]:
            return values[i] if i is not None else None

        c = notes.row(name, series)
        c.original_balance = at(initial)
        notes.put(series, name, "outstanding_principal", at(outstanding))
        notes.put(series, name, "adjusted_outstanding", at(adjusted))
        notes.put(series, name, "nominal_liquidation_amount", at(nominal))


def _read_funding(notes: _Notes, t: Tranches, account: str) -> None:
    targeted = _column(t.columns, r"targeted")
    prior = _column(t.columns, r"(?:previous|earlier).*shortfall|shortfall.*(?:previous|earlier)")
    actual = _column(t.columns, r"actual deposit")
    begin = _column(t.columns, r"^beginning")
    end = _column(t.columns, r"^ending")
    paid = _column(t.columns, r"(?:withdrawn|withdrawal).*(?:payment|noteholder)")
    rate = _column(t.columns, r"interest rate")
    if not t.columns:  # a header torn past reading: the tranches' balances do not depend on it
        return
    for name, series, cells in t.rows:
        values = _money(cells)
        if len(values) < len(t.columns) - 1 or len(values) > len(t.columns):
            notes.fail(series, f"{name}: {len(values)} figures under {len(t.columns)} columns")
            continue

        def at(i: Optional[int]) -> Optional[float]:
            # A last column left blank on a row (BA's earnings, 2023-08) is the row's short end.
            return values[i] if i is not None and i < len(values) else None

        c = notes.row(name, series)
        notes.step(series, name, "beginning", account, at(begin))
        notes.step(series, name, "ending", account, at(end))
        notes.put(series, name, f"{account}_deposit", at(actual))
        notes.put(series, name, f"{account}_target", at(targeted))
        if account == "interest_funding":
            c.accrued_interest = at(targeted)
            c.prior_shortfall = at(prior)
            c.rate_pct = at(rate) if rate is not None else c.rate_pct
            if None not in (at(targeted), at(actual), at(prior)):
                c.distributable_interest = at(targeted) + at(prior)
                c.shortfall = at(targeted) + at(prior) - at(actual)
            if at(paid) is not None:
                c.interest = abs(at(paid))
        elif at(paid) is not None:
            c.principal = abs(at(paid))


def _read_paid(notes: _Notes, t: Tranches) -> None:
    """A table of what each tranche is paid: an optional CUSIP and date, a rate, the amount."""
    for name, series, cells in t.rows:
        c = notes.row(name, series)
        if re.fullmatch(r"[0-9A-Z]{9}", cells[0]):
            c.cusip = cells[0]
        rates = [cc.amount(x) for x in cells if x.rstrip().endswith("%")]
        amounts = [cc.amount(x) for x in cells if not x.rstrip().endswith("%")]
        amounts = [a for a in amounts if a is not None]
        if t.kind == "distributions":
            c.rate_pct = rates[0] if rates else c.rate_pct
            dollars = [cc.amount(x) for x in cells if x.startswith("$")]
            if len(dollars) >= 2:  # Synchrony prints this table per $1,000, with no "$"
                c.interest, c.principal = dollars[0], dollars[1]
        elif t.kind == "rates":  # Chase's per $1,000 table: its dollars are not a tranche's
            c.rate_pct = rates[0] if rates else amounts[-1] if amounts else c.rate_pct
        elif t.kind == "interest_paid":
            c.rate_pct = rates[0] if rates else c.rate_pct
            # "Total Amount of Interest | Per $1000": Capital One prints the dollars first.
            c.interest = amounts[0] if amounts and c.interest is None else c.interest
        elif amounts:
            c.principal = amounts[0]


def tables_in_context(pages: Sequence[Any]) -> List[Tuple[Mapping[str, Any], str]]:
    """Each table of the pages with the text above it, back to the table before it."""
    out: List[Tuple[Mapping[str, Any], str]] = []
    for page in pages:
        cursor = 0
        for table in page.tables:
            first = next(
                (c for row in table.get("rows") or [] for c in cc.row_cells(row)[:1]), None
            )
            # By its first word: a cell can read otherwise than the text (a wrapped label).
            at = page.raw.find(first.split()[0], cursor) if first else -1
            out.append((table, page.raw[cursor:at] if at >= 0 else ""))
            cursor = max(cursor, at)
    return out


def _name_the_bare_rows(st: Statement, merged: Sequence[Tranches]) -> None:
    """SYNIT's movement table left a class's series off in 15 months of 2020-23. The amounts table
    prints the same notes in the same order, and the balances are then held to it. Rows that do
    not line up are dropped and said."""
    amounts = next((t for t in merged if t.kind == "amounts"), None)
    for t in (t for t in merged if any(not r[1] for r in t.rows)):
        kept: List[Tuple[str, str, List[str]]] = []
        for name in dict.fromkeys(r[0] for r in t.rows):
            mine = [r for r in t.rows if r[0] == name]
            held = [r[1] for r in amounts.rows if r[0] == name] if amounts else []
            if len(held) == len(mine):
                kept += [(name, r[1] or series, r[2]) for r, series in zip(mine, held)]
            else:
                st.failures.append(
                    f"pool: {name}: {len(mine)} rows with no series, {len(held)} notes"
                )
        t.rows[:] = kept


def read_notes(pages: Sequence[Any], st: Statement) -> None:
    """Every table of tranches into ``st``: its classes in the order first printed. Pure."""
    merged: List[Tranches] = []
    for table, context in tables_in_context(pages):
        t = read_tranche_table(table, context, merged[-1] if merged else None)
        if t is None:
            continue
        if merged and merged[-1].kind == t.kind:  # the same table, over a page break
            merged[-1].rows += t.rows
            merged[-1].totals += t.totals
        else:
            merged.append(t)
    _name_the_bare_rows(st, merged)
    apply_tranches(st, merged)


def apply_tranches(st: Statement, merged: Sequence[Tranches]) -> None:
    """Tables of tranches, however they were read, into ``st``. Pure."""
    notes = _Notes(st)
    for t in merged:
        if t.kind != "principal_paid":  # its total prints apart from its rows, over a page
            _check_totals(st, t)
        if t.kind == "movement":
            _read_movement(notes, t)
        elif t.kind == "amounts":
            _read_amounts(notes, t)
        elif t.kind == "interest_funding":
            _read_funding(notes, t, "interest_funding")
        elif t.kind == "principal_funding":
            _read_funding(notes, t, "principal_funding")
        else:
            _read_paid(notes, t)
    for (series, name), c in notes.classes.items():
        st.classes.append(c)
        if c.beginning_balance is not None and c.ending_balance is not None:
            # The amount moves by its own table, whatever cash the class was paid: deposits to the
            # funding account take it down months before a payment, and that takes no cash.
            moved = c.ending_balance - c.beginning_balance
            c.balance_change = moved + (c.principal or 0.0)
        held = st.collateral.get(series_figure(series, _slug(name, "nominal_liquidation_amount")))
        # The amounts table is at the month's end, before or after the month's deposits by shelf.
        if held is not None and not (
            cc.close(held, c.ending_balance) or cc.close(held, c.beginning_balance)
        ):
            notes.fail(
                series,
                f"{name}: the amounts table prints {held:,.2f}, the movements run "
                f"{c.beginning_balance} to {c.ending_balance}",
            )
        cc.check_classes(st, series, [c])
