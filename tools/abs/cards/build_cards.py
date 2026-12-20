#!/usr/bin/env python3
"""Download, read, build, gate and file the WF Card Issuance Trust's public tranches as library
deals, each held to the trust's monthly trustee reports (10-D). Deterministic end to end: the
readers are regular expressions over the filings' HTML, the program is the documents' stated terms
and the owner's recorded decisions, and the tie-out is ``tools/gate.py``. No model is called.

    cd <deal-model-library checkout>
    SEC_USER_AGENT="<Company> <contact email>" GATE_ENGINE=http://127.0.0.1:5200 \\
      python tools/abs/cards/build_cards.py [--only WFCIT-2024-A1 ...] [--months 24]

1. list the trust's filings (EDGAR submissions JSON for its CIK and its depositor's): every 10-D
   and 10-D/A, every 424(b);
2. download each 10-D's statement exhibit (EX-99.x, known by what it says it is) and each 424(b)
   into tools/abs/.cache/cards/ (git-ignored; SEC requires a User-Agent naming who asks);
3. read each statement (``wfcit_10d``) and each 424(b) (``wfcit_424b``); one that does not read
   clean is reported and never filled in;
4. for each Class A tranche with a clean 424(b), build run.json from its last ``--months``
   statements (``cards_build``) and write deals/consumer/credit-card/wfcit/<vintage>/<deal>/ with
   the manifest (the 424(b) and every 10-D used, by URL and the sha256 of the bytes downloaded);
5. run the library gate and validator on it, and give a break a reason only where the builder can
   prove it for every break of that class and figure.

Prints one JSON status line per statement that did not read clean and per deal, and appends them
to tools/abs/.cache/cards/status.jsonl. Nothing is committed.

    python tools/abs/cards/build_cards.py --dump-text <accession>   # a filing's pages, as read
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
LIB = HERE.parent.parent.parent
sys.path.insert(0, str(HERE))

import yaml  # noqa: E402

import cards_build  # noqa: E402
import html_pages  # noqa: E402
import wfcit_10d  # noqa: E402
import wfcit_424b  # noqa: E402
import wfcit_program as wp  # noqa: E402
from statement import Statement  # noqa: E402

CACHE = HERE.parent / ".cache" / "cards"
BUILDER = "abs-cards-wfcit-1"
#: The trust, and its depositor (WF Card Funding, LLC), which co-files the 424(b)s.
CIKS = (wp.CIK, "0001833590")
STATEMENT_KIND = "trustee-report-10-d"


# ---- EDGAR ---------------------------------------------------------------------------------------


def fetch(url: str, ua: str) -> Path:
    """The bytes at ``url``, from the cache or EDGAR (SEC's fair-access limit is 10 a second)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", url.split("://", 1)[-1])
    path = CACHE / name
    if not path.exists():
        req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=120) as r:
            path.write_bytes(r.read())
        time.sleep(0.2)
    return path


def filings(ua: str) -> List[Dict[str, str]]:
    """Every 10-D, 10-D/A and 424(b) the trust or its depositor filed, oldest first, one row a
    filing (an accession filed under both CIKs is one filing)."""
    rows: Dict[str, Dict[str, str]] = {}
    for cik in CIKS:
        url = f"https://data.sec.gov/submissions/CIK{cik}.json"
        data = json.loads(fetch(url, ua).read_text())
        pages = [data["filings"]["recent"]]
        for extra in data["filings"].get("files") or []:
            pages.append(json.loads(fetch(f"https://data.sec.gov/submissions/{extra['name']}", ua).read_text()))
        for page in pages:
            for i, form in enumerate(page["form"]):
                if not (form in ("10-D", "10-D/A") or form.startswith("424B")):
                    continue
                acc = page["accessionNumber"][i]
                rows.setdefault(acc, {
                    "accession": acc, "form": form, "filed": page["filingDate"][i],
                    "document": page["primaryDocument"][i], "cik": str(int(cik)),
                })
    return sorted(rows.values(), key=lambda r: (r["filed"], r["accession"]))


