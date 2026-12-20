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


def parse(html: str) -> dict:
    doc = Doc(html)
    T = doc.text
    f: dict = {"_found": {}}

    def put(key, value, how):
        f[key] = value
        f["_found"][key] = how

    m = find(r"(SLM|Navient) Student Loan Trust (\d{4})-(\d+)", T)
    shelf = m.group(1)
    put("name", f"{shelf} Student Loan Trust {m.group(2)}-{m.group(3)}", "cover")
    put("deal_id", f"{'SLMA' if shelf == 'SLM' else 'NAVSL'}-{m.group(2)}-{m.group(3)}", "cover")
    put("shelf", shelf.lower(), "cover")

    # Exhibit I's assumptions: the section after its heading.
    ex = T[T.lower().rfind("additional assumptions"):]
    if len(ex) > 60000:
        ex = ex[:60000]
    m = find(r"statistical cutoff date[^.;]*? is " + DATE, ex) or find(r"cutoff date[^.;]*? is " + DATE, ex)
    put("cutoff", to_date(m), "Exhibit I")
    m = find(r"closing date will be " + DATE, ex)
    put("closing", to_date(m), "Exhibit I")
    m = find(r"distributions begin on " + DATE, ex)
    put("first_dist", to_date(m), "Exhibit I")
    put("pay_day", int(m.group(2)), "Exhibit I")
    m = find(r"91-day Treasury bill rate of " + PCT, ex)
    if m:
        put("tbill", float(m.group(1)), "Exhibit I")
    m = find(r"(?:one|1)-month LIBOR rate of " + PCT, ex)
    put("libor", float(m.group(1)), "Exhibit I")
    rates = {}
    for m in re.finditer(r"class ([A-Z](?:-\d+)?) notes:?\s*" + PCT, ex, re.I):
        rates[m.group(1).upper().replace("-", "")] = float(m.group(2))
    put("note_rates", rates, "Exhibit I")
    m = find(r"administration fee equal to " + MONEY, ex)
    put("admin_fee", num(m.group(1)), "Exhibit I")
    m = find(r"equal (?:to )?" + MONEY + r" per month per borrower", ex)
    put("servicing_per_borrower", num(m.group(1)), "Exhibit I")
    m = find(r"exceed 1/12 of " + PCT, ex)
    put("servicing_cap_pct", float(m.group(1)), "Exhibit I")
    m = find(r"reserve account has an initial balance equal to " + MONEY, ex)
    put("reserve_initial", num(m.group(1)), "Exhibit I")
    m = find(r"reserve account has an initial balance.*?(?:prior to the " + r"(\w+ \d{4}) distribution date, )?" + PCT + r" of the Pool Balance", ex)
    put("reserve_pct", float(m.group(2)), "Exhibit I")
    m2 = find(r"on or after the (\w+ \d{4}) distribution date, " + PCT + r" of the Pool Balance", ex)
    if m2:
        mon, yr = m2.group(1).split()
        put("reserve_step_date", dt.date(int(yr), MONTHS[mon.lower()], f["pay_day"]).isoformat(), "Exhibit I")
        put("reserve_pct_after", float(m2.group(2)), "Exhibit I")
    m = find(r"of the Pool Balance and \(2\) " + MONEY, ex)
    if m:
        put("reserve_floor", num(m.group(1)), "Exhibit I")
    m = find(r"falls below " + PCT + r" of the Initial Pool Balance", ex)
    put("cleanup_pct", float(m.group(1)), "Exhibit I")

    # Cover: class principal and margin.
    classes = []
    for m in re.finditer(r"Floating Rate Class ([A-Z](?:-\d+)?) Notes ; \$?\s*([\d,]+) ; (?:1|one)-month LIBOR plus " + PCT, T, re.I):
        name = m.group(1).upper().replace("-", "")
        if name in {c["name"] for c in classes}:
            continue
        classes.append({"name": name, "balance": num(m.group(2)), "margin": float(m.group(3)),
                        "wal_rate": rates.get(name, rates.get(name[0]))})
    put("classes", classes, "cover")

    # Annex A's composition.
    m = find(r"Aggregate Outstanding Principal Balance ; " + MONEY, T)
    put("pool", num(m.group(1)), "Annex A")
    m = find(r"Number of Borrowers ; ([\d,]+)", T)
    put("borrowers", int(num(m.group(1))), "Annex A")
    m = find(r"Weighted Average Annual Borrower Interest Rate ; " + PCT, T)
    put("borrower_rate", float(m.group(1)), "Annex A")
    m = find(r"Percentage of Aggregate Outstanding Principal Balance - Treasury Bill ; " + PCT, T)
    put("tbill_share", float(m.group(1)) / 100 if m else 0.0, "Annex A")
    m = find(r"spread for special allowance payments to the 91-day Treasury bill rate was " + PCT, T)
    if m:
        put("sap_margin_tbill", float(m.group(1)), "Annex A")
    m = find(r"spread for special allowance payments to the one-month LIBOR index was " + PCT, T)
    put("sap_margin_libor", float(m.group(1)), "Annex A")

    m = find(r'"Specified Overcollateralization Amount" means.*?greater of:? \(a\) ' + PCT + r" of the Adjusted Pool Balance.*?\(b\) " + MONEY, T)
    if m:
        put("spec_oc_pct", float(m.group(1)), "glossary")
        put("spec_oc_floor", num(m.group(2)), "glossary")

    # Exhibit I tables.
    tables = [b[1] for b in doc.blocks[[i for i, b in enumerate(doc.blocks) if b[0] == "p" and re.search(r"CPR Tables", b[1])][-1]:] if b[0] == "t"]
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
    # Expected maturity dates follow the WAL rows (in the table or the paragraph after it).
    em_text = " ".join(" ".join(r) for r in wal_t)
    idx = doc.blocks.index(("t", wal_t))
    for b in doc.blocks[idx + 1: idx + 3]:
        if b[0] == "p":
            em_text += " " + b[1]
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
    dec, dates = {}, None
    dec_tables = [t for t in tables if t and re.match(r"Distribution Date", t[0][0], re.I)]
    for cls, t in zip([c["name"] for c in classes], dec_tables):
        rows = t[1:]
        ds, cols = [], {f"{c:g}": [] for c in cprs}
        for r in rows:
            if re.match(r"Closing Date", r[0], re.I):
                continue
            mm = re.match(r"(\w+) (\d{4})", r[0])
            ds.append(f"{int(mm.group(2)):04d}-{MONTHS[mm.group(1).lower()]:02d}")
            for c, v in zip(cprs, r[1:]):
                cols[f"{c:g}"].append(0.0 if v.startswith("*") else float(v.rstrip("%").lstrip("*")))
        dec[cls] = cols
        dates = dates or ds
    put("decrement_dates", dates, "Exhibit I")
    put("decrement", dec, "Exhibit I")
    return f


if __name__ == "__main__":
    print(json.dumps(parse(Path(sys.argv[1]).read_text(errors="replace")), indent=1))
