#!/usr/bin/env python3
"""Read a Porsche Financial Auto Securitization Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Porsche Financial Auto Securitization Trust 2026-1 template:

* "Maturity and Prepayment Considerations": the ABS definition (on the original number of
  receivables), the ABS Tables' bullets ("the issuing entity holds 7 pools of receivables ..." with
  the pool table "Pool | Aggregate Outstanding Principal Balance | APR | Assumed Cut-off Date |
  Original Term ... | Remaining Term ...", the coupon rates the tables assume ("per annum fixed coupon
  rates"), the class sizes the tables assume for the A-2a / A-2b split, "each scheduled payment on
  the receivables is made on the last day of each month commencing in <Month YYYY>", the payment
  dates and the first one, "the offered notes are purchased on the closing date of <date>", the day
  counts, the servicing fee with its first-period fraction (cut-off to the end of the initial
  Collection Period, 30-day months), "all other fees and expenses are equal to $X per annum", the
  initial overcollateralization "maintained on each payment date", the reserve deposit) and one
  "Percent of the Initial Note Balance at Various ABS Percentages" table a class ("Class A-2a Notes
  and Class A-2b Notes" share one), ending in "Weighted Average Life (Years) to Call / to Maturity";
* the glossary's "Principal Distribution Amount" (the notes over the Adjusted Pool Balance minus the
  overcollateralization amount: OC held at its initial dollars), the yield supplement
  overcollateralization schedule (two Payment Date / amount pairs side by side, Closing Date row
  first) and the clean-up call (10% of the Net Pool Balance as of the cut-off date).

    python auto_parse_porsche.py <424b.htm> > facts.json
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import MONEY, MONTHS, PCT, Doc, facts_reader, find, num

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Dates; the year may be split by a space ("September 30, 20 26").
DATE = MON + r"\s+(\d{1,2}),\s*(\d{2}\s?\d{2})"
# Class names as printed: A-1, A-2a, A-2b, A-3, A-4 (hyphens may be non-breaking).
CLS = r"([A-Z](?:[-‑]\d+[a-zA-Z]?)?)"


def to_date(m, k: int = 1) -> str:
    return dt.date(int(re.sub(r"\s", "", m.group(k + 2))), MONTHS[m.group(k).lower()], int(m.group(k + 1))).isoformat()


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s.upper())


def cell_num(s: str):
    s = re.sub(r"(?<=\d)\s+(?=[,.\d])", "", s.replace("$", "").replace("%", "").strip()).replace(",", "")
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(re.sub(r'[^0-9]', '', year)):04d}-{MONTHS[mon.lower()]:02d}"


def add_month(key: str, k: int) -> str:
    y, m = divmod(int(key[:4]) * 12 + int(key[5:7]) - 1 + k, 12)
    return f"{y:04d}-{m + 1:02d}"


def days_30_360(a: str, b: str) -> int:
    (y1, m1, d1), (y2, m2, d2) = ((int(x[:4]), int(x[5:7]), int(x[8:10])) for x in (a, b))
    return 360 * (y2 - y1) + 30 * (m2 - m1) + min(d2, 30) - min(d1, 30)


def parse(html: str) -> dict:
    doc = Doc(html)
    # Word page-number field codes ("Field: Page; Sequence: 80; Value: 1") are lines of their own,
    # sometimes inside a sentence that runs across the page.
    T = re.sub(r"\n(?:(?:S-\s*)?Field:[^\n]*\n)+", "\n", doc.text)
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-loan"], "family")
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Porsche Financial Auto Securitization Trust,? (\d{4})-(\d+)", T)
        put("name", f"Porsche Financial Auto Securitization Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"PFAST-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "pfast", "cover")

    # The ABS Tables' assumptions: from their introduction to the first decrement table.
    m = find(r"\(the \"\s*ABS Tables\s*\"\)", T)
    i = m.start() if m else -1
    j = T.find("Percent of the Initial", i) if i >= 0 else -1
    ex = T[i:j if j > i else i + 40000] if i >= 0 else ""

    with reading("abs_from_origination"):
        m = find(r"assumes a rate of prepayment each month which is related to the original number of receivables", T)
        if m:
            put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("cutoff"):
        # "collections on the receivables received after the close of business on August 31, 2026,
        # which we refer to as the "cut-off date"".
        m = find(r"after the close of business on " + DATE + r",? which we refer to as the \"\s*cut-?off date", T)
        put("cutoff", to_date(m), "summary: cut-off date")
    with reading("closing"):
        m = find(r"the (?:offered )?notes are purchased on (?:the closing date of )?" + DATE, ex)
        put("closing", to_date(m), "assumption: notes purchased on the closing date")
    with reading("first_dist"):
        m = find(r"payments on the notes are paid in cash on each payment date commencing " + DATE +
                 r",?\s*and on the (\d{1,2})\s*(?:st|nd|rd|th) calendar day of each subsequent month", ex)
        put("first_dist", to_date(m), "assumption: payment dates")
        put("pay_day", int(m.group(4)), "assumption: payment dates")

    with reading("servicing_pct"):
        # "the product of (1) 1.00%; (2) one-twelfth (or, in the case of the first payment date, a
        # fraction, the numerator of which is the number of days from but not including the cut-off
        # date to and including the last day of the first Collection Period (based on a 30-day month)
        # and the denominator of which is 360); and (3) the Net Pool Balance".
        m = find(r"the servicing fee for any payment date will be an amount equal to the product of \(1\) " + PCT +
                 r"\s*[;,]\s*\(2\) one-twelfth( \(or, in the case of the first payment date, a fraction, the numerator of which "
                 r"is the number of days from but not including the cut-?off date to and including the last day of the "
                 r"first Collection Period \(based on a 30-day month\) and the denominator of which is 360\))?", ex)
        put("servicing_pct", float(m.group(1)), "assumption: servicing fee")
        if m.group(2):
            # "Collection Period" means ... (or, in the case of the initial Collection Period, the
            # period commencing on the close of business on the cut-off date and ending on October 31, 2026).
            e = find(r"in the case of the initial Collection Period, the period commencing on the close of business on "
                     r"the cut-?off date and ending on " + DATE, T)
            put("first_period_servicing_days", days_30_360(f["cutoff"], to_date(e)),
                f"assumption: servicing fee, cut-off to the end of the initial Collection Period ({to_date(e)}), 30/360")
    with reading("other_fees"):
        m = find(r"all other fees and expenses are equal to " + MONEY + r" per annum", ex)
        if m:
            put("other_fees", round(num(m.group(1)) / 12, 2),
                f"assumption: all other fees and expenses ${m.group(1)} per annum, a twelfth a month")
        else:
            m = find(r"all other fees and expenses are (?:equal to )?zero", ex)
            put("other_fees", 0 if m else None, "assumption: all other fees and expenses are zero")
            if not m:
                raise ValueError("no other-fees assumption")

    # Rates the tables assume: "per annum fixed coupon rates: Class A-1 notes, 4.384%; Class A-2a
    # notes, 4.83%; Class A-2b notes, 4.10000%; ... and Class A-4 notes, 5.49%".
    rates: dict[str, float] = {}
    with reading("rates"):
        m = find(r"interest accrues on the notes at the following (?:per annum )?(?:fixed )?coupon rates:([^\n]*)", ex)
        for mm in re.finditer(r"Class " + CLS + r" notes,?\s*" + PCT, m.group(1), re.I):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))

    # Day counts: "the Class A-1 notes and the Class A-2b notes will be paid interest on the basis of
    # the actual number of days elapsed ... and a 360-day year".
    days: dict[str, str] = {}
    with reading("day counts"):
        m = find(r"((?:the )?Class [^;\n]{0,200}?) will be paid interest on the basis of the actual number of days", ex)
        if m:
            for c in re.findall(r"Class " + CLS + r" notes", m.group(1), re.I):
                days[cls_name(c)] = "Actual/360"

    # Class sizes: the cover's table, replaced by the sizes the assumptions state.
    bal: dict[str, float] = {}
    with reading("class sizes"):
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            if not (rows and any(re.search(r"Principal Amount", c) for c in rows[0])
                    and any(re.match(r"Interest Rate", c) for c in rows[0])):
                continue
            for r in rows[1:]:
                mm = re.fullmatch(r"Class " + CLS + r" Notes(?:\s*\(\d\))?", r[0].strip(), re.I)
                v = cell_num(r[1]) if len(r) > 1 else None
                if mm and v is not None:
                    bal.setdefault(cls_name(mm.group(1)), v)
            if bal:
                tot = next((cell_num(r[1]) for r in rows if re.match(r"Total", r[0]) and len(r) > 1), None)
                if tot is not None and abs(tot - sum(bal.values())) > 0.5:
                    refuse.append("cover class sizes do not add to the cover total")
                break
        how = "cover class table"
        # "the initial principal amounts of the Class A-2a notes and the Class A-2b notes are
        # $205,500,000 and $120,000,000, respectively".
        for mm in re.finditer(r"the initial principal amounts of the Class " + CLS + r" notes and the Class " + CLS +
                              r" notes are " + MONEY + r" and " + MONEY + r",? respectively", ex, re.I):
            a, b2 = cls_name(mm.group(1)), cls_name(mm.group(2))
            va, vb = num(mm.group(3)), num(mm.group(4))
            if a in bal and b2 in bal and abs(bal[a] + bal[b2] - va - vb) > 0.5:
                refuse.append(f"assumed Class {a}/{b2} sizes do not add to the cover's")
            bal[a], bal[b2] = va, vb
            how = "cover class table; sizes the ABS Tables assume"

    with reading("classes"):
        order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
        classes = []
        for c in sorted(rates, key=order):
            if c not in bal:
                refuse.append(f"Class {c}: no principal amount read")
                continue
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days.get(c, "30/360")}
            if c.startswith("A"):
                e["interest_group"] = "A"  # interest on all classes has the same priority, pro rata
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        for g in {c["principal_group"] for c in classes if "principal_group" in c}:
            ks = [c["name"] for c in classes if c.get("principal_group") == g]
            # "second, to the Class A-2a noteholders and the Class A-2b noteholders, ratably".
            printed = lambda c: f"{c[0]}[-‑]{c[1:-1]}{c[-1]}"  # A2A -> A-2a
            if len(ks) != 2 or not find(r"to the Class " + printed(ks[0]) + r" noteholders and the Class " +
                                        printed(ks[1]) + r" noteholders, ratably", T):
                refuse.append(f"Class {g} split without the ratable principal sentence")
        if set(bal) - set(rates):
            refuse.append("classes on the cover with no assumed rate: " + ", ".join(sorted(set(bal) - set(rates))))
        if classes:
            put("classes", classes, how + "; assumed coupon rates; day counts")

    # Hypothetical pools: every pool's first scheduled payment is the month the bullets name.
    lines: list = []
    with reading("replines"):
        m = find(r"each scheduled payment on the receivables is made on the last day of each month commencing in "
                 + MON + r",?\s+(\d{2}\s?\d{2})", ex)
        first = month_key(m.group(1), m.group(2))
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
            kc = next((k for k, c in enumerate(hdr) if re.search(r"Cut-?off Date", c, re.I)), None)
            for r in b[1][1:]:
                if len(r) < len(hdr) or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, orig, rem = (cell_num(r[k]) for k in (kb, kr, ko, km))
                if None in (balv, apr, orig, rem):
                    refuse.append(f"hypothetical pool {r[0]} unreadable")
                    continue
                if kc is not None and f.get("cutoff"):
                    mm = re.fullmatch(DATE, r[kc])
                    if not mm or to_date(mm) != f["cutoff"]:
                        refuse.append(f"hypothetical pool {r[0]}: assumed cut-off date {r[kc]} is not the cut-off date")
                if balv == 0:
                    continue
                lines.append([balv, apr, first, int(orig), int(rem)])
            tot = next((cell_num(r[1]) for r in b[1] if r[0].startswith("Total") and len(r) > 1), None)
            if tot is not None and abs(tot - sum(x[0] for x in lines)) > 0.02:
                refuse.append("hypothetical pools do not add to their printed total")
        if lines:
            put("replines", lines, "ABS Tables: hypothetical pools; first payment month from the payment bullet")
        sm = find(r"an aggregate outstanding principal balance of " + MONEY, T)
        if sm and lines and abs(num(sm.group(1)) - sum(x[0] for x in lines)) > 0.02:
            refuse.append("hypothetical pools do not add to the summary's pool balance")

    with reading("cleanup_pct"):
        m = find(r"Net Pool Balance as of the last day of the related Collection Period is less than or equal to " + PCT +
                 r" of the Net Pool Balance as of the cut-?off date", T)
        put("cleanup_pct", float(m.group(1)), "optional redemption (clean-up call)")

    # Yield supplement overcollateralization schedule: "Payment Date ; Yield Supplement
    # Overcollateralization Amount ($) ; Payment Date ; ..." pairs, runs over two tables; first row
    # Closing Date; "July 2033 and thereafter ; 0.00".
    ysoc: list = []
    with reading("ysoc"):
        seen: dict[str, float] = {}
        closing_v = None
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            hdr = rows[0]
            if not (len(hdr) >= 2 and re.match(r"Payment Date", hdr[0])
                    and re.search(r"Yield Supplement Overcollateralization Amount", hdr[1], re.I)):
                continue
            pairs = [k for k in range(0, len(hdr) - 1, 2) if re.match(r"Payment Date", hdr[k])]
            for r in rows[1:]:
                for k in pairs:
                    if k + 1 >= len(r):
                        continue
                    lab, v = r[k], cell_num(r[k + 1])
                    if v is None:
                        continue
                    if re.match(r"Closing Date", lab):
                        closing_v = v
                    elif mm := re.match(MON + r",?\s+(\d{4})", lab):
                        key = month_key(mm.group(1), mm.group(2))
                        if key in seen:
                            refuse.append(f"YSOC schedule states {key} twice")
                        seen[key] = v
        if closing_v is not None and seen and f.get("first_dist") and f.get("closing"):
            # The Closing Date row keys the closing month (the month before the first payment date
            # if the deal closes in the first payment's month).
            ck = f["closing"][:7]
            fk = f["first_dist"][:7]
            if ck >= fk:
                ck = add_month(fk, -1)
            sch = [[ck, closing_v]] + [[k, seen[k]] for k in sorted(seen)]
            if sch[1][0] != fk:
                refuse.append("YSOC schedule does not start at the first payment date")
            months = [x[0] for x in sch[1:]]
            if any(add_month(a, 1) != b2 for a, b2 in zip(months, months[1:])):
                refuse.append("YSOC schedule skips a month")
            sm = find(r"As of the closing date, the yield supplement overcollateralization amount will equal " + MONEY, T)
            if sm and abs(num(sm.group(1)) - closing_v) > 0.01:
                refuse.append("YSOC Closing Date row differs from the text's closing-date amount")
            ysoc = sch
            put("ysoc", ysoc, "yield supplement overcollateralization amount schedule (first row: Closing Date)")
        elif find(r"yield supplement overcollateralization amount", T):
            refuse.append("a yield supplement overcollateralization amount whose schedule this parser could not read")

    pool = sum(x[0] for x in lines)
    adj = pool - (ysoc[0][1] if ysoc else 0.0)

    with reading("reserve_pct_cutoff"):
        # "the reserve account is funded with an amount equal to $2,335,897.44" (0.25% of the
        # Adjusted Pool Balance as of the cut-off date; the builder's base is the cut-off pool).
        m = find(r"the reserve account is funded with an amount equal to " + MONEY, ex)
        r_amt = num(m.group(1))
        g = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means, for any payment date, an amount not less than " + PCT +
                 r" of the Adjusted Pool Balance as of the cut-?off date", T)
        if g and adj and abs(float(g.group(1)) / 100 * adj - r_amt) > 1.0:
            refuse.append("assumed reserve deposit is not the Specified Reserve Account Balance's share of the Adjusted Pool Balance")
        put("reserve_pct_cutoff", r_amt / pool * 100,
            f"assumption: reserve account funded with ${m.group(1)}, over the cut-off pool")

    notes = sum(c["balance"] for c in f.get("classes", []))
    with reading("oc_target"):
        # "the initial amount of overcollateralization as of the closing date is equal to
        # $23,358,975.71 and such overcollateralization amount is maintained on each payment date";
        # "Principal Distribution Amount" = the notes over (the Adjusted Pool Balance minus the
        # overcollateralization amount).
        m = find(r"the initial amount of overcollateralization as of the closing date is equal to " + MONEY +
                 r" and such overcollateralization amount is maintained on each payment date", ex)
        pda = find(r"\"\s*Principal Distribution Amount\s*\"\s*means, for any payment date, an amount equal to the excess, "
                   r"if any, of \(a\) the aggregate outstanding principal amount of the notes as of the immediately preceding "
                   r"payment date .{0,200}? over \(b\) the excess of the Adjusted Pool Balance as of the last day of the related "
                   r"Collection Period minus the overcollateralization amount", T)
        if not pda:
            raise ValueError("Principal Distribution Amount is not the fixed-overcollateralization form")
        oc = num(m.group(1))
        if lines and classes and abs(notes + oc - adj) > 1.0:
            refuse.append("adjusted pool at cut-off (pool less closing-date YSOC) does not equal notes plus initial OC")
        put("oc_target_pct", 0.0, "glossary: Principal Distribution Amount keeps the overcollateralization amount")
        put("oc_floor_amt", oc, "assumption: initial overcollateralization, maintained on each payment date")

    # Decrement tables: the caption "Percent of the Initial Note Balance at Various ABS Percentages",
    # then "Class A-1 Notes" (or "Class A-2a Notes and Class A-2b Notes") as a paragraph; a class's
    # table continues over the page without a caption.
    with reading("decrement tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        caption = False
        for b in doc.blocks:
            if b[0] == "p":
                if caption and re.fullmatch(r"Class " + CLS + r" Notes(?: and Class " + CLS + r" Notes)?", b[1], re.I):
                    mm = re.fullmatch(r"Class " + CLS + r" Notes(?: and Class " + CLS + r" Notes)?", b[1], re.I)
                    cur = [cls_name(x) for x in mm.groups() if x]
                caption = bool(re.fullmatch(r"Percent of the Initial Note Balance at Various ABS Percentages", b[1], re.I))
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
                            refuse.append(f"Class {cur[0]} table prints other ABS speeds")
                if re.match(r"Weighted Average Life \(Years\) to Call", r[0], re.I):
                    for c in cur:
                        wal_call[c] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life \(Years\) to Maturity", r[0], re.I):
                    for c in cur:
                        wal_mat[c] = [cell_num(x) for x in r[1:]]
            if cur[0] in wal_mat:
                cur = None
        names = [c["name"] for c in f.get("classes", [])]
        if set(wal_call) != set(names):
            refuse.append("decrement tables do not cover the classes: tables " + ", ".join(sorted(wal_call)) +
                          "; classes " + ", ".join(names))
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
