#!/usr/bin/env python3
"""Read a Honda Auto Receivables Owner Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Honda Auto Receivables 2026-3 Owner Trust template (the 2013-2026 deals print the
same sections):

* the cover's class table ("Initial Principal Amount ; ... ; Interest Rate ; Final Scheduled Payment
  Date"), the summary's Relevant Dates (Closing Date, Cutoff Date, Payment Dates and the first one),
  its Optional Redemption ("declines to 10% or less of the initial pool balance"), its Servicing
  Fee (1.00% per annum, one-sixth of it for the first collection period) and the glossary's
  Specified Reserve Fund Balance (0.25% of the Initial Pool Balance);
* "Weighted Average Life of the Notes": the ABS definition (on the original number of
  receivables), the ABS Tables' bullets (payment day, cutoff date of the hypothetical pools, day
  counts), the hypothetical pools (Pool / Aggregate Principal Balance / Weighted Average APR /
  Remaining Term / Age / Original Term) and one "Percentage of Initial Class X Note Principal at
  Various ABS Percentages" table a class, ending in "Weighted Average Life To Maturity" and
  "... To Call" rows.

Structure, as the prospectus states it (and how it maps to the builder's facts):

* principal of the notes is the Noteholders' Percentage (100% until the notes are paid in full) of
  the Principal Distributable Amount, the decline of the pool; the certificates take principal only
  after the notes are paid; excess interest goes to the depositor. There is no overcollateralization
  share and no turbo: the notes' cover is the Initial Certificate Balance in dollars for life. That
  is `oc_target_pct` 0 with `oc_floor_amt` = the Initial Certificate Balance. (A target of 0 with no
  floor lets the engine release that cover at the tail: HAROT-2025-1's A-4 to maturity ran 0.4
  years long.)
* the yield supplement ACCOUNT (cash deposited at closing, drawn to bring discount receivables'
  interest up to the Required Rate) only adds interest; it is not an overcollateralization amount,
  so it gives no `ysoc`.

    python auto_parse_honda.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed (`_unread` says why).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2, A-2a, A-2b, A-3, A-4 (hyphens may be non-breaking).
CLS = r"([A-Z](?:[-‑]\d+[a-z]?)?)"
# A page break inside a sentence once the Field lines are gone: the bare page number ("notes 14 has").
PAGE_GAP = r"\s+(?:\d{1,3}\s+)?"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑\s]", "", s).upper()


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def parse(html: str) -> dict:
    doc = Doc(html)
    # Word page-number field codes ("Field: Page; Sequence: 15; ...") are lines of their own,
    # sometimes inside a sentence that runs across the page.
    # Older filings print "S- Field: Sequence; ..." (the S- page prefix).
    T = re.sub(r"\n(?:(?:-|S-)? ?Field:[^\n]*\n)+", " ", doc.text)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Honda Auto Receivables (\d{4})-(\d+) Owner Trust", T)
        put("name", f"Honda Auto Receivables {m.group(1)}-{m.group(2)} Owner Trust", "cover")
        put("deal_id", f"HAROT-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "honda", "cover")

    # The ABS Tables' assumptions: from "The ABS Tables assume" to the first decrement table.
    i = T.find("ABS Tables assume")
    j = T.find("Percentage of Initial Class", i) if i >= 0 else -1
    ex = T[i:j] if 0 <= i < j else ""

    with reading("abs_from_origination"):
        m = find(r"Absolute Prepayment Model[^.]{0,40}?represents an assumed rate of prepayment each month "
                 r"relative to the original number of receivables", T)
        if not m:
            raise ValueError("the ABS definition is unread")
        put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("cutoff"):
        m = (find(r"hypothetical pools each have a cut-?off date (?:as )?of (?:the (opening|close) of business on )?" + DATE, ex)
             or find(r"cut-?off date for the receivables[^.]{0,80}? is (?:the (opening|close) of business on )?" + DATE, T))
        put("cutoff", to_date(re.search(DATE, m.group(0))), "ABS Tables assumption / summary: cutoff date")
        # A bare date: the trust takes collections from that day on ("commencing on ... the cutoff
        # date" for the first collection period), i.e. its opening of business.
        cut_open = (m.group(1) or "opening").lower() == "opening"
        if not m.group(1) and not find(r"first collection period, the cut-?off date\)", T):
            raise ValueError("a bare cutoff date without the collection period sentence")

    with reading("closing"):
        m = (find(r"Closing Date\s*;\s*Expected to be (?:on or about )?" + DATE, T)
             or find(r"on or about " + DATE + r"\s*\(which we refer to in this prospectus as the \"\s*Closing Date", T))
        put("closing", to_date(m), "summary: Relevant Dates, Closing Date")

    with reading("first_dist"):
        m = find(r"The first payment date (?:is|will be) " + DATE, T)
        put("first_dist", to_date(m), "summary: Payment Dates")
    with reading("pay_day"):
        m = find(r"each such date is assumed to be the (\d{1,2})\s?(?:st|nd|rd|th) day of each applicable month", ex)
        put("pay_day", int(m.group(1)), "ABS Tables assumption: Payment Dates")

    with reading("servicing_pct"):
        m = find(r"servicing fee rate equal to " + PCT + r" per annum(?: \(or in the case of the first collection period, "
                 r"the servicing fee rate is equal to one-(sixth|twelfth) of " + PCT + r"\))?", T)
        put("servicing_pct", float(m.group(1)), "summary: Servicing Fee")
        if m.group(2) not in (None, "sixth", "twelfth"):
            raise ValueError("first-period servicing fee unread")
        if m.group(2) == "sixth":
            # One-sixth of the annual rate for the first collection period (cutoff to the month
            # before the first payment date: two months), i.e. 60/360.
            put("first_period_servicing_days", 60, "summary: Servicing Fee, first collection period one-sixth")
    with reading("other_fees"):
        # The ABS Tables' bullets name no fee; the trustees' and the asset representations
        # reviewer's fees are paid by the administrator and the sponsor.
        if re.search(r"\b(?:fees?|expenses?)\b", ex, re.I):
            raise ValueError("the ABS Tables' assumptions name a fee")
        if not find(r"trustee fees[^.]{0,120}?will be paid directly by the administrator", T):
            raise ValueError("no statement that the administrator pays the trustee fees")
        put("other_fees", 0, "ABS Tables name no fee; trustee fees paid directly by the administrator")

    with reading("reserve_pct_cutoff"):
        m = find(r"\"\s*Specified Reserve Fund Balance\s*\"\s*means(?:[^.]|\.\d){0,120}?with respect to any Payment Date, "
                 r"an amount (?:equal to |approximately )*" + PCT + r" of the Initial Pool Balance", T)
        put("reserve_pct_cutoff", float(m.group(1)), "glossary: Specified Reserve Fund Balance")

    with reading("cleanup_pct"):
        m = find(r"(?:purchasing|by means of a purchase of) all remaining receivables when the outstanding aggregate principal balance of the "
                 r"receivables declines to " + PCT + r" or less of the initial (?:pool balance|aggregate principal "
                 r"balance of the receivables as of the cutoff date)", T)
        put("cleanup_pct", float(m.group(1)), "summary: Optional Redemption")

    with reading("oc_target_pct"):
        # No overcollateralization target: principal is the pool decline (Noteholders'
        # Percentage 100%), the certificates wait for the notes, excess interest goes out.
        # The sentence may run across a page (2026-4: "... of the notes 14 has been
        # paid in full"): the page-number block between the words is skipped.
        a = find(r"noteholders' percentage of the principal distributable amount will equal 100% until the "
                 r"aggregate principal amount of the notes" + PAGE_GAP + r"has been paid in full", T)
        b = find(r"depositor is entitled to receive payments of interest collected on the receivables which are "
                 r"not used by the trust to make other required payments", T)
        if not (a and b):
            raise ValueError("the Noteholders' Percentage / excess interest sentences are unread")
        if find(r"overcollateralization (?:target|amount)", T):
            raise ValueError("the document names an overcollateralization target")
        # The certificates (pool less notes) are paid only after the notes: the notes' cover is
        # the Initial Certificate Balance in dollars for life, never released.
        # (a page break, with its page number, can fall inside the sentence: "as of 40 the Closing Date")
        c = (find(r"capitalized with an amount equal to the certificate balance as of\s(?:\d{1,3}\s)?the Closing Date, "
                  r"(?:which will )?equal(?: to)? " + MONEY, T)
             or find(r"certificates will have an initial principal amount of " + MONEY, T))
        put("oc_target_pct", 0.0, "no OC share: notes take 100% of the pool decline, excess interest to the depositor")
        put("oc_floor_amt", num(c.group(1)), "Initial Certificate Balance: certificates paid only after the notes")

    # Day counts.
    days: dict[str, str] = {}
    with reading("day counts"):
        m = find(r"the (class [^.]{0,120}?) accrue interest on an actual/360 basis and the (class [^.]{0,160}?) "
                 r"accrue interest on a 30/360 basis", ex)
        # "the class A-1 notes and class A-2b notes" or "the class A-2, class A-3 and class A-4 notes"
        for c in re.findall(r"class " + CLS + r"(?= notes|,| and)", m.group(1), re.I):
            days[cls_name(c)] = "Actual/360"
        for c in re.findall(r"class " + CLS + r"(?= notes|,| and)", m.group(2), re.I):
            days[cls_name(c)] = "30/360"

    # Classes: the cover table.
    with reading("classes"):
        classes = []
        tab = next(b[1] for b in doc.blocks if b[0] == "t" and b[1] and
                   any("Initial Principal Amount" in c for c in b[1][0]) and any("Interest Rate" in c for c in b[1][0]))
        head = tab[0]
        k_rate = next(k for k, c in enumerate(head) if "Interest Rate" in c)
        for r in tab[1:]:
            mm = re.fullmatch(r"Class " + CLS + r" Notes(?:\s*\(\d\))?", r[0])
            if not mm:
                continue
            name = cls_name(mm.group(1))
            # Cells: name, then the header's columns (the header has no cell over the names).
            cells = r[1:]
            bal = cell_num(cells[0])
            rate_cell = cells[k_rate] if k_rate < len(cells) else ""
            rate = cell_num(rate_cell)
            if bal is None:
                raise ValueError(f"class {name} balance unread")
            if name not in days:
                raise ValueError(f"class {name} day count unread")
            if rate is None:
                # A floater: "SOFR Rate + 0.32%" on the cover. The ABS Tables assume no SOFR level
                # ("Prospective investors must make an independent decision as to the appropriate SOFR
                # Rate assumptions"), so the class states index + spread and no rate (FACTS.md
                # classes[].rate_index). The tables are coupon-independent here: the notes take 100% of
                # the pool decline, excess interest goes to the depositor (no turbo).
                fm = re.fullmatch(r"SOFR Rate\s*\+\s*(\d+(?:\.\d+)?)\s*%", rate_cell.strip())
                if not fm:
                    refuse.append(f"class {name} pays a rate the parser does not read ({rate_cell})")
                    continue
                # "SOFR Rate" = Compounded SOFR = "the applicable compounded average of SOFR for a
                # tenor of 30 days" (The Notes-Calculation of Floating Rate Interest) -> Sofr30Avg.
                if not find(r"Compounded SOFR\W+with respect to any U\.S\. Government Securities Business Day,\s+"
                            r"shall mean:\s+\(1\)\s+the applicable compounded average of SOFR for a tenor of 30 days", T):
                    refuse.append(f"class {name}: the SOFR Rate's tenor (30-day Average SOFR) is unread")
                    continue
                e = {"name": name, "balance": bal, "rate_index": "Sofr30Avg", "spread": float(fm.group(1)),
                     "dayCount": days[name], "interest_group": "A"}
                # "If the sum of the SOFR Rate + 0.32% for any interest period is less than 0.00%, then
                # the interest rate ... will be deemed to be 0.00%."
                if find(r"is less than 0\.00% for any interest period, then the interest rate for the "
                        r"(?:class A-2b|floating rate) notes for such interest period will be (?:deemed to be )?0\.00%", T):
                    e["floor"] = 0.0
            else:
                e = {"name": name, "balance": bal, "rate": rate, "dayCount": days[name], "interest_group": "A"}
            g = re.fullmatch(r"(A\d)[A-Z]", name)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        if any("principal_group" in c for c in classes) and not find(
                r"Principal payments made to the class A-2 notes will be made pro rata among the class A-2a notes "
                r"and the class A-2b notes", T):
            refuse.append("a split Class A-2 without the pro rata principal sentence")
        if not find(r"Each class of notes will be entitled to interest at the same level of priority", T):
            raise ValueError("the interest pro rata sentence is unread")
        put("classes", classes, "cover class table; day counts from the ABS Tables; interest pro rata; A-2a/A-2b principal pro rata")

    # Hypothetical pools. Each scheduled payment falls on the last day of the month; a cutoff at the
    # opening of business on the 1st makes that month the first payment month.
    with reading("replines"):
        if not find(r"each scheduled monthly payment on each Receivable is scheduled to be made and is made on the "
                    r"last day of each month", ex):
            raise ValueError("the scheduled payment day is unread")
        cy, cm = map(int, f["cutoff"][:7].split("-"))
        cd = int(f["cutoff"][8:])
        if cut_open and cd == 1:
            fp = f"{cy:04d}-{cm:02d}"
        elif not cut_open and dt.date.fromisoformat(f["cutoff"]).month != (dt.date.fromisoformat(f["cutoff"]) + dt.timedelta(days=1)).month:
            ny, nm = (cy + cm // 12, cm % 12 + 1)
            fp = f"{ny:04d}-{nm:02d}"
        else:
            raise ValueError("cutoff mid-month: first payment month not stated")
        tab = next(b[1] for b in doc.blocks if b[0] == "t" and b[1] and
                   re.match(r"Pool", b[1][0][0]) and "Aggregate Principal Balance" in " ".join(b[1][0]))
        head = [c.lower() for c in tab[0]]
        col = lambda word: next(k for k, c in enumerate(head) if word in c)
        kb, ka, kr, kg, ko = col("principal balance"), col("apr"), col("remaining"), col("average age"), col("original")
        lines, total = [], None
        for r in tab[1:]:
            if re.match(r"Total", r[0], re.I):
                total = cell_num(r[1])
                continue
            if not re.fullmatch(r"\d+", r[0]):
                continue
            balv, apr, rem, age, orig = (cell_num(r[k]) for k in (kb, ka, kr, kg, ko))
            if None in (balv, apr, rem, orig):
                raise ValueError(f"hypothetical pool {r[0]} unreadable")
            if age is not None and int(orig) - int(rem) != int(age):
                refuse.append(f"hypothetical pool {r[0]}: original - remaining != age")
            lines.append([balv, apr, fp, int(orig), int(rem)])
        if total is not None and abs(total - sum(x[0] for x in lines)) > 0.005:
            refuse.append("hypothetical pools do not add to their printed total")
        put("replines", lines, f"hypothetical pools; first payment {fp} (last day of the month, cutoff {f['cutoff']})")

    # Decrement tables.
    with reading("decrement tables"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in doc.blocks:
            if b[0] == "p":
                mm = re.search(r"Percentage of Initial Class " + CLS + r" Note Principal at Various ABS Percentages", b[1])
                if mm:
                    cur = cls_name(mm.group(1))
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
                            refuse.append(f"Class {cur} table prints other ABS speeds")
                if re.match(r"Weighted Average Life To Call", r[0], re.I):
                    wal_call[cur] = [cell_num(x) for x in r[1:]]
                if re.match(r"Weighted Average Life To Maturity", r[0], re.I):
                    wal_mat[cur] = [cell_num(x) for x in r[1:]]
            if cur in wal_mat and cur in wal_call:
                cur = None
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: Weighted Average Life To Call")
        put("wal_maturity", wal_mat, "decrement tables: Weighted Average Life To Maturity")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
