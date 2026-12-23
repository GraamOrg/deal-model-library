#!/usr/bin/env python3
"""Read a Harley-Davidson Motorcycle Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Harley-Davidson Motorcycle Trust 2025-A template:

* the summary: "Cutoff Date <date>.", the optional redemption ("the pool balance ... is less than
  x% of the pool balance as of the cutoff date / initial pool balance"), the servicing fee ("1/12th
  of x% of the pool balance"), the day counts ("interest on the Class A-1 notes and on the Class
  A-2b notes ... based on the actual days elapsed ... and a 360-day year"), the principal order
  (sequential, "pro rata between the Class A-2a notes and the Class A-2b notes"), the
  overcollateralization target amount ("x% of the initial adjusted pool balance") and the reserve
  fund required amount ("the lesser of (x) x% of the initial adjusted pool balance and (y) the
  aggregate outstanding principal amount of the notes");
* "Weighted Average Lives of the Notes": the ABS definition (on the original number of contracts),
  the bullets the ABS Tables were prepared on (initial pool balance, the receivables' first payment
  month, the payment day and first payment date, class sizes, assumed note rates and SOFR, closing
  date, "all fees and expenses, other than the servicing fee, are equal to zero"), the yield
  supplement overcollateralization amount schedule (two Payment Date / Amount column pairs side by
  side, "Closing Date" first), the hypothetical pools ("Pool | Outstanding Principal Balance |
  Contract Rate | Original Term | Remaining Term") and one table a class ("Class A-1 Notes",
  "Class A-2a Notes and Class A-2b Notes", continued on the next page under the same caption),
  ending in "Weighted Average Life to Call / to Maturity (years)".

    python auto_parse_harley.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

CLS = r"([A-Z](?:[-‑]\d+[a-z]?)?)"
MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
ORD = {"1st": 1, "15th": 15}


def cls_name(s: str) -> str:
    return re.sub(r"[-‑\s]", "", s).upper()


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # Page numbers ("70", "S-45") and "TABLE OF CONTENTS" lines can fall inside a sentence.
    T = re.sub(r"\n(?:(?:TABLE OF CONTENTS|Table of Contents|S-\d+|\d{1,3}|[ivx]+)\n)+", "\n", doc.text)
    T = T.replace("blacklining:none; ", "")
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []
    blocks = doc.blocks

    with reading("name"):
        m = find(r"Harley-Davidson Motorcycle Trust (\d{4})-([A-Z0-9]+)", T)
        put("name", f"Harley-Davidson Motorcycle Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"HDMOT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        m = find(r"\nCutoff Date\s*(?:;\s*)?" + DATE, T)
        put("cutoff", to_date(m), "summary: Cutoff Date")

    with reading("cleanup_pct"):
        m = find(r"option to purchase all of the (?:outstanding )?contracts[^.]{0,80}? on any payment date on which the "
                 r"pool balance[^.]{0,60}? is less than " + PCT + r" of the (?:pool balance as of the cutoff date|initial pool balance)", T)
        put("cleanup_pct", float(m.group(1)), "summary: Optional Redemption (pool balance less than x% of the initial pool balance)")

    with reading("servicing_pct"):
        m = find(r"monthly servicing fee equal to 1/12\s*(?:th)? of " + PCT + r" of the pool balance", T)
        put("servicing_pct", float(m.group(1)), "summary: Servicing Fees (1/12th of x% of the pool balance)")

    # The ABS Tables' assumptions: the bullets after "prepared on the assumption that".
    i0 = next((i for i, b in enumerate(blocks) if b[0] == "p" and re.search(
        r"ABS Tables have been prepared on the assumptions? that", b[1])), None)
    i1 = next((i for i in range(i0 + 1, len(blocks)) if blocks[i][0] == "t" and re.match(
        r"Class [A-Z]", blocks[i][1][0][0]) and any(re.match(r"Payment Dates?", r[0]) for r in blocks[i][1][:4])), None) \
        if i0 is not None else None
    if i0 is None or i1 is None:
        f["_unread"]["assumptions"] = "the ABS Tables' assumptions / first decrement table not found"
        i0 = i1 = len(blocks)
    ex = re.sub(r"\n(?:(?:TABLE OF CONTENTS|\d{1,3}|•)\n)+", "\n",
                "\n".join(b[1] for b in blocks[i0 + 1:i1] if b[0] == "p")).replace("blacklining:none; ", "")

    with reading("abs_from_origination"):
        m = find(r"\(\s*\"?ABS\"?\s*\)\s*assumes a rate of prepayment each month relative to the original number of contracts", T)
        if not m:
            raise ValueError("ABS definition (original number of contracts) not found")
        put("abs_from_origination", True, "ABS definition: relative to the original number of contracts")

    with reading("first_dist"):
        m = find(r"each payment date is assumed to be the (\d{1,2})(?:st|nd|rd|th) day of each month[^;]{0,60}?with a "
                 r"first payment date of " + DATE, ex)
        put("pay_day", int(m.group(1)), "assumption: payment dates")
        put("first_dist", dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))).isoformat(),
            "assumption: first payment date")

    with reading("closing"):
        m = find(r"the notes are purchased on a closing date of " + DATE, ex)
        put("closing", to_date(m), "assumption: closing date")

    with reading("other_fees"):
        m = find(r"all fees and expenses, other than the servicing fee, are equal to zero", ex)
        if not m:
            raise ValueError("no assumption on fees other than the servicing fee")
        put("other_fees", 0, "assumption: all fees and expenses, other than the servicing fee, are equal to zero")

    with reading("classes"):
        days: dict[str, str] = {}
        m = find(r"pay interest on (the Class [^.]{0,120}?) on each payment date based on the actual days elapsed", T)
        for c in re.findall(r"Class " + CLS + r" notes", m.group(1)):
            days[cls_name(c)] = "Actual/360"
        if not find(r"pay interest on the remaining classes of notes on each payment date based on a 360-day year "
                    r"consisting of twelve 30-day months", T):
            raise ValueError("30/360 sentence for the remaining classes not found")
        bal: dict[str, float] = {}
        m = find(r"the initial principal amount of (the Class [^;]*);", ex)
        for mm in re.finditer(r"Class " + CLS + r" notes is " + MONEY, m.group(1)):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
        # "30-day average SOFR is 4.35068% per annum and remains constant" (2023-B on), "... is 0.29%
        # per annum" (2022-A, 2023-A): one level for every period either way.
        sofr = find(r"30-day average SOFR is " + PCT + r" per annum(?: and remains constant)?\s*[;,.]", ex)
        rates: dict[str, float] = {}
        m = find(r"the interest rate for (the Class [^;]*);", ex)
        for mm in re.finditer(r"Class " + CLS + r" notes is (30-day average SOFR \+ )?" + PCT + r" per annum", m.group(1)):
            r = float(mm.group(3))
            if mm.group(2):
                if not sofr:
                    refuse.append(f"Class {mm.group(1)} floats with no assumed SOFR")
                    continue
                r = round(float(sofr.group(1)) + r, 6)
            rates[cls_name(mm.group(1))] = r
        prorata = find(r"pro rata between the Class A-2a notes and the Class A-2b notes", T)
        classes = []
        for c, b in bal.items():
            e = {"name": c, "balance": b, "rate": rates[c], "dayCount": days.get(c, "30/360"),
                 "interest_group": "A"}  # interest on all classes concurrently and pro rata
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                if not prorata:
                    refuse.append(f"Class {c} split without the pro rata principal sentence")
                e["principal_group"] = g.group(1)
            classes.append(e)
        if not find(r"Interest payments on all (?:of )?the notes will have the same priority", T):
            refuse.append("interest not stated pro rata across all classes")
        put("classes", classes, "assumptions: class sizes and interest rates (SOFR as assumed); summary: day counts")

    with reading("replines"):
        m = find(r"each scheduled monthly payment on each contract is scheduled to be made and is made on the last day "
                 r"of each month commencing in " + MON + r",? (\d{4})", ex)
        first = month_key(m.group(1), m.group(2))
        lines = []
        for b in blocks[i0 + 1:i1]:
            if b[0] != "t":
                continue
            head = " ".join(b[1][0])
            if not (re.match(r"Pool", head) and "Original Term" in head and "Remaining Term" in head):
                continue
            for r in b[1][1:]:
                if len(r) < 5 or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, orig, rem = (cell_num(x) for x in r[1:5])
                if None in (balv, apr, orig, rem):
                    raise ValueError(f"pool {r[0]} unreadable: {r}")
                if balv <= 0:
                    continue
                lines.append([balv, apr, first, int(orig), int(rem)])
        if not lines:
            raise ValueError("no hypothetical pool table")
        mm = find(r"the initial pool balance is " + MONEY, ex)
        if mm and abs(num(mm.group(1)) - sum(x[0] for x in lines)) > 0.02:
            refuse.append("hypothetical pools do not add to the assumed initial pool balance")
        put("replines", lines, "hypothetical pools (first payment: the assumption's commencing month)")

    with reading("ysoc"):
        ys = []
        for b in blocks[i0 + 1:i1]:
            if b[0] != "t" or not (re.match(r"Payment Date", b[1][0][0]) and len(b[1][0]) > 1
                                   and re.search(r"Yield Supplement Overcollateralization Amount", b[1][0][1])):
                continue
            k = len(b[1][0])
            for r in b[1][1:]:
                for j in range(0, len(r) - 1, 2):
                    d, v = r[j], cell_num(r[j + 1])
                    if v is None:
                        continue
                    if re.match(r"Closing Date", d):
                        ys.append([f["closing"][:7], v])
                    else:
                        mm = re.match(MON + r"\s+\d{1,2},\s*(\d{4})", d)
                        if mm:
                            ys.append([month_key(mm.group(1), mm.group(2)), v])
        # The pairs run down the first column then the second: closing first, then by month.
        ys = ys[:1] + sorted(ys[1:]) if ys else ys
        if not ys and find(r"yield supplement overcollateralization amount schedule", ex):
            raise ValueError("a YSOC schedule this parser could not read")
        if ys:
            if len({m for m, _ in ys[1:]}) != len(ys) - 1:
                raise ValueError("YSOC schedule repeats a month")
            if not find(r"the required rate is assumed to be " + PCT, ex):
                refuse.append("YSOC schedule without a single assumed required rate")
            mm = find(r"yield supplement overcollateralization amount on the closing date will be equal to " + MONEY, T)
            if mm and abs(num(mm.group(1)) - ys[0][1]) > 0.005:
                refuse.append("YSOC schedule's Closing Date row differs from the summary's")
            put("ysoc", ys, "yield supplement overcollateralization amount schedule (first row: Closing Date)")

    def on_base(pct: float, base: str) -> float:
        """x% of the initial pool balance, or of the initial ADJUSTED pool balance (the pool less
        the closing date YSOC) re-based on the cut-off pool, the builder's base."""
        if base.startswith("initial adjusted"):
            if not f.get("ysoc"):
                raise ValueError("a share of the initial adjusted pool balance with no YSOC schedule")
            pool = sum(x[0] for x in f["replines"])
            return pct * (pool - f["ysoc"][0][1]) / pool
        return pct

    BASE = r"(initial adjusted pool balance|initial pool balance)"

    with reading("oc_target_pct"):
        m = find(r"overcollateralization target amount for any payment date will be " + PCT + r" of the " + BASE, T)
        put("oc_target_pct", float(m.group(1)), f"summary: overcollateralization target amount (x% of the {m.group(2)})")
        # With a YSOC the builder's initial base is already the adjusted pool (pool - closing YSOC).
        if m.group(2).startswith("initial adjusted") and not f.get("ysoc"):
            raise ValueError("OC target on the initial adjusted pool balance with no YSOC schedule")
        if f.get("ysoc") and not m.group(2).startswith("initial adjusted"):
            raise ValueError("OC target on the initial pool balance on a YSOC deal")
        put("oc_base", "initial", f"summary: the target is a share of the {m.group(2)}")

    with reading("reserve_pct_cutoff"):
        m = find(r"amount required to be on deposit in the reserve fund on each payment date will equal the lesser of "
                 r"\(x\) " + PCT + r" of the " + BASE + r" and \(y\) the aggregate outstanding principal "
                 r"amount of the notes", T)
        pct = float(m.group(1))
        put("reserve_pct_cutoff", on_base(pct, m.group(2)),
            f"summary: reserve fund required amount {pct}% of the {m.group(2)} (re-based on the cut-off pool)")

    with reading("wal"):
        names = [c["name"] for c in f.get("classes", [])]
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in blocks[i1:]:
            if b[0] != "t":
                continue
            for r in b[1]:
                mm = re.fullmatch(r"Class " + CLS + r" Notes(?: and Class " + CLS + r" Notes)?", r[0]) if len(r) == 1 else None
                if mm:
                    cur = [cls_name(x) for x in mm.groups() if x]
                    continue
                if cur is None:
                    continue
                if re.match(r"Payment Dates?", r[0]):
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
            if names and all(n in wal_mat for n in names):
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
