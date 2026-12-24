#!/usr/bin/env python3
"""Read a Carvana Auto Receivables Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Carvana template (2020-P1 .. 2026-P3, and the 2021 N-series):

* the cover's offered classes ("$167,430,000 Class A-1 4.052% Asset Backed Notes"); the Class N
  Notes (not offered) from the glossary ("Class N Notes" means ... initial principal amount of $x");
* "Prepayment and Yield Considerations": the hypothetical pool table(s) ("Hypothetical Pool ;
  Aggregate Principal Balance ; Weighted Average Annual Percentage Rate ; ... Original Term ... ;
  ... Remaining Term ..."), printed over two tables across a page break, and the numbered
  assumptions: the two first-payment months by hypothetical pool range (2.), the assumed note
  rates (4.), the day counts (5.), the Distribution Date day and first one (7.), the clean-up call
  (8.), the Servicing Strip Amount with its first-period day count (10.), the trust fees (11.), the
  Closing Date and the assumed cutoff date;
* one "Percent of the Initial Note Principal Amount Outstanding at Various ABS Percentages-Class X
  Notes" table a class, ending in "Weighted Average Life (Years) to Call / to Maturity" rows;
* the summary's Overcollateralization Target Amount, Reserve Account deposit and optional
  redemption threshold.

Refused (named in `_refuse`), never approximated:

* a Class N Notes with no initial principal amount printed (2021-P3, -P4); the class is otherwise
  carried outside the overcollateralization (`oc_classes` leaves it out).

The N-series' class Target Balances go to `class_target_sub_pcts` (N1's glossary table; N2..N4's
summary "Target Subordination Percentage" row, Class A taken as one, Class E 0% per its footnote).

Trust fees (ABS assumption 11) go to `other_fees` (monthly), `other_fees_first` (the first
Distribution Date's Backup Servicing Fee) and `other_fees_annual` (each fee "for each annual
Distribution Date starting in September 2027").

    python auto_parse_carvana.py <424b.htm> > facts.json
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# "A-1", and "A - 1" (2026-P1's assumptions)
CLS = r"([A-Z](?: ?- ?\d+)?)"


def cls_name(s: str) -> str:
    return re.sub(r"[\s-]", "", s.upper())


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-loan"], "family")
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Carvana Auto Receivables Trust (\d{4})-([A-Z]\d+)\b", T)
        put("name", f"Carvana Auto Receivables Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"CRVNA-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "crvna", "cover")

    # The section heading is a line of its own (the table of contents and cross-references name it
    # inside other text); the assumptions and tables follow it.
    m = re.search(r"^Prepayment and Yield Considerations$", T, re.M | re.I)
    ex = T[m.start():m.start() + 120000] if m else ""
    m = find(r"following assumptions have been used", ex)
    asm = ex[m.start():m.start() + 15000] if m else ""

    with reading("closing"):
        m = find(r"Closing Date occurs on " + DATE, asm)
        put("closing", to_date(m), "ABS assumptions: Closing Date")
    with reading("cutoff"):
        m = find(r"assumed cutoff date of " + DATE, asm)
        put("cutoff", to_date(m), "ABS assumptions: assumed cutoff date")
    with reading("first_dist"):
        m = find(r"Distribution Date is assumed to be the (\d+)(?:st|nd|rd|th) day of each applicable month\),? commencing " + DATE, asm)
        put("pay_day", int(m.group(1)), "ABS assumptions: Distribution Date")
        put("first_dist", dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))).isoformat(),
            "ABS assumptions: commencing")
    with reading("servicing_pct"):
        m = find(r"Servicing (?:Strip Amount|Fee) is paid monthly and calculated to be an amount equal to the product of "
                 r"\(i\) " + PCT + r" of the Pool Balance", asm)
        put("servicing_pct", float(m.group(1)), "ABS assumptions: Servicing Strip Amount")
        m = find(r"in the case of the first Distribution Date, (\d+)\s*/\s*360\)", asm)
        put("first_period_servicing_days", int(m.group(1)), "ABS assumptions: Servicing Strip Amount, first period")

    # Trust fees: "the Indenture Trustee, ... fees, expenses and indemnities equal $2,083.33 per
    # Distribution Date in the aggregate; the Backup Servicing Fee is $2,383.33 for the first
    # Distribution Date and $2,750 for each Distribution Date thereafter; the Hired Rating Agencies
    # fees equal $28,000 for each annual Distribution Date starting in September 2027; ...".
    # 2020-2022 name the first date ("the Backup Servicing Fee is $3,850 for the January 2021
    # Distribution Date") and print one fee singular ("the Owner Trustee Certificate Administration
    # (Tax) Fee equal $7,500 for each annual Distribution Date starting in December 2021").
    with reading("other_fees"):
        m = find(r"fees, expenses and indemnities equal " + MONEY + r" per Distribution Date in the aggregate"
                 r"(.{0,2000}?)all other fees and expenses equal zero", asm)
        monthly, first, clause = num(m.group(1)), num(m.group(1)), m.group(2)
        b = find(r"Backup Servicing Fee is " + MONEY + r" for the (first|" + MON + r" (\d{4})) Distribution Date and "
                 + MONEY + r" for each Distribution Date thereafter", clause)
        if b:
            if b.group(3):
                fd = dt.date.fromisoformat(f["first_dist"])
                if (int(b.group(4)), MONTHS[b.group(3).lower()]) != (fd.year, fd.month):
                    raise ValueError(f"Backup Servicing Fee first date {b.group(2)} is not the first Distribution Date {fd}")
            monthly += num(b.group(5))
            first += num(b.group(1))
        annual = [[num(a), f"{int(yr):04d}-{MONTHS[mo.lower()]:02d}"] for a, mo, yr in
                  re.findall(r"(?:fees|Fee) equal " + MONEY + r" for each annual Distribution Date starting in " + MON
                             + r" (\d{4})", clause)]
        if len(annual) != clause.count("for each annual Distribution Date"):
            raise ValueError("an annual trust fee in the ABS assumptions is not read")
        put("other_fees", round(monthly, 2), "ABS assumptions 11: fees per Distribution Date (with the Backup Servicing Fee)")
        if round(first, 2) != round(monthly, 2):
            put("other_fees_first", round(first, 2), "ABS assumptions 11: the Backup Servicing Fee for the first Distribution Date")
        if annual:
            put("other_fees_annual", annual, "ABS assumptions 11: fees for each annual Distribution Date")

    # Assumed note rates (they differ from the cover's).
    rates = {cls_name(c): float(r) for c, r in
             re.findall(r"for the Class " + CLS + r" Notes of (\d+(?:\.\d+)?)%", asm)}
    # Day counts: "(i) the Class A-1 Notes on each Distribution Date based on the actual number of
    # days ... and (ii) the Class A-2 Notes, ... based on a 360-day year consisting of twelve 30-day
    # months" (2020-2022: "interest accrues on the Class A-1 Notes ... and interest accrues on the
    # Class A-2 Notes, ..."; the N-series names every class in one 30/360 clause). Each run of class
    # names before "on each Distribution Date based on" takes that clause's basis.
    days = {}
    for run, basis in re.findall(r"((?:(?:the )?Class [A-Z](?: ?- ?\d+)? Notes(?:,? and |, )?)+) on each Distribution Date "
                                 r"based on (the actual number of days|a 360-day year consisting of twelve 30-day months)", asm):
        for c in re.findall(r"Class " + CLS + r" Notes", run):
            days[cls_name(c)] = "Actual/360" if basis.startswith("the actual") else "30/360"

    with reading("classes"):
        bal = {cls_name(c): num(b) for b, c in
               re.findall(r"^\$([\d,]+) Class " + CLS + r" \d+(?:\.\d+)?% Asset Backed Notes$", T, re.M)}
        offered = list(bal)
        if not offered:
            raise ValueError("no offered class on the cover")
        # "The following table illustrates the expected capitalization of the Issuing Entity as of the
        # Closing Date: Class A-1 Asset Backed Notes ; 146,200,000.00 | ... | Class N Asset Backed
        # Notes ; 39,330,000.00 | Overcollateralization ; ..." (2021-P3/-P4 print the Class N amount
        # only here). Its offered classes must be the cover's.
        cap = {}
        cm = re.search(r"expected capitalization of the Issuing Entity as of the Closing Date:?\n([^\n]+)", T)
        if cm:
            cap = {cls_name(c): num(a) for c, a in
                   re.findall(r"(?:^| \| )Class " + CLS + r" Asset Backed Notes ; \$?\s*([\d,]+(?:\.\d{2})?)(?= \||$)", cm.group(1))}
            if any(cap.get(c, bal[c]) != bal[c] for c in offered):
                raise ValueError(f"capitalization table {cap} differs from the cover {bal}")
        for c in rates:
            if c in bal:
                continue
            # Classes not offered: the glossary, "Class N Notes" means the Class N Notes ... with an
            # initial principal amount of $20,930,000" (2021-2022: "means the 2.16% Asset Backed
            # Notes, Class N in the initial aggregate principal balance of $17,000,000"); else the
            # capitalization table.
            letter = c[0] + ("-" + c[1:] if len(c) > 1 else "")
            g = find(r"\W Class " + re.escape(letter) + r" Notes \" means[^\n]{0,200}?initial (?:aggregate )?principal "
                     r"(?:amount|balance) of " + MONEY, T)
            if g:
                bal[c] = num(g.group(1))
                if c in cap and cap[c] != bal[c]:
                    raise ValueError(f"Class {c}: glossary ${bal[c]:,} vs capitalization table ${cap[c]:,}")
            elif c in cap:
                bal[c] = cap[c]
        missing = [c for c in rates if c not in bal or c not in days]
        if [c for c in missing if c in offered]:
            raise ValueError(f"no balance or day count for {missing}")
        if missing:
            f["_unread"]["classes"] = f"Class {', '.join(missing)}: no initial principal amount printed"
        classes = [{"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days[c]} for c in rates if c not in missing]
        if find(r"to the Class A Notes, pro rata among the Class A Notes, accrued and unpaid interest", T):
            for c in classes:
                if c["name"].startswith("A") and len(c["name"]) > 1:
                    c["interest_group"] = "A"
        put("classes", classes, "cover (offered), glossary or capitalization table (not offered); rates and day counts from the ABS assumptions")

    # "Overcollateralization represents the amount by which the Pool Balance exceeds the aggregate
    # outstanding principal amount of the Offered Notes"; the Class N Notes are paid after the
    # Noteholders' Regular Principal Distributable Amount.
    with reading("oc_classes"):
        # 2020-2022: "... exceeds the aggregate outstanding principal amount of the Notes (other than
        # the Class N Notes)"; the waterfall pays Class N after "principal of the Notes (other than
        # the Class N Notes and the Class XS Notes) in an amount equal to the Regular PDA".
        m = find(r"Pool Balance exceeds the aggregate outstanding principal amount of the (?:Offered Notes|"
                 r"Notes \(other than the Class (N) Notes\))", T)
        if m:
            outside = [c for c in rates if (c == m.group(1) if m.group(1) else c not in offered)]
            put("oc_classes", [c for c in rates if c not in outside],
                "overcollateralization: on the " + ("Notes other than Class N" if m.group(1) else "Offered Notes"))
            # The builder carries a class outside the OC (paid after the regular principal
            # distributable amount); a model without it is not the deal.
            unsized = [c for c in outside if c not in {x["name"] for x in f.get("classes", [])}]
            if unsized:
                refuse.append(f"Class {', '.join(unsized)} (paid outside the overcollateralization): no initial "
                              "principal amount printed")
        else:
            put("oc_classes", "all", "overcollateralization: on the Notes")

    # N-series: "sequentially ... to the extent necessary for the outstanding principal amount of
    # such class of Notes to reach or maintain its Target Balance".
    # Each "Target Balance" = pool - (Target Subordination Percentage x pool) - OC target - the
    # senior classes' targets. The percentages: 2021-N1's glossary table ("Class of Notes ; Target
    # Subordination" then "A ; 69.50%" ... "F ; 0.00%"); N2..N4's summary row "Target Subordination
    # Percentage (7) ; 69.50% (7) ; 69.50% (7) ; 60.25% ; ..." under "Class A-1 Notes ; Class A-2
    # Notes ; ...", its footnote: "the Class A Notes will be considered a single Class with respect
    # to which the Target Subordination Percentage will apply. The Target Subordination Percentage
    # for the Class E Notes is 0%."
    if find(r"to reach or maintain its Target Balance for such Distribution Date", T):
        with reading("class_target_sub_pcts"):
            pcts, where = {}, None
            for b in doc.blocks:
                if b[0] != "t" or not b[1]:
                    continue
                head = " ; ".join(x for x in b[1][0] if x)
                if re.fullmatch(r"Class of Notes ; Target Subordination(?: Percentage)?", head):
                    for r in b[1][1:]:
                        r = [x for x in r if x]
                        if len(r) == 2 and re.fullmatch(r"[A-Z]", r[0]):
                            pcts[r[0]] = float(r[1].rstrip("%"))
                    where = "glossary: Target Subordination Amount table"
                    break
                rows = [" ; ".join(x for x in r if x) for r in b[1]]
                row = next((r for r in rows if r.startswith("Target Subordination Percentage")), None)
                if row is None:
                    continue
                hdr = next(r for r in rows if re.match(r"Class [A-Z]", r))
                names = [cls_name(c) for c in re.findall(r"Class " + CLS + r" Notes", hdr)]
                vals = [float(v) for v in re.findall(r"(\d+\.\d+)", row)]
                if len(vals) != len(names):
                    raise ValueError(f"Target Subordination Percentage row {vals} vs classes {names}")
                pcts = dict(zip(names, vals))
                where = "summary: Target Subordination Percentage row"
                break
            if not pcts:
                raise ValueError("no Target Subordination Percentage table")
            g = find(r"the Class ([A-Z]) Notes will be considered a single Class with respect to which the Target "
                     r"Subordination Percentage will apply", T)
            if g:
                grp = [c for c in pcts if c[0] == g.group(1) and len(c) > 1]
                if len({pcts[c] for c in grp}) != 1:
                    raise ValueError(f"Class {g.group(1)} taken as one class at different percentages {grp}")
                pct = pcts[grp[0]]
                pcts = {(g.group(1) if c in grp else c): v for c, v in pcts.items()}
                pcts[g.group(1)] = {"classes": grp, "pct": pct}
            for c, v in re.findall(r"The Target Subordination Percentage for the Class ([A-Z]) Notes is (\d+(?:\.\d+)?)%", T):
                pcts.setdefault(c, float(v))
            # in order of seniority (the classes' order)
            order = [c["name"] for c in f["classes"]]
            key = lambda k: order.index(pcts[k]["classes"][0] if isinstance(pcts[k], dict) else k)
            put("class_target_sub_pcts", {k: pcts[k] for k in sorted(pcts, key=key)}, where)

    with reading("oc_target"):
        m = find(r"Overcollateralization Target Amount \" will be an amount (?:\(expressed as a dollar value\) )?equal to "
                 r"(?:the greater of \(i\) " + PCT + r" of the Pool Balance at the end of the related Collection Period "
                 r"and \(ii\) )?" + PCT + r" of the Pool Balance as of the Cutoff Date", T)
        if m.group(1):
            put("oc_target_pct", float(m.group(1)), "summary: Overcollateralization Target Amount")
            put("oc_floor_pct_cutoff", float(m.group(2)), "summary: Overcollateralization Target Amount")
        else:
            put("oc_target_pct", float(m.group(2)), "summary: Overcollateralization Target Amount, a share of the Initial Pool Balance")
            put("oc_base", "initial", "summary: Overcollateralization Target Amount, Pool Balance as of the Cutoff Date")

    with reading("cleanup_pct"):
        m = find(r"Pool Balance is (?:less than or equal to )?(\d+(?:\.\d+)?)% (?:or less )?of the Initial Pool Balance", T)
        put("cleanup_pct", float(m.group(1)), "optional redemption")

    # Hypothetical pools: one table split over a page break; the first payment month by pool range.
    with reading("replines"):
        starts = {}
        for mo, yr, lo, hi in re.findall(r"commencing in " + MON + r" (\d{4}) for the Receivables with an assumed loan "
                                         r"payment date[^()]{0,80}\(hypothetical pools? (\d+) to (\d+)\)", asm, re.I):
            for k in range(int(lo), int(hi) + 1):
                starts[k] = f"{int(yr):04d}-{MONTHS[mo.lower()]:02d}"
        if not starts:
            mm = find(r"each monthly payment on the Receivables is made on the last day of each month[^;]{0,200}?commencing in "
                      + MON + r" (\d{4})", asm)
            one = f"{int(mm.group(2)):04d}-{MONTHS[mm.group(1).lower()]:02d}"
        lines, total = [], None
        for b in doc.blocks:
            if b[0] != "t" or not b[1]:
                continue
            head = " ; ".join(b[1][0])
            if not (head.startswith("Hypothetical Pool") and "Remaining Term" in head and "Original Term" in head):
                continue
            for r in b[1][1:]:
                if len(r) >= 5 and re.fullmatch(r"\d+", r[0]) and int(r[0]) == len(lines) + 1:
                    k = int(r[0])
                    lines.append([num(r[1]), float(r[2].rstrip("%")), starts[k] if starts else one, int(r[3]), int(r[4])])
                elif r and r[0].lower().rstrip(":") == "total":
                    total = num(r[1])
            if total is not None:
                break
        if total is None or abs(sum(x[0] for x in lines) - total) > 1:
            raise ValueError(f"hypothetical pools sum to {sum(x[0] for x in lines):,.2f}, the table's total is {total}")
        put("replines", lines, "hypothetical pool tables; first payment months from ABS assumption 2")

    # Reserve: a fixed balance ("The Specified Reserve Account Balance will be an amount not less
    # than the Reserve Account Initial Deposit"), the assumptions' "the Reserve Account Initial
    # Deposit is equal to $7,751,545.12" (the summary says "which equals [approximately] 0.50% of
    # the Initial Pool Balance"): carried as its share of the hypothetical pool, to the cent.
    with reading("reserve_pct_cutoff"):
        # 2020-2022 glossary: "" Reserve Account Initial Deposit " means $2,075,000." (not the
        # "Class N Reserve Account Initial Deposit").
        # 2021-P2..P4: "On the Closing Date, $3,875,000 in cash or eligible investments, which equals
        # approximately 0.50% of the Initial Pool Balance, will be deposited into the Reserve Account".
        m = find(r"Reserve Account Initial Deposit is equal to " + MONEY, asm) \
            or find(r"\" Reserve Account Initial Deposit \" means " + MONEY, T) \
            or find(r"On the Closing Date, " + MONEY + r" in cash or eligible investments, which equals (?:approximately )?"
                    + PCT + r" of the Initial Pool Balance, will be deposited into the Reserve Account", T) \
            or find(r"Reserve Account[^.]{0,80}?" + MONEY + r"\s*,? which equals (?:approximately )?" + PCT +
                    r" of the (?:Initial Pool Balance|Principal Balance of the Receivables as of the Cutoff Date)", T)
        amt = num(m.group(1).rstrip("."))
        pool = round(sum(x[0] for x in f["replines"]), 2)
        pct = next((round(amt / pool * 100, k) for k in range(2, 12)
                    if round(pool * round(amt / pool * 100, k) / 100, 2) == amt), amt / pool * 100)
        put("reserve_pct_cutoff", pct, f"reserve account initial deposit ${amt:,.2f} on a ${pool:,.2f} pool")

    # Decrement tables: the caption "...Various ABS Percentages-Class A-1 Notes" (a paragraph), then
    # its table(s) to the WAL rows.
    with reading("decrement tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in doc.blocks:
            if b[0] == "p":
                # "...Outstanding at Various ABS Percentages-Class A-1 Notes"; 2020-2021:
                # "Percent of the Initial Note Principal Amount Outstanding-Class A-1 Notes".
                mm = re.search(r"(?:at Various ABS Percentages|Principal Amount Outstanding)\s*[-:]?\s*Class " + CLS + r" Notes", b[1])
                if mm and len(b[1]) < 160:
                    cur = cls_name(mm.group(1))
                continue
            if cur is None:
                continue
            for r in b[1]:
                if re.match(r"Distribution Date", r[0], re.I):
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
    if find(r"relative to the original number of receivables", ex):
        put("abs_from_origination", True, "ABS defined on the original number of receivables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
