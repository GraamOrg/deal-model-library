#!/usr/bin/env python3
"""Read a FFELP student loan trust's facts off its 424(b)(5) prospectus supplement (EDGAR HTML).

Deterministic: BeautifulSoup + regular expressions, no model. Built for the SLM Student Loan Trust
(2010-2014) and Navient Student Loan Trust (2014-2015) shelves, which share one template:

* the cover's class table (principal, LIBOR margin);
* Annex A's composition table (pool balance, borrowers, borrower rate, index shares and special
  allowance spreads);
* Exhibit I's assumptions (cutoff, closing, first distribution, index levels, note rates, fees,
  reserve, optional redemption) and its tables: weighted average lives, expected maturities and
  each class's percentages of original principal at each printed CPR;
* the glossary's Specified Overcollateralization Amount.

    python ffelp_parse.py <424b5.htm> > facts.json

Every fact carries where it was read (`_found`); a fact the document does not state is absent,
never guessed, and the builder refuses a deal missing one it needs.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup, NavigableString, Tag

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], 1)}
DATE = r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s*(\d{4})"
MONEY = r"\$\s*([\d,]+(?:\.\d+)?)"
PCT = r"([\d.]+)\s*%"


def norm(s: str) -> str:
    s = s.replace("\xa0", " ").replace("\u2009", " ").replace("\u200b", "")
    s = s.replace("\u201c", '"').replace("\u201d", '"').replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s+", " ", s).strip()


def to_date(m) -> str:
    return dt.date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2))).isoformat()


def num(s: str) -> float:
    return float(s.replace(",", "").replace("$", "").strip())


class Doc:
    """The document as a sequence of blocks: ('p', text) or ('t', rows of cell texts)."""

    def __init__(self, html: str):
        soup = BeautifulSoup(html, "lxml")
        for x in soup(["script", "style"]):
            x.decompose()
        self.blocks: list[tuple[str, object]] = []
        buf: list[str] = []

        def flush():
            t = norm(" ".join(buf))
            if t:
                self.blocks.append(("p", t))
            buf.clear()

        def walk(node):
            for ch in node.children:
                if isinstance(ch, NavigableString):
                    buf.append(str(ch))
                elif isinstance(ch, Tag):
                    if ch.name == "table":
                        flush()
                        rows = []
                        for tr in ch.find_all("tr"):
                            cells = [norm(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
                            cells = [c for c in cells if c not in ("", "$", "%", ")")]
                            if cells:
                                rows.append(merge_cells(cells))
                        if rows:
                            self.blocks.append(("t", rows))
                    elif ch.name in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"):
                        flush()
                        walk(ch)
                        flush()
                    else:
                        walk(ch)

        walk(soup.body or soup)
        flush()
        self.text = "\n".join(b[1] if b[0] == "p" else " | ".join(" ; ".join(r) for r in b[1])
                              for b in self.blocks)

    def tables_after(self, pattern: str, within: int = 8):
        """Tables in the `within` blocks after the first paragraph matching pattern, each with the
        paragraphs between (its caption)."""
        rx = re.compile(pattern, re.I)
        for i, (k, v) in enumerate(self.blocks):
            if k == "p" and rx.search(v):
                return [(j, b[1]) for j, b in enumerate(self.blocks[i + 1:i + 1 + within], i + 1) if b[0] == "t"]
        return []


def merge_cells(cells: list[str]) -> list[str]:
    """EDGAR tables split '11.58' from a trailing '%' or a leading '$' into cells of their own."""
    out: list[str] = []
    for c in cells:
        if out and re.fullmatch(r"%|\)", c):
            out[-1] += c
        else:
            out.append(c)
    return out


def find(rx: str, text: str, flags=re.I | re.S):
    return re.search(rx, text, flags)


# A table's "$" and "%" cells are dropped by Doc, so a value read from a table row carries neither.
CELL_MONEY = r"\$?\s*([\d,]+(?:\.\d+)?)"
CELL_PCT = r"([\d.]+)\s*%?"


def facts_reader():
    """The facts dict, put(), and reading(what): a block that reads one fact. A block whose pattern
    does not match leaves its facts absent (the builder then refuses the deal naming them) and
    records why under `_unread`, so one unread fact never hides the others."""
    f: dict = {"_found": {}, "_unread": {}}

    def put(key, value, how):
        f[key] = value
        f["_found"][key] = how

    @contextlib.contextmanager
    def reading(what):
        try:
            yield
        except (AttributeError, StopIteration, IndexError, ValueError, KeyError, TypeError) as e:
            f["_unread"][what] = f"{type(e).__name__}: {e}"

    return f, put, reading


def parse(html: str) -> dict:
    doc = Doc(html)
    # A page's running number ("I-2", "S-14") or "Table of Contents" can fall inside a sentence.
    T = re.sub(r"\n(?:[A-Z]{1,2}-\d+|Table of Contents)\n", " ", doc.text)
    f, put, reading = facts_reader()

    with reading("name"):
        m = find(r"(SLM|Navient) Student Loan Trust (\d{4})-(\d+)", T)
        shelf = m.group(1)
        put("name", f"{shelf} Student Loan Trust {m.group(2)}-{m.group(3)}", "cover")
        put("deal_id", f"{'SLMA' if shelf == 'SLM' else 'NAVSL'}-{m.group(2)}-{m.group(3)}", "cover")
        put("shelf", shelf.lower(), "cover")

    # Exhibit I's assumptions: the section after its heading.
    ex = T[T.lower().rfind("additional assumptions"):]
    if len(ex) > 60000:
        ex = ex[:60000]
    with reading("cutoff"):
        m = find(r"statistical cutoff date[^.;]*? is " + DATE, ex) or find(r"cutoff date[^.;]*? is " + DATE, ex)
        put("cutoff", to_date(m), "Exhibit I")
    with reading("closing"):
        m = find(r"closing date will be " + DATE, ex)
        put("closing", to_date(m), "Exhibit I")
    with reading("first_dist"):
        m = find(r"distributions begin on " + DATE, ex)
        put("first_dist", to_date(m), "Exhibit I")
        put("pay_day", int(m.group(2)), "Exhibit I")
    def index_level(name):
        """'<name> rate of 0.06% prior to March 1, 2012 and 0.08% on and after March 1, 2012' or
        'before February 1, 2010, a <name> rate of 0.18% and on or after February 1, 2010, a <name>
        rate of 0.12%': the last level stated is the one in force from the projection on."""
        m = find(name + r"(?: rate)? of " + PCT + r"((?:(?!;|\n).){0,160})", ex)
        if not m:
            return None
        later = re.findall(r"(?:and|,)\s*(?:a " + name + r"(?: rate)? of )?([\d.]+)\s*%\s*(?:on|from)", m.group(2), re.I) \
            or re.findall(r"after " + DATE + r",?\s*a " + name + r"(?: rate)? of ([\d.]+)\s*%", m.group(0), re.I)
        last = later[-1] if later else m.group(1)
        return float(last[-1] if isinstance(last, tuple) else last)

    with reading("tbill"):
        v = index_level(r"91-day Treasury bill")
        if v is not None:
            put("tbill", v, "Exhibit I")
    with reading("libor"):
        v = index_level(r"(?:one|1)-month LIBOR")
        if v is not None:
            put("libor", v, "Exhibit I")
    with reading("cp"):
        v = index_level(r"three-month commercial paper")
        if v is not None:
            put("cp", v, "Exhibit I")
    rates = {}
    for m in re.finditer(r"class ([A-Z](?:\s?-\s?\d+)?) notes:?\s*" + PCT, ex, re.I):  # "class A -2 notes: 0.81%"
        rates[re.sub(r"[\s-]", "", m.group(1).upper())] = float(m.group(2))
    put("note_rates", rates, "Exhibit I")
    with reading("admin_fee"):
        m = find(r"administration fee equal to " + MONEY, ex)
        put("admin_fee", num(m.group(1)), "Exhibit I")
    with reading("servicing_per_borrower"):
        m = find(r"\(i\) " + MONEY + r" per month per borrower for trust student loans that are in in-school status, "
                 r"\(ii\) " + MONEY + r" per month per borrower for trust student loans that are in grace status and "
                 r"\(iii\) " + MONEY + r" per month per borrower for all other", ex)
        if m:
            # Tiered by status: the model runs every borrower at the all-other rate, the rate of a
            # loan in repayment (in-school and grace loans move to it within their status period).
            put("servicing_tiers", {"in_school": num(m.group(1)), "grace": num(m.group(2)),
                                    "other": num(m.group(3))}, "Exhibit I")
            put("servicing_per_borrower", num(m.group(3)), "Exhibit I (all-other tier)")
        else:
            m = find(r"equal (?:to )?" + MONEY + r" per month per borrower", ex)
            put("servicing_per_borrower", num(m.group(1)), "Exhibit I")
    with reading("servicing_cap_pct"):
        m = find(r"exceed the sum of \(i\) 1\s*/\s*12 of " + PCT + r" of the (?:aggregate )?outstanding principal balance of "
                 r"the trust's non-consolidation loans and \(ii\) 1\s*/\s*12 of " + PCT + r" of the (?:aggregate )?outstanding "
                 r"principal balance of the trust's consolidation loans", ex)
        if m:
            put("servicing_cap_split", {"non_consolidation": float(m.group(1)), "consolidation": float(m.group(2))}, "Exhibit I")
        else:
            m = find(r"exceed 1\s*/\s*12 of " + PCT, ex)
            put("servicing_cap_pct", float(m.group(1)), "Exhibit I")
    with reading("reserve_initial"):
        m = find(r"reserve account has an initial balance equal to " + MONEY, ex)
        put("reserve_initial", num(m.group(1)), "Exhibit I")
    with reading("reserve_pct"):
        m = find(r"reserve account has an initial balance.*?(?:prior to the " + r"(\w+ \d{4}) distribution date, )?" + PCT + r" of the Pool Balance", ex)
        put("reserve_pct", float(m.group(2)), "Exhibit I")
    with reading("reserve_step"):
        m2 = find(r"on or after the (\w+ \d{4}) distribution date, " + PCT + r" of the Pool Balance", ex)
        if m2:
            mon, yr = m2.group(1).split()
            put("reserve_step_date", dt.date(int(yr), MONTHS[mon.lower()], f["pay_day"]).isoformat(), "Exhibit I")
            put("reserve_pct_after", float(m2.group(2)), "Exhibit I")
    with reading("reserve_floor"):
        m = find(r"of the Pool Balance and \(2\) " + MONEY, ex)
        if m:
            put("reserve_floor", num(m.group(1)), "Exhibit I")
    with reading("cap_int"):
        # A capitalized interest account: cash at closing, counted in the Adjusted Pool Balance and
        # released into Available Funds on the dates Exhibit I gives ("funds on deposit ... in excess
        # of the amount set forth opposite the related distribution date in such table"), the rest on
        # one last date ("on the May 2017 distribution date, all funds remaining on deposit").
        m = find(r"capitalized interest account has an initial balance (?:equal to|of) " + MONEY, ex)
        if m:
            put("cap_int_initial", num(m.group(1)), "Exhibit I")
            rest = ex[m.end():m.end() + 3000]
            last = find(r"on the (\w+) (\d{4}) distribution date, all funds remaining on deposit in the "
                        r"capitalized interest account", rest)
            put("cap_int_final", f"{int(last.group(2)):04d}-{MONTHS[last.group(1).lower()]:02d}", "Exhibit I")
            steps = []
            if find(r"in excess of the amount set forth opposite the related distribution date", rest[:last.start() + 400]):
                tab = rest[rest.find("Capitalized Interest Account Balance"):]
                tab = tab[:re.search(r"\n|[•·] ;", tab[40:]).start() + 40] if re.search(r"\n|[•·] ;", tab[40:]) else tab
                for mm in re.finditer(r"(\w+) (\d{4}) ; " + CELL_MONEY, tab):
                    steps.append([f"{int(mm.group(2)):04d}-{MONTHS[mm.group(1).lower()]:02d}", num(mm.group(3))])
                if not steps:
                    raise ValueError("the capitalized interest account's release table is unread")
            put("cap_int_steps", steps, "Exhibit I: the account's balance after each listed distribution date")
            r = find(r"capitalized interest account[^.]{0,200}?reinvested in eligible investments at the assumed "
                     r"reinvestment rate of " + PCT, ex) or find(r"assumed reinvestment rate of " + PCT, ex)
            if r:
                put("reinvest_rate", float(r.group(1)), "Exhibit I: the accounts' assumed reinvestment rate")
    with reading("cleanup_pct"):
        m = find(r"falls below " + PCT + r" of the Initial Pool Balance", ex)
        put("cleanup_pct", float(m.group(1)), "Exhibit I")

    # Cover: class principal and margin.
    with reading("classes"):
        classes = []
        for m in re.finditer(r"Floating Rate Class ([A-Z](?:-\d+)?) Notes ; \$?\s*([\d,]+) ; (?:1|one)-month LIBOR plus ;? ?" + CELL_PCT, T, re.I):
            name = m.group(1).upper().replace("-", "")
            if name in {c["name"] for c in classes}:
                continue
            classes.append({"name": name, "balance": num(m.group(2)), "margin": float(m.group(3)),
                            "wal_rate": rates.get(name, rates.get(name[0]))})
        put("classes", classes, "cover")

    # Annex A's composition (a table: its "$" and "%" cells are dropped).
    with reading("pool"):
        m = find(r"Aggregate Outstanding Principal Balance ; " + CELL_MONEY, T)
        put("pool", num(m.group(1)), "Annex A")
    with reading("borrowers"):
        m = find(r"Number of Borrowers ; ([\d,]+)", T)
        put("borrowers", int(num(m.group(1))), "Annex A")
    with reading("borrower_rate"):
        m = find(r"Weighted Average Annual (?:Borrower )?Interest Rate ; " + CELL_PCT, T)
        how = "Annex A"
        if not m:
            m = find(r"weighted average annual borrower interest rate of the initial trust student loans was approximately " + PCT, T)
            how = "summary"
        put("borrower_rate", float(m.group(1)), how)
    with reading("tbill_share"):
        m = find(r"Percentage of Aggregate Outstanding Principal Balance\s*-\s*Treasury Bill ; " + CELL_PCT, T)
        put("tbill_share", float(m.group(1)) / 100 if m else 0.0, "Annex A")
    with reading("sap_margin_tbill"):
        m = find(r"spread for special allowance payments to the 91-day Treasury bill rate was " + PCT, T)
        if m:
            put("sap_margin_tbill", float(m.group(1)), "Annex A")
    with reading("sap_margin_libor"):
        m = find(r"special allowance payments to the one-month LIBOR index was " + PCT, T)
        if m:
            put("sap_margin_libor", float(m.group(1)), "Annex A")
    with reading("sap_margin_cp"):
        m = find(r"special allowance payments to the three-month commercial paper rate was " + PCT, T)
        if m:
            put("sap_margin_cp", float(m.group(1)), "Annex A")
    with reading("consolidation_share"):
        if "servicing_cap_split" in f:
            t = next(b[1] for b in doc.blocks if b[0] == "t" and re.search(r"BY LOAN TYPE", " ".join(b[1][0]), re.I)) \
                if any(b[0] == "t" and re.search(r"BY LOAN TYPE", " ".join(b[1][0]), re.I) for b in doc.blocks) else \
                next(b[1] for i, b in enumerate(doc.blocks) if b[0] == "t" and i and re.search(r"BY LOAN TYPE", doc.blocks[i - 1][1] if doc.blocks[i - 1][0] == "p" else ""))
            consol = total = 0.0
            for r in t:
                if len(r) >= 3 and re.fullmatch(r"[\d,]+", r[2]):
                    if re.match(r"Total", r[0], re.I):
                        total = num(r[2])
                    elif re.search(r"Consolidation", r[0], re.I):
                        consol += num(r[2])
            share = consol / total
            cap = f["servicing_cap_split"]
            put("consolidation_share", round(share, 6), "Annex A loan type")
            # The cap on the pool as it stands at the cutoff (the shares drift as it runs off).
            put("servicing_cap_pct", round(cap["consolidation"] * share + cap["non_consolidation"] * (1 - share), 6),
                "Exhibit I cap split, weighted by the Annex A loan-type shares at the cutoff")

    with reading("spec_oc"):
        # The glossary prints the term as '" Specified Overcollateralization Amount " means', each
        # lettered clause as a list item ('(a) ; 4.50% ...').
        m = find(r'"\s*Specified Overcollateralization Amount\s*"\s*means.{0,120}?greater of:?\s*\(a\)\s*;?\s*' + PCT
                 + r" of the Adjusted Pool Balance.{0,200}?\(b\)\s*;?\s*" + MONEY, T)
        if m:
            put("spec_oc_pct", float(m.group(1)), "glossary")
            put("spec_oc_floor", num(m.group(2)), "glossary")
        else:
            # Older trusts: '" Specified Overcollateralization Amount " means $3,000,000.'
            m = find(r'"\s*Specified Overcollateralization Amount\s*"\s*means\s*' + MONEY + r"\s*\.", T)
            if m:
                put("spec_oc_pct", 0.0, "glossary (a fixed amount)")
                put("spec_oc_floor", num(m.group(1)), "glossary (a fixed amount)")

    # Exhibit I tables.
    tables = []
    # The speeds the tables are printed at: CPR, or a "pricing prepayment curve" (PPC) that runs
    # consolidation and non-consolidation loans at different CPRs.
    with reading("speed_basis"):
        m = find(r"Weighted Average Lives and Expected Maturities of the Notes\s*at Various (CPR|PPC) Percentages", T)
        put("speed_basis", m.group(1).upper(), "Exhibit I")
        if m.group(1).upper() == "PPC":
            m = find(r"For consolidation loans, the PPC applies a constant prepayment rate[^.]*? of " + PCT
                     + r"\.\s*For non-consolidation loans, the PPC applies a CPR of " + PCT, T)
            if m:
                put("ppc", {"consolidation_cpr": float(m.group(1)), "non_consolidation_cpr": float(m.group(2))}, "Exhibit I")
    with reading("cpr tables"):
        tables = [b[1] for b in doc.blocks[[i for i, b in enumerate(doc.blocks) if b[0] == "p" and re.search(r"CPR Tables", b[1])][-1]:] if b[0] == "t"]
    with reading("wal"):
        wal_t = next(t for t in tables if any(re.match(r"Weighted Average Life", r[0], re.I) for r in t))
        hdr = next(r for r in wal_t if re.match(r"Weighted Average Life", r[0], re.I))
        cprs = [float(c.rstrip("%")) for c in hdr[1:]]
        put("cpr", cprs, "Exhibit I")
        wal, em = {}, {}
        for r in wal_t:
            mm = re.match(r"Class ([A-Z](?:-\d+)?) Notes", r[0], re.I)
            if mm and len(r) == len(cprs) + 1 and re.fullmatch(r"[\d.]+", r[1]):
                wal[mm.group(1).upper().replace("-", "")] = [float(x) for x in r[1:]]
        put("wal", wal, "Exhibit I")
        # Expected maturity dates follow the WAL rows: in the same table, or in the paragraph or
        # table after it (under its own "Expected Maturity Date" caption).
        em_text = " ".join(" ".join(r) for r in wal_t)
        idx = doc.blocks.index(("t", wal_t))
        for b in doc.blocks[idx + 1: idx + 3]:
            em_text += " " + (b[1] if b[0] == "p" else " ".join(" ".join(r) for r in b[1]))
        for mm in re.finditer(r"Class ([A-Z](?:-\d+)?) Notes((?: " + DATE + r")+)", em_text, re.I):
            ds = [to_date(x) for x in re.finditer(DATE, mm.group(2))]
            if len(ds) == len(cprs):
                em[mm.group(1).upper().replace("-", "")] = ds
        put("expected_maturity_by_class", em, "Exhibit I")
        last = {}
        for j, c in enumerate(cprs):
            last[f"{c:g}"] = max(v[j] for v in em.values()) if em else None
        put("expected_maturity", last, "Exhibit I")

    # Decrement tables, in class order.
    with reading("decrement"):
        dec, dates = {}, None
        dec_tables = [t for t in tables if t and re.match(r"Distribution Date", t[0][0], re.I)]
        for cls, t in zip([c["name"] for c in f["classes"]], dec_tables):
            rows = t[1:]
            ds, cols = [], {f"{c:g}": [] for c in f["cpr"]}
            for r in rows:
                if re.match(r"Closing Date", r[0], re.I):
                    continue
                mm = re.match(r"(\w+) (\d{4})", r[0])
                ds.append(f"{int(mm.group(2)):04d}-{MONTHS[mm.group(1).lower()]:02d}")
                for c, v in zip(f["cpr"], r[1:]):
                    cols[f"{c:g}"].append(0.0 if v.startswith("*") else float(v.rstrip("%").lstrip("*")))
            dec[cls] = cols
            dates = dates or ds
        put("decrement_dates", dates, "Exhibit I")
        put("decrement", dec, "Exhibit I")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
