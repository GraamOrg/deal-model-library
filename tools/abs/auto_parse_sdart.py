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

CLS = r"([A-Z](?:-\d+)?)"


def cls_name(s: str) -> str:
    return s.upper().replace("-", "")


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
    rates = {}
    mm = find(r"interest accrues on the notes at the following per annum fixed coupon rates:(.*?)(?:\n|$)", ex)
    if need(mm, "assumed note rates"):
        for r in re.finditer(r"Class " + CLS + r" notes, (\d+\.\d+)%", mm.group(1)):
            rates[cls_name(r.group(1))] = float(r.group(2))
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
        letter = c[0] + ("-" + c[1:] if len(c) > 1 else "")
        bm = find(r"Class " + re.escape(letter) + r' Note Balance\W*means,? at any time,? ' + MONEY, T) \
            or find(r"Class " + re.escape(letter) + r" Notes\s*(?:\(\d\))?\s*(?:;\s*)?\$?\s*(\d{1,3}(?:,\d{3}){2,})(?!\.\d|%)", T)
        if not need(bm, f"Class {letter} initial principal"):
            continue
        if not days.get(c):
            refuse.append(f"not found: Class {letter} day count")
            continue
        classes.append({"name": c, "balance": num(bm.group(1)), "rate": rates[c], "dayCount": days[c]})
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
    if re.search(r"yield supplement overcollateralization", T, re.I):
        refuse.append("a yield supplement overcollateralization amount (not read for this shelf)")
    m = find(r'Targeted Overcollateralization Amount\W*means,? (the sum|the greater) of \(i\) ' + PCT
             + r" of the Pool Balance as of the last day of the related Collection Period and \(ii\) " + PCT
             + r" of the Pool Balance as of the cut-off date", T)
    if need(m, "Targeted Overcollateralization Amount"):
        put("oc_target_pct", float(m.group(2)), "glossary")
        put("oc_floor_pct_cutoff", float(m.group(3)), "glossary")
        put("oc_formula", "sum_of" if m.group(1) == "the sum" else "max", "glossary")
    m = need(find(r"Specified Reserve Account Balance\W*(?:will be|means)[^.]{0,80}?" + PCT
                  + r" of the Pool Balance as of the cut-off date", T), "Specified Reserve Account Balance")
    if m:
        put("reserve_pct_cutoff", float(m.group(1)), "reserve account")
    m = need(find(r"the Pool Balance has declined to " + PCT + r" or less of the Pool Balance as of the cut-off date", T),
             "clean-up call")
    if m:
        put("cleanup_pct", float(m.group(1)), "optional redemption")
    if find(r"related to the original number of receivables", T):
        put("abs_from_origination", True, "ABS definition")

    # Hypothetical pools: the table under the assumptions with an "Assumed Cut-off Date" column.
    row_rx = re.compile(r"^(\d+) ; \$?\s*([\d,]+\.\d{2}) ; ([\d.]+)%? ; " + DATE + r" ; (\d+) ; (\d+)$")
    lines, assumed = [], set()
    k0 = next((k for k, b in enumerate(doc.blocks) if b[0] == "p" and "were prepared using the following assumptions" in b[1]), None)
    for b in doc.blocks[k0 or 0:]:
        if b[0] != "t" or "Assumed Cut-off Date" not in " ".join(" ".join(r) for r in b[1]):
            continue
        for r in b[1]:
            rm = row_rx.match(" ; ".join(r))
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
            mm = re.fullmatch(r"Class " + CLS + r" Notes", b[1])
            if mm:
                cur = cls_name(mm.group(1))
            continue
        for r in b[1]:
            if re.match(r"Payment Date", r[0], re.I) and speeds is None and len(r) > 1:
                speeds = [float(x.rstrip("%")) for x in r[1:]]
            if cur and re.match(r"Weighted Average Life \(Years\) to Call", r[0], re.I):
                wal_call[cur] = vals(r[1:])
            if cur and re.match(r"Weighted Average Life \(Years\) to Maturity", r[0], re.I):
                wal_mat[cur] = vals(r[1:])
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
