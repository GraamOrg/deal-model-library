#!/usr/bin/env python3
"""Facts for a GM Financial Automobile Leasing Trust (GMALT) from its 424B prospectus. Deterministic,
no model.

The notes are backed by an exchange note on a designated pool of leases. The prospectus prints, in
its "Payment Schedule of Leases" chart (right after the ABS tables), the decline in the pool's
Securitization Value and the scheduled base monthly payments and base residual values the pool pays
each month; its ABS tables run that schedule at percentages of a "100% Prepayment Assumption" of ABS
rates by month of lease life. The ABS tables' assumptions (i) .. (xviii) state the dates, the class
sizes, rates and day counts, the fees and the reserve. The facts are those the shared builder
(`auto.py`, lease branch) takes: see FACTS.md.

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
#: The builder queue entry for a schedule whose leases are each discounted at their own rate.
PER_LEASE_RATE_QUEUE = "builder-queue/lease-per-lease-discount-rate.md"

_UNITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
          "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
          "nineteen"]
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70}
WORDNUM = {w: i for i, w in enumerate(_UNITS)}
for _t, _v in _TENS.items():
    WORDNUM[_t] = _v
    for _i in range(1, 10):
        WORDNUM[f"{_t}-{_UNITS[_i]}"] = _v + _i
NUMWORD = r"(\d+|" + "|".join(sorted(WORDNUM, key=len, reverse=True)) + r")"


def wnum(s: str) -> int:
    s = s.strip().lower()
    return int(s) if s.isdigit() else WORDNUM[s]


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def clean(text: str) -> str:
    """The text with page furniture ("69 / Table of Contents") and table cell separators of the
    assumption bullets removed, so a sentence broken across a page reads whole."""
    t = re.sub(r"\n(?:S-)?\d{1,3}\nTable of Contents\n", " ", text)
    t = re.sub(r"\n(?:S-)?\d{1,3}\n", " ", t)
    return t


def read_curve(text: str) -> list[float]:
    """The 100% Prepayment Assumption as ABS rates by month of life, month 1 first, from GM's
    numbered sentence: "(1) in month one, prepayments will occur at 0.120% ABS; (2) prepayments will
    increase by approximately 0.030% ABS in each of the months two through twenty-four, reaching
    0.810% ABS in month twenty-four; (3) prepayments will remain at 0.810% ABS until month
    twenty-seven; ... and (9) prepayments will decrease to 1.000% ABS in month forty and will remain
    at that level thereafter." Raises ValueError on a wording it does not read whole."""
    m = find(r"it is assumed that the (?:Lease Assets|leases)[^.]{0,80}? will prepay as follows: (.*?thereafter)\.", text)
    if not m:
        raise ValueError("no prepayment assumption sentence")
    s = m.group(1)
    parts = re.split(r";?\s*(?:and\s+)?\(\d+\)\s*", s)
    parts = [p.strip(" ;,") for p in parts if p.strip(" ;,")]
    P = r"([\d.]+)%\s*ABS"
    N = NUMWORD
    curve: dict[int, float] = {}
    last = 0

    def setm(k, v):
        nonlocal last
        if k != last + 1:
            raise ValueError(f"curve month {k} after month {last}")
        curve[k] = round(v, 6)
        last = k

    tail = False
    for p in parts:
        p = re.sub(r"\s+", " ", p)
        mm = re.fullmatch(r"in month " + N + r",? prepayments will (?:occur|be) at " + P, p, re.I)
        if mm:
            setm(wnum(mm.group(1)), float(mm.group(2)))
            continue
        # a ramp over months A..B (or one month) reaching Y
        mm = re.fullmatch(r"prepayments will (increase|decrease) by (?:approximately )?([\d.]+)%\s*ABS (?:in each of (?:the )?months|in months|each month from month) "
                          + N + r" through " + N + r",? reaching " + P + r" in month " + N, p, re.I)
        if mm:
            a, b, y = wnum(mm.group(3)), wnum(mm.group(4)), float(mm.group(5))
            if wnum(mm.group(6)) != b:
                raise ValueError(f"ramp ends in month {b}, reaches in month {mm.group(6)}")
            base, step = curve[last], float(mm.group(2)) * (1 if mm.group(1).lower() == "increase" else -1)
            if abs(base + step * (b - a + 1) - y) > 0.0015 * (b - a + 1):
                raise ValueError(f"ramp {base}+{step}x{b - a + 1} does not reach {y}")
            for k in range(a, b + 1):
                setm(k, base + (y - base) * (k - a + 1) / (b - a + 1))
            continue
        mm = re.fullmatch(r"prepayments will (increase|decrease) by (?:approximately )?([\d.]+)%\s*ABS in month " + N
                          + r",? reaching " + P, p, re.I)
        if mm:
            a, y = wnum(mm.group(3)), float(mm.group(4))
            step = float(mm.group(2)) * (1 if mm.group(1).lower() == "increase" else -1)
            if abs(curve[last] + step - y) > 0.0015:
                raise ValueError(f"step {curve[last]}+{step} does not reach {y}")
            setm(a, y)
            continue
        mm = re.fullmatch(r"prepayments will remain at " + P + r" (until|through) month " + N, p, re.I)
        if mm:
            y, b = float(mm.group(1)), wnum(mm.group(3))
            if abs(y - curve[last]) > 1e-9:
                raise ValueError(f"remain at {y} after {curve[last]}")
            for k in range(last + 1, b + 1):
                setm(k, y)
            continue
        mm = re.fullmatch(r"prepayments will remain at " + P + r" in month " + N, p, re.I)
        if mm:
            y = float(mm.group(1))
            if abs(y - curve[last]) > 1e-9:
                raise ValueError(f"remain at {y} after {curve[last]}")
            setm(wnum(mm.group(2)), y)
            continue
        mm = re.fullmatch(r"prepayments will (?:increase|decrease) to " + P + r" in month " + N
                          + r",? and (?:will )?remain at that level thereafter", p, re.I)
        if mm:
            setm(wnum(mm.group(2)), float(mm.group(1)))
            tail = True
            continue
        raise ValueError(f"unread curve wording: {p!r}")
    if not tail or sorted(curve) != list(range(1, last + 1)):
        raise ValueError("curve has gaps or no level it remains at")
    return [curve[k] for k in range(1, last + 1)]


