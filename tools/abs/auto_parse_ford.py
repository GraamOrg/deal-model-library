#!/usr/bin/env python3
"""Read a Ford Credit Auto Owner Trust's facts off its 424(b) prospectus (EDGAR HTML).
Deterministic: no model.

Written to the Ford Credit Auto Owner Trust 2024-B / 2026-C template (the 2020-2026 deals print the
same sections):

* the cover's class table ("Principal Amount ; Interest Rate ; Final Scheduled Payment Date"), the
  summary's Closing Date ("expects to issue the notes on or about <date>"), Cutoff Date ("will
  purchase the receivables as of <date>, or the "cutoff date""), Payment Dates (the 15th; "The
  first payment date will be <date>"), the day counts ("The Class A-1 notes and the floating rate
  notes will accrue interest on an "actual/360" basis"), the clean up call ("10% or less of the
  initial pool balance"), the servicing fee ("1/12 of 1% of the pool balance at the beginning of the
  related collection period") and the reserve account ("will deposit at least $x in the reserve
  account");
* "Credit Enhancement - Overcollateralization": the targeted overcollateralization amount ("the sum
  of: (1) the yield supplement overcollateralization amount, plus (2) 2.00% of the initial adjusted
  pool balance") and the yield supplement overcollateralization amount schedule (two column pairs,
  first row "Closing Date" or "Cutoff Date");
* "Maturity and Prepayment Considerations - Weighted Average Life": the ABS definition (relative to
  the original number of receivables), the ABS tables' assumptions (the rates table, the assumed
  A-2a/A-2b split, the payment day), the sub-pools (balance, APR, original and remaining term) and
  the "Percent of Initial Note Principal Amount at Various ABS Rates" tables, two classes a table
  side by side.

Structure as the prospectus states it, mapped to the builder: the targeted overcollateralization
amount is the YSOC amount plus a share of the initial adjusted pool balance, i.e. `ysoc` with
`oc_target_pct` on `oc_base` "initial" (the builder's cutoff base is the pool less the first YSOC
row). Class A interest is pro rata; the Class A-2a and A-2b notes are one class paid pro rata.

Refused: a YSOC amount whose stated rate changes once the floating rate notes are paid in full (two
schedules, 2024-C and later): which schedule applies depends on the scenario.

    python auto_parse_ford.py <424b.htm> > facts.json

A fact the document does not state is left out, never guessed (`_unread` says why).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from ffelp_parse import DATE, MONEY, MONTHS, PCT, Doc, facts_reader, find, num, to_date

MON = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
# Class names as printed: A-1, A-2, A-2a, A-2b, A-3, A-4, B, C.
CLS = r"([A-Z](?:-\d+[a-z]?)?)"
# Page furniture that can fall inside a sentence: Word field codes, old EDGAR folio lines.
FURNITURE = r"\n(?:(?:Field:[^\n]*|(?:S-)?\d{1,3}|SEQ\.=[^\n]*|Table of Contents)\n)+"


def cls_name(s: str) -> str:
    return re.sub(r"[-\s]", "", s).upper()


def cell_num(s: str):
    s = s.replace("$", "").replace("%", "").replace(",", "").strip()
    return float(s) if re.fullmatch(r"-?\d+(?:\.\d+)?", s) else None


def month_key(mon: str, year: str) -> str:
    return f"{int(year):04d}-{MONTHS[mon.lower()]:02d}"


def hy(s: str) -> str:
    return s.replace("‑", "-").replace("‐", "-").replace("●", "·").replace("•", "·")


def table_classes(cell: str) -> list[str]:
    """'Class A-1' -> [A1]; 'Class A-2a and A-2b' -> [A2A, A2B]; 'Class A-2' -> [A2]."""
    m = re.fullmatch(r"Class " + CLS + r"(?: Notes)?(?:\s*(?:and|&)\s*(?:Class )?" + CLS + r"(?: Notes)?)?", cell.strip(), re.I)
    return [cls_name(x) for x in m.groups() if x] if m else []


def parse(html: str) -> dict:
    doc = Doc(html)
    blocks = [(k, hy(v) if k == "p" else [[hy(c) for c in r] for r in v]) for k, v in doc.blocks]
    T = re.sub(FURNITURE, "\n", hy(doc.text))
    f, put, reading = facts_reader()
    f["collateral_tags"] = ["auto-loan"]
    refuse: list[str] = []

    with reading("name"):
        m = find(r"Ford Credit Auto Owner Trust (\d{4})-([A-Z])\b", T)
        put("name", f"Ford Credit Auto Owner Trust {m.group(1)}-{m.group(2)}", "cover")
        put("deal_id", f"FORDO-{m.group(1)}-{m.group(2)}", "cover")
        put("shelf", "fordo", "cover")

    # The ABS tables' assumptions: from "The ABS tables below were prepared" to the first table.
    i = T.find("ABS tables below were prepared")
    j = T.find("Percent of Initial Note Principal Amount", i) if i >= 0 else -1
    ex = T[i:j] if 0 <= i < j else ""

    with reading("closing"):
        m = find(r"expects to issue the notes on or about " + DATE, T)
        put("closing", to_date(m), "summary: Closing Date")

    with reading("cutoff"):
        m = (find(r"will purchase the receivables as of " + DATE + r",? or the \"cutoff date", T)
             or find(r"will be entitled to collections on the receivables applied on or after " + DATE + r",? (?:or )?the \"cutoff date", T))
        put("cutoff", to_date(m), "summary: Cutoff Date")

    with reading("first_dist"):
        m = find(r"The first payment date will be " + DATE, T)
        put("first_dist", to_date(m), "summary: Payment Dates")
    with reading("pay_day"):
        m = find(r"payments on the notes are made on the (\d{1,2})(?:st|nd|rd|th) (?:day )?of each month", ex)
        put("pay_day", int(m.group(1)), "ABS tables assumption: payment day")

    with reading("abs_from_origination"):
        if not find(r"\"ABS\s*,?\"\s*,? which uses an assumed rate of prepayment each month (?:relative to|based on) the original "
                    r"number of receivables", T):
            raise ValueError("ABS definition not found")
        put("abs_from_origination", True, "ABS definition: relative to the original number of receivables")

    with reading("cleanup_pct"):
        m = find(r"clean up call\"? option to purchase all of the receivables on any payment date (?:if|that) the pool balance "
                 r"(?:(?:as of|at) the end of the (?:related collection period|prior month) )?is " + PCT + r" or less of the initial pool balance", T)
        put("cleanup_pct", float(m.group(1)), "summary: clean up call")

    with reading("servicing_pct"):
        m = find(r"servicing fee on each payment date equal to 1/12 of " + PCT + r" of the pool balance at the beginning of "
                 r"the (?:related collection period|prior month|preceding month)", T)
        put("servicing_pct", float(m.group(1)), "summary: servicing fee (1/12 a month)")

    with reading("other_fees"):
        # The ABS tables' assumptions name no fee or expense (the transaction fees are capped trust
        # expenses the tables do not assume).
        if not ex:
            raise ValueError("ABS tables' assumptions unread")
        if re.search(r"\bfees?\b|\bexpenses?\b", ex, re.I):
            raise ValueError("the ABS tables' assumptions name a fee")
        put("other_fees", 0, "the ABS tables' assumptions name no fee or expense")

    floating: set[str] = set()
    with reading("classes"):
        # Assumed rates: the first "Class ; Interest Rate" table after the assumptions open.
        # 2015 and earlier print them inline ("interest accrues on the Class A-1 notes at 0.40%, the
        # Class A-2a notes at 0.96%, ... the Class A-4 notes as 1.76%, ...").
        rates: dict[str, float] = {}
        m = find(r"interest accrues on (the Class [^\n]*?)(?:,|;)\s*\n", ex)
        if m:
            for mm in re.finditer(r"Class " + CLS + r" notes a[ts] " + PCT, m.group(1)):
                rates[cls_name(mm.group(1))] = float(mm.group(2))
        elif not re.search(r"interest accrues", ex):
            # 2012-2014: the assumptions name no rates; the tables run the notes' own (cover) rates.
            rates = {}
            f["_found"]["rates_note"] = "ABS tables' assumptions name no interest rates: cover rates"
        else:
            # The first "Class ; Interest Rate" table between the assumptions and the sub-pools.
            k0 = next(n for n, (k, v) in enumerate(blocks) if k == "p" and "ABS tables below were prepared" in v)
            k1 = next(n for n, (k, v) in enumerate(blocks) if n > k0 and k == "t" and v and v[0][0] == "Pool")
            tab = next(v for k, v in blocks[k0:k1] if k == "t" and v and v[0][:2] == ["Class", "Interest Rate"])
            for r in tab[1:]:
                mm = re.fullmatch(r"Class " + CLS, r[0])
                v = cell_num(r[1]) if len(r) > 1 else None
                if mm and v is not None:
                    rates[cls_name(mm.group(1))] = v
        if not rates and "rates_note" not in f["_found"]:
            raise ValueError("assumed interest rates unread")
        # Sizes and floating flags: the cover table, or the summary's "Notes" table when the cover's
        # cells run together (2025-B: "325,000,000 217,400,000" in one cell).
        bal: dict[str, float] = {}
        for tab in (v for k, v in blocks if k == "t" and v and v[0][:2] == ["Principal Amount", "Interest Rate"]):
            b, fl, cr = {}, set(), {}
            for r in tab[1:]:
                mm = re.match(r"Class " + CLS + r" notes", r[0], re.I)
                if not mm:
                    continue
                c = cls_name(mm.group(1))
                b[c] = cell_num(r[1]) if len(r) > 2 else None
                cr[c] = cell_num(r[2]) if len(r) > 2 else None
                if len(r) > 2 and re.search(r"SOFR|LIBOR", r[2]):
                    fl.add(c)
            if b and None not in b.values():
                bal, floating = b, fl
                break
        if not bal:
            raise ValueError("no class table with every class's principal amount")
        if not rates:
            if None in cr.values():
                raise ValueError("cover rate unread (floating?) and no assumed rate printed")
            rates = cr
        for mm in re.finditer(r"allocated to (?:the )?Class " + CLS + r" notes in the amount of " + MONEY +
                              r" and to (?:the )?Class " + CLS + r" notes in the amount of " + MONEY, ex, re.I):
            bal[cls_name(mm.group(1))] = num(mm.group(2))
            bal[cls_name(mm.group(3))] = num(mm.group(4))
            f["_found"]["classes_note"] = "ABS tables assume an A-2a/A-2b split other than the cover's"
        # Day counts: "The Class A-1 notes and the floating rate notes will accrue interest on an
        # "actual/360" basis"; the rest "30/360".
        m = find(r"\n(The (?:Class [^\n]{0,120}?)) will accrue interest on an \"actual/360\" basis", T)
        act = set(cls_name(c) for c in re.findall(r"Class " + CLS + r"\b", m.group(1)))
        if re.search(r"floating rate notes", m.group(1)):
            act |= floating
        if not floating <= act:
            raise ValueError("floating rate notes without a day count")
        if not find(r"The notes, except the Class A-1(?: and Class A-2b)? notes(?: and the floating rate notes)?, will accrue "
                    r"interest on a \"30/360\" basis", T):
            raise ValueError("30/360 sentence not found")
        order = lambda c: (c[0], int(re.sub(r"\D", "", c) or 0), c)
        classes = []
        for c in sorted(rates, key=order):
            if bal.get(c) is None:
                raise ValueError(f"class {c} size unread")
            e = {"name": c, "balance": bal[c], "rate": rates[c], "dayCount": "Actual/360" if c in act else "30/360"}
            if c.startswith("A"):
                e["interest_group"] = "A"  # Class A interest pro rata
            g = re.fullmatch(r"(A\d+)[A-Z]", c)
            if g:
                e["principal_group"] = g.group(1)
            classes.append(e)
        if not find(r"Class A Note Interest - to the Class A noteholders, interest due on the Class A notes, pro rata", T):
            raise ValueError("Class A interest pro rata sentence not found")
        if any("principal_group" in c for c in classes) and not find(
                r"Class A-2a notes and the Class A-2b notes are a single class with equal rights to payments of principal "
                r"and interest, which will be made on a pro rata", T):
            refuse.append("Class A-2 split without the pro rata principal sentence")
        put("classes", classes, "assumed rates table; cover sizes (assumed A-2 split); day counts; Class A interest pro rata")

    with reading("replines"):
        if not find(r"assuming that each monthly payment is made on the last day of each month", ex):
            raise ValueError("scheduled payment day unread")
        if not f.get("cutoff", "").endswith("-01"):
            raise ValueError("cutoff not the 1st: first payment month not stated")
        first_pay = f["cutoff"][:7]
        tab = next(v for k, v in blocks if k == "t" and v and v[0][0] == "Pool" and
                   "Aggregate Principal Balance" in " ".join(v[0]))
        col = {}
        for n, h in enumerate(tab[0]):
            for key, rx in (("bal", r"Aggregate Principal Balance"), ("apr", r"APR"),
                            ("orig", r"Original Term"), ("rem", r"Remaining Term")):
                if re.search(rx, h):
                    col[key] = n
        if len(col) != 4:
            raise ValueError(f"sub-pool header unread: {tab[0]}")
        lines, total = [], None
        for r in tab[1:]:
            if re.match(r"Total", r[0]):
                total = cell_num(r[1])
                continue
            if not re.fullmatch(r"\d+", r[0]):
                continue
            balv, apr, orig, rem = (cell_num(r[col[k]]) for k in ("bal", "apr", "orig", "rem"))
            if None in (balv, apr, orig, rem):
                raise ValueError(f"sub-pool {r[0]} unreadable")
            lines.append([balv, apr, first_pay, int(orig), int(rem)])
        if total is not None and abs(total - sum(x[0] for x in lines)) > 0.005:
            refuse.append("sub-pools do not add to their printed total")
        put("replines", lines, f"sub-pools; first scheduled payment {first_pay} (last day of the cutoff month)")

    with reading("reserve_pct_cutoff"):
        m = find(r"will deposit(?:, or cause to be deposited,)? (?:in the reserve account from the net proceeds of the sale "
                 r"of the notes an amount equal to )?(?:at least )?" + MONEY + r",? in the reserve account", T)
        pool = sum(x[0] for x in f["replines"])
        put("reserve_pct_cutoff", round(num(m.group(1)) / pool * 100, 6),
            f"summary: reserve account deposit ${m.group(1)} over the initial pool balance")

    with reading("oc_target_pct"):
        # The definition is a list of terms, "(1) ; ...", "(1) ..." or "· ...", each ending "plus":
        #   the yield supplement overcollateralization amount             (every era)
        #   x% of the initial adjusted pool balance                       (2016-C and later)
        #   the excess, if any, of (a) 1.50% of the current pool balance
        #     over (b) r% of the initial [adjusted] pool balance          (2024-A and earlier)
        m = find(r"\"targeted overcollateralization amount\" for each payment date will be equal to the sum of:?\s*"
                 r"(.{0,700}?\.)(?:\s*\(the amount required to be deposited in the reserve account\)\.)?\s*\n", T)
        terms = [t.strip() for t in re.split(r"(?:^|\s)(?:\(\d\)(?: ;)?|·(?: ;)?)\s", m.group(1)) if t.strip()]
        ys, fixed, excess = False, None, None
        for t in terms:
            t = re.sub(r",? plus$|\.$", "", t).strip()
            if re.fullmatch(r"the yield supplement overcollateralization amount", t, re.I):
                ys = True
            elif (mm := re.fullmatch(PCT + r" of the initial adjusted pool balance", t, re.I)):
                fixed = float(mm.group(1))
            elif (mm := re.fullmatch(r"the excess, if any, of \(a\) " + PCT + r" of the current pool balance over \(b\) "
                                     r"(?:at least )?" + PCT + r" of the initial ((?:adjusted )?pool balance)"
                                     r"(?: \(the amount required to be deposited in the reserve account\))?", t, re.I)):
                excess = (float(mm.group(1)), float(mm.group(2)), mm.group(3))
            else:
                raise ValueError(f"targeted overcollateralization amount term unread: {t[:120]}")
        if not ys:
            raise ValueError("targeted overcollateralization amount without the YSOC term")
        if excess:
            # The excess of a share of the CURRENT pool over the reserve's share of the initial
            # (adjusted) pool: max(fixed x IAPB, 1.5% x pool + (fixed - r) x IAPB) on top of the YSOC.
            base = "initial_adjusted_pool" if excess[2].lower().startswith("adjusted") else "initial_pool"
            put("oc_excess_term", {"pct_of_current_pool": excess[0], f"less_pct_of_{base}": excess[1]},
                "targeted overcollateralization amount: the excess term (not run by the builder)")
            refuse.append(f"OC target = YSOC + {fixed or 0:.2f}% of the initial adjusted pool + the excess of {excess[0]:.2f}% of the current pool over {excess[1]:.2f}% of the "
                          f"initial {excess[2]} (builder-queue/oc-greater-of-sum.md, Ford section)")
        put("oc_target_pct", fixed or 0.0,
            "Credit Enhancement: targeted overcollateralization amount (YSOC plus a share of the initial adjusted pool)"
            + ("" if fixed else "; no fixed share printed"))
        put("oc_base", "initial", "targeted overcollateralization amount: share of the initial adjusted pool balance")

    with reading("ysoc"):
        # Each schedule starts with a "Closing Date" / "Cutoff Date" row; page-break continuations
        # start with a month. 2024-C and later print a second schedule (the stated rate after the
        # floating rate notes are paid in full).
        schedules: list[list[list]] = []
        lab = r"(Closing Date|Cutoff Date|" + MON + r"\s+(\d{4}))"
        for k, rows in blocks:
            if k != "t" or not rows or len(rows[0]) < 2:
                continue
            if not all(len(r) % 2 == 0 and all(re.fullmatch(lab, r[a]) and cell_num(r[a + 1]) is not None
                                               for a in range(0, len(r), 2)) for r in rows):
                continue
            if re.fullmatch(r"Closing Date|Cutoff Date", rows[0][0]):
                schedules.append([])
            elif not schedules:
                continue
            sched = schedules[-1]
            for r in rows:
                for a in range(0, len(r), 2):
                    v = cell_num(r[a + 1])
                    if r[a] == "Closing Date":
                        sched.append([f["closing"][:7], v, 0])
                    elif r[a] == "Cutoff Date":
                        sched.append([f["cutoff"][:7], v, 0])
                    else:
                        mm = re.fullmatch(MON + r"\s+(\d{4})", r[a])
                        sched.append([month_key(mm.group(1), mm.group(2)), v, 1])
        if not schedules:
            raise ValueError("no yield supplement overcollateralization amount schedule")
        for s in schedules:
            s.sort(key=lambda p: (p[2], p[0]))
        if len(schedules) > 2:
            raise ValueError("more than two YSOC schedules")
        if len(schedules) == 2:
            if not (find(r"assuming that the floating rate notes have not yet been paid in full", T)
                    and find(r"assuming that the floating rate notes have been paid in full", T)):
                raise ValueError("two YSOC schedules without the floating rate notes captions")
            # The floating rate notes (A-2b) are paid pro rata with the A-2a: the switch is the
            # Class A-2 payoff.
            fl = [c for c in f.get("classes", []) if c["name"] in floating]
            grp = {c.get("principal_group", c["name"]) for c in fl}
            if len(grp) != 1:
                raise ValueError("floating rate class unread")
            g = grp.pop()
            members = [c["name"] for c in f["classes"] if c.get("principal_group", c["name"]) == g]
            put("ysoc_after_paid", {"classes": members, "schedule": [[p[0], p[1]] for p in schedules[1]]},
                "YSOC schedule assuming the floating rate notes have been paid in full (they pay pro rata with "
                "the rest of their class)")
            # FACTS.md names `ysoc_after_paid`; code/tools/abs/auto.py does not run it yet (the
            # builder change is in code-builder). Drop this line once it does.
            refuse.append("YSOC stated rate changes after the floating rate notes are paid in full "
                          "(ysoc_after_paid emitted; code/ builder does not run it yet)")
        put("ysoc", [[p[0], p[1]] for p in schedules[0]],
            "yield supplement overcollateralization amount schedule (first row: closing/cutoff date)")

    with reading("wal"):
        wal_call, wal_mat, speeds = {}, {}, None
        for k, rows in blocks:
            if k != "t" or len(rows) < 3:
                continue
            heads = [table_classes(c) for c in rows[0]]
            if not heads or not all(heads) or not re.match(r"Payment Date", rows[1][0]):
                continue
            sp = [cell_num(x) for x in rows[1][1:]]
            if None in sp or len(sp) % len(heads):
                raise ValueError(f"speed row unread: {rows[1]}")
            w = len(sp) // len(heads)
            for h, cs in enumerate(heads):
                s = sp[h * w:(h + 1) * w]
                if speeds is None:
                    speeds = s
                elif s != speeds:
                    refuse.append(f"Class {cs[0]} table prints other ABS speeds")
                for r in rows[2:]:
                    vals = [cell_num(x) for x in r[1:]]
                    if len(vals) != len(sp):
                        continue
                    if re.match(r"Weighted Average Life to Call", r[0], re.I):
                        for c in cs:
                            wal_call[c] = vals[h * w:(h + 1) * w]
                    elif re.match(r"Weighted Average Life to Maturity", r[0], re.I):
                        for c in cs:
                            wal_mat[c] = vals[h * w:(h + 1) * w]
        # A "Class A-2" table prints the A-2a and A-2b notes together (one class, pro rata).
        for c in f.get("classes", []):
            g = c.get("principal_group")
            if g and c["name"] not in wal_call and g in wal_call:
                wal_call[c["name"]] = wal_call[g]
                if g in wal_mat:
                    wal_mat[c["name"]] = wal_mat[g]
        names = {c["name"] for c in f.get("classes", [])}
        for d in (wal_call, wal_mat):
            for g in [k for k in d if k not in names]:
                del d[g]
        if not wal_call:
            raise ValueError("no decrement tables")
        put("abs", speeds, "decrement tables")
        put("wal_call", wal_call, "decrement tables: Weighted Average Life to Call")
        if wal_mat:
            put("wal_maturity", wal_mat, "decrement tables: Weighted Average Life to Maturity")

    # The targeted overcollateralization amount includes the YSOC amount: without its schedule the
    # builder would run another target (2025-B once tied that way, the turbo never reaching target).
    if "ysoc" not in f:
        refuse.append("YSOC schedule unread (the OC target includes it)")
    if refuse:
        f["_refuse"] = "; ".join(refuse)
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
