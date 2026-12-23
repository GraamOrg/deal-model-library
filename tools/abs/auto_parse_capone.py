#!/usr/bin/env python3
"""Read a Capital One Prime Auto Receivables Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Capital One Prime Auto Receivables Trust 2026-1 template (the shelf prints one
template from 2019-1 on):

* the cover's class table ("Initial Note Balance | Offered Amount | Interest Rate | ..."), the
  cut-off date ("collections on the receivables after <date>, which we refer to as the "cut-off
  date"") and the clean-up call ("the net pool balance has declined to 10% or less of the net pool
  balance as of the cut-off date");
* "Maturity and Prepayment Considerations": the ABS definition, the ABS Tables' assumptions (the
  hypothetical pools, the receivables' first payment month, the assumed note rates, the Class A-2
  split, the payment dates, the closing date, the servicing fee with its first-period one-sixth,
  the trustees' and reviewer's fees in dollars a payment date, the day counts) and one "Percent of
  the Initial Note Balance at Various ABS Percentages" table a class;
* the yield supplement overcollateralization amount schedule (Closing Date row first);
* the glossary's "Target Overcollateralization Amount" (x% of the adjusted / net pool balance as
  of the cut-off date) and "Specified Reserve Account Balance" (x% of the adjusted / net pool
  balance as of the cut-off date).

    python auto_parse_capone.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed.

The builder measures the reserve on the cut-off pool and, on a YSOC deal, an "initial" OC target on
the Adjusted Pool Balance as of the cut-off (the pool less the Closing Date YSOC). A share printed on
the other base is re-based arithmetically (pct x adjusted / pool, or pct x pool / adjusted).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2, A-2a, A-2-A, A-2-B, B, C, D (hyphens may be non-breaking).
CLS = r"([A-D](?:[-‑]\d+(?:[-‑]?[A-Ba-b](?![a-z]))?)?)"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s.upper())


def cell_num(s: str):
    s = re.sub(r"(?<=[\d,])\s+(?=[\d,])", "", s)
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def prev_month(key: str) -> str:
    y, m = map(int, key.split("-"))
    y, m = divmod(y * 12 + m - 2, 12)
    return f"{y:04d}-{m + 1:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    m = find(r"Capital One Prime Auto Receivables Trust (\d{4})-(\d+)", T)
    if not m:
        return f
    put("name", f"Capital One Prime Auto Receivables Trust {m.group(1)}-{m.group(2)}", "cover")
    put("deal_id", f"COPAR-{m.group(1)}-{m.group(2)}", "cover")
    put("shelf", "capone", "cover")

    with reading("cutoff"):
        m = find(r"collections on the receivables after " + DATE + r",?\s*which we refer to as the \"\s*cut-?off date", T)
        put("cutoff", to_date(m), "summary: issuing entity property, cut-off date")

    with reading("cleanup_pct"):
        m = find(r"the net pool balance has declined to " + PCT +
                 r" or less of the net pool balance as of the cut-?off date", T)
        put("cleanup_pct", float(m.group(1)), "summary: optional redemption (clean-up call)")

    # The ABS Tables' assumptions: from their introduction to the first decrement table.
    i = T.find("(the \" ABS Tables \")")
    if i < 0:
        m = find(r"\(the \"\s*ABS Tables\s*\"\)", T)
        i = m.start() if m else -1
    j = T.find("Percent of the Initial Note Balance at Various ABS Percentages", i) if i >= 0 else -1
    ex = T[i:j if j > i else i + 40000] if i >= 0 else ""
    if not ex:
        refuse.append("no ABS Tables assumptions found")

    with reading("abs_from_origination"):
        if find(r"\"\s*ABS,?\s*\"\s*assumes a rate of prepayment each month which is related to the original number of receivables", T):
            put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("first_dist"):
        m = find(r"payments on the notes are paid in cash on each payment date commencing " + DATE +
                 r",?\s*and on the (\d{1,2})\s?(?:st|nd|rd|th) calendar day of each subsequent month", ex)
        put("first_dist", to_date(m), "assumption: payment dates")
        put("pay_day", int(m.group(4)), "assumption: payment dates")

    with reading("closing"):
        m = find(r"the notes are purchased on the closing date of " + DATE, ex)
        put("closing", to_date(m), "assumption: closing date")

    first_pay = None
    with reading("receivables first payment month"):
        m = find(r"each scheduled payment on the receivables is made on the last day of each month commencing in "
                 + MON + r",?\s+(\d{4})", ex)
        first_pay = month_key(m.group(1), m.group(2))

    rates: dict[str, float] = {}
    with reading("assumed note rates"):
        m = find(r"interest accrues on the notes at the following per annum interest rates:([^\n]*)", ex)
        for mm in re.finditer(r"Class " + CLS + r" notes,\s*" + PCT, m.group(1), re.I):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))

    with reading("servicing_pct"):
        m = find(r"the servicing fee will be an amount equal to the product of \(1\) " + PCT +
                 r"(?: per annum)?,\s*\(2\) one-twelfth(?:\s*\(or, in the case of the first payment date, one[- ]?(sixth|twelfth)\))?", ex)
        put("servicing_pct", float(m.group(1)), "assumption: servicing fee")
        if m.group(2) == "sixth":
            put("first_period_servicing_days", 60, "assumption: servicing fee one-sixth on the first payment date")

    with reading("other_fees"):
        # "the indenture trustee fee, asset representations reviewer fee and owner trustee fee, in
        # the aggregate, equal $1,500 monthly" / "on each payment date, ..., equal $1,125"; the row
        # may break inside the bullet (2021-1: "... indenture trustee" | "fee, ...").
        m = find(r"indenture trustee[\s|;]*(?:\d+\s+Table of Contents[\s|;]*)?fee, asset representations reviewer fee and owner trustee fee, in the aggregate, equal "
                 + MONEY + r"(?: monthly)?; and all other fees and expenses equal zero", ex)
        put("other_fees", num(m.group(1)), "assumption: indenture trustee, asset representations reviewer and owner trustee fees a payment date")

    # Day counts (the assumptions; the summary says the same).
    days: dict[str, str] = {}
    with reading("day counts"):
        m = find(r"(the Class [^;]{0,200}?) will be paid interest on the basis of the actual number of days", ex)
        for c in re.findall(r"Class " + CLS + r" notes", m.group(1), re.I):
            days[cls_name(c)] = "Actual/360"

    # Class balances: the cover's class table, then the assumptions' Class A-2 split.
    bal: dict[str, float] = {}
    for b in doc.blocks:
        if b[0] != "t":
            continue
        rows = b[1]
        if not any(re.match(r"Initial Note Balance", c) for c in rows[0]):
            continue
        for r in rows[1:]:
            mm = re.fullmatch(r"Class\s+" + CLS + r"\s+Notes\s*(?:\(\d\))?", r[0].strip(), re.I)
            v = cell_num(r[1]) if len(r) > 1 else None
            if mm and v is not None:
                bal.setdefault(cls_name(mm.group(1)), v)
        if bal:
            break
    split = False
    for mm in re.finditer(r"allocated to the Class " + CLS + r" Notes in the amount of " + MONEY +
                          r" and to the Class " + CLS + r" Notes in the amount of " + MONEY, ex, re.I):
        bal[cls_name(mm.group(1))] = num(mm.group(2))
        bal[cls_name(mm.group(3))] = num(mm.group(4))
        split = True
        f["_found"]["classes_note"] = "ABS Tables allocate the Class A-2 notes other than the cover"
    # 2020-1, 2021-1: minimum / maximum / base case tables for the Class A-2 and A-3 notes ("in the
    # case of the Class A-2 notes, a minimum initial note balance of $X, a maximum ... and a base
    # case initial note balance of $Z"); the tables of the other classes use the base case. Read the
    # base case size (and its tables below).
    base_case = False
    for mm in re.finditer(r"in the case of the (?:Class )?" + CLS + r" notes, a minimum initial note balance of " + MONEY +
                          r", a maximum initial note balance of " + MONEY + r" and a base case initial note balance of "
                          + MONEY, ex, re.I):
        bal[cls_name(mm.group(1))] = num(mm.group(4))
        base_case = True
        f["_found"]["classes_note"] = "ABS Tables: base case initial note balances"
    order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
    classes = []
    for c in sorted(rates, key=order):
        if c not in bal:
            refuse.append(f"Class {c} has an assumed rate but no balance")
            continue
        e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days.get(c, "30/360")}
        if c.startswith("A"):
            e["interest_group"] = "A"  # "Interest payments on all Class A notes will have the same priority"
        g = re.fullmatch(r"(A\d+)[A-Z]", c)
        if g:
            e["principal_group"] = g.group(1)
        classes.append(e)
    if classes:
        # 2022-2 on: "to the Class A-2-A noteholders and Class A-2-B noteholders, pro rata". 2023-1
        # issues one Class A-2; its tables assume "the Class A-2 notes consist of Class A-2a notes
        # and Class A-2b notes", paid as the one Class A-2 ("second, to the Class A-2 noteholders").
        if any("principal_group" in c for c in classes) and not (
                find(r"to the Class A-2-?a noteholders and(?: the)? Class A-2-?b noteholders, pro rata", T)
                or (find(r"the Class A-2 notes consist of Class A-2-?a notes and Class A-2-?b notes", ex)
                    and find(r"to the Class A-2 noteholders, until the Class A-2 notes are paid in full", T))):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        put("classes", classes, "cover class table / assumed Class A-2 split; assumed rates; day counts")

    # Yield supplement overcollateralization amount schedule (runs over several tables).
    ysoc: list = []
    for b in doc.blocks:
        if b[0] != "t":
            continue
        rows = b[1]
        if not (rows and len(rows[0]) >= 2 and re.match(r"Payment Date", rows[0][0])
                and re.search(r"Yield Supplement Overcollateralization Amount", rows[0][1], re.I)):
            continue
        for r in rows[1:]:
            if len(r) < 2:
                continue
            v = cell_num(r[1])
            if v is None:
                continue
            if re.match(r"Closing Date", r[0]):
                # Keyed to the month before the first payment date (the closing may fall in it).
                if not f.get("first_dist"):
                    refuse.append("YSOC Closing Date row with no first payment date")
                    continue
                ysoc.append([prev_month(f["first_dist"][:7]), v])
                continue
            mm = re.match(MON + r"\s+\d{1,2},?\s+(\d{4})", r[0])
            if mm:
                ysoc.append([month_key(mm.group(1), mm.group(2)), v])
    if ysoc:
        months = [k for k, _ in ysoc]
        if len(set(months)) != len(months) or months != sorted(months):
            refuse.append("YSOC schedule months repeat or are out of order")
        put("ysoc", ysoc, "yield supplement overcollateralization amount schedule (first row: Closing Date)")
        m = find(r"As of the closing date, the yield supplement overcollateralization amount will equal " + MONEY, T)
        if m and abs(num(m.group(1)) - ysoc[0][1]) > 0.005:
            refuse.append("YSOC Closing Date row differs from the summary's closing date amount")
    elif find(r"yield supplement overcollateralization amount will equal", T):
        refuse.append("a yield supplement overcollateralization amount whose schedule this parser could not read")

    # Hypothetical pools.
    lines: list = []
    with reading("replines"):
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            head = " ".join(b[1][0])
            if not (re.match(r"Pool\b", head) and "Remaining Term" in head and "Gross Contract Rate" in head):
                continue
            for r in b[1][1:]:
                if not re.fullmatch(r"\d+", r[0]):
                    continue
                if len(r) < 6:
                    refuse.append(f"hypothetical pool {r[0]} unreadable")
                    continue
                balv, apr = cell_num(r[1]), cell_num(r[2])
                cd = find(DATE, r[3])
                orig, rem = cell_num(r[4]), cell_num(r[5])
                if None in (balv, apr, orig, rem) or not cd:
                    refuse.append(f"hypothetical pool {r[0]} unreadable")
                    continue
                if f.get("cutoff") and to_date(cd) != f["cutoff"]:
                    refuse.append(f"hypothetical pool {r[0]}: assumed cut-off date differs from the cut-off date")
                if balv == 0:
                    continue
                lines.append([balv, apr, first_pay, int(orig), int(rem)])
            tot = next((cell_num(r[1]) for r in b[1] if re.match(r"Total", r[0]) and len(r) > 1), None)
            if tot is not None and abs(tot - sum(x[0] for x in lines)) > 0.005:
                refuse.append("hypothetical pools do not add to their printed total")
        if lines and first_pay is None:
            raise ValueError("no first payment month for the receivables")
        if lines:
            put("replines", lines, "ABS Tables assumptions: hypothetical pools; first payment month from the scheduled payment bullet")
    pool = sum(x[0] for x in lines)
    adj = pool - ysoc[0][1] if ysoc else pool

    with reading("oc_target_pct"):
        m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*means, for any payment date, " + PCT +
                 r" of (?:the )?(adjusted|net) pool balance as of the cut-?off date\.", T)
        pct, base = float(m.group(1)), m.group(2).lower()
        if base == "net" and ysoc:
            # The builder's "initial" base on a YSOC deal is the adjusted pool at cut-off.
            put("oc_target_pct", round(pct * pool / adj, 10),
                f"glossary: Target Overcollateralization Amount {pct}% of the net pool balance as of the cut-off date (re-based on the adjusted pool)")
        else:
            put("oc_target_pct", pct, f"glossary: Target Overcollateralization Amount {pct}% of the {base} pool balance as of the cut-off date")
        put("oc_base", "initial", "glossary: Target Overcollateralization Amount (as of the cut-off date)")

    with reading("reserve_pct_cutoff"):
        m = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means, for any payment date while the notes are outstanding, "
                 r"(?:not less than )?" + PCT + r" of (?:the )?(adjusted|net) pool balance as of the cut-?off date", T)
        pct, base = float(m.group(1)), m.group(2).lower()
        if base == "adjusted" and ysoc:
            if not pool:
                raise ValueError("reserve on the adjusted pool with no hypothetical pools")
            put("reserve_pct_cutoff", round(pct * adj / pool, 10),
                f"glossary: Specified Reserve Account Balance {pct}% of the adjusted pool balance as of the cut-off date (re-based on the pool)")
        else:
            put("reserve_pct_cutoff", pct, f"glossary: Specified Reserve Account Balance {pct}% of the {base} pool balance as of the cut-off date")

    # Decrement tables: after a "Percent of the Initial Note Balance at Various ABS Percentages"
    # heading, a "Class X Notes" caption, then one table (or a page-break continuation) ending in
    # the WAL rows.
    # Captions: "Class A-1 Notes", "Class A-2 Notes (1)" (2020-1), "Class A-2" (2019-1); under a
    # min/max/base case class a sub-caption "(Minimum Initial Note Balance)": only the base case
    # table is the deal the tables of the other classes assume.
    wal_call, wal_mat, speeds, cur, in_abs, skip = {}, {}, None, None, False, False
    for b in doc.blocks:
        if b[0] == "p":
            if re.search(r"Percent of the Initial Note Balance at Various ABS Percentages", b[1], re.I):
                in_abs, skip = True, False
                continue
            mm = re.fullmatch(r"(Class " + CLS + r"(?: Notes)?(?:,? and (?:the )?Class " + CLS + r")?)(?: Notes)?(?:\s*\(\d\))?",
                              b[1].strip(), re.I)
            if in_abs and mm:
                cur = [cls_name(x) for x in (mm.group(2), mm.group(3)) if x]
            mm = re.fullmatch(r"\((Minimum|Maximum|Base Case) Initial Note Balance\)", b[1].strip(), re.I)
            if in_abs and mm:
                skip = mm.group(1).lower() != "base case"
                if not base_case:
                    refuse.append("min / max / base case tables with no base case size read")
            continue
        if not cur:
            continue
        if skip:
            if any(re.match(r"Weighted Average Life.*to maturity", r[0], re.I) for r in b[1]):
                cur, in_abs, skip = None, False, False
            continue
        for r in b[1]:
            if re.match(r"Payment Date", r[0]) and len(r) > 1:
                sp = [cell_num(x) for x in r[1:]]
                if None not in sp:
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        refuse.append(f"Class {'/'.join(cur)} table prints other ABS speeds")
            if re.match(r"Weighted Average Life.*to call", r[0], re.I):
                for c in cur:
                    wal_call[c] = [cell_num(x) for x in r[1:]]
            if re.match(r"Weighted Average Life.*to maturity", r[0], re.I):
                for c in cur:
                    wal_mat[c] = [cell_num(x) for x in r[1:]]
        if cur[-1] in wal_mat:
            cur, in_abs = None, False
    # One table for the pro rata A-2 classes: each pro rata class gets that table's WALs.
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
        for c in f.get("classes", []):
            if c["name"] not in wal_call:
                refuse.append(f"Class {c['name']} has no decrement table")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
