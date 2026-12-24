#!/usr/bin/env python3
"""Facts for a BMW Vehicle Lease Trust (BMWLT) from its 424B prospectus. Deterministic, no model.

A lease pool is its aggregate securitization value: Appendix B ("Assumed Cashflows") prints, month
by month, the beginning aggregate securitization value and the monthly payments and ALG residual
values the specified leases pay, all discounted at the securitization rate. The WAL tables run that
schedule at percentages of BMW's prepayment assumption (ABS by month of lease life). The facts are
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
#: The widest spread (annual percent) between the rates the printed values imply month by month.
RATE_SPREAD = 0.05

MONTH_RX = r"(January|February|March|April|May|June|July|August|September|October|November|December)"


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


def present_value(cash: list[float], annual_pct: float) -> float:
    i = annual_pct / 1200.0
    return sum(c / (1 + i) ** t for t, c in enumerate(cash, 1))


def amount(cell: str) -> float:
    c = cell.replace("$", "").replace(" ", "").strip()
    return 0.0 if c in ("-", "") else num(c)


def read_curve(text: str) -> list[float]:
    """BMW's 100% Prepayment Assumption as ABS % by month of lease life, month 1 first:
    "(1) 0.04% ABS in month one, increasing by 0.03% (precisely 0.46%/15) ABS in each subsequent
    month until reaching 0.50% ABS in the 16 th month of the life of the lease; (2) 0.50% ABS in
    month 16, increasing by ... until reaching 0.70% ABS in the 31 st month ...; (4) 1.10% ABS in
    months 36 and 37, decreasing to 0.75% in months 38 and 39; and (5) 0.50% ABS in month 40 and
    remain at that level until the Initial Lease Balance of the lease has been paid in full."
    Each ramp is linear at its precise step (a/n). Raises ValueError on wording it does not read."""
    m = find(r"the Initial Lease Balance of a (?:lease|contract) will prepay as follows:(.*?remain at that level until the "
             r"Initial Lease Balance of the lease(?: contract)? has been paid in full)", text)
    if not m:
        raise ValueError("no prepayment assumption")
    s = re.sub(r"(\d+)\s+(st|nd|rd|th)\b", r"\1\2", m.group(1))
    # items as table rows "(1) ; 0.04% ..." (2016 on) or paragraphs "(1) 0.04% ..." (2012-2015)
    items = re.split(r"(?:^|\s|\|)\(\d\)\s*;?\s*", s)[1:]
    if not items:
        raise ValueError("prepayment assumption items not found")
    curve: dict[int, float] = {}
    word = {"one": 1}
    for it in items:
        it = it.strip()
        ramp = re.match(r"([\d.]+)% ABS in month (\w+), (increasing|decreasing) by [\d.]+% \(precisely ([\d.]+)%/(\d+)\) ABS "
                        r"in each subsequent month until reaching ([\d.]+)% ABS in the (\d+)(?:st|nd|rd|th) month of the life "
                        r"of the lease;?\s*(?:and)?\s*\|?\s*$", it)
        pair = re.match(r"([\d.]+)% ABS in months (\d+) and (\d+), (?:increasing|decreasing) to ([\d.]+)% in months (\d+) and "
                        r"(\d+);?\s*(?:and)?\s*\|?\s*$", it)
        hold = re.match(r"([\d.]+)% ABS in month (\d+) and remain at that level until the Initial Lease Balance", it)
        if ramp:
            a = int(word.get(ramp.group(2), ramp.group(2)) if not ramp.group(2).isdigit() else ramp.group(2))
            y0, tot, n, y1, b = float(ramp.group(1)), float(ramp.group(4)), int(ramp.group(5)), float(ramp.group(6)), int(ramp.group(7))
            sign = 1 if ramp.group(3) == "increasing" else -1
            if b - a != n or abs(y0 + sign * tot - y1) > 1e-9:
                raise ValueError(f"ramp {it[:80]!r} does not add up")
            if a in curve and abs(curve[a] - y0) > 1e-9:
                raise ValueError(f"month {a} stated twice differently")
            for k in range(a, b + 1):
                curve[k] = y0 + sign * tot * (k - a) / n
            curve[b] = y1
        elif pair:
            y0, a1, a2, y1, b1, b2 = (float(pair.group(1)), int(pair.group(2)), int(pair.group(3)),
                                      float(pair.group(4)), int(pair.group(5)), int(pair.group(6)))
            if not (a2 == a1 + 1 and b1 == a2 + 1 and b2 == b1 + 1):
                raise ValueError(f"months {a1},{a2},{b1},{b2} are not consecutive")
            if a1 in curve and abs(curve[a1] - y0) > 1e-9:
                raise ValueError(f"month {a1} stated twice differently")
            curve.update({a1: y0, a2: y0, b1: y1, b2: y1})
        elif hold:
            curve[int(hold.group(2))] = float(hold.group(1))
        else:
            raise ValueError(f"unread prepayment wording: {it[:120]!r}")
    last = max(curve)
    if sorted(curve) != list(range(1, last + 1)):
        raise ValueError("prepayment curve has gaps")
    return [round(curve[k], 8) for k in range(1, last + 1)]


def parse(html: str) -> dict:
    doc = Doc(html)
    # A page number on its own line breaks sentences ("as of the first / 92 / day of the related"): drop it.
    T = re.sub(r"\n(?:S-|Ap-B-)?\d{1,3}\n", " ", doc.text)
    T = re.sub(r" +", " ", T).replace("‑", "-")  # non-breaking hyphen: "Class A‑2 Notes"
    T = re.sub(r"(\d) %", r"\1%", T)  # "18.95 % of the aggregate securitization value" (2015-2)
    f, put, reading = facts_reader()
    put("collateral_tags", ["auto-lease"], "family")

    with reading("name"):
        m = find(r"BMW Vehicle Lease Trust (\d{4})-(\d)", T)
        put("name", f"BMW Vehicle Lease Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"BMWLT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        m = find(r"Cutoff Date ; The cutoff date for .{0,400}? is the close of business on " + DATE, T)
        put("cutoff", to_date(m), "summary: Cutoff Date")
    with reading("closing"):
        m = find(r"the Closing Date is " + DATE, T)
        put("closing", to_date(m), "WAL assumptions")
    with reading("first payment date"):
        m = find(r"The first payment date (?:is expected to|will) be " + DATE, T)
        put("first_dist", to_date(m), "summary: Payment Dates")
        m = find(r"distributions of principal of and interest on the Notes are made on the (\d+)\s*(?:st|nd|rd|th) (?:day )?of each month", T)
        put("pay_day", int(m.group(1)), "WAL assumptions")

    # Classes: the cover's amounts; the rates, day counts and A-2 split the WAL tables assume.
    with reading("classes"):
        cover, floats = {}, {}
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                mm = re.fullmatch(r"Class (A-\d[a-z]?|[B-Z])(?: Notes)?", r[0]) if r else None
                if mm and len(r) >= 3 and re.fullmatch(r"\$?\s*[\d,]{7,}", r[1]):
                    cover.setdefault(cls_name(mm.group(1)), amount(r[1]))
                    # 2015-1 cover: "Class A-2b Notes ; $200,000,000 ; LIBOR plus 0.32% ; Actual/360"; the WAL
                    # assumptions state no LIBOR level. Emit index + spread, no rate (FACTS.md classes[].rate_index).
                    fm = re.fullmatch(r"LIBOR plus ([\d.]+)\s*%", r[2])
                    if fm and len(r) >= 4 and r[3] in ("Actual/360", "30/360"):
                        floats[cls_name(mm.group(1))] = (float(fm.group(1)), r[3])
            if cover:
                break
        if floats and not find(r"floating rate equal to one-month LIBOR plus the applicable spread", T):
            raise ValueError("floating class on the cover but the index is not stated as one-month LIBOR")
        if not cover:
            raise ValueError("no cover table")
        m = find(r"the interest (?:rate )?on (the Class A-1 Notes is .*?);", T)
        if not m:
            raise ValueError("no assumed-rate sentence")
        rates, dcs = {}, {}
        for mm in re.finditer(r"(?:the )?Class (A-\d[a-z]?|[B-Z]) Notes is ([\d.]+)\s*% based on an? (actual/360|30/360) day count",
                              m.group(1), re.I):
            c = cls_name(mm.group(1))
            rates[c] = float(mm.group(2))
            dcs[c] = "Actual/360" if mm.group(3).lower() == "actual/360" else "30/360"
        bal = dict(cover)
        sz = find(r"except that the initial principal amount of the Class A-2a Notes is assumed to be \$([\d,]+) and of the "
                  r"Class A-2b Notes is assumed to be \$([\d,]+)", T)
        if sz:
            a, b = num(sz.group(1)), num(sz.group(2))
            if abs(a + b - cover.get("A2A", 0) - cover.get("A2B", 0)) > 1:
                raise ValueError("assumed A-2 split does not add up to the cover's A-2 notes")
            bal["A2A"], bal["A2B"] = a, b
        classes = []
        for name, b in bal.items():
            if b == 0:
                continue
            if name in rates:
                c = {"name": name, "balance": b, "rate": rates[name], "dayCount": dcs[name]}
            elif name in floats:
                c = {"name": name, "balance": b, "rate_index": "Libor1M", "spread": floats[name][0],
                     "dayCount": floats[name][1]}
            else:
                raise ValueError(f"no assumed rate for Class {name}")
            if re.fullmatch(r"A2[AB]", name):
                c["principal_group"] = "A2"
            classes.append(c)
        put("classes", classes, "cover + WAL assumptions")

    with reading("servicing fee"):
        m = find(r"the Servicing Fee is ([\d.]+)% per annum of the outstanding Aggregate Securitization Value as of the first day "
                 r"of the (?:related )?Collection Period", T)
        put("servicing_pct", float(m.group(1)), "WAL assumptions")
        # "in the case of the first Payment Date, the Servicing Fee will be an amount equal to the sum of (a) the product
        # of 1/12 and 1.00% of the Aggregate Securitization Value as of the Cutoff Date and (b) the product of 1/12 and
        # 1.00% of the Aggregate Securitization Value as of the close of business on <month end>": two months' fees.
        # 2012-2015: "(a) 1.00% per annum of the Aggregate Securitization Value as of the Cutoff Date and (b) 1.00% per
        # annum of the outstanding Aggregate Securitization Value as of April 1, 2014".
        part = r"(?:the product of 1/12 and [\d.]+%|[\d.]+% per annum) of the (?:outstanding )?Aggregate Securitization Value"
        m2 = find(r"in the case of the first Payment Date, the Servicing Fee will be an amount equal to the sum of \(a\) " + part
                  + r" as of the Cutoff Date and \(b\) " + part + r" as of (?:the close of business on )?" + DATE + r"\s*;", T)
        if m2:
            put("first_period_servicing_days", 60, "WAL assumptions: first Payment Date's fee is two months' (a) + (b)")

    with reading("other fees"):
        m = find(r"the aggregate amount of fees, (?:costs, )?expenses and indemnification amounts payable to the Indenture Trustee, "
                 r"Owner Trustee and the Asset Representations Reviewer on each Payment Date is equal to \$([\d,.]+), "
                 r"commencing in " + MONTH_RX + r" (\d{4})", T)
        if not m:
            # 2012-2015: no fee bullet; the waterfall pays "to the Indenture Trustee and the Owner Trustee, any accrued and
            # unpaid fees, expenses and indemnities, in each case to the extent the fees, expenses and indemnities have not
            # been previously paid by the Servicer, in its capacity as Administrator".
            ok = find(r"to the Indenture Trustee and the Owner Trustee, any accrued and unpaid (?:trustee )?fees, expenses and indemnities, in "
                      r"each case to the extent (?:such |the )?fees, expenses and indemnities have not been previously paid by the "
                      r"Servicer, in its capacity as Administrator", T)
            if not ok or find(r"Asset Representations Reviewer", T):
                raise ValueError("no trust fee assumption and trustees not paid by the administrator")
            put("other_fees", 0, "trustee fees paid by the Servicer as Administrator")
        else:
            fee = num(m.group(1))
            start = (int(m.group(3)), MONTHS[m.group(2).lower()])
            fd = f.get("first_dist")
            if not fd:
                raise ValueError("first payment date unread")
            fy, fm = int(fd[:4]), int(fd[5:7])
            lag = (start[0] - fy) * 12 + start[1] - fm
            put("other_fees", fee, "WAL assumptions")
            if lag == 1:
                put("other_fees_first", 0, "WAL assumptions: fees commence on the second Payment Date")
            elif lag != 0:
                raise ValueError(f"trust fees commence {lag} months after the first payment date")

    with reading("reserve"):
        m = find(r"The Reserve Fund initially will be funded by the Depositor with a deposit of an amount equal to (?:at least )?"
                 r"([\d.]+)% of the Aggregate Securitization Value of the Specified Leases as of the Cutoff Date", T)
        put("reserve_pct_cutoff", float(m.group(1)), "Credit Enhancement: Reserve Fund (Initial Deposit)")
        if not find(r"the Reserve Fund is funded with an amount equal to the Initial Deposit", T):
            raise ValueError("reserve fund requirement other than the Initial Deposit")

    with reading("targeted overcollateralization"):
        m = find(r'overcollateralization target amount " (?:with respect to each payment date )?is equal to ([\d.]+)% of the '
                 r"aggregate securitization value of the specified leases as of the cutoff date", T)
        if m:
            put("oc_target_pct", float(m.group(1)), "summary: Priority of Payments")
        else:
            m = find(r'overcollateralization target amount " is equal to \(i\) (?:with respect to|for) any payment date on or prior '
                     r"to the date on which the outstanding principal amount of the Class (A-\d) Notes is paid in full, ([\d.]+)% "
                     r"of the aggregate securitization value of the specified leases as of the cutoff date,? and \(ii\) (?:with "
                     r"respect to|for) any payment date after the date on which the outstanding principal amount of the Class "
                     r"(A-\d) Notes is paid in full, ([\d.]+)% of the aggregate securitization value of the specified leases as "
                     r"of the cutoff date", T)
            if m.group(1) != m.group(3):
                raise ValueError("step-down names two classes")
            put("oc_target_pct", float(m.group(2)), "summary: Priority of Payments (on or before the class pays)")
            put("oc_after_paid", {"class": cls_name(m.group(1)), "pct": float(m.group(4))},
                "summary: Priority of Payments (after the class pays)")
        put("oc_base", "initial", "of the cutoff securitization value")

    with reading("clean up call"):
        m = find(r"the (?:aggregate outstanding )?note balance is less than or equal to (\d+)% of the initial aggregate principal "
                 r"(?:amount|balance) of the notes", T)
        if m:
            put("cleanup_pct", float(m.group(1)), "summary: Optional Purchase")
            put("cleanup_basis", "notes", "summary: Optional Purchase")
        else:
            m = find(r"the aggregate securitization value of the specified leases (?:and related specified vehicles )?is less than "
                     r"or equal to (\d+)% of the aggregate securitization value of the specified leases as of the cutoff date", T)
            put("cleanup_pct", float(m.group(1)), "summary: Optional Purchase")

    with reading("assumed cashflows"):
        # "Period ; Beginning Aggregate Securitization Value ($) ; [Beginning Discounted ... ; ...] Monthly Payment ($) ;
        # [ALG] Residual Value ($)": columns by header; the table may continue over pages.
        rows, cols = [], None
        for k, v in doc.blocks:
            if k != "t":
                continue
            for r in v:
                if r[0] == "Period" and len(r) >= 4 and r[1].startswith("Beginning Aggregate Securitization Value"):
                    pay = [i for i, x in enumerate(r) if re.fullmatch(r"Monthly Payments? \(\$\)", x)]
                    res = [i for i, x in enumerate(r) if re.fullmatch(r"(?:ALG )?Residual Values? \(\$\)", x)]
                    if len(pay) != 1 or len(res) != 1:
                        raise ValueError(f"schedule header {r!r}")
                    new = (1, pay[0], res[0], len(r))
                    if cols and cols != new:
                        raise ValueError("schedule header changes between pages")
                    cols = new
                    continue
                if cols and re.fullmatch(MONTH_RX + r" \d{4}", r[0]):
                    if len(r) != cols[3]:
                        raise ValueError(f"schedule row {r!r}")
                    rows.append(r)
        if len(rows) < 12:
            raise ValueError("no Appendix B schedule")
        idx = [int(r[0].split()[1]) * 12 + MONTHS[r[0].split()[0].lower()] for r in rows]
        if idx != list(range(idx[0], idx[0] + len(idx))):
            raise ValueError("schedule months are not consecutive")
        mon, yr = rows[0][0].split()
        first_month = f"{int(yr):04d}-{MONTHS[mon.lower()]:02d}"
        begin = [amount(r[cols[0]]) for r in rows]
        cash = [amount(r[cols[1]]) + amount(r[cols[2]]) for r in rows]
        while cash and cash[-1] == 0 and begin[-1] == 0:
            cash.pop(), begin.pop()
        opening = begin[0]
        implied = []
        for t in range(len(cash) - 1):
            if begin[t] > 1e6:
                implied.append(((begin[t + 1] + cash[t]) / begin[t] - 1) * 1200)
        implied.sort()
        rate = implied[len(implied) // 2]
        spread = implied[int(len(implied) * 0.9)] - implied[int(len(implied) * 0.1)]
        if spread > RATE_SPREAD:
            raise ValueError(f"the printed values follow no one rate ({implied[0]:.3f}-{implied[-1]:.3f}%)")
        pv = present_value(cash, rate)
        if abs(pv - opening) / opening > PV_TOLERANCE:
            raise ValueError(f"the schedule at {rate:.4f}% is {pv:,.2f}, not the opening {opening:,.2f}")
        m = find(r"aggregate securitization value of the specified leases, discounted using the securitization rate, was "
                 r"\$([\d,.]+)", T)
        if m and abs(num(m.group(1)) - opening) > 1:
            raise ValueError(f"Appendix B opens at {opening:,.2f}, the summary states {m.group(1)}")
        s = find(r"Seasoning(?: \(months\))? ; (\d+) ", T)
        put("lease_schedule", {"balance": opening, "rate": round(rate, 6), "first_month": first_month,
                               "seasoning": int(s.group(1)), "cash": [round(c, 2) for c in cash]},
            "Appendix B Assumed Cashflows; seasoning from the composition table (weighted average)")

    with reading("prepayment curve"):
        try:
            put("ppa_curve", read_curve(T), "WAL assumptions: Prepayment Assumption")
        except ValueError as e:
            # Without the curve the builder would run flat ABS: never build on that.
            put("_refuse", f"prepayment assumption unread ({e})", "WAL assumptions")
            raise

    # WAL tables: caption paragraph "Percentage of Class A-2a and Class A-2b Note Balances Outstanding (1)",
    # a "Payment Date ; 0% ; 50% ; ..." header, WAL rows to maturity and to call.
    with reading("WAL tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, []
        for k, v in doc.blocks:
            if k == "p":
                mm = re.match(r"Percentage of (?:Aggregate )?(Class .*?) Note Balances? Outstanding", v)
                if mm:
                    cur = [cls_name(x) for x in re.findall(r"Class (A-\d[a-z]?|[B-Z])\b", mm.group(1))]
                continue
            prev = None
            for r in v:
                # "Payment Date ; 0% ; 50% ; ..." or, under "Payment Date ; Prepayment Assumption", "0% ; 50% ; ..."
                # (2013: "0 ; 50 ; 75 ; ...", the "%" cells dropped)
                hdr = r[1:] if r[0] == "Payment Date" else r
                pct = r"[\d.]+%" if prev != ["Payment Date", "Prepayment Assumption"] else r"[\d.]+%?"
                prev = r
                if len(hdr) > 2 and all(re.fullmatch(pct, x) for x in hdr):
                    sp = [float(x.rstrip("%")) for x in hdr]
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
                            out[c] = vals
        if not wal_call:
            raise ValueError("no WAL tables")
        # "Percentage of Aggregate Class A-2 Note Balance Outstanding" covers the pro rata A-2a and A-2b.
        names = [c["name"] for c in f.get("classes", [])]
        for out in (wal_call, wal_mat):
            for c in list(out):
                if c not in names:
                    subs = [n for n in names if re.fullmatch(c + r"[A-Z]", n)]
                    if subs:
                        for n in subs:
                            out[n] = out[c]
                        del out[c]
        put("abs", speeds, "WAL tables (percent of the Prepayment Assumption)")
        put("wal_call", wal_call, "WAL tables")
        put("wal_maturity", wal_mat, "WAL tables")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
