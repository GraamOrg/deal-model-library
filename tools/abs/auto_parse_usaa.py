#!/usr/bin/env python3
"""Read a USAA Auto Owner Trust's facts off its 424(b) prospectus (EDGAR HTML). Deterministic: no model.

Written to the USAA Auto Owner Trust 2019-1 template; 2014-1 .. 2017-1 print the same sections:

* the cover table (a row of "Class A-1 Notes ; ... ; Class B Notes", then "Principal Amount" (2014-1
  .. 2016-1) or "Principal Amount Issued" (2017-1 on); the ABS Tables assume "the initial principal
  amount (issued) of each class of notes is equal to the initial principal amount set forth on the
  front cover");
* "Weighted Average Lives of the Notes": the ABS definition ("relative to the original number of
  receivables"), the ABS Tables' assumption bullets (payment day, the assumed coupon rates, which
  differ from the cover's, the servicing fee with or without a first-period day fraction, the
  closing date), the hypothetical pools ("The pools have an assumed cut-off date of <date>": Pool,
  balance, contract rate, original and remaining term; each scheduled payment on the last day of each
  month, so the first one is the month after that cut-off) and one "Percent of Initial Note Principal
  Amount at Various ABS Percentages" table a class (caption row "Class X Notes", page continuations
  repeat it), ending in "Weighted Average Life (years) to Call / to Maturity" rows;
* the interest day counts (summary: "(i) in the case of the Class A-1 Notes: the actual number of
  days in the accrual period divided by 360; and (ii) in the case of the other classes of notes: 30
  ... divided by 360"), the reserve deposit ("0.25% of the initial pool balance" / "of the (net)
  pool balance as of the cut-off date"), the clean-up call ("10% or less of the net pool balance of
  the receivables as of the cut-off date") and the glossary's Targeted Overcollateralization Amount.

Every USAA deal's Targeted Overcollateralization Amount is "the greater of (a) [the result of (i)]
1.50% of the Net Pool Balance on such Payment Date [minus (ii)] / [, less] the Specified Reserve
Account Balance and (b) 0.75% of the Net Pool Balance as of the Cut-off Date": a share of the
current pool MINUS the reserve requirement, with a floor: `oc_minus_reserve` (FACTS.md;
builder-queue/oc-target-minus-reserve.md) with oc_target_pct, reserve_pct_cutoff, oc_floor_pct_cutoff.

    python auto_parse_usaa.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

CLS = r"([A-Z](?:[-‑]\d+)?)"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑]", "", s.upper())


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").replace(" ", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def next_month(iso: str) -> str:
    d = dt.date.fromisoformat(iso)
    y, m = divmod(d.year * 12 + d.month, 12)
    return f"{y:04d}-{m + 1:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # Word page-number field codes (2014-1 .. 2016-1: "Field: Page; Sequence: 2; Value: 41", "S- 42",
    # "Field: /Page") and running page numbers / "Table of Contents" can fall inside a sentence.
    T = re.sub(r"\n(?:(?:S-\s?)?Field:[^\n]*|S-\s?\d+|\d{1,3}|Table of Contents)(?=\n)", "", doc.text)
    T = re.sub(r"\n(?:S-\s?)?Field:[^\n]*", "", T)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"USAA Auto Owner Trust (\d{4})-(\d+)", T)
        put("name", f"USAA Auto Owner Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"USAOT-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "usaa", "cover")

    # The ABS Tables' assumptions: from their introduction to the first decrement table.
    i = T.find("The ABS Tables assume that")
    j = T.find("Percent of Initial Note Principal Amount at Various ABS Percentages", i) if i >= 0 else -1
    ex = T[i:j] if 0 <= i < j else ""

    with reading("abs_from_origination"):
        find(r"\"\s*ABS\s*\"\s*\)?,? represents an assumed rate of prepayment each month relative to the original "
             r"number of receivables", T).group(0)
        put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("cutoff"):
        m = find(r"The pools have an assumed cut-off date of " + DATE, ex)
        put("cutoff", to_date(m), "ABS Tables: the pools' assumed cut-off date")

    with reading("closing"):
        m = find(r"the closing date is " + DATE, ex)
        put("closing", to_date(m), "assumption: the closing date")

    with reading("pay_day / first_dist"):
        m = find(r"each payment date is assumed to be the (\d{1,2})\s?(?:st|nd|rd|th) day of the applicable month", ex)
        day = int(m.group(1))
        mm = find(r"The first payment date will be " + DATE, T)
        put("pay_day", day, "assumption: each payment date is assumed to be the Nth day")
        # The tables assume the nominal day (2014-1: first payment date March 17, 2014; assumed the 15th).
        put("first_dist", dt.date(int(mm.group(3)), MONTHS[mm.group(1).lower()], day).isoformat(),
            "summary: first payment date (month), assumption: payment day")

    with reading("cleanup_pct"):
        m = find(r"declined to " + PCT + r" or less of the net pool balance of the receivables as of the cut-?off date", T)
        put("cleanup_pct", float(m.group(1)), "summary: optional prepayment (clean-up call)")

    with reading("servicing_pct"):
        m = find(r"the servicing fee for any payment date will be an amount equal to the product of \(i\) one-twelfth(.{0,400}?)"
                 r",?\s*\(ii\) " + PCT + r" and \(iii\) the net pool balance", ex)
        put("servicing_pct", float(m.group(2)), "assumption: servicing fee")
        # 2017-1 on: the bullet runs over a page ("... number of days from but" / "59" / "not including ...").
        frac = re.sub(r"\s+", " ", m.group(1))
        if re.search(r"in the case of the first payment date, a fraction, the numerator of which is the number of days "
                     r"from but not including the Cut-?off Date to and including the last day of the first Collection Period",
                     frac, re.I):
            cp = find(r"\"\s*Collection Period\s*\"\s*means, with respect to the first payment date, the period from the "
                      r"Cut-?off Date to and including " + DATE, T)
            cut = dt.date.fromisoformat(f["cutoff"])
            days = (dt.date.fromisoformat(to_date(cp)) - cut).days
            put("first_period_servicing_days", days,
                "assumption: servicing fee, first payment date (days from the cut-off to the first Collection Period's end)")
        elif frac.strip(" ,"):
            refuse.append("servicing fee assumption this parser does not read")
        # The bullets name the servicing fee alone; the trustees' fees are paid after principal.
        others = re.findall(r"\b(?:fees?|expenses?)\b", ex.replace(m.group(0), ""), re.I)
        if not others:
            put("other_fees", 0, "assumptions name only the servicing fee")

    with reading("classes"):
        # Assumed coupon rates: "Class A-1 Notes, 2.36845%, Class A-2 Notes, 2.55%, ... and Class B Notes, 2.65%".
        m = find(r"interest accrues on the notes at the following per annum coupon rates:([^\n]*)", ex)
        rates = {cls_name(c): float(r) for c, r in re.findall(r"Class " + CLS + r" [Nn]otes,\s*" + PCT, m.group(1))}
        if not find(r"the initial principal amount (?:issued )?of each class of notes is equal to the initial principal "
                    r"amount set forth on the front cover", ex):
            raise ValueError("ABS Tables do not assume the cover's class sizes")
        bal: dict[str, float] = {}
        for b in doc.blocks:
            if b[0] != "t" or bal:
                continue
            rows = b[1]
            for k, r in enumerate(rows):
                names = [cls_name(x.group(1)) for x in (re.fullmatch(r"Class " + CLS + r" Notes", c.strip()) for c in r) if x]
                if len(names) < 2:
                    continue
                pr = next((x for x in rows[k + 1:k + 3] if re.match(r"Principal Amount(?: Issued)?$", x[0].strip())), None)
                if pr is None:
                    continue
                vals = [cell_num(c) for c in pr[1:]]
                if len(vals) != len(names) or None in vals:
                    raise ValueError("cover principal row does not match its class row")
                bal = dict(zip(names, vals))
                break
        days = {}
        m = find(r"in the case of (the Class [^:]{0,80}?): the actual number of days in the accrual period divided by 360; "
                 r"and \(ii\) in the case of the other classes of notes: 30", T)
        for c in re.findall(r"Class " + CLS + r" Notes", m.group(1)):
            days[cls_name(c)] = "Actual/360"
        if set(rates) != set(bal):
            raise ValueError(f"assumed rates {sorted(rates)} vs cover classes {sorted(bal)}")
        classes = []
        for c in bal:  # cover order = priority (A-1, A-2, A-3, A-4, B)
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": days.get(c, "30/360")}
            if c.startswith("A"):
                e["interest_group"] = "A"  # "to the Class A Noteholders, ratably, the accrued Class A Note interest"
            classes.append(e)
        put("classes", classes, "cover principal amounts; ABS Tables' assumed coupon rates; summary day counts")

    with reading("reserve_pct_cutoff"):
        m = find(r"deposit " + MONEY + r" into the reserve account \(" + PCT +
                 r" of the (?:initial pool balance|(?:net )?pool balance as of the cut-?off date)", T)
        put("reserve_pct_cutoff", float(m.group(2)), "summary: reserve account deposit (specified reserve account balance)")

    with reading("oc_target_pct"):
        m = find(r"\"\s*Targeted Overcollateralization Amount\s*\"\s*means, with respect to any payment date, the greater of "
                 r"\(a\) (?:the result of \(i\) )?" + PCT + r" of the Net Pool Balance on such Payment Date,?\s*"
                 r"(?:minus \(ii\)|less) the Specified Reserve Account Balance and \(b\) " + PCT +
                 r" of the Net Pool Balance as of the Cut-?off Date", T)
        put("oc_target_pct", float(m.group(1)), "glossary: Targeted Overcollateralization Amount (a)(i)")
        put("oc_floor_pct_cutoff", float(m.group(2)), "glossary: Targeted Overcollateralization Amount (b)")
        # (a) is the share MINUS the Specified Reserve Account Balance (a fixed reserve_pct_cutoff
        # of the cut-off pool), (b) its least: FACTS.md oc_minus_reserve.
        put("oc_minus_reserve", True, "glossary: Targeted Overcollateralization Amount (a)(i) minus (ii) the "
                                      "Specified Reserve Account Balance")

    with reading("replines"):
        lines: list = []
        for b in doc.blocks:
            if b[0] != "t" or lines:
                continue
            head = " ".join(b[1][0])
            if not (re.match(r"Pool\b", head) and "Aggregate Principal Balance" in head and "Remaining Term" in head):
                continue
            first = next_month(f["cutoff"])
            for r in b[1][1:]:
                if not re.fullmatch(r"\d+", r[0].strip()):
                    if re.match(r"Total", r[0]) and len(r) > 1:
                        tot = cell_num(r[1])
                        if tot is None or abs(tot - sum(x[0] for x in lines)) > 0.005:
                            refuse.append("hypothetical pools do not add to their printed total")
                    continue
                v = [cell_num(c) for c in r[1:5]]
                if len(r) < 5 or None in v:
                    raise ValueError(f"hypothetical pool {r[0]} unreadable")
                if v[0] > 0:
                    lines.append([v[0], v[1], first, int(v[2]), int(v[3])])
        if not lines:
            raise ValueError("no hypothetical pool table")
        m = find(r"the receivables have an initial aggregate principal balance of " + MONEY, ex)
        if m and abs(num(m.group(1)) - sum(x[0] for x in lines)) > 0.005:
            refuse.append("hypothetical pools do not add to the assumed initial aggregate principal balance")
        put("replines", lines, "hypothetical pools (first scheduled payment the month after the pools' cut-off)")

    with reading("abs / wal"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in doc.blocks:
            if b[0] == "p":
                mm = re.fullmatch(r"Class " + CLS + r" Notes", b[1].strip())
                if mm:
                    cur = cls_name(mm.group(1))
                continue
            for r in b[1]:
                mm = re.fullmatch(r"Class " + CLS + r" Notes", r[0].strip()) if len(r) == 1 else None
                if mm:
                    cur = cls_name(mm.group(1))
                    continue
                if not cur:
                    continue
                if re.match(r"Payment Date$", r[0].strip()) and len(r) > 1:
                    sp = [cell_num(x) for x in r[1:]]
                    if None not in sp:
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {cur} table prints other ABS speeds")
                elif re.match(r"Weighted Average Life \(years\) to Call", r[0], re.I):
                    wal_call[cur] = [cell_num(x) for x in r[1:]]
                elif re.match(r"Weighted Average Life \(years\) to Maturity", r[0], re.I):
                    wal_mat[cur] = [cell_num(x) for x in r[1:]]
                    cur = None  # the class's table ends with its WAL rows
                elif re.match(r"Weighted Average Life \(years\)\s*(?:\(\d\))*$", r[0].strip(), re.I):
                    # 2012-1: classes paid before the call print one row, "Weighted Average Life
                    # (years) (1)", under the assumption "except as otherwise specified in the ABS
                    # Tables, the servicer does not exercise its option to purchase": to maturity.
                    wal_mat[cur] = [cell_num(x) for x in r[1:]]
                    cur = None
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: Weighted Average Life (years) to Call")
        put("wal_maturity", wal_mat, "decrement tables: Weighted Average Life (years) to Maturity")
        names = [c["name"] for c in f.get("classes", [])]
        if names and sorted(set(wal_call) | set(wal_mat)) != sorted(names):
            refuse.append(f"WAL tables for {sorted(set(wal_call) | set(wal_mat))}, classes {sorted(names)}")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
