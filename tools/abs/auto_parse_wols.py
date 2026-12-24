#!/usr/bin/env python3
"""Facts for a World Omni Automobile Lease Securitization Trust (WOLS) from its 424B prospectus.
Deterministic, no model.

A lease pool is its securitization value. 2022-A on print, in "Appendix B: Assumed Cash Flows",
the base monthly payments and base residual payments the reference pool pays each collection period
and the securitization value they leave; the WAL tables run that schedule at percentages of a
prepayment curve of ABS rates by month of lease life. 2021-A and earlier print no schedule (the
tables run the actual leases): the parser emits `lease_tape` (the Securitization Rate, the printed
aggregate Securitization Value and lease count, the first lease payment month, the seasoning) and the
loop builds `lease_schedule` from the deal's issuance asset-level tape (lease_tape.py). Their class
sizes, where the assumptions state none (2017-A .. 2019-A), are the cover's.

Each lease's securitization value is discounted at "the greater of the Securitization Rate and the
Lease Rate", so the pool follows one rate only as nearly as few leases carry a rate above the
Securitization Rate: the schedule is taken only when the rates its printed values imply agree and
the schedule discounted at that rate is the opening value (PV_TOLERANCE, RATE_SPREAD).

The first collection period runs from the Actual Cutoff Date (a fiscal month end, "each fiscal
month of World Omni is equivalent to a calendar month") through the end of the month before the
first Payment Date: two months ("for the first Payment Date, the servicing fee will be based on 60
days"; leases pay "starting February 2026", the schedule's first row is "March 2026" and carries
two base monthly payments). The schedule then starts with the first lease payment month, which
pays nothing of its own: its payment is collected in the first printed period.

The facts are those the shared builder (`auto.py`, lease branch) takes: see FACTS.md. A fact the
document does not state is left out, and the loop refuses the deal naming it.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONTHS, Doc, facts_reader, find, num, to_date

#: |PV of the schedule at its rate - the opening securitization value| / that value.
PV_TOLERANCE = 0.001
#: The widest spread (annual percent) between the 10th and 90th percentile of the rates the printed
#: values imply month by month.
RATE_SPREAD = 0.05

CLS = r"[A-Z](?:-\d[a-z]?)?"


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def amount(cell: str) -> float:
    c = cell.replace("$", "").replace(" ", "").strip()
    return 0.0 if c in ("-", "") else num(c)


def month_index(y: int, m: int) -> int:
    return y * 12 + m - 1


def read_curve(text: str) -> list[float]:
    """The 100% prepayment assumption as ABS rates by month of life, month 1 first, from World Omni's
    bullets: "In month one, prepayments will occur at 0.35% ABS and increase by 0.06% ABS each month
    until reaching 1.25% ABS in the 16 th month of the life of the lease." / "In month 17,
    prepayments will increase by 0.02% ABS each month until reaching 1.65% ABS in the 36 th month
    ..." / "In months 37 through 49, prepayments remain at 1.65% ABS." / "In month 50, prepayments
    decrease to 1.50% ABS and remain at that level until the original outstanding principal balance
    of the contract has been paid in full." Raises ValueError on a wording it does not read whole."""
    m = find(r'"100% Prepayment Assumption," assumes that the original principal balance of the leases will prepay as follows:'
             r"(.*?remain at that level until the original outstanding principal balance of the contract has been paid in full)", text)
    if not m:
        raise ValueError("no prepayment curve bullets")
    s = re.sub(r"\s+", " ", m.group(1))
    # Page furniture between bullets: "Field: Page; Sequence: 113 ... Field: /Page", "S-41 Table of Contents".
    s = re.sub(r"(?:[A-Z]?-\s?)?Field: Page;.*?Field: /Page", " ", s)
    s = re.sub(r"\b(?:S-)?\d{1,3} Table of Contents\b", " ", s)
    s = re.sub(r"(\d+) (?:th|st|nd|rd) month", r"\1th month", s)
    curve: dict[int, float] = {}
    last = 0
    rx = [
        ("start", re.compile(r"In month one, prepayments will occur at ([\d.]+)% ABS and increase by ([\d.]+)% ABS each month "
                             r"until reaching ([\d.]+)% ABS in the (\d+)th month")),
        ("ramp", re.compile(r"In month (\d+), prepayments will (increase|decrease) by ([\d.]+)% ABS each month until reaching "
                            r"([\d.]+)% ABS in the (\d+)th month")),
        ("hold", re.compile(r"In months (\d+) through (\d+), prepayments remain at ([\d.]+)% ABS")),
        ("end", re.compile(r"In month (\d+), prepayments (?:increase|decrease) to ([\d.]+)% ABS and remain at that level until")),
    ]
    pos = 0
    while pos < len(s):
        best = None
        for kind, r in rx:
            mm = r.search(s, pos)
            if mm and (best is None or mm.start() < best[1].start()):
                best = (kind, mm)
        if best is None:
            break
        kind, mm = best
        gap = re.sub(r"[\s·•●;|.]|\[t\]|of the life of the lease", "", s[pos:mm.start()])
        if gap:
            raise ValueError(f"unread curve wording: {s[pos:mm.start()]!r}")
        if kind == "start":
            a0, step, y, b = float(mm.group(1)), float(mm.group(2)), float(mm.group(3)), int(mm.group(4))
            for k in range(1, b + 1):
                curve[k] = round(a0 + step * (k - 1), 6)
            if abs(curve[b] - y) > 0.0015:
                raise ValueError(f"ramp reaches {curve[b]} not {y} in month {b}")
            curve[b] = y
            last = b
        elif kind == "ramp":
            a, sign, step, y, b = int(mm.group(1)), 1 if mm.group(2) == "increase" else -1, float(mm.group(3)), float(mm.group(4)), int(mm.group(5))
            if a != last + 1:
                raise ValueError(f"ramp starts at month {a} after month {last}")
            base = curve[last]
            for k in range(a, b + 1):
                curve[k] = round(base + sign * step * (k - a + 1), 6)
            if abs(curve[b] - y) > 0.0015:
                raise ValueError(f"ramp reaches {curve[b]} not {y} in month {b}")
            curve[b] = y
            last = b
        elif kind == "hold":
            a, b, y = int(mm.group(1)), int(mm.group(2)), float(mm.group(3))
            if a != last + 1 or abs(curve[last] - y) > 1e-9:
                raise ValueError(f"hold from month {a} at {y} after month {last} at {curve.get(last)}")
            for k in range(a, b + 1):
                curve[k] = y
            last = b
        elif kind == "end":
            a, y = int(mm.group(1)), float(mm.group(2))
            if a != last + 1:
                raise ValueError(f"final level at month {a} after month {last}")
            curve[a] = y
            last = a
            pos = len(s)
            break
        pos = mm.end()
    if not curve or sorted(curve) != list(range(1, last + 1)) or pos < len(s):
        raise ValueError("curve has gaps or no final level")
    return [curve[k] for k in range(1, last + 1)]


