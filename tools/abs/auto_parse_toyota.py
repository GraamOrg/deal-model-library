#!/usr/bin/env python3
"""Read a Toyota Auto Receivables Owner Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Toyota Auto Receivables 2026-D Owner Trust template:

* the cover's class table ("Initial Principal Amount | Interest Rate | Accrual Method | Final
  Scheduled Payment Date"), the summary's cutoff date ("purchase the receivables as of the close of
  business on <date>"), its reserve account ("approximately x% of the adjusted pool balance as of
  the cutoff date"), its overcollateralization target amount ("a target amount of x% of the
  adjusted pool balance as of the cutoff date") and its clean-up call;
* "Weighted Average Lives of the Notes": the ABS definition (relative to the original number of
  Receivables), the ABS Tables' assumptions (first scheduled payment month, the Payment Dates and
  the first one, the closing date, the Servicing Fee with its first-period 2/12, the trustees' and
  reviewer's monthly fees, the day counts, the assumed class sizes and the assumed rates), the
  Yield Supplement Overcollateralization Amount schedule (two column pairs, first row = Closing
  Date), the hypothetical pools (balance, APR, original and remaining number of payments) and one
  "Percent of Initial Note Principal Amount at Various ABS Percentages" table a class.

Older eras read by variants: a "Class A-2 Notes" or "Class A-2a Notes and Class A-2b Notes" WAL
table (2022-C and earlier) gives both pro rata classes its WALs; the servicing fee without a
first-period proviso (2020-B) or "for each month" (2013); 2016-A and earlier print the pools'
Remaining before Original column (read by header); 2015 and earlier name no trustee fee in the
assumptions (the Servicer pays the trustees: other_fees 0), state the OC target in the glossary,
and label WAL rows "Weighted Average Life (Years) (1)" / "(1) (2)" where (2) is the no-call note.

    python auto_parse_toyota.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed (`_unread` says why).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2a, A-2b, A-3, A-4, B.
CLS = r"([A-Z](?:-\d+[a-z]?)?)"


def cls_name(s: str) -> str:
    return re.sub(r"-", "", s).upper()


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def hy(s: str) -> str:
    return s.replace("‑", "-").replace("‐", "-")


def parse(html: str) -> dict:
    doc = Doc(html)
    blocks = [(k, hy(v) if k == "p" else [[hy(c) for c in r] for r in v]) for k, v in doc.blocks]
    T = hy(doc.text)
    # Page numbers ("81") on lines of their own can fall inside a sentence.
    T = re.sub(r"\n\d{1,3}\n", " ", T)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Toyota Auto Receivables (\d{4})-([A-Z0-9]+) Owner Trust", T)
        put("name", f"Toyota Auto Receivables {m.group(1)}-{m.group(2)} Owner Trust", "cover")
        put("deal_id", f"TAOT-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "toyota", "cover")

    # The ABS Tables' assumptions: from their introduction to the first decrement table.
    m = find(r"\((?:collectively, )?the \"ABS Tables\"\)", T)
    i = m.end() if m else -1
    j = T.find("Percent of Initial Note Principal", i) if i >= 0 else -1
    ex = T[i:j] if 0 <= i < j else ""

    with reading("cutoff"):
        m = (find(r"have an assumed cutoff date of the close of business on " + DATE, ex)
             or find(r"purchase the receivables as of the close of business on " + DATE, T))
        put("cutoff", to_date(m), "ABS Tables: assumed cutoff date / summary: cutoff date")

    with reading("closing"):
        m = find(r"the closing date is " + DATE, ex)
        put("closing", to_date(m), "assumption: closing date")

    with reading("first_dist"):
        m = find(r"payments on the Notes are made on each Payment Date \(and each Payment Date is assumed to be the "
                 r"(\d{1,2})(?:st|nd|rd|th) day of each applicable month\) commencing on " + DATE, ex)
        put("pay_day", int(m.group(1)), "assumption: Payment Dates")
        put("first_dist", f"{int(m.group(4)):04d}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(3)):02d}",
            "assumption: Payment Dates commencing")

    with reading("first_payment_month"):
        m = find(r"each scheduled monthly payment on the Receivables is made on the last day of each month "
                 r"commencing in " + MON + r"\s+(\d{4})", ex)
        first_pay = month_key(m.group(1), m.group(2))

    with reading("cleanup_pct"):
        m = (find(r"option to purchase all of the Receivables and cause a redemption of the Notes when the aggregate "
                  r"Principal Balance of the Receivables is equal to " + PCT + r" or less of the aggregate Principal "
                  r"Balance of the Receivables as of the Cutoff Date", ex)
             or find(r"has declined to " + PCT + r" or less of the aggregate principal balance of the receivables "
                     r"as of the cutoff date", T))
        put("cleanup_pct", float(m.group(1)), "assumption / summary: clean-up call")

    with reading("servicing_pct"):
        m = find(r"the Servicing Fee for each (?:Payment Date|month) is equal to a rate of 1/12 of " + PCT +
                 r" times the aggregate Principal Balance of the Receivables as of the first day of the related "
                 r"Collection Period(?:; provided that, in the case of the first Payment Date, the Servicing Fee is "
                 r"equal to a rate of (\d+)/12 of " + PCT + r")?", ex)
        if m.group(2):
            if float(m.group(3)) != float(m.group(1)):
                raise ValueError("first-period servicing rate differs from the rate")
            put("first_period_servicing_days", int(m.group(2)) * 30,
                f"assumption: first Payment Date Servicing Fee {m.group(2)}/12 (= {int(m.group(2)) * 30}/360)")
        put("servicing_pct", float(m.group(1)), "assumption: Servicing Fee (1/12 every Payment Date unless a first-period proviso)")

    with reading("other_fees"):
        m = find(r"the aggregate amount of fees, expenses and indemnification amounts payable to the Indenture Trustee, "
                 r"the Owner Trustee and the Asset Representations Reviewer on each Payment Date is equal to " + MONEY, ex)
        if m:
            put("other_fees", num(m.group(1)),
                "assumption: trustees' and reviewer's fees a Payment Date (the first Payment Date's double amount is not modelled)")
        else:
            # 2015 and earlier: the assumptions name the servicing fee alone, and the trustees are
            # paid by the servicer ("The fees and expenses of the Owner Trustee will be paid by the
            # Servicer").
            rest = re.sub(r"the servicing fee for each (?:Payment Date|month)[^;]*;(?: provided that[^;]*;)?", "", ex, flags=re.I)
            if re.search(r"\bfees?\b|\bexpenses?\b", rest, re.I):
                raise ValueError("assumptions name a fee other than the servicing fee")
            if not (find(r"The fees and expenses of the Owner Trustee will be paid by the Servicer", T)
                    and find(r"The fees and expenses of the Indenture Trustee will be paid by the Servicer", T)):
                raise ValueError("trustee fees not stated as paid by the servicer")
            put("other_fees", 0, "assumptions name only the servicing fee; trustee fees paid by the Servicer")

    with reading("abs_from_origination"):
        m = find(r"\(\"ABS\"\), represents an assumed rate of prepayment each month relative to the original number of Receivables", T)
        if not m:
            raise ValueError("ABS definition not found")
        put("abs_from_origination", True, "ABS definition: relative to the original number of Receivables")

    with reading("classes"):
        rates: dict[str, float] = {}
        m = find(r"interest accrues on (the Class .*?);", ex)
        for mm in re.finditer(r"Class " + CLS + r" Notes at " + PCT, m.group(1)):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))
        days: dict[str, str] = {}
        m = find(r"interest on (the Class [^;]{0,200}?) will be calculated on the basis of the actual number of days", ex)
        if m:
            for c in re.findall(r"Class " + CLS + r" Notes", m.group(1)):
                days[cls_name(c)] = "Actual/360"
        if not find(r"interest on the other classes of Notes will be calculated on the basis of a 360-day year of twelve 30-day months", ex):
            raise ValueError("day count sentence not found")
        # Class sizes: the cover table, then the ABS Tables' assumed sizes.
        bal: dict[str, float] = {}
        for k, rows in blocks:
            if k != "t" or not rows or not any("Initial Principal Amount" in c for c in rows[0]):
                continue
            for r in rows[1:]:
                mm = re.match(r"Class " + CLS + r" Notes", r[0])
                v = cell_num(r[1]) if len(r) > 1 else None
                if mm and v is not None:
                    bal.setdefault(cls_name(mm.group(1)), v)
            break
        for mm in re.finditer(r"(?:to|of) the Class " + CLS + r" Notes (?:in the amount of|will be) " + MONEY, ex):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
            f["_found"]["classes_note"] = "ABS Tables assume class sizes (the A-2 split) that differ from the cover"
        order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
        classes = []
        for c in sorted(rates, key=order):
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days.get(c, "30/360")}
            if c.startswith("A"):
                e["interest_group"] = "A"  # Class A interest pro rata
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        if any("principal_group" in c for c in classes) and not (
                find(r"to the class A-2a notes and the class A-2b notes, pro rata", T)
                or find(r"the Class A-2a Notes and the Class A-2b Notes, collectively, are the \"Class A-2 Notes,\" and "
                        r"constitute a single class having equal rights to payments of principal, which will be made "
                        r"on a pro rata basis", T)):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        put("classes", classes, "assumed sizes (cover table otherwise); assumed rates; day counts")

    with reading("reserve_pct_cutoff"):
        m = find(r"deposited (?:at least )?" + MONEY + r" into the reserve account, which is approximately " + PCT +
                 r" of the adjusted pool balance as of the cutoff date", T)
        put("reserve_pct_cutoff", float(m.group(2)), "summary: reserve account initial deposit (of the adjusted pool)")

    with reading("oc_target_pct"):
        m = (find(r"to a target amount of " + PCT + r" of the adjusted pool balance as of the cutoff date", T)
             or find(r"The \"Overcollateralization Target Amount\" with respect to any Payment Date is equal to "
                     r"(?:approximately )?" + PCT + r" of the Adjusted Pool Balance as of the Cutoff Date", T))
        put("oc_target_pct", float(m.group(1)), "summary: overcollateralization target amount")
        put("oc_base", "initial", "summary: overcollateralization target (adjusted pool balance as of the cutoff date)")

    with reading("ysoc"):
        pairs = []
        for k, rows in blocks:
            if k != "t" or not rows or len(rows[0]) < 2:
                continue
            if not (re.match(r"Payment Date", rows[0][0]) and "Yield Supplement Overcollateralization Amount" in rows[0][1]):
                continue
            for r in rows[1:]:
                for a in range(0, len(r) - 1, 2):
                    v = cell_num(r[a + 1])
                    if v is None:
                        continue
                    if re.match(r"Closing Date", r[a]):
                        pairs.append([f["closing"][:7], v, 0])
                        continue
                    mm = re.match(MON + r"\s+(\d{4})", r[a])
                    if mm:
                        pairs.append([month_key(mm.group(1), mm.group(2)), v, 1])
        if not pairs:
            raise ValueError("no Yield Supplement Overcollateralization Amount schedule")
        pairs.sort(key=lambda p: (p[2], p[0]))
        if pairs[0][2] != 0:
            raise ValueError("schedule has no Closing Date row")
        put("ysoc", [[p[0], p[1]] for p in pairs], "Yield Supplement Overcollateralization Amount schedule (first row: Closing Date)")

    with reading("replines"):
        lines = []
        total = None
        for k, rows in blocks:
            if k != "t" or lines:
                continue
            head = " ".join(rows[0])
            if not ("Pool" in head and "Aggregate Principal Balance" in head and "Remaining Number" in head):
                continue
            # Columns by their headers: 2016-A and earlier print Remaining before Original.
            col = {}
            for n, h in enumerate(rows[0]):
                for key, rx in (("bal", r"Aggregate Principal Balance"), ("apr", r"APR"),
                                ("orig", r"Original Number"), ("rem", r"Remaining Number")):
                    if re.search(rx, h):
                        col[key] = n
            if len(col) != 4:
                raise ValueError(f"hypothetical pool header unread: {head}")
            for r in rows[1:]:
                if len(r) == 1 and cell_num(r[0]) is not None:
                    total = cell_num(r[0])
                    continue
                if len(r) < 5 or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, orig, rem = (cell_num(r[col[k]]) for k in ("bal", "apr", "orig", "rem"))
                if None in (balv, apr, orig, rem):
                    raise ValueError(f"hypothetical pool {r[0]} unreadable")
                lines.append([balv, apr, first_pay, int(orig), int(rem)])
        if not lines:
            raise ValueError("no hypothetical pool table")
        if total is not None and abs(total - sum(x[0] for x in lines)) > 0.005:
            refuse.append("hypothetical pools do not add to their printed total")
        put("replines", lines, "hypothetical pools (first scheduled payment month from the assumptions)")

    with reading("wal"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        # 2015-A and earlier: "Weighted Average Life (Years) (1)" and "... (1) (2)", where (2) is
        # "This calculation assumes that the Servicer does not exercise its clean-up call option".
        m = find(r"\((\d)\) ; This calculation assumes that the Servicer does not exercise its clean-up call", T)
        nocall = m.group(1) if m else None
        for k, rows in blocks:
            if k != "t":
                continue
            for r in rows:
                # The table's class: "Class A-1 Notes", or "Class A-2a Notes and Class A-2b Notes"
                # (2015-C: the two pro rata classes in one table).
                mm = re.fullmatch(r"Class " + CLS + r" Notes(?: and Class " + CLS + r" Notes)?", r[0])
                if mm and len(r) == 1:
                    cur = [cls_name(x) for x in mm.groups() if x]
                    continue
                if cur and re.match(r"Payment Date", r[0]) and len(r) > 1:
                    sp = [cell_num(x) for x in r[1:]]
                    if None not in sp:
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {cur[0]} table prints other ABS speeds")
                row = [cell_num(x) for x in r[1:]]
                if cur and re.match(r"Weighted Average Life to Call", r[0], re.I):
                    for c in cur:
                        wal_call[c] = row
                if cur and re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    for c in cur:
                        wal_mat[c] = row
                mm = re.fullmatch(r"Weighted Average Life \(Years\)((?:[\s,]*\(\d\))*)", r[0])
                if cur and mm and nocall:
                    marks = re.findall(r"\d", mm.group(1))
                    for c in cur:
                        (wal_mat if nocall in marks else wal_call)[c] = row
            if cur and cur[0] in wal_mat:
                cur = None
        # A "Class A-2 Notes" table (2022-C and earlier) prints the A-2a and A-2b notes together:
        # they are the "class A-2 notes" collectively and are paid principal pro rata, so each has
        # the table's weighted average lives.
        for c in list(f.get("classes", [])):
            g = c.get("principal_group")
            if g and c["name"] not in wal_call and g in wal_call:
                wal_call[c["name"]] = wal_call[g]
                if g in wal_mat:
                    wal_mat[c["name"]] = wal_mat[g]
                f["_found"]["wal_note"] = f"Class {g} table applied to each of its pro rata classes"
        names = {c["name"] for c in f.get("classes", [])}
        for d in (wal_call, wal_mat):
            for g in [k for k in d if k not in names and any(n.startswith(k) and n != k for n in names)]:
                del d[g]
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
