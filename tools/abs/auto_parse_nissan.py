#!/usr/bin/env python3
"""Read a Nissan Auto Receivables Owner Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Nissan Auto Receivables 2026-B Owner Trust template:

* the cover's class table ("Initial Principal Amount ; Interest Rate ; Final Scheduled
  Distribution Date"), the summary's cut-off date ("collections on the receivables after the close
  of business on <date>, which is referred to as the cut-off date"), the pool's "aggregate initial
  principal balance", the initial overcollateralization in dollars, the reserve account, the YSOC
  amount as of the closing date and the optional purchase (5.00% of the cut-off pool);
* "Weighted Average Life of the Notes": the ABS definition (relative to the original number of
  receivables), the ABS Assumptions (payment dates and the first one, the hypothetical pools'
  cut-off date, day counts, assumed rates, assumed A-2a/A-2b sizes, purchase (closing) date,
  servicing rate, other fees $0, reserve initial funding), the hypothetical pools (balance, APR,
  remaining payments, age), the YSOC Amount Schedule (two column pairs, first row = Closing Date)
  and one "Percent of Initial Principal Amount of Class X Notes at Various ABS Percentages" table a
  class (the Class A-2 table gives both pro rata A-2 classes its WALs).

Nissan's principal: the Regular Allocation of Principal is the decline of the adjusted pool
balance (the notes keep the initial overcollateralization in dollars, no turbo): emitted as an OC
target of 0% with `oc_floor_amt` = the initial overcollateralization.

Older eras read by variants: 2025-A "(i)(x)" principal wording; 2024-B and earlier the
"noteholders' principal distributable amount" / "in an amount equal to the sum of (i) ..." form, the
reserve from the summary's deposit, no "other fees $0" (trustees paid by the administrator); 2019-B
an A-2a/A-2b split stated only in the assumptions; 2019-A and earlier a statistical cut-off (the
tables' pool = the hypothetical pools; OC and reserve from the assumptions); 2018-C and earlier a
second YSOC schedule in the risk-retention section (the tables use the one "utilized to calculate
the weighted average lives"); 2017-C closes in its first distribution's month; 2017-A and earlier
side-by-side decrement tables with the classes in a header row; 2016-A and earlier pools printed
with Original (not Age), no assumed rates (cover / summary rates; an unassumed LIBOR floater is
refused); 2015 and earlier the certificates' balance is the fixed cover ("No distributions on the
certificates will reduce the certificate balance until ... the notes ... zero").

    python auto_parse_nissan.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed (`_unread` says why).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2a, A-2b, A-3, A-4, B, C.
CLS = r"([A-Z](?:-\d+[a-z]?)?)"
# Decrement table captions: "Percent of Initial Principal Amount" (2017-A on), "Percent of Initial
# Note Balance" (2016-B/C), "Percent of Initial Note Principal Amount" (2016-A and earlier).
CAP = r"Percent of Initial (?:Principal Amount|Note Balance|Note Principal Amount)"


def cls_name(s: str) -> str:
    return re.sub(r"-", "", s).upper()


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def next_month(iso: str) -> str:
    y, m = int(iso[:4]), int(iso[5:7])
    y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return f"{y:04d}-{m:02d}"


def hy(s: str) -> str:
    return s.replace("‑", "-").replace("‐", "-")


def parse(html: str) -> dict:
    doc = Doc(html)
    blocks = [(k, hy(v) if k == "p" else [[hy(c) for c in r] for r in v]) for k, v in doc.blocks]
    T = hy(doc.text)
    # Page numbers and "Table of Contents" lines can fall inside a sentence.
    T = re.sub(r"\n(?:\d{1,3}|Table of Contents)(?=\n)", "", T)
    # One sentence can run over two blocks (a page break): match across them.
    W = T = re.sub(r"\s+", " ", T)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Nissan Auto Receivables (\d{4})-([A-Z0-9]+) Owner Trust", T)
        put("name", f"Nissan Auto Receivables {m.group(1)}-{m.group(2)} Owner Trust", "cover")
        put("deal_id", f"NAROT-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "nissan", "cover")

    # The ABS Assumptions: from the ABS Tables' introduction to the first decrement table.
    m = find(r"\(the \"\s*ABS Tables?\s*\"\)", T)
    i = m.end() if m else -1
    # The first decrement table's caption: "... Amount of Class A-1 Notes at ..." or (2017-A and
    # earlier) "... Amount at Various ABS Percentages".
    m = re.compile(CAP + r" (?:of Class|at Various)").search(T, i) if i >= 0 else None
    j = m.start() if m else -1
    ex = T[i:j] if 0 <= i < j else ""

    with reading("cutoff"):
        m = (find(r"(?:each hypothetical pool has|the hypothetical pools each have) an assumed cut-off date of " + DATE, ex)
             or find(r"collections on the receivables after the close of business on " + DATE +
                     r", which is referred to as the \"\s*cut-off date", T))
        put("cutoff", to_date(m), "ABS Assumptions: hypothetical pools' assumed cut-off date")

    with reading("closing"):
        m = find(r"the notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "ABS Assumptions: the notes are purchased on")

    with reading("first_dist"):
        m = find(r"payments are made on the notes on each distribution date \(and each such date is assumed to be the "
                 r"(\d{1,2})(?:st|nd|rd|th) day of each applicable month\)(?:,? commencing on " + DATE + ")?", ex)
        put("pay_day", int(m.group(1)), "ABS Assumptions: distribution dates")
        if m.group(2):
            put("first_dist", f"{int(m.group(4)):04d}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(3)):02d}",
                "ABS Assumptions: distribution dates commencing")
        else:
            # 2016-B and earlier: the assumptions name no first date; the cover / summary does.
            m = (find(r"The first distribution date (?:will be|is) " + DATE, T)
                 # 2015 and earlier: "... (each a "Distribution Date"), commencing May 15, 2015"
                 or find(r"\(each a \"\s*Distribution Date\s*\"\),? commencing " + DATE, T))
            put("first_dist", to_date(m), "cover / interest section: the first distribution date")

    with reading("cleanup_pct"):
        # "... the original aggregate principal balance declines to 5.00% or less of ..." (2026) /
        # "... the outstanding aggregate principal balance of the receivables, as of the last day of
        # the related collection period, declines to 5% or less of ..." (2025-A).
        m = find(r"principal balance(?: of the receivables, as of the last day of the related collection period,)? "
                 r"declines to " + PCT + r" or less of the original aggregate principal balance of the receivables "
                 r"on the cut-off date", T)
        put("cleanup_pct", float(m.group(1)), "summary: optional purchase")

    with reading("servicing_pct"):
        m = find(r"the Servicing Rate for each calendar month is equal to a rate of one-twelfth of " + PCT, ex)
        put("servicing_pct", float(m.group(1)), "ABS Assumptions: Servicing Rate")

    with reading("other_fees"):
        if find(r"all other fees are assumed to equal \$0", ex):
            put("other_fees", 0, "ABS Assumptions: all other fees are assumed to equal $0")
        else:
            # 2024-A and earlier: the assumptions name the servicing fee alone; the trustees are
            # paid by the administrator, the trust pays only unpaid fees after the notes ("Unpaid
            # indenture trustee fees ... Payable after payments of interest on and principal of the notes").
            asm = ex.split("The ABS Tables indicate")[0]  # the numbered assumptions only
            rest = re.sub(r"the Servicing Rate for each calendar month is equal to a rate of one-twelfth of [\d.]+\s*%(?: per annum)?"
                          r"(?: and the servicer has not collected any Supplemental Servicing Fee)?", "", asm, flags=re.I)
            if re.search(r"\bfees?\b|\bexpenses?\b", rest, re.I):
                raise ValueError("assumptions name a fee other than the servicing fee")
            if not (find(r"Unpaid indenture trustee fees(?: \(\d\))? ;[^|]*; Payable after payments of interest on and "
                         r"principal of the notes", T)
                    or find(r"The fees and expenses and indemnity payments of the Indenture Trustee due pursuant to the "
                            r"Indenture will be paid by the Administrator", T)):
                raise ValueError("trustee fees not stated as paid after the notes")
            put("other_fees", 0, "assumptions name only the servicing fee; trustee fees paid by the administrator "
                                 "(trust pays unpaid ones after the notes)")

    with reading("abs_from_origination"):
        if not find(r"\(\"\s*ABS\s*\"\),? represents an assumed rate of prepayment each month relative to the original "
                    r"number of receivables", T):
            raise ValueError("ABS definition not found")
        put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("classes"):
        rates: dict[str, float] = {}
        spreads: dict[str, float] = {}
        m = find(r"interest accrues on (the Class .*?);", ex)
        if m:
            for mm in re.finditer(r"Class " + CLS + r" notes at " + PCT, m.group(1), re.I):
                rates.setdefault(cls_name(mm.group(1)), float(mm.group(2)))
        else:
            # 2016-A and earlier: the assumptions state no rates; the notes bear the cover's. A
            # floating class there has no assumed index level: emitted as index + spread, no rate
            # (builder-queue/floating-class-no-assumed-index.md, BUILT 12-24). The index must be
            # stated as one-month LIBOR ("will be based on one-month LIBOR", 2016-A; "the London
            # Interbank Offer Rate for one-month U.S. dollar deposits (" LIBOR ")", 2015-B/C).
            def floater(c: str, cell: str) -> bool:
                if not re.search(r"LIBOR|SOFR|Benchmark", cell, re.I):
                    return False
                fm = re.fullmatch(r"LIBOR\s*(?:\(\d\))?\s*\+\s*([\d.]+)\s*%", cell.strip())
                if not fm:
                    raise ValueError(f"Class {c} floating rate unread: {cell}")
                if not (find(r"will be based on one-month LIBOR", T)
                        or find(r"London Interbank Offer(?:ed)? Rate for one-month U\.S\. dollar deposits", T)):
                    raise ValueError("LIBOR tenor not stated as one-month")
                spreads[cls_name(c)] = float(fm.group(1))
                rates[cls_name(c)] = None
                return True
            summ = next((rows for k, rows in blocks if k == "t" and rows and rows[0] == ["Class", "Interest Rates"]), None)
            for r in (summ or [])[1:]:
                # The summary's "Class ; Interest Rates" table (2015 and earlier): "A-1 ; 0.35000%".
                mm = re.fullmatch(r"([A-Z](?:-\d+[a-z]?)?)", r[0])
                if not mm or len(r) < 2:
                    continue
                if floater(mm.group(1), r[1]):
                    pass
                elif re.fullmatch(r"([\d.]+)\s*%?", r[1].strip()):  # 2013: the "%" in a cell of its own, dropped
                    rates[cls_name(mm.group(1))] = float(re.fullmatch(r"([\d.]+)\s*%?", r[1].strip()).group(1))
                else:
                    raise ValueError(f"Class {mm.group(1)} rate unread: {r[1]}")
            for k, rows in blocks:
                if summ or k != "t" or not rows or not any(re.match(r"(?:Initial )?Principal Amount", c) for c in rows[0]):
                    continue
                # The rate by its header ("Interest Rate"); the row has the class name first. A
                # lone "%" cell is dropped, so a cell may print "0.23000" for 0.23000%.
                ci = next(n for n, h in enumerate(rows[0]) if re.match(r"Interest Rate", h)) + 1
                for r in rows[1:]:
                    mm = re.match(r"Class " + CLS + r" notes", r[0], re.I)
                    if not mm or ci >= len(r):
                        continue
                    rate = r[ci]
                    if floater(mm.group(1), rate):
                        pass
                    elif re.fullmatch(r"([\d.]+)\s*%?", rate.strip()):
                        rates[cls_name(mm.group(1))] = float(re.fullmatch(r"([\d.]+)\s*%?", rate.strip()).group(1))
                    else:
                        raise ValueError(f"Class {mm.group(1)} rate unread: {rate}")
                break
            f["_found"]["rates_note"] = "ABS Assumptions state no rates: cover rates"
        days: dict[str, str] = {}
        m = find(r"(the Class [^;]{0,200}?) will be paid interest on the basis of the actual number of days", ex)
        for c in re.findall(r"Class " + CLS + r" notes", m.group(1), re.I):
            days[cls_name(c)] = "Actual/360"
        m = find(r"(the Class [^;]{0,200}?) will be paid interest on the basis of a 360-day year consisting of "
                 r"twelve 30-day months", ex)
        thirty = {cls_name(c) for c in re.findall(r"Class " + CLS + r" notes", m.group(1), re.I)}
        bal: dict[str, float] = {}
        for k, rows in blocks:
            if k != "t" or not rows or not any(re.match(r"(?:Initial )?Principal Amount", c) for c in rows[0]):
                continue
            for r in rows[1:]:
                mm = re.match(r"Class " + CLS + r" notes", r[0], re.I)
                v = cell_num(r[1]) if len(r) > 1 else None
                if mm and v is not None:
                    bal.setdefault(cls_name(mm.group(1)), v)
            break
        # "... which for the Class A-2a notes is assumed to be $X and for the Class A-2b notes is
        # assumed to be $Y": the ABS Tables' sizes.
        # 2019-B: "... except that the Class A-2 notes consist of Class A-2a notes with an original
        # principal balance of $X and Class A-2b notes with an original principal balance of $Y".
        asm_bal: dict[str, float] = {}
        for mm in re.finditer(r"(?:for the Class " + CLS + r" notes is assumed to be|Class " + CLS +
                              r" notes with an original principal balance of) " + MONEY, ex, re.I):
            asm_bal[cls_name(mm.group(1) or mm.group(2))] = num(mm.group(3))
            f["_found"]["classes_note"] = "ABS Assumptions assume class sizes (the A-2 split) other than the cover"
        if any(c not in bal and c not in asm_bal for c in rates):
            # 2015-B: the cover merges two rows ("Class A-2a Notes ; $ $ ; 200,000,000 290,000,000 ; ..."
            # then "Class A-2b Notes ; LIBOR + 0.28% ; (1)"). The capitalization table prints one row a
            # class: "The following table illustrates the expected liabilities of the issuing entity as of
            # the Closing Date:" / "Class A-2a Notes ; 200,000,000" ... "Total ; 1,302,710,000".
            liab = None
            for n, (k, v) in enumerate(blocks):
                if k == "p" and re.search(r"expected liabilities of the issu(?:ing entity|er) as of the closing date",
                                          v, re.I):
                    liab = next((rows for kk, rows in blocks[n + 1:n + 3] if kk == "t"), None)
                    break
            if not liab:
                raise ValueError("class balances unread on the cover and no liabilities table")
            lb, total = {}, None
            for r in liab:
                mm = re.fullmatch(r"Class " + CLS + r" notes", r[0], re.I)
                v = cell_num(r[-1]) if len(r) > 1 else None
                if mm and v is not None:
                    lb[cls_name(mm.group(1))] = v
                elif re.fullmatch(r"Total", r[0]) and v is not None:
                    total = v
            if total is None or abs(sum(lb.values()) - total) > 0.5:
                raise ValueError("liabilities table classes do not add to its total")
            for c, v in bal.items():
                if c in lb and lb[c] != v:
                    raise ValueError(f"Class {c}: cover {v} vs liabilities table {lb[c]}")
            for c, v in lb.items():
                bal.setdefault(c, v)
            f["_found"]["classes_balances"] = "cover row merged: balances from the expected liabilities table"
        bal.update(asm_bal)
        order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
        classes = []
        for c in sorted(rates, key=order):
            if c not in days and c not in thirty:
                raise ValueError(f"no day count for Class {c}")
            e = {"name": c, "balance": bal[c], "dayCount": days.get(c, "30/360")}
            if c in spreads:
                e.update(rate_index="Libor1M", spread=spreads[c])
            else:
                e["rate"] = rates[c]
            if c.startswith("A"):
                e["interest_group"] = "A"  # Class A interest pro rata
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        if any("principal_group" in c for c in classes) and not (
                find(r"to the Class A-2 (?:noteholders|notes) \(pro rata (?:between|among) the Class A-2a (?:noteholders|notes) and "
                     r"the Class A-2b (?:noteholders|notes)\)", T)
                or find(r"amounts to be paid on the Class A-2 notes will be paid pro rata among the Class A-2a notes "
                        r"and the Class A-2b notes", ex)):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        put("classes", classes, "cover sizes (ABS Assumptions' sizes where stated); assumed rates; day counts")

    pool, pool_stat = None, None
    with reading("pool_balance"):
        # The summary's "Pool Information" (the first statement; the static pool annex prints prior
        # trusts'). 2019-A and earlier print it as of a statistical cut-off date, a month before the
        # cut-off the ABS Tables assume: then the tables' pool is the hypothetical pools' sum.
        m = (find(r"the following characteristics as of the close of business on the (statistical )?cut-off date:\W{0,40}"
                  r"an aggregate (?:initial )?principal balance of " + MONEY, T)
             # 2016-A and earlier
             or find(r"The principal balance of the receivables as of the (statistical )?cut-off date was " + MONEY, T))
        pool, pool_stat = num(m.group(2)), bool(m.group(1))

    with reading("ysoc"):
        # The schedule the ABS Tables use: the one after "... is utilized to calculate the weighted
        # average lives" (2018-C and earlier also print one in the credit risk retention section).
        tables, wal_use, state = [], [], 0  # state 1: after the introduction; 2: past the ABS Tables
        for k, rows in blocks:
            if k == "p":
                if state == 0 and re.search(r"YSOC Amount Schedule \"?\)? set forth below is utilized to calculate "
                                            r"the weighted average lives", rows):
                    state = 1
                elif state == 1 and re.match(CAP, rows):
                    state = 2
                continue
            if not rows or len(rows[0]) < 2:
                continue
            if not (re.match(r"Distribution Date", rows[0][0]) and "Yield Supplement Overcollateralization Amount" in rows[0][1]):
                continue
            tables.append(rows)
            if state == 1:
                wal_use.append(rows)  # the schedule and its page-break continuations
        if wal_use:
            sched = wal_use
        elif len(tables) == 1:
            sched = tables
        else:
            raise ValueError(f"{len(tables)} YSOC schedules and none introduced as the ABS Tables'")
        # The Closing Date row is the amount before the first distribution. When the deal closes in
        # the month of its first distribution (2017-C: closes December 13, pays December 15), key
        # that row to the month before, so the schedule states each month once.
        close_key = f["closing"][:7]
        if close_key == f["first_dist"][:7]:
            y, mo = int(close_key[:4]), int(close_key[5:7])
            close_key = f"{y - 1:04d}-12" if mo == 1 else f"{y:04d}-{mo - 1:02d}"
            f["_found"]["ysoc_note"] = "closing in the first distribution's month: Closing Date row keyed to the month before"
        pairs = []
        for rows in sched:
            for r in rows[1:]:
                for a in range(0, len(r) - 1, 2):
                    v = cell_num(r[a + 1])
                    if v is None:
                        continue
                    if re.match(r"Closing Date", r[a]):
                        pairs.append([close_key, v, 0])
                        continue
                    mm = re.match(MON + r"\s+(\d{4})", r[a])
                    if mm:
                        pairs.append([month_key(mm.group(1), mm.group(2)), v, 1])
        if not pairs:
            raise ValueError("no YSOC Amount Schedule")
        pairs.sort(key=lambda p: (p[2], p[0]))
        if pairs[0][2] != 0:
            raise ValueError("schedule has no Closing Date row")
        m = find(r"As of the closing date, the yield supplement overcollateralization amount will equal " + MONEY, T)
        if m and abs(num(m.group(1)) - pairs[0][1]) > 0.005:
            raise ValueError("schedule's Closing Date row differs from the summary's YSOC amount")
        put("ysoc", [[p[0], p[1]] for p in pairs], "YSOC Amount Schedule (first row: Closing Date)")

    with reading("oc_target_pct"):
        # Principal is the adjusted pool's decline: the initial overcollateralization is kept in dollars.
        # 2026: "(i) the sum of (x) ..."; 2025-A: "(i)(x) ...".
        # 2024-B and earlier (one class tier): "the noteholders' principal distributable amount will
        # be an amount equal to the sum of (i) the excess, if any, of (x) the adjusted pool balance
        # ... over (y) the adjusted pool balance as of the end of the related collection period".
        # 2015 and earlier: the notes take the excess of (notes + certificate balance) over the
        # adjusted pool, and "No distributions on the certificates will reduce the certificate
        # balance until the principal amount of each class of notes has been reduced to zero": the
        # certificates' initial balance is the cover kept in dollars.
        cert = (find(r"in an amount equal to the excess, if any, of \(a\) the sum of \(i\) the aggregate outstanding "
                     r"principal balance of the notes and \(ii\) the aggregate balance of certificates as of the preceding "
                     r"distribution date .{0,200}? over \(b\) the adjusted pool balance as of the end of the related "
                     r"collection period", W)
                and find(r"No distributions on the certificates will reduce the certificate balance until the principal "
                         r"amount of each class of notes has been reduced to zero", W))
        if cert:
            m = find(r"The certificates have an initial (?:certificate )?balance of (?:at least )?" + MONEY, T)
            put("oc_target_pct", 0.0, "principal = (notes + certificates) less the adjusted pool (no target, no turbo)")
            put("oc_floor_amt", num(m.group(1)), "summary: the certificates' initial balance (kept until the notes are paid)")
        elif not (find(r"the excess of \(i\) ?(?:the sum of )?\(x\) the adjusted pool balance of the receivables as of the "
                     r"beginning of the related collection period \(or, in (?:the )?case of the first collection period, as "
                     r"of the cut-off date\) minus the adjusted pool balance as of the end of the related collection "
                     r"period", W)
                or find(r"(?:noteholders' principal distributable amount \" will be|in) an amount equal to the sum of \(i\) the "
                        r"excess, if any, of \(x\) the adjusted pool balance of the receivables as of the beginning of the "
                        r"related collection period \(or, in (?:the )?case of the first collection period, as of the "
                        r"cut-off date\) over \(y\) the adjusted pool balance as of the end of the related collection "
                        r"period", W)):
            raise ValueError("Regular Allocation of Principal is not the adjusted pool's decline")
        if not cert:
            # The ABS Assumptions' figure where they state one (2019-A and earlier), else the summary's.
            m = (find(r"the initial amount of overcollateralization is " + MONEY, ex)
                 or find(r"The initial amount of overcollateralization will be (?:at least )?" + MONEY, T))
            put("oc_target_pct", 0.0, "Regular Allocation of Principal = adjusted pool decline (no target, no turbo)")
            put("oc_floor_amt", num(m.group(1)), "initial amount of overcollateralization (kept in dollars)")

    with reading("replines"):
        lines = []
        first_pay = next_month(f["cutoff"])
        if not find(r"each scheduled monthly payment on each receivable is scheduled to be made and is made on the last "
                    r"day of each month", ex):
            raise ValueError("scheduled payment assumption not found")
        for k, rows in blocks:
            if k != "t" or lines:
                continue
            head = " ".join(rows[0])
            if not (re.match(r"Pool", rows[0][0]) and "Aggregate Principal Balance" in head and "Remaining" in head):
                continue
            col = {}
            for n, h in enumerate(rows[0]):
                for key, rx in (("bal", r"Aggregate Principal Balance"), ("apr", r"APR"),
                                ("orig", r"Original"), ("rem", r"Remaining"), ("age", r"^Age")):
                    if re.search(rx, h):
                        col[key] = n
            if not ({"bal", "apr", "rem"} <= set(col) and ("orig" in col or "age" in col)):
                raise ValueError(f"hypothetical pool header unread: {head}")
            for r in rows[1:]:
                if not re.fullmatch(r"\d+", r[0]):
                    continue
                vals = {k: cell_num(r[n]) if n < len(r) else None for k, n in col.items()}
                if None in vals.values():
                    raise ValueError(f"hypothetical pool {r[0]} unreadable")
                orig = vals["orig"] if "orig" in vals else vals["rem"] + vals["age"]
                lines.append([vals["bal"], vals["apr"], first_pay, int(orig), int(vals["rem"])])
        if not lines:
            raise ValueError("no hypothetical pool table")
        if not pool_stat and abs(pool - sum(x[0] for x in lines)) > 0.05:
            refuse.append("hypothetical pools do not add to the cut-off pool balance")
        put("replines", lines, "hypothetical pools (original term = remaining + age; first payment the month after the cut-off)")

    with reading("reserve_pct_cutoff"):
        tab_pool = sum(x[0] for x in f["replines"])  # the pool the ABS Tables run
        m = (find(r"the Reserve Account is initially funded with an amount equal to " + MONEY, ex)
             or find(r"the balance in the Reserve Account on each distribution date is " + MONEY, ex)
             or find(r"deposit(?:ed| of) (?:into the reserve account,? )?(?:an amount equal to )?(?:at least )?" + MONEY +
                     r"(?: into the reserve account)?, which is (?:at least |approximately )?" + PCT +
                     r" of the (?:adjusted pool balance as of the cut-off date|initial outstanding principal balance of "
                     r"all of the notes and the certificates)", T))
        put("reserve_pct_cutoff", round(num(m.group(1)) / tab_pool * 100, 8),
            "reserve (dollars) / the hypothetical pools' balance")

    with reading("wal"):
        # `cur`: the table's classes, one group per side-by-side block of columns; a group lists the
        # classes that block prints ("Class A-2a and Class A-2b Notes": both).
        wal_call, wal_mat, speeds, cur, on = {}, {}, None, None, False
        grp_rx = re.compile(r"Class " + CLS + r"(?: and Class " + CLS + r")? Notes", re.I)
        for k, v in blocks:
            if k == "p":
                mm = re.search(r"^" + CAP + r" of Class " + CLS + r" Notes at Various ABS Percentages(?: \(\d\))?$", v, re.I)
                if mm:
                    cur, on = [[cls_name(mm.group(1))]], True
                elif re.search(r"^" + CAP + r" at Various ABS Percentages(?: \(\d\))?$", v, re.I):
                    cur, on = None, True  # 2017-A and earlier: classes in the table's header row
                continue
            if not on:
                continue
            for r in v:
                # 2017-A and earlier: "[Distribution Date ;] Class A-1 Notes ; Class A-2a and Class A-2b Notes".
                cells = r[1:] if re.match(r"Distribution Date$", r[0]) else r
                if cells and all(grp_rx.fullmatch(x) for x in cells):
                    cur = [[cls_name(x) for x in grp_rx.fullmatch(c).groups() if x] for c in cells]
                    continue
                if not cur:
                    continue
                # The speeds: after "Distribution Date" in its row, or (2025-A and earlier) a row of
                # their own under "Distribution Date ; Class A-1 Notes".
                sp_cells = None
                if re.match(r"Distribution Date", r[0]) and len(r) > 1 and cell_num(r[1]) is not None:
                    sp_cells = r[1:]
                elif len(r) > 1 and all(re.fullmatch(r"\d+(?:\.\d+)?\s*%", x) for x in r):
                    sp_cells = r
                if sp_cells:
                    sp = [cell_num(x) for x in sp_cells]
                    n = len(sp) // len(cur)
                    if None not in sp and n * len(cur) == len(sp):
                        for g in range(len(cur)):
                            part = sp[g * n:(g + 1) * n]
                            if speeds is None:
                                speeds = part
                            elif part != speeds:
                                refuse.append(f"Class {cur[g][0]} table prints other ABS speeds")
                row = [cell_num(x) for x in r[1:]]
                for rx, d in ((r"Weighted Average Life \(years\) to Call", wal_call),
                              (r"Weighted Average Life \(years\) to Maturity", wal_mat)):
                    if re.match(rx, r[0], re.I):
                        n = len(row) // len(cur)
                        if n * len(cur) != len(row):
                            raise ValueError(f"WAL row of {len(row)} cells for {len(cur)} classes")
                        for g, names in enumerate(cur):
                            for c in names:
                                d[c] = row[g * n:(g + 1) * n]
            if cur and all(c in wal_call and c in wal_mat for g in cur for c in g):
                cur, on = None, False
        # The Class A-2 table prints the A-2a and A-2b notes together (paid principal pro rata).
        for c in list(f.get("classes", [])):
            g = c.get("principal_group")
            if g and c["name"] not in wal_call and g in wal_call:
                wal_call[c["name"]] = wal_call[g]
                if g in wal_mat:
                    wal_mat[c["name"]] = wal_mat[g]
                f["_found"]["wal_note"] = f"Class {g} table applied to each of its pro rata classes"
        names = {c["name"] for c in f.get("classes", [])}
        for d in (wal_call, wal_mat):
            for g in [k for k in d if k not in names and any(n.startswith(k) and n != k for n in names)]:
                del d[g]
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
