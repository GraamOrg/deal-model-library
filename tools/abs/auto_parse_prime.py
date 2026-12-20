#!/usr/bin/env python3
"""Read a captive prime auto loan trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: BeautifulSoup + regular expressions, no model.

One parser for the captive prime shelves (Ford Credit, Toyota, Honda, GM Financial, World Omni,
Nissan), generalised from auto_parse_ally.py and auto_parse_hyundai.py. Those two shelves share the
pieces every captive prime prospectus prints, in different words:

* a class table (vertical "Class | Initial Principal Amount | Interest Rate", or horizontal "Class
  X Notes" headers over an "Initial Principal Balance" row) and sentences for retained classes;
* "Weighted Average Life of the Notes": the ABS definition (on the original number of receivables,
  so ABS counts from each pool's origination), the modelling assumptions (payment months, note
  payment dates, closing date, assumed note rates and day counts, servicing fee, other fees,
  clean-up call) and the hypothetical pools (balance, APR, original / remaining term or age, and the
  first payment month, per pool or in one sentence);
* one decrement table per class (or per pair of classes, side by side), ending in "Weighted Average
  Life ... to Call / to Maturity" rows;
* the reserve account, the overcollateralization target (a share of the initial pool, or of the
  current pool with a floor on the initial pool) and the yield supplement overcollateralization
  (YSOC) schedule.

Each fact is read with a list of known phrasings, tried in order. A fact no phrasing reads is left
out and named in `_unread` with the phrasings tried; every fact the builder needs that is missing,
and every failed consistency check (hypothetical pools adding to their printed total, class balances
adding to the printed notes total, every class with a WAL table having a balance and a rate, every
decrement table at the same speeds), is named in `_refuse`. Nothing is guessed: a refused deal is
fixed by adding the document's wording here, never by typing a fact in.

    python auto_parse_prime.py <424b.htm> > facts.json

`parse()` never raises: an unexpected error becomes a `_refuse` reason.

The Ally and Hyundai shelves are recognised too, so this parser can be checked against their
fixtures (fixtures/ALLYA-2026-1, fixtures/HART-2026-B); build_deals.py keeps their own parsers.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import sys
import traceback
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
ORDINAL = {w: i for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth "
    "fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth twenty-first "
    "twenty-second twenty-third twenty-fourth twenty-fifth twenty-sixth twenty-seventh "
    "twenty-eighth".split(), 1)}
DAYNUM = r"(\d{1,2})\s?(?:st|nd|rd|th)?"
# Class names as printed: A-1, A-2a, A-2-A, A-2A, A-2 b, B (hyphens may be non-breaking).
CLS = r"([A-Z](?:[-\u2011]\d+(?:[-\u2011]?[A-Za-z](?![a-z]))?)?)"
CLS_FULL = re.compile(r"(?:Class\s+)?" + CLS + r"(?:\s+Notes?)?(?:\s*\(\d\))?")

# shelf key, ticker, the trust's name as printed (year, series), the name to file it under.
SHELVES = [
    ("ford", "FCAOT", r"Ford Credit Auto Owner Trust (\d{4})-([A-Z])\b", "Ford Credit Auto Owner Trust {}-{}"),
    ("toyota", "TAOT", r"Toyota Auto Receivables (\d{4})-([A-Z]) Owner Trust", "Toyota Auto Receivables {}-{} Owner Trust"),
    ("honda", "HAROT", r"Honda Auto Receivables (\d{4})-(\d) Owner Trust", "Honda Auto Receivables {}-{} Owner Trust"),
    ("gmcar", "GMCAR", r"GM Financial Consumer Automobile Receivables Trust (\d{4})-(\d)\b",
     "GM Financial Consumer Automobile Receivables Trust {}-{}"),
    ("woart", "WOART", r"World Omni Auto Receivables Trust (\d{4})-([A-Z])\b", "World Omni Auto Receivables Trust {}-{}"),
    ("narot", "NAROT", r"Nissan Auto Receivables (\d{4})-([A-Z]) Owner Trust", "Nissan Auto Receivables {}-{} Owner Trust"),
    # The templates this parser was generalised from, recognised so it can be checked against them.
    ("ally", "ALLYA", r"Ally Auto Receivables Trust (\d{4})-(\d+)\b", "Ally Auto Receivables Trust {}-{}"),
    ("hyundai", "HART", r"Hyundai Auto Receivables Trust (\d{4})-([A-Z0-9]+)\b", "Hyundai Auto Receivables Trust {}-{}"),
]
TICKERS = {s[0]: s[1] for s in SHELVES}

# What the builder (auto.py) needs; build_deals.check() asks for the same.
NEEDED = ["name", "deal_id", "cutoff", "closing", "first_dist", "pay_day", "classes", "servicing_pct",
          "other_fees", "reserve_pct_cutoff", "oc_target_pct", "cleanup_pct", "replines", "abs",
          "abs_from_origination", "wal_call"]

# Bases a percentage can be "of".
BASE_INIT = (r"(?:initial (?:adjusted )?pool balance|(?:adjusted )?pool balance (?:of the receivables )?as of the cut-?\s?off date"
             r"|initial aggregate (?:receivables )?principal balance(?: of the receivables)?"
             r"|aggregate (?:receivables )?principal balance of the receivables as of the cut-?\s?off date"
             r"|initial (?:adjusted )?(?:receivables )?(?:principal )?balance|adjusted pool balance on the closing date"
             r"|pool balance (?:of the receivables )?(?:on|at) the closing date)")
BASE_CUR = (r"(?:(?:adjusted )?pool balance(?! (?:of the receivables )?as of the cut-?\s?off)(?! (?:on|at) the closing)"
            r"(?: (?:as of|at) the (?:last day|end) of the (?:related )?collection period"
            r"| (?:for|on) (?:that|such|the related|each) (?:payment|distribution) date)?"
            r"|aggregate principal balance of the receivables as of the (?:last day|end) of the (?:related )?collection period)")
OC_TERM = (r"(?:target(?:ed)? overcollateralization amount|overcollateralization target(?: amount)?"
           r"|required overcollateralization amount|specified overcollateralization amount"
           r"|target(?:ed)? overcollateralization level)")


def cls_name(s: str) -> str:
    return re.sub(r"[-\u2011\s]", "", s.upper())


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    s = re.sub(r"\(\d\)$", "", s).strip()  # a footnote marker
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def add_month_key(key: str, n: int) -> str:
    y, m = map(int, key.split("-"))
    y, m = divmod(y * 12 + m - 1 + n, 12)
    return f"{y:04d}-{m + 1:02d}"


def class_order(c: str):
    m = re.fullmatch(r"([A-Z])(\d*)([A-Z]?)", c)
    return (m.group(1), int(m.group(2) or 0), m.group(3)) if m else (c, 0, "")


def classes_in(s: str) -> list[str]:
    """Every class a phrase names: 'the Class A-2a, A-3 and A-4 Notes' -> A2A, A3, A4."""
    out = []
    for m in re.finditer(r"\b[Cc]lass(?:es)?\s+([^.;:()]{0,150}?)\s*\b[Nn]otes?\b", s):
        toks = [t for t in re.split(r"\s*,\s*|\s+|&", m.group(1)) if t and t.lower() not in ("the", "class", "and", "classes", "or")]
        if toks and all(re.fullmatch(CLS, t) for t in toks):
            for t in toks:
                n = cls_name(t)
                if n not in out:
                    out.append(n)
    return out


def sentences(text: str):
    """Sentences, roughly: split after a period followed by a space and a capital or an opening
    parenthesis. Enough to keep one assumption's words together."""
    return re.split(r"(?<=[.;])\s+(?=[A-Z(\"])", text)


