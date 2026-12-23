#!/usr/bin/env python3
"""Read a Fifth Third Auto Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Fifth Third Auto Trust 2023-1 template, with the variants of 2013-A .. 2019-1:

* the cover's class table ("[Initial] Principal Amount | [Offered Amount] | Interest Rate | Final
  Scheduled Payment Date"); two classes may share one row ("Class A-2-A Notes Class A-2-B Notes ;
  279,000,000 279,000,000", 2014-2) or a row's amounts may run into the next class's row
  ("447,368,000 52,632,000", 2019-1): names and amounts are read in order and paired, then checked
  against the Total row;
* the summary's cut-off date ("the cut-off date for the receivables ... is the close of business on
  <date>") and the optional redemption ("has declined to 10% or less of the [initial] net pool
  balance [as of the cut-off date]");
* "Maturity and Prepayment Considerations": the ABS definition (on the original number of
  receivables), the ABS Tables' assumptions (the hypothetical pools read by header, since 2013-A
  prints Remaining / Age / Original; the assumed note rates, which are NOT the cover's; the month
  the receivables' scheduled payments commence; the assumed class sizes where they differ from the
  cover; the first payment date and payment day; the purchase (closing) date; the day counts; the
  servicing fee rate and any trust fees in dollars a month), and one "Percent of the Initial
  Outstanding Balance at Various ABS Percentages / Class X Notes" table a class ending in
  "Weighted Average Life (Years) to Call (1)" / "to Maturity (2)";
* the glossary's Target Overcollateralization Amount (x% of the net pool balance as of the cut-off
  date, or 2023-1 on: of the Adjusted Pool Balance as of the closing date), the Specified Reserve
  Account Balance (in dollars "which is approximately x% of the initial net pool balance", a share
  of the initial Net Pool Balance, or of the adjusted pool balance as of the closing date) and the
  yield supplement overcollateralization amount schedule (2023-1 on; first row = Closing Date).

    python auto_parse_fifththird.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2-A, A-2-B, B, C (hyphens may be non-breaking in the HTML).
CLS = r"([A-D](?:[-‑]\d+(?:[-‑][A-Z])?)?)"
AMT = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s.upper())


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # Page numbers ("66", "S-45") and "Table of Contents" lines can fall inside a sentence.
    T = re.sub(r"\n(?:(?:Table of Contents|S-\d+|\d{1,3})\n)+", "\n", doc.text)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Fifth Third Auto Trust (\d{4})-([A-Z0-9]+)", T)
        put("name", f"Fifth Third Auto Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"FITAT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        m = (find(r"cut-off date for the receivables[^.]{0,80}? is (?:the )?close of business on " + DATE, T)
             or find(r"\"\s*cut-off date\s*\"\s*means (?:the )?close of business on " + DATE, T))
        put("cutoff", to_date(m), "summary / glossary: cut-off date")

    with reading("cleanup_pct"):
        m = find(r"net pool balance (?:on that payment date )?has declined to " + PCT +
                 r" or less of the (?:initial net pool balance|net pool balance as of the cut-off date)", T)
        put("cleanup_pct", float(m.group(1)), "Optional Redemption: net pool balance declined to x% or less")

    with reading("abs_from_origination"):
        m = find(r"\"\s*ABS\s*,?\s*\"\s*,?\s*assumes a rate of prepayment each month which is related to the "
                 r"original number of receivables", T)
        put("abs_from_origination", bool(m), "ABS definition: relative to the original number of receivables")

    # The ABS Tables' assumptions: from their introduction to the first decrement table.
    i = T.find("ABS Tables \")")
    if i < 0:
        i = T.find("ABS Tables")
    j = T.find("Percent of the Initial Outstanding Balance", i) if i >= 0 else -1
    ex = T[i:j if j > i else i + 40000] if i >= 0 else ""

    with reading("first_dist"):
        m = find(r"payments on the notes are paid in cash on each payment date commencing " + DATE +
                 r",?\s*and on the (\d{1,2})\s?(?:st|nd|rd|th) calendar day of each subsequent month", ex)
        put("first_dist", to_date(m), "assumption: payment dates (commencing)")
        put("pay_day", int(m.group(4)), "assumption: payment dates (calendar day)")

    with reading("closing"):
        m = find(r"the notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "assumption: the notes are purchased on")

    with reading("servicing_pct"):
        m = find(r"the servicing fee rate will be " + PCT + r" per annum", ex)
        put("servicing_pct", float(m.group(1)), "assumption: servicing fee rate")

    with reading("other_fees"):
        # 2013-1 .. 2017-1: "the servicing fee rate will be 1.00% per annum and all other fees will
        # equal $0"; 2019-1: "the indenture trustee fee will be $333.33 per month, the owner trustee
        # fee will be $208.33 per month, ..."; 2013-A, 2023-1: the servicing fee alone.
        m = find(r"(?:the )?indenture trustee fee will be [^\n]*", ex)
        if find(r"all other fees will equal \$\s*0\b", ex):
            put("other_fees", 0.0, "assumption: all other fees will equal $0")
        elif m:
            fees = [num(x) for x in re.findall(MONEY + r" per month", m.group(0))]
            n_fee = len(re.findall(r"\bfee will be\b", m.group(0)))
            if not fees or len(fees) != n_fee:
                raise ValueError("trust fee bullet: a fee not stated in dollars per month")
            put("other_fees", round(sum(fees), 2), "assumption: trustee / reviewer fees, $ per month (summed)")
        else:
            rest = re.sub(r"the servicing fee rate will be [^\n]*", "", ex)
            rest = rest[:rest.find("The ABS Tables were created")] if "The ABS Tables were created" in rest else rest
            if re.search(r"\b(?:fees?|expenses?)\b", rest, re.I):
                raise ValueError("assumptions name a fee other than the servicing fee")
            put("other_fees", 0.0, "assumptions name only the servicing fee")

    with reading("pay_month"):
        # "each scheduled payment on the receivables is made on the last day of each month commencing
        # in August 2023" (2014-3: "commencing in October 31, 2014").
        m = find(r"each scheduled payment on the receivables is made on the last day of each month commencing in "
                 + MON + r"\s+(?:\d{1,2},\s*)?(\d{4})", ex)
        pay_month = month_key(m.group(1), m.group(2))

    rates: dict[str, float] = {}
    with reading("rates"):
        m = find(r"interest accrues on the notes at the following per annum coupon rates: ([^\n]*)", ex)
        for mm in re.finditer(r"Class " + CLS + r" notes,\s*" + PCT, m.group(1), re.I):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))
        # 2014-2: "each class comprising the Class A-2 notes, 0.66%".
        for mm in re.finditer(r"each class comprising the Class " + CLS + r" notes,\s*" + PCT, m.group(1), re.I):
            rates.setdefault("@" + cls_name(mm.group(1)), float(mm.group(2)))

    days: dict[str, str] = {}
    with reading("day_counts"):
        m = find(r"(the Class [^\n]{0,200}?) will be paid interest on the basis of the actual number of days", ex)
        for c in re.findall(r"Class " + CLS + r" notes", m.group(1), re.I):
            days[cls_name(c)] = "Actual/360"

    with reading("classes"):
        bal: dict[str, float] = {}
        names: list[str] = []
        amts: list[float] = []
        total = None
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            if not (any(re.match(r"(?:Initial )?Principal Amount", c) for c in rows[0])
                    and any(re.match(r"Interest Rate", c) for c in rows[0])):
                continue
            for r in rows[1:]:
                if re.match(r"Total", r[0]):
                    mm = re.search(AMT, " ".join(r[1:2]))
                    total = num(mm.group(0)) if mm else None
                    break
                ns = re.findall(r"Class " + CLS + r" Notes", r[0])
                if not ns:
                    continue
                names += [cls_name(x) for x in ns]
                # The row's first cell with amounts is the (initial) principal amount column.
                for c in r[1:]:
                    xs = re.findall(AMT, c)
                    if xs:
                        amts += [num(x) for x in xs]
                        break
            break
        if not names or len(names) != len(amts):
            raise ValueError(f"cover class table: {len(names)} classes, {len(amts)} amounts")
        if total is None or abs(sum(amts) - total) > 0.5:
            raise ValueError("cover class amounts do not add to the Total row")
        bal = dict(zip(names, amts))
        # 2023-1: "except that the original principal amount of the Class A-2-A Notes is $309,900,000
        # and the original principal amount of the Class A-2-B Notes is $309,900,000".
        assumed = {cls_name(mm.group(1)): num(mm.group(2)) for mm in re.finditer(
            r"original principal amount of the Class " + CLS + r" Notes is " + MONEY, ex, re.I)}
        if assumed:
            if abs(sum(assumed.values()) - sum(bal[c] for c in assumed)) > 0.5:
                raise ValueError("assumed class sizes do not add to the cover's for those classes")
            bal.update(assumed)
        ratably = find(r"to the Class A-2-A notes and Class A-2-B notes, ratably", T)
        classes = []
        for c in names:
            rate = rates.get(c)
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if rate is None and g:
                rate = rates.get("@" + g.group(1))
            if rate is None:
                raise ValueError(f"no assumed rate for Class {c}")
            e = {"name": c, "balance": bal[c], "rate": rate, "dayCount": days.get(c, "30/360")}
            if c.startswith("A"):
                e["interest_group"] = "A"  # Class A interest is paid pro rata, same priority
            if g:
                if not ratably:
                    raise ValueError("Class A-2 split without the ratably principal sentence")
                e["principal_group"] = g.group(1)
            classes.append(e)
        put("classes", classes, "cover class table / assumed sizes; assumed rates and day counts (ABS Tables)")

    with reading("replines"):
        lines: list = []
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            head = b[1][0]
            if not (head and head[0] == "Pool" and any("Remaining Term" in c for c in head)):
                continue
            col = lambda rx: next(k for k, c in enumerate(head) if re.search(rx, c))
            cb, ca = col(r"Principal Balance"), col(r"Coupon")
            co, cr = col(r"Original Term"), col(r"Remaining Term")
            cg = next((k for k, c in enumerate(head) if re.search(r"Average Age", c)), None)
            tot = None
            for r in b[1][1:]:
                if re.match(r"Total", r[0]):
                    tot = cell_num(r[1]) if len(r) > 1 else None
                    continue
                if len(r) < len(head) or not re.fullmatch(r"\d+", r[0]):
                    continue
                v, apr, orig, rem = cell_num(r[cb]), cell_num(r[ca]), cell_num(r[co]), cell_num(r[cr])
                if None in (v, apr, orig, rem):
                    raise ValueError(f"hypothetical pool {r[0]} unreadable")
                if cg is not None and cell_num(r[cg]) is not None and int(orig) - int(rem) != int(cell_num(r[cg])):
                    refuse.append(f"hypothetical pool {r[0]}: original - remaining != age")
                if v > 0:
                    lines.append([v, apr, pay_month, int(orig), int(rem)])
            if tot is not None and abs(tot - sum(x[0] for x in lines)) > 0.005:
                raise ValueError("hypothetical pools do not add to their printed Total")
        if not lines:
            raise ValueError("no hypothetical pool table")
        put("replines", lines, "hypothetical pools (payments commence in the assumption's month)")
    pool = sum(x[0] for x in f.get("replines", []))

    with reading("ysoc"):
        ysoc: list = []
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            if not (rows and len(rows[0]) >= 2 and re.match(r"Payment Date", rows[0][0])
                    and re.search(r"Yield Supplement Overcollateralization Amount", rows[0][1], re.I)):
                continue
            for r in rows[1:]:
                if len(r) < 2 or cell_num(r[1]) is None:
                    continue
                v = cell_num(r[1])
                if re.match(r"Closing Date", r[0]):
                    # Keyed to the month before the first payment (signatures: VALET-2023-1).
                    fd = dt.date.fromisoformat(f["first_dist"])
                    pm = dt.date(fd.year - (fd.month == 1), (fd.month - 2) % 12 + 1, 1)
                    ysoc.append([pm.strftime("%Y-%m"), v])
                    continue
                mm = re.match(MON + r"\s+(?:\d{1,2},\s*)?(\d{4})", r[0])
                if mm:
                    ysoc.append([month_key(mm.group(1), mm.group(2)), v])
        if ysoc:
            put("ysoc", ysoc, "yield supplement overcollateralization amount schedule (first row: Closing Date)")
        elif find(r"yield supplement overcollateralization amount", T) and find(
                r"\"\s*Adjusted Pool Balance\s*\"\s*means", T):
            refuse.append("a yield supplement overcollateralization amount whose schedule this parser could not read")
    y0 = f["ysoc"][0][1] if f.get("ysoc") else 0.0

    with reading("oc_target_pct"):
        m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*means, for any payment date, " + PCT +
                 r" of (?:the )?(net pool balance as of the cut-off date|Adjusted Pool Balance as of the closing date)\.", T)
        put("oc_target_pct", float(m.group(1)), "glossary: Target Overcollateralization Amount")
        put("oc_base", "initial", f"glossary: Target Overcollateralization Amount ({m.group(2)})")
        if "Adjusted" in m.group(2) and not f.get("ysoc"):
            raise ValueError("OC target on the Adjusted Pool Balance with no YSOC schedule")

    with reading("reserve_pct_cutoff"):
        m = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means " + MONEY +
                 r",? which is approximately " + PCT + r" of the initial net pool balance", T)
        if m:
            put("reserve_pct_cutoff", num(m.group(1)) / pool * 100,
                f"glossary: Specified Reserve Account Balance ${m.group(1)} (~{m.group(2)}% of the initial net pool balance)")
        else:
            m = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means an amount equal to (at least )?" + PCT +
                     r" of (the initial Net Pool Balance|adjusted pool balance of the receivables as of the closing date)", T)
            pct = float(m.group(2))
            if m.group(3).startswith("adjusted"):
                # Re-based on the pool: pct x (pool - Closing Date YSOC) / pool. Checked against the
                # summary's "a reserve account with an initial deposit of at least $X".
                adj = pool - y0
                mm = find(r"reserve account with an initial deposit of (?:at least )?" + MONEY, T)
                if not mm or abs(num(mm.group(1)) - round(adj * pct / 100, 2)) > 1.0:
                    raise ValueError("reserve on the adjusted pool does not match the summary's initial deposit")
                put("reserve_pct_cutoff", pct * adj / pool,
                    f"glossary: Specified Reserve Account Balance {pct}% of the adjusted pool balance as of the closing date (re-based on the pool)")
            else:
                put("reserve_pct_cutoff", pct, "glossary: Specified Reserve Account Balance (% of the initial Net Pool Balance)")

    with reading("wal"):
        wal_call, wal_mat, speeds, cur, armed = {}, {}, None, None, False
        for b in doc.blocks:
            if b[0] == "p":
                if "Percent of the Initial Outstanding Balance at Various ABS Percentages" in b[1]:
                    armed, cur = True, None
                if armed:
                    cs = re.findall(r"Class " + CLS + r" Notes", b[1])
                    if cs:
                        cur = [cls_name(x) for x in cs]
                        armed = False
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
                            refuse.append(f"Class {'/'.join(cur)} table prints other ABS speeds")
                if re.match(r"Weighted Average Life \(Years\) to Call", r[0], re.I):
                    for c in cur:
                        wal_call[c] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life \(Years\) to Maturity", r[0], re.I):
                    for c in cur:
                        wal_mat[c] = [cell_num(x) for x in r[1:]]
            if cur[-1] in wal_mat:
                cur = None
        # One "Class A-2 Notes" table for the pro rata A-2-A and A-2-B: each gets its WALs.
        groups = {c["principal_group"] for c in f.get("classes", []) if "principal_group" in c}
        for w in (wal_call, wal_mat):
            for g in groups:
                if g in w:
                    for c in f["classes"]:
                        if c.get("principal_group") == g:
                            w.setdefault(c["name"], w[g])
                    del w[g]
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: to Call (1)")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables: to Maturity (2)")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
