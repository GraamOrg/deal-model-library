#!/usr/bin/env python3
"""Facts for a Nissan Auto Lease Trust (NALT) from its 424B prospectus. Deterministic, no model.

A NALT pool is its securitization value: the leases' remaining monthly payments and base residuals
discounted at one Securitization Rate. The prospectus prints the undiscounted schedule ("Assumed
Cash Flows", Appendix C/D: "Lease Payments ; Base Residual Value ; Contract Residual Value" a month)
and runs it at percentages of one prepayment curve (0.31% ABS in month 1 rising 0.04% a month to
1.47% in month 30, 1.80% months 31-36, 1.45% from month 37).

The notes are paid the decline of the securitization value: 2016 on, "Regular Allocation of
Principal" = the value at the start of the period minus at its end; 2012-2015, the certificates are
the fixed cover ("No distributions on the certificates will reduce the certificate balance until all
classes of notes have been paid in full"). Either way the overcollateralization stays at its initial
dollars: `oc_target_pct` 0 with `oc_floor_amt` = the initial securitization value less the notes.

Every NALT prints its decrement tables to maturity only ("the servicer does not exercise its option
to purchase"): `wal_call` is left unread, never relabelled (builder-queue/wal-to-maturity-only.md).

A fact the document does not state is left out, and the loop refuses the deal naming it.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONTHS, Doc, facts_reader, find, num, to_date

#: |PV of the schedule at the Securitization Rate - the cut-off securitization value| / that value.
PV_TOLERANCE = 0.001

WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
CLS = r"([A-D](?:-\d[a-z]?)?)"


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def count(s: str) -> int:
    s = s.strip().lower()
    return int(s) if s.isdigit() else WORDS[s]


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def amount(cell: str) -> float:
    c = cell.replace("$", "").replace(" ", "").strip()
    return 0.0 if c in ("-", "") else num(c)


def read_curve(text: str) -> list[float]:
    """The 100% Prepayment Assumption, ABS % by month of lease life, from its three clauses:
    "(1) In month one, prepayments will occur at 0.31% ABS and increase by 0.04% ABS each month until
    reaching 1.47% ABS in the 30th month of the life of the lease. (2) In month 31, prepayments
    increase to 1.80% ABS and remain at that level until the 36th month of the life of the lease.
    (3) In month 37, prepayments decrease to 1.45% ABS and remain at that level until the original
    outstanding principal balance of the contract has been paid in full." (2025 on: "in month 30",
    "until month 36"; 2026-C "In month 1")."""
    m1 = find(r"\(1\) In month (one|1), prepayments will occur at ([\d.]+)% ABS and increase by ([\d.]+)% ABS each month "
              r"until reaching ([\d.]+)% ABS in (?:the (\d+) ?th month|month (\d+)) of the life of the lease", text)
    m2 = find(r"\(2\) In month (\d+), prepayments (?:increase|decrease) to ([\d.]+)% ABS and remain at that level until "
              r"(?:the (\d+) ?th month|month (\d+)) of the life of the lease", text)
    m3 = find(r"\(3\) In month (\d+), prepayments (?:increase|decrease) to ([\d.]+)% ABS and remain at that level until "
              r"the original outstanding principal balance of the contract has been paid in full", text)
    if not (m1 and m2 and m3):
        raise ValueError("prepayment assumption clauses (1)-(3) not read")
    start, step, top, top_m = float(m1.group(2)), float(m1.group(3)), float(m1.group(4)), int(m1.group(5) or m1.group(6))
    curve = [round(start + step * k, 6) for k in range(top_m)]
    if abs(curve[-1] - top) > 0.0015:
        raise ValueError(f"ramp reaches {curve[-1]} not {top} in month {top_m}")
    curve[-1] = top
    a2, v2, b2 = int(m2.group(1)), float(m2.group(2)), int(m2.group(3) or m2.group(4))
    a3, v3 = int(m3.group(1)), float(m3.group(2))
    if a2 != top_m + 1 or a3 != b2 + 1:
        raise ValueError(f"curve months do not join: ramp to {top_m}, then {a2}-{b2}, then {a3}")
    curve += [v2] * (b2 - a2 + 1) + [v3]
    return curve


def month_label(s: str):
    """ "November 2026", "Mar-12", "June-14" -> (year, month)."""
    m = re.fullmatch(r"([A-Za-z]{3,9})\.?[- ]?(\d{4}|\d{2})", s.strip())
    if not m:
        return None
    mon = {k[:3]: v for k, v in MONTHS.items()}.get(m.group(1)[:3].lower())
    if not mon:
        return None
    y = int(m.group(2))
    return (y + 2000 if y < 100 else y), mon


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"Nissan Auto Lease Trust (\d{4})-([A-Z])", T)
        put("name", f"Nissan Auto Lease Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"NALT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        m = find(DATE + r' \(the "\s*cutoff date\s*"\)', T)
        put("cutoff", to_date(m), "summary: (the \"cutoff date\")")
    with reading("closing"):
        m = find(r"the closing date is assumed to be " + DATE, T)
        put("closing", to_date(m), "ABS table assumptions")
    with reading("first payment date"):
        m = find(r"payments on the notes and the certificates are made on the (\d+) ?(?:st|nd|rd|th) day of each month", T)
        put("pay_day", int(m.group(1)), "ABS table assumptions")
        # The tables pay on the nominal day "whether or not the day is a Business Day": the assumption's date
        # ("commencing on December 15, 2026"; 2012-2015 "• ; the first payment will be made on April 15, 2012",
        # while the summary says April 16), else the summary's month on that day (2016).
        m = (find(r"payments on the notes and the certificates are made on the \d+ ?(?:st|nd|rd|th) day of each month, "
                  r"whether or not the day is a business day,? commencing on (" + DATE + ")", T)
             or find(r"(?:•|\d+\.) ; the first payment will be made on (" + DATE + ")", T))
        if m:
            put("first_dist", to_date(re.match(DATE, m.group(1))), "ABS table assumptions")
        else:
            m = find(r"the first payment (?:will be made on|date is) (" + DATE + ")", T)
            d0 = re.match(DATE, m.group(1))
            put("first_dist", f"{int(d0.group(3)):04d}-{MONTHS[d0.group(1).lower()]:02d}-{f['pay_day']:02d}",
                "summary's first payment month, on the assumptions' payment day")

    # Securitization value and rate the tables state.
    sv = sec_rate = None
    with reading("securitization value"):
        m = find(r"(?:the )?aggregate Securitization Value as of the cutoff date is \$([\d,]+\.\d{2}),? based on a Securitization Rate of ([\d.]+)%", T)
        sv, sec_rate = num(m.group(1)), float(m.group(2))

    # Classes: the cover's amounts and rates; the A-2 split and the rates the ABS tables assume.
    class_names: list[str] = []  # the classes the tables run, even when a rate is unread
    with reading("classes"):
        cover, cover_rate, total = {}, {}, None
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                mm = re.fullmatch(r"Class " + CLS + r" [Nn]otes(?: \(\d\))?:?", r[0]) if r else None
                if mm and len(r) >= 3 and re.fullmatch(r"\$?\s*[\d,]+", r[1]):
                    cover[cls_name(mm.group(1))] = amount(r[1])
                    cover_rate[cls_name(mm.group(1))] = r[2]
                elif cover and total is None and r and r[0] == "Total" and len(r) >= 2:
                    total = amount(r[1])  # the cover's; the price table's Total follows
            if cover:
                break
        if not cover:
            raise ValueError("no cover table of classes")
        if total is not None and abs(sum(cover.values()) - total) > 1:
            raise ValueError(f"cover classes add to {sum(cover.values()):,.0f}, not the Total {total:,.0f}")
        bal = dict(cover)
        # The A-2 split the tables assume: "the original principal amount of the Class A-2a notes is $X and the
        # original principal amount of the Class A-2b notes is $Y" (2016-2018), "which for the Class A-2a notes
        # is assumed to be $X and for the Class A-2b notes is assumed to be $Y" (2022 on), or, where the cover
        # issues one Class A-2 (2019-A, 2020-B), "the Class A-2 notes consist of (Class) A-2a notes with an
        # original principal balance of $X and Class A-2b notes with an original principal balance of $Y".
        split = (find(r"Class A-2a notes is (?:assumed to be )?\$([\d,]+),? and (?:for )?(?:the original principal (?:amount|balance) of )?"
                      r"the Class A-2b notes is (?:assumed to be )?\$([\d,]+)", T)
                 or find(r"the Class A-2 notes consist of (?:Class )?A-2a notes with an original principal balance of \$([\d,]+) and "
                         r"(?:Class )?A-2b notes with an original principal balance\s+(?:(?:S-)?\d+\s+Table of Contents\s+)?of \$([\d,]+)", T))
        if split:
            a, b = num(split.group(1)), num(split.group(2))
            if abs(a + b - cover.get("A2", 0) - cover.get("A2A", 0) - cover.get("A2B", 0)) > 1:
                raise ValueError("the assumed A-2 split does not add up to the cover's A-2 notes")
            if "A2" in cover:
                bal = {}
                for k2, v2 in cover.items():
                    bal.update({"A2A": a, "A2B": b} if k2 == "A2" else {k2: v2})
                cover_rate["A2A"] = cover_rate["A2B"] = cover_rate["A2"]
            else:
                bal["A2A"], bal["A2B"] = a, b
        class_names[:] = [k2 for k2, v2 in bal.items() if v2 > 0]
        rates = {}
        m = find(r"interest accrues on the (Class A-1 notes at [^\n|]*)", T)
        if m:
            for c, x in re.findall(r"Class " + CLS + r" notes,? at ([\d.]+)\s*%", m.group(1)):
                rates[cls_name(c)] = float(x)
        # WAL assumptions ("the Class A-1 notes and the Class A-2b notes will be paid interest on the basis of
        # the actual number of days", 2012-2015 "... accrue interest on an actual/360 basis"), else the fair
        # value assumptions ("... will be paid interest at the applicable "Interest Rate" described above on
        # the basis of the actual number of days").
        # 2016 states it only in the summary: "will pay interest on the Class A-1 notes and the Class A-2b notes
        # on the basis of the actual number of days".
        act = find(r"the (Class A-1 notes(?: and (?:the )?Class A-2b notes)?) (?:will be paid interest[^\n;]{0,60}? on the basis of the "
                   r"actual number of days|accrue interest on an actual/360 basis|on the basis of the actual number of days)", T)
        if not act:
            raise ValueError("no day count assumption")
        actual = {cls_name(c) for c in re.findall(r"Class " + CLS, act.group(1))}
        # 2012-2015: the ABS tables state no rates; the A-2b floats ("Class A-2b Notes ; 196,000,000 ; LIBOR + 0.10",
        # "LIBOR +0.35% (1)") on "the London Interbank Offer Rate for one-month U.S. dollar deposits". The notes take
        # the securitization value decline and the certificates are the fixed cover (no turbo of excess interest), so
        # the tables do not depend on the coupon: index + spread, no invented level (FACTS.md classes[].rate_index).
        one_month = find(r"London Interbank Offer(?:ed)? Rate for one-month U\.S\. dollar deposits", T)
        classes = []
        for name, b in bal.items():
            fl = None
            if name in rates:
                rate, how = rates[name], "assumed"
            elif re.fullmatch(r"[\d.]+\s*%?", cover_rate[name]):
                if rates:
                    raise ValueError(f"no assumed rate for Class {name}")
                rate, how = float(cover_rate[name].rstrip("% ")), "cover"
            elif (fl := re.fullmatch(r"LIBOR\s*\+\s*([\d.]+)\s*%?(?:\s*\(\d\))?", cover_rate[name].strip())) and not rates:
                if not one_month:
                    raise ValueError(f"Class {name} floats on LIBOR whose tenor was not read")
                rate = None
            else:
                raise ValueError(f"Class {name} floats ({cover_rate[name]}) and the ABS tables state no assumed rate: "
                                 "builder-queue/floating-class-no-assumed-index.md")
            if b <= 0:
                continue
            c = {"name": name, "balance": b, "rate": rate, "dayCount": "Actual/360" if name in actual else "30/360"}
            if fl:
                del c["rate"]
                c["rate_index"], c["spread"] = "Libor1M", float(fl.group(1))
            if name in ("A2A", "A2B"):
                c["principal_group"] = "A2"
            classes.append(c)
        put("classes", classes, "cover + ABS table assumptions (sizes, rates " + ("assumed" if rates else "from the cover") + ")")

    with reading("servicing fee"):
        m = find(r"the servicing fee rate is ([\d.]+)% per annum", T)
        put("servicing_pct", float(m.group(1)), "ABS table assumptions")
    # The ABS tables name no other fee; the trustees are paid by the servicer / trust administrator.
    put("other_fees", 0, "the ABS table assumptions state no fee besides servicing")

    with reading("reserve"):
        m = find(r"the Reserve Account is initially funded with an amount equal (?:to )?(?:at least |approximately )?\$([\d,]+\.\d{2})", T)
        put("reserve_pct_cutoff", round(num(m.group(1)) / sv * 100, 6),
            "ABS table assumptions: initial deposit / cut-off securitization value (immaterial: no turbo, no losses)")

    with reading("overcollateralization"):
        notes = sum(c["balance"] for c in f["classes"])
        if not (find(r'"\s*Regular Allocation of Principal\s*" means, for any payment date, an amount not less than zero equal to the lesser of '
                     r"\(a\) the excess of \(i\) the sum of \(A\) the aggregate securitization value as of the first day of the related collection period", T)
                # 2016 .. 2024-A: "Optimal Principal Distributable Amount" = the sum of "the difference between the
                # Securitization Value of the lease at the beginning and at the end of that Collection Period", ...
                or find(r'"\s*Optimal Principal Distributable Amount\s*" for any payment date and the related Collection Period will equal the sum of'
                        r"[^\n]*\n[^\n]*the difference between the Securitization Value of the lease at the beginning and at the end of that Collection Period", T)
                or find(r"No distributions on the certificates will reduce the certificate balance until all classes of notes have been paid in full", T)):
            raise ValueError("principal is not stated as the securitization value decline")
        put("oc_target_pct", 0.0, "principal = the securitization value decline (OC fixed in dollars)")
        put("oc_floor_amt", round(sv - notes, 2), "initial securitization value less the notes")

    with reading("clean up call"):
        m = (find(r"less than or equal to (\d+(?:\.\d+)?)% of the initial aggregate securitization value", T)
             or find(r"less than or equal to (\d+(?:\.\d+)?)% of the sum of the initial principal amount of the notes and the initial certificate balance", T))
        put("cleanup_pct", float(m.group(1)), "summary: optional purchase (notes + certificates = securitization value)")

    with reading("assumed cash flows"):
        start = None
        for i, (k, v) in enumerate(doc.blocks):
            if k == "t" and any(len(r) >= 3 and r[0] == "Lease Payments" and r[1] == "Base Residual Value" for r in v):
                start = i
                break
        if start is None:
            raise ValueError("no Assumed Cash Flows table")
        rows, months = [], []
        for k, v in doc.blocks[start:]:
            if k == "p":
                if rows and len(v) > 40:
                    break
                continue
            got = False
            for r in v:
                ml = month_label(r[0]) if r else None
                # Month ; Lease Payments ; Base Residual ; Contract Residual ("October 2018 ; 16,032,389.64 ; -":
                # an empty residual cell is dropped, 2018-A).
                if ml and len(r) in (3, 4):
                    months.append(ml)
                    rows.append((amount(r[1]), amount(r[2])))
                    got = True
            if rows and not got:
                break
        while rows and rows[-1] == (0.0, 0.0):
            rows.pop()
            months.pop()
        for (y0, m0), (y1, m1) in zip(months, months[1:]):
            if (y1 * 12 + m1) - (y0 * 12 + m0) != 1:
                raise ValueError(f"schedule skips from {y0}-{m0:02d} to {y1}-{m1:02d}")
        if len(rows) < 12:
            raise ValueError("schedule too short")
        first_month = f"{months[0][0]:04d}-{months[0][1]:02d}"
        st = find(r"remaining lease payments starting in (January|February|March|April|May|June|July|August|September|October|November|December) (\d{4})", T)
        if st and f"{int(st.group(2)):04d}-{MONTHS[st.group(1).lower()]:02d}" != first_month:
            raise ValueError(f"schedule starts {first_month}, the modeling assumption says {st.group(1)} {st.group(2)}")
        cash = [round(p + r, 2) for p, r in rows]
        pv = present_value(cash, sec_rate)
        if abs(pv - sv) / sv > PV_TOLERANCE:
            raise ValueError(f"the schedule at {sec_rate}% is {pv:,.2f}, not the securitization value {sv:,.2f}")
        m = find(r"as of the cutoff date, (\w+) months have elapsed since the (?:inception|origination) of the leases", T)
        put("lease_schedule", {"balance": sv, "rate": sec_rate, "first_month": first_month,
                               "seasoning": count(m.group(1)), "cash": cash},
            f"Assumed Cash Flows (lease payments + base residual), PV at {sec_rate}% = {pv:,.2f}")
    with reading("prepayment curve"):
        put("ppa_curve", read_curve(T), "Weighted Average Life of the Notes: 100% Prepayment Assumption")

    # Decrement tables: "Percentage of Class A-2a and Class A-2b Note Balance Outstanding to Maturity",
    # "Payment Date ; 25% ; 50% ; ...", "Weighted Average Life to Maturity (years) (1) ; ...".
    with reading("ABS tables"):
        names = set(class_names)
        wal_mat, speeds, cur, calls = {}, None, None, 0
        for k, v in doc.blocks:
            cells = [v] if k == "p" else [r[0] for r in v if r]
            for x in cells:
                mm = re.match(r"Percentage of (Class .*?) Note Balance Outstanding to (Maturity|Call|Optional Purchase)", x)
                if mm:
                    cur = []
                    for c in re.findall(r"Class " + CLS, mm.group(1)):
                        c = cls_name(c)
                        cur += [c] if c in names or not names else sorted(n for n in names if n.startswith(c) and len(n) == len(c) + 1)
                    if mm.group(2) != "Maturity":
                        calls += 1
            if k != "t" or cur is None:
                continue
            for r in v:
                if r[0] == "Payment Date" and len(r) > 2 and all(re.fullmatch(r"[\d.]+%", x) for x in r[1:]):
                    sp = [float(x.rstrip("%")) for x in r[1:]]
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        raise ValueError("tables printed at different speeds")
                elif re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    vals = [float(x) for x in r[1:]]
                    if len(vals) != len(speeds):
                        raise ValueError(f"WAL row of {len(vals)} for {cur}")
                    for c in cur:
                        wal_mat[c] = vals
                    cur = None
        if not wal_mat:
            raise ValueError("no decrement tables")
        if names and set(wal_mat) != names:
            raise ValueError(f"WAL tables for {sorted(wal_mat)}, classes {sorted(names)}")
        if "ppa_curve" not in f:
            # Without the curve the builder would run "50%" as 50% ABS flat (BMWLT, MBALT): never emit it.
            raise ValueError("speeds are percentages of a Prepayment Assumption that was not read")
        put("abs", speeds, "decrement tables (percent of the Prepayment Assumption)")
        put("wal_maturity", wal_mat, "decrement tables to maturity")
    with reading("wal_call"):
        if not calls:
            raise ValueError("the decrement tables are printed to maturity only (\"the servicer does not exercise its option to "
                             "purchase\"); builder-queue/wal-to-maturity-only.md")
        raise ValueError("a to-call table this parser does not read")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
