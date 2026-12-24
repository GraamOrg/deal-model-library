#!/usr/bin/env python3
"""Facts for a Ford Credit Auto Lease Trust (FORDL) from its 424B prospectus. Deterministic, no model.

A lease pool is its securitization value: the prospectus prints, in its "Payment Schedule of
Leases" annex, the base monthly payments and base residual values the reference pool pays each
month and the securitization value they leave, and its WAL tables run that schedule at percentages
of a prepayment curve of ABS rates by month of lease life. The facts are those the shared builder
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
#: DATE that also takes a space before the comma ("April 1 , 2018").
DATE_SP = DATE.replace(r"(\d{1,2}),", r"(\d{1,2})\s?,")
assert DATE_SP != DATE
#: Month counts spelled out, one first.
WORDS = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty"]


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def read_curve(text: str) -> list[float]:
    """The 100% prepayment assumption as ABS rates by month of life, month 1 first, from Ford's
    sentence: "(1) at 0.050% ABS for month 1, (2) increase by 0.037% ABS each month starting with
    month 2 until reaching 0.605% in month 16, and remain at that level through month 28, ... and
    (4) decrease by 0.134% ABS to 0.800% ABS in month 39, and remain at that level until the leases
    are paid in full". Raises ValueError on a wording it does not read whole."""
    m = find(r"prepayments will occur during the life of the leases (.*?until the leases are paid in full)", text)
    if not m:
        raise ValueError("no prepayment curve sentence")
    s = m.group(1)
    curve: dict[int, float] = {}
    pos = 0
    rx = [
        ("start", re.compile(r"at ([\d.]+)% ABS (?:for|in) month (\d+)")),
        ("ramp", re.compile(r"(increase|decrease) by ([\d.]+)% ABS each month starting (?:with|in) month (\d+) until reaching ([\d.]+)%(?: ABS)? in month (\d+)")),
        ("step", re.compile(r"(?:increase|decrease) by ([\d.]+)% ABS to ([\d.]+)% ABS in month (\d+)")),
        ("hold", re.compile(r"remain at that level through month (\d+)")),
        ("end", re.compile(r"remain at that level until the leases are paid in full")),
    ]
    last = 0
    while pos < len(s):
        best = None
        for kind, r in rx:
            mm = r.search(s, pos)
            if mm and (best is None or mm.start() < best[1].start()):
                best = (kind, mm)
        if best is None:
            break
        kind, mm = best
        gap = re.sub(r"[\s,;()\d]|and", "", s[pos:mm.start()])
        if gap:
            raise ValueError(f"unread curve wording: {s[pos:mm.start()]!r}")
        if kind == "start":
            n = int(mm.group(2))
            if n != last + 1:
                raise ValueError(f"curve starts at month {n}")
            curve[n] = float(mm.group(1))
            last = n
        elif kind == "ramp":
            sign = 1 if mm.group(1) == "increase" else -1
            step, a, y, b = float(mm.group(2)), int(mm.group(3)), float(mm.group(4)), int(mm.group(5))
            if a != last + 1:
                raise ValueError(f"ramp starts at month {a} after month {last}")
            base = curve[last]
            for k in range(a, b + 1):
                curve[k] = round(base + sign * step * (k - a + 1), 6)
            if abs(curve[b] - y) > 0.0015:
                raise ValueError(f"ramp reaches {curve[b]} not {y} in month {b}")
            curve[b] = y
            last = b
        elif kind == "step":
            y, a = float(mm.group(2)), int(mm.group(3))
            if a != last + 1:
                raise ValueError(f"step at month {a} after month {last}")
            curve[a] = y
            last = a
        elif kind == "hold":
            b = int(mm.group(1))
            for k in range(last + 1, b + 1):
                curve[k] = curve[last]
            last = b
        elif kind == "end":
            pos = len(s)
            break
        pos = mm.end()
    if not curve or sorted(curve) != list(range(1, last + 1)):
        raise ValueError("curve has gaps")
    return [curve[k] for k in range(1, last + 1)]


