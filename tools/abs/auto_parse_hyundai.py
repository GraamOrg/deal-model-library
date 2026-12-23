#!/usr/bin/env python3
"""Read a Hyundai Auto Receivables Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Hyundai Auto Receivables Trust 2026-B template:

* the summary's class table ("Class | Initial Principal Amount | Interest Rate | Final Scheduled
  Maturity Date"), its cut-off date ("after the close of business on <date>, ... the "cut-off
  date"", or the glossary's "Cut-off Date" means close of business on <date>") and its clean-up call
  ("declines to x% or less of the pool balance of the receivables as of the cut-off date");
* "Weighted Average Life of the Notes": the ABS definition (on the original number of receivables,
  so ABS counts from each pool's origination), the ABS Tables' assumptions (payment months, the
  assumed class sizes where they differ from the cover, the Payment Dates and first one, the
  Closing Date, the assumed note rates, the Servicing Fee with its first-period day count), the
  hypothetical pools (balance, APR, next payment, original and remaining number of scheduled
  payments, age) and one "Percentage of Class X Notes Principal at Various ABS Percentages" table a
  class, ending in "Weighted Average Life to Call / to Maturity (years)" rows;
* the interest day counts ("Interest on the Class A-1 Notes and the Class A-2-B Notes will be
  calculated on the basis of the actual number of days ..."), the Class A-2 split (A-2-A and A-2-B
  pro rata), the reserve account required amount (x% of the adjusted pool balance as of the cut-off
  date), the Target Overcollateralization Amount (x% of the Adjusted Pool Balance as of the Cut-off
  Date) and the Yield Supplement Overcollateralization Amount schedule (the Closing Date row first,
  keyed to the closing month, then one row a Payment Date).

    python auto_parse_hyundai.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed; a printed cell that cannot be read
as a number is kept as null in its row so the other speeds keep their places. "other_fees" is 0
only when the ABS Tables' assumptions name the Servicing Fee and no other fee or expense.

Two things the facts carry that auto.py (as of this parser) only approximates, said here so the
tie-out is read right: the YSOC deal's Target Overcollateralization Amount is a share of the
Adjusted Pool Balance as of the cut-off (the pool less the Closing Date YSOC, the first "ysoc"
row), and the pools whose next payment is a month after the others (June against May 2026) pay
interest only in that first month.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2-A, A-2-B, B, C (hyphens may be non-breaking in the HTML).
CLS = r"([A-Z](?:[-\u2011]\d+(?:[-\u2011][A-Z])?)?)"


def cls_name(s: str) -> str:
    return re.sub(r"[-\u2011]", "", s.upper())


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # The filings carry Word page-number field codes ("Field: Page; Sequence: 15; ...") as lines of
    # their own, sometimes inside a sentence that runs across the page.
    T = re.sub(r"\n(?:Field:[^\n]*\n)+", " ", doc.text)
    f: dict = {"_found": {}, "collateral_tags": ["auto-loan"]}

    def put(k, v, how):
        f[k] = v
        f["_found"][k] = how

    refuse: list[str] = []

    m = find(r"Hyundai Auto Receivables Trust (\d{4})-([A-Z0-9]+)", T)
    if not m:
        return f
    put("name", f"Hyundai Auto Receivables Trust {m.group(1)}-{m.group(2)}", "cover")
    put("deal_id", f"HART-{m.group(1)}-{m.group(2)}", "cover")
    put("shelf", "hyundai", "cover")

    m = (find(r"after the close of business on " + DATE + r"[^.]{0,80}?\"\s*cut-?off date\s*\"", T)
         or find(r"\"\s*Cut-?off Date\s*\"\s*means\s*(?:the\s*)?close of business on " + DATE, T))
    if m:
        put("cutoff", to_date(m), "summary / glossary: cut-off date")

    m = find(r"(?:may|will be permitted to) purchase (?:all )?the receivables when the pool balance of the receivables "
             r"declines to " + PCT + r" or less of the pool balance of the receivables as of the cut-?off date", T)
    if m:
        put("cleanup_pct", float(m.group(1)), "summary: optional early redemption")

    # The ABS Tables' assumptions: from their introduction to the first decrement table.
    m = find(r"\(the \"\s*ABS Tables\s*\"\)", T)
    i = m.start() if m else T.find("ABS Tables")
    j = T.find("Percentage of Class", i) if i >= 0 else -1
    ex = T[i:j if j > i else i + 40000] if i >= 0 else ""

    m = find(r"\"?\s*ABS\s*\"?,?\s*assumes a rate of prepayment each month which is related to the original number of receivables", T)
    if m:
        put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    m = find(r"payments on the Notes are paid in cash on each Payment Date commencing " + DATE +
             r",?\s*and on the (\d{1,2})\s?(?:st|nd|rd|th) calendar day of each subsequent month", ex)
    if m:
        put("first_dist", to_date(m), "assumption: Payment Dates")
        put("pay_day", int(m.group(4)), "assumption: Payment Dates")
    m = find(r"the Closing Date is " + DATE, ex)
    if m:
        put("closing", to_date(m), "assumption: Closing Date")

    rates: dict[str, float] = {}
    # The whole bullet: 2022 and earlier separate the classes' rates with semicolons.
    m = find(r"interest accrues on (the Class [^\n]*)", ex)
    if m:
        # 2022-C prints "Class B Notes at.6.46%" (a stray full stop before the rate).
        for mm in re.finditer(r"Class " + CLS + r" Notes at\.?\s*" + PCT, m.group(1)):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))

    m = find(r"Servicing Fee for any Payment Date will be an amount equal to the product of \(1\) " + PCT +
             r" per annum; \(2\) one-twelfth \(or, in the case of the first Payment Date, (\d+)\s*,?\s*divided by 360\)", ex)
    if m:
        put("servicing_pct", float(m.group(1)), "assumption: Servicing Fee")
        put("first_period_servicing_days", int(m.group(2)), "assumption: Servicing Fee, first Payment Date")
        # The bullets name the Servicing Fee alone: no trustee or other fee is assumed.
        others = re.findall(r"\b(?:fees?|expenses?)\b", ex.replace(m.group(0), ""), re.I)
        if not others:
            put("other_fees", 0, "assumptions name only the Servicing Fee")
    # 2012-A: the first period's days are a rule, not a number: "(or, in the case of the first
    # Payment Date, the number of days beginning with the day following the Cut-off Date to and
    # including the last day of the first Collection Period (assuming 30 day months), divided by
    # 360)", the glossary giving "the first Collection Period is the period from and including
    # <date> through and including <date>". Counted on 30-day months from the cut-off to that date.
    m = None if "servicing_pct" in f else find(
        r"Servicing Fee for any Payment Date will be an amount equal to the product of \(1\) " + PCT +
        r" per annum; \(2\) one-twelfth \(or, in the case of the first Payment Date, the number of days beginning with "
        r"the day following the Cut-?off Date to and including the last day of the first Collection Period "
        r"\(assuming 30 day months\),?\s*divided by 360\)", ex)
    mc = find(r"the first Collection Period is the period from and including " + DATE +
              r" through and including " + DATE, T)
    if m and mc and f.get("cutoff"):
        c0 = dt.date.fromisoformat(f["cutoff"])
        e = dt.date(int(mc.group(6)), MONTHS[mc.group(4).lower()], int(mc.group(5)))
        if c0 + dt.timedelta(days=1) != dt.date.fromisoformat(to_date(mc)):
            refuse.append("first Collection Period does not begin the day after the cut-off")
        else:
            d360 = (e.year - c0.year) * 360 + (e.month - c0.month) * 30 + min(e.day, 30) - min(c0.day, 30)
            put("servicing_pct", float(m.group(1)), "assumption: Servicing Fee")
            put("first_period_servicing_days", d360,
                "assumption: Servicing Fee, first Payment Date: cut-off to the end of the first Collection "
                "Period (glossary), 30-day months")
            others = re.findall(r"\b(?:fees?|expenses?)\b", ex.replace(m.group(0), ""), re.I)
            if not others:
                put("other_fees", 0, "assumptions name only the Servicing Fee")

    # Day counts.
    days: dict[str, str] = {}
    m = find(r"Interest on (the Class [^.]{0,200}?) will be calculated on the basis of the actual number of days", T)
    if m:
        for c in re.findall(r"Class " + CLS + r" Notes", m.group(1)):
            days[cls_name(c)] = "Actual/360"

    # Class balances: the summary's class table, then the assumptions' replacement sizes.
    bal: dict[str, float] = {}
    for b in doc.blocks:
        if b[0] != "t":
            continue
        rows = b[1]
        # The summary's "Class | Initial Principal Amount | Interest Rate | ..." or the cover's
        # "Principal Amount | Interest Rate | Final Scheduled Maturity Date" (2017-A and earlier: no
        # "Initial", no class column header).
        # The header may run over two rows (2016-B: "Final Scheduled" above "... Maturity Date").
        h = next((k for k, hr in enumerate(rows[:2])
                  if any(re.match(r"(?:Initial )?Principal Amount", c) for c in hr)
                  and any(re.match(r"Interest Rate", c) for c in hr)), None)
        if h is None:
            continue
        for r in rows[h + 1:]:
            # "A-1" (2023-A on) or "Class A-1 notes" (2022 and earlier).
            mm = re.fullmatch(r"(?:Class\s+)?" + CLS + r"(?:\s+[Nn]otes)?\s*(?:\(\d\))?", r[0].strip())
            v = cell_num(r[1]) if len(r) > 1 else None
            if mm and v is not None:
                bal.setdefault(cls_name(mm.group(1)), v)
        if bal:
            break
    for mm in re.finditer(r"original principal amount of the Class " + CLS + r" Notes is " + MONEY, ex):
        bal[cls_name(mm.group(1))] = num(mm.group(2))
        f["_found"].setdefault("classes_note", "ABS Tables assume class sizes that differ from the cover")
    order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
    classes = []
    for c in sorted(rates, key=order):
        if c not in bal:
            continue
        e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days.get(c, "30/360")}
        if c.startswith("A"):
            e["interest_group"] = "A"  # Class A interest is paid pro rata, same priority
        g = re.fullmatch(r"(A\d+)[A-Z]", c)
        if g:
            e["principal_group"] = g.group(1)  # A-2-A and A-2-B pro rata
        classes.append(e)
    if classes:
        if not find(r"pro rata among the Class A-2-A notes and Class A-2-B notes", T) and any(
                "principal_group" in c for c in classes):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        put("classes", classes, "summary class table / assumed sizes; assumed rates; day counts")

    m = find(r"reserve account required amount[^.]{0,80}?is (?:expected to be (?:at least )?|equal to )" + PCT +
             r" of the adjusted pool balance as of the cut-?off date", T)
    if m:
        put("reserve_pct_cutoff", float(m.group(1)), "summary: reserve account required amount (of the adjusted pool)")
    m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*means, with respect to any Payment Date, " + PCT +
             r" of the Adjusted Pool Balance as of the Cut-?off Date", T)
    if m:
        put("oc_target_pct", float(m.group(1)), "glossary: Target Overcollateralization Amount")
        put("oc_base", "initial", "glossary: Target Overcollateralization Amount (Adjusted Pool Balance at cut-off)")
    # 2013-A and earlier: "the greater of (a) 4.00% of the Adjusted Pool Balance on such Payment
    # Date and (b) 2.00% of the Adjusted Pool Balance as of the Cut-off Date". The floor is set in
    # dollars below, once the pools and the YSOC give the Adjusted Pool Balance at cut-off.
    oc_floor_adj = None
    m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*means, with respect to any Payment Date, the greater of "
             r"\(a\) " + PCT + r" of the Adjusted Pool Balance on such Payment Date and \(b\) " + PCT +
             r" of the Adjusted Pool Balance as of the Cut-?off Date", T)
    if m:
        put("oc_target_pct", float(m.group(1)), "glossary: Target Overcollateralization Amount (a), of the current Adjusted Pool Balance")
        oc_floor_adj = float(m.group(2))

    # Yield Supplement Overcollateralization Amount schedule (may run over several tables).
    ysoc: list = []
    for b in doc.blocks:
        if b[0] != "t":
            continue
        rows = b[1]
        if not (rows and len(rows[0]) >= 2 and re.match(r"Payment Date", rows[0][0])
                and re.search(r"Yield Supplement Overcollateralization Amount", rows[0][1])):
            continue
        for r in rows[1:]:
            if len(r) < 2:
                continue
            v = cell_num(r[1])
            if v is None:
                continue
            if re.match(r"Closing Date", r[0]) and f.get("closing"):
                ysoc.append([f["closing"][:7], v])
                continue
            mm = re.match(MON + r"\s+(\d{4})", r[0])
            if mm:
                ysoc.append([month_key(mm.group(1), mm.group(2)), v])
    if ysoc:
        put("ysoc", ysoc, "Yield Supplement Overcollateralization Amount schedule (first row: Closing Date)")
    elif find(r"Yield Supplement Overcollateralization Amount", T):
        refuse.append("a Yield Supplement Overcollateralization Amount whose schedule this parser could not read")

    # Hypothetical pools.
    lines: list = []
    for b in doc.blocks:
        if b[0] != "t" or lines:
            continue
        # The header: every row before the first pool row (2012-B and earlier stack it over five
        # rows: "Original ; Remaining" / "Term To ; Term To" / ... / "Hypothetical ; ..." / "Pool ; ...").
        k = next((n for n, r in enumerate(b[1]) if r and re.fullmatch(r"\d+", r[0].strip())), len(b[1]))
        head = " ".join(" ".join(r) for r in b[1][:max(k, 1)])
        if not (re.search(r"Hypothetical (?:\S+ )*?Pool", head) and "Next Payment" in head
                and re.search(r"Remaining (?:Number|Term)", head)):  # "Remaining Term" in 2021-A and earlier
            continue
        for r in b[1][1:]:
            if len(r) < 7 or not re.fullmatch(r"\d+", r[0]):
                continue
            balv, apr = cell_num(r[1]), cell_num(r[2])
            nm = re.fullmatch(MON + r"\s+(\d{4})", r[3])
            orig, rem, age = cell_num(r[4]), cell_num(r[5]), cell_num(r[6])
            if None in (balv, apr, orig, rem) or not nm:
                refuse.append(f"hypothetical pool {r[0]} unreadable")
                continue
            if age is not None and int(orig) - int(rem) != int(age):
                refuse.append(f"hypothetical pool {r[0]}: original - remaining != age")
            lines.append([balv, apr, month_key(nm.group(1), nm.group(2)), int(orig), int(rem)])
    if lines:
        put("replines", lines, "hypothetical pools (next payment month per pool)")
        # The total row prints "$" on newer deals, a bare number on 2015-B and earlier.
        m = find(r"(?<!Weighted Average )Total\s*(?:;\s*)?\$?\s*(\d[\d,]*\.\d\d)\b", T[T.find("Hypothetical Pool"):])
        if m and abs(num(m.group(1)) - sum(x[0] for x in lines)) > 0.005:
            refuse.append("hypothetical pools do not add to their printed total")

    if oc_floor_adj is not None:
        # Adjusted Pool Balance as of the cut-off = the pool less the Closing Date YSOC (the first
        # "ysoc" row). Checked against the summary's "the adjusted pool balance will exceed the
        # principal amount of the notes of all classes by $X" (notes + X = the adjusted pool).
        if not lines:
            refuse.append("OC floor on the Adjusted Pool Balance with no hypothetical pools")
        else:
            adj = sum(x[0] for x in lines) - (ysoc[0][1] if ysoc else 0.0)
            m = find(r"adjusted pool balance will exceed the (?:initial )?principal amount of the notes of all classes by "
                     + MONEY, T)
            notes = sum(c["balance"] for c in classes)
            if not m or abs(notes + num(m.group(1)) - adj) > 1.0:
                refuse.append("Adjusted Pool Balance at cut-off (pool less YSOC) does not match notes plus initial OC")
            else:
                put("oc_floor_amt", round(adj * oc_floor_adj / 100, 2),
                    f"glossary: Target Overcollateralization Amount (b), {oc_floor_adj}% of the Adjusted Pool "
                    "Balance as of the Cut-off Date (pool less Closing Date YSOC)")

    # Decrement tables.
    wal_call, wal_mat, speeds, cur = {}, {}, None, None
    for b in doc.blocks:
        if b[0] == "p":
            # One class a table, or two side by side (2017-A and earlier: "Percentage of Class A-3
            # and A-4 Notes ...", "Percentage of Class B and Class C Notes ...", the columns of
            # the first class then those of the second).
            mm = re.search(r"Percentage of (Class " + CLS + r"(?: and (?:Class )?" + CLS + r")?) Notes "
                           r"Principal at Various ABS Percentages", b[1])
            if mm:
                cur = [cls_name(x) for x in (mm.group(2), mm.group(3)) if x]
            continue

        def split(cells):
            vals = [cell_num(x) for x in cells]
            n = len(vals) // len(cur)
            if n * len(cur) != len(vals):
                refuse.append(f"Class {'/'.join(cur)} table: {len(vals)} columns for {len(cur)} classes")
                return [vals] * len(cur)
            return [vals[k * n:(k + 1) * n] for k in range(len(cur))]

        for r in b[1]:
            if re.match(r"Payment Date", r[0]) and len(r) > 1 and cur:
                for sp in split(r[1:]):
                    if None not in sp:
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {'/'.join(cur)} table prints other ABS speeds")
            # "Weighted Average Life (years) to Call (2)" in 2012-A.
            if cur and re.match(r"Weighted Average Life (?:\(years\) )?to Call", r[0], re.I):
                for c, v in zip(cur, split(r[1:])):
                    wal_call[c] = v
            if cur and re.match(r"Weighted Average Life (?:\(years\) )?to Maturity", r[0], re.I):
                for c, v in zip(cur, split(r[1:])):
                    wal_mat[c] = v
        if cur and cur[-1] in wal_mat:
            # The class's table ends with its WAL rows; later tables (the YSOC schedule, the
            # glossary's index) are not decrement tables.
            cur = None
    # 2018-A and earlier print one "Class A-2 Notes" table for the pro rata A-2-A and A-2-B: each
    # pro rata class gets that table's WALs (they pay down together, so their WALs are one).
    groups = {c["principal_group"] for c in f.get("classes", []) if "principal_group" in c}
    for w in (wal_call, wal_mat):
        for g in groups:
            if g in w:
                for c in f["classes"]:
                    if c.get("principal_group") == g:
                        w.setdefault(c["name"], w[g])
                del w[g]
    if speeds:
        put("abs", speeds, "decrement tables")
        if wal_call:
            put("wal_call", wal_call, "decrement tables")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
