#!/usr/bin/env python3
"""Facts for a Mercedes-Benz Auto Lease Trust (MBALT) from its 424B prospectus. Deterministic, no model.

The trust holds an exchange note backed by a reference pool of leases whose securitization value
is the leases' remaining base monthly payments and residual values discounted at the
securitization rate. The prospectus prints that schedule ("Assumed Cashflows": ending aggregate
securitization value, base monthly payment, residual value, one row a month) and WAL tables at
percentages of a base prepayment assumption of ABS rates by month of lease life. The facts are
those the shared builder (`auto.py`, lease branch) takes: see FACTS.md.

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

CLS = r"A-\d(?:-?[AB])?"


def clean(s: str) -> str:
    """Non-breaking hyphens in "Class A‑1", "0.78 %" and "2.49547 %"."""
    s = s.replace("‑", "-").replace("‐", "-")
    s = re.sub(r"(\d) +%", r"\1%", s)
    return s


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def read_curve(text: str) -> list[float]:
    """The base prepayment assumption as ABS rates by month of lease life, month 1 first, from
    Mercedes' three clauses (every deal 2012-2026):
    "(1) 0.20% ABS in month one, increasing by 0.01% (precisely 0.16%/16) ABS in each subsequent
    month until reaching 0.36% ABS in the 17th month of the life of the lease;
    (2) 0.51% ABS in month 18, increasing by 0.15% (precisely 0.90%/6) ABS in each subsequent month
    until reaching 1.41% ABS in the 24th month of the life of the lease; and
    (3) 1.15% ABS in months 25 through 37, decreasing to 0.50% in month 38, and remaining at that
    level until the original lease balance of the lease contract has been paid in full."
    Raises ValueError on a wording it does not read whole."""
    m = find(r"will prepay at 100% of the following curve:(.*?has been paid in full)", text)
    if not m:
        raise ValueError("no base prepayment assumption curve")
    s = m.group(1)
    curve: dict[int, float] = {}
    ramp = re.compile(r"([\d.]+)% ABS in month (one|\d+), increasing by [\d.]+% \(precisely ([\d.]+)%/(\d+)\) ABS in each "
                      r"subsequent month until reaching ([\d.]+)% ABS in the (\d+) ?(?:st|nd|rd|th) month")
    for mm in ramp.finditer(s):
        a = 1 if mm.group(2) == "one" else int(mm.group(2))
        v0, tot, n, y, b = float(mm.group(1)), float(mm.group(3)), int(mm.group(4)), float(mm.group(5)), int(mm.group(6))
        if b - a != n:
            raise ValueError(f"ramp from month {a} to {b} is not {n} steps")
        for k in range(a, b + 1):
            curve[k] = v0 + tot * (k - a) / n
        if abs(curve[b] - y) > 1e-9:
            raise ValueError(f"ramp reaches {curve[b]} not {y}")
    tail = re.search(r"([\d.]+)% ABS in months (\d+) through (\d+), decreasing to ([\d.]+)% in month (\d+), and "
                     r"remain(?:ing)? at that level until", s)
    if not tail:
        raise ValueError("no flat / final segment of the curve")
    v, a, b, y, c = float(tail.group(1)), int(tail.group(2)), int(tail.group(3)), float(tail.group(4)), int(tail.group(5))
    if c != b + 1:
        raise ValueError(f"final level at month {c} after month {b}")
    for k in range(a, b + 1):
        curve[k] = v
    curve[c] = y
    last = max(curve)
    if sorted(curve) != list(range(1, last + 1)):
        raise ValueError("curve has gaps")
    return [round(curve[k], 6) for k in range(1, last + 1)]


def amount(cell: str) -> float:
    c = cell.replace("$", "").replace(" ", "").strip()
    return 0.0 if re.fullmatch(r"-*", c) else num(c)


def parse(html: str) -> dict:
    doc = Doc(html)
    blocks = [(k, clean(v) if k == "p" else [[clean(x) for x in r] for r in v]) for k, v in doc.blocks]
    T = clean(doc.text)
    # A page's running number ("S-45", "93") or "Table of Contents" can fall inside a sentence.
    T = re.sub(r"\n(?:[A-Z]{1,2}-\d+|\d{1,3}|Table of Contents)(?=\n)", " ", T)
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"Mercedes-Benz Auto Lease Trust (\d{4})-([A-Z])", T)
        put("name", f"Mercedes-Benz Auto Lease Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"MBALT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        m = find(r'"\s*Cutoff Date\s*" means the close of business on ' + DATE, T)
        put("cutoff", to_date(m), "glossary")
    with reading("closing"):
        m = find(r"the Closing Date is " + DATE, T)
        put("closing", to_date(m), "ABS table assumptions")
    with reading("first payment date"):
        # The tables pay "on the 15th of each month, whether or not the day is a Business Day,
        # commencing on November 15, 2026" (the summary's first date is the business day).
        m = find(r"distributions of principal of and interest on the Notes are made on the (\d+)(?:st|nd|rd|th) of each month", T)
        day = int(m.group(1))
        put("pay_day", day, "ABS table assumptions")
        mm = find(r"whether or not the day is a Business Day, commencing on " + DATE, T)
        if not mm:
            mm = find(r'"\s*Payment Date\s*" means the \d+(?:st|nd|rd|th) day of each month[^.]*?beginning ' + DATE, T)
        if not mm:
            raise ValueError("no first payment date")
        put("first_dist", f"{int(mm.group(3)):04d}-{MONTHS[mm.group(1).lower()]:02d}-{day:02d}", "ABS table assumptions")

    # Classes: the cover's principal amounts, the rates (and an A-2 split) the ABS tables assume.
    with reading("classes"):
        cover: dict[str, float] = {}
        for k, v in blocks:
            if k == "p" and re.search(r"underwriters are offering|Price to Public", v):
                break
            stop = False
            # The cover as a table (2017-A on) or as lines ("$478,850,000 0.27000% Class A-1 Asset
            # Backed Notes", 2016-B and earlier).
            for r in (v if k == "t" else [[v]]):
                row = " ; ".join(r)
                if "Price to Public" in row:
                    stop = True
                    break
                names = re.findall(r"Class (" + CLS + r") (?:Asset Backed )?Notes", row)
                amts = [num(a) for a in re.findall(r"(?<![\d.,])(\d{1,3}(?:,\d{3}){2,})(?![\d,]*\.\d*%)", row)]
                if names and len(names) == len(amts):
                    for nme, a in zip(names, amts):
                        cover.setdefault(cls_name(nme), a)
            if stop:
                break
        if not cover:
            raise ValueError("no cover classes")
        bullet = find(r"the interest (?:rate )?on the Class A-1 Notes is (.*?);", T)
        if not bullet:
            raise ValueError("no assumed-rate bullet")
        btxt = "on the Class A-1 Notes is " + bullet.group(1)
        rates, days = {}, {}
        for mm in re.finditer(r"on the Class (" + CLS + r") Notes is ([\d.]+)%(?: based on an? (actual/360|30/360) day count)?", btxt, re.I):
            rates[cls_name(mm.group(1))] = float(mm.group(2))
            if mm.group(3):
                days[cls_name(mm.group(1))] = "Actual/360" if mm.group(3).lower().startswith("actual") else "30/360"
        bal = dict(cover)
        split = find(r"except for the Class A-2 Notes for which it is assumed that \$([\d,]+) initial principal amount of "
                     r"Class A-2A Notes and \$([\d,]+) initial principal amount of Class A-2B Notes", T)
        if split:
            a, b = num(split.group(1)), num(split.group(2))
            if abs(a + b - cover.get("A2A", 0) - cover.get("A2B", 0)) > 1:
                raise ValueError("assumed A-2 split does not add up to the A-2 notes")
            bal["A2A"], bal["A2B"] = a, b
        if set(rates) != set(bal):
            raise ValueError(f"cover classes {sorted(bal)} vs assumed rates {sorted(rates)}")
        classes = []
        for name in bal:
            c = {"name": name, "balance": bal[name], "rate": rates[name],
                 "dayCount": days.get(name, "Actual/360" if name == "A1" else "30/360")}
            if re.fullmatch(r"A2-?[AB]", name):
                c["principal_group"] = "A2"
            classes.append(c)
        put("classes", classes, "cover + ABS table assumptions")

    with reading("servicing fee"):
        m = find(r"the Servicing Fee is ([\d.]+)% per annum of the outstanding Aggregate Securitization Value", T)
        put("servicing_pct", float(m.group(1)), "ABS table assumptions")
        if find(r"the Servicing Fee is [\d.]+% per annum[^;]*?\(or 1/6, in the case of the first Payment Date\)", T):
            # The first Collection Period is two months (cutoff month-end to the month before the first
            # Payment Date): "multiplied by 1/12 (or 1/6, in the case of the first Payment Date)".
            put("first_period_servicing_days", 60, "ABS table assumptions")
    # "no expenses, fees or indemnified amounts are due or paid to the Indenture Trustee, the Owner
    # Trustee, ..." (older deals state no trust fee at all: an unstated fee is 0).
    put("other_fees", 0, "ABS table assumptions")

    with reading("reserve"):
        m = find(r'"\s*Reserve Fund Deposit\s*" means an amount equal (?:to )?(?:at least )?(?:\$([\d,.]+)\s*,?\s*(?:or,?|representing)\s*)?([\d.]+)% of the Cutoff Date Aggregate Securitization Value', T)
        pct = float(m.group(2))
        put("_reserve_dollars", num(m.group(1).rstrip(".,")) if m.group(1) else None, "glossary")
        put("reserve_pct_cutoff", pct, "glossary")
    with reading("target overcollateralization"):
        m = find(r'"\s*Target Overcollateralization Amount\s*" means, with respect to any Payment Date, ([\d.]+)% of the Cutoff Date Aggregate Securitization Value\.', T)
        if m:
            put("oc_target_pct", float(m.group(1)), "glossary")
            put("oc_base", "initial", "glossary")
        else:
            # 2017-A: "(i) prior to the Payment Date on which the Class A-2B Notes are paid in full,
            # 17.50% of the Cutoff Date Aggregate Securitization Value and (ii) after the Payment Date
            # on which the Class A-2B Notes are paid in full, 16.50% ...". The payoff date itself is in
            # neither clause; the builder keeps the first share through it (`oc_after_paid`).
            m = find(r'"\s*Target Overcollateralization Amount\s*" means, with respect to any Payment Date,? \(i\) prior to '
                     r"the Payment Date on which the Class (" + CLS + r") Notes are paid in full, ([\d.]+)% of the Cutoff "
                     r"Date Aggregate Securitization Value,?\s+and\s+\(ii\) (on and )?after the Payment Date on which the Class \1 Notes "
                     r"are paid in full, ([\d.]+)% of the Cutoff Date Aggregate Securitization Value\.", T)
            c = cls_name(m.group(1))
            names = [x["name"] for x in f.get("classes", [])]
            put("oc_target_pct", float(m.group(2)), "glossary")
            put("oc_base", "initial", "glossary")
            put("oc_after_paid", {"classes": [c] if c in names else [x for x in names if x.startswith(c)],
                                  "pct": float(m.group(4))}, "glossary")
            if m.group(3):
                # 2015-A, 2015-B, 2016-A: "(ii) on and after the Payment Date on which the Class A-2 Notes
                # are paid in full, 16.50%": the payoff date itself takes the lower share, so the
                # principal that pays the class off is figured on it. The builder's `oc_after_paid`
                # steps on the date after.
                put("_refuse", "OC target steps down ON the Payment Date the Class A-2 Notes are paid in full "
                    "(\"on and after\"); oc_after_paid steps the date after (builder-queue/oc-target-steps-at-class-payoff.md)",
                    "glossary")
    with reading("clean up call"):
        m = find(r'"\s*Optional Purchase\s*" means[^.]*?Note Balance of the Notes is (\d+)% or less of the Initial Note Balance', T)
        put("cleanup_pct", float(m.group(1)), "glossary")
        put("cleanup_basis", "notes", "glossary")

    with reading("assumed cashflows"):
        rows, on, basis = [], False, None
        for k, v in blocks:
            hm = re.match(r"Period ; (Ending|Beginning) Aggregate Securitization Value", " ; ".join(v[0])) if k == "t" and v else None
            if hm:
                if basis and hm.group(1) != basis:
                    raise ValueError("schedule tables headed both Ending and Beginning")
                basis = hm.group(1)
                on = True
                rows += v[1:]
            elif on and k == "t" and v and MONTHS.get(v[0][0].split(" ")[0].lower()):
                rows += v
            elif on and k == "p" and not re.fullmatch(r"(?:[A-Z]{1,2}(?:-[A-Z]{1,2})?-\d+|\d{1,3}|Table of Contents|PROfilePageNumberReset\S*)", v):
                break
        parsed = []
        for r in rows:
            mm = re.fullmatch(r"(\w+) (\d{4})", r[0])
            if not mm or not MONTHS.get(mm.group(1).lower()) or len(r) not in (2, 4):
                raise ValueError(f"unread schedule row {r}")
            ym = f"{int(mm.group(2)):04d}-{MONTHS[mm.group(1).lower()]:02d}"
            parsed.append((ym, amount(r[1]), *((amount(r[2]), amount(r[3])) if len(r) == 4 else (0.0, 0.0))))
        if len(parsed) < 13 or any(len(p) == 2 for p in parsed[1:]):
            raise ValueError("no schedule")
        opening, opening_month = parsed[0][1], parsed[0][0]
        if parsed[0][2] or parsed[0][3]:
            # "Beginning" values with the month's own cash beside them (2016-A: "February 2016 ;
            # 1,560,009,098.90 ; 27,706,326.85 ; 0.00", cutoff January 31, 2016): the value after a
            # month's cash is the next row's; after the last row's, nothing.
            if basis != "Beginning":
                raise ValueError("an Ending schedule opens with a payment")
            first_month = opening_month
            if parsed[-1][1] > 0.005 * opening:
                raise ValueError(f"schedule read to {parsed[-1][0]} still at {parsed[-1][1]:,.2f} (a continuation unread)")
            cash = [p + q for _, _, p, q in parsed]
            sv = [v for _, v, _, _ in parsed[1:]] + [0.0]
        else:
            # An opening row with no cash, then each month's cash and the value after it. "Ending"
            # tables (2018-B on): the opening row is the cutoff month. 2017-A and 2018-A head the same
            # layout "Beginning" and label the opening row the month after the cutoff ("December
            # 2017 ; 1,500,004,414.83 ; - ; -", cutoff November 30, 2017, "the lessees make their
            # remaining lease payments starting in December 2017"; each later value is the one after
            # the cash beside it): the first payments are in the opening row's month.
            first_month = opening_month if basis == "Beginning" else parsed[1][0]
            cash = [p + q for _, _, p, q in parsed[1:]]
            sv = [v for _, v, _, _ in parsed[1:]]
        opening_month_expected = "after" if basis == "Beginning" else "cutoff"
        if sv[-1] > 1:
            raise ValueError(f"schedule read to {len(cash)} months ends at {sv[-1]:,.2f}, not 0 (a continuation unread)")
        # The opening row is the cutoff month's ending value (cutoff August 31: "August 2026 ;
        # 1,520,009,984.18 ; 0.00 ; 0.00"), the payments start the month after. The sentence above
        # the table ("the lessees make their remaining lease payments starting in September 2026")
        # names the cutoff month itself in 2023-A ("starting in March 2023", cutoff March 31, first
        # payment row April): the table and the cutoff rule.
        cut = f.get("cutoff", "")
        cy, cm = int(cut[:4]), int(cut[5:7])
        after_cut = f"{cy + cm // 12:04d}-{cm % 12 + 1:02d}"
        if opening_month != (after_cut if opening_month_expected == "after" else cut[:7]) or first_month != after_cut:
            raise ValueError(f"{basis} schedule opens {opening_month}, the cutoff is {cut}")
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
        # Each lease is discounted at "the greater of (i) the Contract Rate ... and (ii) 7.65%": when
        # some contract rates are above the floor the pool's implied rate drifts (2019-B: 7.713% in
        # month 2 to 7.858% in month 42). The builder's one asset follows B(t) = B(t-1)(1 + r/12) -
        # cash(t); what matters is how far that balance strays from the printed securitization value.
        bal, path_dev = opening, 0.0
        for c, v in zip(cash, sv):
            bal = bal * (1 + rate / 1200) - c
            path_dev = max(path_dev, abs(bal - v) / opening)
        if spread > RATE_SPREAD and path_dev > PATH_TOLERANCE:
            raise ValueError(f"the printed values follow no one rate ({implied[0]:.3f}-{implied[-1]:.3f}%, "
                             f"median {rate:.3f}; the balance at it strays {path_dev:.4%} of the opening value; "
                             f"by month {by_month})")
        # Months since origination: the pool's weighted average original term less its weighted
        # average remaining term (both "Weighted by Cutoff Date Aggregate Securitization Value"), from
        # the deal's own composition table (the first; the static pool annex prints prior trusts').
        orig = rem = asv = None
        for k, v in blocks:
            if k == "t" and any(r and r[0].startswith("Weighted Average Original Term") for r in v):
                for r in v:
                    if r[0].startswith("Weighted Average Original Term"):
                        orig = float(re.search(r"[\d.]+", r[-1]).group())
                    elif r[0].startswith("Weighted Average Remaining Term"):
                        rem = float(re.search(r"[\d.]+", r[-1]).group())
                    elif (re.match(r"(?:Cutoff Date )?Aggregate Securitization Value", r[0]) and len(r) >= 2
                          and re.fullmatch(r"\$?\s*\d{1,3}(?:,\d{3})+\.\d{2}", r[-1])):
                        asv = amount(r[-1])
                break
        if orig is None or rem is None:
            raise ValueError("no weighted average original / remaining term")
        if asv is not None and abs(asv - opening) > 1:
            raise ValueError(f"composition table value {asv:,.2f} is not the schedule's {opening:,.2f}")
        put("lease_schedule", {"balance": opening, "rate": round(rate, 6), "first_month": first_month,
                               "seasoning": int(round(orig - rem)), "cash": [round(c, 2) for c in cash]},
            f"Assumed Cashflows (implied rates {implied[0]:.3f}-{implied[-1]:.3f}%, balance at {rate:.3f}% within "
            f"{path_dev:.4%} of the printed values); seasoning = WA original {orig} - WA remaining {rem} months")
        if f.get("_reserve_dollars"):
            put("reserve_pct_cutoff", f["_reserve_dollars"] / opening * 100, "glossary (dollars / cutoff value)")
    f.pop("_reserve_dollars", None)
    f["_found"].pop("_reserve_dollars", None)

    with reading("overcollateralization check"):
        # The notes are the cutoff value less the initial overcollateralization ("approximately 13.00%
        # of the Cutoff Date Aggregate Securitization Value, or $197,609,984.18").
        m = find(r"overcollateralization on the Closing Date will be approximately [\d.]+% of the Cutoff Date Aggregate "
                 r"Securitization Value,? or \$([\d,.]+\d)", T)
        if m and "classes" in f and "lease_schedule" in f:
            notes = sum(c["balance"] for c in f["classes"])
            if abs(f["lease_schedule"]["balance"] - num(m.group(1)) - notes) > 1:
                raise ValueError(f"notes {notes:,.0f} + OC {m.group(1)} is not the cutoff value")
    with reading("prepayment curve"):
        put("ppa_curve", read_curve(T), "ABS table assumptions")

    # ABS tables: "Class A-1 Notes ; Class A-2 Notes" captions, a speed header, WAL rows.
    with reading("ABS tables"):
        # The tables' speeds are percentages of the curve; without it the builder would read them
        # as flat ABS (50% ABS a month).
        if "ppa_curve" not in f:
            raise ValueError("the tables' speeds are percentages of the base prepayment assumption, which is unread")
        names = [c["name"] for c in f.get("classes", [])]
        wal_call, wal_mat, speeds, cur = {}, {}, None, []
        for k, v in blocks:
            if k != "t":
                continue
            for r in v:
                if r and all(re.fullmatch(r"Class (" + CLS + r") Notes(?: and Class (" + CLS + r") Notes)?", x) for x in r):
                    cur = []
                    for x in r:
                        g = [cls_name(y) for y in re.findall(CLS, x)]
                        if len(g) == 1 and g[0] not in names:
                            g = [n for n in names if n.startswith(g[0])]
                        cur.append(g)
                    continue
                if cur and r[0] == "Payment Date" and len(r) > 2 and all(re.fullmatch(r"[\d.]+%?", x) for x in r[1:]):
                    sp = [float(x.rstrip("%")) for x in r[1:]]
                    n = len(sp) // len(cur)
                    if sp != sp[:n] * len(cur):
                        raise ValueError("side-by-side tables at different speeds")
                    if speeds is None:
                        speeds = sp[:n]
                    elif sp[:n] != speeds:
                        raise ValueError("tables printed at different speeds")
                    continue
                if cur and speeds and r[0].startswith("Weighted Average Life"):
                    key = "Call" if re.search(r"to Call", r[0]) else "Maturity" if re.search(r"to Maturity", r[0]) else None
                    if key is None:
                        raise ValueError(f"WAL row {r[0]!r}")
                    out = wal_call if key == "Call" else wal_mat
                    vals = [float(x.rstrip("%")) for x in r[1:]]
                    n = len(speeds)
                    if len(vals) != n * len(cur):
                        raise ValueError(f"WAL row of {len(vals)} for {cur}")
                    for gi, g in enumerate(cur):
                        for c in g:
                            out[c] = vals[gi * n:(gi + 1) * n]
        missing = [n for n in names if n not in wal_call]
        if missing:
            raise ValueError(f"no WAL to call for {missing}")
        put("abs", speeds, "ABS tables (percent of the base prepayment assumption)")
        put("wal_call", wal_call, "ABS tables")
        put("wal_maturity", wal_mat, "ABS tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