def rows_after(doc: Doc, pattern: str, within: int = 4) -> list[list[str]]:
    """Table rows after the first paragraph or table row matching pattern, through `within` blocks."""
    rx = re.compile(pattern, re.I)
    for i, (k, v) in enumerate(doc.blocks):
        if k == "p" and rx.search(v):
            return [r for kk, b in doc.blocks[i + 1:i + 1 + within] if kk == "t" for r in b]
        if k == "t":
            for j, r in enumerate(v):
                if any(rx.search(x) for x in r):
                    return v[j + 1:] + [r for kk, b in doc.blocks[i + 1:i + 1 + within] if kk == "t" for r in b]
    return []


def amount(cell: str) -> float:
    """A schedule cell: "$ 29,946,613.24", "29,946,613.24", or "-" / "$ -" for none."""
    c = cell.replace("$", "").strip()
    return 0.0 if c in ("-", "") else num(c)


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"Ford Credit Auto Lease Trust (\d{4})-([A-Z])", T)
        put("name", f"Ford Credit Auto Lease Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"FORDL-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        # 2021-B and earlier: "as of September 1, 2021 , or the "cutoff date.""; 2016-A..2018-B "as of
        # April 1 , 2018, or the "cutoff date.""; 2012-2015 "on or after February 1, 2012, the "cutoff date,""
        m = find(r"(?:as of|on or after) " + DATE_SP + r' ?,? (?:or )?the "cutoff date', T)
        put("cutoff", to_date(m), "summary")
    with reading("closing"):
        # (2015 and earlier: 'on or about October 27, 2015 , the "closing date."')
        m = find(r"on or about " + DATE_SP + r' ?,? (?:or )?the "closing date', T)
        put("closing", to_date(m), "summary")
    with reading("first payment date"):
        m = find(r"The first payment date will be " + DATE, T)
        put("first_dist", to_date(m), "summary")
        m = find(r"on the (\d+)(?:st|nd|rd|th) day of each month", T)
        put("pay_day", int(m.group(1)), "summary")

    # Classes: the cover's principal amounts, the rates and the A-2 split the ABS tables assume.
    with reading("classes"):
        cover, cover_rates = {}, {}
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                mm = re.fullmatch(r"Class ([A-Z](?:-\d[a-z]?)?) notes(?: \([\d)(]+\))?", r[0]) if r else None
                # 2018-B: the first row carries the "$": "Class A-1 notes ; $ 177,000,000 ; ..."
                if mm and len(r) >= 3 and re.fullmatch(r"(?:\$\s?)?[\d,]+", r[1]):
                    cover.setdefault(cls_name(mm.group(1)), num(r[1]))
                    # "Class A-1 notes (1) ; $ 181,530,000 ; 0.35765% ; March 15, 2013"
                    if re.fullmatch(r"[\d.]+ ?%", r[2]):
                        cover_rates.setdefault(cls_name(mm.group(1)), float(r[2].rstrip("% ")))
            if cover:
                break
        rates = {}
        for r in rows_after(doc, r"interest accrues on the notes at the following rates", within=4):
            mm = re.fullmatch(r"Class ([A-Z](?:-\d[a-z]?)?)", r[0]) if len(r) == 2 else None
            if mm:
                rates[cls_name(mm.group(1))] = float(r[1].rstrip("%"))
            elif rates:
                break
        if not rates:
            # 2015 and earlier, one bullet: "interest accrues on the Class A-1 notes at 0.50%, the Class
            # A-2a notes at 1.28%, ..., the Class C notes at 2.76% and none of the notes accrues
            # interest at a floating rate"
            s = find(r"interest accrues on (the Class A-1 notes at .*?)(?: and none of the notes accrues interest at a floating rate|,? and\s*$|\n)", T)
            if s:
                # (2013-B misprints one: "the Class A-4 notes as 1.35%")
                for mm in re.finditer(r"(?:the |and )?Class ([A-Z](?:-\d[a-z]?)?) notes a[ts] ([\d.]+) ?%", s.group(1)):
                    rates[cls_name(mm.group(1))] = float(mm.group(2))
        rate_src = "cover + ABS table assumptions"
        if not rates and find(r"Interest will accrue on the notes at the per annum interest rate for each class specified "
                              r"on the cover of this prospectus supplement", T) \
                and not find(r"interest accrues on the (?:notes|Class A-1 notes) at", T):
            # 2012-A, 2012-B, 2013-A: the ABS table assumptions state no note rates; the notes accrue
            # "at the per annum interest rate for each class specified on the cover", so the cover's.
            rates = dict(cover_rates)
            rate_src = "cover (principal amounts and interest rates; the ABS assumptions state no note rates)"
        if not rates:
            raise ValueError("no assumed-rate table")
        split = find(r"the principal amount of the Class A-2 notes is allocated to Class A-2a notes in the amount of \$([\d,]+) "
                     r"and to Class A-2b notes in the amount of \$([\d,]+)", T)
        # 2020-A: one Class A-2 issued (1.80%), the tables assume a split: "the Class A-2 notes are
        # deemed to consist of Class A-2a notes in the principal amount of $191,000,000 and Class A-2b
        # notes in the principal amount of $191,000,000, with all amounts to be paid on the Class A-2
        # notes being allocated pro rata", rates from the assumed-rate table.
        if not split:
            split = find(r"the Class A-2 notes are deemed to consist of Class A-2a notes in the principal amount of "
                         r"\$([\d,]+) and Class A-2b notes in the principal amount of \$([\d,]+), with all amounts to "
                         r"be paid on the Class A-2 notes being allocated pro rata", T)
        bal = {}
        for name, b in cover.items():
            if split and name in ("A2", "A2A", "A2B"):
                if "A2A" not in bal:
                    bal["A2A"], bal["A2B"] = num(split.group(1)), num(split.group(2))
                continue
            bal[name] = b
        if split:
            a2 = sum(b for n, b in cover.items() if n in ("A2", "A2A", "A2B"))
            if abs(bal["A2A"] + bal["A2B"] - a2) > 1:
                raise ValueError("A-2 split does not add up to the A-2 notes")
        day_a360 = {"A1"}
        floaters = {c for c in cover if find(r"Class " + c[0] + "-" + c[1:].lower() + r" notes \([\d)(]+\) ; (?:\$\s?)?[\d,]+ ; "
                                               r"(?:30-day average SOFR|one-month LIBOR)", T)}
        classes = []
        for name in bal:
            if name not in rates:
                raise ValueError(f"no assumed rate for Class {name}")
            c = {"name": name, "balance": bal[name], "rate": rates[name],
                 "dayCount": "Actual/360" if name in day_a360 or name in floaters else "30/360"}
            if name.startswith("A2") and len(name) == 3:
                c["principal_group"] = "A2"
            classes.append(c)
        put("classes", classes, rate_src)

    with reading("servicing fee"):
        # 2022-A and earlier: "a servicing fee for each month equal to 1/12 of 1.00% ..."
        m = find(r"a servicing fee (?:for each month )?equal to 1/12 of ([\d.]+)% of the total securitization value at the beginning", T)
        put("servicing_pct", float(m.group(1)), "summary")
    # The ABS tables' assumptions state no trust fees; an unstated fee is 0.
    put("other_fees", 0, "not stated in the ABS table assumptions")
    with reading("reserve"):
        # 2022-A on "in an amount equal to at least 0.25% of ..."; 2021-B and earlier "at 0.25 % of ...".
        m = find(r"reserve account will be funded on the closing date (?:in an amount equal to at least|at) ([\d.]+) ?% "
                 r"of the initial total securitization value", T)
        put("reserve_pct_cutoff", float(m.group(1)), "summary")
        # 2012: "... will be deposited in the reserve account until the reserve account balance reaches
        # the targeted reserve amount of $34,124,443.61 which is 2.50% of the initial total
        # securitization value": a reserve that builds from the deposit to a higher target.
        tr = find(r"until the reserve account balance reaches the targeted reserve amount of \$ ?[\d,.]+,? which is ([\d.]+) ?%", T)
        if tr and float(tr.group(1)) != float(m.group(1)):
            put("reserve_target_pct_cutoff", float(tr.group(1)), "summary: targeted reserve amount, built from excess")
    with reading("targeted overcollateralization"):
        # (2015 and earlier: 'The "Targeted Overcollateralization Amount" is an amount equal to $ 154,280,808.93 ,
        # which is 13.70% of the initial total securitization value')
        m = find(r'The "[Tt]argeted [Oo]vercollateralization [Aa]mount" is an amount equal to \$ ?[\d,.]+ ?, (?:or|which is) '
                 r'([\d.]+) ?% of the initial total securitization value', T)
        decline = find(r"Regular Principal Payment - to the noteholders, sequentially by class, the amount equal to the excess "
                       r"of \(a\) the total securitization value at the beginning of the preceding month, over \(b\) the total "
                       r"securitization value at the beginning of the month that includes the payment date", T)
        if m:
            put("oc_target_pct", float(m.group(1)), "credit enhancement")
            put("oc_base", "initial", "credit enhancement")
        elif decline:
            # 2012: no target; principal is the decline in securitization value, so the OC stays at its
            # closing dollars: "On the closing date, overcollateralization will be $189,727,744.42".
            oc0 = find(r"On the closing date, overcollateralization will be \$ ?([\d,]+\.\d{2})", T)
            put("oc_target_pct", 0.0, "summary: principal = the securitization value decline")
            put("oc_floor_amt", num(oc0.group(1)), "summary: overcollateralization on the closing date")
        else:
            # 2025-A on: "(a) $140,449,485.65, or 9.00% of the initial total securitization value, for
            # the cutoff date and any payment date on or before the date the Class A-2 notes are paid
            # in full or (b) $117,041,238.04, or 7.50% of the initial total securitization value, for
            # any payment date after the Class A-2 notes are paid in full" (2025-A: "the floating rate
            # notes"). A step-down on the initial value at a class payoff: `oc_after_paid`.
            m = find(r'The "targeted overcollateralization amount" for the notes,? will be an amount equal to '
                     r'\(a\) \$ ?[\d,.]+, or ([\d.]+)% of the initial total securitization value, for the cutoff date '
                     r'and any payment date on or before the date the (Class A-2|floating rate) notes are paid in full '
                     r'or \(b\) \$ ?[\d,.]+, or ([\d.]+)% of the initial total securitization value, for any payment '
                     r'date after the \2 notes are paid in full', T)
            put("oc_target_pct", float(m.group(1)), "credit enhancement")
            put("oc_base", "initial", "credit enhancement")
            if m.group(2) == "Class A-2":
                after = {"class": "A2", "pct": float(m.group(3))}
            else:
                fl = [c["name"] for c in f["classes"] if c["name"] in floaters]
                if not fl:
                    raise ValueError("target steps at the floating rate notes' payoff, no floating class read")
                after = {"classes": fl, "pct": float(m.group(3))}
            put("oc_after_paid", after, "credit enhancement")
    with reading("clean up call"):
        # 2018-A on "if the principal amount of the notes on that payment date will be 5% or less of ...";
        # 2016-A..2017-B "if the principal amount of the notes at the end of the prior month is 5% or
        # less ..."; 2012-2015 "on any payment date that the principal amount of the notes is 5% or less ..."
        m = find(r'"clean up call" option to purchase the exchange note on any payment date (?:if|that) the principal '
                 r"amount of the notes (?:on that payment date will be|at the end of the prior month is|is) (\d+)% or "
                 r"less of the initial principal amount of the notes", T)
        put("cleanup_pct", float(m.group(1)), "summary")
        put("cleanup_basis", "notes", "summary")

    with reading("payment schedule of leases"):
        tabs = doc.tables_after(r"^Payment Schedule of Leases$", within=4)
        rows = [r for _, b in tabs for r in b]
        opening, year, cash, sv, first_month = None, None, [], [], None
        for r in rows:
            # 2016-A: the year and month share the first cell, "2016 - March ; 1,113,917,876.25 ; ..."
            # (2015-B "2015- October")
            ym = re.fullmatch(r"((?:19|20)\d{2}) ?- ?([A-Za-z]+)", r[0]) if r else None
            if ym and ym.group(2).lower() in MONTHS:
                r = [ym.group(1), ym.group(2)] + r[1:]
            if re.fullmatch(r"Initial Balance", r[0]):
                opening = amount(r[-1])
                continue
            # (2012: "2012- ; February ; ...")
            if re.fullmatch(r"(19|20)\d{2} ?-?", r[0]):
                year = int(r[0][:4])
                if len(r) == 1:
                    continue
                # 2020-B and earlier: the year opens the row, "2020 ; July ; 1,588,488,315.75 ; ..."
                r = r[1:]
            mon = MONTHS.get(r[0].lower())
            if mon and year and len(r) >= 4:
                vals = [x for x in r[1:]]
                # Month ; Securitization Value ; Payments ; % ; Residual ; %
                pay = amount(vals[1])
                res = amount(vals[3]) if len(vals) >= 4 else 0.0
                sv.append(amount(vals[0]))
                cash.append(pay + res)
                if first_month is None:
                    first_month = f"{year:04d}-{mon:02d}"
        if not opening or len(cash) < 12:
            raise ValueError("no schedule")
        prev, implied = opening, []
        for c, v in zip(cash, sv):
            if prev > 1e6 and v > 0:
                implied.append(((v + c) / prev - 1) * 1200)
            prev = v
        implied.sort()
        rate = implied[len(implied) // 2]
        spread = implied[int(len(implied) * 0.9)] - implied[int(len(implied) * 0.1)]
        if spread > RATE_SPREAD:
            raise ValueError(f"the printed values follow no one rate ({implied[0]:.3f}-{implied[-1]:.3f}%)")
        pv = present_value(cash, rate)
        if abs(pv - opening) / opening > PV_TOLERANCE:
            raise ValueError(f"the schedule at {rate:.4f}% is {pv:,.2f}, not the opening {opening:,.2f}")
        # 2016-A spells it: "as of the cutoff date, eleven months have passed ..."
        # (2015 and earlier "since the inception of the leases")
        m = find(r"as of the cutoff date, (\d+|" + "|".join(WORDS) + r") months have (?:passed|occurred) since the (?:origination|inception) of the leases", T)
        seas = m.group(1).lower()
        put("lease_schedule", {"balance": opening, "rate": round(rate, 6), "first_month": first_month,
                               "seasoning": int(seas) if seas.isdigit() else WORDS.index(seas) + 1, "cash": [round(c, 2) for c in cash]},
            "Annex A Payment Schedule of Leases")
    with reading("prepayment curve"):
        put("ppa_curve", read_curve(T), "ABS table assumptions")

    # ABS tables: "Class A-1 ; Class A-2a and A-2b" captions, a speed header, WAL rows.
    with reading("ABS tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, []
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                # 2020-A "Class A-1 ; Class A-2 (2)": footnote (2) deems the A-2 notes split into
                # A-2a and A-2b, pro rata: the one table is both.
                cap = r"Class ([A-Z](?:-\d[a-z]?)?)(?: and ([A-Z]?-?\d[a-z]))?(?: \(\d\))?"
                # 2015-B: "Payment ; Class B ; Class C" over "Date ; 0% ; 50% ; ..."
                if len(r) > 1 and r[0] == "Payment" and all(re.fullmatch(cap, x) for x in r[1:]):
                    r = r[1:]
                if all(re.fullmatch(cap, x) for x in r) and r:
                    cur = []
                    names = {c["name"] for c in f.get("classes") or []}
                    for x in r:
                        mm = re.fullmatch(cap, x)
                        g = [cls_name(mm.group(1))]
                        if mm.group(2):
                            g.append(cls_name(mm.group(1)[:-1] + mm.group(2)[-1]))
                        if g == ["A2"] and "A2" not in names and {"A2A", "A2B"} <= names:
                            g = ["A2A", "A2B"]
                        cur.append(g)
                    continue
                if r[0] in ("Payment Date", "Date") and len(r) > 2 and all(re.fullmatch(r"[\d.]+%", x) for x in r[1:]):
                    sp = [float(x.rstrip("%")) for x in r[1:]]
                    n = len(sp) // max(len(cur), 1)
                    if speeds is None:
                        speeds = sp[:n]
                    elif sp[:n] != speeds:
                        raise ValueError("tables printed at different speeds")
                    continue
                for key, out in (("Call", wal_call), ("Maturity", wal_mat)):
                    if cur and re.match(r"Weighted Average Life to " + key, r[0]):
                        vals = [float(x) for x in r[1:]]
                        n = len(speeds)
                        if len(vals) != n * len(cur):
                            raise ValueError(f"WAL row of {len(vals)} for {cur}")
                        for gi, g in enumerate(cur):
                            for c in g:
                                # A caption not read leaves the previous one current: never overwrite.
                                if c in out:
                                    raise ValueError(f"a second WAL to {key} row for Class {c}: a table caption was not read")
                                out[c] = vals[gi * n:(gi + 1) * n]
        put("abs", speeds, "ABS tables (percent of the prepayment assumption)")
        put("wal_call", wal_call, "ABS tables")
        put("wal_maturity", wal_mat, "ABS tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
