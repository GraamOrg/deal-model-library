#!/usr/bin/env python3
"""Facts for a Volkswagen Auto Lease Trust (VWALT / VALT) from its 424B prospectus. Deterministic, no model.

A lease pool is its aggregate Securitization Value: Appendix B ("Assumed Cashflows") prints, month by
month, the beginning aggregate securitization value and the monthly payments and base residual values
the leases pay, all discounted at the one Securitization Rate. The WAL tables run that schedule at
percentages of VW Credit's Prepayment Assumption (ABS by month of lease life). The facts are those the
shared builder (`auto.py`, lease branch) takes: see FACTS.md.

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
#: The widest spread (annual percent) between the rates the printed values imply month by month.
RATE_SPREAD = 0.05
#: A printed ramp step ("increase by 0.033% ABS each month") against the step between the printed ends.
STEP_TOLERANCE = 0.0005

MONTH_RX = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
CLS = r"(A-\d(?:-[AB])?|[B-Z])"
WORDS = {"one": 1}


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def amount(cell: str) -> float:
    c = cell.replace("$", "").replace(" ", "").strip()
    return 0.0 if c in ("-", "") else num(c)


def read_curve(text: str) -> list[float]:
    """VW Credit's 100% Prepayment Assumption as ABS % by month of lease life, month 1 first:
    "(1) In month 1, prepayments will occur at 0.033% ABS and increase by 0.033% ABS each month until
    reaching 1.100% ABS in the 33rd month of the life of the lease. (2) In month 33 through 36,
    prepayments remain at 1.100% ABS. (3) In month 37, prepayments decrease to 0.750% ABS and remain at
    that level until the original outstanding principal balance of the contract has been paid in full."
    (2012-2015: "In month one", "1.10%", "In month 34 through 36".)
    0.033 x 33 = 1.089, not 1.100: the printed step is rounded. The ramp is linear between its two
    printed ends (step (1.100 - 0.033) / 32 = 0.03334), checked to round to the printed step."""
    m = find(r"In month (\d+|one), prepayments will occur at ([\d.]+)% ABS and increase by ([\d.]+)% ABS each month until "
             r"reaching ([\d.]+)% ABS in the (\d+)\s*(?:st|nd|rd|th) month of the life of the lease", text)
    if not m:
        raise ValueError("no prepayment ramp sentence")
    a = int(WORDS.get(m.group(1), m.group(1)) if not m.group(1).isdigit() else m.group(1))
    x0, step, y, n = float(m.group(2)), float(m.group(3)), float(m.group(4)), int(m.group(5))
    if a != 1 or n < 3:
        raise ValueError(f"ramp from month {a} to {n}")
    precise = (y - x0) / (n - 1)
    if abs(precise - step) > STEP_TOLERANCE:
        raise ValueError(f"ramp step {step} does not round from {x0} to {y} over months 1-{n} ({precise:.5f})")
    curve = {k: x0 + precise * (k - 1) for k in range(1, n + 1)}
    curve[n] = y
    h = find(r"In month (\d+) through (\d+), prepayments remain at ([\d.]+)% ABS", text)
    if not h or abs(float(h.group(3)) - y) > 1e-9 or int(h.group(1)) not in (n, n + 1):
        raise ValueError("no hold sentence after the ramp")
    for k in range(n + 1, int(h.group(2)) + 1):
        curve[k] = y
    last = int(h.group(2))
    d = find(r"In month (\d+), prepayments decrease to ([\d.]+)% ABS and remain at that level until the original outstanding "
             r"principal balance of the contract has been paid in full", text)
    if not d or int(d.group(1)) != last + 1:
        raise ValueError("no final level sentence after the hold")
    curve[last + 1] = float(d.group(2))
    return [round(curve[k], 8) for k in range(1, last + 2)]


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    # EDGAR field codes and page furniture between blocks ("Field: Page; Sequence: 88; Value: 1", "S-38",
    # "Table of Contents") can split a sentence: drop those lines.
    T = re.sub(r"\n(?:[A-Z]?-? ?Field:[^\n]*|S?-?\d{1,3}|[AB]-\d{1,2}|Table of Contents)(?=\n)", "", T)
    T = re.sub(r"\n(?:[A-Z]?-? ?Field:[^\n]*|S?-?\d{1,3}|[AB]-\d{1,2}|Table of Contents)(?=\n)", "", T)
    T = re.sub(r" +", " ", T).replace("‑", "-")
    T = re.sub(r"(\d) %", r"\1%", T)
    T = re.sub(r"(\d) (st|nd|rd|th)\b", r"\1\2", T)
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"Volkswagen Auto Lease Trust (\d{4})-([A-Z])", T)
        put("name", f"Volkswagen Auto Lease Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"VWALT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        m = find(r"as of " + DATE + r', which we refer to as the " ?cutoff date', T)
        put("cutoff", to_date(m), "summary: Lease Information")
    with reading("closing"):
        # "the closing date is assumed to be November 18, 2026" (2015 and earlier: 'the closing date (the
        # " closing date ") is assumed to be June 21, 2012')
        m = find(r'the closing date (?:\(the " ?closing date ?"\) )?is assumed to be ' + DATE, T)
        put("closing", to_date(m), "WAL assumptions")
    with reading("first payment date"):
        # The tables assume the nominal day: "payments on the notes are made on the 20th day of each month,
        # whether or not that day is a business day, beginning on December 20, 2026" (summary: December 21).
        m = find(r"payments on the notes are made on the (\d+)(?:st|nd|rd|th) day of each month, whether or not that day is a "
                 r"business day, beginning on " + DATE, T)
        put("pay_day", int(m.group(1)), "WAL assumptions")
        put("first_dist", to_date(re.match(DATE, m.group(0)[m.start(2) - m.start(0):])), "WAL assumptions")

    # Classes: the front cover's amounts; the rates, day counts and A-2 split the WAL tables assume.
    with reading("classes"):
        # The first table whose every class row carries its amount (2014-A's front cover merges two rows:
        # "Class A-2-A Notes ; $ $ ; 325,000,000 381,000,000"; the summary table repeats them one a row).
        cover = {}
        for k, v in doc.blocks:
            if k != "t":
                continue
            got, bad = {}, False
            for r in v:
                mm = re.fullmatch(r"Class " + CLS + r"(?: Notes)?", r[0]) if r else None
                if not mm:
                    continue
                if len(r) >= 3 and re.fullmatch(r"\$?\s*[\d,]{7,}", r[1]):
                    got.setdefault(cls_name(mm.group(1)), amount(r[1]))
                else:
                    bad = True
            if got and not bad:
                cover = got
                break
        if not cover:
            raise ValueError("no cover table")
        m = find(r"interest accrues on the notes at the following (?:per annum )?assumed coupon rates: (Class A-1 notes.*?);\s*\n", T)
        if not m:
            raise ValueError("no assumed-rate sentence")
        rates = {cls_name(x): float(y) for x, y in re.findall(r"Class " + CLS + r" notes, ([\d.]+)%", m.group(1))}
        # "the interest on the Class A-1 notes and the Class A-2-B notes is based on an actual/360 day count and the
        # interest on the Class A-2-A notes, the Class A-3 notes and the Class A-4 notes is based on a 30/360 day count"
        # (2014-A: "the Class A-1 and Class A-2-B notes")
        m = find(r"the interest on (the Class A-1 .*?) is based on an actual/360 day count and the interest on (the Class .*?) is "
                 r"based on a 30/360 day count", T)
        if not m:
            raise ValueError("no day count sentence")
        dcs = {}
        for grp, dc in ((m.group(1), "Actual/360"), (m.group(2), "30/360")):
            for x in re.findall(r"Class " + CLS + r"\b", grp):
                dcs[cls_name(x)] = dc
        bal = dict(cover)
        # 2013-A: Class A-2-A (fixed) and A-2-B (LIBOR) issued, the tables assume one "Class A-2 notes, 0.64%" on a
        # 30/360 day count and print one A-2-A and A-2-B table: run them as the one class they assume.
        if "A2" in rates and "A2" not in cover and {"A2A", "A2B"} <= set(cover) and not {"A2A", "A2B"} & set(rates):
            bal = {}
            for n, b in cover.items():
                if n in ("A2A", "A2B"):
                    bal["A2"] = bal.get("A2", 0) + b
                else:
                    bal[n] = b
        sz = (find(r"the initial principal amount of the Class A-2 notes is allocated to the Class A-2-A notes in the amount of "
                   r"\$([\d,]+) and to the Class A-2-B notes in the amount of \$([\d,]+)", T)
              # 2015-A: "the Class A-2 note balance is allocated between the Class A-2-A and the Class A-2-B notes in the
              # amounts of $168,000,000 and $504,000,000, respectively"
              or find(r"the Class A-2 note balance is allocated between the Class A-2-A and the Class A-2-B notes in the amounts "
                      r"of \$([\d,]+) and \$([\d,]+), respectively", T))
        a2 = cover.get("A2A", 0) + cover.get("A2B", 0)
        if sz:
            a, b = num(sz.group(1)), num(sz.group(2))
        elif find(r"the Class A-2 note balance is split equally between the Class A-2-A and the Class A-2-B notes", T):
            a = b = a2 / 2  # 2014-A
        else:
            a = b = None
        if a is not None:
            if abs(a + b - a2) > 1:
                raise ValueError("assumed A-2 split does not add up to the cover's A-2 notes")
            bal["A2A"], bal["A2B"] = a, b
        classes = []
        for name, b in bal.items():
            if b == 0:
                continue
            if name not in rates:
                raise ValueError(f"no assumed rate for Class {name}")
            if name not in dcs:
                raise ValueError(f"no assumed day count for Class {name}")
            c = {"name": name, "balance": b, "rate": rates[name], "dayCount": dcs[name]}
            if re.fullmatch(r"A2[AB]", name):
                c["principal_group"] = "A2"
            classes.append(c)
        if set(rates) - set(bal):
            raise ValueError(f"assumed rates for classes not on the cover: {sorted(set(rates) - set(bal))}")
        put("classes", classes, "cover + WAL assumptions")

    with reading("servicing fee"):
        m = find(r"the servicing fee is ([\d.]+)% per annum of the (?:initial )?aggregate Securitization Value of the Included Units", T)
        put("servicing_pct", float(m.group(1)), "WAL assumptions")
        # Fees table: "Product of (a) one-twelfth (or, in the case of the first payment date, one-sixth), (b) 1.00% and
        # (c) the aggregate Securitization Value ... in the case of the first payment date, at the cutoff date": the first
        # payment date (two collection months) takes two months' fee on the cutoff value.
        if find(r"one-twelfth \(or, in the case of the first payment date, one-sixth\)", T):
            put("first_period_servicing_days", 60, "fees table: one-sixth on the first payment date")

    with reading("other fees"):
        # "investment income equals zero, and the trustees, administration and asset representations reviewer fees and
        # expenses equal zero" (2019-2025-A "the trustees and asset representations reviewer fees"; 2015 and earlier
        # "trustee fees and expenses equal zero").
        m = find(r"investment income equals zero, and (?:the )?trustee(?:s|s,)?(?: administration)?(?: and asset representations "
                 r"reviewer)? fees and expenses equal zero", T)
        put("other_fees", 0, "WAL assumptions: " + m.group(0))

    with reading("reserve"):
        m = find(r"the reserve account is funded with an amount equal to \$([\d,]+\.\d{2})", T)
        put("_reserve_amt", num(m.group(1)), "WAL assumptions")

    with reading("targeted overcollateralization"):
        # '" Targeted Overcollateralization Amount " means, for each payment date, $165,784,832.88 , which is 18.80 % of the
        # aggregate Securitization Value of all Included Units as of the cutoff date.' (2012-2014: 'means $247,050,170.45.')
        tq = r'"\s*Targeted Overcollateralization Amount\s*"\s*means,?\s*'
        step = find(tq + r"\(([ia])\) for each payment date on and prior to the payment date on which the Class (A-\d) Notes are "
                    r"paid in full, \$ ?([\d,]+\.\d{2})\s*,? which is ([\d.]+)% of the aggregate Securitization Value of all "
                    r"Included Units as of the cutoff date and \((?:ii|b)\) for each payment date following the payment date on "
                    r"which the Class (A-\d) Notes are paid in full, \$ ?([\d,]+\.\d{2})\s*,? which is ([\d.]+)%", T)
        if step:
            if step.group(2) != step.group(5):
                raise ValueError("step-down names two classes")
            put("_oc_amt", num(step.group(3)), "glossary: Targeted Overcollateralization Amount (before the step)")
            put("oc_target_pct", float(step.group(4)), "glossary: Targeted Overcollateralization Amount (before the step)")
            # "A2" is a class name, or the principal_group of A-2-A / A-2-B.
            put("oc_after_paid", {"class": cls_name(step.group(2)), "pct": float(step.group(7))},
                "glossary: Targeted Overcollateralization Amount (after the class pays)")
        else:
            m = find(tq + r"(?:for each payment date\s*,\s*)?\$ ?([\d,]+\.\d{2})\s*(?:,\s*which is ([\d.]+)% of the aggregate "
                     r"Securitization Value of all Included Units as of the cutoff date)?\s*\.", T)
            put("_oc_amt", num(m.group(1)), "glossary: Targeted Overcollateralization Amount")
            if m.group(2):
                put("oc_target_pct", float(m.group(2)), "glossary: Targeted Overcollateralization Amount")
        put("oc_base", "initial", "of the cutoff securitization value")

    with reading("clean up call"):
        m = find(r'exercise an "\s*optional purchase\s*" and to purchase the Transaction SUBI Certificate .{0,250}?the aggregate outstanding '
                 r"principal amount of the notes is less than or equal to (\d+)% of the aggregate initial principal amount of the notes", T)
        put("cleanup_pct", float(m.group(1)), "summary: Optional Redemption")
        put("cleanup_basis", "notes", "summary: Optional Redemption")

    with reading("assumed cashflows"):
        # "Monthly Period ; Beginning Aggregate Securitization Value ($) ; Monthly Payments ($) ; Base Residual Value ($)"
        # (2014-A "Collection Period", "Base Residual Value Payments"); the table continues over pages.
        rows, cols = [], None
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                if re.fullmatch(r"(?:Monthly|Collection) Period(?: \(\d\))?", r[0]) and len(r) == 4 \
                        and r[1].startswith("Beginning Aggregate Securitization Value"):
                    if not (r[2].startswith("Monthly Payment") and r[3].startswith("Base Residual Value")):
                        raise ValueError(f"schedule header {r!r}")
                    cols = 4
                    continue
                if cols and re.fullmatch(MONTH_RX + r" \d{4}", r[0]):
                    if len(r) != cols:
                        raise ValueError(f"schedule row {r!r}")
                    rows.append(r)
        if len(rows) < 12:
            raise ValueError("no Appendix B schedule")
        idx = [int(r[0].split()[1]) * 12 + MONTHS[r[0].split()[0].lower()] for r in rows]
        if idx != list(range(idx[0], idx[0] + len(idx))):
            raise ValueError("schedule months are not consecutive")
        mon, yr = rows[0][0].split()
        first_month = f"{int(yr):04d}-{MONTHS[mon.lower()]:02d}"
        ms = find(r"each lease payment is made (?:by each underlying lessee )?on the last day of each calendar month beginning in "
                  + MONTH_RX + r" (\d{4})", T)
        if not ms or f"{int(ms.group(2)):04d}-{MONTHS[ms.group(1).lower()]:02d}" != first_month:
            raise ValueError(f"schedule starts {first_month}, the modeling assumption does not")
        begin = [amount(r[1]) for r in rows]
        printed = [amount(r[2]) + amount(r[3]) for r in rows]
        opening = begin[0]
        # Each row's cash is paid in its month: begin[t+1] = begin[t] x (1 + i) - cash[t]. Some years (2013-A,
        # 2026-C) print the cash one row lower: a first row of 0.00 and begin[t+1] = begin[t] x (1 + i) - cash[t+1].
        # The alignment is the one whose cash discounted at its rate is the opening value.
        fits = []
        for shift in (0, 1):
            if shift and printed[0] != 0:
                continue
            cash = printed[shift:]
            while cash and cash[-1] == 0:
                cash.pop()
            implied = []
            for t in range(len(cash)):
                if t + 1 < len(begin) and begin[t] > 1e6:
                    implied.append(((begin[t + 1] + cash[t]) / begin[t] - 1) * 1200)
            implied.sort()
            rate = implied[len(implied) // 2]
            spread = implied[int(len(implied) * 0.9)] - implied[int(len(implied) * 0.1)]
            pv = present_value(cash, rate)
            fits.append((shift, cash, rate, spread, pv))
        good = [x for x in fits if x[3] <= RATE_SPREAD and abs(x[4] - opening) / opening <= PV_TOLERANCE]
        if len(good) != 1:
            raise ValueError("schedule: " + "; ".join(f"shift {s}: {r:.4f}% spread {sp:.3f}, PV {pv:,.2f} vs {opening:,.2f}"
                                                      for s, _, r, sp, pv in fits))
        shift, cash, rate, _, _ = good[0]
        sr = find(r"the aggregate Securitization Value of the Included Units as of the cutoff date is \$([\d,]+\.\d{2}),? based on the "
                  r"Securitization Rate of ([\d.]+)%", T)
        if not sr or abs(num(sr.group(1)) - opening) > 1:
            raise ValueError(f"Appendix B opens at {opening:,.2f}, the assumptions state {sr.group(1) if sr else None}")
        if abs(rate - float(sr.group(2))) > 0.01:
            raise ValueError(f"the printed values follow {rate:.4f}%, the Securitization Rate is {sr.group(2)}%")
        s = find(r"(\d+) months have elapsed since the origination of the leases in the aggregate", T)
        put("lease_schedule", {"balance": opening, "rate": float(sr.group(2)), "first_month": first_month,
                               "seasoning": int(s.group(1)), "cash": [round(c, 2) for c in cash]},
            "Appendix B Assumed Cashflows" + (" (cash printed one row below its month)" if shift else ""))

    with reading("reserve pct"):
        put("reserve_pct_cutoff", round(f["_reserve_amt"] / f["lease_schedule"]["balance"] * 100, 8),
            "WAL assumptions: reserve deposit / cutoff securitization value")
    with reading("oc pct"):
        pct = f["_oc_amt"] / f["lease_schedule"]["balance"] * 100
        if "oc_target_pct" in f:
            if abs(pct - f["oc_target_pct"]) > 0.01:
                raise ValueError(f"targeted OC ${f['_oc_amt']:,.2f} is {pct:.4f}%, the glossary says {f['oc_target_pct']}%")
        else:
            put("oc_target_pct", round(pct, 8), "glossary: Targeted Overcollateralization Amount / cutoff securitization value")
    for k in ("_reserve_amt", "_oc_amt"):
        f.pop(k, None)
        f["_found"].pop(k, None)

    with reading("prepayment curve"):
        try:
            put("ppa_curve", read_curve(T), "WAL assumptions: Prepayment Assumption")
        except ValueError as e:
            # Without the curve the builder would run flat ABS: never build on that.
            put("_refuse", f"prepayment assumption unread ({e})", "WAL assumptions")
            raise

    # WAL tables: caption paragraph "Percentage of Class A-2-A and A-2-B Note Balance Outstanding (1)", a
    # "Payment Date ; 0% ; 50% ; ..." header, "Weighted Average Life (years) (2)" (no optional purchase: footnote
    # (1) "Percentages assume no optional purchase occurs") and "Weighted Average Life to Optional Purchase".
    with reading("WAL tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, []
        for k, v in doc.blocks:
            if k == "p":
                mm = re.match(r"Percentage of (Class .*?) Note Balances? Outstanding", v)
                if mm:
                    g = mm.group(1)
                    cur = [cls_name(x) for x in re.findall(r"(?:Class |and )" + CLS + r"\b", g)]
                    # 2013-A: the "A-2-A and A-2-B" table is the one Class A-2 the tables assume.
                    have = [c["name"] for c in f.get("classes", [])]
                    cur = list(dict.fromkeys(c[:-1] if c not in have and c[:-1] in have else c for c in cur))
                continue
            for r in v:
                hdr = r[1:] if r[0] == "Payment Date" else r
                if len(hdr) > 2 and all(re.fullmatch(r"[\d.]+%", x) for x in hdr):
                    sp = [float(x.rstrip("%")) for x in hdr]
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        raise ValueError("tables printed at different speeds")
                    continue
                for rx, out in ((r"Weighted Average Life to Optional Purchase", wal_call),
                                (r"Weighted Average Life \(years\)", wal_mat)):
                    if cur and re.match(rx, r[0]):
                        vals = [float(x) for x in r[1:]]
                        if len(vals) != len(speeds):
                            raise ValueError(f"WAL row of {len(vals)} for {cur}")
                        for c in cur:
                            if c in out:
                                raise ValueError(f"a second WAL row for Class {c}: a table caption was not read")
                            out[c] = vals
                        break
        if not wal_call:
            raise ValueError("no WAL tables")
        # "Percentage of Class A-2 Note Balance Outstanding" covers the pro rata A-2-A and A-2-B.
        names = [c["name"] for c in f.get("classes", [])]
        for out in (wal_call, wal_mat):
            for c in list(out):
                if c not in names:
                    subs = [n for n in names if re.fullmatch(c + r"[A-Z]", n)]
                    if subs:
                        for n in subs:
                            out[n] = out[c]
                        del out[c]
        if names and set(names) != set(wal_call):
            raise ValueError(f"WAL tables for {sorted(wal_call)}, classes {sorted(names)}")
        put("abs", speeds, "WAL tables (percent of the Prepayment Assumption)")
        put("wal_call", wal_call, "WAL tables")
        put("wal_maturity", wal_mat, "WAL tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