def first(pats, text, flags=re.I | re.S):
    """The first of (label, pattern) that matches: (match, label), or (None, None)."""
    for label, p in pats:
        m = re.search(p, text, flags)
        if m:
            return m, label
    return None, None


def tried(pats) -> str:
    return "tried: " + "; ".join(lbl for lbl, _ in pats)


def parse(html: str) -> dict:
    try:
        return _parse(html)
    except Exception as e:  # a parser error is a refusal with its reason, never a crash
        return {"_refuse": f"parser error: {type(e).__name__}: {e}",
                "_trace": traceback.format_exc()[-1200:], "collateral_tags": ["auto-loan"]}


def _parse(html: str) -> dict:
    doc = Doc(html)
    # Word page-number field codes, running page numbers and "Table of Contents" links are blocks of
    # their own, sometimes inside a sentence that runs across the page: drop them.
    junk = re.compile(r"^(?:Field:.*|[A-Z]{0,2}-?\d{1,3}|Table of Contents|\d{1,3})$")
    blocks = [b for b in doc.blocks if not (b[0] == "p" and junk.match(b[1]))]
    parts, offs, pos = [], [], 0
    for b in blocks:
        s = b[1] if b[0] == "p" else " | ".join(" ; ".join(r) for r in b[1])
        offs.append(pos)
        parts.append(s)
        pos += len(s) + 1
    T = "\n".join(parts)

    f: dict = {"_found": {}, "_unread": {}, "collateral_tags": ["auto-loan"]}
    refuse: list[str] = []
    notes: list[str] = []

    def put(k, v, how):
        f[k] = v
        f["_found"][k] = how

    def unread(k, why):
        f["_unread"][k] = why

    @contextlib.contextmanager
    def reading(what):
        try:
            yield
        except Exception as e:  # one unread fact never hides the others
            unread(what, f"{type(e).__name__}: {e}")

    # ---- the trust ------------------------------------------------------------------------
    best = None
    for key, tick, rx, fmt in SHELVES:
        hits: dict = {}
        for m in re.finditer(rx, T):
            hits[m.groups()] = hits.get(m.groups(), 0) + 1
        if hits:
            ys, n = max(hits.items(), key=lambda kv: kv[1])
            if best is None or n > best[0]:
                best = (n, key, tick, fmt, ys)
    if best is None:
        f["_refuse"] = "not a captive prime shelf this parser knows (no " + \
            ", ".join(s[3].format("YYYY", "X") for s in SHELVES) + ")"
        return f
    _, key, tick, fmt, (yr, ser) = best
    put("name", fmt.format(yr, ser), "the trust named most often")
    put("deal_id", f"{tick}-{yr}-{ser}", "the trust named most often")
    put("shelf", key, "the trust named most often")

    # ---- the assumptions: from the "Weighted Average Life" heading to the first table that
    # prints a weighted average life (the decrement tables). ---------------------------------
    first_wal_block = next((i for i, b in enumerate(blocks) if b[0] == "t"
                            and any(re.match(r"Weighted Average Li", r[0], re.I) for r in b[1])), None)
    if first_wal_block is None:
        refuse.append("decrement tables: no table with a 'Weighted Average Life' row")
        c = len(T)
    else:
        c = offs[first_wal_block]
    heads = [m.start() for m in re.finditer(r"Weighted Average Li(?:fe|ves) of the|Maturity and Prepayment Considerations|"
                                            r"Prepayments?,? (?:and )?(?:Weighted Average Life|Yield) Considerations", T[:c], re.I)]
    h = heads[-1] if heads and c - heads[-1] < 80000 else max(0, c - 60000)
    EX = T[h:c]
    f["_found"]["_assumptions_span"] = [h, c]

    # ---- dates ----------------------------------------------------------------------------
    CUT = r"cut-?\s?off date"
    with reading("cutoff"):
        pats = [("glossary: 'cutoff date means <date>'", CUT + r'\s*"?\s*means,?\s*(?:the\s*)?(?:close of business on\s*)?' + DATE),
                ("'close of business on <date> (the \"cut-off date\")'", r"close of business on " + DATE + r'[^.]{0,80}?"\s*' + CUT + r'\s*"'),
                ("'opening of business on <date> (the \"cut-off date\")'", r"opening of business on " + DATE + r'[^.]{0,80}?"\s*' + CUT + r'\s*"'),
                ("'cut-off date is/will be <date>'", r"\b" + CUT + r"\s*(?:is|was|will be|of|means)\s*(?:the close of business on\s*)?" + DATE),
                ("'cut-off date: <date>'", r"\b" + CUT + r"\s*[:;]\s*" + DATE)]
        m, how = first(pats, T)
        if m:
            put("cutoff", to_date(m), how)
        else:
            unread("cutoff", tried(pats))

    with reading("closing"):
        pats = [("assumption: 'closing date occurs on/is <date>'", r"closing date (?:occurs|is|will be|is assumed to be|of)\s*(?:on\s*)?" + DATE),
                ("assumption: 'the notes are issued on <date>'", r"notes (?:are|will be) issued on " + DATE)]
        m, how = first(pats, EX)
        if not m:
            pats2 = [("'closing date ... on or about <date>'", r"closing date[^.]{0,60}?on or about " + DATE),
                     ("'on or about <date> (the closing date)'", r"on or about " + DATE + r'[^.]{0,40}?"?\s*closing date')]
            m, how = first(pats2, T)
            pats = pats + pats2
            if m:
                how += " (summary; the assumptions do not state it)"
        if m:
            put("closing", to_date(m), how)
        else:
            unread("closing", tried(pats))

    with reading("first_dist"):
        got = None
        for where, text in (("assumption", EX), ("summary", T)):
            m = re.search(r"distribution date is assumed to be the " + DAYNUM + r" day of each[^,]{0,80}?,[^.]{0,80}?commencing " + DATE, text, re.I | re.S)
            if m:
                got = (int(m.group(1)), dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))), "'distribution date is assumed to be the Nth day ... commencing <date>'")
                break
            m = re.search(r"payments on the notes are (?:made|paid)[^.]{0,40}?on the ([\w-]+) (?:calendar )?day of each month[^.]{0,60}?(?:commencing|beginning|starting)(?: in| on| with)? " + MON + r",?\s+(\d{4})", text, re.I | re.S)
            if m:
                tok = m.group(1).lower()
                dg = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?", tok)
                d = int(dg.group(1)) if dg else ORDINAL.get(tok)
                if d:
                    got = (d, dt.date(int(m.group(3)), MONTHS[m.group(2).lower()], d), "'payments on the notes are made on the Nth day of each month commencing in <month>'")
                    break
            m = re.search(r"(?:payments|distributions) on the notes are (?:paid|made)(?: in cash)? on each (?:payment|distribution) date commencing " + DATE +
                          r",?\s*and on the " + DAYNUM + r" (?:calendar )?day of each subsequent month", text, re.I | re.S)
            if m:
                got = (int(m.group(4)), dt.date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2))), "'paid on each Payment Date commencing <date>, and on the Nth day of each subsequent month'")
                break
            m = re.search(r"(?:payment|distribution) dates?[^.]{0,60}?(?:will be|are|is|occur on|fall on) the " + DAYNUM + r" (?:calendar )?day of each (?:calendar )?month", text, re.I | re.S)
            m2 = re.search(r"first (?:payment|distribution) date (?:will be|is|is assumed to be|occurs on)\s*(?:on\s*)?" + DATE, text, re.I | re.S)
            if m and m2:
                got = (int(m.group(1)), dt.date(int(m2.group(3)), MONTHS[m2.group(1).lower()], int(m2.group(2))), "'payment dates are the Nth day of each month' + 'first payment date is <date>'")
                break
        if got:
            put("pay_day", got[0], f"{where}: {got[2]}")
            put("first_dist", got[1].isoformat(), f"{where}: {got[2]}")
            if got[1].day != got[0]:
                notes.append(f"first distribution {got[1]} is not on day {got[0]} (a business-day adjustment)")
        else:
            unread("first_dist", "tried: 'distribution date is assumed to be the Nth day ... commencing <date>'; 'payments on the notes are made on "
                   "the Nth day of each month commencing in <month year>'; 'paid on each Payment Date commencing <date>, and on the Nth "
                   "day of each subsequent month'; 'payment dates are the Nth day of each month' with 'the first payment date is <date>' "
                   "(assumptions, then the whole document)")

    # ---- fees -------------------------------------------------------------------------------
    serv_sentence = None
    with reading("servicing_pct"):
        pats = [("'basic servicing fee is paid monthly and equals x% of the Pool Balance'", r"basic servicing fee is paid monthly and equals " + PCT + r" of the Pool Balance"),
                ("'Servicing Fee ... product of (1) x% per annum; (2) one-twelfth (or, first Payment Date, N divided by 360)'",
                 r"Servicing Fee for any (?:Payment|Distribution) Date will be an amount equal to the product of \(1\) " + PCT +
                 r" per annum;? \(2\) one-twelfth \(or, in the case of the first (?:Payment|Distribution) Date, (\d+),? divided by 360\)"),
                ("'servicing fee ... x% per annum'", r"servicing fee(?: rate)?[^.;]{0,160}?" + PCT + r"\s*per annum"),
                ("'servicing fee (rate) is/equals x%'", r"servicing fee(?: rate)? (?:is|equals|of|will be|is equal to|is assumed to be)[^.;]{0,80}?" + PCT)]
        m, how = first(pats, EX)
        where = "assumption"
        if not m:
            m, how = first(pats, T)
            where = "document (the assumptions do not state it)"
        if m:
            put("servicing_pct", float(m.group(1)), f"{where}: {how}")
            serv_sentence = m.group(0)
            d = re.search(r"in the case of the first (?:Payment|Distribution) Date,? (\d+),? divided by 360", m.group(0), re.I) \
                or (re.search(r"in the case of the first (?:Payment|Distribution) Date,? (\d+),? divided by 360", EX, re.I) if where == "assumption" else None)
            if d:
                put("first_period_servicing_days", int(d.group(1)), "assumption: servicing fee, first payment date")
        else:
            unread("servicing_pct", tried(pats))

    with reading("other_fees"):
        pats = [("'all other fees, expenses and indemnities are equal to zero'", r"all\s+other fees,? expenses(?: and indemnities)? are (?:equal to )?(?:zero|\$0)"),
                ("'no other fees or expenses are paid'", r"no other fees(?:,? (?:or|and) expenses)? (?:are|is|will be) (?:paid|payable|assumed|incurred)"),
                ("'other fees and expenses are zero'", r"(?:other|remaining) fees and expenses (?:of the issuing entity )?are (?:assumed to be )?(?:zero|\$0)"),
                ("'the only fee ... is the servicing fee'", r"(?:the )?only fees? (?:paid|payable)[^.]{0,80}?(?:is|are) the servicing fee")]
        m, how = first(pats, EX)
        if m:
            put("other_fees", 0, "assumption: " + how)
        elif serv_sentence and serv_sentence in EX:
            rest = EX.replace(serv_sentence, " ")
            others = [s.strip()[:200] for s in sentences(rest) if re.search(r"\b(?:fees?|expenses?)\b", s, re.I)]
            if not others:
                put("other_fees", 0, "the assumptions name the servicing fee and no other fee or expense")
            else:
                unread("other_fees", tried(pats) + f"; the assumptions mention another fee or expense: {others[0]!r}")
        else:
            unread("other_fees", tried(pats))

    # ---- credit enhancement ---------------------------------------------------------------
    with reading("reserve_pct_cutoff"):
        pats = [("'Specified Reserve Account Balance will be the lesser of x% of the initial aggregate receivables principal balance'",
                 r'Specified Reserve Account Balance\s*"?\s*will be the lesser of (?:at least )?' + PCT + r" of the (initial aggregate receivables principal balance)"),
                ("'reserve account required amount ... at least x% of the adjusted pool balance as of the cut-off date'",
                 r"reserve account required amount[^.]{0,80}?is expected to be at least " + PCT + r" of the (adjusted pool balance as of the cut-?\s?off date)"),
                ("'specified/required reserve (account) balance/amount ... x% of the <initial base>'",
                 r"(?:specified|required|targeted?) reserve (?:account )?(?:balance|amount)[^.]{0,200}?" + PCT + r" of the (" + BASE_INIT + r")"),
                ("'reserve account ... initially/funded ... x% of the <initial base>'",
                 r"reserve account[^.]{0,200}?(?:initial|initially|funded|deposit)[^.]{0,120}?" + PCT + r" of the (" + BASE_INIT + r")")]
        m, how = first(pats, T)
        if m:
            put("reserve_pct_cutoff", float(m.group(1)), how)
            f["reserve_base"] = "adjusted" if "adjusted" in m.group(2).lower() else "pool"
        else:
            unread("reserve_pct_cutoff", tried(pats))

    with reading("oc_target_pct"):
        pats = [("'<OC target> is the greater of (a) x% of the <current pool> and (b) y% of the <initial pool>'",
                 OC_TERM + r"[^.]{0,250}?(?:the greater|the larger) of\s*\(?(?:a|i|1)\)\s*" + PCT + r" of the (" + BASE_CUR + r")[^.]{0,160}?and\s*\(?(?:b|ii|2)\)\s*" + PCT + r" of the (" + BASE_INIT + r")"),
                ("'<OC target> ... x% of the <current pool> ... but not less than / with a floor of y% of the <initial pool>'",
                 OC_TERM + r"[^.]{0,160}?" + PCT + r" of the (" + BASE_CUR + r")[^.]{0,250}?(?:but (?:not|never) less than|subject to a floor of|a floor equal to|provided[^.]{0,80}?not (?:be )?less than)\s*" + PCT + r" of the (" + BASE_INIT + r")"),
                ("'<OC target> will be x% of the initial aggregate receivables principal balance' (Ally)",
                 OC_TERM + r'\s*"?\s*will be ' + PCT + r" of the (initial aggregate receivables principal balance)"),
                ("'<OC target> means, with respect to any Payment Date, x% of the Adjusted Pool Balance as of the Cut-off Date' (Hyundai)",
                 OC_TERM + r'\s*"?\s*means, with respect to any (?:Payment|Distribution) Date, ' + PCT + r" of the (Adjusted Pool Balance as of the Cut-?\s?off Date)"),
                ("'<OC target> ... x% of the <initial pool>'",
                 OC_TERM + r"[^.]{0,160}?(?:will be|is|equals|means|equal to|of)[^.]{0,100}?" + PCT + r" of the (" + BASE_INIT + r")")]
        m, how = first(pats, T)
        if m and len(m.groups()) == 4:
            put("oc_target_pct", float(m.group(1)), how)
            put("oc_base", "current", how)
            put("oc_formula", "max", how)
            f["_oc_floor"] = (float(m.group(3)), "adjusted" if "adjusted" in m.group(4).lower() else "pool")
            f["oc_current_base"] = "adjusted" if "adjusted" in m.group(2).lower() else "pool"
        elif m:
            sent = T[m.start():T.find(".", m.end()) + 1 if T.find(".", m.end()) > 0 else m.end()]
            if re.search(r"greater of|larger of|lesser of|floor|not less than|step[- ]?down|plus\b", sent, re.I):
                unread("oc_target_pct", f"the overcollateralization target sentence has a form no phrasing reads: {sent[:300]!r}")
            else:
                put("oc_target_pct", float(m.group(1)), how)
                put("oc_base", "initial", how)
                put("oc_cutoff_base", "adjusted" if "adjusted" in m.group(2).lower() else "pool", how)
        else:
            unread("oc_target_pct", tried(pats))

    with reading("cleanup_pct"):
        pats = [("'its x% clean-up call option'", r"its (\d+(?:\.\d+)?)% clean-?\s?up call option"),
                ("'purchase the receivables when the pool balance declines to x% or less of the pool balance as of the cut-off date'",
                 r"(?:may|will be permitted to|has the (?:right|option) to) purchase the receivables when the pool balance of the receivables declines to " + PCT +
                 r" or less of the (pool balance of the receivables as of the cut-?\s?off date)"),
                ("'... declines/is reduced to x% or less of the <initial pool>'",
                 r"(?:declines?|decreases?|has declined|is reduced|has been reduced|falls?|is|are|will be)(?: to)? " + PCT + r" or less of the (" + BASE_INIT + r")"),
                ("'x% clean-up call / optional purchase'", r"(\d+(?:\.\d+)?)%\s*(?:clean-?\s?up call|optional (?:purchase|redemption|clean-?\s?up))")]
        m, how = first(pats, EX)
        where = "assumption"
        if not m:
            m, how = first(pats, T)
            where = "document"
        if m:
            put("cleanup_pct", float(m.group(1)), f"{where}: {how}")
            if len(m.groups()) >= 2 and m.group(2) and "adjusted" in m.group(2).lower():
                f["cleanup_base"] = "adjusted"
                notes.append("the clean-up call is measured on the adjusted pool balance; the builder's trigger measures the pool")
        else:
            unread("cleanup_pct", tried(pats))

    with reading("abs_from_origination"):
        pats = [("'ABS ... related/relative to the original number of receivables'",
                 r"\bABS\b[^.]{0,200}?(?:related|relative|in relation) to the original number of (?:receivables|contracts|motor vehicle)"),
                ("'ABS ... percentage of the original number of receivables'", r"\bABS\b[^.]{0,200}?percentage of the original number of (?:receivables|contracts)")]
        m, how = first(pats, T)
        if m:
            put("abs_from_origination", True, "ABS definition: " + how)
        else:
            unread("abs_from_origination", tried(pats))

    # ---- yield supplement overcollateralization -------------------------------------------
    ysoc_rows: list = []
    with reading("ysoc"):
        for b in blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            hdr = next((r for r in rows[:3] if any(re.search(r"Yield Supplement|YSOC", c, re.I) for c in r)), None)
            if hdr is None or not any(re.search(r"(?:Payment|Distribution) Date|Month|Collection Period|Period", c, re.I) for c in hdr):
                continue
            for r in rows:
                if r is hdr:
                    continue
                for i in range(0, len(r) - 1, 2):
                    lab, v = r[i], cell_num(r[i + 1])
                    if v is None:
                        continue
                    mm = re.match(MON + r"\s+(?:\d{1,2},\s*)?(\d{4})", lab)
                    if re.match(r"(?:Closing Date|Cut-?\s?off Date|Initial)", lab, re.I):
                        ysoc_rows.append(("closing", v))
                    elif mm:
                        ysoc_rows.append((month_key(mm.group(1), mm.group(2)), v))
                    elif re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", lab):
                        mo, _, yy = lab.split("/")
                        ysoc_rows.append((f"{int(yy):04d}-{int(mo):02d}", v))
                    elif re.fullmatch(r"\d{1,3}", lab):
                        ysoc_rows.append((int(lab), v))
    if ysoc_rows:
        with reading("ysoc"):
            out, bad = [], []
            for k, v in ysoc_rows:
                if k == "closing" or k == 0:
                    if not f.get("closing"):
                        bad.append("the YSOC schedule's closing date row needs the closing date, which was not read")
                        continue
                    out.append([f["closing"][:7], v, 0])
                elif isinstance(k, int):
                    if not f.get("first_dist"):
                        bad.append("the YSOC schedule numbers its payment dates; the first payment date was not read")
                        break
                    out.append([add_month_key(f["first_dist"][:7], k - 1), v, 1])
                else:
                    out.append([k, v, 1])
            if not any(o[2] == 0 for o in out):
                m = re.search(r"yield supplement overcollateralization amount[^.]{0,160}?(?:as of the cut-?\s?off date|on the closing date|initially)[^.]{0,80}?" + MONEY, T, re.I | re.S)
                if m and f.get("closing"):
                    out.append([f["closing"][:7], num(m.group(1)), 0])
                    f["_found"]["ysoc_initial"] = "the YSOC amount as of the cut-off date, from its sentence"
                else:
                    bad.append("the YSOC schedule has no closing date row and no sentence gives the YSOC as of the cut-off date")
            out.sort(key=lambda o: (o[2], o[0]))
            keys = [o[0] for o in out]
            if len(set(keys)) != len(keys):
                bad.append("the YSOC schedule has two amounts for one month")
            pay = [o[0] for o in out if o[2] == 1]
            if pay and f.get("first_dist") and pay[0] != f["first_dist"][:7]:
                bad.append(f"the YSOC schedule starts in {pay[0]}, not in the first payment month {f['first_dist'][:7]}")
            gaps = [b for a, b in zip(pay, pay[1:]) if add_month_key(a, 1) != b]
            if gaps:
                bad.append(f"the YSOC schedule skips a month before {gaps[0]}")
            if out and out[0][2] == 0 and pay and out[0][0] >= pay[0]:
                bad.append("the YSOC closing date row is not before the first payment month")
            if bad:
                refuse.extend(bad)
            else:
                put("ysoc", [[k, v] for k, v, _ in out], "Yield Supplement Overcollateralization Amount schedule (first row: the closing date)")
    with reading("discount_rate"):
        m = re.search(r'Discount Rate\s*"?\s*(?:means|is|equals|will be|of)[^.]{0,40}?' + PCT, T, re.I | re.S)
        if m:
            f["discount_rate"] = float(m.group(1))
        if not f.get("ysoc"):
            if re.search(r"yield supplement account|yield supplement deposit", T, re.I):
                refuse.append("a yield supplement account (cash deposited for low-APR receivables), which the builder does not run")
            elif re.search(r"yield supplement overcollateralization|\bYSOC\b", T, re.I):
                refuse.append("a yield supplement overcollateralization amount whose schedule this parser could not read "
                              "(looked for a table headed '<Payment/Distribution Date | Month> ... Yield Supplement Overcollateralization Amount')")
            elif f.get("discount_rate"):
                refuse.append(f"Discount Rate {f['discount_rate']}% with no yield supplement overcollateralization schedule read")

    # ---- classes ----------------------------------------------------------------------------
    bal: dict[str, float] = {}
    table_bal: dict[str, float] = {}
    cover_rates: dict[str, float] = {}
    notes_totals: list = []
    with reading("classes"):
        for b in blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            # horizontal: a row of "Class X Notes" headers, then a principal row
            hdr = None
            for r in rows:
                hs = [re.fullmatch(r"Class\s+" + CLS + r"\s+Notes(?:\s*\(\d\))?", c) for c in r]
                if sum(1 for x in hs if x) >= 2:
                    hdr = [cls_name(x.group(1)) if x else ("TOTAL" if re.fullmatch(r"Total", c, re.I) else None) for x, c in zip(hs, r)]
                    continue
                if hdr and r and re.match(r"(?:(?:Initial|Original|Aggregate)\s+)*Principal (?:Balance|Amount)", r[0], re.I):
                    vals = [cell_num(c) for c in r[1:]]
                    names = [x for x in hdr if x]
                    if len(vals) == len(names):
                        for cname, v in zip(names, vals):
                            if v is None:
                                continue
                            if cname == "TOTAL":
                                notes_totals.append(("class table total", v))
                            else:
                                table_bal.setdefault(cname, v)
                if hdr and r and re.match(r"Interest Rate", r[0], re.I):
                    names = [x for x in hdr if x and x != "TOTAL"]
                    vals = [cell_num(c) for c in r[1:1 + len(names)]]
                    for cname, v in zip(names, vals):
                        if v is not None:
                            cover_rates.setdefault(cname, v)
            # vertical: "Class | Initial Principal Amount | Interest Rate | ..." and a row a class
            h0 = rows[0] if rows else []
            pi = next((i for i, c in enumerate(h0) if re.search(r"Principal (?:Amount|Balance)", c, re.I)), None)
            if h0 and re.fullmatch(r"Class(?:es)?(?: of Notes)?", h0[0], re.I) and pi is not None:
                ri = next((i for i, c in enumerate(h0) if re.search(r"Interest Rate", c, re.I)), None)
                for r in rows[1:]:
                    mm = CLS_FULL.fullmatch(r[0])
                    if re.match(r"Total", r[0], re.I) and len(r) > 1:
                        v = cell_num(r[pi]) if pi < len(r) else None
                        if v is None:
                            v = next((cell_num(x) for x in r[1:] if cell_num(x) is not None), None)
                        if v is not None:
                            notes_totals.append(("class table total", v))
                        continue
                    if not mm or pi >= len(r):
                        continue
                    v = cell_num(r[pi])
                    if v is not None:
                        table_bal.setdefault(cls_name(mm.group(1)), v)
                    if ri is not None and ri < len(r) and len(r) == len(h0):
                        rv = cell_num(r[ri])
                        if rv is not None:
                            cover_rates.setdefault(cls_name(mm.group(1)), rv)
        bal.update(table_bal)
        for rx in (r"Class " + CLS + r" Notes with an (?:initial |aggregate )*principal (?:balance|amount) of " + MONEY,
                   r"Class " + CLS + r" Notes in an (?:initial |aggregate )*principal (?:balance|amount) of " + MONEY,
                   r"Class " + CLS + r" Notes, with an (?:initial |aggregate )*principal (?:balance|amount) of " + MONEY):
            for mm in re.finditer(rx, T):
                bal.setdefault(cls_name(mm.group(1)), num(mm.group(2)))
        for mm in re.finditer(r"\$\s?([\d,]{9,})(?:\s+\w+){0,3}\s+(?:Automobile |Auto Loan |Motor Vehicle )?(?:Receivables[- ])?(?:Asset[- ]Backed )Notes", T[:20000]):
            notes_totals.append(("cover", num(mm.group(1))))
        # The assumptions may size classes differently from the cover (e.g. the A-2 split).
        assumed = {}
        for mm in re.finditer(r"(?:original|initial) principal (?:amount|balance) of the Class " + CLS + r" Notes (?:is|equals|will be|of) " + MONEY, EX):
            assumed[cls_name(mm.group(1))] = num(mm.group(2))

    rates: dict[str, float] = {}
    with reading("rates"):
        for mm in re.finditer(r"Class " + CLS + r" Notes,? (?:(?:bear|bears|accrue|accrues|accruing) interest )?(?:at|of) (?:an? (?:assumed )?(?:interest )?rate of |a fixed rate of )?" + PCT, EX):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))
        uses_cover = re.search(r"interest rates?[^.]{0,80}?(?:are|is|equal to|will be)[^.]{0,60}?(?:set forth|stated|shown|described) on the (?:front )?cover", EX, re.I)
        if uses_cover:
            for k, v in cover_rates.items():
                rates.setdefault(k, v)
    days: dict[str, str] = {}
    with reading("day counts"):
        for s in sentences(T):
            if not re.search(r"actual number of days|360-day year|twelve 30-day months|30/360|actual/360", s, re.I):
                continue
            for cl in re.split(r"(?=\b(?:interest (?:accrues|will accrue|is calculated|will be calculated|on)|Interest on)\b)", s):
                if re.search(r"actual number of days|actual/360", cl, re.I):
                    kind = "Actual/360"
                elif re.search(r"360-day year (?:consisting|comprised) of twelve 30-day months|30/360", cl, re.I):
                    kind = "30/360"
                else:
                    continue
                for c in classes_in(cl):
                    days.setdefault(c, kind)

    with reading("classes"):
        if assumed:
            f["_found"]["classes_note"] = "the assumptions size " + ", ".join(sorted(assumed)) + " differently from the cover"
        final_bal = {**bal, **assumed}
        classes = []
        for cname in sorted(final_bal, key=class_order):
            if not re.fullmatch(r"[A-Z]\d*[A-Z]?", cname):
                continue
            e = {"name": cname, "balance": final_bal[cname], "rate": rates.get(cname)}
            if cname in days:
                e["dayCount"] = days[cname]
            elif any(v == "Actual/360" for v in days.values()):
                e["dayCount"] = "30/360"  # the Actual/360 sentence names its classes; the rest accrue 30/360
            else:
                e["dayCount"] = None
            if cname.startswith("A"):
                e["interest_group"] = "A"  # Class A interest is paid pro rata, same priority
            g = re.fullmatch(r"(A\d+)[A-Z]", cname)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        for e in classes:
            if e["rate"] is None:
                refuse.append(f"Class {e['name']}: no assumed interest rate read (looked for 'Class X Notes at/of y%' in the assumptions"
                              + ("" if uses_cover else ", or a sentence pointing to the cover's rates") + ")")
            if e["dayCount"] is None:
                refuse.append(f"Class {e['name']}: no day count read (looked for 'actual number of days' / '360-day year consisting of twelve 30-day months')")
        groups = {}
        for e in classes:
            if "principal_group" in e:
                groups.setdefault(e["principal_group"], []).append(e["name"])
        for g, members in groups.items():
            ok = any(re.search(r"pro rata|ratabl", s, re.I) and set(members) <= set(classes_in(s)) for s in sentences(T))
            if not ok:
                refuse.append(f"Classes {', '.join(members)}: split class with no sentence saying principal is paid pro rata between them")
        rates_unused = sorted(set(rates) - set(final_bal))
        if rates_unused:
            f["_found"]["rates_without_balance"] = rates_unused
        if classes:
            put("classes", classes, "class table / summary balances; assumed rates; day counts")
        else:
            unread("classes", "tried: a vertical class table ('Class | Initial Principal Amount ...'); a row of 'Class X Notes' headers over a "
                   "'(Initial) Principal Balance/Amount' row; 'Class X Notes with/in an initial principal balance of $'")
        # Class balances add to the printed notes total.
        if classes:
            tot_all = round(sum(bal.values()), 2)
            tot_tab = round(sum(table_bal.values()), 2)
            if not notes_totals:
                refuse.append("no printed total of the notes to check the class balances against (looked for a 'Total' row in the class "
                              "table and '$<amount> ... Asset Backed Notes' on the cover)")
            elif not any(abs(v - t) < 1.0 for _, v in notes_totals for t in (tot_all, tot_tab)):
                refuse.append(f"class balances add to {tot_all:,.2f} (table {tot_tab:,.2f}), not to the printed notes total "
                              + ", ".join(f"{w} {v:,.2f}" for w, v in notes_totals))
            if assumed:
                for g, members in groups.items():
                    if set(members) & set(assumed):
                        if abs(sum(final_bal[x] for x in members) - sum(bal.get(x, 0) for x in members)) > 1.0 and all(x in bal for x in members):
                            refuse.append(f"the assumed sizes of {', '.join(members)} do not add to their cover sizes")

    # ---- hypothetical pools -----------------------------------------------------------------
    with reading("replines"):
        first_pay = None
        pats = [("'each payment on the receivables is made on the last day of each month ... commencing in <month year>'",
                 r"each (?:scheduled )?payment on the receivables is made on the last day of each month[^.]{0,80}?commencing in " + MON + r"\s+(\d{4})"),
                ("'payments on the receivables are made ... commencing/beginning in <month year>'",
                 r"(?:scheduled )?payments? on (?:each of )?the receivables (?:is|are) made[^.]{0,120}?(?:commencing|beginning|starting)(?: in| with)?(?: the month of)? " + MON + r"(?:\s+\d{1,2},)?\s+(\d{4})"),
                ("'the first (scheduled) payment on each receivable is made in <month year>'",
                 r"first (?:scheduled )?payment (?:on|of) (?:each|the) receivables? (?:is|will be) (?:made |due )?(?:in|on) " + MON + r"(?:\s+\d{1,2},)?\s+(\d{4})")]
        m, how = first(pats, EX)
        if m:
            first_pay = month_key(m.group(1), m.group(2))
        start = next((i for i, b in enumerate(blocks) if offs[i] >= h), 0)
        stop = first_wal_block if first_wal_block is not None else len(blocks)
        lines, seen, totals, problems, headed = [], set(), [], [], False
        for b in blocks[start:stop]:
            if b[0] != "t":
                continue
            rows = b[1]
            data_i = next((i for i, r in enumerate(rows) if sum(1 for x in r if cell_num(x) is not None) >= 3), None)
            if data_i is None or data_i == 0:
                continue
            head_rows = rows[:data_i]
            htxt = " ".join(" ".join(r) for r in head_rows)
            if not (re.search(r"Balance", htxt, re.I) and re.search(r"APR|Interest Rate|Annual Percentage", htxt, re.I)
                    and re.search(r"Remaining", htxt, re.I)):
                continue
            n = len(rows[data_i])
            # Header cells over the data columns: header rows with as many cells as a data row (or one
            # fewer, the pool number's column having no heading), stacked.
            cols = [""] * n
            used = False
            for r in head_rows:
                if len(r) == n:
                    cols = [a + " " + b_ for a, b_ in zip(cols, r)]
                    used = True
                elif len(r) == n - 1:
                    cols = [cols[0]] + [a + " " + b_ for a, b_ in zip(cols[1:], r)]
                    used = True
            if not used:
                problems.append(f"a hypothetical pool table whose header ({htxt[:120]!r}) does not line up with its {n} columns")
                continue
            headed = True
            col = lambda rx: next((i for i, c in enumerate(cols) if re.search(rx, c, re.I)), None)
            ci = {"bal": col(r"Balance"), "apr": col(r"APR|Interest Rate|Annual Percentage|Coupon"),
                  "rem": col(r"Remaining"), "orig": col(r"Original (?:Term|Number)|Original\b(?!.*Balance)"),
                  "age": col(r"\bAge\b|Seasoning|Elapsed"), "next": col(r"(?:Next|First) (?:Scheduled )?Payment"),
                  "pool": col(r"^\s*(?:Hypothetical\s+)?(?:Receivables\s+)?Pool(?:\s+(?:Number|No\.?|#))?\s*$|^\s*$")}
            if ci["bal"] is None or ci["apr"] is None or ci["rem"] is None or (ci["orig"] is None and ci["age"] is None):
                problems.append(f"a hypothetical pool table with columns {[c.strip() for c in cols]} (needs balance, APR, remaining term and original term or age)")
                continue
            if ci["next"] is None and first_pay is None:
                problems.append("no first payment month for the hypothetical pools (no next payment column; " + tried(pats) + ")")
                continue
            for r in rows[data_i:]:
                if re.match(r"(?:Total|Aggregate)", r[0], re.I):
                    v = next((cell_num(x) for x in r[1:] if cell_num(x) is not None), None)
                    if v is not None:
                        totals.append(v)
                    continue
                if len(r) != n:
                    if sum(1 for x in r if cell_num(x) is not None) >= 3:
                        problems.append(f"pool row {r[:3]} has {len(r)} cells for {n} columns")
                    continue
                others = {v for kk, v in ci.items() if kk != "pool" and v is not None}
                pid = r[ci["pool"]] if ci["pool"] is not None and ci["pool"] not in others else None
                if pid is not None:
                    if pid in seen:
                        continue  # a page's repeated row
                    seen.add(pid)
                balv, apr, rem = cell_num(r[ci["bal"]]), cell_num(r[ci["apr"]]), cell_num(r[ci["rem"]])
                orig = cell_num(r[ci["orig"]]) if ci["orig"] is not None else None
                age = cell_num(r[ci["age"]]) if ci["age"] is not None else None
                if orig is None and age is not None and rem is not None:
                    orig = rem + age
                if age is not None and orig is not None and rem is not None and int(orig) - int(rem) != int(age):
                    problems.append(f"hypothetical pool {pid or r[0]}: original {orig:g} - remaining {rem:g} != age {age:g}")
                fp = first_pay
                if ci["next"] is not None:
                    nm = re.fullmatch(MON + r"\s+(?:\d{1,2},\s*)?(\d{4})", r[ci["next"]])
                    fp = month_key(nm.group(1), nm.group(2)) if nm else None
                if None in (balv, apr, rem, orig) or fp is None:
                    problems.append(f"hypothetical pool {pid or r[0]} unreadable" + ("" if fp else " (no first payment month)"))
                    continue
                lines.append([balv, apr, fp, int(orig), int(rem)])
        if lines:
            put("replines", lines, "hypothetical pools" + (f"; first payment month from {how}" if first_pay else "; next payment month per pool"))
            pool_tot = round(sum(x[0] for x in lines), 2)
            f["pool_balance"] = pool_tot
            if not totals:
                mm = re.search(r"(?:aggregate (?:receivables )?principal balance|pool balance)[^.]{0,80}?(?:as of the cut-?\s?off date|cut-?\s?off date)[^.]{0,40}?(?:was|is|of|equal to)\s*" + MONEY, T, re.I | re.S)
                if mm:
                    totals.append(num(mm.group(1)))
                    f["_found"]["pool_total"] = "the pool balance as of the cut-off date (the pool table prints no total)"
            if not totals:
                problems.append("the hypothetical pools have no printed total to check them against (no 'Total' row, no pool balance as of the cut-off date)")
            elif abs(totals[0] - pool_tot) > max(1.0, 0.01 * len(lines)):
                problems.append(f"hypothetical pools add to {pool_tot:,.2f}, not to their printed total {totals[0]:,.2f}")
        elif not headed and not problems:
            unread("replines", "no hypothetical pool table found between the 'Weighted Average Life' heading and the first decrement table "
                   "(looked for a table headed with a balance, an APR and a remaining term)")
        refuse.extend(problems)

    # ---- decrement tables -------------------------------------------------------------------
    with reading("wal"):
        wal_call, wal_mat, speeds = {}, {}, None
        cap: list[str] = []
        for b in blocks[max(0, (first_wal_block or 0) - 6):]:
            if b[0] == "p":
                if len(b[1]) < 400 and re.search(r"Percent(?:age)?\b|Outstanding|ABS Percentages|Principal Balance", b[1], re.I):
                    names = [cls_name(x) for x in re.findall(r"Class\s+" + CLS + r"(?=\s+Notes|\s*$|\s*,|\s+and\b)", b[1])]
                    names += [n for n in classes_in(b[1]) if n not in names]
                    if names:
                        cap = list(dict.fromkeys(names))
                continue
            rows = b[1]
            if not any(re.match(r"Weighted Average Li", r[0], re.I) for r in rows):
                continue
            tnames: list[str] = []
            sp_row = None
            for r in rows:
                cl = [CLS_FULL.fullmatch(c) for c in r if re.match(r"Class\s", c)]
                if cl and all(cl) and sp_row is None:
                    tnames = [cls_name(x.group(1)) for x in cl]
                if sp_row is None and len(r) > 1 and re.match(r"(?:(?:Payment|Distribution) Date|Date|ABS|Prepayment)", r[0], re.I):
                    sp = [cell_num(x) for x in r[1:]]
                    if None not in sp:
                        sp_row = sp
            names = tnames or cap
            if not names:
                refuse.append("a decrement table with a weighted average life row names no class")
                continue
            if sp_row is None:
                refuse.append(f"the decrement table for Class {', '.join(names)} has no row of ABS speeds")
                continue
            k = len(names)
            L = len(sp_row)
            if k > 1 and L % k == 0 and all(sp_row[i * (L // k):(i + 1) * (L // k)] == sp_row[:L // k] for i in range(k)):
                per = L // k
                split = True
            else:
                per, split = L, False
            sp = sp_row[:per]
            if speeds is None:
                speeds = sp
            elif sp != speeds:
                refuse.append(f"the Class {', '.join(names)} table prints other ABS speeds ({sp} vs {speeds})")
                continue
            for r in rows:
                if not re.match(r"Weighted Average Li", r[0], re.I):
                    continue
                vals = [cell_num(x) for x in r[1:]]
                if re.search(r"call", r[0], re.I):
                    tgt = wal_call
                elif re.search(r"maturity", r[0], re.I):
                    tgt = wal_mat
                else:
                    refuse.append(f"Class {', '.join(names)}: a weighted average life row that says neither to call nor to maturity ({r[0]!r})")
                    continue
                if len(vals) != L:
                    refuse.append(f"Class {', '.join(names)}: {r[0]!r} has {len(vals)} cells for {L} speeds")
                    continue
                for i, cn in enumerate(names):
                    tgt[cn] = vals[i * per:(i + 1) * per] if split else vals[:per]
            cap = []
        # A table for a split class's group (Class A-2) is the table of each member (A-2a, A-2b).
        cls_names = {c["name"] for c in f.get("classes") or []}
        grp = {}
        for c in f.get("classes") or []:
            if "principal_group" in c:
                grp.setdefault(c["principal_group"], []).append(c["name"])
        for tgt in (wal_call, wal_mat):
            for g, members in grp.items():
                if g in tgt and g not in cls_names:
                    for mbr in members:
                        tgt.setdefault(mbr, tgt[g])
                    del tgt[g]
        if speeds is not None:
            put("abs", speeds, "decrement tables")
            if wal_call:
                put("wal_call", wal_call, "decrement tables: to call")
            else:
                unread("wal_call", "no 'Weighted Average Life ... to Call' row read")
            if wal_mat:
                put("wal_maturity", wal_mat, "decrement tables: to maturity")
            no_bal = sorted((set(wal_call) | set(wal_mat)) - cls_names)
            if no_bal and cls_names:
                refuse.append(f"Class {', '.join(no_bal)} has a WAL table but no balance was read")
        else:
            unread("abs", "no decrement table with a row of ABS speeds")

    # An adjusted pool balance is the pool less its YSOC: a target on it with no YSOC read means the
    # schedule was missed (or is defined some other way), not that there is none.
    adj = [k for k, v in (("reserve", f.get("reserve_base")), ("overcollateralization target", f.get("oc_cutoff_base") or f.get("oc_current_base")),
                          ("overcollateralization floor", (f.get("_oc_floor") or (0, ""))[1]), ("clean-up call", f.get("cleanup_base"))) if v == "adjusted"]
    if adj and not f.get("ysoc"):
        refuse.append(f"the {', '.join(adj)} {'is' if len(adj) == 1 else 'are'} measured on the adjusted pool balance, but no yield supplement "
                      "overcollateralization schedule was read")

    # ---- floors that need the pool -----------------------------------------------------------
    if f.get("_oc_floor") and f.get("pool_balance") is not None:
        pct, base = f.pop("_oc_floor")
        init = f["pool_balance"] - (f["ysoc"][0][1] if base == "adjusted" and f.get("ysoc") else 0.0)
        if base == "adjusted" and not f.get("ysoc"):
            notes.append("the OC floor is on the adjusted pool balance and no YSOC was read: taken on the pool")
        put("oc_floor_amt", round(init * pct / 100, 2), f"{pct}% of the initial {'adjusted ' if base == 'adjusted' else ''}pool balance")
        f["oc_floor_pct"] = pct
    elif f.get("_oc_floor"):
        f.pop("_oc_floor")
        refuse.append("the overcollateralization floor needs the pool balance, and the hypothetical pools were not read")
    if f.get("oc_base") == "current" and f.get("ysoc") and f.get("oc_current_base") == "pool":
        refuse.append("the overcollateralization target is a share of the current pool balance (not the adjusted pool balance) on a YSOC deal, which the builder does not run")

    # ---- what the builder needs --------------------------------------------------------------
    for k in NEEDED:
        if f.get(k) in (None, [], {}, ""):
            why = f["_unread"].get(k) or f["_unread"].get({"wal_call": "wal", "abs": "wal", "pay_day": "first_dist"}.get(k, k))
            refuse.append(f"{k} not read" + (f" ({why})" if why else ""))
    if notes:
        f["_notes"] = notes
    if refuse:
        f["_refuse"] = "; ".join(dict.fromkeys(refuse))
    if not f["_unread"]:
        del f["_unread"]
    return f


def compare(facts: dict, fixture: dict) -> list[str]:
    """The fixture's facts this parse reads differently (the trust's name and id aside)."""
    return [f"{k}: parsed {json.dumps(facts.get(k))[:160]} vs fixture {json.dumps(v)[:160]}"
            for k, v in fixture.items() if not k.startswith("_") and k not in ("name", "deal_id", "shelf", "source")
            and facts.get(k) != v]


if __name__ == "__main__":
    # python auto_parse_prime.py <424b.htm>                       -> the facts, as JSON
    # python auto_parse_prime.py <424b.htm> --fixture <facts.json> -> each fact read differently, then the refusal
    facts = parse(Path(sys.argv[1]).read_text(errors="replace"))
    if "--fixture" in sys.argv:
        diffs = compare(facts, json.loads(Path(sys.argv[sys.argv.index("--fixture") + 1]).read_text()))
        print("\n".join(diffs) or "reads the fixture's facts exactly")
        if facts.get("_refuse"):
            print("refused:", facts["_refuse"])
        sys.exit(1 if diffs or facts.get("_refuse") else 0)
    print(json.dumps(facts, indent=1))
