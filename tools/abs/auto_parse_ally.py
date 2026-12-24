#!/usr/bin/env python3
"""Read an Ally Auto Receivables Trust's facts off its 424(b) prospectus (EDGAR HTML). Deterministic:
no model.

Written to the Ally Auto Receivables Trust 2026-1 template:

* the cover table (Classes A-2 to A-4: "Initial Principal Balance") and the summary's sentence for
  the retained classes ("Class A-1 Notes with an initial principal balance of $..."), or the table
  under "The Notes" ("Principal Amount");
* "Weighted Average Life of the Offered Notes": the hypothetical pools (balance, APR, remaining
  term, average age), assumptions 1 to 9 (payments from a month, the assumed note rates and day
  counts, the distribution day and first distribution date, the clean-up call, the basic servicing
  fee and that all other fees are zero, the closing date);
* one "Percent of the Initial Note Principal Balance Outstanding - Class X Notes" table a class,
  ending in "Weighted Average Life (Years) to Call / to Maturity" rows;
* the reserve ("Specified Reserve Account Balance ... x% of the initial aggregate receivables
  principal balance"), the overcollateralization target amount (a percentage of the initial
  aggregate receivables principal balance) and the glossary's cutoff date and Discount Rate.

    python auto_parse_ally.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed; a printed cell that cannot be read
as a number is kept as null in its row so the other speeds keep their places.

The hypothetical pools print an average age, not an original term: the original term is the
remaining term plus the age. Ally's ABS is counted from each receivable's origination (the tables
tie only so), which the facts state as abs_from_origination.

Ally measures the pool at the "Receivables Principal Balance", the PV of the payments at the greater
of the Discount Rate and the APR; no YSOC schedule is printed. At 0.00% (2017-1 .. 2022-1, 2024-1 ..
2026-1) that is the face balance; above zero (2013-1 .. 2016-3, 2022-2 .. 2023-1) the facts give
`discount_rate` (the ABS assumption's precise rate when printed, else the glossary's) and both
hypothetical pools (discounted and non-discounted, each numbered from 1) at face.

Also reads Ally's Capital Auto Receivables Asset Trust (CARAT, EDGAR FCRT) 2016 template: A-2a / A-2b
paid pro rata under one "Class A-2 Notes" table and rate; FCRT 2016-1's OC target that steps down once
Class A-2 is paid (`oc_after_paid`). CARAT 2013-1 .. 2015-4 (revolving period) read `revolving` but stay
refused: their OC target steps UP when the revolving period ends (builder-queue/revolving-period.md). AART 2012-1 .. 2012-3 print
the discounted receivables as a "Schedule of Scheduled Payments by Month" table: `scheduled_lines`.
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
    "twenty-second twenty-third twenty-fourth twenty-fifth twenty-sixth twenty-seventh "
    "twenty-eighth".split(), 1)}
CLS = r"([A-Z](?:-\d+[a-z]?)?)"  # CARAT prints "Class A-2a Notes" / "Class A-2b Notes"


def cls_parent(c: str) -> str:
    """A2A -> A2: the class the ABS Tables' assumptions and the one decrement table name."""
    return c[:-1] if re.fullmatch(r"[A-Z]\d+[A-Z]", c) else c


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f: dict = {"_found": {}, "collateral_tags": ["auto-loan"]}

    def put(k, v, how):
        f[k] = v
        f["_found"][k] = how

    # Two shelves: Ally Auto Receivables Trust (AART) and Ally's Capital Auto Receivables Asset Trust
    # (CARAT, FCRT on EDGAR). The cover names the issuing entity first.
    hits = [(mm.start(), name, pre) for name, pre in (("Ally Auto Receivables Trust", "ALLYA"),
                                                     ("Capital Auto Receivables Asset Trust", "FCRT"))
            for mm in [re.search(name + r" \d{4}-\d+", T, re.I)] if mm]
    if not hits:
        return f
    _, trust, pre = min(hits)
    m = re.search(trust + r" (\d{4})-(\d+)", T, re.I)
    put("name", f"{trust} {m.group(1)}-{m.group(2)}", "cover")
    put("deal_id", f"{pre}-{m.group(1)}-{m.group(2)}", "cover")
    put("shelf", "ally" if pre == "ALLYA" else "carat", "cover")

    m = find(r'cutoff date\s*"?\s*means\s*' + DATE, T)
    if m:
        put("cutoff", to_date(m), "glossary: cutoff date")

    # The assumptions: from the hypothetical pool's definition to the first decrement table.
    i = T.find("hypothetical pool of receivables")
    ex = T[i:i + 40000] if i >= 0 else ""
    m = find(r"closing date occurs on " + DATE, ex)
    if m:
        put("closing", to_date(m), "assumption: closing date")
    m = find(r"distribution date is assumed to be the (\d{1,2})(?:st|nd|rd|th) day of each[^,]{0,80}?,[^.]{0,80}?"
             r"commencing " + DATE, ex)
    if m:
        put("pay_day", int(m.group(1)), "assumption: distribution dates")
        put("first_dist", dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))).isoformat(),
            "assumption: distribution dates")
    else:
        m = find(r"payments on the notes are made on the ([\w-]+) day of each month commencing in (\w+) (\d{4})", ex)
        if m and m.group(1).lower() in ORDINAL:
            day = ORDINAL[m.group(1).lower()]
            put("pay_day", day, "assumption: distribution dates")
            put("first_dist", dt.date(int(m.group(3)), MONTHS[m.group(2).lower()], day).isoformat(),
                "assumption: distribution dates")
    m = find(r"each payment on the receivables is made on the last day of each month[^.]{0,80}?commencing in "
             r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{4})", ex)
    first_pay = f"{int(m.group(2)):04d}-{MONTHS[m.group(1).lower()]:02d}" if m else None
    if first_pay is None and f.get("cutoff") and find(
            r"each payment on the receivables is made on the last day of each month", ex):
        # Before 2024 the assumption names no month; the pools are as of the cutoff date and 2024-1 ..
        # 2026-1 print "commencing in" the cutoff date's own month (February 1, 2024 -> February 2024).
        first_pay = f["cutoff"][:7]

    rates: dict[str, float] = {}
    # 2017-4 .. 2024-1 print A-2/A-3 tables for a minimum, a maximum and a base case balance, each
    # with its own assumed rates: "(z) the tables relating to the Class A-2 base case principal
    # balance and the Class A-3 base case principal balance, interest accrues on the notes at a per
    # annum fixed rate for the Class A-2 Notes of 2.83% and for the Class A-3 Notes of 3.50%". The
    # base case tables are the ones read below, so their rates come first.
    m = find(r"tables relating to the Class [^,]{0,200}?base case principal balance[^,]{0,200}?, interest accrues "
             r"on the notes at a per annum fixed rate (.{0,300}?)(?:, and none|\(|$)", ex)
    if m:
        for mm in re.finditer(r"(?:for )?the Class " + CLS + r" Notes of (\d+(?:\.\d+)?)%", m.group(1)):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))
    # (2016-1: "fixed rate for Class A-1 Notes of 0.65000%", no "the".)
    # (CARAT 2013-2 breaks it over a page: "for the Class A-4 Notes of 1.52%, for the / S-34 / Table of
    # Contents / Class B Notes of 1.91%".)
    for mm in re.finditer(r"(?:for (?:the\s+)?|the\s+)(?:S-\d+\s+Table of Contents\s+)?Class " + CLS +
                          r" Notes of (\d+(?:\.\d+)?)%", ex):
        rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))
    days: dict[str, str] = {}
    m = find(r"interest accrues on (the Class[^.]{0,400}?) on each distribution date based on the actual number of days", ex)
    if m:
        for c in re.findall(r"Class " + CLS + r" Notes", m.group(1)):
            days[cls_name(c)] = "Actual/360"
    m = find(r"interest accrues on (the Class[^.]{0,600}?) on each distribution date based on a 360-day year consisting of twelve 30-day months", ex)
    if m:
        seg = m.group(1).split("interest accrues on")[-1]
        for c in re.findall(r"Class " + CLS + r" Notes", seg):
            days.setdefault(cls_name(c), "30/360")

    # 2024 prints "of the Aggregate Receivables Face Amount as of the first day of that monthly
    # period": the face amount is the pool balance when the Discount Rate is 0.00% (refused otherwise).
    m = find(r"basic servicing fee is paid monthly and equals " + PCT +
             r"(?: of the (?:Pool Balance|Aggregate Receivables Face Amount|aggregate receivables principal balance"
             r"|aggregate outstanding principal balance of the receivables)| per annum)", ex)
    # (2013-1 .. 2019-2: "equals 1.00% per annum", the base being the pool balance per "Servicing Fees".)
    if m:
        put("servicing_pct", float(m.group(1)), "assumption: basic servicing fee")
    if find(r"all\s+other fees(?:, expenses and indemnities| and expenses) are equal to zero", ex):
        put("other_fees", 0, "assumption: all other fees zero")
    m = find(r"its (\d+(?:\.\d+)?)% clean-up call option", ex) or find(r"its (\d+(?:\.\d+)?)% clean-up call option", T)
    if m:
        put("cleanup_pct", float(m.group(1)), "assumption: clean-up call")

    # (CARAT 2013-1 .. 2015-4: 'The " Specified Reserve Account Balance " will generally be the lesser of 0.50%
    # of the initial aggregate receivables principal balance and the aggregate principal balance of the notes,
    # although during the revolving period ... will increase by ... the approximate negative carry': zero
    # while purchases keep the pool at the notes plus the OC target, which the builder requires.)
    m = find(r'Specified Reserve Account Balance\s*"?\s*will (?:generally )?be the lesser of (?:at least )?' + PCT +
             r" of the initial aggregate\s+(?:\d+\s+Table of Contents\s+)?receivables principal balance", T)
    # (FCRT 2016-1 breaks the sentence over a page: "... the lesser of 0.50% of the initial aggregate
    # / 81 / Table of Contents / receivables principal balance and the aggregate principal balance of the notes".)
    if m:
        put("reserve_pct_cutoff", float(m.group(1)), "credit enhancement: reserve account")
    step = find(r"on or prior to the distribution date on which the Class " + CLS + r" Notes are paid in full, the "
                r"overcollateralization target amount will be " + PCT + r" of the initial aggregate receivables "
                r"principal balance\. For each distribution date after the distribution date on which the Class "
                r"[A-Z](?:-\d+[a-z]?)? Notes are paid in full, the overcollateralization target amount will be " + PCT, T)
    m = find(r"overcollateralization target amount\s*\"?\s*will be " + PCT + r" of the initial aggregate receivables principal balance", T)
    if step:
        # FCRT 2016-1: 5.00% through the distribution date the Class A-2 Notes are paid in full, 3.00% after.
        put("oc_target_pct", float(step.group(2)), "overcollateralization target amount (until a class is paid)")
        put("oc_base", "initial", "overcollateralization target amount")
        put("oc_after_paid", {"class": cls_name(step.group(1)), "pct": float(step.group(3))},
            "overcollateralization target amount (after the class is paid)")
    elif m:
        put("oc_target_pct", float(m.group(1)), "overcollateralization target amount")
        put("oc_base", "initial", "overcollateralization target amount")
    # CARAT 2013-1 .. 2015-4: "The \"revolving period\" consists of the monthly periods from September
    # 2015 through September 2016" and "During the revolving period, the issuing entity will distribute
    # available funds in the following order of priority" (the trust's own waterfall; 2016 deals only
    # cite prior trusts' revolving periods in the static pool annex).
    m = find(r'The\s*"\s*revolving period\s*"\s*consists of the monthly periods from (\w+ \d{4}) through (\w+)'
             r'\s+(?:S?-?\d+\s+Table of Contents\s+)?(\d{4})', T)  # 2013-1: a page break before the year
    if m and find(r"During the revolving period, the issuing entity will distribute available funds", T):
        # The purchases: 'Each "subsequent hypothetical pool of receivables" ... Accordingly, each subsequent
        # pool is assumed to have an annual percentage rate of 8.60%, original term to maturity of 69 months
        # and an age of one month.'
        sub = find(r"each subsequent pool is assumed to have an annual percentage rate of " + PCT +
                   r", original term to maturity of (\d+) months and an age of (\w+) months?", ex)
        words = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
        age = sub and (int(sub.group(3)) if sub.group(3).isdigit() else words.get(sub.group(3).lower()))
        if sub and age is not None and m.group(2).lower() in MONTHS:
            put("revolving", {"end": f"{int(m.group(3)):04d}-{MONTHS[m.group(2).lower()]:02d}",
                              "apr": float(sub.group(1)), "term": int(sub.group(2)), "age": age},
                'summary: "revolving period" monthly periods; assumptions: each subsequent pool')
            # Every CARAT revolving deal steps the OC target up when the revolving period ends: "The
            # Overcollateralization Target Amount will be 0.75% of the initial aggregate receivables principal
            # balance during the revolving period. The Overcollateralization Target Amount will be 2.25% of the
            # initial aggregate receivables principal balance during the amortization period." The
            # "Principal Distributable Amount" pays the notes down to the pool less that target, so excess
            # interest turbos up to the second share. The builder runs one share in both periods.
            two = find(r"overcollateralization target amount will be " + PCT + r" of the initial aggregate receivables "
                       r"principal balance during the revolving period\. The overcollateralization target amount will "
                       r"be " + PCT + r" of the initial aggregate receivables principal balance during the amortization "
                       r"period", T)
            if two:
                put("oc_target_pct", float(two.group(1)), "overcollateralization target amount (revolving period)")
                f["revolving"]["oc_target_pct_after"] = float(two.group(2))
                if float(two.group(2)) != float(two.group(1)):
                    f["_refuse"] = ("OC target steps from " + two.group(1) + "% to " + two.group(2) + "% of the initial "
                                    "pool when the revolving period ends: builder-queue/revolving-period.md")
        else:
            f["_refuse"] = (f"revolving period {m.group(1)} through {m.group(2)} {m.group(3)}: the subsequent "
                            "pools' assumption not read")
    # The pool is the "Receivables Principal Balance": the PV of the payments "at the greater of the
    # Discount Rate or the APR". 2022-3, 2023-1 print the ABS assumption's precise rate ("each remaining
    # payment on the receivables in the hypothetical pool of discounted receivables is discounted at a
    # discount rate of 7.5410117029431%"); else the glossary's "\"Discount Rate\" means 3.00% per annum."
    m = find(r"hypothetical pool of discounted receivables is discounted at a discount rate of (\d+(?:\.\d+)?)%", ex)
    g = find(r'Discount Rate\s*"?\s*means ' + PCT + r" per annum", T)
    if m and float(m.group(1)) > 0:
        put("discount_rate", float(m.group(1)), "assumption: discount rate of the discounted hypothetical pool")
    elif g and float(g.group(1)) > 0:
        put("discount_rate", float(g.group(1)), "glossary: Discount Rate")
    # 2012-1 .. 2012-3 give no hypothetical pools for the discounted receivables: 'The "hypothetical pool
    # of discounted receivables" is a pool of uniform receivables with aggregate remaining payments in
    # each month ... equal to those of the receivables ...', printed as a "Schedule of Scheduled Payments
    # by Month: Receivables Requiring Discounting" table. Only the non-discounted pools are replines.
    if find(r'hypothetical pool of discounted receivables\s*"?\s*is a pool of uniform receivables with aggregate '
            r"remaining payments in each month", T):
        if True:  # scheduled_lines
            # "The initial aggregate present value of these remaining payments, using a discount rate of
            # 3.50% per annum to discount the receivables, is equal to $693,010,198.16." and assumption 4,
            # "each discounted receivable has been outstanding for 10 months". The table: "Monthly Period ;
            # Principal ; Interest ; Total Scheduled Payments", "May 2012 ; 15,352,171.05 ; 557,042.50 ;
            # 15,909,213.55", ..., "April 2018 and thereafter ; - ; - ; -".
            pvm = find(r"present value of these remaining payments, using a discount rate of " + PCT +
                       r" per annum to discount the receivables, is equal to " + MONEY, T)
            agem = find(r"each discounted receivable has been outstanding for (\d+) months", ex)
            pays, first_month = [], None
            for b in doc.blocks:
                if b[0] != "t" or not b[1] or not re.match(r"Monthly Period ; Principal ; Interest ; Total Scheduled"
                                                           r" Payments", " ; ".join(b[1][0])):
                    continue
                for r in b[1][1:]:
                    mm = re.fullmatch(r"(January|February|March|April|May|June|July|August|September|October|"
                                      r"November|December) (\d{4})", r[0].strip())
                    if not mm or len(r) < 4:
                        continue
                    v = cell_num(r[3])
                    if v is None:
                        pays = []
                        break
                    if first_month is None:
                        first_month = f"{int(mm.group(2)):04d}-{MONTHS[mm.group(1).lower()]:02d}"
                    pays.append(v)
                break
            if pvm and agem and pays:
                put("scheduled_lines", [{"payments": pays, "first_month": first_month,
                                         "rate": float(pvm.group(1)), "age": int(agem.group(1)),
                                         "pv": num(pvm.group(2))}],
                    "Schedule of Scheduled Payments by Month: Receivables Requiring Discounting; PV and rate "
                    "from its definition; age from the assumptions")
            else:
                f.setdefault("_unread", {})["scheduled_lines"] = ("schedule table, its present value sentence or the "
                                                   "'outstanding for N months' assumption not found")
        # These deals print no "all other fees ... are equal to zero" bullet: the numbered assumptions
        # ("the following assumptions have been used ... no event of default occurs") name no fee but
        # the basic servicing fee, so the tables assume no other.
        if "other_fees" not in f and "servicing_pct" in f:
            a = find(r"the following assumptions have been used in preparing the tables below:(.{0,4000}?)"
                     r"no event of default occurs", ex)
            if a and len(re.findall(r"\bfees?\b", a.group(1))) == len(re.findall(r"basic servicing fee", a.group(1))):
                put("other_fees", 0, "assumptions: none but the basic servicing fee")

    # Class balances: cover / "The Notes" tables (a row of "Class X Notes" headers, then a row of
    # amounts), then the summary's sentences for the classes not offered.
    bal: dict[str, float] = {}
    for b in doc.blocks:
        if b[0] != "t":
            continue
        hdr = None
        for r in b[1]:
            # 2013-2's cover drops "Class" under a spanning "Class A-2 Notes": "A-2a Notes ; A-2b Notes ;
            # Class A-3 Notes ; Class A-4 Notes".
            hs = [re.search(r"Class " + CLS + r" Notes", c) or re.match(r"([A-Z]-\d+[a-z]) Notes", c) for c in r]
            # CARAT 2013-3, 2014-1, 2015-1 print the split under its parent on a row of its own: "Class A-1
            # Notes ; Class A-2 Notes ; ... ; Class D Notes" then "A-1a Notes ; A-1b Notes" (2014-1: "Class
            # A-1 ; Class A-2 Notes ; ..."), then the eight amounts: the split replaces its parent.
            if len(r) >= 3 and hs[0] is None and all(hs[1:]) and re.fullmatch(r"Class [A-Z]-\d+", r[0].strip()):
                hs[0] = re.match(r"Class ([A-Z]-\d+)", r[0].strip())
            sub = [cls_name(h.group(1)) for h in hs if h]
            if (hdr and len(sub) >= 2 and len(sub) == len(r) and len({cls_parent(c) for c in sub}) == 1
                    and all(cls_parent(c) != c for c in sub) and cls_parent(sub[0]) in hdr):
                k = hdr.index(cls_parent(sub[0]))
                hdr = hdr[:k] + sub + hdr[k + 1:]
                continue
            if sum(1 for h in hs if h) >= 2:
                hdr = [cls_name(h.group(1)) if h else None for h in hs]
                continue
            # 2012-1 merges the cover's disclaimer into the label row: "The notes represent obligations of
            # the issuing entity only. ... ; Principal Balance ; $380,000,000 ; ...": the label is cell 2.
            lab = next((i for i, c in enumerate(r[:2])
                        if re.match(r"(Initial Principal Balance|Principal Amount|Principal Balance$)", c.strip(), re.I)), None)
            if hdr and r and lab is not None:
                vals = [cell_num(c) for c in r[lab + 1:]]
                names = [h for h in hdr if h]
                if len(vals) == len(names):
                    for c, v in zip(names, vals):
                        if v is not None:
                            bal.setdefault(c, v)
    for mm in re.finditer(r"Class " + CLS + r" Notes with an initial principal balance of " + MONEY, T):
        bal.setdefault(cls_name(mm.group(1)), num(mm.group(2)))
    classes = []
    order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
    for c in sorted(bal, key=order):
        # CARAT's A-2a / A-2b: the assumptions name one "Class A-2 Notes" rate ("for the Class A-2
        # Notes of 1.35% ... none of the notes accrue interest at a floating rate") and the waterfall
        # pays them "pro rata among the Class A-2a Notes and the Class A-2b Notes".
        p = cls_parent(c)
        if c in rates:
            rate = rates[c]
        elif p in rates:
            rate = rates[p]
        else:
            continue
        e = {"name": c, "balance": bal[c], "rate": rate, "dayCount": days.get(c, days.get(p, "30/360"))}
        if c.startswith("A"):
            e["interest_group"] = "A"  # Class A interest has the same priority, ratable
        if p != c:
            e["principal_group"] = p
        classes.append(e)
    if classes:
        put("classes", classes, "cover / summary balances; rates and day counts from the assumptions")

    # Hypothetical pools: pool number, balance, APR, remaining term, average age.
    # The table runs across pages: each page repeats its header and carries on the numbering.
    lines: list = []
    seen: set = set()
    # A Discount Rate above zero splits them in two tables, each numbered from 1: the "hypothetical pool
    # of discounted receivables" and, after 'The "hypothetical pool of non-discounted receivables" is a
    # pool ...', the non-discounted one. Both are read, at face (the builder discounts the lines whose
    # APR is under discount_rate).
    for b in doc.blocks:
        if b[0] == "p":
            if re.search(r'hypothetical pool of non-discounted receivables\s*"?\s*is a pool', b[1]):
                seen = set()
            continue
        if b[0] != "t":
            continue
        head = " ".join(" ".join(r) for r in b[1][:4])
        if not ("Hypothetical Pool" in head and "Remaining Term" in head and "Age" in head):
            continue
        for r in b[1]:
            if len(r) < 5 or not re.fullmatch(r"\d+", r[0]) or r[0] in seen:
                continue
            seen.add(r[0])
            v = [cell_num(c) for c in r[1:5]]
            if None in v or first_pay is None:
                continue
            bal_, apr, rem, age = v
            if bal_ <= 0:
                continue  # an empty pool ("5 ; 0.00 ; 0.000 ; 0 ; 0", 2025-1): nothing to amortize
            lines.append([bal_, apr, first_pay, int(rem + age), int(rem)])
    if lines:
        put("replines", lines, "hypothetical pools; original term = remaining term + average age")
        f["abs_from_origination"] = True
        f["_found"]["abs_from_origination"] = "ABS relative to the original receivables; pools print their age"

    # Decrement tables.
    wal_call, wal_mat, speeds, cur = {}, {}, None, None
    for b in doc.blocks:
        if b[0] == "p":
            mm = re.search(r"Principal Balance Outstanding\s*-\s*Class " + CLS + r" Notes", b[1])
            if mm:
                cur = cls_name(mm.group(1))
            elif cur and re.match(r"\((?:Minimum|Maximum) Principal Balance\)", b[1].strip()):
                cur = None  # the potential min / max size tables; the base case table follows
            continue
        for r in b[1]:
            if re.match(r"Distribution Date", r[0], re.I) and speeds is None and len(r) > 1:
                sp = [cell_num(x) for x in r[1:]]
                if None not in sp:
                    speeds = sp
            if cur and re.match(r"Weighted Average Life \(Years\) to Call", r[0], re.I):
                wal_call[cur] = [cell_num(x) for x in r[1:]]
            if cur and re.match(r"Weighted Average Life \(Years\) to Maturity", r[0], re.I):
                wal_mat[cur] = [cell_num(x) for x in r[1:]]
    # One "Class A-2 Notes" table for the pro rata A-2a / A-2b: each gets its WALs.
    for e in classes:
        p = cls_parent(e["name"])
        for w in (wal_call, wal_mat):
            if p != e["name"] and p in w and e["name"] not in w:
                w[e["name"]] = w[p]
    for w in (wal_call, wal_mat):
        for p in [k for k in w if any(cls_parent(e["name"]) == k != e["name"] for e in classes)]:
            del w[p]
    if speeds:
        put("abs", speeds, "decrement tables")
        if wal_call:
            put("wal_call", wal_call, "decrement tables")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
