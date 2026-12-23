#!/usr/bin/env python3
"""Read a Santander Consumer auto loan trust's facts off its 424(b)(5) prospectus (EDGAR HTML).

Deterministic: BeautifulSoup + regular expressions, no model. Written to the Santander Drive Auto
Receivables Trust template (SDART 2025-1, 2025-4); Drive Auto Receivables Trust (DRIVE 2024-2),
the same sponsor's deeper subprime shelf, prints the same pieces in the same words (no
administration fee in its ABS assumptions, four classes A to D), so it is read here too:

* "Maturity and Prepayment Considerations": the bulleted ABS Tables assumptions (hypothetical
  pools, note rates, first payment date, closing date, fees, day counts) and one "Percent of the
  Initial Note Balance at Various ABS Percentages" table a class, ending in "Weighted Average Life
  (Years) to Call / to Maturity" rows;
* the glossary's "Class X Note Balance" (initial principal), "Targeted Overcollateralization
  Amount" (the SUM of a share of the current pool and a share of the cutoff pool) and
  "Specified Reserve Account Balance";
* "Optional Redemption" (the clean-up call) and the issuing entity property (the cut-off date).

    python auto_parse_sdart.py <424b5.htm> > facts.json

A fact the document does not state is left out and named in `_refuse`, never guessed; a feature
this reading does not model (a yield supplement overcollateralization, a floating-rate class,
pro rata principal) also sets `_refuse`.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, find, num, to_date

CLS = r"([A-Z](?:-\d+(?:-[A-Z])?)?)"


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


_ORD = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7,
        "eighth": 8, "ninth": 9, "tenth": 10, "eleventh": 11, "twelfth": 12, "thirteenth": 13,
        "fourteenth": 14, "fifteenth": 15, "sixteenth": 16, "seventeenth": 17, "eighteenth": 18,
        "nineteenth": 19, "twentieth": 20, "thirtieth": 30, "fortieth": 40}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40}


def ordinal(w: str) -> int | None:
    """'twentieth' -> 20, 'twenty-fourth' -> 24."""
    w = w.lower()
    if w in _ORD:
        return _ORD[w]
    a, _, b = w.partition("-")
    if a in _TENS and b in _ORD and _ORD[b] < 10:
        return _TENS[a] + _ORD[b]
    return None


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f: dict = {"_found": {}, "collateral_tags": ["auto-loan"]}
    refuse: list[str] = []

    def put(k, v, how):
        f[k] = v
        f["_found"][k] = how

    def need(m, what):
        if not m:
            refuse.append(f"not found: {what}")
        return m

    m = find(r"(Santander )?Drive Auto Receivables Trust (\d{4})-(\d+)", T)
    if not need(m, "deal name"):
        f["_refuse"] = "; ".join(refuse)
        return f
    sant = bool(m.group(1))
    put("name", f"{'Santander ' if sant else ''}Drive Auto Receivables Trust {m.group(2)}-{m.group(3)}", "cover")
    put("deal_id", f"{'SDART' if sant else 'DRIVE'}-{m.group(2)}-{m.group(3)}", "cover")
    put("shelf", "sdart" if sant else "drive", "cover")

    # SDART 2013-1/-2: "On the closing date, $209,913,902.49 of the proceeds from the sale of the notes
    # will be deposited in an account, which we refer to as the "pre-funding account"" (subsequent
    # receivables bought in a funding period): not modelled.
    if find(r"will be deposited in an account, which we refer to as the\W+pre-funding account", T):
        refuse.append("a pre-funding account (subsequent receivables in a funding period; builder-queue/pre-funding.md)")

    # The ABS Tables assumptions: from the sentence that introduces them to the first class table.
    i = T.find("were prepared using the following assumptions")
    if i < 0:
        refuse.append("not found: ABS Tables assumptions")
        f["_refuse"] = "; ".join(refuse)
        return f
    j = T.find("Percent of the Initial Note Balance at Various ABS Percentages", i)
    ex = T[i:j if j > i else i + 20000]

    m = need(find(r"purchased on the closing date of " + DATE, ex), "closing date (assumptions)")
    if m:
        put("closing", to_date(m), "ABS assumptions")
    m = need(find(r"payment date commencing " + DATE + r" and on the (\d{1,2})\s*(?:st|nd|rd|th)?\s+calendar day", ex),
             "first payment date (assumptions)")
    if m:
        put("first_dist", to_date(m), "ABS assumptions")
        put("pay_day", int(m.group(4)), "ABS assumptions")
    m = find(DATE + r",? which we refer to as the\W+cut-off date", T)
    if m:
        put("cutoff", to_date(m), "issuing entity property")
    m = need(find(r"each scheduled payment on the receivables is made on the last day of each month commencing in (\w+) (\d{4})", ex),
             "first scheduled payment month (assumptions)")
    first_pay = f"{int(m.group(2)):04d}-{MONTHS[m.group(1).lower()]:02d}" if m else None

    m = need(find(r"the servicing fee will be " + PCT + r" per annum,(?: the administration fee will be " + PCT
                  + r" per annum,)?[^$]{0,200}?equal " + MONEY + r" monthly", ex), "fees (assumptions)")
    if m:
        put("servicing_pct", float(m.group(1)), "ABS assumptions")
        if m.group(2):
            put("admin_pct", float(m.group(2)), "ABS assumptions")
        put("other_fees", num(m.group(3)), "ABS assumptions")

    # Note rates the tables assume (they differ from the cover's).
    rates, printed = {}, {}
    # "interest accrues on the notes at the following ..." or (SDART 2018-5 to 2019-2) "on the Class A
    # notes, Class B notes, Class C notes and Class D notes at the following ...".
    mm = find(r"interest accrues on the (?:notes|Class [^:]{0,120}?) at the following per annum (?:fixed )?coupon rates:(.*?)(?:\n|$)", ex)
    # SDART 2018-5 to 2019-2: "With respect to the Class E notes, it is assumed that the targeted
    # overcollateralization amount is reached as of the twentieth payment date following the closing
    # date such that interest accrues on the Class E notes at the following per annum fixed coupon
    # rates: 0.00% through and including the interest accrual period for the twentieth payment date
    # following the closing date and 4.59% for each subsequent interest accrual period".
    steps = {}
    for r in re.finditer(r"interest accrues on the Class " + CLS + r" notes at the following per annum fixed coupon rates: "
                         + PCT + r" through and including the interest accrual period for the ([a-z]+(?:-[a-z]+)?) payment date"
                         + r" following the closing date and " + PCT + r" for each subsequent interest accrual period", ex):
        n = ordinal(r.group(3))
        if n is None:
            refuse.append(f"not read: coupon step ordinal {r.group(3)!r}")
            continue
        steps[cls_name(r.group(1))] = (float(r.group(2)), {"through_payment": n, "rate": float(r.group(4))}, r.group(1))
    if find(r"interest accrues on the Class " + CLS + r" notes at the following per annum fixed coupon rates: "
            + PCT + r" through", ex) and not steps:
        refuse.append("a class whose assumed coupon steps up on a payment date (wording not read)")
    if need(mm, "assumed note rates"):
        # DRIVE 2017-1/-2 drop a comma: "Class C notes 3.29%".
        for r in re.finditer(r"Class " + CLS + r" notes,? (\d+\.\d+)%", mm.group(1)):
            rates[cls_name(r.group(1))] = float(r.group(2))
            printed[cls_name(r.group(1))] = r.group(1)
    for c, (r0, st, letter) in steps.items():
        rates[c] = r0
        printed[c] = letter
    # A split class the tables assume at other balances than the cover's ("except that the initial
    # principal balance of the Class A-2-A notes is $141,000,000 and ...").
    assumed_bal = {cls_name(r.group(1)): num(r.group(2)) for r in re.finditer(
        r"the initial principal (?:balance|amount) of the Class " + CLS + r" notes is " + MONEY, ex)}
    if re.search(r"SOFR|floating rate notes", ex, re.I):
        refuse.append("a floating-rate class (not modelled)")
    days = {}
    for line in ex.split("\n"):
        if "will be paid interest on the basis of" not in line:
            continue
        dc = "Actual/360" if "actual number of days" in line else "30/360" if "twelve 30-day months" in line else None
        head = line.split("will be paid interest on the basis of")[0]
        for c in re.findall(r"Class " + CLS + r" notes", head):
            days[cls_name(c)] = dc

    # Initial principal: the glossary's "Class X Note Balance", else the cover row.
    classes = []
    for c in rates:
        letter = printed[c]
        if c in assumed_bal:
            bal = assumed_bal[c]
        else:
            bm = find(r"Class " + re.escape(letter) + r' Note Balance\W*means,? at any time,? ' + MONEY, T) \
                or find(r"Class " + re.escape(letter) + r" Notes\s*(?:\(\d\))?\s*(?:;\s*)?\$?\s*(\d{1,3}(?:,\d{3}){2,})(?!\.\d|%)", T)
            if not need(bm, f"Class {letter} initial principal"):
                continue
            bal = num(bm.group(1))
        if not days.get(c):
            refuse.append(f"not found: Class {letter} day count")
            continue
        classes.append({"name": c, "balance": bal, "rate": rates[c], "dayCount": days[c]})
        if c in steps:
            classes[-1]["rate_step"] = steps[c][1]
    # A split class (A-2-A / A-2-B) is paid principal ratably ("to the Class A-2-A noteholders and the
    # Class A-2-B noteholders, ratably based on their respective Note Balances").
    seq = find(r"principal payments sequentially to the Class A-1 noteholders[^.]*", T)
    for r in re.finditer(r"to the Class " + CLS + r" noteholders and the Class " + CLS
                         + r" noteholders, ratably(?: based on their respective Note Balances)?,? until", seq.group(0) if seq else ""):
        grp = {cls_name(r.group(1)), cls_name(r.group(2))}
        for c in classes:
            if c["name"] in grp:
                c["principal_group"] = cls_name(r.group(1))[:-1]
    # DRIVE 2020-1: the waterfall pays "the Class A-2 noteholders" as one class and the assumptions
    # split it: "the Class A-2 notes consist of Class A-2-A notes and Class A-2-B notes".
    for r in re.finditer(r"the Class " + CLS + r" notes consist of Class " + CLS + r" notes and Class " + CLS + r" notes", ex):
        grp = {cls_name(r.group(2)), cls_name(r.group(3))}
        for c in classes:
            if c["name"] in grp:
                c["principal_group"] = cls_name(r.group(1))
    # Class A interest is paid pro rata (priority of payments, clause third).
    if find(r"to the noteholders of the Class A notes, pro rata, the accrued Class A note interest", T):
        for c in classes:
            if c["name"].startswith("A"):
                c["interest_group"] = "A"
    put("classes", classes, "glossary note balances; rates and day counts from ABS assumptions")
    m = find(r"asset-backed notes with an aggregate initial principal amount of " + MONEY, ex)
    if m and classes and abs(num(m.group(1)) - sum(c["balance"] for c in classes)) > 0.5:
        refuse.append("class balances do not add to the assumed aggregate initial principal amount")
    if not find(r"principal payments sequentially to the Class A-1 noteholders", T):
        refuse.append("not found: sequential principal (pro rata principal not modelled)")

    # Overcollateralization target: the sum of a share of the current pool and of the cutoff pool.
    # The 2012-2015 424Bs carry the base prospectus, whose generic "excess spread will depend on
    # factors such as APRs, ..., yield supplement overcollateralization amounts and losses" is no
    # feature of this deal.
    if re.search(r"yield supplement overcollateralization(?! amounts and losses)", T, re.I):
        refuse.append("a yield supplement overcollateralization amount (not read for this shelf)")
    # Read the glossary entry itself (it opens its line), never the "provided, however, that ... after
    # a Cumulative Net Loss Trigger ... means the greater of (i) 23.00% ..." clause inside it.
    # Forms: "means, the sum of (i) 10.15% of the Pool Balance as of the last day of the related
    # Collection Period and (ii) 2.00% of the Pool Balance as of the cut-off date" (2021-2 on);
    # "means, for any payment date, [an amount equal to] the sum of 24.45% ... and|plus 3.50% ..."
    # (DRIVE 2017-2021, SDART 2018-4); "the greater of (a) 10.00% ... and (b) 1.50% ..." (2019-2).
    dm = find(r"(?:^|\n)\W*Targeted Overcollateralization Amount\W*means,?([^\n]*)", T)
    defn = dm.group(1) if dm else ""
    m = re.match(r"\s*(?:for any payment date, )?(?:an amount equal to )?(the sum|the greater) of (?:\([ia]\) )?" + PCT
                 + r" of the Pool Balance as of the last day of the related Collection Period,? (?:and|plus) (?:\((?:ii|b)\) )?"
                 + PCT + r" of the Pool Balance as of the cut-off date", defn, re.I)
    if m:
        put("oc_target_pct", float(m.group(2)), "glossary")
        put("oc_floor_pct_cutoff", float(m.group(3)), "glossary")
        put("oc_formula", "sum_of" if m.group(1).lower() == "the sum" else "max", "glossary")
    elif re.search(r"payment date (?:on or prior to|after) the payment date on which the Class \S+ notes are paid in full", defn, re.I):
        # "(a)(i) for each payment date on or prior to the payment date on which the Class A-2-B notes
        # are paid in full, 14.00% ... and (ii) for each payment date after ..., 13.00% ..."
        refuse.append("an OC target that steps down when a class is paid in full (builder-queue/oc-step-down.md)")
    elif re.match(r"\s*(?:for any payment date, )?the greater of \(a\) the sum of", defn):
        # "the greater of (a) the sum of 16.00% of the Pool Balance ... and 1.00% of the Pool Balance
        # as of the cut-off date and (b) 1.50% of the Pool Balance as of the cut-off date"
        refuse.append("an OC target the greater of (a) a sum of shares and (b) a floor (builder-queue/oc-greater-of-sum.md)")
    else:
        need(None, "Targeted Overcollateralization Amount")
    m = need(find(r"Specified Reserve Account Balance\W*(?:will be|means)[^.]{0,80}?" + PCT
                  + r" of the Pool Balance as of the cut-off date", T), "Specified Reserve Account Balance")
    if m:
        put("reserve_pct_cutoff", float(m.group(1)), "reserve account")
    # SDART 2013: "the then-outstanding Pool Balance on the last day of any Collection Period has
    # declined to 10% or less of the Pool Balance as of the cut-off date".
    m = need(find(r"Pool Balance(?: on the last day of any Collection Period)? has declined to " + PCT + r" or less of the Pool Balance as of the cut-off date", T),
             "clean-up call")
    if m:
        put("cleanup_pct", float(m.group(1)), "optional redemption")
    if find(r"related to the original number of receivables", T):
        put("abs_from_origination", True, "ABS definition")

    # Hypothetical pools: the table under the assumptions with an "Assumed Cut-off Date" column.
    # SDART 2026-1 prints three decimals ("26,217,813.540").
    row_rx = re.compile(r"^(\d+) ; \$?\s*([\d,]+\.\d{2,3}) ; ([\d.]+)%? ; " + DATE + r" ; (\d+) ; (\d+)$")
    lines, assumed = [], set()
    k0 = next((k for k, b in enumerate(doc.blocks) if b[0] == "p" and "were prepared using the following assumptions" in b[1]), None)
    for b in doc.blocks[k0 or 0:]:
        # Cells may carry en spaces ("Assumed&#8194;Cut-off", "71&#8194;", SDART 2026-1): collapse
        # every whitespace run to one space and strip each cell.
        # SDART 2013-2014 head the column "Cut-off Date" (no "Assumed").
        if b[0] != "t" or not re.search(r"Gross Contract Rate ; (?:Assumed )?Cut-off Date",
                                        re.sub(r"\s+", " ", " ; ".join(" ; ".join(r) for r in b[1]))):
            continue
        for r in b[1]:
            rm = row_rx.match(" ; ".join(re.sub(r"\s+", " ", x).strip() for x in r))
            if rm:
                assumed.add(dt.date(int(rm.group(6)), MONTHS[rm.group(4).lower()], int(rm.group(5))).isoformat())
                lines.append([num(rm.group(2)), float(rm.group(3)), first_pay, int(rm.group(7)), int(rm.group(8))])
        if lines:
            break
    if need(lines and first_pay, "hypothetical pool table"):
        put("replines", lines, "ABS assumptions pool table")
    if "cutoff" not in f and len(assumed) == 1:
        put("cutoff", assumed.pop(), "pool table's Assumed Cut-off Date")
    need("cutoff" in f, "cut-off date")

    # Decrement tables: the class caption, then its table(s) up to the WAL rows.
    def vals(cells):
        out = []
        for x in cells:
            try:
                out.append(float(x))
            except ValueError:
                out.append(None)
        return out

    wal_call, wal_mat, speeds, cur = {}, {}, None, None
    for b in doc.blocks[k0 or 0:]:
        if b[0] == "p":
            # "Class A-1 Notes"; a split class shares one table: "Class A-2-A Notes and Class A-2-B Notes".
            # SDART 2015-2016: "Class A-2-A and A-2-B Notes".
            mm = re.fullmatch(r"Class " + CLS + r"(?: Notes)?(?: and (?:Class )?" + CLS + r")? Notes", b[1])
            if mm:
                cur = [cls_name(g) for g in mm.groups() if g]
            continue
        for r in b[1]:
            if re.match(r"Payment Date", r[0], re.I) and speeds is None and len(r) > 1:
                speeds = [float(x.rstrip("%")) for x in r[1:]]
            for c in cur or []:
                if re.match(r"Weighted Average Life \(Years\) to Call", r[0], re.I):
                    wal_call[c] = vals(r[1:])
                if re.match(r"Weighted Average Life \(Years\) to Maturity", r[0], re.I):
                    wal_mat[c] = vals(r[1:])
    # A split A-2 paid ratably may print one "Class A-2 Notes" table (DRIVE 2020-1): it is the table
    # of both A-2-A and A-2-B.
    for c in classes:
        parent = c.get("principal_group")
        for w in (wal_call, wal_mat):
            if parent and c["name"] not in w and parent in w:
                w[c["name"]] = w[parent]
    for w in (wal_call, wal_mat):
        for parent in {c.get("principal_group") for c in classes} - {None}:
            w.pop(parent, None)
    if need(speeds and wal_call, "ABS Tables"):
        put("abs", speeds, "ABS Tables")
        put("wal_call", wal_call, "ABS Tables")
        put("wal_maturity", wal_mat, "ABS Tables")
    missing = [c["name"] for c in classes if c["name"] not in wal_call]
    if missing:
        refuse.append(f"no WAL rows for {', '.join(missing)}")
    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
