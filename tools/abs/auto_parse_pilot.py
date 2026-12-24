#!/usr/bin/env python3
"""Facts for a Porsche Innovative Lease Owner Trust (PILOT) from its 424B prospectus. Deterministic, no model.

The trust holds a SUBI certificate in a pool of closed-end leases whose securitization value is
the leases' remaining base monthly payments and base residual values discounted at the
securitization rate ("the greater of (i) 10.50% and (ii) the annual rate of finance charges").
The prospectus prints that schedule (Appendix B "Cash Flow Schedule": securitization value at each
monthly period end, monthly lease payment, base residual value) and WAL tables at percentages of a
Prepayment Assumption of ABS rates by month of lease life. The facts are those the shared builder
(`auto.py`, lease branch) takes: see FACTS.md. Modelled on `auto_parse_mbalt.py`.

A fact the document does not state is left out, and the loop refuses the deal naming it.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONTHS, Doc, facts_reader, find, num, to_date

#: |PV of the schedule at its rate - the opening securitization value| / that value.
PV_TOLERANCE = 0.001
#: The widest spread (annual percent) between the rates the printed values imply month by month
#: (10th to 90th percentile).
RATE_SPREAD = 0.05
#: When the implied rates spread wider: the most the balance one rate gives may stray from the printed
#: securitization value, as a share of the opening value.
PATH_TOLERANCE = 0.002

CLS = r"A-\d[ab]?"
MONEY_CELL = r"\$?\s*(\d{1,3}(?:,\d{3})+(?:\.\d{2})?)"


def clean(s: str) -> str:
    """Non-breaking hyphens, "4.10 %", "20 th"."""
    s = s.replace("‑", "-").replace("‐", "-")
    s = re.sub(r"(\d) +%", r"\1%", s)
    s = re.sub(r"(\d) +(st|nd|rd|th)\b", r"\1\2", s)
    return s


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def amount(cell: str) -> float:
    c = cell.replace("$", "").replace(" ", "").strip()
    return 0.0 if re.fullmatch(r"-*", c) else num(c)


def read_curve(text: str) -> list[float]:
    """The Prepayment Assumption as ABS rates by month of lease life, month 1 first, from Porsche's
    numbered clauses (2026-1):
    "(1) In month 1, prepayments occur at 0.80% ABS and increase by 0.02% ABS each month until
    reaching 1.14% ABS in month 18. (2) In month 19, prepayments increase to 1.15% ABS and remain at
    that level through month 30. (3) In month 31, prepayments increase to 1.50% ABS and remain at
    that level through month 48. (4) In month 49, prepayments decrease to 0.60% ABS and remain at
    that level until the original principal balance of the contract has been paid in full."
    Raises ValueError on a wording it does not read whole."""
    m = find(r"will prepay at 100% of the following curve:(.*?has been paid in full)", text)
    if not m:
        raise ValueError("no Prepayment Assumption curve")
    s = m.group(1)
    curve: dict[int, float] = {}
    clauses = re.findall(r"\(\d\)\s*;?\s*(In month .*?)(?=\(\d\)\s*;?\s*In month|$)", s, re.S)
    if not clauses:
        raise ValueError("no curve clauses")
    ended = False
    for cl in clauses:
        cl = cl.strip()
        ramp = re.match(r"In month (\d+), prepayments occur at ([\d.]+)% ABS and increase by ([\d.]+)% ABS each month "
                        r"until reaching ([\d.]+)% ABS in month (\d+)\.?$", cl)
        level = re.match(r"In month (\d+), prepayments (?:increase|decrease|occur) (?:to|at) ([\d.]+)% ABS and remain at "
                         r"that level (?:through month (\d+)|until the original principal balance of the contract has "
                         r"been paid in full)\.?$", cl)
        if ramp:
            a, v0, step, y, b = int(ramp.group(1)), float(ramp.group(2)), float(ramp.group(3)), float(ramp.group(4)), int(ramp.group(5))
            for k in range(a, b + 1):
                curve[k] = v0 + step * (k - a)
            if abs(curve[b] - y) > 1e-9:
                raise ValueError(f"ramp reaches {curve[b]} not {y}")
        elif level:
            a, v = int(level.group(1)), float(level.group(2))
            b = int(level.group(3)) if level.group(3) else a
            if not level.group(3):
                ended = True
            for k in range(a, b + 1):
                curve[k] = v
        else:
            raise ValueError(f"unread curve clause {cl[:120]!r}")
    if not ended:
        raise ValueError("no final level of the curve")
    last = max(curve)
    if sorted(curve) != list(range(1, last + 1)):
        raise ValueError("curve has gaps")
    return [round(curve[k], 6) for k in range(1, last + 1)]


def parse(html: str) -> dict:
    doc = Doc(html)
    blocks = [(k, clean(v) if k == "p" else [[clean(x) for x in r] for r in v]) for k, v in doc.blocks]
    T = clean(doc.text)
    # EDGAR field codes ("Field: Page; Sequence: 4", "A- Field: Sequence; ...") and page numbers can
    # fall inside a sentence.
    T = re.sub(r"\n(?:[A-Z]{1,2}-\s*)?Field:[^\n]*(?=\n)", "", T)
    T = re.sub(r"\n(?:[A-Z]{1,2}-\d+|\d{1,3}|Table of Contents)(?=\n)", " ", T)
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"Porsche Innovative Lease Owner Trust (\d{4})-(\d+)", T)
        put("name", f"Porsche Innovative Lease Owner Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"PILOT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        # "The " issuing entity property " will include the following after the close of business on
        # April 30, 2026 which we refer to as the " cut-off date "".
        m = find(r"after the close of business on " + DATE + r",? which we refer to as the \"\s*cut-off date", T)
        if not m:
            m = find(r"as of the close of business on " + DATE + r" \(the \"\s*cut-off date", T)
        put("cutoff", to_date(m), "summary")
    with reading("closing"):
        m = find(r"the closing date is assumed to be " + DATE, T)
        put("closing", to_date(m), "ABS table assumptions")
    with reading("first payment date"):
        # "payments on the notes are made on the 20th day of each month, whether or not that day is a
        # Business Day commencing on July 20, 2026".
        m = find(r"payments on the notes are made on the (\d+)\s*(?:st|nd|rd|th) day of each month, whether or not that "
                 r"day is a Business Day,? commencing on " + DATE, T)
        day = int(m.group(1))
        if int(m.group(3)) != day:
            raise ValueError("first payment date is not on the payment day")
        put("pay_day", day, "ABS table assumptions")
        put("first_dist", f"{int(m.group(4)):04d}-{MONTHS[m.group(2).lower()]:02d}-{day:02d}", "ABS table assumptions")

    # Classes: the cover's principal amounts, the sizes and rates the ABS tables assume.
    with reading("classes"):
        cover: dict[str, float] = {}
        total = None
        for k, v in blocks:
            if k != "t" or not v or not re.match(r"Initial Principal Amount ; Interest Rate", " ; ".join(v[0])):
                continue
            for r in v[1:]:
                mm = re.fullmatch(r"Class (" + CLS + r") Notes", r[0], re.I)
                if mm and len(r) >= 2:
                    cover[cls_name(mm.group(1))] = amount(r[1])
                elif r[0] == "Total" and len(r) >= 2:
                    total = amount(r[1])
                    break
            break
        if not cover:
            raise ValueError("no cover classes")
        if total is None or abs(sum(cover.values()) - total) > 1:
            raise ValueError(f"cover classes {cover} do not add to the total {total}")
        bal = dict(cover)
        # "initial principal amounts of the Class A-1 notes, the Class A-3 notes, and the Class A-4
        # notes are equal to the applicable initial principal amount as set forth on the cover page of
        # this prospectus and the initial principal amounts of the Class A-2a notes and the Class A-2b
        # notes are $233,500,000 and $120,000,000, respectively" (cover 278.5M / 75M).
        sm = find(r"the initial principal amounts of the Class (" + CLS + r") notes and the Class (" + CLS + r") notes are "
                  r"\$([\d,]+) and \$([\d,]+), respectively", T)
        if sm:
            a, b = cls_name(sm.group(1)), cls_name(sm.group(2))
            x, y = num(sm.group(3)), num(sm.group(4))
            if a not in cover or b not in cover or abs(x + y - cover[a] - cover[b]) > 1:
                raise ValueError("assumed A-2 split does not add up to the A-2 notes")
            bal[a], bal[b] = x, y
        elif find(r"initial principal amounts? of the Class A-2a notes and the Class A-2b notes", T):
            raise ValueError("assumed A-2 split worded otherwise")
        # "interest accrues on the notes at the following per annum fixed coupon rates: Class A-1
        # notes, 4.064%; Class A-2a notes, 4.36%; Class A-2b notes, 3.98513%; ..." (not the cover's).
        rb = find(r"interest accrues on the notes at the following per annum fixed coupon rates:(.*?)\n", T)
        if not rb:
            raise ValueError("no assumed-rate bullet")
        rates = {cls_name(c): float(r) for c, r in re.findall(r"Class (" + CLS + r") notes,? ([\d.]+)%", rb.group(1), re.I)}
        if set(rates) != set(bal):
            raise ValueError(f"cover classes {sorted(bal)} vs assumed rates {sorted(rates)}")
        # Day counts: "the Class A-1 notes and the Class A-2b notes will be paid interest on the basis
        # of the actual number of days elapsed ... and a 360-day year"; "the Class A-2a notes, the Class
        # A-3 notes and the Class A-4 notes will be paid interest on the basis of a 360-day year
        # consisting of twelve 30-day months".
        days: dict[str, str] = {}
        for mm in re.finditer(r"\n(?:· ; )?((?:,? ?(?:and )?the Class " + CLS + r" notes)+) will be paid interest on the basis of "
                              r"(the actual number of days|a 360-day year consisting of twelve 30-day months)", T, re.I):
            for c in re.findall(CLS, mm.group(1), re.I):
                days[cls_name(c)] = "Actual/360" if mm.group(2).startswith("the actual") else "30/360"
        if set(days) != set(bal):
            raise ValueError(f"day counts for {sorted(days)}, classes {sorted(bal)}")
        # "second, to the Class A-2a noteholders and the Class A-2b noteholders, ratably".
        pro_rata = find(r"to the Class A-2a noteholders and the Class A-2b noteholders, ratably", T)
        classes = []
        for name in bal:
            c = {"name": name, "balance": bal[name], "rate": rates[name], "dayCount": days[name]}
            if re.fullmatch(r"A2[AB]", name):
                if not pro_rata:
                    raise ValueError("Class A-2a / A-2b principal not stated ratably")
                c["principal_group"] = "A2"
            classes.append(c)
        put("classes", classes, "cover + ABS table assumptions")

    with reading("fees"):
        # "the servicing fee is the product of (1) 1.00% per annum, (2) one-twelfth (or, in the case of
        # the first payment date, one-sixth) and (3) the aggregate Securitization Value ... and all
        # other monthly fees and expenses equal $5,000 in the aggregate".
        m = find(r"the servicing fee is the product of \(1\) ([\d.]+)% per annum, \(2\) one-twelfth \(or, in the case of the "
                 r"first payment date, (one-sixth|one-twelfth)\) and \(3\) the aggregate Securitization Value[^;]*?and all "
                 r"other monthly fees and expenses equal \$([\d,.]*\d) in the aggregate", T)
        put("servicing_pct", float(m.group(1)), "ABS table assumptions")
        if m.group(2) == "one-sixth":
            # The first Collection Period is two months (cutoff month-end to the month before the first
            # payment date).
            put("first_period_servicing_days", 60, "ABS table assumptions (one-sixth on the first payment date)")
        put("other_fees", num(m.group(3)), "ABS table assumptions (monthly)")

    with reading("reserve"):
        m = find(r"the reserve account is funded with an amount equal to \$([\d,.]*\d)", T)
        put("_reserve_dollars", num(m.group(1)), "ABS table assumptions")
        # "The specified reserve account balance will be, on any payment date, at least 0.25% of the
        # aggregate securitization value as of the cut-off date" (the deposit, held flat).
        mm = find(r"specified reserve account balance \" will be, on any payment date, (?:at least )?([\d.]+)% of the aggregate "
                  r"securitization value as of the cut-off date", T)
        put("reserve_pct_cutoff", float(mm.group(1)), "summary (specified reserve account balance)")
    with reading("target overcollateralization"):
        # "is expected to build to an overcollateralization amount on each payment date equal to 14.00%
        # of the aggregate Securitization Value as of the cut-off date (the " overcollateralization
        # amount ")"; Principal Distribution Amount = notes over "the aggregate Securitization Value ...
        # minus the overcollateralization amount".
        m = find(r"build to an overcollateralization amount on each payment date equal to ([\d.]+)% of the aggregate "
                 r"Securitization Value as of the cut-off date", T)
        put("oc_target_pct", float(m.group(1)), "summary / Description of the Transaction Documents")
        put("oc_base", "initial", "summary")
        if not find(r"\" Principal Distribution Amount \" means[^\n]*?minus the overcollateralization amount", T):
            raise ValueError("Principal Distribution Amount not stated on the overcollateralization amount")
    with reading("clean up call"):
        m = find(r"optional purchase occurs on the payment date on which the aggregate outstanding Note Balance is less than or "
                 r"equal to (\d+)% of the aggregate initial Note Balance", T)
        put("cleanup_pct", float(m.group(1)), "ABS table assumptions")
        put("cleanup_basis", "notes", "ABS table assumptions")

    with reading("cash flow schedule"):
        rows, on = [], False
        for k, v in blocks:
            if k == "t" and v and re.match(r"Monthly Period Ended ; Securitization Value ; Monthly Lease Payment ; Base Residual Value",
                                           " ; ".join(v[0])):
                on = True
                rows += v[1:]
            elif on and k == "p" and not re.fullmatch(r"(?:[A-Z]{1,2}-\s*)?(?:\d+|Field:.*|Table of Contents)", v):
                break
        parsed = []
        for r in rows:
            if len(r) != 4:
                raise ValueError(f"unread schedule row {r}")
            if re.fullmatch(r"Cut-?Off Date", r[0], re.I):
                ym = "cutoff"
            else:
                mm = re.fullmatch(r"(\w+) (\d{4})", r[0])
                if not mm or not MONTHS.get(mm.group(1).lower()):
                    raise ValueError(f"unread schedule row {r}")
                ym = f"{int(mm.group(2)):04d}-{MONTHS[mm.group(1).lower()]:02d}"
            parsed.append((ym, amount(r[1]), amount(r[2]), amount(r[3])))
        if len(parsed) < 13 or parsed[0][0] != "cutoff" or parsed[0][2] or parsed[0][3]:
            raise ValueError("no schedule opening at the cut-off date with no cash")
        # "the lessees make their remaining scheduled lease payments starting in May 2026" (cutoff April
        # 30): each row is a month's cash and the value at that month's end.
        opening = parsed[0][1]
        cut = f.get("cutoff", "")
        cy, cm = int(cut[:4]), int(cut[5:7])
        after_cut = f"{cy + cm // 12:04d}-{cm % 12 + 1:02d}"
        months = [p[0] for p in parsed[1:]]
        if months[0] != after_cut:
            raise ValueError(f"schedule's first month {months[0]}, the cutoff is {cut}")
        for a, b in zip(months, months[1:]):
            ay, am = map(int, a.split("-"))
            if b != f"{ay + am // 12:04d}-{am % 12 + 1:02d}":
                raise ValueError(f"schedule skips from {a} to {b}")
        cash = [p + q for _, _, p, q in parsed[1:]]
        sv = [v for _, v, _, _ in parsed[1:]]
        if sv[-1] > 1:
            raise ValueError(f"schedule read to {months[-1]} ends at {sv[-1]:,.2f}, not 0 (a continuation unread)")
        prev, implied, by_month = opening, [], []
        for t, (c, v) in enumerate(zip(cash, sv), 1):
            if prev > 1e6 and v > 0:
                implied.append(((v + c) / prev - 1) * 1200)
                by_month.append((t, round(implied[-1], 3)))
            prev = v
        implied.sort()
        rate = implied[len(implied) // 2]
        spread = implied[int(len(implied) * 0.9)] - implied[int(len(implied) * 0.1)]
        pv = present_value(cash, rate)
        if abs(pv - opening) / opening > PV_TOLERANCE:
            raise ValueError(f"the schedule at {rate:.4f}% is {pv:,.2f}, not the opening {opening:,.2f}")
        # Each lease is discounted at the greater of 10.50% and its own rate: the pool's implied rate
        # drifts a little. What matters is how far one rate's balance strays from the printed values.
        bal, path_dev = opening, 0.0
        for c, v in zip(cash, sv):
            bal = bal * (1 + rate / 1200) - c
            path_dev = max(path_dev, abs(bal - v) / opening)
        if spread > RATE_SPREAD and path_dev > PATH_TOLERANCE:
            raise ValueError(f"the printed values follow no one rate ({implied[0]:.3f}-{implied[-1]:.3f}%, "
                             f"median {rate:.3f}; the balance at it strays {path_dev:.4%} of the opening value; "
                             f"by month {by_month})")
        # "as of the cut-off date, 10 months have elapsed since the origination of the leases".
        sm = find(r"as of the cut-off date, (\d+) months have elapsed since the origination of the leases", T)
        if not sm:
            raise ValueError("no months elapsed since origination")
        am = find(r"the aggregate Securitization Value of the Included Units as of the cut-off date is \$([\d,.]*\d)", T)
        if am and abs(num(am.group(1)) - opening) > 1:
            raise ValueError(f"assumed cutoff value {am.group(1)} is not the schedule's {opening:,.2f}")
        put("lease_schedule", {"balance": opening, "rate": round(rate, 6), "first_month": after_cut,
                               "seasoning": int(sm.group(1)), "cash": [round(c, 2) for c in cash]},
            f"Appendix B Cash Flow Schedule (implied rates {implied[0]:.3f}-{implied[-1]:.3f}%, balance at {rate:.3f}% "
            f"within {path_dev:.4%} of the printed values); seasoning from the ABS table assumptions")
        if f.get("_reserve_dollars"):
            pct = f["_reserve_dollars"] / opening * 100
            if abs(pct - f.get("reserve_pct_cutoff", pct)) > 0.005:
                raise ValueError(f"reserve deposit {pct:.4f}% is not the specified {f['reserve_pct_cutoff']}%")
            put("reserve_pct_cutoff", pct, "ABS table assumptions (dollars / cutoff value)")
    f.pop("_reserve_dollars", None)
    f["_found"].pop("_reserve_dollars", None)

    with reading("overcollateralization check"):
        # "The initial amount of overcollateralization on the closing date will be approximately 13.00%
        # of the aggregate Securitization Value as of the cut-off date".
        m = find(r"initial amount of overcollateralization on the closing date will be approximately ([\d.]+)% of the "
                 r"aggregate Securitization Value as of the cut-off date", T)
        if m and "classes" in f and "lease_schedule" in f:
            notes = sum(c["balance"] for c in f["classes"])
            oc = (1 - notes / f["lease_schedule"]["balance"]) * 100
            if abs(oc - float(m.group(1))) > 0.05:
                raise ValueError(f"notes {notes:,.0f} leave {oc:.2f}% OC, not {m.group(1)}%")
    with reading("prepayment curve"):
        put("ppa_curve", read_curve(T), "WAL section (Prepayment Assumption)")

    # ABS tables: a "Class A-1 Notes" / "Class A-2a and Class A-2b Notes" caption paragraph, then a
    # table with a "Payment Date ; 0% ; 50% ; ..." header and WAL rows.
    with reading("ABS tables"):
        if "ppa_curve" not in f:
            raise ValueError("the tables' speeds are percentages of the Prepayment Assumption, which is unread")
        names = [c["name"] for c in f.get("classes", [])]
        wal_call, wal_mat, speeds, cur = {}, {}, None, []
        for k, v in blocks:
            if k == "p":
                mm = re.fullmatch(r"Class (" + CLS + r")(?: and Class (" + CLS + r"))? Notes", v, re.I)
                if mm:
                    cur = [cls_name(x) for x in mm.groups() if x]
                    for c in cur:
                        if c not in names:
                            raise ValueError(f"table caption names {c}, not a class")
                continue
            for r in v:
                if cur and r[0] == "Payment Date" and len(r) > 2 and all(re.fullmatch(r"[\d.]+%?", x) for x in r[1:]):
                    sp = [float(x.rstrip("%")) for x in r[1:]]
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        raise ValueError("tables printed at different speeds")
                    continue
                if cur and speeds and r[0].startswith("Weighted Average Life"):
                    key = "Call" if re.search(r"to Call", r[0]) else "Maturity" if re.search(r"to Maturity", r[0]) else None
                    if key is None:
                        raise ValueError(f"WAL row {r[0]!r}")
                    out = wal_call if key == "Call" else wal_mat
                    vals = [float(x) for x in r[1:]]
                    if len(vals) != len(speeds):
                        raise ValueError(f"WAL row of {len(vals)} for {cur}")
                    for c in cur:
                        if c in out:
                            raise ValueError(f"a second WAL row to {key} for {c}")
                        out[c] = vals
        missing = [n for n in names if n not in wal_call or n not in wal_mat]
        if missing:
            raise ValueError(f"no WAL to call / maturity for {missing}")
        put("abs", speeds, "ABS tables (percent of the Prepayment Assumption)")
        put("wal_call", wal_call, "ABS tables")
        put("wal_maturity", wal_mat, "ABS tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
