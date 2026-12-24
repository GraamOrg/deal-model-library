#!/usr/bin/env python3
"""Read a BMW Vehicle Owner Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the BMW Vehicle Owner Trust 2026-A template:

* the cover's class table ("Notes ; Initial Principal Amount ; Interest Rate ; Accrual Method ...")
  and the first payment date ("The first payment date, ..., will be September 25, 2026");
* "Weighted Average Lives of the Notes": the ABS definition (on the original number of
  receivables), the ABS Tables' bullets (Payment Date the 25th, the reserve "lesser of (a) $X and
  (b) the aggregate outstanding principal amount of the Notes", the cutoff date, the servicing fee
  with its two-month first period, "there are no fees ... due and payable to the Indenture Trustee,
  the Owner Trustee and the Asset Representations Reviewer", the Closing Date, the interest rates
  the tables assume, the YSOC schedule (two Payment Date / amount pairs side by side, Closing Date
  row first), the hypothetical pools (no first-payment column: each scheduled payment is made on
  the last day of each month from the month after the cutoff) and one "Percentage of Class X Note
  Balance Outstanding at Various ABS Percentages" table a class (A-2a and A-2b share one), each
  ending in "Weighted Average Life to Maturity / to Call (years)" rows;
* the glossary's "Target Overcollateralization Amount" (2.50% of the Adjusted Pool Balance with
  respect to the Closing Date: fixed in dollars) and the optional purchase (5% of the cutoff pool).

Older eras: 2013-2014 print two classes side by side in one table ("Class A-1 Notes ; Class A-2
Notes", 2 x 5 speed columns), name no assumed rates (the cover's apply) and state the reserve in the
glossary ("the lesser of $1,923,078.55, which is 0.25% of the initial Adjusted Pool Balance ...");
2016-2020 also state it in the glossary; 2020-A steps the reserve down at 50% of the Adjusted Pool
Balance (`reserve_step_down`: 1.00% -> 0.50% of the closing Adjusted Pool Balance at <= 50% of it).

    python auto_parse_bmw.py <424b.htm> > facts.json
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2a, A-2b, A-3, A-4 (hyphens may be non-breaking).
CLS = r"([A-Z][-‑]\d+[a-z]?)"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s.upper())


def cell_num(s: str):
    # Stray spaces inside numbers: 2014-A "5. 157" (an APR), "1,000, 000 ,000".
    s = re.sub(r"(?<=[\d.,])\s+(?=[,.\d])", "", s.replace("$", "").replace("%", "").strip()).replace(",", "")
    s = re.sub(r"\s*\(\d\)$", "", s)
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def add_month(key: str, k: int) -> str:
    y, m = int(key[:4]), int(key[5:7])
    y, m = divmod(y * 12 + m - 1 + k, 12)
    return f"{y:04d}-{m + 1:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-loan"], "family")
    refuse: list[str] = []

    with reading("name"):
        m = find(r"BMW Vehicle Owner Trust (\d{4})-([A-Z])", T)
        put("name", f"BMW Vehicle Owner Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"BMWOT-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "bmw", "cover")

    # The ABS Tables' assumptions: from "The ABS Tables assume that" to the first decrement table.
    m = find(r"The ABS Tables assume that", T)
    i = m.start() if m else -1
    j = T.find("Percentage of ", i) if i >= 0 else -1
    ex = T[i:j if j > i else i + 40000] if i >= 0 else ""

    with reading("abs_from_origination"):
        m = find(r"represents an assumed rate of prepayment each month relative to the original number of receivables", T)
        if m:
            put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("cutoff"):
        m = find(r"(?:has|each have) a cutoff date as of the close of business on " + DATE, ex)
        put("cutoff", to_date(m), "assumption: cutoff date")
    with reading("closing"):
        m = find(r"the Closing Date is " + DATE, ex)
        put("closing", to_date(m), "assumption: Closing Date")
    with reading("first_dist"):
        m = find(r"The first payment date,? (?:which is [^,]{0,120},\s*)?will be " + DATE, T)
        put("first_dist", to_date(m), "cover: first payment date")
    with reading("pay_day"):
        m = find(r"each Payment Date is assumed to be the (\d{1,2})\s*(?:st|nd|rd|th) day", ex)
        put("pay_day", int(m.group(1)), "assumption: Payment Date day")

    with reading("servicing_pct"):
        # 2019 on: "the product of 1/12 and 1.00% of the aggregate outstanding principal balance";
        # 2013-2018: "the Servicing Fee is 1.00% per annum of the Pool Balance".
        m = find(r"the Servicing Fee is (?:equal to the product of 1/12 and )?" + PCT, ex)
        put("servicing_pct", float(m.group(1)), "assumption: Servicing Fee")
        # First Payment Date: "the sum of (a) ... as of the Cutoff Date and (b) ... as of <the next
        # month>": two collection months' fees (2014 on; 2013-A's first period is one month).
        if find(r"in the case (?:as )?of the first Payment Date, the Servicing Fee will be an amount equal to the sum of \(a\)", ex):
            put("first_period_servicing_days", 60, "assumption: first Payment Date fee = two months (cutoff and next month)")
    with reading("other_fees"):
        # 2016-A: "there are no fees, expenses and indemnification amounts payable to the Indenture Trustee".
        if find(r"there are no fees, expenses,? (?:and )?indemnification amounts (?:or other payments due and )?payable to "
                r"the Indenture Trustee", ex):
            put("other_fees", 0, "assumption: no trustee / reviewer fees")
        elif find(r"trustee fees \(and associated costs, expenses and indemnities\) will be paid directly by the servicer", T):
            # 2013-2014: "Such trustee fees ... will be paid directly by the servicer, in its capacity
            # as administrator, from amounts received as the servicing fee."
            put("other_fees", 0, "summary: trustee fees paid by the servicer from the servicing fee")
        else:
            raise ValueError("no statement of the trustee fees the tables assume")

    # Cover class table: sizes, rates, accrual method.
    bal: dict[str, float] = {}
    cover_rate: dict[str, float] = {}
    days: dict[str, str] = {}
    order: list[str] = []
    with reading("class sizes"):
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            if not (rows and any(re.search(r"Principal (?:Amount|Balance)", c) for c in rows[0])
                    and any(re.match(r"Interest Rate", c) for c in rows[0])):
                continue
            for r in rows[1:]:
                mm = re.fullmatch(r"Class " + CLS + r"(?: Notes)?(?:\s*\(\d\))?", r[0].strip(), re.I)
                v = cell_num(r[1]) if len(r) > 1 else None
                if not (mm and v is not None):
                    continue
                c = cls_name(mm.group(1))
                order.append(c)
                bal[c] = v
                rv = cell_num(re.sub(r"\s*\(\d\)", "", r[2])) if len(r) > 2 else None
                if rv is not None:
                    cover_rate[c] = rv
                if len(r) > 3 and re.match(r"Actual/360", r[3], re.I):
                    days[c] = "Actual/360"
                elif len(r) > 3 and re.match(r"30/360", r[3]):
                    days[c] = "30/360"
            if bal:
                break

    # Rates the tables assume: "the interest [rate] on the Class A-1 Notes is 4.210% based on an
    # actual/360 day count, on the Class A-2a Notes is 4.66% based on a 30/360 day count, ...".
    rates: dict[str, float] = {}
    how_rate = "assumption: interest rates"
    with reading("rates"):
        m = find(r"the interest (?:rate )?on the Class A-1 Notes is[^;]*", ex)
        if m:
            for mm in re.finditer(r"Class " + CLS + r" Notes is " + PCT + r" based on an? (actual/360|30/360) day count",
                                  m.group(0), re.I):
                c = cls_name(mm.group(1))
                rates[c] = float(mm.group(2))
                days[c] = "Actual/360" if mm.group(3).lower().startswith("actual") else "30/360"
        else:
            # 2014-A: the bullets name no rate; fixed classes carry the cover's.
            how_rate = "cover interest rates (the ABS Tables state none)"
            for c in order:
                if c in cover_rate:
                    rates[c] = cover_rate[c]
                else:
                    refuse.append(f"Class {c}: floating rate and no assumed rate (builder-queue/floating-class-no-assumed-index.md)")

    with reading("classes"):
        classes = []
        for c in order:
            if c not in rates:
                if not any(c in x for x in refuse):
                    refuse.append(f"Class {c}: no rate read")
                continue
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days.get(c, "30/360"),
                 "interest_group": "A"}
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        if any("principal_group" in c for c in classes) and not find(
                r"Class A-2a Notes and (?:the )?Class A-2b Notes,? (?:on a )?pro rata", T):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        if set(rates) - set(order):
            refuse.append("assumed rates name a class the cover does not")
        put("classes", classes, f"cover class table; {how_rate}; accrual methods")

    # Hypothetical pools. Each scheduled payment is made on the last day of each month: the first
    # in the month after the cutoff.
    lines: list = []
    with reading("replines"):
        if not find(r"each scheduled monthly payment on each Receivable is scheduled to be made and is made on the last "
                    r"day of each month", ex):
            raise ValueError("no scheduled-payment bullet")
        first = add_month(f["cutoff"][:7], 1)
        start = T.find("The ABS Tables assume that")
        seen = False
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            hdr = b[1][0]
            head = " ".join(hdr)
            if not (re.match(r"Pool", head) and re.search(r"\bAPR\b", head) and "Remaining Term" in head):
                continue
            ci = lambda rx: next(k for k, c in enumerate(hdr) if re.search(rx, c, re.I))
            kb, kr = ci(r"Principal Balance"), ci(r"\bAPR\b")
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
            put("replines", lines, "ABS Tables: hypothetical pools; first payment the month after the cutoff")

    with reading("cleanup_pct"):
        m = find(r"redeem any outstanding notes (?:by purchasing|pursuant to the purchase of) all remaining receivables when "
                 r"the (?:outstanding )?aggregate (?:outstanding )?principal balance of the receivables declines to " + PCT +
                 r" or less of the (?:initial )?aggregate (?:outstanding )?principal balance of the receivables as of the cutoff date", T)
        put("cleanup_pct", float(m.group(1)), "summary: optional purchase")

    # Yield supplement overcollateralization schedule: "Payment Date ; Yield Supplement
    # Overcollateralization Amount" pairs, two side by side; first row Closing Date.
    # 2016-A and 2018-A print two Required Rate columns under a title row ("Payment Date ; 7.25%
    # Required Rate ; 6.35% Required Rate ; Payment Date ; ..."): the second is in force after the
    # Class A-2b Notes are paid in full (`ysoc_after_paid`). 2018-A prints no Closing Date row: the
    # Initial Yield Supplement Overcollateralization Amount is in the text.
    ysoc: list = []
    with reading("ysoc"):
        rows_all = []
        width = None
        hdr_rates: list[float] = []
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            h = next((k for k, r in enumerate(rows[:2]) if len(r) >= 2 and re.match(r"Payment Date", r[0])
                      and re.search(r"Yield Supplement Overcollateralization Amount|Required Rate", r[1], re.I)), None)
            if h is None:
                continue
            hr = rows[h]
            w = next((k for k in range(1, len(hr)) if re.match(r"Payment Date", hr[k])), len(hr))
            if width is not None and w != width:
                refuse.append("YSOC tables of different widths")
            width = w
            hdr_rates = [float(x) for x in re.findall(r"([\d.]+)\s*% Required Rate", " ; ".join(hr[1:w]))]
            rows_all += rows[h + 1:]
        cols = (width or 2) - 1
        closing_v: list | None = None
        seen_m: list[dict[str, float]] = [{} for _ in range(cols)]
        for r in rows_all:
            for k in range(0, len(r) - cols, cols + 1):
                lab, vs = r[k], [cell_num(x) for x in r[k + 1:k + 1 + cols]]
                if None in vs:
                    continue
                if re.match(r"Closing Date", lab):
                    closing_v = vs
                elif mm := re.match(MON + r",?\s+(\d{4})", lab):
                    key = month_key(mm.group(1), mm.group(2))
                    for s, v in zip(seen_m, vs):
                        if key in s and s[key] != v:
                            refuse.append(f"YSOC schedule prints {key} twice")
                        s[key] = v
        if closing_v is None and seen_m[0]:
            m = find(r"As of the Closing Date, the Yield Supplement Overcollateralization Amount will equal " + MONEY, T)
            if m:
                closing_v = [num(m.group(1))] * cols
        if closing_v is not None and seen_m[0] and f.get("first_dist"):
            # The Closing Date row keys the month before the first payment date.
            sch = [[[add_month(f["first_dist"][:7], -1), closing_v[c]]] + [list(x) for x in sorted(seen_m[c].items())]
                   for c in range(cols)]
            ysoc = sch[0]
            if ysoc[1][0] != f["first_dist"][:7]:
                refuse.append("YSOC schedule does not start at the first payment date")
            put("ysoc", ysoc, "ABS Tables: Yield Supplement Overcollateralization Amount schedule (first row: Closing Date)")
            if cols == 2:
                # "the Required Rate is assumed to be 7.25% for any Payment Date occurring on or prior to
                # the date on which the outstanding principal amount of the Class A-2b Notes is reduced to
                # zero, and 6.35% for any Payment Date occurring after ..." (2016-A: "are paid in full").
                m = find(r"the Required Rate is assumed to be " + PCT + r" for any Payment Date occurring on or prior to "
                         r"the date on which\s+(?:\d+\s+)?the (?:outstanding principal amount of the )?Class " + CLS +
                         r" Notes (?:is reduced to zero|are paid in full), and " + PCT, T)
                if not m or [float(m.group(1)), float(m.group(3))] != hdr_rates:
                    refuse.append("two-column YSOC schedule without a matching Required Rate switch sentence")
                else:
                    c = cls_name(m.group(2))
                    g = next((x.get("principal_group") for x in f.get("classes", []) if x["name"] == c), None)
                    names = [x["name"] for x in f.get("classes", []) if x["name"] == c or (g and x.get("principal_group") == g)]
                    put("ysoc_after_paid", {"classes": names, "schedule": sch[1]},
                        f"YSOC schedule, {m.group(3)}% Required Rate column (after the Class {m.group(2)} Notes are paid "
                        f"in full; pro rata with {names})")
            elif cols != 1:
                refuse.append(f"YSOC schedule with {cols} columns")
        elif find(r"Yield Supplement Overcollateralization Amount", T):
            refuse.append("a yield supplement overcollateralization amount whose schedule this parser could not read")

    pool = sum(x[0] for x in lines)
    adj = pool - (ysoc[0][1] if ysoc else 0.0)

    with reading("reserve_pct_cutoff"):
        # 2022 on: "the balance in the Reserve Account on each Payment Date is equal to the lesser of
        # (a) $4,487,281.71 and (b) the aggregate outstanding principal amount of the Notes".
        m = find(r"the balance in the Reserve Account on each Payment Date is equal to the lesser of \(a\) " + MONEY +
                 r",? and \(b\) the aggregate outstanding principal amount of the Notes", ex)
        how = "assumption: reserve = lesser of $%s and the notes"
        if not m:
            # 2013-2019: "\"Specified Reserve Account Balance\" means, with respect to any Payment Date,
            # an amount equal to the lesser of[:] [(a)] $3,205,190.67, which is 0.25% of the initial
            # Adjusted Pool Balance ..., and [(b)] the aggregate outstanding principal amount of the Notes."
            m = find(r"\"\s*S\s?pecified Reserve Account Balance\s*\"\s*means, with respect to any Payment Date, an amount "
                     r"equal to the lesser of:? (?:\(a\) )?" + MONEY + r", which is [\d.]+\s*% of the initial Adjusted Pool "
                     r"Balance[^,]*, and (?:\(b\) )?the aggregate outstanding principal (?:amount|balance) of the notes\.", T)
            how = "glossary: Specified Reserve Account Balance = lesser of $%s and the notes"
        step = None
        if not m:
            # 2020-A: "(b) if the Adjusted Pool Balance with respect to such Payment Date is (i) greater
            # than 50% of the Adjusted Pool Balance with respect to the Closing Date, 1.00% of the Adjusted
            # Pool Balance with respect to the Closing Date, or (ii) less than or equal to 50% of [it],
            # 0.50% of the Adjusted Pool Balance with respect to the Closing Date."
            APB0 = r"of the Adjusted Pool Balance with respect to the Closing Date"
            step = find(r"\"\s*S\s?pecified Reserve Account Balance\s*\"\s*means, with respect to any Payment Date, an amount "
                        r"equal to the lesser of \(a\) the aggregate outstanding principal amount of the Notes[^.]*\(b\) if the "
                        r"Adjusted Pool Balance with respect to such Payment Date is \(i\) greater than " + PCT + r" " + APB0 +
                        r", " + PCT + r" " + APB0 + r", or \(ii\) less than or equal to " + PCT + r" " + APB0 + r", " + PCT +
                        r" " + APB0 + r"\.", T)
            if step and step.group(1) != step.group(3):
                refuse.append("Specified Reserve Account Balance step-down thresholds differ in (i) and (ii)")
                raise ValueError("reserve step thresholds differ")
        if step:
            hi, k, lo = float(step.group(2)), float(step.group(1)), float(step.group(4))
            put("reserve_pct_cutoff", hi * adj / pool,
                f"glossary: Specified Reserve Account Balance = lesser of the notes and {hi}% of the Adjusted Pool "
                f"Balance with respect to the Closing Date (pool less the closing-date YSOC), over the cutoff pool")
            put("reserve_step_down", {"pct_cutoff": lo * adj / pool, "at_or_below_pct_initial": k},
                f"glossary: (ii) Adjusted Pool Balance at or below {k}% of the closing amount -> {lo}% of the Adjusted "
                f"Pool Balance with respect to the Closing Date, over the cutoff pool")
        else:
            put("reserve_pct_cutoff", num(m.group(1)) / pool * 100, (how % m.group(1)) + " over the cutoff pool")

    notes = sum(c["balance"] for c in f.get("classes", []))
    with reading("oc_target"):
        init = find(r"the initial amount of overcollateralization will be " + MONEY, T)
        if init and lines and ysoc and abs(notes + num(init.group(1)) - adj) > 1.0:
            refuse.append("adjusted pool at cutoff (pool less closing-date YSOC) does not equal notes plus initial OC")
        m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*(?:means|will mean),? (?:with respect to|for) (?:any|each) "
                 r"Payment Date,? (?:the product of \(i\) " + PCT + r" and \(ii\) the initial Adjusted Pool Balance|(?:approximately )?"
                 + PCT + r" of the (?:initial Adjusted Pool Balance|Adjusted Pool Balance with respect to the Closing Date))", T)
        pct = float(m.group(1) or m.group(2))
        put("oc_target_pct", pct, "glossary: Target Overcollateralization Amount")
        put("oc_base", "initial", "glossary: Target Overcollateralization Amount (initial Adjusted Pool Balance)")

    # Decrement tables: "Percentage of Class A-1 Note Balance Outstanding at Various ABS Percentages",
    # "Percentage of [Aggregate] Class A-2a and Class A-2b Note Balance Outstanding" (one table for
    # both), 2013-2014 "Percentage of Initial Class A-1 and Class A-2 Note Principal at Various ABS
    # Percentages" with the two classes side by side ("Class A-1 Notes ; Class A-2 Notes").
    with reading("decrement tables"):
        wal_call, wal_mat, speeds = {}, {}, None
        cap: list[str] | None = None
        groups: list[list[str]] | None = None
        for b in doc.blocks:
            if b[0] == "p":
                mm = re.match(r"Percentage of (?:Initial |Aggregate )?(Class .*?) Note (?:Balance Outstanding|Principal)", b[1])
                if mm:
                    cap = [cls_name(c) for c in re.findall(r"Class " + CLS, mm.group(1))]
                    groups = None
                continue
            if not cap:
                continue
            rows = b[1]
            if rows and all(re.fullmatch(r"Class " + CLS + r" Notes", c) for c in rows[0]):
                groups = [[cls_name(re.match(r"Class " + CLS, c).group(1))] for c in rows[0]]
            elif groups is None:
                groups = [cap]
            for r in rows:
                vals = [cell_num(x) for x in r[1:]]
                if len(vals) % len(groups) or None in vals:
                    if re.match(r"(Payment Date|Weighted Average Life)", r[0]):
                        refuse.append(f"decrement table row {r[0]!r} unreadable")
                    continue
                n = len(vals) // len(groups)
                parts = [vals[k * n:(k + 1) * n] for k in range(len(groups))]
                if re.match(r"Payment Date", r[0]):
                    for p in parts:
                        if speeds is None:
                            speeds = p
                        elif p != speeds:
                            refuse.append(f"{cap} table prints other ABS speeds")
                for key, w in ((r"Weighted Average Life to Call", wal_call), (r"Weighted Average Life to Maturity", wal_mat)):
                    if re.match(key, r[0], re.I):
                        for g, p in zip(groups, parts):
                            for c in g:
                                w[c] = p
            if all(c in wal_mat and c in wal_call for c in cap):
                cap = None
        # A table named by the class group ("Class A-2 Notes") when the cover splits it.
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
