#!/usr/bin/env python3
"""Read an auto loan trust's facts off its 424(b) prospectus (EDGAR HTML). Deterministic: no model.

Written to the Exeter Automobile Receivables Trust template (the "Yield and Prepayment
Considerations" assumptions (a)-(l), the hypothetical pool table, and one "Percent of Initial Note
Principal Amount at Various ABS Percentages" table a class, ending in Weighted Average Life to
Call / to Maturity rows). Other auto shelves print the same pieces under other words; add a
family here when one is needed, never a guess.

    python auto_parse.py <424b.htm> > facts.json

A fact the document does not state is left out, and build_deals.py refuses the deal naming it.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

ORDINAL = {w: i for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth "
    "fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth twenty-first "
    "twenty-second twenty-third twenty-fourth twenty-fifth".split(), 1)}


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-loan"], "family")

    with reading("name"):
        # The cover's first trust name: Exeter Automobile (EART) or Exeter Select Automobile (ESART).
        # The static pool and risk sections name the other shelf's trusts, so the first match wins.
        m = find(r"Exeter (Select )?Automobile Receivables Trust (\d{4})-(\d+)", T)
        sel = bool(m.group(1))
        put("name", f"Exeter {'Select ' if sel else ''}Automobile Receivables Trust {m.group(2)}-{m.group(3)}", "cover")
        put("deal_id", f"{'ESART' if sel else 'EART'}-{m.group(2)}-{m.group(3)}", "cover")
        put("shelf", "esart" if sel else "eart", "cover")

    # The section's heading is a line of its own; the table of contents and cross-references
    # ("... under " Yield and Prepayment Considerations "") name it inside other text.
    m = re.search(r"^Yield and Prepayment Considerations$", T, re.M)
    ex = T[m.start():m.start() + 40000] if m else T
    with reading("closing"):
        m = find(r"notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "assumption (d)")
    with reading("first_dist"):
        m = find(r"payments on the notes are made on the ([\w-]+) day of each month commencing in (\w+) (\d{4})", ex)
        day = ORDINAL[m.group(1).lower()]
        put("pay_day", day, "assumption (c)")
        put("first_dist", dt.date(int(m.group(3)), MONTHS[m.group(2).lower()], day).isoformat(), "assumption (c)")
    with reading("cutoff"):
        m = find(r"(?:statistical )?cutoff date[^.;]{0,60}?(?:means|is|of|:)\s*(?:the close of business on\s*)?" + DATE, T)
        put("cutoff", to_date(m), "cutoff date definition")
    with reading("servicing_pct"):
        m = find(r"times (\d+\.\d+)% times the aggregate Principal Balance", ex)
        put("servicing_pct", float(m.group(1)), "assumption (h)")
    with reading("first_period_servicing_days"):
        m = find(r"numerator of which is (\d+) and the denominator of which is 360", ex)
        if m:
            put("first_period_servicing_days", int(m.group(1)), "assumption (h)")
    with reading("other_fees"):
        m = find(r"in the amount of approximately " + MONEY + r" per month", ex)
        put("other_fees", num(m.group(1)), "assumption (i)")
    rates, days = {}, {}
    for mm in re.finditer(r"Class ([A-Z](?:-\d+)?) Notes at (\d+\.\d+)\s?% per annum(?:, on an \W?(actual/360|30/360)\W? basis)?", ex, re.I):
        rates[cls_name(mm.group(1))] = float(mm.group(2))
        if mm.group(3):
            days[cls_name(mm.group(1))] = mm.group(3)
    # "... (ii) the Class A-2 Notes at x%, ... in each case on a "30/360" basis"
    tail = find(r"in each case on a \W?(30/360|actual/360)\W? basis", ex)
    with reading("reserve_pct_cutoff"):
        m = find(r"reserve account on each distribution date is equal to " + PCT + r" of the Pool Balance as of the cutoff date", ex)
        how = "assumption (k)"
        if not m:
            # Older deals' assumptions leave the reserve out; the credit enhancement states its
            # requirement: "... to maintain the amount on deposit at 1.50% or more of the aggregate
            # Principal Balance of the automobile loan contracts as of the cutoff date".
            # Later deals say "... on deposit therein at 1.00% or more of the Pool Balance as of the
            # cutoff date" (ESART 2026-2); a "Class N reserve account" serves only the Class N.
            m = find(r"(?<!Class N )reserve account to maintain the amount on deposit (?:therein )?at " + PCT
                     + r" or more of the (?:Pool Balance|aggregate Principal Balance[^.;]{0,80}?) as of the cutoff date", T)
            how = "reserve account requirement"
        put("reserve_pct_cutoff", float(m.group(1)), how)

    # Class balances: the first "Class X Notes ... $nnn,nnn,nnn" for each class the assumptions rate.
    with reading("classes"):
        classes = []
        for c in rates:
            letter = c[0] + ("-" + c[1:] if len(c) > 1 else "")
            # Same line and row only ("Class A-1 Notes (1) ; $72,000,000"): across a line break the
            # waterfall's "... Class A-1 Notes, ... due to them." ran into the reserve deposit
            # "$10,096,928" on the next line (EART 2022-4/-5).
            mm = find(r"Class " + re.escape(letter) + r" Notes(?:\s*\(\d\))*[^\d\n|]{0,60}?\$?\s*(\d{1,3}(?:,\d{3}){2,})(?!\.\d|%)", T)
            if not mm:
                continue
            dc = days.get(c) or (tail.group(1) if tail else "30/360")
            classes.append({"name": c, "balance": num(mm.group(1)), "rate": rates[c],
                            "dayCount": "Actual/360" if dc.lower() == "actual/360" else "30/360"})
        put("classes", classes, "cover / summary; rates from assumption (j)")

    # The classes the turbo builds overcollateralization on, from assumption (g): "each class of the
    # notes", or "each class of the publicly offered notes and the Class E Notes" when another class
    # (a Class N paid from what is left after the target) stands outside it.
    with reading("oc_classes"):
        m = find(r"principal will be paid on each class of the (publicly offered notes|notes)((?: and the Class [A-Z](?:-\d+)? Notes)*)"
                 r"[^;]{0,120}?overcollateralization", ex)
        if m.group(1).lower() == "notes":
            put("oc_classes", "all", "assumption (g)")
        else:
            public = find(r"The (Class A Notes(?:, the Class [A-Z] Notes)*(?:,)? and the Class [A-Z] Notes) are being offered by this prospectus", T)
            names = [cls_name(x) for x in re.findall(r"Class ([A-Z](?:-\d+)?) Notes", public.group(1))]
            names += [cls_name(x) for x in re.findall(r"Class ([A-Z](?:-\d+)?) Notes", m.group(2))]
            put("oc_classes", names, "assumption (g) and the offered classes")

    # Overcollateralization target.
    with reading("oc_target"):
        m = find(r"(?:target|required) overcollateralization amount[^.]{0,300}?(\d+\.\d+)% of the (?:Pool Balance|aggregate Principal Balance)[^.]{0,300}?(\d+\.\d+)% of the (?:Pool Balance|aggregate Principal Balance)[^.]{0,40}?(?:as of the )?cutoff date", T)
        if m:
            put("oc_target_pct", float(m.group(1)), "overcollateralization target")
            put("oc_floor_pct_cutoff", float(m.group(2)), "overcollateralization target")
        else:
            # Older deals (EART 2021-4) print a target with no floor: "The target
            # overcollateralization amount will equal 4.25% of the aggregate principal balance of
            # the automobile loan contracts as of the end of the related collection period."
            m = find(r"target overcollateralization amount will equal (\d+\.\d+)% of the (?:Pool Balance|aggregate principal balance"
                     r" of the automobile loan contracts) as of the end of the related collection period\.", T)
            if m:
                put("oc_target_pct", float(m.group(1)), "overcollateralization target (no floor printed)")
                put("oc_floor_pct_cutoff", 0.0, "overcollateralization target (no floor printed)")
    with reading("cleanup_pct"):
        # "... declines to 5% or less of the Pool Balance as of the cutoff date, ... "clean-up call""
        pct_of = r"(\d+(?:\.\d+)?)% (?:or less )?of the (?:Pool Balance|aggregate Principal Balance)"
        m = find(r"clean-up call[^.]{0,400}?" + pct_of + r"[^.]{0,60}?cutoff date", T) \
            or find(pct_of + r"[^.]{0,60}?cutoff date[^.]{0,300}?(?:purchase|redeem|clean-up)", T)
        if m:
            put("cleanup_pct", float(m.group(1)), "clean-up call")

    # Hypothetical pools.
    with reading("replines"):
        lines = []

        def pool_rows(rows):
            out = []
            for r in rows:
                if len(r) < 6 or not re.fullmatch(r"\d+", r[0]):
                    continue
                mon = re.match(r"(\w+) (\d{4})", r[3])
                out.append((int(r[0]), [num(r[1]), float(r[2].rstrip("%")),
                                        f"{int(mon.group(2)):04d}-{MONTHS[mon.group(1).lower()]:02d}",
                                        int(r[4]), int(r[5])]))
            return out

        for k, b in enumerate(doc.blocks):
            if b[0] != "t":
                continue
            rows = b[1]
            if not rows or not any("Remaining Term" in c for c in rows[0]):
                continue
            got = pool_rows(rows[1:])
            if not got:
                continue
            lines = [x for _, x in got]
            last = got[-1][0]
            # The table can run across a page break: "8 ; $760,822.81 ; ... ; 69 ; 10", the page
            # number "75", then a new table "9 ; $5,808,110.75 ; ..." (EART 2026-4, fourteen pools).
            # Carry on while the next table's pools continue the numbering; skip page numbers.
            for b2 in doc.blocks[k + 1:]:
                if b2[0] == "p" and re.fullmatch(r"\s*\d{1,3}\s*", b2[1]):
                    continue
                if b2[0] != "t":
                    break
                more = pool_rows(b2[1])
                if not more or more[0][0] != last + 1:
                    break
                lines += [x for _, x in more]
                last = more[-1][0]
            break
        put("replines", lines, "assumption (l)")

    # Decrement tables: the class caption, then its table(s) up to the WAL rows.
    with reading("decrement tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in doc.blocks:
            if b[0] == "p":
                mm = re.fullmatch(r"Class ([A-Z](?:-\d+)?) Notes", b[1])
                if mm:
                    cur = cls_name(mm.group(1))
                continue
            for r in b[1]:
                # The class caption is often the table's own first row.
                mm = re.fullmatch(r"Class ([A-Z](?:-\d+)?) Notes", r[0]) if len(r) == 1 else None
                if mm:
                    cur = cls_name(mm.group(1))
                    continue
                if re.match(r"Distribution Date", r[0], re.I) and speeds is None:
                    speeds = [float(x.rstrip("%")) for x in r[1:]]
                if cur and re.match(r"Weighted Average Life to Call", r[0], re.I):
                    wal_call[cur] = [float(x) for x in r[1:]]
                if cur and re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    wal_mat[cur] = [float(x) for x in r[1:]]
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables")
        put("wal_maturity", wal_mat, "decrement tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
