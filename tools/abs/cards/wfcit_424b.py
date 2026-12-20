"""A WF Card Issuance Trust (WFCIT) Class A tranche's 424(b) prospectus → what it states about its
own tranche and the note series' rules. Deterministic: regular expressions over the HTML layer's
raw pages (``html_pages``); no model is called.

A port of what Graam harmony reads from a de-linked card 424B, for this trust only:

* the cover and the summary of terms (harmony ``revolving_series._delinked``): the tranche, its
  balance, coupon, expected issuance (closing) date, first payment date, expected principal
  payment date, legal maturity, day count, the servicing fee, and Class A's required subordinated
  percentages of Classes B, C and D;
* the worked example of required subordinated amounts (``revolving_series._unencumbered_required``):
  what a Class B and a Class C note require of the classes below them, which no B, C or D note
  states anywhere else (none has a 424B of its own);
* the accumulation period's start, assumed 12 months before the expected date where the cover
  prints none (``revolving_series._accumulation_assumed``, spec #6122), and labelled so;
* the Required Transferor Amount percentage (``revolving_program.required_transferor``);
* the list applying WFCardSeries Available Principal Amounts (``delinked_program.principal_steps``),
  read only to check that this 424B states the list the program carries
  (``wfcit_program.PRINCIPAL_STEPS``).

A term that does not read is left out, never filled in, and :func:`refusal` names it.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        "january february march april may june july august september october november december".split()
    )
}
_DATE = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(\d{1,2}),?\s+((?:19|20)\d{2})\b"
)
_MONTH_YEAR = re.compile(
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"(?:\s+of)?\s+((?:19|20)\d{2})\b"
)
_MONEY = re.compile(r"\$\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")
_PCT = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*%")
_FLOAT = re.compile(
    r"(?P<index>(?:Compounded\s+|Average\s+)?(?:(?:30|90)-day\s+)?(?:Average\s+)?(?:SOFR|"
    r"(?:one|three|1|3)[\s-]*month\s+(?:USD\s+|U\.S\.\s+dollar\s+)?LIBOR|LIBOR|Term\s+SOFR))"
    r"(?:\s+compounding\s+daily[^%]{0,90}?)?\s*(?:\+|plus)\s*(?P<margin>\d{1,2}(?:\.\d+)?)\s*%",
    re.I,
)
_MARK = re.compile(r"^[*†‡§\s]+$|^\(\d\)$")

#: Where a cover is read: the summary of terms is in the first pages.
FRONT_PAGES = 30
_TRANCHE = r"(Class\s+(?:([A-D])\(\d{4}-\d+\)|\d{4}-([A-D])\d+))"
_ANY_TRANCHE = re.compile(_TRANCHE)
_OFFERED_TRANCHE = re.compile(_TRANCHE + r"\s+Notes\s+Principal amount")
_FIRST_DATE = re.compile(
    r"(?:first\s+interest\s+payment\s+date\s+for\s+the\s+[^,]{0,80}?notes,"
    r"|Each\s+distribution\s+date\s+starting\s+on)\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})"
)
#: The trust and its note series, as every WFCIT 424B's cover names them.
_WFCIT_COVER = re.compile(r"WF\s+Card\s+Issuance\s+Trust", re.I)
_WFCIT_SERIES = re.compile(r"WFCardSeries", re.I)


def _iso(text: str) -> Optional[str]:
    m = _DATE.search(text or "")
    if not m:
        return None
    return date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2))).isoformat()


def _iso_month(text: str) -> Optional[str]:
    m = _MONTH_YEAR.search(text or "")
    return f"{int(m.group(2)):04d}-{_MONTHS[m.group(1).lower()]:02d}" if m else None


def _money(text: str) -> Optional[float]:
    m = _MONEY.search(text or "")
    return float(m.group(1).replace(",", "")) if m else None


def _plain(page: str) -> str:
    """A non-breaking hyphen is a hyphen: "Class A(2026\u20111)"."""
    return (page or "").replace("\u2011", "-").replace("\u2010", "-").replace("\xa0", " ")


def _lines(page: str) -> List[str]:
    return [ln.strip() for ln in (page or "").split("\n") if ln.strip()]


def _after(
    lines: Sequence[str], label: "re.Pattern[str]", count: int = 1, start: int = 0
) -> Optional[List[str]]:
    """The ``count`` lines after the first line matching ``label``, past lone footnote marks."""
    for i in range(start, len(lines)):
        if not label.search(lines[i]):
            continue
        got: List[str] = []
        for s in lines[i + 1 :]:
            if _MARK.match(s):
                continue
            got.append(s)
            if len(got) == count:
                return got
    return None


def _percent_after(lines: Sequence[str], label: "re.Pattern[str]") -> Optional[float]:
    """The percent on the line after a label; every place the label stands is tried (a label also
    heads a table of contents)."""
    for i, s in enumerate(lines):
        if label.search(s) and i + 1 < len(lines):
            p = _PCT.search(lines[i + 1])
            if p:
                return float(p.group(1))
    return None


def _coupon(cell: str) -> Dict[str, Any]:
    """A rate cell: a fixed percent, or an index and margin. An unread cell is empty, not 0."""
    text = " ".join(str(cell or "").split())
    m = _FLOAT.search(text)
    if m:
        return {
            "coupon_type": "floating",
            "index": " ".join(m.group("index").split()),
            "margin_pct": float(m.group("margin")),
        }
    p = _PCT.search(text)
    if p:
        return {"coupon_type": "fixed", "coupon_pct": float(p.group(1))}
    return {}


def _full_first_date(pages: Sequence[str], month: Optional[str]) -> Optional[str]:
    """A cover that prints only the month of the first payment states the day further on."""
    if not month:
        return month
    text = " ".join(" ".join(pages[:FRONT_PAGES]).split())
    for m in _FIRST_DATE.finditer(text):
        day = _iso(m.group(1))
        if day and day[:7] == month[:7]:
            return day
    return month


def _worded_day_count(front: str, coupon_type: Optional[str]) -> Optional[str]:
    """The day count a prospectus states in words, where it prints no accrual label."""
    wordings = [
        ("30/360", r"360-day\s+year\s+of\s+twelve\s+30-day\s+months"),
        ("Actual/360", r"actual\s+number\s+of\s+days[^.]{0,80}360"),
    ]
    if coupon_type == "floating":
        wordings.reverse()
    return next((d for d, rx in wordings if re.search(rx, front)), None)


#: The worked example of required subordinated amounts ("RSA"): "For the $75,000,000 of
#: unencumbered Class B notes, the RSA of Class C notes is $5,416,665 (which is 7.22222% of
#: $75,000,000) and the RSA of Class D notes is $2,916,667.50 (which is 3.88889% of $75,000,000)".
_UNENCUMBERED = re.compile(
    r"For the \$[\d,.]+ of unencumbered Class ([BC]) notes, (the RSA of Class [CD] notes is "
    r"\$[\d,.]+ \(which is \d{1,3}\.\d+% of \$[\d,.]+\)(?: and the RSA of Class [CD] notes is "
    r"\$[\d,.]+ \(which is \d{1,3}\.\d+% of \$[\d,.]+\))?)"
)
_RSA_PCT = re.compile(r"RSA of Class ([CD]) notes is \$[\d,.]+ \(which is (\d{1,3}\.\d+)%")


def _unencumbered_required(flat: str, out: Dict[str, Any]) -> None:
    found: Dict[str, Dict[str, float]] = {}
    for m in _UNENCUMBERED.finditer(flat):
        for junior, pct in _RSA_PCT.findall(m.group(2)):
            found.setdefault(m.group(1), {})[junior] = float(pct)
    if found:
        out["junior_required_pct"] = found


def _delinked(pages: Sequence[str], out: Dict[str, Any]) -> None:
    """One tranche on the cover, label then value (harmony ``revolving_series._delinked``)."""
    lines = _lines(pages[0])
    cover = " ".join(lines)
    m = _OFFERED_TRANCHE.search(cover) or _ANY_TRANCHE.search(cover)
    if not m:
        return
    name = " ".join(m.group(1).split())
    klass = m.group(2) or m.group(3)
    out["series"] = name.replace("Class ", "")
    amount = _after(lines, re.compile(r"^(?:Initial dollar principal amount|Principal amount)"))
    rate = _after(lines, re.compile(r"^Interest rate"))
    pay = _after(lines, re.compile(r"^Interest payment dates?"), 2)
    expected = _after(lines, re.compile(r"^(?:Expected|Scheduled) principal payment date"))
    legal = _after(lines, re.compile(r"^Legal maturity date"))
    issue = _after(lines, re.compile(r"^Expected issuance date"))
    row: Dict[str, Any] = {
        "name": klass,
        "printed": f"{name} Notes",
        "tranche": name.replace("Class ", ""),
        "offered": True,
        "balance": _money(amount[0]) if amount else None,
    }
    row.update(_coupon(rate[0]) if rate else {})
    row["expected_date"] = _iso(expected[0]) if expected else None
    row["legal_final"] = _iso(legal[0]) if legal else None
    out["closing_date"] = _iso(issue[0]) if issue else None
    text = " ".join(pay or [])
    d = re.search(r"(\d{1,2})(?:st|nd|rd|th) day of each(?: calendar)? month", text)
    out["payment_day"] = int(d.group(1)) if d else None
    out["payment_frequency"] = "monthly" if d else None
    row["first_payment_date"] = _iso(text) or _full_first_date(pages, _iso_month(text))
    if not out["payment_frequency"] and re.search(r"payable\s+monthly", " ".join(pages[:FRONT_PAGES])):
        out["payment_frequency"] = "monthly"
    out["classes"] = [row]
    front = "\n".join(pages[:FRONT_PAGES])
    fls = _lines(front)
    days = _after(fls, re.compile(r"^(?:Interest )?Accrual Method:?$"))
    row["day_count"] = days[0] if days else None
    if not row["day_count"]:
        row["day_count"] = _worded_day_count(front, row.get("coupon_type"))
    first = _after(fls, re.compile(r"^First Interest Payment Date:?$"))
    if first and _iso(first[0]):
        row["first_payment_date"] = _iso(first[0])
    acc = _after(fls, re.compile(r"Commencement of Accumulation Period:?$"))
    if acc and _iso(acc[0]):
        out["accumulation_start"] = _iso(acc[0])
        out["accumulation_start_source"] = "stated"
    out["servicing_fee_pct"] = _percent_after(
        fls, re.compile(r"^(?:Annual )?Servicing Fee(?: Rate)?:?$")
    )
    ctl = _after(fls, re.compile(r"^Monthly Accumulation Amount$"))
    if ctl:
        out["controlled_amount"] = _money(ctl[0])
    sub: Dict[str, float] = {}
    flat = " ".join(" ".join(fls).split())
    for k in ("B", "C", "D"):
        got = _after(fls, re.compile(rf"Required Subordinated Amount of Class {k} Notes:?$"))
        if got and _PCT.search(got[0]):
            sub[k] = float(_PCT.search(got[0]).group(1))
            continue
        hit = re.search(
            rf"Required Subordination Percentage of Class {k} Notes:? (\d{{1,2}}(?:\.\d+)?)\s*%",
            flat,
        ) or re.search(
            rf"required subordinated amount of Class {k} notes is equal to "
            rf"(\d{{1,2}}(?:\.\d+)?)\s*%",
            flat,
            re.I,
        )
        if hit:
            sub[k] = float(hit.group(1))
    if sub:
        out["required_subordination_pct"] = sub
    _unencumbered_required(" ".join(" ".join(pages).split()), out)


def _accumulation_assumed(out: Dict[str, Any]) -> None:
    """With no date printed, 12 months before the earliest expected date, labelled so (#6122)."""
    if out.get("accumulation_start"):
        return
    dates = sorted(c["expected_date"] for c in out.get("classes") or [] if c.get("expected_date"))
    if not dates:
        return
    y, m, _ = (int(x) for x in dates[0].split("-"))
    out["accumulation_start"] = f"{y - 1:04d}-{m:02d}-01"
    out["accumulation_start_source"] = "assumed: 12 months before the expected date"


def required_transferor_pct(pages: Sequence[str]) -> Optional[float]:
    """The Required Transferor Amount percentage the 424B states (harmony
    ``revolving_program.required_transferor``). Reported by the engine, never tested on."""
    text = " ".join(" ".join(p.split()) for p in pages)
    pool = re.search(
        r"(?:Required Transferor (?:Amount |Amount )?Percentage|Minimum Transferor Interest)[”\"]?"
        r"[^.]{0,120}?(\d{1,2}(?:\.\d+)?)\s*%",
        text,
    )
    return float(pool.group(1)) if pool else None


# ---- the principal list (harmony ``delinked_program.principal_steps``, WFCIT's wording) ---------

_ORDINALS = "first second third fourth fifth sixth seventh eighth ninth tenth".split()
_CLAUSE_RE = re.compile(r"(?:^|[•|]\s*|\s)(" + "|".join(_ORDINALS) + r")\s*,\s", re.I)
_LIST_RE = re.compile(
    r"cause\s+to\s+be\s+applied\s+WFCardSeries\s+Available\s+Principal\s+Amounts\s+as\s+follows\s*:",
    re.I,
)
_LIST_END_RE = re.compile(
    r"A\s+tranche\s+of\s+notes\s+for\s+which\s+(?:assets|credit\s+card\s+receivables)\s+have\s+been\s+sold"
    r"|Reductions\s+to\s+the\s+Nominal",
    re.I,
)
_CLASS_NAMED_RE = re.compile(r"Class\s+([A-D])\s+notes")
_COVERED_RE = re.compile(r"(?:tranche\s+of|allocable\s+to\s+the)\s+Class\s+([A-D])\s+notes", re.I)
_FEE_RE = re.compile(
    r"insufficient\s+to\s+pay\s+the\s+portion\s+of\s+the\s+(?:master\s+trust\s+II\s+|issuing\s+entity\s+)?"
    r"servicing\s+fees?",
    re.I,
)
CLASS_ORDER = ("A", "B", "C")


def bearers(letter: str, order: Sequence[str]) -> Tuple[str, ...]:
    """The classes a class's shortfall is reallocated from, junior-most first."""
    return tuple(reversed(order[order.index(letter) + 1 :]))


def _clauses(text: str) -> List[str]:
    kept: List["re.Match[str]"] = []
    for m in _CLAUSE_RE.finditer(text):
        if len(kept) < len(_ORDINALS) and m[1].lower() == _ORDINALS[len(kept)]:
            kept.append(m)
    return [
        text[m.end() : kept[i + 1].start() if i + 1 < len(kept) else len(text)]
        for i, m in enumerate(kept)
    ]


def _reallocation(text: str, order: Sequence[str], covers: str) -> Optional[Dict[str, Any]]:
    m = _COVERED_RE.search(text)
    if m is None or m[1] not in order or not bearers(m[1], order):
        return None
    return {"verb": "REALLOCATE_PRINCIPAL", "class": m[1], "from": list(bearers(m[1], order)),
            "covers": covers}


def _mapped(clause: str, order: Sequence[str]) -> Optional[Dict[str, Any]]:
    text = re.sub(r"\s+", " ", clause)
    head = text[:330]
    if re.search(r"insufficient to make the full targeted deposit", head, re.I):
        return _reallocation(text, order, "INTEREST")
    if _FEE_RE.search(head):
        return _reallocation(text, order, "FEE")
    if re.search(r"to make the targeted deposits", text[:200], re.I):
        return {"verb": "DEPOSIT_PFA"}
    if re.search(r"Shared Excess (?:Available )?Principal (?:Collections|Amounts)", text, re.I):
        return {"verb": "SHARE_PRINCIPAL"}
    if re.search(r"deposited in the excess funding account", text, re.I):
        return None
    if re.search(r"paid to .{0,40}(?:as the )?transferor", text, re.I):
        return {"verb": "RELEASE_TRANSFEROR"}
    if re.match(r"\s*to the issuing entity for reinvestment", text, re.I):
        return {"verb": "RELEASE_TRANSFEROR"}
    return None


def principal_steps(pages: Sequence[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The steps of the 424B's list for applying WFCardSeries Available Principal Amounts, and the
    clauses that map to no verb. Raises ``ValueError`` when the document has no such list."""
    text = "\n".join(pages)
    m = _LIST_RE.search(text)
    if m is None:
        raise ValueError("no 'Application of WFCardSeries Available Principal Amounts' list")
    tail = text[m.end() :]
    end = _LIST_END_RE.search(tail)
    body = tail[: end.start() if end else len(tail)]
    order = tuple(sorted(set(_CLASS_NAMED_RE.findall(body)) | set(CLASS_ORDER)))
    steps: List[Dict[str, Any]] = []
    not_mapped: List[str] = []
    for clause in _clauses(body):
        step = _mapped(clause, order)
        if step is None:
            not_mapped.append(re.sub(r"\s+", " ", clause).strip()[:120])
        else:
            steps.append(step)
    return steps, not_mapped


# ---- the read ----------------------------------------------------------------------------------


def read_series(pages: Sequence[str]) -> Dict[str, Any]:
    """What a WFCIT Class A tranche's 424B states. Pure. Empty when the cover is not a WFCIT
    tranche's: a document this does not read is not read."""
    pages = [_plain(p) for p in pages]
    cover = " ".join(" ".join(pages[:2]).split())
    if not (_WFCIT_COVER.search(cover) and _WFCIT_SERIES.search(cover)
            and re.search(r"Class\s+A\(\d{4}-\d+\)", cover)):
        return {}
    out: Dict[str, Any] = {"family": "card_abs", "shape": "delinked"}
    _delinked(pages, out)
    _accumulation_assumed(out)
    out["required_transferor_pct"] = required_transferor_pct(pages)
    try:
        steps, unmapped = principal_steps(pages)
        out["principal_steps"], out["principal_steps_not_mapped"] = steps, unmapped
    except ValueError as e:
        out["principal_steps_unread"] = str(e)
    return out


def read_424b(html: bytes | str) -> Dict[str, Any]:
    """A 424B's HTML through the HTML layer's raw pages, then :func:`read_series`."""
    import html_pages

    return read_series([p.raw for p in html_pages.html_pages(html)])


#: What a WFCIT tranche cannot be modelled without; never filled in.
NEEDED = ("series", "closing_date", "servicing_fee_pct", "required_subordination_pct",
          "junior_required_pct")
NEEDED_CLASS = ("balance", "coupon_type", "expected_date", "first_payment_date", "day_count")


def refusal(read: Dict[str, Any]) -> Optional[str]:
    """Why this read cannot make a deal, by name, or ``None``."""
    if not read:
        return "not a WF Card Issuance Trust Class A tranche's 424B cover"
    missing = [k for k in NEEDED if not read.get(k)]
    row = (read.get("classes") or [{}])[0]
    missing += [f"classes[0].{k}" for k in NEEDED_CLASS if not row.get(k)]
    if row.get("coupon_type") == "fixed" and row.get("coupon_pct") is None:
        missing.append("classes[0].coupon_pct")
    if row.get("coupon_type") == "floating":
        missing.append("a fixed coupon (a floating WFCIT tranche needs its index history, which the "
                       "per-month replay does not send yet)")
    req = read.get("required_subordination_pct") or {}
    missing += [f"required_subordination_pct.{k}" for k in ("B", "C", "D") if k not in req]
    if missing:
        return "the 424B does not state, or this reader did not read: " + ", ".join(missing)
    return None