class _IndexRows(HTMLParser):
    """A filing index page's document table: (href, type) per row."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: List[Tuple[Optional[str], List[str]]] = []
        self._cells: Optional[List[str]] = None
        self._href: Optional[str] = None
        self._in_td = False

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._cells, self._href = [], None
        elif tag == "td" and self._cells is not None:
            self._in_td = True
            self._cells.append("")
        elif tag == "a" and self._in_td:
            href = dict(attrs).get("href") or ""
            if "/Archives/edgar/data/" in href and self._href is None:
                self._href = href

    def handle_endtag(self, tag):
        if tag == "td":
            self._in_td = False
        elif tag == "tr" and self._cells is not None:
            self.rows.append((self._href, [c.strip() for c in self._cells]))
            self._cells = None

    def handle_data(self, data):
        if self._in_td and self._cells is not None:
            self._cells[-1] += data


def exhibits(f: Dict[str, str], ua: str) -> List[str]:
    """A 10-D's EX-99 exhibits' URLs, from its index page."""
    acc = f["accession"]
    url = f"https://www.sec.gov/Archives/edgar/data/{f['cik']}/{acc.replace('-', '')}/{acc}-index.htm"
    parser = _IndexRows()
    parser.feed(fetch(url, ua).read_text(errors="replace"))
    out = []
    for href, cells in parser.rows:
        if href and any(re.fullmatch(r"EX-99(?:\.\d+)?", c) for c in cells):
            out.append("https://www.sec.gov" + href.split("/ix?doc=")[-1] if href.startswith("/") else href)
    return out


def doc_url(f: Dict[str, str]) -> str:
    return (f"https://www.sec.gov/Archives/edgar/data/{f['cik']}/"
            f"{f['accession'].replace('-', '')}/{f['document']}")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---- reading -------------------------------------------------------------------------------------


def read_statements(rows: List[Dict[str, str]], ua: str, log) -> Tuple[List[Statement], Dict[str, Dict[str, str]]]:
    """Every 10-D's statement, read, one per distribution date (a later filing for a date replaces
    an earlier one, as an amendment does), and each date's source (URL and sha256)."""
    by_date: Dict[str, Tuple[Statement, Dict[str, str]]] = {}
    for f in rows:
        if not f["form"].startswith("10-D"):
            continue
        found = None
        for url in exhibits(f, ua):
            path = fetch(url, ua)
            first = html_pages.html_pages(path.read_bytes())
            head = " ".join((first[0].raw if first else "")[:2000].split())
            if re.search(r"WFCardSeries Monthly Noteholders", head, re.I):
                found = (url, path, first)
                break
        if found is None:
            log({"filing": f["accession"], "form": f["form"], "status": "unreadable",
                 "reason": "no EX-99 exhibit is the WFCardSeries Monthly Noteholders' Statement"})
            continue
        url, path, pages = found
        st = wfcit_10d.read_wells_statement(pages)
        st.accession, st.form, st.filing_date, st.url = f["accession"], f["form"], f["filed"], url
        if st.status != "ok":
            log({"filing": f["accession"], "date": st.distribution_date, "status": st.status,
                 "failures": st.failures[:8]})
        if st.distribution_date:
            by_date[st.distribution_date] = (st, {"kind": STATEMENT_KIND, "url": url, "sha256": sha256(path)})
    dates = sorted(by_date)
    return [by_date[d][0] for d in dates], {d: by_date[d][1] for d in dates}


