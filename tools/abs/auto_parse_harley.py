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
        # "Cutoff Date\nApril 30, 2025." or, the summary in a table (2021-A and earlier), "Cutoff Date ;
        # January 31, 2021." The first one is the deal's; the static pool annex prints prior trusts'.
        # 2016-A: "Cutoff Date ; On or about May 31, 2016."
        m = find(r"(?:\n|\| )Cutoff Date\s*(?:;\s*)?(?:On or about\s+)?" + DATE, T)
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
        m = find(r"\(\s*\"?\s*ABS\s*\"?\s*\)\s*assumes a rate of prepayment each month relative to the original number of contracts", T)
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
        m = find(r"the notes are purchased on (?:a|an assumed) closing date of " + DATE, ex)
        put("closing", to_date(m), "assumption: closing date")

    with reading("other_fees"):
        if find(r"all fees and expenses, other than the servicing fee, are equal to zero", ex):
            put("other_fees", 0, "assumption: all fees and expenses, other than the servicing fee, are equal to zero")
        elif find(r"The indenture trustee fees will be paid by the administrator on behalf of the issuing entity", T) \
                and find(r"The administrator will separately pay the fees of the owner trustee", T):
            # 2021-A: the bullets name no fee; the trustees are paid by the administrator.
            put("other_fees", 0, "summary: the indenture trustee and owner trustee fees are paid by the administrator")
        else:
            # 2020-A and earlier: "The indenture trustee fees will be paid by the issuing entity from
            # available amounts prior to any payments to the noteholders", "An amount equal to the
            # greater of (i) one-twelfth of the product of 0.00225% and the pool balance ..., and
            # (ii) $200.00". A share of the pool with a dollar minimum: `admin_pct` with
            # `admin_floor_amt` (FACTS.md), no other fee.
            # The fee table: "... and (ii) $200.00" (2019-A, 2020-A), "... or (ii) $200.00" (2013-1).
            if not find(r"The indenture trustee fees will be paid by the issuing entity", T):
                raise ValueError("the ABS Tables' assumptions name no fee and no payer of the trustees' fees is printed")
            m = find(r"An amount equal to the greater of \(i\) one-twelfth of the product of " + PCT +
                     r" and the pool balance[^;$]*?,? (?:and|or) \(ii\) " + MONEY, T)
            if not m:
                raise ValueError("the trustees are paid by the issuing entity but the indenture trustee fee is not read")
            put("admin_pct", float(m.group(1)), "fees: Indenture Trustee Fee, the greater of (i) one-twelfth of x% of the pool balance")
            put("admin_floor_amt", num(m.group(2)), "fees: Indenture Trustee Fee, ... and (ii) $x")
            put("other_fees", 0, "fees: the indenture trustee fee is the only fee paid by the issuing entity ahead of the notes")

    with reading("classes"):
        days: dict[str, str] = {}
        m = find(r"pay interest on (the Class [^.]{0,120}?) on each payment date based on the actual days elapsed", T)
        for c in re.findall(r"Class " + CLS + r" notes", m.group(1)):
            days[cls_name(c)] = "Actual/360"
        if not find(r"pay interest on the remaining classes of notes on each payment date based on a 360-day year "
                    r"consisting of twelve 30-day months", T):
            raise ValueError("30/360 sentence for the remaining classes not found")
        bal: dict[str, float] = {}
        rates: dict[str, float] = {}
        how = "assumptions: class sizes and interest rates"
        m = find(r"the initial principal amount of (the Class [^;]*);", ex)
        if m:
            for mm in re.finditer(r"Class " + CLS + r" notes is " + MONEY, m.group(1)):
                bal[cls_name(mm.group(1))] = num(mm.group(2))
        # The index level the tables assume: "30-day average SOFR is 4.35068% per annum and remains
        # constant" (2023-B on), "... is 0.29% per annum" (2022-A, 2023-A), "one-month LIBOR is
        # equal at all times to 1.73438%" (2020-A): one level for every period.
        idx = find(r"(?:30-day average SOFR|one-month LIBOR) is (?:equal at all times to )?" + PCT +
                   r"(?: per annum)?(?: and remains constant)?\s*[;,.]", ex)
        m = find(r"the interest rate for (the Class [^;]*);", ex)
        if m:
            for mm in re.finditer(r"Class " + CLS + r" notes is (30-day average SOFR \+ |one-month LIBOR plus )?" + PCT,
                                  m.group(1)):
                r = float(mm.group(3))
                if mm.group(2):
                    if not idx:
                        refuse.append(f"Class {mm.group(1)} floats with no assumed index level")
                        continue
                    r = round(float(idx.group(1)) + r, 6)
                rates[cls_name(mm.group(1))] = r
        floats: dict[str, dict] = {}
        # A cover floater whose ABS Tables assume no index level (2014-1, 2015-1, 2015-2): index +
        # spread, no rate (FACTS.md classes[].rate_index). The index: "The interest rate on the
        # floating rate notes will be based on one-month LIBOR."
        one_m = find(r"interest rate on the floating rate notes will be based on one-month LIBOR", T)

        def floater(c: str, cell: str, row: list) -> None:
            fm = re.fullmatch(r"LIBOR\s*\+\s*" + PCT, cell.strip())
            if fm and one_m:
                floats[cls_name(c)] = {"rate_index": "Libor1M", "spread": float(fm.group(1))}
            else:
                refuse.append(f"Class {c} floats ({' '.join(row[1:4])}): index/spread not read")

        if not bal and not rates:
            # 2019-A: the assumptions name neither; the cover's sizes and (fixed) rates.
            how = "cover: class sizes and interest rates (the ABS Tables' assumptions state none)"
            # The cover: "Initial Principal Amount" (2019-A), "Principal Amount" (2016-A).
            PA = r"(?:Aggregate )?(?:Initial )?Principal Amount"
            for b in blocks:
                if b[0] == "t" and any(re.match(PA, c) for c in b[1][0]) \
                        and any(re.match(r"Interest Rate", c) for c in b[1][0]):
                    h = b[1][0]
                    off = 0 if re.match(r"Class", h[0]) else 1  # the cover's header has no class column
                    pi = next(k for k, c in enumerate(h) if re.match(PA, c)) + off
                    ri = next(k for k, c in enumerate(h) if re.match(r"Interest Rate", c)) + off
                    for r in b[1][1:]:
                        # 2015-1: "Class A-2a Notes Class A-2b Notes ; $ $ ; 164,000,000 164,000,000 ;
                        # 0.80% LIBOR + 0.30% ; ..." - two classes merged in one row: never dropped.
                        mg = re.fullmatch(r"Class " + CLS + r" Notes\s+Class " + CLS + r" Notes", r[0])
                        if mg:
                            # Split the merged cells: "164,000,000 164,000,000", "0.80% LIBOR + 0.30%".
                            cells = [x for x in r[1:] if not re.fullmatch(r"[$%\s]*", x)]
                            bm = re.fullmatch(r"([\d,.]+)\s+([\d,.]+)", cells[0]) if cells else None
                            rm = re.fullmatch(r"(\d+\.\d+%)\s+(LIBOR\s*\+\s*\d+\.\d+%)", cells[1]) if len(cells) > 1 else None
                            if bm and rm:
                                a, bb = cls_name(mg.group(1)), cls_name(mg.group(2))
                                bal[a], bal[bb] = num(bm.group(1)), num(bm.group(2))
                                rates[a] = cell_num(rm.group(1))
                                floater(mg.group(2), rm.group(2), r)
                            else:
                                refuse.append(f"cover row merges Class {mg.group(1)} and Class {mg.group(2)}: not read")
                            continue
                        mm = re.fullmatch(r"Class " + CLS + r" Notes", r[0])
                        if mm and len(r) > max(pi, ri):
                            bal[cls_name(mm.group(1))] = cell_num(r[pi])
                            rt = cell_num(r[ri])
                            if re.search(r"LIBOR|SOFR|Benchmark", " ".join(r)):
                                # 2015-2: "LIBOR+0.25%" on the cover, no LIBOR level in the bullets.
                                floater(mm.group(1), r[ri], r)
                            elif rt is None:
                                refuse.append(f"Class {mm.group(1)} cover rate '{r[ri]}' not a fixed rate")
                            else:
                                rates[cls_name(mm.group(1))] = rt
                    if bal:
                        break
        if not bal:
            raise ValueError("no class sizes in the assumptions or on the cover")
        prorata = find(r"pro rata between the Class A-2a notes and the Class A-2b notes", T)
        # "Interest payments on all of the notes / the notes / each class of notes will have the same
        # priority"; 2016-A: "... on each class of Class A notes ..." (Class B after).
        ip = find(r"Interest payments on (?:all of the|the|each class of|all classes of) (Class A )?notes will have the "
                  r"same priority", T)
        if not ip:
            refuse.append("interest not stated pro rata across the classes")
        classes = []
        for c, b in bal.items():
            if c in floats:
                e = {"name": c, "balance": b, **floats[c], "dayCount": days.get(c, "30/360")}
            elif c in rates:
                e = {"name": c, "balance": b, "rate": rates[c], "dayCount": days.get(c, "30/360")}
            else:
                refuse.append(f"Class {c}: no rate read")
                continue
            if ip and (not ip.group(1) or c.startswith("A")):
                e["interest_group"] = "A"  # interest concurrently and pro rata
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                if not prorata:
                    refuse.append(f"Class {c} split without the pro rata principal sentence")
                e["principal_group"] = g.group(1)
            classes.append(e)
        put("classes", classes, how + (" (floaters: cover index + spread, no assumed level)" if floats else
                                       " (index level as assumed)") + "; summary: day counts")

    with reading("replines"):
        m = find(r"each scheduled monthly payment on each contract is scheduled to be made and is made on the last day "
                 r"of each month(?: commencing in " + MON + r",? (\d{4}))?", ex)
        if m.group(1):
            first = month_key(m.group(1), m.group(2))
        else:
            # 2016-A and earlier: "... made on the last day of each month and each month has 30 days":
            # the first is the month after the cutoff (later deals print exactly that, 2025-A: cutoff
            # April 30, "commencing in May 2025").
            y, mo = int(f["cutoff"][:4]), int(f["cutoff"][5:7])
            first = f"{y + mo // 12:04d}-{mo % 12 + 1:02d}"
        lines, total = [], None
        for b in blocks[i0 + 1:i1]:
            if b[0] != "t":
                continue
            head = " ".join(b[1][0])
            if not (re.match(r"Pool", head) and "Original Term" in head and "Remaining Term" in head):
                continue
            for r in b[1][1:]:
                if re.match(r"Total", r[0]) and len(r) > 1:
                    total = cell_num(r[1])
                elif len(r) == 1 and cell_num(r[0]) is not None:
                    total = cell_num(r[0])  # 2016-A: the total row has no label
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
        # Checked against the bullet "the initial pool balance is $X" (2021-B on), else the table's
        # total row (2025-A's "Total/Weighted Average" misprints 574,404,940.11 for 584,404,940.11,
        # the bullet's figure and the rows' sum).
        mm = find(r"the initial pool balance is " + MONEY, ex)
        check = num(mm.group(1)) if mm else total
        if check is None or abs(check - sum(x[0] for x in lines)) > 0.02:
            refuse.append("hypothetical pools do not add to the assumed initial pool balance / printed total")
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
        # 2013-1, 2014-1: "will be the greatest of: • the lesser of: (i) 8.00% of the pool balance as of
        # the last day of the related due period; and (ii) 4.50% of the initial pool balance; • 2.00% of
        # the initial pool balance; and • [trigger]"; 2015-1 the same per "If Class A-2b notes are
        # outstanding". A share of the current pool capped then floored at shares of the initial pool.
        # The third bullet holds the prior target while a cumulative loss trigger is in effect; the
        # ABS Tables assume no losses, so it never is. -> `oc_target_pct` (current pool),
        # `oc_cap_pct_cutoff`, `oc_minimum_pct_cutoff`; 2015-1's second regime `oc_after_paid` A2B.
        st = find(r"overcollateralization target amount (?:for any payment date )?will (?:be the greatest of|vary depending)", T)
        if st:
            # Between the parts: bullets, "(i) ;" cells and the filer's table markup
            # ('COMMAND=ADD_TABLEWIDTH,"100%"'), hence a bounded gap, not [^%].
            gap = r".{0,500}?"
            rx = (r"the greatest of\s*:?" + gap + r"the lesser of" + gap + PCT + r" of the pool balance as of the last "
                  r"day of the related due period" + gap + r"\(ii\)\W*" + PCT + r" of the initial pool balance" + gap + r"•\s*" + PCT +
                  r" of the initial pool balance;?\s*(?:and)?" + gap + r"if a cumulative loss trigger (?:is in effect for that "
                  r"payment date|for that payment date is in effect), the overcollateralization target amount for the "
                  r"immediately preceding payment date")
            # (2012-1 prints "if a cumulative loss trigger for that payment date is in effect".)
            regs = list(re.finditer(rx, T[st.start():st.start() + 6000], re.I | re.S))
            if not regs:
                raise ValueError("stepping OC target: the greatest of / the lesser of not read")
            vary = "vary" in st.group(0)
            if len(regs) != (2 if vary else 1):
                raise ValueError(f"stepping OC target: {len(regs)} regimes read")
            if vary:
                seg = T[st.start():st.start() + 6000]
                if not (re.search(r"If Class A-2b notes are outstanding on such payment date, the greatest of", seg[:regs[0].end()], re.I)
                        and re.search(r"If no Class A-2b notes are outstanding on such payment date, the greatest of",
                                      seg[regs[0].end():regs[1].end()], re.I)):
                    raise ValueError("stepping OC target: the two regimes are not 'Class A-2b outstanding' / 'no Class A-2b'")
                if regs[0].group(2, 3) != regs[1].group(2, 3):
                    raise ValueError("stepping OC target: the cap or the minimum differs between the regimes")
            r0 = regs[0]
            put("oc_target_pct", float(r0.group(1)), "summary: OC target, the lesser of (i) x% of the pool balance as of the last day of the related due period")
            put("oc_cap_pct_cutoff", float(r0.group(2)), "summary: OC target, ... and (ii) x% of the initial pool balance")
            put("oc_minimum_pct_cutoff", float(r0.group(3)), "summary: OC target, the greatest of ... x% of the initial pool balance")
            # The builder's target is min(max(share x pool, floor), cap), then the minimum: the
            # lesser-of has no floor term of its own (the 2.00% is the minimum, applied after the cap).
            put("oc_floor_pct_cutoff", 0.0, "summary: OC target, the lesser of (i) and (ii) has no floor; the greatest-of term is oc_minimum_pct_cutoff")
            if vary:
                put("oc_after_paid", {"class": "A2B", "pct": float(regs[1].group(1))},
                    "summary: OC target, If no Class A-2b notes are outstanding on such payment date, ... x% of the pool balance")
        else:
            m = find(r"overcollateralization target amount for any payment date will be " + PCT + r" of the " + BASE, T)
            put("oc_target_pct", float(m.group(1)), f"summary: overcollateralization target amount (x% of the {m.group(2)})")
            # With a YSOC the builder's initial base is already the adjusted pool (pool - closing YSOC).
            if m.group(2).startswith("initial adjusted") and not f.get("ysoc"):
                raise ValueError("OC target on the initial adjusted pool balance with no YSOC schedule")
            if f.get("ysoc") and not m.group(2).startswith("initial adjusted"):
                raise ValueError("OC target on the initial pool balance on a YSOC deal")
            put("oc_base", "initial", f"summary: the target is a share of the {m.group(2)}")

    with reading("reserve_pct_cutoff"):
        # "will equal the lesser of (x) 0.25% of the initial adjusted pool balance and (y) the
        # aggregate outstanding principal amount of the notes" (2020-A on; the builder's reserve is
        # released as the notes pay off), "will equal 0.25% of the initial pool balance" (2019-A,
        # 2015-2), "will be $754,527.16" (2016-A).
        st = find(r"amount required to be on deposit in the reserve fund on each payment date will equal the greater of:?\W*"
                  + PCT + r" of the pool balance held by the issuing entity as of the last day of the immediately preceding "
                  r"calendar month[^;]*;\W*(?:and\W*)?" + PCT + r" of the initial pool balance", T)
        if st:
            # 2013-1 .. 2015-1: the reserve follows the current pool down to a floor ("(or, if a
            # reserve fund trigger is in effect ..., 6.00% ...)": a cumulative loss trigger, never in
            # effect with no losses). The closing deposit: "On the closing date, the depositor will
            # deposit an amount equal to 1.00% of the initial pool balance into the reserve fund".
            d = find(r"the depositor will deposit an amount equal to " + PCT + r" of the initial pool balance into the reserve fund", T)
            if not d:
                raise ValueError("reserve on the current pool: the closing date deposit not read")
            put("reserve_pct_cutoff", float(d.group(1)), "reserve fund: the depositor will deposit x% of the initial pool balance (closing)")
            put("reserve_pct_current", float(st.group(1)), "summary: reserve required amount, the greater of x% of the pool balance ...")
            put("reserve_floor_pct_cutoff", float(st.group(2)), "summary: reserve required amount, ... and x% of the initial pool balance")
            if not find(r"in no event shall the reserve fund required amount be greater than the aggregate outstanding principal amount of the notes", T):
                raise ValueError("reserve on the current pool: the cap at the notes not printed")
        else:
            m = find(r"amount required to be on deposit in the reserve fund on each payment date will (?:equal|be) "
                     r"(?:the lesser of \(x\) )?(?:" + PCT + r" of the " + BASE + r"|" + MONEY + r")[ .]", T)
            if m.group(3):
                pool = sum(x[0] for x in f["replines"])
                put("reserve_pct_cutoff", num(m.group(3)) / pool * 100,
                    f"summary: reserve fund required amount ${m.group(3)} (as a share of the cut-off pool)")
            else:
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
                # The two WAL rows end the class's table, in either order (2019-A: Maturity first).
                if re.match(r"Weighted Average Life to Call", r[0], re.I):
                    for c in cur:
                        wal_call[c] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    for c in cur:
                        wal_mat[c] = [cell_num(x) for x in r[1:]]
                if all(c in wal_call and c in wal_mat for c in cur):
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
