#!/usr/bin/env python3
"""Read a Mercedes-Benz Auto Receivables Trust's (MBART) or Daimler Trucks Retail Trust's (DTRT)
facts off its 424(b) prospectus (EDGAR HTML). Deterministic: no model.

Written to the Mercedes-Benz Auto Receivables Trust 2026-1 template:

* the summary's class table ("Note Class | Initial Note Balance | Interest Rate Per Annum"), the
  cutoff date ("The cutoff date is the close of business on <date>"), the Optional Purchase Right
  ("... is 5% or less of the Cutoff Date Pool Balance");
* "Weighted Average Lives of the Notes": the ABS definition (relative to the original number of
  receivables), the ABS Tables' bullets (first scheduled payment month, the Payment Dates and the
  first one, the assumed note rates and day counts, the assumed A-2A/A-2B sizes, the purchase
  (closing) date, the Servicing Fee with its first-period 1/6, "all other fees and expenses are equal
  to zero", the reserve and the overcollateralization), the hypothetical pools ("Assumed
  Characteristics": balance, contract rate, original and remaining term) and the "Percent of
  Initial Note Principal Amount at Various ABS Percentages" tables, two classes side by side
  ("Class A-1 Notes ; Class A-2 Notes" over the two sets of speed columns);
* the glossary: "Reserve Fund Required Amount" (at least $x, i.e. y% of the Cutoff Date Adjusted Pool
  Balance), "Target Overcollateralization Amount" (x% of the Cutoff Date Adjusted Pool Balance) and
  the Yield Supplement Overcollateralization Amount schedule (Closing Date row first, may run over
  two tables).

    python auto_parse_mercedes.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed (`_unread` says why).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2A, A-2B, A-3, A-4, B.
CLS = r"([A-Z](?:-\d+[A-Za-z]?)?)"


def cls_name(s: str) -> str:
    return re.sub(r"-", "", s).upper()


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def hy(s: str) -> str:
    # Non-breaking hyphens; 2015-1 and earlier (prospectus supplement era) say "Distribution Date"
    # and "Issuing Entity" for the later "Payment Date" and "Issuer".
    s = s.replace("‑", "-").replace("‐", "-")
    return s.replace("Distribution Date", "Payment Date").replace("Issuing Entity", "Issuer")


def parse(html: str) -> dict:
    doc = Doc(html)
    blocks = [(k, hy(v) if k == "p" else [[hy(c) for c in r] for r in v]) for k, v in doc.blocks]
    T = hy(doc.text)
    # Page numbers on lines of their own and "Table of Contents" page furniture inside sentences.
    T = re.sub(r"\n(?:\d{1,3}|Table of Contents)\n", " ", T)
    T = re.sub(r"\n(?:\d{1,3}|Table of Contents)\n", " ", T)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"(Mercedes-Benz Auto Receivables Trust|Daimler Trucks Retail Trust) (\d{4})-(\d+)", T)
        pre = "MBART" if m.group(1).startswith("Mercedes") else "DTRT"
        put("name", f"{m.group(1)} {m.group(2)}-{m.group(3)}", "cover")
        put("deal_id", f"{pre}-{m.group(2)}-{m.group(3)}", "cover")
        put("shelf", pre.lower(), "cover")

    # Daimler Trucks Retail Trust: "The CPR Tables captioned "Percent of Initial Note Principal Amount
    # at Various CPR Percentages"", run on the actual receivables ("each scheduled monthly payment on
    # the Receivables is made on the actual payment date for each month and accrued interest is based
    # on actual/365"), whose 0% CPR cash flows are printed ("Receivables Pool - Scheduled Payments").
    cpr = bool(find(r"The CPR Tables captioned \"Percent of Initial Note Principal Amount at Various CPR Percentages\"", T))
    tb = "CPR" if cpr else "ABS"

    # The ABS (CPR) Tables' assumptions: from their introduction to the tables.
    i = T.find(f"The {tb} Tables captioned")
    j = T.find(f"Percent of Initial Note Principal Amount at Various {tb} Percentages", i + 100) if i >= 0 else -1
    ex = T[i:j] if 0 <= i < j else ""

    with reading("cutoff"):
        # 2015-1 and earlier: "The cutoff date with respect to the receivables transferred to the issuing
        # entity on the closing date will be the close of business on May 31, 2015."
        m = find(r"The cutoff date (?:with respect to the receivables transferred to the issuing entity on the closing "
                 r"date )?(?:is|will be) the close of business on " + DATE, T)
        put("cutoff", to_date(m), "summary: cutoff date")

    with reading("closing"):
        m = find(r"the Notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "assumption: the Notes are purchased on")

    with reading("first_dist"):
        # 2022-1 on: "... each Payment Date commencing June 15, 2026 (and each Payment Date is assumed to
        # be the 15th day ...)"; 2021-1 and earlier name no date there ("Distribution Date" to 2015).
        m = find(r"payments on the Notes are made on each (?:Payment|Distribution) Date(?: commencing " + DATE +
                 r")? \(and each (?:Payment|Distribution) Date is assumed to be the (\d{1,2})\s?(?:st|nd|rd|th) day "
                 r"of the applicable month\)", ex)
        put("pay_day", int(m.group(4)), "assumption: Payment Dates")
        if m.group(1):
            put("first_dist", to_date(m), "assumption: Payment Dates commencing")
        else:
            m = find(r"The first (?:payment|distribution) date (?:will be|is) " + DATE, T)
            put("first_dist", to_date(m), "summary: first payment date")

    with reading("first_payment_month"):
        # DTRT: "... is made on the actual payment date for each month and accrued interest is based on
        # actual/365, commencing March 2024".
        m = find(r"each scheduled monthly payment on the Receivables is made on the (?:last day of each month and each "
                 r"month has 30 days|actual payment date for each month and accrued interest is based on actual/365), "
                 r"commencing " + MON + r",? (\d{4})", ex)
        first_pay = month_key(m.group(1), m.group(2))

    with reading("cleanup_pct"):
        m = find(r"purchase all remaining Receivables from the Issuer on any Payment Date if the Pool Balance as of the "
                 r"close of business on the last day of the related Collection Period is " + PCT +
                 r" or less of the Cutoff Date Pool Balance", T)
        if m:
            put("cleanup_pct", float(m.group(1)), "Optional Purchase")
        else:
            # DTRT: "... on any Payment Date on which the Note Balance (of the Notes) is 5% or less of the
            # Initial Note Balance".
            m = find(r"purchase all remaining Receivables from the Issuer on any Payment Date on which the Note Balance "
                     r"(?:of the Notes )?is " + PCT + r" or less of the Initial Note Balance", T)
            put("cleanup_pct", float(m.group(1)), "Optional Purchase (on the notes)")
            put("cleanup_basis", "notes", "Optional Purchase: Note Balance x% or less of the Initial Note Balance")

    with reading("servicing_pct"):
        m = find(r"the Servicing Fee on each Payment Date equals the product of 1/12 of " + PCT +
                 r" \(or 1/(\d+) of " + PCT + r" in the case of the first Payment Date\)", ex)
        if float(m.group(3)) != float(m.group(1)):
            raise ValueError("first-period servicing rate differs from the rate")
        put("servicing_pct", float(m.group(1)), "assumption: Servicing Fee 1/12 of x%")
        put("first_period_servicing_days", int(360 / int(m.group(2))),
            f"assumption: first Payment Date Servicing Fee 1/{m.group(2)} (= {int(360 / int(m.group(2)))}/360)")

    with reading("other_fees"):
        # The Servicing Fee bullet ends "and all other fees and expenses are equal to zero"; 2018-1 on
        # also add "no expenses, fees or indemnified amounts are due or paid to either Trustee or the
        # Asset Representations Reviewer in any Collection Period".
        if not find(r"and all other fees and expenses are equal to zero", ex):
            raise ValueError("assumptions do not set other fees to zero")
        put("other_fees", 0, "assumption: all other fees and expenses are equal to zero")

    if cpr:
        with reading("prepay_model"):
            # "the Receivables prepay in full at the specified CPR during each Collection Period".
            if not find(r"the Receivables prepay in full at the specified CPR during each Collection Period", ex):
                raise ValueError("CPR assumption not the flat full-prepayment form")
            put("prepay_model", "CPR", "assumption: the Receivables prepay in full at the specified CPR")

    with reading("abs_from_origination"):
        if cpr:
            f["_found"]["abs_note"] = "CPR tables: no ABS definition (prepay_model CPR)"
        else:
            if not find(r"\"ABS(?:,\"|\",) represents an assumed rate of prepayment each month relative to the original "
                        r"number of receivables", T):
                raise ValueError("ABS definition not found")
            put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("classes"):
        # "(1) Class A-1 Notes is 0.00%, ..." or "(i) Class A-1 Notes is 0.00 % , ..." (2023-1).
        m = find(r"the interest rate on the (\((?:\d|[ivx]+)\) Class .*?);", ex)
        rates, days = {}, {}
        for mm in re.finditer(r"Class " + CLS + r" Notes is " + PCT + r"(?: based on an? (actual/360|30/360) day count)?",
                              m.group(1)):
            c = cls_name(mm.group(1))
            rates[c] = float(mm.group(2))
            if mm.group(3):
                days[c] = "Actual/360" if mm.group(3).lower().startswith("actual") else "30/360"
        # 2016-1 and earlier: "the Class A-1 Notes accrue interest on an actual/360 basis and the Class
        # A-2A Notes, Class A-3 Notes and the Class A-4 Notes accrue interest on a 30/360 basis".
        for mm in re.finditer(r"((?:the )?Class [^;]*?) accrues? interest on an? (actual/360|30/360) basis", ex, re.I):
            for c in re.findall(r"Class " + CLS + r" Notes", mm.group(1)):
                days.setdefault(cls_name(c), "Actual/360" if mm.group(2).lower().startswith("actual") else "30/360")
        bal: dict[str, float] = {}
        for k, rows in blocks:
            if k != "t" or not rows or not (rows[0] and re.match(r"Note Class", rows[0][0])
                                            and re.search(r"Initial Note Balance|Aggregate Principal Amount",
                                                          rows[0][1] if len(rows[0]) > 1 else "")):
                continue
            for r in rows[1:]:
                # One class a row, or two in one row ("A-2A A-2B ; $244,500,000 $244,500,000").
                names_ = r[0].split()
                vals = re.findall(r"\$?\s*([\d,]+(?:\.\d+)?)", r[1]) if len(r) > 1 else []
                if (names_ and all(re.fullmatch(CLS, x) for x in names_) and len(vals) == len(names_)):
                    for x, v in zip(names_, vals):
                        bal.setdefault(cls_name(x), num(v))
            break
        mm = find(r"except for the Class A-2 Notes for which it is assumed that " + MONEY +
                  r" initial principal amount of Class A-2A Notes and " + MONEY +
                  r" initial principal amount of Class A-2B Notes are issued", ex)
        if mm:
            bal["A2A"], bal["A2B"] = num(mm.group(1)), num(mm.group(2))
            f["_found"]["classes_note"] = "ABS Tables assume an A-2A/A-2B split that differs from the cover"
        # 2016-1 and earlier: "the initial principal amount of the Class A-1 Notes is $350,000,000 , the
        # initial principal amount of the Class A-2A Notes is $500,000,000, ...".
        for mm in re.finditer(r"the initial principal amount of the Class " + CLS + r" Notes is " + MONEY, ex):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
            f["_found"]["classes_note"] = "class sizes from the ABS Tables' assumptions"
        order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
        classes = []
        for c in sorted(rates, key=order):
            dc = days.get(c)
            if dc is None:
                # Class A-1 (0.00%, "will not bear interest"; money-market style): Actual/360.
                if c == "A1":
                    dc = "Actual/360"
                else:
                    raise ValueError(f"no day count for Class {c}")
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": dc}
            if c.startswith("A"):
                e["interest_group"] = "A"  # "Interest payments on each class of notes will have the same priority"
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        # A group of one (2016-1 issues a Class A-2A and no A-2B) is no split.
        for e in classes:
            g = e.get("principal_group")
            if g and sum(1 for x in classes if x.get("principal_group") == g) < 2:
                del e["principal_group"]
        if any("principal_group" in c for c in classes) and not find(
                r"to the class A-2A notes and the class A-2B notes, pro rata", T):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        put("classes", classes, "summary class table / assumed sizes; assumed rates and day counts")

    with reading("ysoc"):
        if "Yield Supplement" not in T:
            # DTRT 2020-1: no yield supplement overcollateralization at all (OC on the Cutoff Date Pool Balance).
            raise ValueError("not printed: no yield supplement overcollateralization in this deal")
        ys = []
        for k, rows in blocks:
            if k != "t" or not rows or len(rows[0]) < 2:
                continue
            if not (re.match(r"Payment Date", rows[0][0]) and "Yield Supplement Overcollateralization Amount" in rows[0][1]):
                continue
            # One date/amount pair a row, or two side by side (DTRT: "Closing Date ; 38,548,423.47 ;
            # September 2027 ; 2,072,438.81"): read the left column set down, then the right.
            width = 2 if len(rows[0]) < 4 else 4
            for q in range(0, width, 2):
                for r in rows[1:]:
                    if len(r) < q + 2:
                        continue
                    v = cell_num(r[q + 1])
                    if v is None:
                        continue
                    if re.match(r"Closing Date", r[q]):
                        ys.append([f["closing"][:7], v])
                        continue
                    mm = re.match(MON + r"\s+(?:\d{1,2},\s*)?(\d{4})", r[q])  # "June 2026" / "August 15, 2015"
                    if mm:
                        ys.append([month_key(mm.group(1), mm.group(2)), v])
        if not ys:
            raise ValueError("no Yield Supplement Overcollateralization Amount schedule")
        ys.sort(key=lambda x: x[0])
        if len({x[0] for x in ys}) != len(ys):
            raise ValueError("Yield Supplement Overcollateralization Amount schedule repeats a month")
        if not find(r"\"\s*Required Rate\s*\" means " + PCT + r" per annum\.", T):
            raise ValueError("Required Rate not a single rate")
        put("ysoc", ys, "glossary: Yield Supplement Overcollateralization Amount schedule (first row: Closing Date)")

    if cpr:
        with reading("pool_cashflows"):
            # "Receivables Pool - Scheduled Payments (1)": "Period Number ; Period ; Principal ($) ;
            # Interest ($)" once or twice a row, possibly over several tables; "(1) Assumes CPR of 0%".
            if not find(r"Assumes CPR of 0%; payments are made as scheduled with no delinquencies or defaults", T):
                raise ValueError("scheduled payments table not stated at 0% CPR")
            per: dict[int, tuple] = {}
            for k, rows in blocks:
                if k != "t" or not rows or not rows[0] or rows[0][0] != "Period Number":
                    continue
                if rows[0][:4] != ["Period Number", "Period", "Principal ($)", "Interest ($)"] or len(rows[0]) % 4:
                    raise ValueError(f"scheduled payments header unread: {rows[0]}")
                for r in rows[1:]:
                    for q in range(0, len(r) - 3, 4):
                        if not re.fullmatch(r"\d+", r[q]):
                            continue
                        mm = re.fullmatch(MON + r"\s+(\d{4})", r[q + 1])
                        p, it = cell_num(r[q + 2]), cell_num(r[q + 3])
                        if not mm or p is None or it is None:
                            raise ValueError(f"scheduled payments period {r[q]} unreadable")
                        n = int(r[q])
                        if n in per:
                            raise ValueError(f"scheduled payments period {n} printed twice")
                        per[n] = (month_key(mm.group(1), mm.group(2)), p, it)
            if not per:
                raise ValueError("no Receivables Pool - Scheduled Payments table")
            ns = sorted(per)
            if ns != list(range(1, len(ns) + 1)):
                raise ValueError("scheduled payments periods not 1..n")
            for a, b in zip(ns, ns[1:]):
                ya, ma = map(int, per[a][0].split("-"))
                if per[b][0] != f"{ya + ma // 12:04d}-{ma % 12 + 1:02d}":
                    raise ValueError(f"scheduled payments period {b} is not the month after period {a}")
            first_month = per[1][0]
            if first_month != first_pay:
                # DTRT 2023-1: cutoff July 31, 2023, the CPR Tables' assumptions "commencing August 2023",
                # the table's period 1 labelled "September 2023". The tables are run on their stated
                # assumption; take it only when it is the month after the cutoff, else refuse.
                cy, cm = int(f["cutoff"][:4]), int(f["cutoff"][5:7])
                if first_pay != f"{cy + cm // 12:04d}-{cm % 12 + 1:02d}":
                    raise ValueError(f"scheduled payments start {first_month}, the assumptions commence {first_pay}")
                f["_found"]["pool_cashflows_note"] = (f"table labels period 1 {first_month}; the CPR Tables assume "
                                                      f"payments commencing {first_pay} (the month after the cutoff)")
                first_month = first_pay
            # "The aggregate principal balance of the receivables as of the cutoff date was $890,002,500"
            # ("The principal balance ..." in 2020-1).
            m = find(r"The (?:aggregate )?principal balance of the receivables as of the cutoff date was " + MONEY, T)
            pool = num(m.group(1))
            prin = [per[n][1] for n in ns]
            if abs(sum(prin) - pool) > 1.0:
                raise ValueError(f"scheduled principal sums to {sum(prin):,.2f}, the cutoff pool is {pool:,.2f}")
            put("pool_cashflows", {"first_month": first_month, "principal": prin, "interest": [per[n][2] for n in ns],
                                   "balance": pool, "age": 0},
                "Receivables Pool - Scheduled Payments (0% CPR); cutoff pool from the pool summary")

    with reading("replines"):
        if cpr:
            raise ValueError("not printed: CPR tables run on the actual receivables (pool_cashflows), no hypothetical pools")
        lines, total = [], None
        for k, rows in blocks:
            if k != "t" or lines:
                continue
            head = " ".join(rows[0])
            if not ("Pool" in head and "Aggregate Principal Balance" in head and "Original Term" in head):
                continue
            col = {}
            for n, h in enumerate(rows[0]):
                for key, rx in (("bal", r"Aggregate Principal Balance"), ("apr", r"Contract Rate"),
                                ("orig", r"Original Term"), ("rem", r"^(?!.*Original).*Term to Maturity")):
                    if re.search(rx, h):
                        col[key] = n
            if len(col) != 4:
                raise ValueError(f"hypothetical pool header unread: {head}")
            for r in rows[1:]:
                if len(r) == 1 and cell_num(r[0]) is not None:
                    total = cell_num(r[0])
                    continue
                if len(r) < 5 or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, orig, rem = (cell_num(r[col[k]]) for k in ("bal", "apr", "orig", "rem"))
                if None in (balv, apr, orig, rem):
                    raise ValueError(f"hypothetical pool {r[0]} unreadable")
                lines.append([balv, apr, first_pay, int(orig), int(rem)])
        if not lines:
            raise ValueError("no hypothetical pool table")
        if total is not None and abs(total - sum(x[0] for x in lines)) > 0.005:
            refuse.append("hypothetical pools do not add to their printed total")
        put("replines", lines, "Assumed Characteristics: hypothetical pools (first payment month from the assumptions)")

    with reading("reserve_pct_cutoff"):
        pool = f["pool_cashflows"]["balance"] if cpr else sum(x[0] for x in f["replines"])
        # "means, for (1) any Payment Date on which the Note Balance is greater than $0, at least
        # $3,476,595.17 ( i.e. , at least 0.25% of the Cutoff Date Adjusted Pool Balance)"; "(i) for any
        # ..., $4,057,697.40 ( i.e. , 0.25% ...)" (2021-1); no dollar amount in 2016-1 and earlier.
        m = find(r"\"\s*Reserve Fund Required Amount\s*\" means, (?:for )?\((?:1|i)\) (?:for )?any Payment Date on which "
                 r"the Note Balance is greater than \$0, (?:at least )?" + MONEY + r" \(\s*i\.e\.\s*,\s*(?:at least )?" + PCT +
                 r" of the Cutoff Date Adjusted Pool Balance\)", T)
        if m:
            put("reserve_pct_cutoff", num(m.group(1)) / pool * 100,
                f"glossary: Reserve Fund Required Amount ${m.group(1)} ({m.group(2)}% of the Cutoff Date Adjusted Pool "
                "Balance), re-based on the cutoff pool")
        elif find(r"the initial amount on deposit in the Reserve Fund is " + MONEY, ex):
            # 2015-1 and earlier: "the initial amount on deposit in the Reserve Fund is $3,860,470.21".
            m = find(r"the initial amount on deposit in the Reserve Fund is " + MONEY, ex)
            put("reserve_pct_cutoff", num(m.group(1)) / pool * 100,
                f"assumption: Reserve Fund ${m.group(1)}, re-based on the cutoff pool")
        else:
            m = find(r"the initial amount on deposit in the Reserve Fund is " + PCT + r" of the Cutoff Date Adjusted Pool Balance", ex)
            pct = float(m.group(1))
            adj = pool - f["ysoc"][0][1]
            put("reserve_pct_cutoff", pct * adj / pool,
                f"assumption: Reserve Fund {pct}% of the Cutoff Date Adjusted Pool Balance (re-based on the pool)")

    with reading("oc_target_pct"):
        # DTRT 2020-1 (no YSOC): "... 8.60% of the Cutoff Date Pool Balance."
        m = find(r"\"\s*Target Overcollateralization Amount\s*\" means, with respect to any Payment Date, " + PCT +
                 r" of the Cutoff Date (Adjusted )?Pool Balance\.", T)
        if bool(m.group(2)) != ("ysoc" in f):
            raise ValueError("Target Overcollateralization base and the YSOC schedule disagree")
        put("oc_target_pct", float(m.group(1)), "glossary: Target Overcollateralization Amount")
        put("oc_base", "initial", f"glossary: Target Overcollateralization Amount (Cutoff Date {m.group(2) or ''}Pool Balance)")

    with reading("wal"):
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for k, rows in blocks:
            if k != "t":
                continue
            for r in rows:
                # The class header row: "Class A-1 Notes ; Class A-2 Notes" (or one class).
                if all(re.fullmatch(r"Class " + CLS + r" Notes", c) for c in r):
                    cur = [cls_name(re.fullmatch(r"Class " + CLS + r" Notes", c).group(1)) for c in r]
                    continue
                if not cur:
                    continue

                def split(cells):
                    vals = [cell_num(x) for x in cells]
                    n = len(vals) // len(cur)
                    if n * len(cur) != len(vals):
                        raise ValueError(f"Class {'/'.join(cur)} table: {len(vals)} columns for {len(cur)} classes")
                    return [vals[q * n:(q + 1) * n] for q in range(len(cur))]

                if re.match(r"Payment Date", r[0]) and len(r) > 1:
                    if any(cell_num(x) is None for x in r[1:]):
                        continue  # not a decrement table's speed row
                    for sp in split(r[1:]):
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {'/'.join(cur)} table prints other ABS speeds")
                elif re.match(r"Weighted Average Life (?:\(years\) )?to Call", r[0], re.I):
                    for c, v in zip(cur, split(r[1:])):
                        wal_call[c] = v
                elif re.match(r"Weighted Average Life (?:\(years\) )?to Maturity", r[0], re.I):
                    for c, v in zip(cur, split(r[1:])):
                        wal_mat[c] = v
            if cur and all(c in wal_call and c in wal_mat for c in cur):
                cur = None
        # One "Class A-2 Notes" table for the pro rata A-2A and A-2B: each gets its WALs.
        for c in f.get("classes", []):
            g = c.get("principal_group") or (re.fullmatch(r"(A\d+)[A-Z]", c["name"]) or [None, None])[1]
            for w in (wal_call, wal_mat):
                if g and c["name"] not in w and g in w:
                    w[c["name"]] = w[g]
                    f["_found"]["wal_note"] = f"Class {g} table applied to each of its pro rata classes"
        names = {c["name"] for c in f.get("classes", [])}
        for w in (wal_call, wal_mat):
            for g in [x for x in w if x not in names]:
                del w[g]
        if speeds is None:
            raise ValueError("no decrement tables")
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