def read_prospectuses(rows: List[Dict[str, str]], ua: str, log) -> Dict[str, Tuple[Dict[str, Any], Dict[str, str]]]:
    """Each Class A tranche's newest 424(b) that reads clean: ``{series: (read, source)}``. A
    424(b) of another kind (a base prospectus, another trust's) reads empty and is passed over."""
    out: Dict[str, Tuple[Dict[str, Any], Dict[str, str]]] = {}
    for f in rows:
        if not f["form"].startswith("424B"):
            continue
        url = doc_url(f)
        path = fetch(url, ua)
        read = wfcit_424b.read_424b(path.read_bytes())
        if not read:
            continue
        why = wfcit_424b.refusal(read)
        steps = read.get("principal_steps")
        if why is None and steps != [dict(s) for s in wp.PRINCIPAL_STEPS]:
            why = ("its 'Application of WFCardSeries Available Principal Amounts' list does not read as "
                   f"the program's: read {json.dumps(steps)[:300]}, not mapped "
                   f"{read.get('principal_steps_not_mapped') or read.get('principal_steps_unread')}")
        if why:
            log({"filing": f["accession"], "form": f["form"], "series": read.get("series"),
                 "status": "refused", "reason": why})
            continue
        out[read["series"]] = (read, {"kind": f"prospectus-{f['form'].lower()}", "url": url,
                                      "sha256": sha256(path)})
    return out


# ---- filing a deal ---------------------------------------------------------------------------------


def explain(folder: Path, built: Dict[str, Any], series: str, statements: List[Statement]) -> Dict[str, str]:
    """``{(class, metric): reason}`` for each group of breaks every one of which the builder can
    prove the cause of: the note series' figures in a month its share moved within (the
    statement proves it), the series' share of a trust total within half a unit of the share's 6th
    decimal place on that total (the servicer applies its share to 6 places of a percent; harmony
    ``delinked_replay.WFCIT.share_places``), and the tranche's opening Nominal Liquidation Amount in
    the month it was issued."""
    totals = {st.distribution_date: st.collateral for st in statements}
    on_total = {"notes.financeAllocation": "finance_collections",
                "notes.principalAllocation": "principal_collections",
                "notes.investorDefault": wp.GROSS_LOSSES}
    reasons = {(r["class"], r["metric"]): r for r in cards_build.break_reasons(built, series)}
    rounding = ("the servicer applies the share to 6 decimal places of a percent, and each month's "
                "break is within half a unit of that place on the month's trust total")
    groups: Dict[Tuple[str, str], Dict[str, List[str]]] = {}
    unexplained = set()
    for row in csv.DictReader((folder / "tieout" / "trustee.csv").open()):
        if row["status"] != "break":
            continue
        key, month, diff = (row["class"], row["metric"]), row["scenario"], abs(float(row["diff"]))
        r = reasons.get(key)
        why = None
        if r and month in r["months"]:
            why = r["why"]
        elif key[1] in on_total and totals.get(month, {}).get(on_total[key[1]]) is not None:
            if diff <= abs(totals[month][on_total[key[1]]]) * 0.5e-8 + 0.05 + 1e-9:
                why = rounding
        if why is None:
            unexplained.add(key)
        else:
            groups.setdefault(key, {}).setdefault(why, []).append(month)
    return {
        key: "; ".join(f"{why}: {', '.join(months)}" for why, months in kinds.items())[:2000]
        for key, kinds in groups.items()
        if key not in unexplained
    }


