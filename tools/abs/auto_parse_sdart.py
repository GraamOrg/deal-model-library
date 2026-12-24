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
    # receivables bought in a funding period). The builder runs it (`prefunded_lines`) when the ABS
    # Tables assume "all of the funds in the pre-funding account are used to purchase subsequent
    # receivables"; the pool lines with a later "Cut-off Date" than the initial one are those.
    prefunding = bool(find(r"will be deposited in an account, which we refer to as the\W+pre-funding account", T))
    # Cut-off shares on a pre-funded deal: "of the sum of (i) the Pool Balance as of the initial
    # cut-off date and (ii) each Subsequent Pool Balance[ of all subsequent receivables ...]" = the
    # whole pool (initial + subsequent lines), as the builder takes `*_pct_cutoff` with prefunded_lines.
    CUTPOOL = (r"(?:the Pool Balance as of the cut-off date|the sum of \(i\) the Pool Balance as of the initial cut-off date"
               r" and \(ii\) each Subsequent Pool Balance)" if prefunding else r"the Pool Balance as of the cut-off date")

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
    # Pre-funded (SDART 2013-1/-2): "for the receivables sold to the issuing entity on the closing date
    # is February 28, 2013, which we refer to as the " initial cut-off date "".
    m = find(DATE + r",? which we refer to as the\W+" + (r"(?:initial )?" if prefunding else "") + r"cut-off date", T)
    if m:
        put("cutoff", to_date(m), "issuing entity property")
    m = need(find(r"each scheduled payment on the receivables is made on the last day of each month commencing in (\w+) (\d{4})", ex),
             "first scheduled payment month (assumptions)")
    first_pay = f"{int(m.group(2)):04d}-{MONTHS[m.group(1).lower()]:02d}" if m else None

    # SDART 2013-1/-2: "3.00% per annum (except that the servicing fee for March 2013 for the assumed
    # pool described in line 7 ... will be zero)," - the pre-funded line bears no fee before it joins,
    # which the builder does with `prefunded_lines`.
    m = need(find(r"the servicing fee will be " + PCT + r" per annum"
                  + (r"(?: \(except that the servicing fee for \w+ \d{4} for the assumed pool described in line \d+ [^)]*will be zero\))?"
                     if prefunding else "") + r",(?: the administration fee will be " + PCT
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
    # Class A-2-B noteholders, ratably based on their respective Note Balances"). SDART 2020-2: a page
    # number splits it ("... respective Note\n98\nBalances, until").
    seq = find(r"principal payments sequentially to the Class A-1 noteholders[^.]*", T)
    for r in re.finditer(r"to the Class " + CLS + r" noteholders and the Class " + CLS
                         + r" noteholders, ratably(?: based on their respective Note\s+(?:\d+\s+)?Balances)?,? until", seq.group(0) if seq else ""):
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
                 + PCT + r" of " + CUTPOOL, defn, re.I)
    if m:
        put("oc_target_pct", float(m.group(2)), "glossary")
        put("oc_floor_pct_cutoff", float(m.group(3)), "glossary")
        put("oc_formula", "sum_of" if m.group(1).lower() == "the sum" else "max", "glossary")
    elif re.search(r"payment date (?:on or prior to|after) the payment date on which the Class \S+ notes are paid in full", defn, re.I):
        # FACTS.md `oc_after_paid` (engine 2026.12.24-dd4c576 runs it; builder-queue/oc-step-down.md).
        PAID = r"the payment date on which the Class " + CLS + r" notes are paid in full"
        LAST = r" of the Pool Balance as of the last day of the related Collection Period"
        # max form (SDART 2015-2..2016-3, 2018-1..3, 2019-1): "the greater of (a)(i) for each payment
        # date on or prior to the payment date on which the Class A-2-B notes are paid in full, 14.00% of
        # the Pool Balance as of the last day of the related Collection Period and (ii) for each payment
        # date after the payment date on which the Class A-2-B notes are paid in full, 13.00% of the Pool
        # Balance as of the last day of the related Collection Period and (b) 1.50% of the Pool Balance
        # as of the cut-off date".
        mx = re.match(r"\s*for any payment date, the greater of \(a\) ?\(i\) for each payment date on or prior to " + PAID
                      + r",? " + PCT + LAST + r" and \(ii\) for each payment date after " + PAID + r",? " + PCT + LAST
                      + r" and \(b\) " + PCT + r" of " + CUTPOOL, defn, re.I)
        # sum form (SDART 2019-3..2021-1): "(a) for each payment date on or prior to the payment date on
        # which the Class A-2 notes are paid in full, the sum of (i) 12.25% ... and (ii) 2.00% of the Pool
        # Balance as of the cut-off date, and (b) for each payment date after ..., the sum of (i) 11.25%
        # ... and (ii) 2.00% of the Pool Balance as of the cut-off date".
        sm = re.match(r"\s*\(a\) for each payment date on or prior to " + PAID + r",? the sum of \(i\) " + PCT + LAST
                      + r" and \(ii\) " + PCT + r" of " + CUTPOOL + r",? and \(b\) for each payment date after " + PAID
                      + r",? the sum of \(i\) " + PCT + LAST + r" and \(ii\) " + PCT + r" of " + CUTPOOL, defn, re.I)
        # conditional max form (SDART 2018-5): "the greater of (a)(i) if a portion of the principal
        # balance of the Class A-2 notes is allocated to the Class A-2-B notes, (x) for each payment date
        # on or prior to the payment date on which the Class A-2-B notes are paid in full, 12.25% ... and
        # (y) for each payment date after ..., 11.25% ... or (ii) if no portion of the principal balance
        # of the Class A-2 notes is allocated to the Class A-2-B notes, 11.25% ... and (b) 1.50% of the
        # Pool Balance as of the cut-off date". The branch is the one the ABS Tables assume: (i) when
        # the assumed classes give the sub-class a balance, (ii) when they do not.
        ALLOC = r"portion of the principal balance of the Class " + CLS + r" notes is allocated to the Class " + CLS + r" notes"
        cm = re.match(r"\s*for any payment date, the greater of \(a\) ?\(i\) if a " + ALLOC + r",? \(x\) for each payment date on or prior to "
                      + PAID + r",? " + PCT + LAST + r" and \(y\) for each payment date after " + PAID + r",? " + PCT + LAST
                      + r",? or \(ii\) if no " + ALLOC + r",? " + PCT + LAST + r" and \(b\) " + PCT + r" of " + CUTPOOL, defn, re.I)
        if cm and len({cls_name(cm.group(i)) for i in (2, 3, 5, 8)}) == 1 and cls_name(cm.group(1)) == cls_name(cm.group(7)):
            sub = cls_name(cm.group(2))
            put("oc_floor_pct_cutoff", float(cm.group(10)), "glossary")
            put("oc_formula", "max", "glossary")
            if any(c["name"] == sub and c["balance"] > 0 for c in classes):
                put("oc_target_pct", float(cm.group(4)), f"glossary (i): Class {cm.group(2)} assumed; on or before its payoff date")
                put("oc_after_paid", {"class": sub, "pct": float(cm.group(6))}, "glossary (i) (after the payoff date)")
            else:
                put("oc_target_pct", float(cm.group(9)), f"glossary (ii): no Class {cm.group(2)} assumed")
        elif mx and cls_name(mx.group(1)) == cls_name(mx.group(3)):
            put("oc_target_pct", float(mx.group(2)), "glossary (on or before the payoff date)")
            put("oc_floor_pct_cutoff", float(mx.group(5)), "glossary")
            put("oc_formula", "max", "glossary")
            put("oc_after_paid", {"class": cls_name(mx.group(1)), "pct": float(mx.group(4))}, "glossary (after the payoff date)")
        elif sm and cls_name(sm.group(1)) == cls_name(sm.group(4)) and sm.group(3) == sm.group(6):
            put("oc_target_pct", float(sm.group(2)), "glossary (on or before the payoff date)")
            put("oc_floor_pct_cutoff", float(sm.group(3)), "glossary")
            put("oc_formula", "sum_of", "glossary")
            put("oc_after_paid", {"class": cls_name(sm.group(1)), "pct": float(sm.group(5))}, "glossary (after the payoff date)")
        else:
            refuse.append("an OC target that steps down when a class is paid in full (wording not read)")
    elif re.match(r"\s*(?:for any payment date, )?the greater of \(a\) the sum of", defn):
        # "the greater of (a) the sum of 16.00% of the Pool Balance ... and 1.00% of the Pool Balance
        # as of the cut-off date and (b) 1.50% of the Pool Balance as of the cut-off date". FACTS.md
        # `max_of_sum` (builder-queue/oc-greater-of-sum.md).
        gm = re.match(r"\s*(?:for any payment date, )?the greater of \(a\) the sum of " + PCT
                      + r" of the Pool Balance as of the last day of the related Collection Period and " + PCT + r" of "
                      + CUTPOOL + r" and \(b\) " + PCT + r" of " + CUTPOOL, defn)
        if gm:
            put("oc_target_pct", float(gm.group(1)), "glossary")
            put("oc_add_pct_cutoff", float(gm.group(2)), "glossary")
            put("oc_floor_pct_cutoff", float(gm.group(3)), "glossary")
            put("oc_formula", "max_of_sum", "glossary")
        else:
            need(None, "Targeted Overcollateralization Amount (greater of a sum and a floor)")
    else:
        need(None, "Targeted Overcollateralization Amount")
    m = need(find(r"Specified Reserve Account Balance\W*(?:will be|means)[^.]{0,80}?" + PCT
                  + r" of " + CUTPOOL, T), "Specified Reserve Account Balance")
    if m:
        put("reserve_pct_cutoff", float(m.group(1)), "reserve account")
    # SDART 2013: "the then-outstanding Pool Balance on the last day of any Collection Period has
    # declined to 10% or less of the Pool Balance as of the cut-off date".
    m = need(find(r"Pool Balance(?: on the last day of any Collection Period)? has declined to " + PCT + r" or less of " + CUTPOOL, T),
             "clean-up call")
    if m:
        put("cleanup_pct", float(m.group(1)), "optional redemption")
    if find(r"related to the original number of receivables", T):
        put("abs_from_origination", True, "ABS definition")

    # Hypothetical pools: the table under the assumptions with an "Assumed Cut-off Date" column.
    # SDART 2026-1 prints three decimals ("26,217,813.540").
    row_rx = re.compile(r"^(\d+) ; \$?\s*([\d,]+\.\d{2,3}) ; ([\d.]+)%? ; " + DATE + r" ; (\d+) ; (\d+)$")
    lines, assumed, pool_rows = [], set(), []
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
                pool_rows.append(r)
                assumed.add(dt.date(int(rm.group(6)), MONTHS[rm.group(4).lower()], int(rm.group(5))).isoformat())
                lines.append([num(rm.group(2)), float(rm.group(3)), first_pay, int(rm.group(7)), int(rm.group(8))])
        if lines:
            break
    # Pre-funded deals: the subsequent receivables are their own line(s), "7 ; 230,042,632.87 ; 16.106 ;
    # March 31, 2013 ; 71 ; 71" against "February 28, 2013" for lines 1-6. Each such line's first
    # scheduled payment is the month after its own cut-off date.
    if prefunding and lines:
        cuts = [dt.date(int(rm.group(6)), MONTHS[rm.group(4).lower()], int(rm.group(5)))
                for rm in (row_rx.match(" ; ".join(re.sub(r"\s+", " ", x).strip() for x in r)) for r in pool_rows) if rm]
        first_cut = min(cuts)
        late = [n for n, c in enumerate(cuts, 1) if c > first_cut]
        if not find(r"all of the funds in the pre-funding account are used to purchase subsequent receivables", ex):
            refuse.append("a pre-funding account the ABS Tables do not assume is all used (builder-queue/pre-funding.md)")
        elif not late or len(cuts) != len(lines):
            refuse.append("a pre-funding account with no subsequent pool line in the ABS Tables")
        else:
            for n in late:
                c = cuts[n - 1]
                nxt = dt.date(c.year + (c.month == 12), c.month % 12 + 1, 1)
                if lines[n - 1][3] != lines[n - 1][4]:
                    refuse.append(f"pre-funded pool line {n} is seasoned (original term != remaining)")
                lines[n - 1][2] = f"{nxt.year:04d}-{nxt.month:02d}"
            put("prefunded_lines", late, "ABS assumptions pool table (later Cut-off Date) + 'all of the funds in the pre-funding account are used'")
            if f.get("cutoff") and f["cutoff"] != first_cut.isoformat():
                refuse.append("initial cut-off date differs from the pool table's first Cut-off Date")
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
