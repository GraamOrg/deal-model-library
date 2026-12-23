#!/usr/bin/env python3
"""Read a California Republic Auto Receivables Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: BeautifulSoup + regular expressions, no model.

Written to the CRART 2018-1 template; the shelf (2013-2 .. 2018-1, Mechanics Bank / California
Republic Bank) prints the same pieces in the same words every year:

* "Weighted Average Lives of the Notes": the ABS definition ("related to the original number of
  receivables"), the bulleted assumptions ("were prepared using the following assumptions"): the
  hypothetical pools ("Pool ; Remaining Principal Balance ; Weighted Average Contract Rate ;
  Weighted Average Remaining Term ... ; Weighted Average Original Term ..." - remaining BEFORE
  original), the assumed note rates ("interest accrues on the Notes at the following per annum
  coupon rates: Class A-1 Notes, 2.45%; ..."), the receivables' first payment month, the Payment
  Dates, the purchase (closing) date, the day counts and the fees ("the Servicing Fee rate will be
  1.00% per annum, the Backup Servicing Fee will be $4,500 per month, the Indenture Trustee fee
  ..."; 2013-2 .. 2014-2: "the Backup Servicing Fee will be 0.01% per annum and all other fees and
  expenses are equal to $0.00 per annum");
* the decrement tables "Percent of Initial Note Principal Amount at Various ABS Percentages", two
  classes side by side ("Class A-1 Notes ; Class A-2 Notes" as the table's first row), ending in
  "Weighted Average Life to Call (years) (1)" / "to Maturity[,] (years) (2)";
* the capital structure table ("Class A-1 Notes ; 75,000,000.00 ... Overcollateralization ; ...");
* the glossary: "Cutoff Date", "Target Overcollateralization Amount" (a fixed share of the Cutoff
  Date Pool Balance), the reserve ("Reserve Account Required Amount" / "Specified Reserve Account
  Balance", $X (i.e., 0.25% of the Cutoff Date Pool Balance)) and the "Optional Purchase Right"
  (Pool Balance 10% or less of the Cutoff Date Pool Balance).

    python auto_parse_calrep.py <424b.htm> > facts.json
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

CLS = r"([A-D](?:-\d+)?)"


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"California Republic Auto Receivables Trust (\d{4})-(\d+)", T)
        put("name", f"California Republic Auto Receivables Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"CRART-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "crart", "cover")

    # The ABS Tables assumptions: from their introduction to the first decrement table.
    i = T.find("were prepared using the following assumptions")
    j = T.find("Percent of Initial Note Principal Amount at Various ABS Percentages", i + 1) if i >= 0 else -1
    ex = T[i:j if j > i else i + 20000] if i >= 0 else ""
    if not ex:
        refuse.append("not found: ABS Tables assumptions")

    with reading("abs_from_origination"):
        if find(r"assumes a rate of prepayment each month which is related to the original number of receivables", T):
            put("abs_from_origination", True, "ABS definition: related to the original number of receivables")

    with reading("cutoff"):
        m = find(r"\"\s*Cutoff Date\s*\"\s*means the close of business on " + DATE, T)
        put("cutoff", to_date(m), "glossary: Cutoff Date")

    with reading("closing"):
        m = find(r"the Notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "ABS assumptions: the Notes are purchased on")

    with reading("first_dist"):
        # "payments on the Notes are paid on the 15 th calendar day of each month commencing July 15, 2018"
        m = find(r"payments on the Notes are paid on the (\d{1,2})\s*(?:st|nd|rd|th)? calendar day of each month commencing " + DATE, ex)
        put("pay_day", int(m.group(1)), "ABS assumptions: Payment Dates")
        put("first_dist", dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))).isoformat(),
            "ABS assumptions: Payment Dates")

    first_pay = None
    with reading("first scheduled payment month"):
        m = find(r"each scheduled payment on the Receivables is made on the last day of each month commencing in (\w+),? (\d{4})", ex)
        first_pay = f"{int(m.group(2)):04d}-{MONTHS[m.group(1).lower()]:02d}"

    with reading("fees"):
        m = find(r"the Servicing Fee rate will be " + PCT + r" per annum,?([^\n]*)", ex)
        put("servicing_pct", float(m.group(1)), "ABS assumptions: Servicing Fee rate")
        rest = m.group(2)
        bm = find(r"^\s*the Backup Servicing Fee will be " + PCT + r" per annum and all other fees and expenses are equal to "
                  + MONEY + r" per annum", rest)
        if bm:
            # 2013-2 .. 2014-2: the backup servicing fee is a rate on the pool, nothing else.
            put("admin_pct", float(bm.group(1)), "ABS assumptions: Backup Servicing Fee (per annum, on the pool)")
            put("other_fees", num(bm.group(2)) / 12, "ABS assumptions: all other fees and expenses")
        else:
            # "the Backup Servicing Fee will be $4,500 per month, the Indenture Trustee fee will be $625
            # per month, the Owner Trustee fee will be $291.67 per month, the Asset Representations
            # Reviewer fees will be $312.50 per month and the Administrator fees will be paid by the Servicer"
            clause = rest.split(" and the Administrator fee")[0]
            parts = re.findall(r"the ([A-Z][\w ]+?) fees? will be " + MONEY + r" per month", clause, re.I)
            left = re.sub(r"the [A-Z][\w ]+? fees? will be " + MONEY + r" per month,?", "", clause, flags=re.I).strip(" ,;")
            if not parts or left:
                raise ValueError(f"fee clause not read whole: {rest[:200]!r}")
            if " and the Administrator fee" in rest and not re.search(r"Administrator fees? (?:will be|is|are) paid by the Servicer", rest):
                raise ValueError("Administrator fee not said to be paid by the Servicer")
            put("other_fees", round(sum(num(p[1]) for p in parts), 2),
                "ABS assumptions: " + ", ".join(f"{p[0]} ${p[1]}/month" for p in parts))

    rates: dict[str, float] = {}
    with reading("assumed note rates"):
        m = find(r"interest accrues on the Notes at the following per annum coupon rates:([^\n]*)", ex)
        for r in re.finditer(r"Class " + CLS + r" Notes,? " + PCT, m.group(1)):
            rates[cls_name(r.group(1))] = float(r.group(2))
        if not rates:
            raise ValueError("no rates in the coupon bullet")

    days: dict[str, str] = {}
    with reading("day counts"):
        m = find(r"; (Class [^;\n]*?) will be paid interest based upon the actual days elapsed", ex)
        for c in re.findall(r"Class " + CLS + r" Notes", m.group(1)):
            days[cls_name(c)] = "Actual/360"
        # The bullet's second clause, after "...the actual days elapsed in the Interest Period;".
        m = find(r"; (Class [^;\n]*?) will be paid interest on the basis of a 360-day year consisting of twelve 30-day months", ex)
        for c in re.findall(r"Class " + CLS + r" Notes", m.group(1)):
            days[cls_name(c)] = "30/360"

    # Class sizes: the assumptions say the cover's; read the capital structure table (class rows
    # followed by "Overcollateralization").
    bal: dict[str, float] = {}
    with reading("class balances"):
        if not find(r"the initial principal amount of each class of Notes is equal to the initial principal amount for that "
                    r"class of Notes as set forth on the front cover", ex):
            raise ValueError("assumptions do not take the cover's class sizes")
        for b in doc.blocks:
            if b[0] != "t" or not any(r and r[0] == "Overcollateralization" for r in b[1]):
                continue
            got = {}
            for r in b[1]:
                mm = re.fullmatch(r"Class " + CLS + r" Notes", r[0]) if len(r) == 2 else None
                v = cell_num(r[1]) if mm else None
                if mm and v and v > 1e5:
                    got[cls_name(mm.group(1))] = v
            if got:
                bal = got
                break
        if not bal:
            raise ValueError("no capital structure table")

    with reading("classes"):
        classes = []
        for c, r in rates.items():
            if c not in bal or c not in days:
                raise KeyError(f"Class {c}: balance or day count")
            e = {"name": c, "balance": bal[c], "rate": r, "dayCount": days[c]}
            if c.startswith("A"):
                e["interest_group"] = "A"
            classes.append(e)
        if set(bal) != set(rates):
            raise ValueError(f"classes in the capital structure {sorted(bal)} != assumed rates {sorted(rates)}")
        if not find(r"Class A-1 Noteholders, the Class A-2 Noteholders[^.;]{0,120}?pro rata|pro rata, to the Class A-1 Noteholders", T):
            raise ValueError("Class A interest pro rata sentence not found")
        if not find(r"Prior to an Event of Default, principal payments will be applied to the Notes in sequential priority", T):
            raise ValueError("sequential principal sentence not found")
        put("classes", classes, "capital structure table; ABS assumptions rates and day counts")

    with reading("oc_target_pct"):
        m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*means, with respect to any Payment Date,? "
                 r"(?:an amount equal to )?(?:approximately )?" + PCT + r" of the Cutoff Date Pool Balance\.", T)
        put("oc_target_pct", float(m.group(1)), "glossary: Target Overcollateralization Amount (of the Cutoff Date Pool Balance)")
        put("oc_base", "initial", "glossary: Target Overcollateralization Amount is a share of the Cutoff Date Pool Balance")

    with reading("reserve_pct_cutoff"):
        m = (find(r"\"\s*Reserve Account Required Amount\s*\"\s*means, with respect to any Payment Date, the lesser of \(\w+\) "
                  + MONEY + r" \(\s*i\.e\.\s*,\s*" + PCT + r" of the Cutoff Date Pool Balance\) and \(\w+\) the Note Balance", T)
             or find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means an amount equal to (?:approximately )?()" + PCT
                     + r" of the Cutoff Date Pool Balance", T))
        put("reserve_pct_cutoff", float(m.group(2)), "glossary: reserve required amount (of the Cutoff Date Pool Balance)")

    with reading("cleanup_pct"):
        m = find(r"\"?\s*Optional Purchase Right\s*\"\s*means the Servicer's right to purchase all remaining Receivables from the "
                 r"Issu\w+(?: Entity)? on any Payment Date following the last day of a Collection Period as of which the Pool "
                 r"Balance is equal to or less than " + PCT + r" of the Cutoff Date Pool Balance", T)
        put("cleanup_pct", float(m.group(1)), "glossary: Optional Purchase Right")

    if re.search(r"yield supplement overcollateralization|pre-funding account|revolving period", T, re.I):
        refuse.append("a yield supplement OC, pre-funding account or revolving period is mentioned (not read for this shelf)")

    # Hypothetical pools.
    with reading("replines"):
        lines = []
        total = None
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            head = b[1][0]
            if not (len(head) == 5 and head[0] == "Pool" and re.match(r"Remaining Principal Balance", head[1])
                    and re.match(r"Weighted Average Contract Rate", head[2])
                    and re.match(r"Weighted Average Remaining Term", head[3])
                    and re.match(r"Weighted Average Original Term", head[4])):
                continue
            for r in b[1][1:]:
                if r[0] == "Total" and len(r) > 1:
                    total = cell_num(r[1])
                    continue
                # 2016-1 .. 2017-1: the total row is one unlabelled cell ("421,053,018.86").
                if len(r) == 1 and re.fullmatch(r"\$?\s*\d{1,3}(?:,\d{3})+\.\d\d", r[0]):
                    total = cell_num(r[0])
                    continue
                if not re.fullmatch(r"\d+", r[0]):
                    continue
                v = [cell_num(x) for x in r[1:5]]
                if len(r) < 5 or None in v:
                    raise ValueError(f"pool row {r!r}")
                if v[0] == 0:
                    continue
                lines.append([v[0], v[1], first_pay, int(v[3]), int(v[2])])
        if not lines or not first_pay:
            raise ValueError("no hypothetical pool table or first payment month")
        if total is None or abs(total - sum(x[0] for x in lines)) > 0.02:
            raise ValueError(f"pools do not add to their printed total {total}")
        put("replines", lines, "ABS assumptions pool table (remaining term printed before original)")

    # Decrement tables: first row names one or two classes, then "Payment Date ; speeds".
    wal_call, wal_mat, speeds = {}, {}, None
    with reading("ABS Tables"):
        for b in doc.blocks:
            if b[0] != "t" or not b[1]:
                continue
            head = b[1][0]
            cur = []
            for x in head:
                mm = re.fullmatch(r"Class " + CLS + r" Notes", x)
                if not mm:
                    cur = []
                    break
                cur.append(cls_name(mm.group(1)))
            if not cur or len(b[1]) < 3 or not re.match(r"Payment Date", b[1][1][0]):
                continue

            def split(cells):
                vals = [cell_num(x) for x in cells]
                n = len(vals) // len(cur)
                if n * len(cur) != len(vals):
                    raise ValueError(f"Class {'/'.join(cur)} table: {len(vals)} columns for {len(cur)} classes")
                return [vals[k * n:(k + 1) * n] for k in range(len(cur))]

            for sp in split(b[1][1][1:]):
                if speeds is None:
                    speeds = sp
                elif sp != speeds:
                    raise ValueError(f"Class {'/'.join(cur)} table prints other ABS speeds")
            for r in b[1][2:]:
                if re.match(r"Weighted Average Life to Call", r[0], re.I):
                    for c, v in zip(cur, split(r[1:])):
                        wal_call[c] = v
                if re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    for c, v in zip(cur, split(r[1:])):
                        wal_mat[c] = v
        if not speeds or not wal_call:
            raise ValueError("no decrement tables")
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: Weighted Average Life to Call")
        put("wal_maturity", wal_mat, "decrement tables: Weighted Average Life to Maturity")
        missing = [c for c in rates if c not in wal_call]
        if missing:
            refuse.append(f"no WAL rows for {', '.join(missing)}")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
