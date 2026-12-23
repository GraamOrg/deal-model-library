#!/usr/bin/env python3
"""Read a GM Financial auto loan trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the GM Financial Consumer Automobile Receivables Trust (GMCAR) template, 2020-4 to
2026-4:

* the summary: "Cutoff Date <date>.", the distribution dates ("the <ordinal> day of each month ...
  commencing on <date>"), the target amount of overcollateralization ("x% of the adjusted pool
  balance of the automobile loan contracts as of the cutoff date"), the reserve account deposit
  (x% of the adjusted pool balance as of the cutoff date), the clean-up call ("declines to x% or
  less of the aggregate principal balance ... as of the cutoff date"), the servicing fee's first
  period ("a fraction equal to the number of days from and including <d1> through and including
  <d2>, over 360");
* "Yield and Prepayment Considerations": the ABS definition (on the original number of contracts),
  the numbered assumptions the tables were prepared on (class sizes, note rates with their day
  counts, payment day and month, the A-2 split pro rata, the purchase (closing) date, servicing fee,
  the trustee/owner trustee/ARR monthly fees), the hypothetical pools ("Pool | Aggregate Principal
  Balance | Gross APR | Assumed Cutoff Date | Remaining Term | Seasoning", first due date the last
  day of the assumed cutoff date's month), the Yield Supplement Overcollateralization Amount
  schedule ("Closing Date" row first, then one row a distribution date) and one "Percent of
  Aggregate Initial Principal Amount at Various ABS Percentages" table a class, ending in
  "Weighted Average Life to Call / to Maturity (Years)".

    python auto_parse_gm.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

CLS = r"([A-Z](?:[-‑]\d+(?:[-‑][A-Z])?)?)"
ORD = {w: i for i, w in enumerate(
    ["first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth",
     "eleventh", "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth",
     "eighteenth", "nineteenth", "twentieth"], 1)}
TENS = {"twenty": 20, "thirty": 30, "forty": 40}


def ordinal(s: str) -> int:
    """'sixteenth' -> 16, 'twenty-fourth' -> 24, 'thirtieth' -> 30."""
    s = s.lower()
    if s in ORD:
        return ORD[s]
    m = re.fullmatch(r"(twenty|thirty|forty)[-‑](\w+)", s)
    if m:
        return TENS[m.group(1)] + ORD[m.group(2)]
    return {"thirtieth": 30, "fortieth": 40}[s]
MDY = r"(\d{1,2})/(\d{1,2})/(\d{4})"
# The decrement tables' caption: "Percent of Aggregate Initial Principal Amount ..." (2020-4 on),
# "Percent of Initial Note Principal Amount ..." (2018-1 to 2020-3).
# AMCAR: "Percent of Initial Note Principal Balance ...".
CAPTION = r"Percent of (?:Aggregate Initial|Initial Note) Principal (?:Amount|Balance) at Various ABS Percentages"
BULLET = r"\([ivx]+\)|[•·●]"


def cls_name(s: str) -> str:
    return re.sub(r"[-‑\s]", "", s.upper())


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def mdy_month(s: str):
    m = re.fullmatch(MDY, s.strip())
    return f"{int(m.group(3)):04d}-{int(m.group(1)):02d}" if m else None


def parse(html: str) -> dict:
    doc = Doc(html)
    # Page numbers ("66", "S-5") and "Table of Contents" lines can fall inside a sentence.
    T = re.sub(r"\n(?:(?:Table of Contents|S-\d+|\d{1,3})\n)+", "\n", doc.text)
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"(GM Financial Consumer Automobile Receivables Trust|AmeriCredit Automobile Receivables Trust)\s+(\d{4})-(\d+)", T)
        put("name", f"{m.group(1)} {m.group(2)}-{m.group(3)}", "cover")
        pre = "GMCAR" if m.group(1).startswith("GM") else "AMCAR"
        put("deal_id", f"{pre}-{m.group(2)}-{m.group(3)}", "cover")

    with reading("cutoff"):
        m = find(r"\nCutoff Date\n" + DATE, T)
        put("cutoff", to_date(m), "summary: Cutoff Date")

    with reading("first_dist"):
        m = find(r"distribution date will be the (\w+) day of each month[^.]{0,120}?commencing on " + DATE, T)
        put("pay_day", ORD[m.group(1).lower()], "summary: Distribution Dates")
        put("first_dist", dt.date(int(m.group(4)), MONTHS[m.group(2).lower()], int(m.group(3))).isoformat(),
            "summary: Distribution Dates (commencing on)")

    with reading("cleanup_pct"):
        m = find(r"declines to " + PCT + r" or less of the aggregate principal balance of the automobile loan "
                 r"contracts as of the cutoff date", T)
        put("cleanup_pct", float(m.group(1)), "summary: Optional Redemption")

    with reading("oc_target_pct"):
        m = find(r"target amount of overcollateralization on any distribution date will equal " + PCT +
                 r" of the adjusted pool balance of the automobile loan contracts as of the cutoff date", T)
        if m:
            put("oc_target_pct", float(m.group(1)), "summary: Overcollateralization (target)")
            put("oc_base", "initial", "summary: target is a share of the adjusted pool balance as of the cutoff date")
        else:
            # AMCAR: "(1) 14.75% of the Pool Balance; minus (2) the amount required to be on deposit in
            # the reserve account", not stepping down below "0.50% of the initial Pool Balance".
            m = find(r"target amount of overcollateralization on any distribution date will equal:?\W*(?:\(1\)\W*)?" + PCT +
                     r" of the (?:Pool Balance|aggregate principal balance of the automobile loan contracts as of the end "
                     r"of the related collection period)\W*minus\W*(?:\(2\)\W*)?the amount required to be on deposit in "
                     r"the reserve account", T)
            put("oc_target_pct", float(m.group(1)), "Overcollateralization: (1) x% of the Pool Balance minus (2) the reserve requirement")
            put("oc_minus_reserve", True, "Overcollateralization: the target is net of the reserve account requirement")
            mm = find(r"not be allowed to step down on any distribution date if, as a result of the step down, the "
                      r"amount of overcollateralization would be less than " + PCT + r" of the initial Pool Balance", T)
            if mm:
                put("oc_floor_pct_cutoff", float(mm.group(1)), "Overcollateralization: no step down below x% of the initial Pool Balance")
            refuse.append(f"OC target = {m.group(1)}% of the current pool MINUS the reserve account requirement"
                          + (f", not stepping down below {mm.group(1)}% of the initial pool" if mm else "")
                          + ": builder-queue/oc-target-minus-reserve.md")

    with reading("first_period_servicing_days"):
        m = find(r"a fraction equal to the number of days from and including " + DATE +
                 r" through and including " + DATE + r",? over 360", T)
        d1 = dt.date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)))
        d2 = dt.date(int(m.group(6)), MONTHS[m.group(4).lower()], int(m.group(5)))
        put("first_period_servicing_days", (d2 - d1).days + 1,
            "summary: servicing fee, first distribution date (days from and including .. through and including)")

    with reading("abs_from_origination"):
        # The sentence can run over a page break ("assumes a rate of / S-45 / prepayment each month").
        m = find(r"\"?\s*ABS\s*\"?\s*,?\s+assumes\s+a\s+rate\s+of\s+(?:S-\d+\s+)?prepayment\s+each\s+month\s+which\s+is\s+"
                 r"related\s+to\s+the\s+original\s+number\s+of\s+automobile\s+loan\s+contracts", T)
        if not m:
            raise ValueError("ABS definition (original number of contracts) not found")
        put("abs_from_origination", True, "ABS definition: original number of contracts")

    # The tables' assumptions: the numbered bullets from "following assumptions" to the first table.
    blocks = doc.blocks
    i0 = next((i for i, b in enumerate(blocks) if b[0] == "p" and re.search(
        CAPTION + r"\W+are based on ABS and were "
        r"prepared using the following assumptions", b[1])), None)
    # The first decrement table's caption: a paragraph, or (2018-2, 2018-4) the table's own first row
    # "[t] Percent of Initial Note Principal Amount at Various ABS Percentages".
    i1 = next((i for i in range(i0 + 1, len(blocks)) if (
        blocks[i][0] == "p" and re.match(CAPTION, blocks[i][1])) or (
        blocks[i][0] == "t" and blocks[i][1] and blocks[i][1][0] and re.match(CAPTION, blocks[i][1][0][0]))),
        None) if i0 else None
    if i0 is None or i1 is None:
        f["_unread"]["assumptions"] = "the ABS tables' assumptions / first decrement table not found"
        i0, i1 = len(blocks), len(blocks)
    bullets = []
    for b in blocks[i0 + 1:i1]:
        if b[0] == "t":
            for r in b[1]:
                if len(r) >= 2 and re.fullmatch(BULLET, r[0]):
                    bullets.append(" ".join(r[1:]))
                elif (len(r) == 1 and bullets and not re.search(r"(?:[;:.]|\band)\s*$", bullets[-1])
                      and re.match(r"[a-z]", r[0])):
                    # A bullet that runs over a page break continues in a table of its own.
                    bullets[-1] += " " + r[0]
    ex = "\n".join(bullets)

    with reading("closing"):
        m = find(r"the notes are purchased on " + DATE, ex)
        put("closing", to_date(m), "assumption: the notes are purchased on")

    with reading("servicing_pct"):
        m = find(r"servicing fee is paid to the servicer monthly that equals " + PCT, ex)
        if m:
            put("servicing_pct", float(m.group(1)), "assumption: servicing fee")
        else:
            # AMCAR 2012-2015: "the servicer receives a monthly servicing fee equal to the product of
            # 1/12 times 2.25% (or in the case of the first distribution date, the product of 26/360
            # times 2.25%) times the aggregate principal balance".
            m = find(r"monthly servicing fee equal to the product of 1/12 times " + PCT +
                     r"(?: \(or in the case of the first distribution date, the product of (\d+)/360 times)?", ex)
            put("servicing_pct", float(m.group(1)), "assumption: servicing fee")
            if m.group(2):
                put("first_period_servicing_days", int(m.group(2)), "assumption: servicing fee, first distribution date n/360")

    with reading("other_fees"):
        m = find(r"receive (?:a )?monthly fees? equal to " + MONEY + r" in the aggregate", ex)
        put("other_fees", num(m.group(1)), "assumption: trustee, trust collateral agent, owner trustee, ARR monthly fees")

    with reading("pay_month"):
        m = find(r"payments on the notes are made on the (\w+) day of each month commencing in (\w+) (\d{4})", ex)
        if f.get("pay_day") and ORD[m.group(1).lower()] != f["pay_day"]:
            refuse.append("assumed payment day differs from the summary's")
        if f.get("first_dist") and f["first_dist"][:7] != f"{int(m.group(3)):04d}-{MONTHS[m.group(2).lower()]:02d}":
            refuse.append("assumed first payment month differs from the summary's")

    with reading("classes"):
        m = find(r"the initial principal amount of (the Class .*?)(?:;|$)", ex)
        bal: dict[str, float] = {}
        for mm in re.finditer(r"Class " + CLS + r" Notes is " + MONEY, m.group(1)):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
        # AMCAR: "the initial principal amount of the Class A-1 Notes, ... and the Class D Notes is
        # equal to the initial principal amount set forth on the front cover of this prospectus".
        mm = find(r"^(the Class .*?) (?:is|are) equal to the initial principal amount set forth on the front cover", m.group(1))
        if mm:
            cover: dict[str, float] = {}
            for b in blocks:
                if b[0] == "t" and any(re.match(r"Principal (?:Amount|Balance)", c) for c in b[1][0]):
                    for r in b[1][1:]:
                        cm = re.fullmatch(r"Class " + CLS + r" Notes", r[0])
                        if cm and len(r) > 1 and cell_num(r[1]) is not None:
                            cover[cls_name(cm.group(1))] = cell_num(r[1])
                    break
            for c in map(cls_name, re.findall(r"Class " + CLS + r" Notes", mm.group(1))):
                if c not in cover and any(re.fullmatch(c + r"[A-Z]", k) for k in bal):
                    continue  # 2013-5: "the Class A-2 Notes" named whole, its A-2-A / A-2-B sizes given
                bal[c] = cover[c]
        order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
        bal = dict(sorted(bal.items(), key=lambda kv: order(kv[0])))
        rates: dict[str, float] = {}
        days: dict[str, str] = {}
        steps: dict[str, dict] = {}
        for bl in bullets:
            if not re.match(r"interest accrues on", bl, re.I):
                continue
            basis = "Actual/360" if re.search(r"actual/360", bl, re.I) else "30/360" if "30/360" in bl else None
            # AMCAR 2017-4 on: "Prior to the twenty-fourth distribution date, interest on the Class E
            # Notes will accrue at 0.00%. From and after the twenty-fourth distribution date, interest
            # on the Class E Notes will accrue at 6.34% per annum, on a "30/360" basis".
            st = find(r"Prior to the ([\w‑-]+) distribution date, interest on the Class " + CLS + r" Notes will accrue at "
                      + PCT + r"%?\.\s*From and after the ([\w‑-]+) distribution date, interest on the Class " + CLS
                      + r" Notes will accrue at " + PCT + r"%?,?\s*per annum", bl)
            if st:
                c = cls_name(st.group(2))
                if st.group(1) != st.group(4) or cls_name(st.group(5)) != c:
                    raise ValueError("note rate step: the two sentences name different dates or classes")
                rates[c] = float(st.group(3))
                steps[c] = {"through_payment": ordinal(st.group(1)) - 1, "rate": float(st.group(6))}
                if basis:
                    days[c] = basis
            elif re.search(r"(?:Prior to|From and after|thereafter)", bl):
                refuse.append("a class whose assumed note rate steps (" + bl[:120] + ")")
            for mm in re.finditer(r"Class " + CLS + r" Notes at (?:a fixed rate of )?" + PCT + r"%?\s*per annum", bl):
                rates[cls_name(mm.group(1))] = float(mm.group(2))
                if basis:
                    days[cls_name(mm.group(1))] = basis
        # In the tables' assumptions (GMCAR) or the description of the notes (AMCAR 2016).
        prorata = bool(find(r"Class A-2-A Notes and the Class A-2-B Notes,?(?: collectively, are the\W+Class A-2 Notes\W+"
                            r"and)? (?:will )?constitute a single class (?:having|and have) equal rights to payments of "
                            r"principal and interest, which will be made on a pro rata basis", T))
        classes = []
        for c, b in bal.items():
            if c not in rates or c not in days:
                raise KeyError(f"no assumed rate / day count for Class {c}")
            e = {"name": c, "balance": b, "rate": rates[c], "dayCount": days[c]}
            if c in steps:
                e["rate_step"] = steps[c]  # rate through payment n, then rate_step.rate
            if c.startswith("A"):
                e["interest_group"] = "A"  # Class A interest is paid pari passu
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                if not prorata:
                    refuse.append(f"Class {c} split without the pro rata assumption")
                e["principal_group"] = g.group(1)
            classes.append(e)
        put("classes", classes, "assumption: class sizes (iii), note rates and day counts")

    with reading("replines"):
        lines = []
        for b in blocks[i0 + 1:i1]:
            if b[0] != "t":
                continue
            head = " ".join(b[1][0])
            if not ("Assumed Cutoff Date" in head and "Seasoning" in head):
                continue
            for r in b[1][1:]:
                if len(r) < 6 or not re.fullmatch(r"\d+", r[0]):
                    continue
                balv, apr, mon, rem, age = cell_num(r[1]), cell_num(r[2]), mdy_month(r[3]), cell_num(r[4]), cell_num(r[5])
                if None in (balv, apr, mon, rem, age):
                    raise ValueError(f"pool {r[0]} unreadable: {r}")
                lines.append([balv, apr, mon, int(rem + age), int(rem)])
        if not lines:
            raise ValueError("no hypothetical pool table")
        m = find(r"trust property includes (\d+) pools", ex)
        if m and int(m.group(1)) != len(lines):
            refuse.append(f"assumptions name {m.group(1)} pools, the table prints {len(lines)}")
        put("replines", lines, "hypothetical pools (first due date: month of the assumed cutoff date)")

    with reading("ysoc"):
        ys, ys2, cols = [], [], None
        for b in blocks[i0 + 1:i1]:
            if b[0] != "t" or not re.match(r"Yield Supplement Overcollateralization Amount", b[1][0][0]):
                continue
            for r in b[1][1:]:
                if re.match(r"Distribution Date", r[0]):
                    cols = len(r) - 1
                    continue
                v = cell_num(r[1]) if len(r) > 1 else None
                if v is None:
                    continue
                if re.match(r"Closing Date", r[0]):
                    # The month before the first distribution date: 2025-4 closes November 5 and
                    # pays November 17, so the closing month would state 2025-11 twice.
                    y, mo = int(f["first_dist"][:4]), int(f["first_dist"][5:7])
                    mon = f"{y - (mo == 1)}-{(mo - 2) % 12 + 1:02d}"
                elif mdy_month(r[0]):
                    mon = mdy_month(r[0])
                else:
                    continue
                ys.append([mon, v])
                if cols and cols > 1:
                    v2 = cell_num(r[2]) if len(r) > 2 else None
                    if v2 is None:
                        raise ValueError(f"YSOC row without a second Required Rate column: {r}")
                    ys2.append([mon, v2])
        if not ys and find(r"Yield Supplement Overcollateralization Amount schedule", T):
            refuse.append("a Yield Supplement Overcollateralization Amount schedule this parser could not read")
            raise ValueError("no YSOC schedule")
        if cols and cols > 1:
            # "the Required Rate is assumed to be 7.40% with respect to the cutoff date and any
            # distribution date on or prior to the date on which the Class A-2-B Notes are paid in
            # full, and 6.40% with respect to any distribution date occurring after ..."
            m = find(r"Required Rate is assumed to be " + PCT + r" with respect to the cutoff date and any "
                     r"distribution date on or prior to the date on which the Class " + CLS + r" Notes are paid in full, "
                     r"and " + PCT, T)
            if not m:
                refuse.append("a two-column YSOC schedule without the Required Rate step-down sentence")
            else:
                put("ysoc_after_paid", {"classes": [cls_name(m.group(2))], "schedule": ys2},
                    f"YSOC schedule second column ({m.group(3)}% after the Class {m.group(2)} Notes are paid in full; "
                    f"{m.group(1)}% before)")
        if ys:  # AMCAR prints no YSOC
            put("ysoc", ys, "Yield Supplement Overcollateralization Amount schedule (first column; first row: Closing Date)")

    with reading("reserve_pct_cutoff"):
        m = find(r"(?:not less than )?" + PCT + r" of the adjusted pool balance of the automobile loan contracts as of "
                 r"the cutoff date will be deposited into the reserve account", T)
        if m:
            pct = float(m.group(1))
            pool = sum(x[0] for x in f["replines"])
            adj = pool - f["ysoc"][0][1]
            # The deposit is a share of the ADJUSTED pool as of the cutoff; the builder's base is the pool.
            put("reserve_pct_cutoff", pct * adj / pool,
                f"summary: reserve account {pct}% of the adjusted pool balance as of the cutoff date (re-based on the pool)")
        else:
            # AMCAR: "not less than 1.00% of the initial aggregate principal balance of the automobile
            # loan contracts, will be deposited into the reserve account".
            m = (find(r"(?:not less than |equal to )?" + PCT + r" of the (?:initial aggregate principal balance of the "
                      r"automobile loan contracts|aggregate principal balance of the automobile loan contracts as of the "
                      r"cutoff date|initial Pool Balance),? will be deposited into the reserve account", T)
                 # "... to maintain the amount on deposit at 2.0% of the initial aggregate principal balance"
                 or find(r"to maintain the amount on deposit at " + PCT + r" of the initial aggregate principal balance "
                         r"of the automobile loan contracts", T)
                 # 2012: "approximately $25,330,038 will be deposited into the reserve account, which is
                 # 2.0% of the initial pool balance." (2012-1/2: "... of the expected initial pool balance.")
                 or find(r"will be deposited into the reserve account, which is " + PCT + r" of the (?:expected )?initial "
                         r"pool balance", T))
            put("reserve_pct_cutoff", float(m.group(1)), "summary: reserve account, % of the initial pool balance")

    with reading("wal"):
        names = [c["name"] for c in f.get("classes", [])]
        wal_call, wal_mat, speeds, cur = {}, {}, None, None
        for b in blocks[i1:]:
            if b[0] == "p":
                # The decrement tables end at the first paragraph that is not their caption or a
                # page number.
                # The footnote under the A-2 table: "*The Class A-2 Notes consist of ..." (2018-4),
                # "(1) The Class A-2 Notes consist of ..." (2020-1).
                # 2012-1/2 page numbers print as "S-45".
                if wal_mat and not re.match(r"(Percent of |Table of Contents|(?:S-)?\d{1,3}$|Class |\*|\(\d\) The Class )", b[1]):
                    break
                continue
            for r in b[1]:
                # The caption row names the table's class (GMCAR) or classes side by side (AMCAR:
                # "Class A-1 Notes ; Class A-2 Notes", the speeds repeated for each).
                ms = [re.fullmatch(r"Class " + CLS + r" Notes(?:\s*\(\d\)|\*)?", x) for x in r]
                if all(ms):
                    cur = []
                    for mm in ms:
                        c = cls_name(mm.group(1))
                        cur.append([n for n in names if n == c or re.fullmatch(c + r"[A-Z]", n)] or [c])
                    continue
                if cur is None:
                    continue
                k = len(cur)
                vals = r[1:]
                if len(vals) % k:
                    continue
                w = len(vals) // k
                parts = [vals[j * w:(j + 1) * w] for j in range(k)]
                if re.match(r"Distribution Date", r[0]):
                    for p in parts:
                        sp = [cell_num(x) for x in p]
                        if None in sp:
                            continue
                        if speeds is None:
                            speeds = sp
                        elif sp != speeds:
                            refuse.append(f"Class {cur[0][0]} table prints other ABS speeds")
                if re.match(r"Weighted Average Life to Call", r[0], re.I):
                    for cs, p in zip(cur, parts):
                        for c in cs:
                            wal_call[c] = [cell_num(x) for x in p]
                if re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                    for cs, p in zip(cur, parts):
                        for c in cs:
                            wal_mat[c] = [cell_num(x) for x in p]
                    cur = None
            if wal_mat and all(n in wal_mat for n in names):
                break
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: Weighted Average Life to Call")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables: Weighted Average Life to Maturity")

    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