def amount(cell: str) -> float:
    """A schedule cell: "$18,412,745.11", "1,102,561,658.98", "$ 0.00", or "-" for none."""
    c = re.sub(r"(?<=[\d,.])\s+(?=[\d,.])", "", cell.replace("$", "")).strip()
    return 0.0 if c in ("-", "") else num(c)


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    C = clean(T)
    f, put, reading = facts_reader()
    refusals: list[str] = []
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"GM Financial Automobile Leasing Trust (\d{4})-(\d)", T)
        put("name", f"GM Financial Automobile Leasing Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"GMALT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        # "the cutoff date, which is the close of business on June 30, 2026" / "which is February 1, 2015"
        m = find(r"as of (?:the )?cutoff date, which is (?:the close of business on )?" + DATE, C)
        put("cutoff", to_date(m), "designated pool")
    with reading("closing"):
        m = find(r"the closing date is assumed to be " + DATE, C)
        put("closing", to_date(m), "ABS table assumptions")
    with reading("first payment date"):
        m = find(r"payments on the notes are made on the (\d+)\s*(?:st|nd|rd|th) day of each month, whether or not "
                 r"that day is a business day, beginning (?:on|in) (" + DATE + ")", C)
        put("pay_day", int(m.group(1)), "ABS table assumptions")
        put("first_dist", to_date(find(DATE, m.group(2))), "ABS table assumptions")

    # Classes: the sizes, day counts and rates the ABS tables assume (bullets xvi .. xviii).
    with reading("classes"):
        m = find(r"the initial (?:aggregate )?principal amount of the (Class A-1 Notes is .*?);? and \(", C)
        sizes, size_src = {}, "ABS table assumptions"
        if m:
            for mm in re.finditer(r"(?:the )?Class ([A-Z](?:-\d(?:-[A-Z])?)?) Notes is \$([\d,]+)", m.group(1)):
                sizes[cls_name(mm.group(1))] = num(mm.group(2))
        else:
            # 2015-2016 state no sizes in the assumptions: "The following table illustrates the expected
            # liabilities of the issuing entity as of the closing date: Class A-1 Notes ; 129,000,000 ..."
            # ("expected capitalization of the issuing entity" in 2015)
            for _, b in doc.tables_after(r"expected (?:liabilities|capitalization) of the issuing entity as of the closing date",
                                         within=2)[:1]:
                for r in b:
                    mm = re.fullmatch(r"Class ([A-Z](?:-\d(?:-[A-Z])?)?) Notes", r[0])
                    if mm and len(r) == 2 and re.fullmatch(r"\$?\s*[\d,]+", r[1]):
                        sizes[cls_name(mm.group(1))] = num(r[1])
            size_src = "capitalization table (expected liabilities as of the closing date)"
            if "A2" in sizes:
                # The table prints one Class A-2; the cover splits it ("Class A-2-A Notes ; 130,000,000 ;
                # 1.30% ; ..." / "Class A-2-B Notes ; 220,000,000 ; One-month LIBOR + 0.60% ; ...").
                cover = {}
                for k, v in doc.blocks:
                    if k == "t":
                        for r in v:
                            mm = re.fullmatch(r"Class A-2-([AB]) Notes(?: \(\d\))*", r[0])
                            if mm and len(r) >= 3 and re.fullmatch(r"\$?\s*[\d,]+", r[1]):
                                cover.setdefault("A2" + mm.group(1), num(r[1]))
                        if cover:
                            break
                if cover:
                    if set(cover) != {"A2A", "A2B"} or abs(sum(cover.values()) - sizes["A2"]) > 1:
                        raise ValueError(f"cover A-2 split {cover} does not make Class A-2 {sizes['A2']:,.0f}")
                    sizes = {k2: v2 for k, v in sizes.items() for k2, v2 in (cover.items() if k == "A2" else [(k, v)])}
                    size_src += " with the cover's A-2-A / A-2-B split"
        if not sizes:
            raise ValueError("no class sizes")
        m = find(r"interest accrues on the notes at the following per annum assumed rates: (.*?)\.(?:\s|$)", C)
        if not m:
            raise ValueError("no assumed rates")
        rates = {}
        # "Class A-2-B Notes, 3.01735% (at a fixed rate)" / "Class A-2-B Notes (at a fixed rate), 0.83480%"
        for mm in re.finditer(r"Class ([A-Z](?:-\d(?:-[A-Z])?)?) Notes(?: \(at a fixed rate\))?,? ([\d.]+)\s*%", m.group(1)):
            rates[cls_name(mm.group(1))] = float(mm.group(2))
        m = find(r"interest accrues on (the Class .*?) on an actual/360 day count and interest accrues on (the Class .*?) on a 30/360 day count", C)
        if not m:
            raise ValueError("no assumed day counts")
        a360 = {cls_name(x) for x in re.findall(r"Class ([A-Z](?:-\d(?:-[A-Z])?)?) Notes", m.group(1))}
        d30 = {cls_name(x) for x in re.findall(r"Class ([A-Z](?:-\d(?:-[A-Z])?)?) Notes", m.group(2))}
        if set(sizes) != set(rates) or set(sizes) != a360 | d30 or a360 & d30:
            raise ValueError(f"sizes {sorted(sizes)}, rates {sorted(rates)}, day counts {sorted(a360)}/{sorted(d30)} differ")
        # The assumption "(iv) the Class A-2-A Notes and the Class A-2-B Notes constitute a single class
        # having equal rights to payments of principal and interest, which will be made on a pro rata
        # basis", or (2019 and earlier, no such bullet) the principal section's "The Class A-2-A Notes and
        # the Class A-2-B Notes will constitute a single class and have equal rights to payments of
        # principal ..., which will be made pro rata"; one WAL table "Class A-2 Notes" for both.
        prorata = find(r"the Class A-2-A Notes and the Class A-2-B Notes (?:will )?constitute a single class (?:and have|having) "
                       r"equal rights to payments of principal(?: and interest)?,? which will be made (?:on a )?pro rata", C)
        classes = []
        for name, bal in sizes.items():
            c = {"name": name, "balance": bal, "rate": rates[name],
                 "dayCount": "Actual/360" if name in a360 else "30/360"}
            if name in ("A2A", "A2B"):
                if not prorata:
                    raise ValueError("Class A-2-A / A-2-B with no pro rata assumption")
                c["principal_group"] = "A2"
            classes.append(c)
        put("classes", classes, f"sizes: {size_src}; day counts, rates: ABS table assumptions")

    with reading("servicing fee"):
        m = find(r"the servicing fee is equal to ([\d.]+)% per annum of the Aggregate Securitization Value", C)
        put("servicing_pct", float(m.group(1)), "ABS table assumptions")
        # "provided, that with respect to the first payment date, the servicing fee is calculated
        # assuming 30 days and a 30/360 day count" (2015-2020)
        m = find(r"with respect to the first (?:payment|distribution) date, the servicing fee is calculated assuming "
                 r"(\d+) days and a 30/360 day count", C)
        if m:
            put("first_period_servicing_days", int(m.group(1)), "ABS table assumptions")
    with reading("trust fees"):
        m = find(r"receive monthly fees equal to \$([\d,.]+) in the aggregate", C)
        if m:
            put("other_fees", num(m.group(1)), "ABS table assumptions")
        elif find(r"the servicing fee is equal to [\d.]+% per annum of the Aggregate Securitization Value of the Lease "
                  r"Assets as of the first day of the collection period and all other fees and expenses equal zero", C):
            put("other_fees", 0, "ABS table assumptions: all other fees and expenses equal zero")
        else:
            raise ValueError("no trust fee assumption")
    asv = None
    with reading("securitization value"):
        m = find(r"the Aggregate Securitization Value of the Lease Assets is \$([\d,.]+)", C)
        asv = num(m.group(1))
    with reading("reserve"):
        m = find(r"the reserve account is funded at all times with an amount equal to \$([\d,.]+)", C)
        put("reserve_pct_cutoff", round(num(m.group(1)) / asv * 100, 8), "ABS table assumptions (dollars / ASV)")

    # The OC target: the Required Pro Forma Note Balance is the ASV minus a share of the initial ASV,
    # one share, or one share "on or prior to the payment in full of the Class A-2 Notes" and another
    # "after the payment date on which the Class A-2 Notes have been paid in full".
    with reading("targeted overcollateralization"):
        m = find(r"Required Pro Forma Note Balance means, for any payment date,? (.*?)(?:\.\s*\n|; provided)", C)
        if not m:
            raise ValueError("no Required Pro Forma Note Balance definition")
        s = m.group(1)
        # 2020: "... 10.00% of the initial Aggregate Securitization Value provided that, if no Class A-2-B
        # Notes are issued, the "Required Pro Forma Note Balance" will mean, for any payment date, a dollar
        # amount equal to the difference of (i) ... minus (ii) 10.00% of the initial Aggregate
        # Securitization Value": the step form holds when the tables assume Class A-2-B Notes.
        no_a2b = re.search(r",? provided that, if no Class A-2-B Notes are issued, the \"Required Pro Forma Note Balance\" will "
                           r"mean, for any payment date, (a dollar amount .*)$", s)
        if no_a2b:
            s = s[:no_a2b.start()]
            if not any(c["name"] == "A2B" and c["balance"] > 0 for c in f.get("classes", [])):
                s = no_a2b.group(1)
        two = re.fullmatch(r"\(1\) (?:on or )?prior to the payment in full of the Class A-2 Notes, a dollar amount equal to the difference "
                           r"of \(i\) the Aggregate Securitization Value at the close of business on the last day of the related "
                           r"collection period minus \(ii\) ([\d.]+)% of the initial Aggregate Securitization Value, and \(2\) "
                           r"(?:on or )?after the payment date on which the Class A-2 Notes have been paid in full, a dollar amount "
                           r"equal to the difference of \(i\) the Aggregate Securitization Value at the close of business on the "
                           r"last day of the related collection period minus \(ii\) ([\d.]+)% of the initial Aggregate "
                           r"Securitization Value", s)
        one = re.fullmatch(r"a dollar amount equal to the difference of \((?:1|i)\) the Aggregate Securitization Value at the close "
                           r"of business on the last day of the related collection period minus \((?:2|ii)\) ([\d.]+)% of the "
                           r"initial Aggregate Securitization Value", s)
        if two:
            # "(1) prior to ... (2) on or after the payment date on which ... paid in full": the payoff
            # date itself takes the second share; the builder's oc_after_paid steps the date after.
            if not re.match(r"\(1\) on or prior to", s) or re.search(r"\(2\) on or after", s):
                refusals.append("OC target steps ON the payment date the Class A-2 Notes are paid in full (\"(1) prior to "
                                "... (2) on or after\"); oc_after_paid steps on the date after: "
                                "builder-queue/oc-target-steps-at-class-payoff.md")
            put("oc_target_pct", float(two.group(1)), "Required Pro Forma Note Balance")
            put("oc_after_paid", {"class": "A2", "pct": float(two.group(2))}, "Required Pro Forma Note Balance")
        elif one:
            put("oc_target_pct", float(one.group(1)), "Required Pro Forma Note Balance")
        else:
            raise ValueError(f"unread Required Pro Forma Note Balance: {s[:200]!r}")
        put("oc_base", "initial", "Required Pro Forma Note Balance (share of the initial ASV)")

    with reading("clean up call"):
        m = find(r"the servicer does not exercise its option to purchase the exchange note after the aggregate (?:principal amount "
                 r"of the notes|note principal balance) has declined to (\d+)% or less of the aggregate (?:principal amount of "
                 r"the notes|note principal balance) on the closing date", C)
        put("cleanup_pct", float(m.group(1)), "ABS table assumptions")
        put("cleanup_basis", "notes", "ABS table assumptions")

    with reading("payment schedule of leases"):
        tabs = doc.tables_after(r"^Payment Schedule of Leases$", within=4)
        rows = [r for _, b in tabs for r in b]
        opening, year, cur_m, cash, sv, first_month = None, 0, 0, [], [], None
        for r in rows:
            if re.fullmatch(r"Initial Balance", r[0]):
                opening = amount(r[-1])
                continue
            mm = re.fullmatch(r"(?:((?:19|20)\d{2})\s*-\s*)?([A-Za-z]+)", r[0])
            if not mm or mm.group(2).lower() not in MONTHS:
                continue
            # Rows are consecutive months; the year is printed on the first row and then on January
            # ("2027 - January"), or on each anniversary month (2023-2: "2024 - April" after "March",
            # "January" bare). Count the months and check every printed name and year against it.
            mon = MONTHS[mm.group(2).lower()]
            if len(r) != 4:
                raise ValueError(f"schedule row {r!r}")
            if first_month is None:
                if not mm.group(1):
                    raise ValueError("first schedule row without its year")
                year, cur_m = int(mm.group(1)), mon
                first_month = f"{year:04d}-{mon:02d}"
            else:
                year, cur_m = (year + 1, 1) if cur_m == 12 else (year, cur_m + 1)
                if mon != cur_m or (mm.group(1) and int(mm.group(1)) != year):
                    raise ValueError(f"schedule row {r[0]!r} is not the month after the one before")
            # Month ; Securitization Value ; Scheduled Base Monthly Payments ; Base Residual Value
            sv.append(amount(r[1]))
            cash.append(amount(r[2]) + amount(r[3]))
        while cash and cash[-1] == 0 and sv[-1] == 0:
            cash.pop()
            sv.pop()
        if not opening or len(cash) < 12:
            raise ValueError("no schedule")
        # 2016: the assumption rounds the ASV to whole dollars ("$1,086,121,647").
        if asv and abs(opening - asv) > 0.5:
            raise ValueError(f"schedule opens at {opening:,.2f}, the assumptions' ASV is {asv:,.2f}")
        m = find(r"each Monthly Payment is made on the last day of each calendar month, whether or not that day is a business "
                 r"day, beginning in (January|February|March|April|May|June|July|August|September|October|November|December),? (\d{4})", C)
        if not m:
            raise ValueError("no first Monthly Payment month in the assumptions")
        stated = f"{int(m.group(2)):04d}-{MONTHS[m.group(1).lower()]:02d}"
        schedule_src = "Payment Schedule of Leases"
        if stated != first_month:
            # 2018-2, 2020-1/2/3, 2021-1, 2022-1 (cutoffs early in a month): the chart labels its first
            # row one or two months after the assumptions' "(ii) each Monthly Payment is made on the last
            # day of each calendar month ... beginning in January 2020". The tables follow (ii): with the
            # first row as January, every payment date of GMALT-2020-1 pays the Securitization Value
            # decline plus a steady 4.05-4.19M of excess spread, and GMALT-2021-1's excess builds exactly
            # the 24.6M to its 10.00% target, then stops; read by the labels, both go negative or
            # overshoot the target. The rows are consecutive months, so the schedule starts at (ii).
            sy, sm = map(int, stated.split("-"))
            fy, fm = map(int, first_month.split("-"))
            if not 0 < (fy - sy) * 12 + fm - sm <= 2:
                raise ValueError(f"schedule labelled from {first_month}, the assumptions' first Monthly Payment is {stated}")
            schedule_src += f" (rows from the assumptions' first Monthly Payment {stated}; the chart labels its first row {first_month})"
            first_month = stated
        prev, implied = opening, []
        for c, v in zip(cash, sv):
            if prev > 1e6 and v > 0:
                implied.append(((v + c) / prev - 1) * 1200)
            prev = v
        implied.sort()
        rate = implied[len(implied) // 2]
        spread = implied[int(len(implied) * 0.9)] - implied[int(len(implied) * 0.1)]
        pv = present_value(cash, rate)
        m = find(r"as of the cutoff date, " + NUMWORD + r" months have elapsed since the inception of (?:the leases|each lease)", C)
        # `sv`: the printed Securitization Value after each month (proposed in the queue entry below;
        # the builder reads balance / rate / first_month / seasoning / cash).
        put("lease_schedule", {"balance": opening, "rate": round(rate, 6), "first_month": first_month,
                               "seasoning": wnum(m.group(1)), "cash": [round(c, 2) for c in cash],
                               "sv": [round(v, 2) for v in sv]},
            schedule_src)
        # "Discount Rate means, with respect to each Lease Asset, the greater of (1) 8.75%, and (2) the
        # implicit lease rate for that Lease Asset": each lease at its own rate, so the printed values
        # follow no one rate (2026-1: 8.25-9.50% month by month). One asset at one rate does not follow
        # the printed Securitization Value: refused until the builder runs the printed path.
        disc = find(r"Discount Rate means, with respect to each Lease Asset, the greater of \(1\) ([\d.]+)%,? and \(2\) the "
                    r"implicit lease rate for that Lease Asset", C)
        if spread > RATE_SPREAD or abs(pv - opening) / opening > PV_TOLERANCE:
            refusals.append(f"lease schedule at per-lease discount rates"
                            + (f" (the greater of {disc.group(1)}% and each lease's implicit rate)" if disc else "")
                            + f": the printed values imply {implied[0]:.3f}-{implied[-1]:.3f}% (10-90% spread "
                            f"{spread:.3f}), one rate {rate:.4f}% gives PV {pv:,.2f} vs {opening:,.2f}; "
                            + PER_LEASE_RATE_QUEUE)
    with reading("prepayment curve"):
        put("ppa_curve", read_curve(C), "Prepayment Assumptions")

    # ABS tables: a one-cell "Class A-1 Notes" row, "Payment Date ; 0% ; 50% ; ...", WAL rows.
    with reading("ABS tables"):
        names = [c["name"] for c in f.get("classes", [])]
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                mm = re.fullmatch(r"Class ([A-Z](?:-\d)?) Notes", r[0]) if len(r) == 1 else None
                if mm:
                    c = cls_name(mm.group(1))
                    cur = [n for n in names if n == c or (n.startswith(c) and len(n) == len(c) + 1 and c[-1].isdigit())] or [c]
                    continue
                if r[0] == "Payment Date" and len(r) > 2 and all(re.fullmatch(r"[\d.]+%", x) for x in r[1:]):
                    sp = [float(x.rstrip("%")) for x in r[1:]]
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        raise ValueError("tables printed at different speeds")
                    continue
                for key, out in (("Call", wal_call), ("Maturity", wal_mat)):
                    if cur and re.match(r"Weighted Average Life to " + key, r[0]):
                        vals = [float(x) for x in r[1:]]
                        if len(vals) != len(speeds):
                            raise ValueError(f"WAL row of {len(vals)} for {cur}")
                        for c in cur:
                            if c in out:
                                raise ValueError(f"two WAL tables for Class {c}")
                            out[c] = vals
        # The retained Class C (2026-3: "The Class C Notes are not being offered by this prospectus")
        # prints no table; every table names a class the assumptions size.
        if not wal_call or any(c not in names for c in wal_call):
            raise ValueError(f"WAL tables for {sorted(wal_call)}, classes {names}")
        put("abs", speeds, "ABS tables (percent of the Prepayment Assumption)")
        put("wal_call", wal_call, "ABS tables")
        put("wal_maturity", wal_mat, "ABS tables")
    if refusals:
        f["_refuse"] = "; ".join(refusals)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
