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

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, find, num, to_date

ORDINAL = {w: i for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth "
    "fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth twenty-first "
    "twenty-second twenty-third twenty-fourth twenty-fifth".split(), 1)}


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f: dict = {"_found": {}, "collateral_tags": ["auto-loan"]}

    def put(k, v, how):
        f[k] = v
        f["_found"][k] = how

    m = find(r"Exeter Automobile Receivables Trust (\d{4})-(\d+)", T)
    put("name", f"Exeter Automobile Receivables Trust {m.group(1)}-{m.group(2)}", "cover")
    put("deal_id", f"EART-{m.group(1)}-{m.group(2)}", "cover")
    put("shelf", "eart", "cover")

    i = T.find("Yield and Prepayment Considerations")
    ex = T[i:i + 40000] if i >= 0 else T
    m = find(r"notes are purchased on " + DATE, ex)
    put("closing", to_date(m), "assumption (d)")
    m = find(r"payments on the notes are made on the ([\w-]+) day of each month commencing in (\w+) (\d{4})", ex)
    day = ORDINAL[m.group(1).lower()]
    put("pay_day", day, "assumption (c)")
    put("first_dist", dt.date(int(m.group(3)), MONTHS[m.group(2).lower()], day).isoformat(), "assumption (c)")
    m = find(r"(?:statistical )?cutoff date[^.;]{0,60}?(?:means|is|of|:)\s*(?:the close of business on\s*)?" + DATE, T)
    put("cutoff", to_date(m), "cutoff date definition")
    m = find(r"times (\d+\.\d+)% times the aggregate Principal Balance", ex)
    put("servicing_pct", float(m.group(1)), "assumption (h)")
    m = find(r"numerator of which is (\d+) and the denominator of which is 360", ex)
    if m:
        put("first_period_servicing_days", int(m.group(1)), "assumption (h)")
    m = find(r"in the amount of approximately " + MONEY + r" per month", ex)
    put("other_fees", num(m.group(1)), "assumption (i)")
    rates, days = {}, {}
    for mm in re.finditer(r"Class ([A-Z](?:-\d+)?) Notes at (\d+\.\d+)% per annum(?:, on an \W?(actual/360|30/360)\W? basis)?", ex, re.I):
        rates[cls_name(mm.group(1))] = float(mm.group(2))
        if mm.group(3):
            days[cls_name(mm.group(1))] = mm.group(3)
    # "... (ii) the Class A-2 Notes at x%, ... in each case on a "30/360" basis"
    tail = find(r"in each case on a \W?(30/360|actual/360)\W? basis", ex)
    m = find(r"reserve account on each distribution date is equal to " + PCT + r" of the Pool Balance as of the cutoff date", ex)
    put("reserve_pct_cutoff", float(m.group(1)), "assumption (k)")

    # Class balances: the first "Class X Notes ... $nnn,nnn,nnn" for each class the assumptions rate.
    classes = []
    for c in rates:
        letter = c[0] + ("-" + c[1:] if len(c) > 1 else "")
        mm = find(r"Class " + re.escape(letter) + r" Notes[^\d]{0,60}?\$?\s*(\d{1,3}(?:,\d{3}){2,})(?!\.\d|%)", T)
        if not mm:
            continue
        dc = days.get(c) or (tail.group(1) if tail else "30/360")
        classes.append({"name": c, "balance": num(mm.group(1)), "rate": rates[c],
                        "dayCount": "Actual/360" if dc.lower() == "actual/360" else "30/360"})
    put("classes", classes, "cover / summary; rates from assumption (j)")

    # Overcollateralization target.
    m = find(r"(?:target|required) overcollateralization amount[^.]{0,300}?(\d+\.\d+)% of the (?:Pool Balance|aggregate Principal Balance)[^.]{0,300}?(\d+\.\d+)% of the (?:Pool Balance|aggregate Principal Balance)[^.]{0,40}?(?:as of the )?cutoff date", T)
    if m:
        put("oc_target_pct", float(m.group(1)), "overcollateralization target")
        put("oc_floor_pct_cutoff", float(m.group(2)), "overcollateralization target")
    m = find(r"clean-up call[^.]{0,400}?(\d+(?:\.\d+)?)% of the (?:Pool Balance|aggregate Principal Balance)[^.]{0,60}?cutoff date", T) \
        or find(r"(\d+(?:\.\d+)?)% of the (?:Pool Balance|aggregate Principal Balance)[^.]{0,60}?cutoff date[^.]{0,300}?(?:purchase|redeem|clean-up)", T)
    if m:
        put("cleanup_pct", float(m.group(1)), "clean-up call")

    # Hypothetical pools.
    lines = []
    for k, b in enumerate(doc.blocks):
        if b[0] != "t":
            continue
        rows = b[1]
        if not rows or not any("Remaining Term" in c for c in rows[0]):
            continue
        for r in rows[1:]:
            if len(r) < 6 or not re.fullmatch(r"\d+", r[0]):
                continue
            mon = re.match(r"(\w+) (\d{4})", r[3])
            lines.append([num(r[1]), float(r[2].rstrip("%")),
                          f"{int(mon.group(2)):04d}-{MONTHS[mon.group(1).lower()]:02d}",
                          int(r[4]), int(r[5])])
        if lines:
            break
    put("replines", lines, "assumption (l)")

    # Decrement tables: the class caption, then its table(s) up to the WAL rows.
    wal_call, wal_mat, speeds, cur = {}, {}, None, None
    for b in doc.blocks:
        if b[0] == "p":
            mm = re.fullmatch(r"Class ([A-Z](?:-\d+)?) Notes", b[1])
            if mm:
                cur = cls_name(mm.group(1))
            continue
        for r in b[1]:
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
