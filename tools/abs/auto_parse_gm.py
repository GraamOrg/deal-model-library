#!/usr/bin/env python3
"""Read a GM Financial auto loan trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the GM Financial Consumer Automobile Receivables Trust (GMCAR) template, 2020-4 to
2026-4:

* the summary: "Cutoff Date <date>.", the distribution dates ("the <ordinal> day of each month ...
  commencing on <date>"), the target amount of overcollateralization ("x% of the adjusted pool
  balance of the automobile loan contracts as of the cutoff date"), the reserve account deposit
  (x% of the adjusted pool balance as of the cutoff date), the clean-up call ("declines to x% or
  less of the aggregate principal balance ... as of the cutoff date"), the servicing fee's first
  period ("a fraction equal to the number of days from and including <d1> through and including
  <d2>, over 360");
* "Yield and Prepayment Considerations": the ABS definition (on the original number of contracts),
  the numbered assumptions the tables were prepared on (class sizes, note rates with their day
  counts, payment day and month, the A-2 split pro rata, the purchase (closing) date, servicing fee,
  the trustee/owner trustee/ARR monthly fees), the hypothetical pools ("Pool | Aggregate Principal
  Balance | Gross APR | Assumed Cutoff Date | Remaining Term | Seasoning", first due date the last
  day of the assumed cutoff date's month), the Yield Supplement Overcollateralization Amount
  schedule ("Closing Date" row first, then one row a distribution date) and one "Percent of
  Aggregate Initial Principal Amount at Various ABS Percentages" table a class, ending in
  "Weighted Average Life to Call / to Maturity (Years)".

    python auto_parse_gm.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

CLS = r"([A-Z](?:[-‑]\d+(?:[-‑][A-Z])?)?)"
ORD = {w: i for i, w in enumerate(
    ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
     "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth",
     "eighteenth", "nineteenth", "twentieth"], 1)}
MDY = r"(\d{1,2})/(\d{1,2})/(\d{4})"
# The decrement tables' caption: "Percent of Aggregate Initial Principal Amount ..." (2020-4 on),
# "Percent of Initial Note Principal Amount ..." (2018-1 to 2020-3).
CAPTION = r"Percent of (?:Aggregate Initial|Initial Note) Principal Amount at Various ABS Percentages"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑\s]", "", s.upper())


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def mdy_month(s: str):
    m = re.fullmatch(MDY, s.strip())
    return f"{int(m.group(3)):04d}-{int(m.group(1)):02d}" if m else None


def parse(html: str) -> dict:
    doc = Doc(html)
    T = re.sub(r"\n(?:Table of Contents|\d{1,3})\n", "\n", doc.text)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"(GM Financial Consumer Automobile Receivables Trust|AmeriCredit Automobile Receivables Trust)\s+(\d{4})-(\d+)", T)
        put("name", f"{m.group(1)} {m.group(2)}-{m.group(3)}", "cover")
        pre = "GMCAR" if m.group(1).startswith("GM") else "AMCAR"
        put("deal_id", f"{pre}-{m.group(2)}-{m.group(3)}", "cover")

    with reading("cutoff"):
        m = find(r"\nCutoff Date\n" + DATE, T)
        put("cutoff", to_date(m), "summary: Cutoff Date")

    with reading("first_dist"):
        m = find(r"distribution date will be the (\w+) day of each month[^.]{0,120}?commencing on " + DATE, T)
        put("pay_day", ORD[m.group(1).lower()], "summary: Distribution Dates")
        put("first_dist", dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))).isoformat(),
            "summary: Distribution Dates (commencing on)")

    with reading("cleanup_pct"):
        m = find(r"declines to " + PCT + r" or less of the aggregate principal balance of the automobile loan "
                 r"contracts as of the cutoff date", T)
        put("cleanup_pct", float(m.group(1)), "summary: Optional Redemption")

    with reading("oc_target_pct"):
        m = find(r"target amount of overcollateralization on any distribution date will equal " + PCT +
                 r" of the adjusted pool balance of the automobile loan contracts as of the cutoff date", T)
        put("oc_target_pct", float(m.group(1)), "summary: Overcollateralization (target)")
        put("oc_base", "initial", "summary: target is a share of the adjusted pool balance as of the cutoff date")

    with reading("first_period_servicing_days"):
        m = find(r"a fraction equal to the number of days from and including " + DATE +
                 r" through and including " + DATE + r",? over 360", T)
        d1 = dt.date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
        d2 = dt.date(int(m.group(6)), MONTHS[m.group(4).lower()], int(m.group(5)))
        put("first_period_servicing_days", (d2 - d1).days + 1,
            "summary: servicing fee, first distribution date (days from and including .. through and including)")

    with reading("abs_from_origination"):
        m = find(r"\"?\s*ABS\s*\"?,? assumes a rate of prepayment each month which is related to the original "
                 r"number of automobile loan contracts", T)
        if not m:
            raise ValueError("ABS definition (original number of contracts) not found")
        put("abs_from_origination", True, "ABS definition: original number of contracts")

    # The tables' assumptions: the numbered bullets from "following assumptions" to the first table.
    blocks = doc.blocks
    i0 = next((i for i, b in enumerate(blocks) if b[0] == "p" and re.search(
        CAPTION + r"\W+are based on ABS and were "
        r"prepared using the following assumptions", b[1])), None)
    i1 = next((i for i in range(i0 + 1, len(blocks)) if blocks[i][0] == "p" and re.match(
        CAPTION, blocks[i][1])), None) if i0 else None
    if i0 is None or i1 is None:
        f["_unread"]["assumptions"] = "the ABS tables' assumptions / first decrement table not found"
        i0, i1 = len(blocks), len(blocks)
    bullets = []
    for b in blocks[i0 + 1:i1]:
        if b[0] == "t":
            for r in b[1]:
                if len(r) >= 2 and re.fullmatch(r"\([ivx]+\)", r[0]):
                    bullets.append(" ".join(r[1:]))
    ex = "\n".join(bullets)

    with reading("closing"):
        m = find(r"the notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "assumption: the notes are purchased on")

    with reading("servicing_pct"):
        m = find(r"servicing fee is paid to the servicer monthly that equals " + PCT, ex)
        put("servicing_pct", float(m.group(1)), "assumption: servicing fee")

    with reading("other_fees"):
        m = find(r"receive monthly fees equal to " + MONEY + r" in the aggregate", ex)
        put("other_fees", num(m.group(1)), "assumption: trustee, trust collateral agent, owner trustee, ARR monthly fees")

    with reading("pay_month"):
        m = find(r"payments on the notes are made on the (\w+) day of each month commencing in (\w+) (\d{4})", ex)
        if f.get("pay_day") and ORD[m.group(1).lower()] != f["pay_day"]:
            refuse.append("assumed payment day differs from the summary's")
        if f.get("first_dist") and f["first_dist"][:7] != f"{int(m.group(3)):04d}-{MONTHS[m.group(2).lower()]:02d}":
            refuse.append("assumed first payment month differs from the summary's")

    with reading("classes"):
        m = find(r"the initial principal amount of (the Class .*?)(?:;|$)", ex)
        bal: dict[str, float] = {}
        for mm in re.finditer(r"Class " + CLS + r" Notes is " + MONEY, m.group(1)):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
        rates: dict[str, float] = {}
        days: dict[str, str] = {}
        for bl in bullets:
            if not re.match(r"interest accrues on", bl, re.I):
                continue
            basis = "Actual/360" if re.search(r"actual/360", bl, re.I) else "30/360" if "30/360" in bl else None
            if re.search(r"(?:Prior to|From and after|until|thereafter)", bl):
                refuse.append("a class whose assumed note rate steps (" + bl[:120] + ")")
            for mm in re.finditer(r"Class " + CLS + r" Notes at (?:a fixed rate of )?" + PCT + r" per annum", bl):
                rates[cls_name(mm.group(1))] = float(mm.group(2))
                if basis:
                    days[cls_name(mm.group(1))] = basis
        prorata = bool(find(r"Class A-2-A Notes and the Class A-2-B Notes,?(?: collectively, are the\W+Class A-2 Notes\W+"
                            r"and)? constitute a single class having equal rights to payments of principal", ex))
        classes = []
        for c, b in bal.items():
            if c not in rates or c not in days:
                raise KeyError(f"no assumed rate / day count for Class {c}")
            e = {"name": c, "balance": b, "rate": rates[c], "dayCount": days[c]}
            if c.startswith("A"):
                e["interest_group"] = "A"  # Class A interest is paid pari passu
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                if not prorata:
                    refuse.append(f"Class {c} split without the pro rata assumption")
                e["principal_group"] = g.group(1)
            classes.append(e)
        put("classes", classes, "assumption: class sizes (iii), note rates and day counts")

    with reading("replines"):
        lines = []
        for b in blocks[i0 + 1:i1]:
            if b[0] != "t":
                continue
            head = " ".join(b[1][0])
            if not ("Assumed Cutoff Date" in head and "Seasoning" in head):
                continue
            for r in b[1][1:]:
                if len(r) < 6 or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, mon, rem, age = cell_num(r[1]), cell_num(r[2]), mdy_month(r[3]), cell_num(r[4]), cell_num(r[5])
                if None in (balv, apr, mon, rem, age):
                    raise ValueError(f"pool {r[0]} unreadable: {r}")
                lines.append([balv, apr, mon, int(rem + age), int(rem)])
        if not lines:
            raise ValueError("no hypothetical pool table")
        m = find(r"trust property includes (\d+) pools", ex)
        if m and int(m.group(1)) != len(lines):
            refuse.append(f"assumptions name {m.group(1)} pools, the table prints {len(lines)}")
        put("replines", lines, "hypothetical pools (first due date: month of the assumed cutoff date)")

    with reading("ysoc"):
        ys, cols = [], None
        for b in blocks[i0 + 1:i1]:
            if b[0] != "t" or not re.match(r"Yield Supplement Overcollateralization Amount", b[1][0][0]):
                continue
            for r in b[1][1:]:
                if re.match(r"Distribution Date", r[0]):
                    cols = len(r) - 1
                    continue
                v = cell_num(r[1]) if len(r) > 1 else None
                if v is None:
                    continue
                if re.match(r"Closing Date", r[0]):
                    ys.append([f["closing"][:7], v])
                elif mdy_month(r[0]):
                    ys.append([mdy_month(r[0]), v])
        if not ys:
            raise ValueError("no YSOC schedule")
        if cols and cols > 1:
            m = find(r"Required Rate is assumed to be " + PCT + r" with respect to the cutoff date and any "
                     r"distribution date on or prior to the date on which the (Class [A-Z0-9-]+ Notes) are paid in full, "
                     r"and " + PCT, T)
            refuse.append("YSOC Required Rate steps down when a class is paid in full (two-column schedule"
                          + (f": {m.group(1)}% until the {m.group(2)} are paid in full, then {m.group(3)}%" if m else "")
                          + "): builder-queue/ysoc-rate-step-on-payoff.md")
        put("ysoc", ys, "Yield Supplement Overcollateralization Amount schedule (first column; first row: Closing Date)")

    with reading("reserve_pct_cutoff"):
        m = find(r"(?:not less than )?" + PCT + r" of the adjusted pool balance of the automobile loan contracts as of "
                 r"the cutoff date will be deposited into the reserve account", T)
        pct = float(m.group(1))
        pool = sum(x[0] for x in f["replines"])
        adj = pool - f["ysoc"][0][1]
        # The deposit is a share of the ADJUSTED pool as of the cutoff; the builder's base is the pool.
        put("reserve_pct_cutoff", pct * adj / pool,
            f"summary: reserve account {pct}% of the adjusted pool balance as of the cutoff date (re-based on the pool)")

    with reading("wal"):
        names = [c["name"] for c in f.get("classes", [])]
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in blocks[i1:]:
            if b[0] == "p":
                # The decrement tables end at the first paragraph that is not their caption or a
                # page number.
                if wal_mat and not re.match(r"(Percent of |Table of Contents|\d{1,3}$|Class )", b[1]):
                    break
                continue
            for r in b[1]:
                mm = re.fullmatch(r"Class " + CLS + r" Notes", r[0])
                if mm and len(r) == 1:
                    c = cls_name(mm.group(1))
                    cur = [n for n in names if n == c or re.fullmatch(c + r"[A-Z]", n)] or [c]
                    continue
                if cur is None:
                    continue
                if re.match(r"Distribution Date", r[0]) and len(r) > 1:
                    sp = [cell_num(x) for x in r[1:]]
                    if None not in sp:
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {cur[0]} table prints other ABS speeds")
                if re.match(r"Weighted Average Life to Call", r[0], re.I):
                    for c in cur:
                        wal_call[c] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    for c in cur:
                        wal_mat[c] = [cell_num(x) for x in r[1:]]
                    cur = None
            if wal_mat and all(n in wal_mat for n in names):
                break
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: Weighted Average Life to Call")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables: Weighted Average Life to Maturity")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
