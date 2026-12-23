#!/usr/bin/env python3
"""Read a Volkswagen Auto Loan Enhanced Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Volkswagen Auto Loan Enhanced Trust 2025-2 template:

* "Weighted Average Life of the Notes": the ABS definition (on the original number of receivables),
  the ABS Tables' bullets ("the issuing entity holds 12 pools of receivables ..." with the pool
  table "Pool | Outstanding Principal Balance | Gross Contract Rate | Original Term | Remaining
  Term", the coupon rates the tables assume, "each scheduled payment on the receivables is made on
  the last day of each month commencing in <Month YYYY>", the assumed class sizes, the payment
  dates and the first one, "the notes are purchased on <date>", the day counts, the trustee fees
  (zero), the servicing fee with its first-period fraction, the cut-off date) and one "Percent of
  the Initial Outstanding Balance at Various ABS Percentages, Class X Notes" table a class, ending in
  "Weighted Average Life (Years) to Call / to Maturity" rows;
* the glossary's "Specified Reserve Account Balance" (dollars) and "Target Overcollateralization
  Amount" (x% of the Adjusted Pool Balance as of the cut-off date), the yield supplement
  overcollateralization schedule (Closing Date row first), the clean-up call ("declined to 10% or
  less of the net pool balance as of the cut-off date").

Older deals (2024-1 and earlier) state no target: the Principal Distribution Amount is the decline
in the Adjusted Pool Balance, so the overcollateralization stays at its initial dollar amount
(`oc_target_pct` 0, `oc_floor_amt` the initial overcollateralization).

    python auto_parse_vw.py <424b.htm> > facts.json
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2-A, A-2-B, A-3, A-4, B (hyphens may be non-breaking).
CLS = r"([A-Z](?:[-‑]\d+(?:[-‑][A-Z])?)?)"
# The first payment date's servicing fraction, as a day count over 360.
FRACTION = {"one-twelfth": 30, "one-sixth": 60, "one-fourth": 90, "one-quarter": 90, "one-third": 120}


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s.upper())


def cell_num(s: str):
    # 2024-1 prints "7 ,370,765.04" (a space inside the number).
    s = re.sub(r"(?<=\d)\s+(?=[,.\d])", "", s.replace("$", "").replace("%", "").strip()).replace(",", "")
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # Word page-number field codes ("Field: Page; Sequence: 75; Value: 1") are lines of their own,
    # sometimes inside a sentence that runs across the page.
    T = re.sub(r"\n(?:(?:S-\s*)?Field:[^\n]*\n)+", "\n", doc.text)
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-loan"], "family")
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Volkswagen Auto Loan Enhanced Trust,? (\d{4})-(\d+)", T)
        put("name", f"Volkswagen Auto Loan Enhanced Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"VALET-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "vw", "cover")

    # The ABS Tables' assumptions: from their introduction to the first decrement table.
    m = find(r"\(the \"\s*ABS Tables\s*\"\)", T)
    i = m.start() if m else -1
    j = T.find("Percent of the Initial", i) if i >= 0 else -1
    ex = T[i:j if j > i else i + 40000] if i >= 0 else ""

    with reading("abs_from_origination"):
        m = find(r"assumes a rate of prepayment each month which is related to the original number of receivables", T)
        if m:
            put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("cutoff"):
        m = find(r"the cut-?off date is (?:the close of business on )?" + DATE, ex)
        how = "assumption: cut-off date"
        if not m:
            # 2013-2014: the summary's "collections on the receivables after September 27, 2014, which
            # we refer to as the "cut-off date"".
            m = find(r"collections on the receivables after " + DATE + r",? which we refer to as the \"\s*cut-?off date", T)
            how = "summary: cut-off date"
        put("cutoff", to_date(m), how)
    with reading("closing"):
        m = find(r"the notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "assumption: notes purchased on")
    with reading("first_dist"):
        m = find(r"payments on the notes are paid in cash on each payment date commencing " + DATE +
                 r",?\s*and on the (\d{1,2})\s*(?:st|nd|rd|th) calendar day of each subsequent month", ex)
        if m:
            put("first_dist", to_date(m), "assumption: payment dates")
            put("pay_day", int(m.group(4)), "assumption: payment dates")
        else:
            # 2013-2014: "paid in cash on the 20 th calendar day of each month whether or not that day
            # is a business day commencing on November 20, 2014".
            m = find(r"payments on the notes are paid in cash on the (\d{1,2})\s*(?:st|nd|rd|th) calendar day of each month"
                     r"[^;]{0,80}?commencing on " + DATE, ex)
            put("first_dist", dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))).isoformat(),
                "assumption: payment dates")
            put("pay_day", int(m.group(1)), "assumption: payment dates")

    with reading("servicing_pct"):
        # 2018-2 on: "the product of (1) 1.00%, (2) one-twelfth (or, in the case of the first payment
        # date, one-sixth) and (3) ..."; 2023-1 "(2) one-twelfth and (3)" (no first-period fraction);
        # 2018-1 "1.00% per annum and the servicing fee for the first payment date will be ... the
        # product of (1) 1.00%, (2) one-sixth and (3) ..."; 2013-2014 "1.00% per annum." alone.
        m = find(r"the servicing fee will be an amount equal to the product of \(1\) " + PCT +
                 r",\s*\(2\) one-twelfth(?: \(or, in the case of the first payment date, ([a-z-]+)\))?", ex)
        if m:
            put("servicing_pct", float(m.group(1)), "assumption: servicing fee")
            first = m.group(2)
        else:
            m = find(r"the servicing fee will be " + PCT + r" per annum(?: and the servicing fee for the first payment "
                     r"date will be an amount equal to the product of \(1\) [\d.]+\s*%,\s*\(2\) ([a-z-]+) and)?", ex)
            put("servicing_pct", float(m.group(1)), "assumption: servicing fee")
            first = m.group(2)
        if first:
            put("first_period_servicing_days", FRACTION[first.lower()],
                f"assumption: servicing fee, {first} on the first payment date")
    with reading("other_fees"):
        m = find(r"the owner trustee fees, indenture trustee fees and asset representations reviewer fees are zero", ex) \
            or find(r"the owner trustee fees(?:,| and) (?:the )?indenture trustee fees[^;]{0,60}? are zero", ex)
        if m:
            put("other_fees", 0, "assumption: trustee fees are zero")
        elif not re.search(r"\b(?:fees?|expenses?)\b", re.sub(r"servicing fee", "", ex, flags=re.I), re.I):
            # 2013-2014: the bullets name the servicing fee alone ("the servicing fee will be 1.00% per annum").
            put("other_fees", 0, "assumptions name only the servicing fee")
        else:
            raise ValueError("assumptions name a fee other than the servicing fee")

    # Rates the tables assume: "Class A-1 notes, 4.310%; Class A-2-A notes, 4.28%; ... and Class A-4
    # notes, 4.33%" (2013-2014 drop the comma before the last).
    rates: dict[str, float] = {}
    with reading("rates"):
        m = find(r"interest accrues on the notes at the following coupon rates:([^\n]*)", ex)
        for mm in re.finditer(r"Class " + CLS + r" notes,?\s*" + PCT, m.group(1), re.I):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))

    # Day counts: "the Class A-1 notes and the Class A-2-B notes will be paid interest on the basis
    # of the actual number of days elapsed ... and a 360-day year".
    days: dict[str, str] = {}
    with reading("day counts"):
        m = find(r"((?:the )?Class [^;\n]{0,200}?) will be paid interest on the basis of the actual number of days", ex)
        if m:
            for c in re.findall(r"Class " + CLS + r" notes", m.group(1), re.I):
                days[cls_name(c)] = "Actual/360"

    # Class sizes: the cover's table, replaced by the sizes the assumptions state.
    bal: dict[str, float] = {}
    with reading("class sizes"):
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            if not (rows and any(re.match(r"Principal Amount", c) for c in rows[0])
                    and any(re.match(r"Interest Rate", c) for c in rows[0])):
                continue
            for r in rows[1:]:
                mm = re.fullmatch(r"Class " + CLS + r" Notes(?:\s*\(\d\))?", r[0].strip(), re.I)
                v = cell_num(r[1]) if len(r) > 1 else None
                if mm and v is not None:
                    bal.setdefault(cls_name(mm.group(1)), v)
            if bal:
                break
        how = "cover class table"
        # "... allocated to the Class A-2-A notes in the amount of $X and to the Class A-2-B notes in
        # the amount of $Y"; "the initial principal amount of the Class A-1 notes will be $X, of the
        # Class A-3 notes will be $Y and of the Class A-4 notes will be $Z".
        for mm in re.finditer(r"(?:to|of) the Class " + CLS + r" notes (?:in the amount of |will be )" + MONEY, ex, re.I):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
            how = "cover class table; sizes the ABS Tables assume"

    with reading("classes"):
        order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
        classes = []
        for c in sorted(rates, key=order):
            if c not in bal:
                refuse.append(f"Class {c}: no principal amount read")
                continue
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days.get(c, "30/360")}
            if c.startswith("A"):
                e["interest_group"] = "A"  # Class A interest pro rata, same priority
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        if any("principal_group" in c for c in classes) and not find(
                r"pro rata (?:among|to) the Class A-2-A\s+(?:notes|noteholders) and (?:the )?Class A-2-B", T):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        if classes:
            put("classes", classes, how + "; assumed coupon rates; day counts")

    # Hypothetical pools: all pools' first scheduled payment is the month the bullets name.
    lines: list = []
    with reading("replines"):
        m = find(r"each scheduled payment on the receivables is made on the last day of each month commencing in "
                 + MON + r",?\s+(\d{4})", ex)
        first = month_key(m.group(1), m.group(2))
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            head = " ".join(b[1][0])
            # "Gross Contract Rate" (2018 on) or "Gross APR" (2013-2014).
            if not (re.match(r"Pool", head) and re.search(r"Contract Rate|\bAPR\b", head) and "Remaining Term" in head):
                continue
            hdr = b[1][0]
            ci = lambda rx: next(k for k, c in enumerate(hdr) if re.search(rx, c, re.I))
            kb, kr = ci(r"Principal Balance"), ci(r"Contract Rate|\bAPR\b")
            ko, km = ci(r"Original Term"), ci(r"Remaining Term")
            for r in b[1][1:]:
                if len(r) < len(hdr) or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, orig, rem = (cell_num(r[k]) for k in (kb, kr, ko, km))
                if None in (balv, apr, orig, rem):
                    refuse.append(f"hypothetical pool {r[0]} unreadable")
                    continue
                if balv == 0:
                    continue
                lines.append([balv, apr, first, int(orig), int(rem)])
            tot = next((cell_num(r[1]) for r in b[1] if r[0].startswith("Total") and len(r) > 1), None)
            if tot is not None and abs(tot - sum(x[0] for x in lines)) > 0.02:
                refuse.append("hypothetical pools do not add to their printed total")
        if lines:
            put("replines", lines, "ABS Tables: hypothetical pools; first payment month from the payment bullet")

    with reading("cleanup_pct"):
        m = find(r"(?:has )?declined to " + PCT + r" or less of the (?:net )?pool balance (?:of the receivables )?as of the cut-?off date", T)
        put("cleanup_pct", float(m.group(1)), "optional redemption (clean-up call)")

    # Yield supplement overcollateralization schedule (runs over several tables).
    # 2018-1 and 2020-1 print two columns, "Payment Date ; Required Rate of 5.60% ; Required Rate of
    # 5.10%" under a "Yield Supplement Overcollateralization Amount" title row: the second column is in
    # force after the Class A-2-B notes are paid in full (`ysoc_after_paid`).
    ysoc: list = []
    ysoc2: list = []
    with reading("ysoc"):
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            two = (len(rows) > 1 and re.fullmatch(r"Yield Supplement Overcollateralization Amount", rows[0][0], re.I)
                   and re.match(r"Payment Date", rows[1][0]) and len(rows[1]) == 3
                   and all(re.match(r"Required Rate of", c) for c in rows[1][1:]))
            if two:
                rows = rows[1:]
            elif not (rows and len(rows[0]) >= 2 and re.match(r"Payment Date", rows[0][0])
                      and re.search(r"Yield Supplement Overcollateralization Amount|Required Rate of", rows[0][1], re.I)):
                continue
            two = two or (len(rows[0]) == 3 and all(re.match(r"Required Rate of", c) for c in rows[0][1:]))
            for r in rows[1:]:
                if len(r) < 2 or (v := cell_num(r[1])) is None:
                    continue
                if two and (len(r) < 3 or cell_num(r[2]) is None):
                    refuse.append(f"YSOC row {r[0]}: second Required Rate column unreadable")
                    continue
                v2 = cell_num(r[2]) if two else None
                # The Closing Date row keys the month before the first payment date: 2023-1 closes
                # June 13 and pays June 20, 2023 (the closing month is the first payment's month).
                key = None
                if re.match(r"Closing Date", r[0]) and f.get("first_dist"):
                    y, mo = int(f["first_dist"][:4]), int(f["first_dist"][5:7])
                    y, mo = (y, mo - 1) if mo > 1 else (y - 1, 12)
                    key = f"{y:04d}-{mo:02d}"
                elif mm := re.match(MON + r",?\s+(\d{4})", r[0]):
                    key = month_key(mm.group(1), mm.group(2))
                if key:
                    ysoc.append([key, v])
                    if v2 is not None:
                        ysoc2.append([key, v2])
        if ysoc:
            put("ysoc", ysoc, "yield supplement overcollateralization amount schedule (first row: Closing Date)")
        elif find(r"yield supplement overcollateralization amount", T):
            refuse.append("a yield supplement overcollateralization amount whose schedule this parser could not read")
        if ysoc2:
            # "Required Rate" means (i) ... on or prior to the payment date on which the outstanding
            # principal amount of the Class A-2-B notes is reduced to zero, 5.60%, and (ii) ... after ..., 5.10%.
            m = find(r"\"\s*Required Rate\s*\"\s*means \(i\) with respect to any payment date on or prior to the payment "
                     r"date on which the outstanding principal amount of the Class " + CLS + r" notes is reduced to zero", T)
            if not m:
                refuse.append("two-column YSOC schedule without the Required Rate switch sentence")
            else:
                put("ysoc_after_paid", {"classes": [cls_name(m.group(1))], "schedule": ysoc2},
                    f"YSOC schedule, second Required Rate column (after the Class {m.group(1)} notes are paid in full)")
                # code/tools/abs/auto.py (as of this parser) does not run ysoc_after_paid; the change
                # is in code-builder (builder-queue/ysoc-rate-step-on-payoff.md). Drop this refusal
                # once code/ has it.
                refuse.append("YSOC Required Rate steps down when the Class A-2-B notes are paid in full "
                              "(ysoc_after_paid emitted; code/ builder does not run it yet: "
                              "builder-queue/ysoc-rate-step-on-payoff.md)")

    pool = sum(x[0] for x in lines)
    adj = pool - (ysoc[0][1] if ysoc else 0.0)

    with reading("reserve_pct_cutoff"):
        m = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means,?\s*" + MONEY + r"\s*\.", T)
        if m:
            put("reserve_pct_cutoff", num(m.group(1)) / pool * 100,
                f"glossary: Specified Reserve Account Balance ${m.group(1)} over the cut-off pool")
        else:
            m = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means, as of the closing date, " + MONEY +
                     r", and for any payment date, the lesser of " + MONEY, T)
            if m and num(m.group(1)) == num(m.group(2)):
                put("reserve_pct_cutoff", num(m.group(1)) / pool * 100,
                    f"glossary: Specified Reserve Account Balance ${m.group(1)} (capped at the notes) over the cut-off pool")
            elif m:
                # 2013-2018-1: "as of the closing date, $1,030,941.16, and for any payment date, the lesser
                # of $5,154,705.79 and the aggregate outstanding balance of the notes". The deposit
                # builds to the payment-date balance from what is left after the Principal Distribution
                # Amount (the Adjusted Pool Balance decline: no turbo), so it never reaches the notes
                # before the call; the requirement read is the payment-date balance (the builder
                # starts it funded).
                put("reserve_pct_cutoff", num(m.group(2)) / pool * 100,
                    f"glossary: Specified Reserve Account Balance for any payment date ${m.group(2)} (capped at the "
                    f"notes) over the cut-off pool; closing deposit ${m.group(1)} builds to it from excess after principal")

    notes = sum(c["balance"] for c in f.get("classes", []))
    with reading("oc_target"):
        init = find(r"the initial amount of overcollateralization will be " + MONEY, T)
        if init and lines and abs(notes + num(init.group(1)) - adj) > 1.0:
            refuse.append("adjusted pool at cut-off (pool less closing-date YSOC) does not equal notes plus initial OC")
        m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*means, for any payment date, " + PCT +
                 r" of the Adjusted Pool Balance as of the cut-?off date", T)
        if m:
            put("oc_target_pct", float(m.group(1)), "glossary: Target Overcollateralization Amount")
            put("oc_base", "initial", "glossary: Target Overcollateralization Amount (Adjusted Pool Balance at cut-off)")
        elif find(r"\"\s*Principal Distribution Amount\s*\"\s*(?:means|will mean) for any payment date, an amount equal to "
                  r"the excess, if any, of \(i\) the Adjusted Pool Balance as of the (?:last day|end) of the collection period "
                  r"preceding the related collection period, or as of the cut-?off date, in the case of the first collection "
                  r"period, over \(ii\) the Adjusted Pool Balance as of the (?:last day|end) of the related collection period", T):
            put("oc_target_pct", 0.0, "glossary: Principal Distribution Amount = the decline in the Adjusted Pool Balance")
            put("oc_floor_amt", num(init.group(1)), "initial overcollateralization, held in dollars")

    # Decrement tables: "Percent of the Initial Outstanding Balance at Various ABS Percentages,
    # Class A-1 Notes" captions one table each.
    with reading("decrement tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        caption = False  # 2013-2014: the caption, then "Class A-1 Notes" as a paragraph of its own
        for b in doc.blocks:
            if b[0] == "p":
                mm = re.search(r"Percent of the Initial Outstanding Balance at Various ABS Percentages,?\s*Class " + CLS +
                               r" Notes", b[1], re.I)
                if not mm and caption:
                    mm = re.fullmatch(r"Class " + CLS + r" Notes", b[1], re.I)
                caption = bool(re.fullmatch(r"Percent of the Initial Outstanding Balance at Various ABS Percentages", b[1], re.I))
                if mm:
                    cur = cls_name(mm.group(1))
                continue
            if not cur:
                continue
            for r in b[1]:
                if re.match(r"Payment Date", r[0]) and len(r) > 1:
                    sp = [cell_num(x) for x in r[1:]]
                    if None not in sp:
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {cur} table prints other ABS speeds")
                if re.match(r"Weighted Average Life \(Years\) to Call", r[0], re.I):
                    wal_call[cur] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life \(Years\) to Maturity", r[0], re.I):
                    wal_mat[cur] = [cell_num(x) for x in r[1:]]
            if cur in wal_mat:
                cur = None
        # 2018-2 and earlier print one "Class A-2 Notes" table for the pro rata A-2-A and A-2-B:
        # each pro rata class gets that table's WALs.
        for w in (wal_call, wal_mat):
            for c in f.get("classes", []):
                g = c.get("principal_group")
                if g and g in w:
                    w.setdefault(c["name"], w[g])
            for c in f.get("classes", []):
                w.pop(c.get("principal_group"), None)
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
