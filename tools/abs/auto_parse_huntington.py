#!/usr/bin/env python3
"""Read a Huntington Auto Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Huntington Auto Trust 2016-1 template (2015-1 is the same template as a prospectus
supplement). The template is close to Fifth Third's (auto_parse_fifththird.py):

* the summary's class table ("Class | Principal Amount | Interest Rate | Final Scheduled Payment
  Date"; the cover's first row can carry the risk-factor paragraph in its first cell, so the class
  name is found by cell, the amount is the next cell), checked against the Total row;
* the cut-off date ("... <date>, which we refer to as the "cut-off date"") and the clean-up call
  ("net pool balance ... has declined to 10% or less of the net pool balance as of the cut-off date");
* "Maturity and Prepayment Considerations": the ABS definition (original number of receivables), the
  ABS Tables' assumptions (hypothetical pools read by header; the assumed note rates, which are NOT
  the cover's; the month the receivables' scheduled payments commence; the first payment date and
  day; the purchase (closing) date; the day counts; the servicing fee rate; the indenture trustee,
  owner trustee and asset representations reviewer fees, "$5,000.00 per annum" or "$0.00"), and one
  "Percent of the Initial Outstanding Balance at Various ABS Percentages / Class X Notes" table a
  class ending in "Weighted Average Life (Years) to Call (1)" / "to Maturity (2)";
* the glossary's Target Overcollateralization Amount (x% of net pool balance as of the cut-off date)
  and Specified Reserve Account Balance (dollars, "which is approximately 0.25% of ...").

    python auto_parse_huntington.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
CLS = r"([A-D](?:[-‑]\d+(?:[-‑][A-Z])?)?)"
AMT = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s.upper())


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # Page numbers ("66", "S-45") and "Table of Contents" lines can fall inside a sentence.
    T = re.sub(r"\n(?:(?:Table of Contents|S-\d+|\d{1,3})\n)+", "\n", doc.text)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Huntington Auto Trust (\d{4})-(\d+)", T)
        put("name", f"Huntington Auto Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"HUNT-{m.group(1)}-{m.group(2)}", "cover")

    with reading("cutoff"):
        # 2016-1: "collections on the receivables after October 31, 2016 which we refer to as the
        # " cut-off date ""; 2015-1: "... is the close of business on April 30, 2015, which we refer to
        # as the " cut-off date "".
        m = find(DATE + r",?\s*which we refer to as the \"\s*cut-off date\s*\"", T)
        put("cutoff", to_date(m), "summary: ... which we refer to as the cut-off date")

    with reading("cleanup_pct"):
        # 2012: "the then-outstanding Net Pool Balance as of the last day of the related collection
        # period has declined to 10% or less of the Net Pool Balance as of the cut-off date".
        m = find(r"net pool balance (?:on that payment date |as of the last day of the related collection period )?"
                 r"has declined to " + PCT +
                 r" or less of the (?:initial net pool balance|net pool balance as of the cut-off date)", T)
        put("cleanup_pct", float(m.group(1)), "Optional Redemption: net pool balance declined to x% or less")

    with reading("abs_from_origination"):
        m = find(r"\"\s*ABS\s*,?\s*\"\s*,?\s*assumes a rate of prepayment each month which is related to the "
                 r"original number of receivables", T)
        put("abs_from_origination", bool(m), "ABS definition: relative to the original number of receivables")

    # The ABS Tables' assumptions: from their introduction to "The ABS Tables were created".
    mi = find(r"\"\s*ABS Tables\s*\"\s*\)\s*are based on ABS and were prepared using the following assumptions", T)
    i = mi.start() if mi else -1
    j = T.find("The ABS Tables were created", i) if i >= 0 else -1
    ex = T[i:j if j > i else i + 20000] if i >= 0 else ""

    with reading("first_dist"):
        m = find(r"payments on the notes are paid in cash on each payment date commencing " + DATE +
                 r",?\s*and on the (\d{1,2})\s?(?:st|nd|rd|th) calendar day of each subsequent month", ex)
        put("first_dist", to_date(m), "assumption: payment dates (commencing)")
        put("pay_day", int(m.group(4)), "assumption: payment dates (calendar day)")

    with reading("closing"):
        m = find(r"the notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "assumption: the notes are purchased on")

    with reading("servicing_pct"):
        m = find(r"the servicing fee rate will be " + PCT + r" per annum", ex)
        put("servicing_pct", float(m.group(1)), "assumption: servicing fee rate")

    with reading("other_fees"):
        # 2016-1: "the indenture trustee fee will be $5,000.00 per annum, the owner trustee fee will be
        # $5,000.00 per annum and the asset representations reviewer fee will be $7,500.00 per annum."
        # 2015-1: "the indenture trustee fee will be $0.00 and the owner trustee fee will be $0.00."
        m = find(r"the indenture trustee fee will be [^\n]*", ex)
        if not m:
            # 2012: "the servicing fee rate will be 1.00% per annum and all other fees and expenses are
            # equal to $0.00".
            m0 = find(r"servicing fee rate will be " + PCT + r" per annum and all other fees and expenses are equal to "
                      + MONEY + r"(\s+per (?:annum|month))?", ex)
            if not m0:
                raise ValueError("no trustee fee bullet")
            v, unit = num(m0.group(2)), (m0.group(3) or "").strip()
            if unit == "per annum":
                v /= 12
            elif unit != "per month" and v != 0:
                raise ValueError(f"other fees ${m0.group(2)} with no period")
            put("other_fees", round(v, 2), "assumption: all other fees and expenses are equal to")
        else:
            bullet = m.group(0)
            n_fee = len(re.findall(r"\bfee will be\b", bullet))
            monthly = []
            for mm in re.finditer(r"fee will be " + MONEY + r"(\s+per (?:annum|month))?", bullet):
                v, unit = num(mm.group(1)), (mm.group(2) or "").strip()
                if unit == "per annum":
                    monthly.append(v / 12)
                elif unit == "per month" or v == 0:
                    monthly.append(v)
                else:
                    raise ValueError(f"trust fee ${mm.group(1)} with no period")
            if len(monthly) != n_fee:
                raise ValueError("trust fee bullet: a fee not stated in dollars")
            put("other_fees", round(sum(monthly), 2), "assumption: trustee / reviewer fees (per annum / 12, summed)")

    pay_month = None
    with reading("pay_month"):
        # 2012-1: "commencing in February, 2012"; 2012-2: "commencing in September 2012".
        m = find(r"each scheduled payment on the receivables is made on the last day of each month commencing in "
                 + MON + r",?\s+(?:\d{1,2},\s*)?(\d{4})", ex)
        pay_month = month_key(m.group(1), m.group(2))

    rates: dict[str, float] = {}
    with reading("rates"):
        m = find(r"interest accrues on the notes at the following per annum coupon rates: ([^\n]*)", ex)
        # "... Class C notes, 2.58% and Class D notes 3.08%" (no comma before the last).
        for mm in re.finditer(r"Class " + CLS + r" notes,?\s*" + PCT, m.group(1), re.I):
            rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))

    days: dict[str, str] = {}
    with reading("day_counts"):
        m = find(r"(the Class [^\n]{0,200}?) will be paid interest on the basis of the actual number of days", ex)
        for c in re.findall(r"Class " + CLS + r" notes", m.group(1), re.I):
            days[cls_name(c)] = "Actual/360"

    with reading("classes"):
        names: list[str] = []
        amts: list[float] = []
        total = None
        for b in doc.blocks:
            if b[0] != "t":
                continue
            rows = b[1]
            if not (any(re.match(r"(?:Initial )?Principal Amount", c) for c in rows[0])
                    and any(re.match(r"Interest Rate", c) for c in rows[0])):
                continue
            for r in rows[1:]:
                if r and re.match(r"Total", r[0]):
                    mm = re.search(AMT, " ".join(r[1:2]))
                    total = num(mm.group(0)) if mm else None
                    break
                for k, c in enumerate(r):
                    mc = re.fullmatch(r"Class " + CLS + r" Notes", c.strip())
                    if mc and k + 1 < len(r) and re.fullmatch(r"\$?\s*" + AMT, r[k + 1].strip()):
                        names.append(cls_name(mc.group(1)))
                        amts.append(num(r[k + 1].strip()))
                        break
            if names:
                break
        if not names:
            raise ValueError("no class table")
        if total is None or abs(sum(amts) - total) > 0.5:
            raise ValueError("class amounts do not add to the Total row")
        # 2012: "Interest payments on all classes of Class A notes will have the same priority."
        if not find(r"Interest payments on all (?:classes of )?Class A notes will have the same priority", T):
            raise ValueError("Class A interest priority not stated")
        classes = []
        for c, a in zip(names, amts):
            if c not in rates:
                raise ValueError(f"no assumed rate for Class {c}")
            e = {"name": c, "balance": a, "rate": rates[c], "dayCount": days.get(c, "30/360")}
            if c.startswith("A"):
                e["interest_group"] = "A"  # "Interest payments on all Class A notes will have the same priority"
            classes.append(e)
        put("classes", classes, "class table; assumed rates and day counts (ABS Tables)")

    with reading("replines"):
        lines: list = []
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            head = b[1][0]
            if not (head and head[0] == "Pool" and any("Remaining Term" in c for c in head)):
                continue
            col = lambda rx: next(k for k, c in enumerate(head) if re.search(rx, c))
            cb, ca = col(r"Principal Balance"), col(r"Contract Rate|Coupon")
            co, cr = col(r"Original Term"), col(r"Remaining Term")
            cg = next((k for k, c in enumerate(head) if re.search(r"Average Age", c)), None)
            tot = None
            for r in b[1][1:]:
                if re.match(r"Total", r[0]):
                    tot = cell_num(r[1]) if len(r) > 1 else None
                    continue
                if len(r) < len(head) or not re.fullmatch(r"\d+", r[0]):
                    continue
                v, apr, orig, rem = cell_num(r[cb]), cell_num(r[ca]), cell_num(r[co]), cell_num(r[cr])
                if None in (v, apr, orig, rem):
                    raise ValueError(f"hypothetical pool {r[0]} unreadable")
                if cg is not None and cell_num(r[cg]) is not None and int(orig) - int(rem) != int(cell_num(r[cg])):
                    refuse.append(f"hypothetical pool {r[0]}: original - remaining != age")
                if v > 0:
                    lines.append([v, apr, pay_month, int(orig), int(rem)])
            if tot is not None and abs(tot - sum(x[0] for x in lines)) > 0.005:
                raise ValueError("hypothetical pools do not add to their printed Total")
        if not lines:
            raise ValueError("no hypothetical pool table")
        if pay_month is None:
            raise ValueError("no month the receivables' scheduled payments commence")
        put("replines", lines, "hypothetical pools (payments commence in the assumption's month)")
    pool = sum(x[0] for x in f.get("replines", []))

    # The 2012 424Bs bundle the base prospectus, whose generic "excess spread will depend on factors such
    # as ..., yield supplement overcollateralization amounts and losses" is not a feature of the deal.
    if any(not re.match(r"yield supplement overcollateralization amounts and losses", T[mm.start():], re.I)
           for mm in re.finditer(r"yield supplement overcollateralization", T, re.I)):
        refuse.append("a yield supplement overcollateralization amount this parser does not read")

    with reading("reserve_pct_cutoff"):
        # 2016-1: "means $3,750,000 (which is approximately 0.25% of the initial net pool balance)";
        # 2015-1: "means $1,875,000, which is approximately 0.25% of the net pool balance as of the
        # cut-off date"; 2012: "means 0.25% of the Net Pool Balance as of the cut-off date."
        m = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means " + MONEY +
                 r",?\s*\(?which is approximately " + PCT +
                 r" of the (?:initial net pool balance|net pool balance as of the cut-off date)", T)
        if m:
            put("reserve_pct_cutoff", num(m.group(1)) / pool * 100,
                f"glossary: Specified Reserve Account Balance ${m.group(1)} (~{m.group(2)}% of the initial net pool balance)")
        else:
            m = find(r"\"\s*Specified Reserve Account Balance\s*\"\s*means " + PCT +
                     r" of the net pool balance as of the cut-off date\.", T)
            put("reserve_pct_cutoff", float(m.group(1)),
                "glossary: Specified Reserve Account Balance means x% of the Net Pool Balance as of the cut-off date")

    with reading("oc_target_pct"):
        m = find(r"\"\s*Target Overcollateralization Amount\s*\"\s*means, for any payment date, " + PCT +
                 r" of (?:the )?net pool balance as of the cut-off date\.", T)
        if m:
            put("oc_target_pct", float(m.group(1)), "glossary: Target Overcollateralization Amount")
        else:
            # 2012: "" Target Credit Enhancement Overcollateralization Amount " means, with respect to any
            # payment date, the excess, if any, of: (1) 0.90% of the initial Net Pool Balance over (2)
            # 0.25% of the Net Pool Balance as of the cut-off date (which is the Specified Reserve Account
            # Balance)." Both terms are fixed on the cut-off pool (the reserve requirement is a fixed
            # share of it), so the target is their difference, constant.
            m = find(r"\"\s*Target Credit Enhancement Overcollateralization Amount\s*\"\s*means, with respect to any "
                     r"payment date, the excess, if any, of:?\s*\(1\)\s*" + PCT + r" of the initial Net Pool Balance "
                     r"over \(2\)\s*" + PCT + r" of the Net Pool Balance as of the cut-off date \(which is the "
                     r"Specified Reserve Account Balance\)", T)
            if "reserve_pct_cutoff" not in f or abs(float(m.group(2)) - f["reserve_pct_cutoff"]) > 1e-9:
                raise ValueError("OC target's reserve term is not the Specified Reserve Account Balance read")
            put("oc_target_pct", round(float(m.group(1)) - float(m.group(2)), 6),
                "glossary: Target Credit Enhancement Overcollateralization Amount (x% of initial minus the "
                "Specified Reserve Account Balance, y% of the cut-off pool)")
        put("oc_base", "initial", "glossary: Target Overcollateralization Amount (net pool balance as of the cut-off date)")

    with reading("wal"):
        wal_call, wal_mat, speeds, cur, armed = {}, {}, None, None, False
        for b in doc.blocks:
            if b[0] == "p":
                # 2012: "Percent of the Initial Outstanding Principal Amount at Various ABS Percentages".
                if re.search(r"Percent of the Initial Outstanding (?:Balance|Principal Amount) at Various ABS "
                             r"Percentages", b[1]):
                    armed, cur = True, None
                if armed:
                    cs = re.findall(r"Class " + CLS + r" Notes", b[1])
                    if cs:
                        cur = [cls_name(x) for x in cs]
                        armed = False
                continue
            if not cur:
                continue
            for r in b[1]:
                if re.match(r"Payment Date", r[0]) and len(r) > 1:
                    sp = [cell_num(x) for x in r[1:]]
                    if None not in sp:
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {'/'.join(cur)} table prints other ABS speeds")
                if re.match(r"Weighted Average Life \(Years\) to Call", r[0], re.I):
                    for c in cur:
                        wal_call[c] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life \(Years\) to Maturity", r[0], re.I):
                    for c in cur:
                        wal_mat[c] = [cell_num(x) for x in r[1:]]
            if cur[-1] in wal_mat:
                cur = None
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: to Call (1)")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables: to Maturity (2)")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
