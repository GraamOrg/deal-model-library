#!/usr/bin/env python3
"""Read a Bridgecrest Lending Auto Securitization Trust's facts off its 424(b) prospectus (EDGAR
HTML). Deterministic: no model.

Written to the BLAST template (2023-1 .. 2026-4):

* the cover's class table ("Class A-1 Notes ; $78,000,000 ; 4.370% ; October 2027", the Class E
  Notes, not offered, in the same table);
* "Maturity and Prepayment Considerations": the bulleted assumptions of the "ABS Tables" (the
  pool table "Pool ; Aggregate Outstanding Principal Balance ; ... ; Assumed Cut-off Date ;
  Original Term ... ; Remaining Term ...", the assumed note rates ("interest accrues on the notes
  at the following per annum fixed coupon rates: Class A-1 notes, 4.494%; ..."), the receivables'
  first payment month, the first payment date and day, the closing date, the servicing and standby
  servicing fees, the day counts);
* one "Percent of the Initial Note Balance at Various ABS Percentages" / "Class X Notes" table a
  class, ending in "Weighted Average Life (Years) to Call / to Maturity" rows;
* the glossary's Targeted Overcollateralization Amount and Specified Reserve Account Balance, and
  the clean-up call threshold.

A standby servicing fee the greater of a share of the pool and a dollar floor ("the standby
servicing fee will be the greater of 0.02% per annum and $4,000", 2023-1 .. 2026-3) is emitted as
admin_pct + admin_floor_amt (the builder's floored fee); 2026-4's flat "$4,000" is other_fees.

    python auto_parse_bridgecrest.py <424b.htm> > facts.json
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
CLS = r"([A-Z](?:-\d+)?)"
# DATE with a space allowed before the comma ("closing date of July 29 , 2025", 2025-3)
DATE_SP = MON + r"\s+(\d{1,2})\s*,\s*(\d{4})"


def cls_name(s: str) -> str:
    return re.sub(r"[\s-]", "", s.upper())


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-loan"], "family")
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Bridgecrest Lending Auto Securitization Trust (\d{4})-(\d+)\b", T)
        put("name", f"Bridgecrest Lending Auto Securitization Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"BLAST-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "blast", "cover")

    # The ABS Tables' assumptions: "The tables below which are captioned "Percent of the Initial
    # Note Balance at Various ABS Percentages" (the " ABS Tables ") are based on ABS and were
    # prepared using the following assumptions:" (bullets, each a one-row table "· ; ...").
    m = find(r"ABS Tables \"?\s*\)? are based on ABS and were prepared using the following assumptions", T)
    asm = T[m.start():m.start() + 15000] if m else ""

    with reading("closing"):
        m = find(r"notes are purchased on the closing date of " + DATE_SP, asm)
        put("closing", to_date(m), "ABS assumptions: closing date")
    with reading("first_dist"):
        # "payments on the notes are paid on each payment date commencing November 15, 2026 and on
        # the 15th calendar day of each subsequent month"
        m = find(r"payments on the notes are paid on each payment date commencing " + DATE_SP +
                 r" and on the (\d+)(?:st|nd|rd|th) calendar day of each subsequent month", asm)
        put("first_dist", to_date(m), "ABS assumptions: payment date commencing")
        put("pay_day", int(m.group(4)), "ABS assumptions: calendar day of each month")

    with reading("servicing_pct"):
        # 2025-4 on: "the servicing fee for any payment date will be an amount equal to the product
        # of (i) 3.00%, (ii) one-twelfth and (iii) the Pool Balance ..."; before: "the servicing fee
        # will be 3.50% per annum".
        m = find(r"the servicing fee (?:will be|for any payment date will be an amount equal to the product of \(i\)) "
                 + PCT + r"(?: per annum|, \(ii\) one-twelfth and \(iii\) the Pool Balance)", asm)
        put("servicing_pct", float(m.group(1)), "ABS assumptions: servicing fee")

    with reading("other_fees"):
        # 2026-4: "the standby servicing fee for any payment date will be an amount equal to $4,000
        # (...), and all other fees and expenses equal zero".
        m = find(r"the standby servicing fee for any payment date will be an amount equal to " + MONEY +
                 r"(?: \([^)]*\))?, and all other fees and expenses equal zero", asm)
        g = find(r"the standby servicing fee (?:will be|for any payment date will be an amount equal to) the greater of "
                 r"(?:\(i\) the product of \(1\) )?" + PCT + r"[^$]{0,300}?" + MONEY +
                 r"(?: \([^)]*\))?, and all other fees and expenses equal zero", asm)
        if m:
            put("other_fees", num(m.group(1)), "ABS assumptions: standby servicing fee; all other fees zero")
        elif g:
            # 2023-1 .. 2026-3: "the standby servicing fee will be the greater of 0.02% per annum and
            # $4,000, and all other fees and expenses equal zero" (2025-4 on: "the greater of (i) the
            # product of (1) 0.02%, (2) one-twelfth and (3) the Pool Balance as of the opening of
            # business on the first day of the related Collection Period ... and (ii) $4,000"):
            # the builder's floored fee, max(1/12 x pct x pool at the start of the period, $).
            put("admin_pct", float(g.group(1)), "ABS assumptions: standby servicing fee, the pool share")
            put("admin_floor_amt", num(g.group(2)), "ABS assumptions: standby servicing fee, the dollar floor a month")
            put("other_fees", 0.0, "ABS assumptions: all other fees and expenses equal zero")
        else:
            raise ValueError("no standby servicing fee assumption")

    # Assumed note rates (they differ from the cover's): "interest accrues on the notes at the
    # following per annum fixed coupon rates: Class A-1 notes, 4.494%; Class A-2 notes, 5.01%; ..."
    rates = {}
    m = find(r"interest accrues on the notes at the following per annum fixed coupon rates:([^\n]*)", asm)
    if m:
        rates = {cls_name(c): float(r) for c, r in re.findall(r"Class " + CLS + r" notes, (\d+(?:\.\d+)?)%", m.group(1))}
    # Day counts: "the Class A-1 notes will be paid interest on the basis of the actual number of
    # days elapsed ..."; "the Class A-2 notes, the Class A-3 notes, ... will be paid interest on the
    # basis of a 360-day year consisting of twelve 30-day months".
    days = {}
    for run, basis in re.findall(r"((?:(?:and )?the Class [A-Z](?:-\d+)? notes,? )+)will be paid interest on the basis of "
                                 r"(the actual number of days|a 360-day year consisting of twelve 30-day months)", asm):
        for c in re.findall(r"Class " + CLS + r" notes", run):
            days[cls_name(c)] = "Actual/360" if basis.startswith("the actual") else "30/360"

    with reading("classes"):
        # The cover: "... will issue the following asset-backed notes:" then the class table up to
        # its "Total" row ("$" may be dropped: 2025-1 prints "Class A-1 Notes ; 85,200,000 ; 4.487%").
        m = find(r"will issue the following asset-backed notes:(.*?)\bTotal ;", T)
        bal = {cls_name(c): num(b) for c, b in
               re.findall(r"Class " + CLS + r" Notes(?: \(\d\))? ; \$?\s*(\d{1,3}(?:,\d{3}){2,}) ; \d+(?:\.\d+)?\s*%? ;", m.group(1))}
        if not bal:
            raise ValueError("no class on the cover")
        if set(bal) != set(rates):
            raise ValueError(f"cover classes {sorted(bal)} vs assumed rates {sorted(rates)}")
        missing = [c for c in bal if c not in days]
        if missing:
            raise ValueError(f"no day count for {missing}")
        classes = [{"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days[c]} for c in bal]
        # "third , pro rata, to the Class A noteholders, interest on the Class A notes"
        if find(r"pro rata, to the Class A noteholders, interest on the Class A notes", T):
            for c in classes:
                if c["name"].startswith("A") and len(c["name"]) > 1:
                    c["interest_group"] = "A"
        put("classes", classes, "cover; rates and day counts from the ABS assumptions")

    with reading("oc_classes"):
        # "Overcollateralization is the amount by which the Pool Balance exceeds the aggregate
        # outstanding principal amount of the notes."
        m = find(r"Overcollateralization is the amount by which the Pool Balance exceeds the aggregate outstanding "
                 r"principal amount of the notes\.", T)
        put("oc_classes", "all", "overcollateralization: on the notes")

    with reading("oc_target"):
        # "" Targeted Overcollateralization Amount " means, for any payment date, the greater of (a)
        # 21.50 % of the Pool Balance as of the last day of the related Collection Period and (b)
        # 3.00% of the Pool Balance as of the cut-off date."
        m = find(r"\" Targeted Overcollateralization Amount \" means, for any payment date, the greater of \(a\) " + PCT +
                 r" of the Pool Balance as of the last day of the related Collection Period and \(b\) " + PCT +
                 r" of the Pool Balance as of the cut-off date\.", T)
        put("oc_target_pct", float(m.group(1)), "glossary: Targeted Overcollateralization Amount")
        put("oc_floor_pct_cutoff", float(m.group(2)), "glossary: Targeted Overcollateralization Amount")

    with reading("reserve_pct_cutoff"):
        # "" Specified Reserve Account Balance " means, for any payment date, an amount not less than
        # 1.50% of the Pool Balance as of the cut-off date; ..."
        m = find(r"\" Specified Reserve Account Balance \" means, for any payment date, an amount not less than " + PCT +
                 r" of the Pool Balance as of the cut-off date", T)
        put("reserve_pct_cutoff", float(m.group(1)), "glossary: Specified Reserve Account Balance")

    with reading("cleanup_pct"):
        # "... if, as of the last day of the related collection period, the pool balance has declined
        # to 10% or less of the pool balance as of the cut-off date."
        m = find(r"clean-up call[^.]{0,300}?pool balance has declined to (\d+(?:\.\d+)?)% or less of the pool balance as "
                 r"of the cut-off date", T)
        put("cleanup_pct", float(m.group(1)), "optional redemption: clean-up call")

    cut: set = set()
    with reading("replines"):
        # "each scheduled payment on the receivables is made on the last day of each month
        # commencing in October 2026" (2025-3, -4: "commencing in October 20 25")
        mm = find(r"each scheduled payment on the receivables is made on the last day of each month commencing in "
                  + MON + r" (\d{2} ?\d{2})\b", asm)
        first = f"{int(mm.group(2).replace(' ', '')):04d}-{MONTHS[mm.group(1).lower()]:02d}"
        lines, total = [], None
        for b in doc.blocks:
            if b[0] != "t" or not b[1]:
                continue
            head = " ; ".join(b[1][0])
            if not (head.startswith("Pool ;") and "Remaining Term" in head and "Original Term" in head):
                continue
            for r in b[1][1:]:
                if len(r) >= 6 and re.fullmatch(r"\d+", r[0]) and int(r[0]) == len(lines) + 1:
                    if num(r[1]) == 0:
                        continue
                    cut.add(r[3])
                    lines.append([num(r[1]), float(r[2].rstrip("%")), first, int(r[4]), int(r[5])])
                elif r and r[0].lower().rstrip(":") == "total":
                    total = num(r[1])
            if total is not None:
                break
        if total is None or abs(sum(x[0] for x in lines) - total) > 1:
            raise ValueError(f"pools sum to {sum(x[0] for x in lines):,.2f}, the table's total is {total}")
        put("replines", lines, "ABS assumptions: pool table; first scheduled payment month")
    with reading("cutoff"):
        if len(cut) != 1:
            raise ValueError(f"pool table assumed cut-off dates {sorted(cut)}")
        m = find(DATE, next(iter(cut)))
        put("cutoff", to_date(m), "ABS assumptions: pool table Assumed Cut-off Date")

    # Decrement tables: "Percent of the Initial Note Balance at Various ABS Percentages", then the
    # class caption "Class A-1 Notes" (a paragraph), then its table(s) to the WAL rows.
    with reading("decrement tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in doc.blocks:
            if b[0] == "p":
                mm = re.fullmatch(r"Class " + CLS + r" Notes", b[1])
                if mm:
                    cur = cls_name(mm.group(1))
                continue
            if cur is None:
                continue
            for r in b[1]:
                if re.match(r"Payment Date$", r[0], re.I):
                    sp = [float(x.rstrip("%")) for x in r[1:]]
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        raise ValueError(f"Class {cur} table at other speeds {sp}")
                vals = [float(x) for x in r[1:]] if re.match(r"Weighted Average Life", r[0], re.I) else None
                if vals is not None and re.search(r"to Call", r[0], re.I):
                    wal_call[cur] = vals
                elif vals is not None and re.search(r"to Maturity", r[0], re.I):
                    wal_mat[cur] = vals
                    cur = None
                    break
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables")
        put("wal_maturity", wal_mat, "decrement tables")
    if find(r"rate of prepayment each month which is related to the original number of receivables", T):
        put("abs_from_origination", True, "ABS defined on the original number of receivables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
