#!/usr/bin/env python3
"""Read a CarMax auto loan trust's facts off its 424(b) prospectus (EDGAR HTML). Deterministic: no model.

Written to the CarMax template (CarMax Select Receivables Trust, CarMax Auto Owner Trust): the
"Maturity and Prepayment Considerations" bullet list of ABS Table assumptions, the hypothetical
pool table (Pool / Aggregate Principal Balance / Weighted Average Contract Rate / Original Term /
Remaining Term), and "Percent of Initial Note Principal Amount at Various ABS Percentages" tables
that print two classes side by side, each ending in "Weighted Average Life (In Years) to Call" and
"... to Maturity" rows.

    python auto_parse_carmax.py <424b.htm> > facts.json

A fact the document does not state is left out, and build_deals.py refuses the deal naming it.

Shelf convention (not a printed fact, so recorded as such in `_found`): CarMax runs its ABS Tables
with ABS measured from each hypothetical pool's origination (`abs_from_origination: true`), i.e. a
pool in its n-th month of life prepays ABS / (1 - ABS * (n - 1)), and in full once that reaches
100%. CarMax Select 2024-A ties 56/56 that way and 45/56 with ABS run from the cutoff date.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, find, num, to_date

ORDINAL = {w: i for i, w in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth "
    "fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth twentieth twenty-first "
    "twenty-second twenty-third twenty-fourth twenty-fifth".split(), 1)}

# "A-1", "A-2a", "A- 2b" (a line break in the source), "B"
CLS = r"([A-Z](?:-\s?\d+[a-z]?)?)"


def cls_name(s: str) -> str:
    """'A-2b' -> 'A2B', 'A- 1' -> 'A1', 'B' -> 'B'."""
    return re.sub(r"[\s-]", "", s).upper()


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f: dict = {"_found": {}, "collateral_tags": ["auto-loan"]}

    def put(k, v, how):
        f[k] = v
        f["_found"][k] = how

    m = find(r"CarMax Select Receivables Trust (\d{4})-([A-Z])\b", T)
    if m:
        put("name", f"CarMax Select Receivables Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"CARMS-{m.group(1)}-{m.group(2)}", "cover")
    else:
        m = find(r"CarMax Auto Owner Trust (\d{4})-(\d+)\b", T)
        if m:
            put("name", f"CarMax Auto Owner Trust {m.group(1)}-{m.group(2)}", "cover")
            put("deal_id", f"CARMX-{m.group(1)}-{m.group(2)}", "cover")
    if m:
        put("shelf", "carmax", "cover")

    # The ABS Table assumptions: from the section heading to the first decrement table caption.
    # Headings are lines of their own: the table of contents and cross-references name them inside
    # other text, and the assumptions name the tables' caption before the first table.
    m = re.search(r"^Hypothetical Decrement Tables[^\n]*$", T, re.M) \
        or re.search(r"^Maturity and Prepayment Considerations$", T, re.M | re.I)
    i = m.start() if m else -1
    m = re.compile(r"^Percent of Initial Note Principal Amount[^\n]*$", re.M).search(T, i if i >= 0 else 0)
    j = m.start() if m else -1
    ex = T[i:j] if 0 <= i < j else (T[i:i + 40000] if i >= 0 else "")
    # The tables and their WAL rows run on a while after the first caption.
    tab = T[j:j + 60000] if j >= 0 else ""

    m = find(r"Closing Date occurs on " + DATE, ex)
    if m:
        put("closing", to_date(m), "ABS Table assumptions")
    m = find(r"Distribution Date is assumed to be the ([\w-]+) day of the applicable month", ex)
    if m and m.group(1).lower() in ORDINAL:
        put("pay_day", ORDINAL[m.group(1).lower()], "ABS Table assumptions")
    m = find(r"first distribution date will be " + DATE, T) or find(r"each month[^.]{0,120}?beginning " + DATE, T)
    if m:
        put("first_dist", to_date(m), "summary: distribution dates")
    # CAOT 2013-3/-4 (statistical calculation date a month earlier): "The cutoff date is the close
    # of business on or about October 31, 2013." The tables' first payment month follows it.
    m = find(r"cutoff date is (?:the end of day on |the close of business on )?(?:or about )?" + DATE, T)
    if m:
        put("cutoff", to_date(m), "summary: cutoff date")
    m = find(r"servicing fee for each Collection Period is equal to the product of 1\s*[/⁄]\s*12 of " + PCT, ex)
    if m:
        put("servicing_pct", float(m.group(1)), "ABS Table assumptions")
        # The assumptions name the servicing fee and no other trust fee.
        if not find(r"(?:other|trustee|administration|owner trustee)[^.;]{0,40}fees?[^.;]{0,80}(?:per month|per annum|annually)", ex):
            put("other_fees", 0.0, "ABS Table assumptions name no fee but the servicing fee")
    m = find(r"first Distribution Date[^.;]{0,60}?(\d+) (?:days )?divided by 360", ex)
    if m:
        put("first_period_servicing_days", int(m.group(1)), "ABS Table assumptions")

    # Assumed note rates (the tables' own, which can differ from the cover's final rates).
    rates = {cls_name(mm.group(1)): float(mm.group(2))
             for mm in re.finditer(r"interest rate on the Class " + CLS + r" Notes is (\d+\.\d+)%", ex, re.I)}
    days = {}
    for mm in re.finditer(r"interest on ((?:the )?Class [^.;]{0,200}?) is calculated on the basis of ([^.;]{0,80})", ex, re.I):
        basis = "Actual/360" if re.search(r"actual number of days", mm.group(2), re.I) else \
            "30/360" if re.search(r"twelve 30-day months|30/360", mm.group(2), re.I) else None
        if basis:
            for c in re.findall(r"Class " + CLS + r" Notes", mm.group(1)):
                days[cls_name(c)] = basis

    # Class balances: the assumptions' own split where stated, else the cover / summary table.
    bal = {}
    mm = find(r"initial principal amounts of the Class " + CLS + r" Notes and the Class " + CLS +
              r" Notes are " + MONEY + r" and " + MONEY + r",? respectively", ex)
    # CAOT 2020-4 (cover prints one A-2): "The trust issued the Class A-2a Notes and the Class A-2b
    # Notes with the initial principal amounts of $398,000,000 and $150,000,000, respectively, and
    # both ... will be treated as a single class for the purpose of principal payments".
    split = find(r"issued (?:the )?Class " + CLS + r" Notes and (?:the )?Class " + CLS +
                 r" Notes with (?:the )?initial principal amounts of " + MONEY + r" and \$?\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?)" +
                 r",? respectively(,? and both[^.;]{0,120}?treated as a single class for the purpose of principal payments)?", ex)
    mm = mm or split
    if mm:
        bal[cls_name(mm.group(1))] = num(mm.group(3))
        bal[cls_name(mm.group(2))] = num(mm.group(4))
    classes = []
    for c in rates:
        if c not in bal:
            letter = c[0] + ("-" + c[1:].lower() if len(c) > 1 else "")
            hit = find(r"Class " + re.escape(letter).replace(r"\-", r"-\s?") +
                       r" Asset[- ]backed Notes ;?\s*\$?\s*(\d{1,3}(?:,\d{3}){2,})(?!\.\d|%)", T)
            if not hit:
                # A class not offered (CarMax Select Class E) is off the cover; the issuing
                # entity's liabilities table prints it: "Class E Notes (1) ; 11,760,000.00".
                hit = find(r"expected liabilities of the (?:Issuing Entity|Trust)[^\n]{0,80}\n[^\n]{0,600}?Class " +
                           re.escape(letter).replace(r"\-", r"-\s?") +
                           r" Notes(?: \(\d\))? ;\s*\$?\s*(\d{1,3}(?:,\d{3}){2,}(?:\.\d{2})?)(?!\.\d|%)", T)
            if not hit:
                continue
            bal[c] = num(hit.group(1))
        if c not in days:
            continue
        classes.append({"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days[c]})
    if classes and len(classes) == len(rates):
        # Interest: "first pay interest to the class A notes pro rata"; principal: a class split
        # into tranches "treated as a single class for the purpose of principal payments".
        if find(r"interest to the class A notes pro rata", T):
            for c in classes:
                if c["name"].startswith("A"):
                    c["interest_group"] = "A"
        for mm in re.finditer(r"class " + CLS + r" notes are split into[^.]{0,200}?treated as a single class for the purpose of principal payments", T, re.I):
            g = cls_name(mm.group(1))
            for c in classes:
                if re.fullmatch(re.escape(g) + r"[A-Z]", c["name"]):
                    c["principal_group"] = g
        if split:
            g = cls_name(split.group(1))[:-1]
            for c in classes:
                if c["name"] in (cls_name(split.group(1)), cls_name(split.group(2))):
                    c["principal_group"] = g
        put("classes", classes, "rates, day counts and A-2 split from the ABS Table assumptions; other balances from the cover")

    # Overcollateralization target and floor.
    m = find(r"(?:target overcollateralization amount|overcollateralization target amount)[^.]{0,120}?greater of \(x\) " + PCT +
             r" of the Pool Balance as of the last day of the related Collection Period and \(y\) " + PCT +
             r" of the Pool Balance as of the Cutoff Date", T)
    if not m:
        # CAOT 2014-2017: "will be the greater of: • 0.60% of the Pool Balance as of the last day of
        # the related Collection Period; and • 0.50% of the Pool Balance as of the Cutoff Date."
        m = find(r"Overcollateralization Target Amount will be the greater of:?[^%]{0,40}?" + PCT +
                 r" of the Pool Balance as of the last day of the related Collection Period;? and[^%]{0,40}?" + PCT +
                 r" of the Pool Balance as of the Cutoff Date\.", T)
    if m:
        put("oc_target_pct", float(m.group(1)), "overcollateralization target")
        put("oc_floor_pct_cutoff", float(m.group(2)), "overcollateralization target")
    else:
        # CarMax Auto Owner Trust: a fixed dollar target, "will be [an amount equal to] 0.25% of the
        # Pool Balance as of the Cutoff Date." (a step-down form "(i) with respect to ..." does not match).
        m = find(r"Overcollateralization Target Amount will be (?:an amount )?(?:equal to )?" + PCT +
                 r" of the Pool Balance as of the Cutoff Date\.", T)
        if m:
            put("oc_target_pct", float(m.group(1)), "overcollateralization target: fixed share of the cutoff pool")
            put("oc_base", "initial", "overcollateralization target: Pool Balance as of the Cutoff Date")
        # CAOT-2017-3: "will be an amount equal to (i) with respect to any Distribution Date on or
        # prior to the date on which the aggregate principal amount of the Class A-2 Notes is paid in
        # full, 0.60% of the Pool Balance as of the Cutoff Date, and (ii) with respect to any
        # Distribution Date after the date on which the aggregate principal amount of the Class A-2
        # Notes is paid in full, 0.50% of the Pool Balance as of the Cutoff Date."
        s = None if m else find(r"Overcollateralization Target Amount will be (?:an amount )?(?:equal to )?\(i\) with respect to any "
                      r"Distribution Date on or prior to the date on which the aggregate principal amount of the Class " + CLS +
                      r" Notes is paid in full, " + PCT + r" of the Pool Balance as of the Cutoff Date,? and \(ii\) with respect "
                      r"to any Distribution Date after the date on which the aggregate principal amount of the Class " + CLS +
                      r" Notes is paid in full, " + PCT + r" of the Pool Balance as of the Cutoff Date\.", T)
        if s and cls_name(s.group(1)) == cls_name(s.group(3)):
            put("oc_target_pct", float(s.group(2)), "overcollateralization target: cutoff-pool share until the named class is paid")
            put("oc_base", "initial", "overcollateralization target: Pool Balance as of the Cutoff Date")
            put("oc_after_paid", {"class": cls_name(s.group(1)), "pct": float(s.group(4))},
                "overcollateralization target: cutoff-pool share after the named class is paid in full")
    # "pool balance is 10% or less of ..."; CAOT 2012-2014: "if the Pool Balance as of the close of
    # business on the last day of the related Collection Period was 10% or less of ...".
    m = find(r"pool balance (?:as of the close of business on the last day of the related Collection Period )?"
             r"(?:is|was) " + PCT + r" or less of the pool balance as of the cutoff date", T)
    if m:
        put("cleanup_pct", float(m.group(1)), "optional purchase")

    # Hypothetical pools: one first payment month for all of them.
    m = find(r"scheduled monthly payment on the Receivables is made on the last day of each month[^.;]{0,80}?beginning\s+in (\w+),? (\d{4})", ex)
    first_pay = f"{int(m.group(2)):04d}-{MONTHS[m.group(1).lower()]:02d}" if m and m.group(1).lower() in MONTHS else None
    lines, total = [], None
    for b in doc.blocks:
        if b[0] != "t":
            continue
        rows = b[1]
        head = " ".join(" ".join(r) for r in rows[:4])
        if "Remaining Term" not in head or "Contract Rate" not in head:
            continue
        for r in rows:
            if len(r) >= 5 and re.fullmatch(r"\d+", r[0]) and re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{2})?", r[1].lstrip("$ ")):
                lines.append([num(r[1]), float(r[2].rstrip("%")), first_pay, int(r[3]), int(r[4])])
            elif r and r[0].lower().rstrip(":") == "total" and len(r) > 1:
                total = num(r[1])
        if lines:
            break
    if lines and first_pay:
        put("replines", lines, "hypothetical pool table; first payment month from the ABS Table assumptions")

    # Reserve: a fixed dollar balance, carried as its share of the cutoff pool.
    m = find(r"balance in the Reserve Account is initially, and on each Distribution Date, " + MONEY, ex)
    if not m:
        # CAOT 2012-2019: "is initially $3,759,375.01, and on each Distribution Date is equal to the
        # Required Reserve Account Amount", defined in the glossary as the same dollars ("for any
        # Distribution Date, $3,759,375.01; provided ...", or through 2016 "the lesser of [(i)]
        # $2,500,000.06 and [(ii)] the aggregate principal amount of the Notes").
        mi = find(r"balance in the Reserve Account is initially " + MONEY +
                  r",? and on each Distribution Date is equal to the Required Reserve Account Amount", ex)
        if mi:
            md = find(r"Required Reserve Account Amount\W{0,4} means, for any Distribution Date, "
                      r"(?:the lesser of (?:\(i\) )?)?" + MONEY + r"(?: \([^)]{0,250}\))?"
                      r"(?:,? and (?:\(ii\) )?the aggregate principal amount of the Notes)?;", T)
            # The tables run on the assumptions' dollars; the glossary only has to make the required
            # amount a fixed sum (CAOT 2014-3 prints $2,500,000.15 there and $2,500,000.03 here).
            if md:
                m = mi
    pool =total if total is not None else (round(sum(x[0] for x in lines), 2) if lines else None)
    if m and pool:
        amt = num(m.group(1))
        # The shortest percentage that gives back the printed dollars to the cent.
        pct = next((round(amt / pool * 100, k) for k in range(2, 11)
                    if round(pool * round(amt / pool * 100, k) / 100, 2) == amt), amt / pool * 100)
        put("reserve_pct_cutoff", pct,
            f"ABS Table assumptions: reserve ${m.group(1)} on a ${pool:,.2f} pool")

    # Decrement tables: two classes a table; captions in the paragraph before or the first row.
    wal_call, wal_mat, speeds, cur = {}, {}, None, []
    start = next((k for k, b in enumerate(doc.blocks)
                  if b[0] == "p" and "Percent of Initial Note Principal Amount" in b[1]), None)
    for b in doc.blocks[start or 0:] if start is not None else []:
        if b[0] == "p":
            caps = re.findall(r"Class " + CLS + r" Notes", b[1])
            if caps and len(b[1]) < 80:
                cur = [cls_name(c) for c in caps]
            continue
        for r in b[1]:
            caps = [cls_name(x) for c in r for x in re.findall(r"^Class " + CLS + r" Notes$", c)]
            if caps:
                cur = caps
                continue
            if not cur:
                continue
            vals = r[1:]
            if re.match(r"Distribution Date", r[0], re.I) and speeds is None:
                sp = [float(x.rstrip("%")) for x in vals if re.fullmatch(r"\d+(?:\.\d+)?%", x)]
                n = len(sp) // max(len(cur), 1)
                if n and sp == sp[:n] * len(cur):
                    speeds = sp[:n]
            target = wal_call if re.match(r"Weighted Average Life \(In Years\) to Call", r[0], re.I) else \
                wal_mat if re.match(r"Weighted Average Life \(In Years\) to Maturity", r[0], re.I) else None
            if target is not None and any(re.fullmatch(r"\d+\.", x) for x in vals):
                # A WAL printed with its decimals in a cell of their own ("0. ; 31", CAOT 2025-3).
                joined, k = [], 0
                while k < len(vals):
                    if re.fullmatch(r"\d+\.", vals[k]) and k + 1 < len(vals) and re.fullmatch(r"\d+", vals[k + 1]):
                        joined.append(vals[k] + vals[k + 1])
                        k += 2
                    else:
                        joined.append(vals[k])
                        k += 1
                vals = joined
            if target is not None and speeds and len(vals) == len(speeds) * len(cur):
                for k, c in enumerate(cur):
                    target[c] = [float(x) for x in vals[k * len(speeds):(k + 1) * len(speeds)]]
        if speeds and len(wal_mat) >= len(rates) and rates:
            break
    # A class printed as one (A-2) and modelled as its pro rata tranches (A-2a, A-2b): the same WAL.
    names = [c["name"] for c in f.get("classes", [])]
    if split and not split.group(5) and f.get("classes"):
        # The split without "treated as a single class for the purpose of principal payments"
        # (CAOT 2018-2): one principal class only when the tables print the parent as one column.
        g = cls_name(split.group(1))[:-1]
        if g not in wal_call:
            f.pop("classes")
            f["_found"].pop("classes", None)
            f.setdefault("_unread", {})["classes"] = (
                f"Class {g} split into tranches with no principal allocation stated and no single {g} WAL column")
            names = []
    for w in (wal_call, wal_mat):
        for c in list(w):
            parts = [n for n in names if re.fullmatch(re.escape(c) + r"[A-Z]", n)]
            if c not in names and parts:
                for p in parts:
                    w[p] = w[c]
                del w[c]
    if speeds:
        put("abs", speeds, "decrement tables")
    if wal_call:
        put("wal_call", wal_call, "decrement tables")
    if wal_mat:
        put("wal_maturity", wal_mat, "decrement tables")
    if f.get("shelf") == "carmax":
        put("abs_from_origination", True, "shelf convention: ABS from each pool's origination (see module doc)")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