def bullets(doc: Doc, intro: str) -> list[str]:
    """The one-cell bullet rows ("· ; text") after the paragraph matching intro, up to the next paragraph
    that is not page furniture."""
    rx = re.compile(intro, re.I)
    out: list[str] = []
    for i, (k, v) in enumerate(doc.blocks):
        if k == "p" and rx.search(v):
            for kk, b in doc.blocks[i + 1:]:
                if kk == "p":
                    if re.match(r"(?:S?-?\s?)?Field:|^S?-?\d{1,3}$|^Table of Contents$", b):
                        continue
                    break
                for r in b:
                    if len(r) == 2 and re.fullmatch(r"[·•●]", r[0]):
                        out.append(r[1])
                    elif out and len(r) == 1:
                        out[-1] += " " + r[0]
            return out
    return out


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"World Omni Automobile Lease Securitization Trust (\d{4})-([A-Z])", T)
        put("name", f"World Omni Automobile Lease Securitization Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"WOLS-{m.group(1)}-{m.group(2)}", "cover")

    assume = bullets(doc, r"^The tables below were prepared on the basis of certain assumptions, including that:?$")
    A = "\n".join(assume)

    with reading("cutoff"):
        m = find(r"Actual Cutoff Date\s+The close of business on " + DATE, T)
        put("cutoff", to_date(m), "summary")
    with reading("closing"):
        m = find(r'the Closing Date \(the " ?Closing Date ?" ?\) is assumed to be ' + DATE, A)
        put("closing", to_date(m), "ABS table assumptions")
    with reading("first payment date"):
        m = find(r"The initial Payment Date will be " + DATE, T)
        d = find(r"payments on the Notes are made on the (\d+) ?(?:st|nd|rd|th) day of each month, whether or not that day is a Business Day", A)
        # The tables assume the nominal day ("whether or not that day is a Business Day").
        day = int(d.group(1))
        put("first_dist", f"{int(m.group(3)):04d}-{MONTHS[m.group(1).lower()]:02d}-{day:02d}", "summary month, ABS assumption day")
        put("pay_day", day, "ABS table assumptions")

    with reading("classes"):
        rates, days = {}, {}
        m = find(r"interest accrues on (the Class A-1 Notes at .*?)(?:;|$)", A)
        for mm in re.finditer(r"(?:the )?Class (" + CLS + r") Notes at ([\d.]+) ?%(?: based on an? (actual/360|30/360) day count)?", m.group(1), re.I):
            rates[cls_name(mm.group(1))] = float(mm.group(2))
            if mm.group(3):
                days[cls_name(mm.group(1))] = "Actual/360" if mm.group(3).lower() == "actual/360" else "30/360"
        bal = {}
        m = find(r"the Issuing Entity issues (Class A-1 Notes with an initial principal amount of .*?)(?:;|\.|$)(?: and)?\s*$", A, re.I | re.M)
        if m:
            for mm in re.finditer(r"Class (" + CLS + r") Notes with an initial principal amount of \$([\d,]+)", m.group(1)):
                bal[cls_name(mm.group(1))] = num(mm.group(2))
        src = "ABS table assumptions"
        if not bal:
            # 2017-A .. 2019-A state no class sizes among the assumptions: the cover's ("Class A-1 0.87000%
            # Asset-Backed Notes in the aggregate original principal amount of $83,000,000; ..."), the A-2
            # split from the assumptions ("the principal amount of the Class A-2 Notes is allocated to fixed
            # rate Class A-2a Notes in the amount of $187,460,000 and to floating rate Class A-2b Notes in
            # the amount of $100,940,000").
            for mm in re.finditer(r"Class (" + CLS + r") (?:[\d.]+% )?Asset-Backed Notes in the aggregate original principal "
                                  r"amount of \$([\d,]+)", T):
                bal.setdefault(cls_name(mm.group(1)), num(mm.group(2)))
            m = find(r"the principal amount of the Class A-2 Notes is allocated to (?:fixed rate )?Class A-2a Notes in the amount of "
                     r"\$([\d,]+) and to (?:floating rate )?Class A-2b Notes in the amount of \$([\d,]+)", A)
            if m:
                bal["A2A"], bal["A2B"] = num(m.group(1)), num(m.group(2))
            # Sequential order: A-1, A-2 (A-2a, A-2b), A-3, A-4, B.
            bal = dict(sorted(bal.items(), key=lambda kv: (kv[0][0], kv[0][1:2], kv[0][2:])))
            src = "cover (class sizes), ABS table assumptions"
        if not bal:
            raise ValueError("no assumed class sizes")
        # "Class A-2 Notes ... $413,970,000 (consisting of Class A-2a Notes ... and Class A-2b Notes ...)"
        if "A2A" in bal or "A2B" in bal:
            whole = bal.pop("A2")
            if abs(bal.get("A2A", 0) + bal.get("A2B", 0) - whole) > 1:
                raise ValueError("A-2 split does not add up to the A-2 notes")
        for c in [c for c in bal if bal[c] == 0]:
            bal.pop(c)
        classes = []
        for name in bal:
            if name not in rates:
                raise ValueError(f"no assumed rate for Class {name}")
            dc = days.get(name) or ("Actual/360" if name == "A1" else "30/360")
            c = {"name": name, "balance": bal[name], "rate": rates[name], "dayCount": dc}
            if name.startswith("A2") and len(name) == 3:
                c["principal_group"] = "A2"
            classes.append(c)
        # "pay principal to the Class A-2 Notes, pro rata between (among) [any] the Class A-2a Notes and ..." in
        # the assumptions; 2018-B states it only in the priority of principal ("to the Class A-2 Notes, pro
        # rata among the Class A-2a Notes and the Class A-2b Notes").
        if find(r"to the Class A-2 Notes, pro rata (?:between|among) (?:the |any )?Class A-2a Notes and (?:the |any )?Class A-2b "
                r"Notes", T) is None and any("principal_group" in c for c in classes):
            raise ValueError("A-2a/A-2b with no pro rata assumption")
        put("classes", classes, src)

    with reading("servicing fee"):
        m = find(r"the servicing fee is ([\d.]+)% per annum(?:, provided that, for the first Payment Date, the servicing fee will be based on (\d+) days)?", A)
        put("servicing_pct", float(m.group(1)), "ABS table assumptions")
        if m.group(2):
            put("first_period_servicing_days", int(m.group(2)), "ABS table assumptions")
        if not find(r"there is no administration fee", A):
            raise ValueError("the assumptions do not say there is no administration fee")
    with reading("other fees"):
        if not find(r"no amounts will be owed by the (?:Issuing Entity|trust) to the Asset Representations Reviewer", A):
            raise ValueError("the assumptions do not rule out Asset Representations Reviewer amounts")
        put("other_fees", 0, "ABS table assumptions: no administration fee, nothing owed to the ARR")

    with reading("reserve"):
        r = find(r"the Reserve Account is funded with an amount equal to \$([\d,.]+?)(?:;|$|\s)", A)
        sv = find(r"the aggregate Securitization Value as of the Actual Cutoff Date is \$([\d,.]+\d)", A)
        put("reserve_pct_cutoff", round(num(r.group(1)) / num(sv.group(1)) * 100, 8), "ABS table assumptions")
        req = find(r"at least \$([\d,.]+\d) will be deposited into the Reserve Account, which is approximately [\d.]+% of the initial aggregate "
                   r'Securitization Value as of the Actual Cutoff Date\. We refer to this amount as the " ?Required Reserve Account Balance', T)
        if not req or abs(num(req.group(1)) - num(r.group(1))) > 0.01:
            raise ValueError("the Required Reserve Account Balance is not the fixed closing deposit")

    with reading("targeted overcollateralization"):
        ms = set(re.findall(r"the aggregate Securitization Value as of the last day of the (?:related Collection Period|prior calendar "
                            r"month) less ([\d.]+)% of\s+the\s+aggregate\s+initial\s+Securitization\s+Value\s+as\s+of\s+the\s+"
                            r"Actual\s+Cutoff\s+Date", T, re.I))
        if len(ms) != 1:
            raise ValueError(f"regular principal target shares: {sorted(ms)}")
        put("oc_target_pct", float(ms.pop()), "Noteholders' Regular Principal Distributable Amount")
        put("oc_base", "initial", "Noteholders' Regular Principal Distributable Amount")

    with reading("clean up call"):
        m = find(r"on which the aggregate outstanding principal amount of the Notes is less than or equal to (\d+(?:\.\d+)?)% of the initial "
                 r"aggregate outstanding principal amount of the Notes", T)
        put("cleanup_pct", float(m.group(1)), "summary")
        put("cleanup_basis", "notes", "summary")

    with reading("assumed cash flows"):
        tabs = doc.tables_after(r"^ASSUMED CASH FLOWS$", within=6)
        rows = [r for _, b in tabs for r in b]
        if not rows:
            if find(r"all monthly payments are made according to the schedule", A) is not None:
                raise ValueError("no Assumed Cash Flows table")
            # 2021-A and earlier: the tables run the actual leases, whose cut-off data is the deal's first
            # asset-level filing (ABS-EE). `lease_tape` asks the loop to build `lease_schedule` from it
            # (lease_tape.py): each lease valued at "the greater of the Securitization Rate and the Lease
            # Rate", scaled to the printed aggregate Securitization Value.
            rates = {float(x) for x in re.findall(r'Securitization Rate\W{0,4}\s*(?:will equal|will be|is|equals|means)\s*([\d.]+)%', T)}
            if len(rates) != 1:
                raise ValueError(f"Securitization Rate: {sorted(rates)}")
            sv0 = find(r"the aggregate Securitization Value as of the Actual Cutoff Date is \$([\d,.]+\d)", A)
            st = find(r"each lease payment is made on the \w+ day of each calendar month starting ([A-Z][a-z]+) (\d{4})", A)
            m = find(r"as of the Actual Cutoff Date, (\d+) months have elapsed since the inception of each lease", A)
            counts = {num(c) for c, v in re.findall(r"\bTotal ; ([\d,]+) ; 100\.00%? ; \$?([\d,.]+)", T) if abs(num(v) - num(sv0.group(1))) < 0.01}
            put("lease_tape", {"securitization_rate": rates.pop(), "balance": num(sv0.group(1)),
                               "first_month": f"{int(st.group(2)):04d}-{MONTHS[st.group(1).lower()]:02d}",
                               "seasoning": int(m.group(1)), "count": int(counts.pop()) if len(counts) == 1 else None},
                "ABS table assumptions; Securitization Rate; the lease tables' totals")
        if rows:
            opening, sched = None, []
            for r in rows:
                if r[0] == "Cutoff Date":
                    opening = amount(r[1])
                    continue
                mm = re.fullmatch(r"([A-Za-z]+) (\d{4})", r[0])
                if mm and mm.group(1).lower() in MONTHS and len(r) == 4:
                    sched.append((month_index(int(mm.group(2)), MONTHS[mm.group(1).lower()]),
                                  amount(r[1]), amount(r[2]) + amount(r[3])))
            if not opening or len(sched) < 12:
                raise ValueError("no schedule")
            if any(b[0] != a[0] + 1 for a, b in zip(sched, sched[1:])):
                raise ValueError("schedule months are not consecutive")
            while sched and sched[-1][2] == 0 and sched[-1][1] == 0:
                sched.pop()
            sv0 = find(r"the aggregate Securitization Value as of the Actual Cutoff Date is \$([\d,.]+\d)", A)
            if abs(num(sv0.group(1)) - opening) > 0.01:
                raise ValueError("schedule opening value is not the assumed Securitization Value")
            # The first lease payment month ("each lease payment is made on the twentieth day of each calendar
            # month starting February 2026") opens the schedule; the first printed period carries the payments
            # due from it through the period's end.
            st = find(r"each lease payment is made on the \w+ day of each calendar month starting ([A-Z][a-z]+) (\d{4})", A)
            first = month_index(int(st.group(2)), MONTHS[st.group(1).lower()])
            gap = sched[0][0] - first + 1
            if gap < 1:
                raise ValueError("schedule starts before the first lease payment month")
            spd = f.get("first_period_servicing_days")
            if gap > 1 and spd != gap * 30:
                raise ValueError(f"first printed period spans {gap} months but the first servicing fee is on {spd} days")
            cash = [0.0] * (gap - 1) + [c for _, _, c in sched]
            implied, prev = [], opening
            for k, (_, v, c) in enumerate(sched):
                n = gap if k == 0 else 1
                if prev > 1e6 and v > 0:
                    implied.append((((v + c) / prev) ** (1.0 / n) - 1) * 1200)
                prev = v
            implied.sort()
            rate = implied[len(implied) // 2]
            spread = implied[int(len(implied) * 0.9)] - implied[int(len(implied) * 0.1)]
            m = find(r"as of the Actual Cutoff Date, (\d+) months have elapsed since the inception of each lease", A)
            y, mo = divmod(first, 12)
            if spread <= RATE_SPREAD:
                pv = present_value(cash, rate)
                if abs(pv - opening) / opening > PV_TOLERANCE:
                    raise ValueError(f"the schedule at {rate:.4f}% is {pv:,.2f}, not the opening {opening:,.2f}")
                put("lease_schedule", {"balance": opening, "rate": round(rate, 6), "first_month": f"{y:04d}-{mo + 1:02d}",
                                       "seasoning": int(m.group(1)), "cash": [round(c, 2) for c in cash]},
                    "Appendix B Assumed Cash Flows")
            else:
                # A leased vehicle is "returned and sold for an amount equal to the base residual value in the
                # month after the month in which the final base monthly payment is due", and its value does not
                # accrete in between, so in months of heavy maturities the printed values imply far less than the
                # Securitization Rate (2026-A: 1.08% .. 10.02%). The schedule's own yield (the rate at which the
                # printed cash is the opening value) is emitted with the refusal; its balance path is compared with
                # the printed values.
                lo, hi = 0.0, 30.0
                for _ in range(100):
                    mid = (lo + hi) / 2
                    lo, hi = (mid, hi) if present_value(cash, mid) > opening else (lo, mid)
                i, b, dev = lo / 1200.0, opening, 0.0
                svs = {gap - 1 + k: v for k, (_, v, _) in enumerate(sched)}
                for t, c in enumerate(cash):
                    b = b * (1 + i) - c
                    if t in svs:
                        dev = max(dev, abs(b - svs[t]))
                # `sv` = the printed Securitization Value after each month (FACTS.md): the builder runs that path
                # (builder-queue/lease-schedule-own-yield.md, BUILT), so `rate` (the own yield) is descriptive.
                # The first printed period spans `gap` months with no payment before its end ("starting February
                # 2026", first row "March 2026"): the months before it accrete the opening value at the period's
                # own monthly rate, so the period's value and cash are the printed ones.
                v1, c1 = sched[0][1], sched[0][2]
                g = ((v1 + c1) / opening) ** (1.0 / gap)
                sv = [opening * g ** (k + 1) for k in range(gap - 1)] + [v for _, v, _ in sched]
                put("lease_schedule", {"balance": opening, "rate": round(lo, 6), "first_month": f"{y:04d}-{mo + 1:02d}",
                                       "seasoning": int(m.group(1)), "cash": [round(c, 2) for c in cash],
                                       "sv": [round(v, 2) for v in sv]},
                    f"Appendix B Assumed Cash Flows (printed Securitization Value path; implied {implied[0]:.2f}-"
                    f"{implied[-1]:.2f}%, p10-p90 spread {spread:.2f}%: vehicles held a month to sale at an unaccreted base "
                    f"residual; own yield {lo:.4f}%, its balance path off the printed values by up to {dev:,.0f})")
    with reading("prepayment curve"):
        put("ppa_curve", read_curve(T), "Prepayment and Yield Considerations")

    # ABS tables: "Percentage of Class A-2a and Class A-2b Note Balance Outstanding to Optional Purchase"
    # captions, each over one table with a speed header and two WAL rows.
    with reading("ABS tables"):
        wal_call, wal_mat, speeds = {}, {}, None
        for i, (k, v) in enumerate(doc.blocks):
            if k != "p":
                continue
            cap = re.fullmatch(r"Percentage of (Class .+?) Note Balance Outstanding to Optional (?:Purchase|Call)", v)
            if not cap:
                continue
            names = [cls_name(x) for x in re.findall(r"(?:Class )?(" + CLS + r")(?= and|$)", cap.group(1))]
            if not names:
                raise ValueError(f"caption names no class: {v!r}")
            tab = next((b for kk, b in doc.blocks[i + 1:i + 4] if kk == "t"), None)
            if tab is None:
                raise ValueError(f"no table under {v!r}")
            for r in tab:
                if r[0] == "Payment Date" and all(re.fullmatch(r"[\d.]+%", x) for x in r[1:]):
                    sp = [float(x.rstrip("%")) for x in r[1:]]
                    if speeds is None:
                        speeds = sp
                    elif sp != speeds:
                        raise ValueError("tables printed at different speeds")
                for key, out in (("Optional (?:Purchase|Call)", wal_call), ("Maturity", wal_mat)):
                    if re.match(r"Weighted Average Life to " + key, r[0]):
                        vals = [float(x) for x in r[1:]]
                        if speeds is None or len(vals) != len(speeds):
                            raise ValueError(f"WAL row of {len(vals)} under {v!r}")
                        for c in names:
                            out[c] = vals
        have = {c["name"] for c in f.get("classes", [])}
        if have and set(wal_call) != have:
            raise ValueError(f"WAL tables for {sorted(wal_call)}, classes {sorted(have)}")
        put("abs", speeds, "ABS tables (percent of the prepayment assumption)")
        put("wal_call", wal_call, "ABS tables")
        put("wal_maturity", wal_mat, "ABS tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
