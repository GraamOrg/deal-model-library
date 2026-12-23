#!/usr/bin/env python3
"""Read a World Omni trust's facts off its 424(b) prospectus (EDGAR HTML). Deterministic: no model.

Two shelves, one template (World Omni Financial Corp., sponsor and servicer):

* World Omni Auto Receivables Trust (WOART): prime, with a yield supplement overcollateralization
  amount (YSOC) schedule the tables assume;
* World Omni Select Auto Trust (WOSAT): near-prime, no YSOC, a larger OC target.

Written to WOART 2022-A ("PREPAYMENT AND YIELD CONSIDERATIONS-WEIGHTED AVERAGE LIFE OF THE
SECURITIES"):

* "Each absolute prepayment model table assumes that:" bullets: the class sizes the tables run
  (A-2 split into A-2a / A-2b, pro rata, on later deals), the assumed note rates with their day
  counts, the payment day and first Payment Date, the reserve deposit, the aggregate starting
  principal balance, the Closing Date, the clean-up call, the servicing fee, "the YSOC Amount at
  each Payment Date is the amount set forth in the table immediately below";
* the YSOC schedule ("Payment Date ; Yield Supplement Overcollateralization Amount ($)", first row
  "Closing Date", may run over two tables, last row "... and thereafter");
* "Assumed Receivables Characteristics": Pool ; Next Payment Date ; Aggregate Starting Principal
  Balance ; Weighted Average Contract Rate ; Remaining Term ; Seasoning (original = remaining +
  seasoning);
* "Percentage of Original Class X Principal Amount at Various Absolute Prepayment Model
  Percentages" tables ("Class A-2a and A-2b" share one), ending in "Weighted Average Life to
  Optional Purchase (years)" and "... to Maturity (years)";
* the summary: the Cutoff Date ("The close of business on <date>") and the Overcollateralization
  target ("to a target amount of x% of the aggregate outstanding principal balance of the
  Receivables as of the end of the related Collection Period less the YSOC Amount, but not less
  than y% of the aggregate starting principal balance of the Receivables less the YSOC Amount as of
  the Closing Date").

A YSOC schedule printed at two Required Rates (the rate steps down once the Class A-2 Notes are paid
in full) is run as `ysoc` + `ysoc_after_class` (principal group A2). Refused, not approximated: an OC
target that steps down once the Class A-2 Notes are paid in full (WOSAT; the builder does not run it).

    python auto_parse_worldomni.py <424b.htm> > facts.json
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2, A-2a, A-2b, A-3, A-4, B, C, D.
CLS = r"([A-E](?:[-‑]\d(?:[ab])?)?)"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s).upper()


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # Word page-number field codes ("Field: Page; Sequence: 15; ...") are lines of their own, often
    # inside a sentence that runs across the page.
    T = re.sub(r"\n(?:Field:[^\n]*\n)+", " ", doc.text)
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-loan"], "family")
    refuse: list[str] = []

    with reading("name"):
        m = find(r"World Omni (Auto Receivables|Select Auto) Trust (\d{4})-([A-Z])", T)
        select = m.group(1).lower().startswith("select")
        put("name", f"World Omni {m.group(1)} Trust {m.group(2)}-{m.group(3)}", "cover")
        put("deal_id", f"{'WOSAT' if select else 'WOART'}-{m.group(2)}-{m.group(3)}", "cover")
        put("shelf", "wosat" if select else "woart", "cover")

    with reading("cutoff"):
        # "Cutoff Date The close of business on July 9, 2026." (2013-14: "Cutoff Date March 10, 2014")
        m = find(r"Cutoff Date\s*(?:The close of business on )?" + DATE, T)
        put("cutoff", to_date(m), "summary: Cutoff Date")

    # The absolute prepayment model tables' assumptions: from "... table assumes that:" to the first
    # decrement table.
    i = T.find("absolute prepayment model table assumes that")
    j = T.find("Percentage of Original", i) if i >= 0 else -1
    ex = T[i:j] if 0 <= i < j else ""

    with reading("closing"):
        m = find(r"the closing date is " + DATE, ex)
        put("closing", to_date(m), "assumption: Closing Date")

    with reading("first_dist"):
        m = find(r"each payment date is assumed to be the (\d{1,2})\s*(?:st|nd|rd|th) day of each applicable month"
                 r"[^;]{0,120}?commencing on " + DATE, ex)
        put("pay_day", int(m.group(1)), "assumption: Payment Dates")
        first = dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3)))
        put("first_dist", first.isoformat(), "assumption: Payment Dates, first one")

    with reading("servicing_pct"):
        m = find(r"servicing fee for each month is equal to a rate of 1/12\s*(?:th)? of " + PCT +
                 r"(?: of the (?:aggregate )?principal balance of (?:the )?receivables|, provided that)", ex)
        put("servicing_pct", float(m.group(1)), "assumption: servicing fee")

    with reading("other_fees"):
        # The assumptions charge the servicing fee and state that nothing is owed to the Asset
        # Representations Reviewer; the trustees are paid by the servicer / administrator.
        # (Deals before the reviewer, to 2016, name the servicing fee alone.)
        if not re.search(r"servicing fee", ex, re.I):
            raise ValueError("assumptions name no servicing fee")
        others = re.findall(r"[^;.]{0,60}\b(?:fees?|expenses?)\b[^;.]{0,60}", re.sub(r"servicing fee", "", ex, flags=re.I), re.I)
        if others:
            raise ValueError("assumptions name another fee: " + others[0])
        put("other_fees", 0, "assumptions name only the servicing fee"
            + ("; nothing owed to the Asset Representations Reviewer"
               if find(r"no amounts will be owed by the issuing entity to the asset representations reviewer", ex) else ""))

    with reading("cleanup_pct"):
        m = find(r"servicer exercises its option to purchase all of the receivables[^;]{0,200}?is equal to "
                 + PCT + r" or less of the aggregate starting principal balance", ex)
        put("cleanup_pct", float(m.group(1)), "assumption: optional purchase")

    zero_classes: set[str] = set()
    with reading("classes"):
        bal: dict[str, float] = {}
        for mm in re.finditer(r"Class " + CLS + r" Notes with an initial principal amount of " + MONEY, ex):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
        # 2014-B .. 2017-A: "(k) the principal amount of the Class A-2 Notes is allocated to Class A-2a
        # Notes in the amount of $320,000,000 and to Class A-2b Notes in the amount of $0".
        mm = find(r"the principal amount of the Class " + CLS + r" Notes is allocated to Class " + CLS
                  + r" Notes in the amount of " + MONEY + r" and to Class " + CLS + r" Notes in the amount of " + MONEY, ex)
        if mm:
            bal[cls_name(mm.group(2))] = num(mm.group(3))
            bal[cls_name(mm.group(4))] = num(mm.group(5))
        # A class the tables assume at $0 is not run.
        assumed = set(bal)
        for c in [k for k, v in bal.items() if v == 0]:
            del bal[c]
            zero_classes.add(c)
        # A class split in two (A-2 = A-2a + A-2b) is run as its parts.
        for c in list(bal):
            if any(k != c and k.startswith(c) for k in bal):
                del bal[c]
        if not bal or not any(k.startswith("A1") for k in bal):
            # Deals to 2018 state no class sizes in the assumptions: the tables run the summary's
            # "Class A-1 2.25000% Fixed Rate Asset-Backed Notes in the aggregate initial principal
            # amount of $161,000,000;". 2018-D states only the A-2 split it assumes ("the issuing
            # entity issues Class A-2 Notes with an initial principal amount of $392,000,000
            # consisting of Class A-2a Notes ... $196,000,000 and Class A-2b Notes ... $196,000,000",
            # cover 322/70): the assumption's classes stand, the summary gives the rest.
            # The summary is the first place the sentence is printed.
            summ: dict[str, float] = {}
            for mm in re.finditer(r"\bClass " + CLS + r" [\d.]+% (?:Fixed Rate )?Asset[- ]Backed Notes,? in the aggregate "
                                  r"(?:initial|original) principal amount of " + MONEY, T):
                summ.setdefault(cls_name(mm.group(1)), num(mm.group(2)))
            # The split A-2: "Class A-2 Asset-Backed Notes in the aggregate original principal amount of
            # $262,000,000, comprised of $131,000,000 Class A-2a 0.79% Fixed Rate Asset-Backed Notes and
            # $131,000,000 Class A-2b One-Month LIBOR plus 0.28% Floating Rate Asset-Backed Notes".
            mm = find(r"\bClass " + CLS + r" Asset[- ]Backed Notes,? in the aggregate (?:initial|original) principal amount of "
                      + MONEY + r",? (?:which (?:will be|is) )?comprised of " + MONEY + r" Class " + CLS + r" [^;]{0,120}? and "
                      + MONEY + r" Class " + CLS + r" ", T)
            if mm and num(mm.group(3)) + num(mm.group(5)) == num(mm.group(2)):
                summ.setdefault(cls_name(mm.group(4)), num(mm.group(3)))
                summ.setdefault(cls_name(mm.group(6)), num(mm.group(5)))
            def base(x: str) -> str:
                return re.match(r"A\d|[A-E]", x).group()
            for c, v in summ.items():
                # a class the assumptions size (or split, or assume at $0) stands as assumed
                if any(base(k) == base(c) for k in assumed):
                    continue
                bal[c] = v
            bal = dict(sorted(bal.items()))
            f["_found"]["classes_note"] = "class sizes from the summary (the assumptions state none, or only the A-2 split)"
        rates: dict[str, float] = {}
        days: dict[str, str] = {}
        for mm in re.finditer(PCT + r"(?: per annum)? for the Class " + CLS + r" Notes based on an? (actual/360|30/360) day count", ex, re.I):
            c = cls_name(mm.group(2))
            rates[c] = float(mm.group(1))
            days[c] = "Actual/360" if mm.group(3).lower() == "actual/360" else "30/360"
        if not rates:
            # 2013-14 lettered assumptions: "(c) interest accrues on the notes at the assumed coupon
            # rate of 0.25000% for the Class A-1 Notes, 0.60% for the Class A-2 Notes, ... and 2.00%
            # for the Class B Notes, ... (h) interest on the Class A-1 Notes will be calculated on
            # the basis of the actual number of days ... and interest on the other classes of notes
            # will be calculated on the basis of a 360-day year of twelve 30-day months".
            m = find(r"interest accrues on the notes at the assumed coupon rate of (.*?), \([a-z]\)", ex)
            for mm in re.finditer(PCT + r" for the Class " + CLS + r" Notes", m.group(1)):
                rates[cls_name(mm.group(2))] = float(mm.group(1))
            m = find(r"interest on (the Class [^,]{0,80}?) will be calculated on the basis of the actual number of days"
                     r"[^()]{0,120}?and interest on the other classes of notes will be calculated on the basis of a "
                     r"360-day year of twelve 30-day months", ex)
            act = {cls_name(x) for x in re.findall(r"Class " + CLS + r" Notes", m.group(1))}
            for c in rates:
                days[c] = "Actual/360" if c in act else "30/360"
        # WOSAT's retained Class E: "interest does not accrue and is not paid with respect to the
        # Class E Notes".
        # (2024-A: "... with respect to the Class D Notes and the Class E Notes").
        for mm in re.finditer(r"interest does not accrue and is not paid with respect to ((?:,?\s*(?:and\s+)?the Class "
                              + CLS + r" Notes)+)", ex, re.I):
            for c in re.findall(r"Class " + CLS + r" Notes", mm.group(1)):
                rates[cls_name(c)], days[cls_name(c)] = 0.0, "30/360"
        classes = []
        for c in bal:
            if c not in rates:
                raise ValueError(f"no assumed rate for Class {c}")
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days[c]}
            if c.startswith("A"):
                e["interest_group"] = "A"  # interest on all Class A notes has the same priority
            g = re.fullmatch(r"(A\d)[AB]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        # The assumptions' "... will (re)pay principal to the Class A-2 Notes, pro rata between the
        # Class A-2a Notes and the Class A-2b Notes"; 2018-D states it only in the principal order
        # ("(2) to the Class A-2 Notes, pro rata between the Class A-2a Notes and the Class A-2b Notes").
        # (2015-A: "pro rata among"; 2014-B assumes the A-2b at $0, so the A-2a runs alone.)
        if len([c for c in classes if "principal_group" in c]) > 1 and not find(
                r"to the Class A-2 Notes, pro rata (?:between|among) the Class A-2a Notes and the Class A-2b Notes", T):
            refuse.append("Class A-2 split without the pro rata assumption")
        put("classes", classes, "assumptions: class sizes, assumed rates and day counts")

    pool = None
    with reading("pool balance"):
        m = find(r"the aggregate starting principal balance of the receivables (?:as of the cutoff date )?is " + MONEY, ex)
        if not m:
            # Deals to 2016 leave it out of the assumptions; the summary's pool table prints it
            # ("Aggregate Starting Principal Balance ; $1,000,000,000.00").
            m = (find(r"Aggregate Starting Principal Balance\s*;\s*\$?\s*([\d,]+\.\d\d)", T)
                 # 2013-14: "The aggregate starting principal balance of the receivables included in
                 # the pool sold to the issuing entity on the closing date will be $888,543,023.50"
                 or find(r"aggregate (?:starting )?principal balance of the receivables included in the pool sold to the "
                         r"issuing entity on the closing date will be " + MONEY, T))
        pool = num(m.group(1))

    reserve_pct_net = None
    with reading("reserve_pct_cutoff"):
        # The reserve is a fixed amount (WOART: 0.25% of the starting pool less the cutoff YSOC;
        # WOSAT: 0.50% of the starting pool, capped at the notes); the tables fund it with the
        # dollar amount they print, stated here as a share of the starting pool.
        m = find(r"the reserve account is funded with an amount equal to " + MONEY, ex)
        how = "assumption: reserve deposit / aggregate starting principal balance"
        if not m:
            # Deals to 2016: the cover's "A reserve account with an initial balance of $2,407,920.41."
            m = find(r"reserve account with an initial balance of " + MONEY, T)
            how = "cover: reserve initial balance / aggregate starting principal balance"
        if not m:
            m = find(r"On the closing date, " + MONEY + r" will be deposited into the reserve account", T)
            how = "summary: reserve deposit / aggregate starting principal balance"
        if m:
            put("reserve_pct_cutoff", 100.0 * num(m.group(1)) / pool, how)
        else:
            # 2015-B prints no dollar deposit ("approximately 0.25% of ..."); its glossary: ""Required
            # Reserve Amount" means ... the lesser of (a) 0.25% of the aggregate starting principal
            # balance less the YSOC Amount as of the cutoff date of all receivables ... and (b) the
            # Outstanding Amount". Computed below on the YSOC schedule's Closing Date row (on 2015-A
            # that gives the printed deposit, 0.23982% of the pool).
            m = find(r"Required Reserve Amount\"? means, with respect to any payment date, the lesser of \(a\) " + PCT
                     + r" of the aggregate starting principal balance less the YSOC Amount as of the cutoff date", T)
            reserve_pct_net = float(m.group(1))

    # YSOC schedule.
    ysoc: list = []
    ysoc2: list = []
    with reading("ysoc"):
        # "... set forth in the table immediately below" / (2016-A) "... in the schedule on the next page"
        if find(r"the YSOC Amount at each payment date is the amount set forth in the (?:table|schedule)", ex):
            two_rates = False
            for b in doc.blocks:
                if b[0] != "t":
                    continue
                rows = b[1]
                head = " ".join(" ; ".join(r) for r in rows[:2])
                if not re.search(r"Yield Supplement Overcollateralization Amount", head):
                    continue
                if re.search(r"Required Rate", head):
                    two_rates = True
                # 2013-A prints the schedule side by side: "Payment Date ; YSOC ; Payment Date ; YSOC".
                paired = len([c for c in rows[0] if re.match(r"Payment Date", c)]) > 1
                cells = []
                for r in rows:
                    if paired:
                        cells += [(r[k], r[k + 1], None) for k in range(0, len(r) - 1, 2)]
                    elif len(r) >= 2:
                        if len(r) > 2 and cell_num(r[1]) is not None:
                            two_rates = True
                        cells.append((r[0], r[1], r[2] if len(r) > 2 else None))
                for label, val, val2 in cells:
                    v = cell_num(val)
                    if v is None:
                        continue
                    if re.match(r"Closing Date", label, re.I):
                        key = f["closing"][:7]
                    else:
                        mm = re.match(MON + r",?\s+(\d{4})", label)
                        if not mm:
                            continue
                        key = month_key(mm.group(1), mm.group(2))
                    ysoc.append([key, v])
                    if val2 is not None and cell_num(val2) is not None:
                        ysoc2.append([key, cell_num(val2)])
                if paired:
                    ysoc.sort(key=lambda x: (x[0] != f["closing"][:7], x[0]))
            if two_rates:
                # The second Required Rate's column applies to Payment Dates after the Class A-2
                # Notes are paid in full (builder: `ysoc_after_class`, principal group A2).
                if ysoc2 and find(r"Required Rate (?:is|was) assumed to be (?:[^.]|\.\d){0,300}?after the (?:date on which the )?Class A-2b? Notes (?:are|being) paid in full", T):
                    put("ysoc_after_class", {"class": "A2", "schedule": ysoc2},
                        "YSOC schedule, second Required Rate column (after the Class A-2 Notes are paid in full)")
                else:
                    refuse.append("YSOC schedule printed at two Required Rates, second column or its switch "
                                  "sentence not read (builder-queue/ysoc-steps-at-class-payoff.md)")
            if not ysoc:
                raise ValueError("YSOC schedule assumed but not read")
            put("ysoc", ysoc, "YSOC Amount schedule (first row: Closing Date)")

    if reserve_pct_net is not None and "reserve_pct_cutoff" not in f:
        with reading("reserve_pct_cutoff"):
            if not ysoc:
                raise ValueError("Required Reserve Amount is net of the YSOC, no YSOC schedule read")
            put("reserve_pct_cutoff", reserve_pct_net * (pool - ysoc[0][1]) / pool,
                "glossary: Required Reserve Amount x (starting pool - Closing Date YSOC) / starting pool")

    # Overcollateralization target.
    with reading("oc_target"):
        m = find(r"\(i\) on or prior to the payment date on which the Class A-2 Notes are paid in full, to a target amount of "
                 + PCT + r" and \(ii\) with respect to any payment date after the payment date on which the Class A-2 Notes "
                 r"are paid in full, to a target amount of " + PCT + r", in each case, of the aggregate outstanding principal "
                 r"balance of the receivables as of the end of the related collection period(?:; provided that, the target "
                 r"amount will|, but) not (?:be )?less than " + PCT + r" of the aggregate starting principal balance of the receivables", T)
        if m:
            refuse.append("OC target steps down once the Class A-2 Notes are paid in full "
                          "(builder-queue/oc-target-steps-at-class-payoff.md)")
            # Carried for the builder once it can step the target.
            put("oc_target_pct", float(m.group(1)), "summary: Overcollateralization target until the Class A-2 Notes are paid in full")
            put("oc_target_after_class", {"class": "A2", "pct": float(m.group(2))},
                "summary: Overcollateralization target after the Class A-2 Notes are paid in full")
            put("oc_floor_pct_cutoff", float(m.group(3)), "summary: Overcollateralization floor")
        elif find(r"on or prior to the payment date on which the Class A-2 Notes are paid in full, to a target amount of", T):
            refuse.append("OC target steps down once the Class A-2 Notes are paid in full "
                          "(builder-queue/oc-target-steps-at-class-payoff.md)")
        if "oc_target_after_class" in f:
            pass  # read above
        elif ysoc:
            # (2015-B: "... of the receivables held by the issuing entity as of the end of ... less the
            # YSOC Amount, but not less than 1.00% of ... less the YSOC Amount as calculated as of the
            # cutoff date": the cutoff YSOC is the schedule's Closing Date row.)
            m = find(r"to a target amount of " + PCT + r" of the aggregate (?:outstanding )?principal balance of the receivables "
                     r"(?:held by the issuing entity )?"
                     r"as of the end of the related collection period less the YSOC Amount(?: of those receivables)?"
                     r"(?: as of the last day of the related collection period)?, but not less than " + PCT +
                     r" of the aggregate starting principal balance of the receivables (?:as of the closing date )?"
                     r"less the YSOC Amount (?:of those receivables )?as "
                     r"(?:of the closing date|calculated as of the cutoff date)", T)
            put("oc_target_pct", float(m.group(1)), "summary: Overcollateralization target (of the pool less the YSOC Amount)")
            # The floor is a share of the starting pool less the Closing Date YSOC Amount.
            put("oc_floor_amt", round(float(m.group(2)) / 100 * (pool - ysoc[0][1]), 2),
                "summary: Overcollateralization floor x (starting pool - Closing Date YSOC)")
        else:
            # Summary: "... to a target amount of 12.50% of the aggregate principal balance of the
            # receivables as of the end of the related collection period, but not less than 2.00% of
            # the aggregate starting principal balance of the receivables"; or the glossary:
            # "Overcollateralization Target Amount is, with respect to any payment date, an amount
            # equal to 10.00% of ...".
            tail = (PCT + r",? of the aggregate (?:outstanding )?principal balance of the receivables "
                    r"as of the end of the related collection period[;,]? (?:provided that,? )?(?:the target amount will )?"
                    r"(?:but )?not (?:be )?less than " + PCT + r" of the aggregate starting principal balance of the receivables")
            m = (find(r"to a target amount of " + tail, T)
                 or find(r"Overcollateralization Target Amount\"? (?:is|means), with respect to any payment date, an amount equal to " + tail, T))
            put("oc_target_pct", float(m.group(1)), "summary / glossary: Overcollateralization target")
            put("oc_floor_pct_cutoff", float(m.group(2)), "summary: Overcollateralization floor")

    with reading("replines"):
        lines = []
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            head = " ".join(b[1][0])
            # 2012: "Pool ; Assumed Cutoff Date ; ..." with "10/1/2012" in place of the Next Payment Date.
            by_cutoff = "Assumed Cutoff Date" in head
            if not (("Next Payment Date" in head or by_cutoff) and "Seasoning" in head and "Remaining Term" in head):
                continue
            if by_cutoff and not find(r"each scheduled monthly payment on the receivables is made on the last day of each month", ex):
                raise ValueError("pools dated by an assumed cutoff date, no payment day assumed")
            for r in b[1][1:]:
                if len(r) < 6 or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, rem, age = cell_num(r[2]), cell_num(r[3]), cell_num(r[4]), cell_num(r[5])
                if by_cutoff:
                    # "(b) each scheduled monthly payment on the receivables is made on the last day of
                    # each month": the first one after an assumed cutoff date of 10/1/2012 is October 2012.
                    dm = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", r[1])
                    if None in (balv, apr, rem, age) or not dm:
                        raise ValueError(f"hypothetical pool {r[0]} unreadable: {r}")
                    d0 = dt.date(int(dm.group(3)), int(dm.group(1)), int(dm.group(2)))
                    if (d0 + dt.timedelta(days=1)).month != d0.month:
                        raise ValueError(f"assumed cutoff date {r[1]} is a month end: first payment month ambiguous")
                    lines.append([balv, apr, f"{d0.year:04d}-{d0.month:02d}", int(rem + age), int(rem)])
                    continue
                # "April 2026" / "April, 2014" / (2025-D) "Oct 2025"
                nm = re.fullmatch(r"([A-Z][a-z]{2})[a-z]*\.?,?\s+(\d{4})", r[1])
                mon = next((k for k in MONTHS if nm and k.startswith(nm.group(1).lower())), None)
                if None in (balv, apr, rem, age) or not mon:
                    raise ValueError(f"hypothetical pool {r[0]} unreadable: {r}")
                lines.append([balv, apr, month_key(mon, nm.group(2)), int(rem + age), int(rem)])
        if not lines:
            raise ValueError("no Assumed Receivables Characteristics table")
        if pool is not None and abs(sum(x[0] for x in lines) - pool) > 0.01:
            refuse.append("hypothetical pools do not add to the aggregate starting principal balance")
        put("replines", lines, "Assumed Receivables Characteristics (original = remaining + seasoning)")

    with reading("decrement tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, []
        for b in doc.blocks:
            if b[0] == "p":
                mm = re.match(r"Percentage of Original (Class .+?) Principal Amount", b[1])
                if mm:
                    cur = [cls_name(x) for x in re.findall(r"\b" + CLS + r"\b", mm.group(1))]
                continue
            if not cur:
                continue
            for r in b[1]:
                if re.match(r"Payment Date", r[0]) and len(r) > 1:
                    sp = [cell_num(x) for x in r[1:]]
                    if None in sp:
                        continue
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        refuse.append(f"Class {cur[0]} table prints other speeds")
                if re.match(r"Weighted Average Life to (?:Optional Purchase|Call)", r[0], re.I):
                    for c in cur:
                        wal_call[c] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    for c in cur:
                        wal_mat[c] = [cell_num(x) for x in r[1:]]
                    cur = []
                    break
        # One table for pro rata classes (2014-B .. 2019-A: "Percentage of Original Class A-2 Notes
        # Principal Amount" with A-2a / A-2b paid pro rata): each member gets that table's WALs.
        for g in [k for k in wal_call if k not in {c["name"] for c in f.get("classes", [])}]:
            members = [c["name"] for c in f.get("classes", []) if c.get("principal_group") == g]
            if members:
                for c in members:
                    wal_call[c] = wal_call[g]
                    if g in wal_mat:
                        wal_mat[c] = wal_mat[g]
                del wal_call[g]
                wal_mat.pop(g, None)
        # A class the tables assume at $0 shares its table's caption ("Class A-2a Notes and Class
        # A-2b Notes", 2014-B) but is not run.
        for c in zero_classes:
            wal_call.pop(c, None)
            wal_mat.pop(c, None)
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: to Optional Purchase")
        put("wal_maturity", wal_mat, "decrement tables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
