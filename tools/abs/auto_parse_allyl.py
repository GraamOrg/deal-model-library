#!/usr/bin/env python3
"""Facts for an Ally Auto Receivables Trust SN (lease) deal (AART 20xx-SNn) from its 424B. Deterministic,
no model.

The lease assets sit in Ally Central Originating Lease Trust (ACOLT), which issues "secured notes" to the
issuing entity; the notes are paid from the secured notes. The prospectus prints, in its "Schedule of
Remaining Monthly Lease Payments and Lease Residuals", the monthly lease payments and residuals the pool
pays each month and the "Outstanding Aggregate ABS Value" they leave, and its WAL tables run that schedule
at percentages of a "100% Prepayment Assumption" of ABS rates by month of lease life. The facts are those
the shared builder (`auto.py`, lease branch) takes: see FACTS.md.

One template 2012-SN1 .. 2015-SN1. A fact the document does not state is left out, and the loop refuses
the deal naming it.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONTHS, Doc, facts_reader, find, num, to_date

#: |PV of the schedule at its rate - the opening ABS value| / that value.
PV_TOLERANCE = 0.001
#: The widest spread (annual percent) between the rates the printed values imply month by month (10-90%).
RATE_SPREAD = 0.05
#: Month counts spelled out, one first.
WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"]
#: "the Class A-2a Notes" -> "A2A".
CLS = r"Class ([A-Z](?:-\d[a-z]?)?) Notes"


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def amount(cell: str) -> float:
    """A schedule cell: "1,192,176,908.06", or "-" for none."""
    c = cell.replace("$", "").strip()
    return 0.0 if c in ("-", "") else num(c)


def read_curve(text: str) -> list[float]:
    """The 100% Prepayment Assumption as ABS % by month of lease life, month 1 first, from Ally's three
    clauses: "(1) In month one, prepayments will occur at 0.025% ABS and increase by approximately 0.0298%
    ABS each month until reaching 0.80% ABS in the 27th month of the lease term; (2) Prepayments will then
    increase by approximately 0.1214% ABS each month until reaching 1.65% ABS in the 34th month of the
    lease term; and (3) Prepayments will remain at 1.65% ABS in months 34 through 36 of the lease term and
    decrease to 1.35% ABS in the 37th month of the lease term and remain at that level until the lease has
    been paid in full." The "approximately" steps are the straight line between the stated ends (0.025 +
    26 x 0.0298 = 0.7998); a step that is not that line within its rounding raises."""
    m = find(r"\(1\) In month one, prepayments will occur at ([\d.]+)% ABS and increase by approximately ([\d.]+)% ABS "
             r"each month until reaching ([\d.]+)% ABS in the (\d+)(?:st|nd|rd|th) month of the lease term; "
             r"\(2\) Prepayments will then increase by approximately ([\d.]+)% ABS each month until reaching ([\d.]+)% "
             r"ABS in the (\d+)(?:st|nd|rd|th) month of the lease term; and (?:S-\d+ Table of Contents )?"
             r"\(3\) Prepayments will remain at ([\d.]+)% ABS in months (\d+) through (\d+) of the lease term and "
             r"decrease to ([\d.]+)% ABS in the (\d+)(?:st|nd|rd|th) month of the lease term and remain at that "
             r"level until the lease has been paid in full", text)
    if not m:
        raise ValueError("no prepayment assumption sentence")
    a0, st1, a1, m1 = float(m.group(1)), float(m.group(2)), float(m.group(3)), int(m.group(4))
    st2, a2, m2 = float(m.group(5)), float(m.group(6)), int(m.group(7))
    hold, h0, h1 = float(m.group(8)), int(m.group(9)), int(m.group(10))
    last, m3 = float(m.group(11)), int(m.group(12))
    if hold != a2 or h0 != m2 or m3 != h1 + 1:
        raise ValueError("prepayment assumption clauses do not join")
    curve = [a0]
    for k in range(2, m1 + 1):
        curve.append(a0 + (a1 - a0) * (k - 1) / (m1 - 1))
    if abs((a1 - a0) / (m1 - 1) - st1) > 0.00006:
        raise ValueError(f"first ramp step {(a1 - a0) / (m1 - 1):.5f} is not about {st1}")
    for k in range(m1 + 1, m2 + 1):
        curve.append(a1 + (a2 - a1) * (k - m1) / (m2 - m1))
    if abs((a2 - a1) / (m2 - m1) - st2) > 0.00006:
        raise ValueError(f"second ramp step {(a2 - a1) / (m2 - m1):.5f} is not about {st2}")
    curve += [hold] * (h1 - m2)
    curve.append(last)
    if len(curve) != m3:
        raise ValueError("curve has gaps")
    return [round(x, 6) for x in curve]


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    # Page furniture inside a sentence ("... and\nS-35\nTable of Contents\n(3) ...").
    T1 = re.sub(r"\s*\n\s*", " ", T)
    f, put, reading = facts_reader()
    refusals: list[str] = []
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"Ally Auto Receivables Trust (\d{4})-(SN\d)", T)
        put("name", f"Ally Auto Receivables Trust {m.group(1)}-{m.group(2).upper()}", "cover")
        put("deal_id", f"ALLYA-{m.group(1)}-{m.group(2).upper()}", "cover")

    with reading("cutoff"):
        # "payments due under the leases on and after a cutoff date of March 1, 2015; we refer to that date
        # as the " cutoff date ""
        m = find(r"on and after a cutoff date of " + DATE, T1)
        put("cutoff", to_date(m), "summary")
    with reading("closing"):
        # ABS assumption "(13) the closing date occurs on March 31, 2015;"
        m = find(r"\(\d+\) the closing date occurs on " + DATE, T1)
        put("closing", to_date(m), "ABS table assumptions")
    with reading("first payment date"):
        # "(8) ... each distribution date is assumed to be the twentieth day of each applicable month ...,
        # commencing May 20, 2015;"
        m = find(r"each distribution date is assumed to be the (\w+) day of each applicable month whether or not that "
                 r"day is a business day, commencing " + DATE, T1)
        day = int(m.group(3))
        if day != {"fifteenth": 15, "twentieth": 20, "twenty-fifth": 25}.get(m.group(1).lower()):
            raise ValueError(f"first date {m.group(3)} is not the {m.group(1)}")
        put("first_dist", f"{m.group(4)}-{MONTHS[m.group(2).lower()]:02d}-{day:02d}", "ABS table assumptions")
        put("pay_day", day, "ABS table assumptions")

    # Classes: every class's amount from the capitalization table ("Class A-2a Asset Backed Notes ;
    # 250,000,000"), the rates from the ABS assumption, the A-2 split the assumption states.
    with reading("classes"):
        cap = {}
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                mm = re.fullmatch(r"Class ([A-Z](?:-\d[a-z]?)?) Asset Backed Notes", r[0]) if len(r) == 2 else None
                if mm and re.fullmatch(r"[\d,]+", r[1]):
                    cap[cls_name(mm.group(1))] = num(r[1])
            if cap:
                break
        if not cap:
            raise ValueError("no capitalization table")
        # Check the offered classes against the cover ("A-2a Notes ; A-2b Notes ; ..." over "Principal Amount
        # ; $250,000,000 ; ..."; 2012 "Class A-1 Notes ; Class A-2 Notes ; ...").
        cover_names, cover_amts = None, None
        for k, v in doc.blocks[:80]:
            if k != "t":
                continue
            for r in v:
                if all(re.fullmatch(r"(?:Class )?[A-Z]-\d[a-z]? Notes", x) for x in r) and len(r) >= 2:
                    cover_names = [cls_name(re.sub(r"^Class | Notes$", "", x)) for x in r]
                elif r[0] == "Principal Amount" and cover_names:
                    cover_amts = [num(x) for x in r[1:]]
            if cover_amts:
                break
        if not cover_amts or len(cover_amts) != len(cover_names):
            raise ValueError("no cover class table")
        for n, a in zip(cover_names, cover_amts):
            if cap.get(n) != a:
                raise ValueError(f"cover Class {n} {a:,.0f} is not the capitalization table's {cap.get(n)}")
        # "(9) interest accrues on the Class A-1 Notes, the Class A-2a Notes, ... and the Class C Notes at a
        # fixed interest rate of 0.40000%, 1.26%, ..., 2.78%, respectively, per annum and none of the notes
        # accrue interest at a floating rate;"
        m = find(r"\(\d+\) interest accrues on ((?:(?:and )?(?:the )?" + CLS + r",? )+)at a fixed interest rate of "
                 r"((?:[\d.]+%,? (?:and )?)+)respectively, per annum and none of the notes accrue interest at a floating rate",
                 T1)
        names = [cls_name(x) for x in re.findall(CLS, m.group(1))]
        rts = [float(x) for x in re.findall(r"([\d.]+)%", m.group(m.lastindex))]
        if len(names) != len(rts):
            raise ValueError(f"{len(names)} classes, {len(rts)} assumed rates")
        rates = dict(zip(names, rts))
        # 2014-SN1/-SN2: A-2a (fixed) and A-2b (LIBOR) issued, but the assumption names one "Class A-2 Notes"
        # at one fixed rate ("the Class A-2 Notes ... at a fixed interest rate of ..., 0.97%, ... and none of
        # the notes accrue interest at a floating rate"), 30/360 ("all notes (other than the Class A-1
        # Notes)"): both parts, paid pro rata, at that rate.
        if "A2" in rates and "A2" not in cap and {"A2A", "A2B"} <= set(cap):
            rates["A2A"] = rates["A2B"] = rates.pop("A2")
        # "(10) the principal amount of the Class A-2 Notes is allocated to the Class A-2a Notes in the amount
        # of $250,000,000 and to the Class A-2b Notes in the amount of $230,000,000;"
        split = find(r"the principal amount of the Class A-2 Notes is allocated to the Class A-2a Notes in the amount of "
                     r"\$([\d,]+) and to the Class A-2b Notes in the amount of \$([\d,]+)", T1)
        bal = dict(cap)
        if split:
            if not {"A2A", "A2B"} <= set(cap):
                raise ValueError("A-2 split stated but no A-2a/A-2b classes")
            bal["A2A"], bal["A2B"] = num(split.group(1)), num(split.group(2))
            if abs(bal["A2A"] + bal["A2B"] - cap["A2A"] - cap["A2B"]) > 1:
                raise ValueError("A-2 split does not add up to the A-2 notes")
        # "(11) interest accrues on all notes (other than the Class A-1 Notes and the Class A-2b Notes) based on
        # a 360-day year consisting of twelve 30-day months and interest accrues on the Class A-1 Notes and the
        # Class A-2b Notes based on actual days elapsed ..."
        m = find(r"\(\d+\) interest accrues on all notes \(other than ([^)]*)\) based on a 360-day year consisting of "
                 r"twelve 30-day months and interest accrues on (.*?) based on actual days elapsed", T1)
        a360 = {cls_name(x) for x in re.findall(CLS, m.group(1))}
        if a360 != {cls_name(x) for x in re.findall(CLS, m.group(2))}:
            raise ValueError("actual/360 classes named twice differently")
        classes = []
        for name, b in bal.items():
            if name not in rates:
                raise ValueError(f"no assumed rate for Class {name}")
            c = {"name": name, "balance": b, "rate": rates[name],
                 "dayCount": "Actual/360" if name in a360 else "30/360"}
            if name in ("A2A", "A2B"):
                c["principal_group"] = "A2"
            classes.append(c)
        if set(rates) - set(bal):
            raise ValueError(f"assumed rates for classes not issued: {sorted(set(rates) - set(bal))}")
        put("classes", classes, "capitalization table + ABS table assumptions")

    with reading("servicing fee"):
        # "(16) the basic servicing fee is equal to 1.00% per annum, based on twelve 30 day months. All other
        # fees and expenses are equal to zero."
        m = find(r"the basic servicing fee is equal to ([\d.]+)% per annum, based on twelve 30 day months\. All other "
                 r"fees and expenses are equal to zero", T1)
        put("servicing_pct", float(m.group(1)), "ABS table assumptions")
        put("other_fees", 0, "ABS table assumptions: all other fees and expenses are equal to zero")
    with reading("reserve"):
        # "The reserve account will be funded by an initial deposit on the closing date of $6,034,494.77, which
        # equals 0.50% of the Initial ABS Value of the lease assets." / "The " Reserve Account Required Amount "
        # for any distribution date is an amount equal to the lesser of $6,034,494.77 and the outstanding
        # principal balance of the notes."
        m = find(r"initial deposit on the closing date of \$([\d,]+\.\d{2}), which equals ([\d.]+)% of the Initial ABS Value", T1)
        req = find(r'" ?Reserve Account Required Amount ?" for any distribution date is an amount equal to the lesser of '
                   r"\$([\d,]+\.\d{2}) and the outstanding principal balance of the notes", T1)
        if num(req.group(1)) != num(m.group(1)):
            raise ValueError("reserve required amount is not the initial deposit")
        put("reserve_pct_cutoff", float(m.group(2)), "credit enhancement")
    with reading("overcollateralization target"):
        # "The overcollateralization target amount will be 12.50% of the initial aggregate ABS value of the lease
        # assets for as long as the Class A-2 Notes are outstanding. After the Class A-2 Notes are paid in full,
        # the overcollateralization target amount will be reduced to 10.60% of the initial aggregate ABS value"
        # (2014-SN2 and earlier: one share, "... will be 12.50% of the initial aggregate ABS value of the lease
        # assets.")
        m = find(r"The overcollateralization target amount will be ([\d.]+)% of the initial aggregate ABS value of the "
                 r"lease assets(\.| for as long as the Class A-2 Notes are outstanding\. After the Class A-2 Notes are "
                 r"paid in full, the overcollateralization target amount will be reduced to ([\d.]+)% of the initial "
                 r"aggregate ABS value)", T1)
        put("oc_target_pct", float(m.group(1)), "credit enhancement")
        put("oc_base", "initial", "credit enhancement")
        if m.group(3):
            put("oc_after_paid", {"class": "A2", "pct": float(m.group(3))}, "credit enhancement")
    with reading("clean up call"):
        # "When the aggregate ABS Value of the lease assets declines to 10% or less of the initial aggregate ABS
        # Value of the lease assets, the administrator may purchase all of the assets of the issuing entity"
        m = find(r"When the aggregate ABS Value of the lease assets declines to (\d+)% or less of the initial aggregate "
                 r"ABS Value of the lease assets, the administrator may purchase", T1)
        put("cleanup_pct", float(m.group(1)), "summary")

    with reading("schedule of lease payments"):
        tabs = doc.tables_after(r"^Schedule of Remaining Monthly Lease Payments and Lease Residuals$", within=6)
        rows = [r for _, b in tabs for r in b]
        opening, cash, sv, first_month, prev_ym = None, [], [], None, None
        for r in rows:
            if r[0] == "Initial" and len(r) >= 2:
                opening = amount(r[1])
                continue
            mm = re.fullmatch(r"([A-Za-z]+) ((?:19|20)\d{2})", r[0])
            if not (mm and mm.group(1).lower() in MONTHS and len(r) == 4):
                continue
            ym = int(mm.group(2)) * 12 + MONTHS[mm.group(1).lower()] - 1
            if prev_ym is not None and ym != prev_ym + 1:
                raise ValueError(f"schedule skips from month {prev_ym} to {ym}")
            prev_ym = ym
            # Monthly Period ; Outstanding Aggregate ABS Value ; Monthly Lease Payments ; Lease Residual
            sv.append(amount(r[1]))
            cash.append(amount(r[2]) + amount(r[3]))
            if first_month is None:
                first_month = f"{ym // 12:04d}-{ym % 12 + 1:02d}"
        if not opening or len(cash) < 12:
            raise ValueError("no schedule")
        if sv[-1] > 0.5:
            raise ValueError(f"schedule ends at {sv[-1]:,.2f}, not 0: a continuation was not read")
        # The first row is the cutoff month (cutoff March 1: "March 2015" pays March's payments); the values
        # are after each month's cash.
        cy, cm = map(int, f["cutoff"][:7].split("-"))
        if first_month != f"{cy:04d}-{cm:02d}":
            raise ValueError(f"schedule starts {first_month}, cutoff {f['cutoff']}")
        prev, implied = opening, []
        for c, v in zip(cash, sv):
            if prev > 1e6 and v > 0:
                implied.append(((v + c) / prev - 1) * 1200)
            prev = v
        implied.sort()
        rate = implied[len(implied) // 2]
        spread = implied[int(len(implied) * 0.9)] - implied[int(len(implied) * 0.1)]
        one_rate = spread <= RATE_SPREAD
        if not one_rate:
            # "The table below ... sets forth the remaining Monthly Lease Payments and projected Lease Residual
            # values and outstanding aggregate ABS Values in each month": in heavy lease-end months the rate the
            # printed values imply falls far under the 6.50% floor (2015-SN1 October 2017: 1.08%), the WOLS
            # pattern of a residual that does not accrete for its month; lease rates above the floor also drift. The rate is the schedule's own yield (the rate at
            # which the printed cash is the opening value), descriptive: the printed values go in `sv`.
            lo, hi = 0.0, 30.0
            for _ in range(100):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if present_value(cash, mid) > opening else (lo, mid)
            rate = (lo + hi) / 2
        pv = present_value(cash, rate)
        if abs(pv - opening) / opening > PV_TOLERANCE:
            raise ValueError(f"the schedule at {rate:.4f}% is {pv:,.2f}, not the opening {opening:,.2f}")
        iv = find(r"the Initial ABS Value as of the cutoff date is \$([\d,]+\.\d{2}), based on the Discount Rate", T1)
        if abs(num(iv.group(1)) - opening) > 0.01:
            raise ValueError("schedule opening is not the assumed Initial ABS Value")
        # "(1) as of the cutoff date, 16 months have elapsed since the inception of each lease;" (2012 "nine")
        m = find(r"as of the cutoff date, (\d+|" + "|".join(WORDS) + r") months have elapsed since the inception of each lease", T1)
        seas = m.group(1).lower()
        ls = {"balance": opening, "rate": round(rate, 6), "first_month": first_month,
              "seasoning": int(seas) if seas.isdigit() else WORDS.index(seas) + 1,
              "cash": [round(c, 2) for c in cash]}
        if not one_rate:
            # The printed values follow no one rate: emit them, the builder runs the printed value path
            # (lease-per-lease-discount-rate.md); `rate` (the schedule's own yield) is then descriptive.
            ls["sv"] = [round(v, 2) for v in sv]
        put("lease_schedule", ls, "Schedule of Remaining Monthly Lease Payments and Lease Residuals")
    with reading("prepayment curve"):
        put("ppa_curve", read_curve(T1), "ABS table assumptions")

    # ABS tables: a caption paragraph "Percentage of the Initial Principal Balance Outstanding-Class A-2 Notes",
    # then a table: "Distribution Date ; Prepayment Assumption" / "0% ; 50% ; ..." / dates / WAL rows.
    with reading("ABS tables"):
        wal_call, wal_mat, speeds = {}, {}, None
        names = {c["name"] for c in f.get("classes") or []}
        cur = None
        for k, v in doc.blocks:
            if k == "p":
                mm = re.fullmatch(r"Percentage of the Initial Principal Balance Outstanding ?- ?" + CLS, v)
                if mm:
                    g = [cls_name(mm.group(1))]
                    # One A-2 table when the A-2 is split pro rata (principal "pro rata among the Class A-2a
                    # Notes and the Class A-2b Notes").
                    if g == ["A2"] and "A2" not in names and {"A2A", "A2B"} <= names:
                        g = ["A2A", "A2B"]
                    cur = g
                continue
            if cur is None:
                continue
            for r in v:
                if all(re.fullmatch(r"[\d.]+%", x) for x in r) and len(r) > 2:
                    sp = [float(x.rstrip("%")) for x in r]
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        raise ValueError("tables printed at different speeds")
                    continue
                for key, out in (("Call", wal_call), ("Maturity", wal_mat)):
                    if re.match(r"Weighted Average Life to " + key, r[0], re.I):
                        vals = [float(x) for x in r[1:]]
                        if speeds is None or len(vals) != len(speeds):
                            raise ValueError(f"WAL row of {len(vals)} for {cur}")
                        for c in cur:
                            if c in out:
                                raise ValueError(f"a second WAL to {key} row for Class {c}: a caption was not read")
                            out[c] = vals
            cur = None if (wal_call.keys() >= set(cur) and wal_mat.keys() >= set(cur)) else cur
        if not wal_call:
            raise ValueError("no WAL tables")
        put("abs", speeds, "ABS tables (percent of the 100% Prepayment Assumption)")
        put("wal_call", wal_call, "ABS tables")
        put("wal_maturity", wal_mat, "ABS tables")

    with reading("secured notes"):
        # The notes are paid from ACOLT's secured notes, not from the leases: "Secured Note Principal
        # Distributable Amount" = the excess of the secured notes "over (ii) the result of the Aggregate ABS
        # Value ... minus the ACOLT Overcollateralization Amount", interest at the Secured Note Rate, and
        # ACOLT's excess goes "the remainder to the holder of the ACOLT certificates". Only the issuing
        # entity's excess (secured note interest less note interest) turbos the notes to the aggregate target.
        # The builder releases ACOLT's share from `secured_note_rate` / `secured_note_oc_amt`
        # (builder-queue/lease-secured-note-tier.md).
        sn = find(r"over \(ii\) the result of the Aggregate ABS Value as of the close of business on the last day of the "
                  r"related monthly period minus the ACOLT Overcollateralization Amount", T1)
        rem = find(r"the remainder to the holder of the ACOLT certificates", T1)
        if sn and rem:
            # "The secured notes will bear interest at a rate of 2.16%."
            rate = find(r"The secured notes will bear interest at a rate of ([\d.]+)%", T1)
            # 'The " ACOLT Overcollateralization Amount " is $89,672,592.35, which equals the excess of the
            # Aggregate Initial ABS Value ... over the initial aggregate principal amount of the secured notes.'
            oc = find(r'" ?ACOLT Overcollateralization Amount ?" is \$([\d,]+\.\d{2}), which equals the excess of the '
                      r"Aggregate Initial ABS Value", T1)
            if not (rate and oc):
                raise ValueError("secured notes: no Secured Note Rate or ACOLT Overcollateralization Amount")
            put("secured_note_rate", float(rate.group(1)), "summary: secured notes")
            put("secured_note_oc_amt", num(oc.group(1)), "credit enhancement: overcollateralization")
        elif sn or rem:
            raise ValueError("secured note wording read only in part")
    if refusals:
        put("_refuse", "; ".join(refusals), "lease schedule / secured notes")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