def file_deal(series: str, read: Dict[str, Any], source: Dict[str, str], statements: List[Statement],
              statement_sources: Dict[str, Dict[str, str]], reads: List[Dict[str, Any]], months: int,
              engine: str, lib: Path = LIB) -> Dict[str, Any]:
    deal = cards_build.deal_id(series)
    out: Dict[str, Any] = {"deal_id": deal, "series": series}
    built = cards_build.build_run(series, statements, reads, read.get("required_transferor_pct"), months)
    out["months"], out["refused_months"] = len(built["used"]), built["refused"]
    vintage = read["closing_date"][:4]
    folder = lib / "deals" / "consumer" / cards_build.SUBSECTOR / cards_build.SHELF / vintage / deal
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text(json.dumps(built["run"], indent=1) + "\n")
    sources = [source] + [statement_sources[d] for d in built["used"]]
    m = cards_build.manifest(series, read, sources, BUILDER)
    old = folder / "manifest.yaml"
    if old.exists():  # keep the history of an earlier version
        prev = yaml.safe_load(old.read_text()) or {}
        if prev.get("history"):
            m["history"] = prev["history"]
    old.write_text(yaml.safe_dump(m, sort_keys=False, width=100, allow_unicode=True))
    tools = lib / "tools"
    g = subprocess.run([sys.executable, str(tools / "gate.py"), "--engine", engine, str(folder)],
                       capture_output=True, text=True, cwd=lib)
    if g.returncode == 0:
        reasons = explain(folder, built, series, statements)
        man = yaml.safe_load(old.read_text())
        for b in (man.get("tieout") or {}).get("breaks") or []:
            why = reasons.get((b["class"], b["metric"]))
            if why:
                b["reason"] = why
        old.write_text(yaml.safe_dump(man, sort_keys=False, width=100, allow_unicode=True))
    v = subprocess.run([sys.executable, str(tools / "validate.py"), str(folder)],
                       capture_output=True, text=True, cwd=lib)
    man = yaml.safe_load(old.read_text())
    t = man.get("tieout") or {}
    out.update(status="filed" if g.returncode == 0 and v.returncode == 0 else "gate-or-validator-failed",
               tieout=f"{(t.get('counts') or {}).get('tie')}/{(t.get('counts') or {}).get('cells')}",
               breaks_unexplained=[f"{b['class']} {b['metric']} x{b['cells']}"
                                   for b in t.get("breaks") or [] if not b.get("reason")],
               folder=str(folder.relative_to(lib)))
    if out["status"] != "filed":
        out["gate"], out["validate"] = (g.stdout + g.stderr)[-1500:], (v.stdout + v.stderr)[-1500:]
    return out


def dump_text(accession: str, ua: str) -> None:
    """A filing's documents as the readers see them: each page's raw text and data tables."""
    rows = [f for f in filings(ua) if f["accession"] == accession]
    if not rows:
        sys.exit(f"no 10-D or 424(b) of the trust has accession {accession}")
    f = rows[0]
    urls = exhibits(f, ua) if f["form"].startswith("10-D") else [doc_url(f)]
    for url in urls:
        print(f"######## {url}")
        for n, p in enumerate(html_pages.html_pages(fetch(url, ua).read_bytes()), 1):
            print(f"======== page {n}\n{p.raw}")
            for t in p.tables:
                print(f"-------- table (caption {t.get('caption')!r}, {t['header_row_count']} header rows)")
                for r in t["rows"]:
                    print("   ", r)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", help="deal ids, e.g. WFCIT-2024-A1")
    ap.add_argument("--months", type=int, default=cards_build.WINDOW,
                    help=f"statements each deal is held to (default {cards_build.WINDOW})")
    ap.add_argument("--dump-text", metavar="ACCESSION")
    a = ap.parse_args(argv)
    ua = os.environ.get("SEC_USER_AGENT")
    if not ua:
        sys.exit("set SEC_USER_AGENT to '<Company> <contact email>' (SEC fair-access policy)")
    if a.dump_text:
        dump_text(a.dump_text, ua)
        return 0
    engine = os.environ.get("GATE_ENGINE", "http://127.0.0.1:5200")
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / "status.jsonl").open("a") as fh:
        def log(rec: Dict[str, Any]) -> None:
            fh.write(json.dumps(rec) + "\n")
            print(json.dumps({k: v for k, v in rec.items() if k != "trace"}))

        rows = filings(ua)
        statements, statement_sources = read_statements(rows, ua, log)
        log({"trust": wp.TRUST_NAME, "statements": len(statements),
             "clean": sum(st.status == "ok" for st in statements),
             "first": statements[0].distribution_date if statements else None,
             "last": statements[-1].distribution_date if statements else None})
        tranches = read_prospectuses(rows, ua, log)
        reads = [r for r, _ in tranches.values()]
        for series, (read, source) in sorted(tranches.items()):
            deal = cards_build.deal_id(series)
            if a.only and deal not in a.only:
                continue
            try:
                res = file_deal(series, read, source, statements, statement_sources, reads, a.months, engine)
            except Exception as e:  # noqa: BLE001 - one deal's failure is reported, the rest go on
                res = {"deal_id": deal, "series": series, "status": "error",
                       "reason": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}
            log(res)
    return 0


if __name__ == "__main__":
    sys.exit(main())
