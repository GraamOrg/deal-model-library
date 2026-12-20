#!/usr/bin/env python3
"""Download, parse, model, gate and file consumer ABS deals into the library. Deterministic end to end.

    cd <deal-model-library checkout>
    SEC_USER_AGENT="<Company> <contact email>" GATE_ENGINE=http://127.0.0.1:5200 \
      python tools/abs/build_deals.py [--only NAVSL-2014-7 ...] [--family slm navient eart]
          [--dump-text DIR] [--parse-only]

For each row of tools/abs/deals.csv:

1. download the 424(b) from EDGAR into tools/abs/.cache/ (git-ignored; SEC asks every client to
   send a User-Agent naming who it is, so SEC_USER_AGENT is required);
2. read its facts with the family's parser (ffelp_parse.py for SLM / Navient, auto_parse.py for
   Exeter, auto_parse_prime.py for the captive prime shelves) and refuse the deal if a fact the
   model needs is missing (--dump-text DIR writes the text each parser saw, and a refused deal's
   facts, under DIR; --parse-only stops here);
3. compare the facts with tools/abs/fixtures/<deal>.facts.json where one exists (hand-checked
   facts of the first deals) and print any difference;
4. build run.json (ffelp: rep lines fitted to the 0% CPR run-off; auto: the printed pools);
5. write deals/consumer/<subsector>/<shelf>/<vintage>/<deal>/ with the manifest (the document's
   EDGAR URL and the sha256 of the bytes downloaded), run the library gate and validator on it.

Every deal's outcome goes to tools/abs/.cache/status.jsonl. Nothing is committed: review, run
tools/build_catalog.py, tools/ci.sh, then commit.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import traceback
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent.parent
sys.path.insert(0, str(HERE))

import auto  # noqa: E402
import auto_parse  # noqa: E402
import auto_parse_ally  # noqa: E402
import auto_parse_carmax  # noqa: E402
import auto_parse_hyundai  # noqa: E402
import auto_parse_prime  # noqa: E402
import auto_parse_sdart  # noqa: E402
import calibrate  # noqa: E402
import export  # noqa: E402
import ffelp_parse  # noqa: E402

CACHE = HERE / ".cache"
NEEDS = {
    "ffelp": ["name", "deal_id", "cutoff", "closing", "first_dist", "pay_day", "classes",
              "pool", "borrowers", "borrower_rate", "admin_fee",
              "servicing_per_borrower", "servicing_cap_pct", "reserve_initial", "reserve_pct",
              "spec_oc_pct", "spec_oc_floor", "cleanup_pct", "cpr", "wal", "decrement",
              "decrement_dates", "expected_maturity"],
    "auto": ["name", "deal_id", "cutoff", "closing", "first_dist", "pay_day", "classes",
             "servicing_pct", "other_fees", "reserve_pct_cutoff", "oc_target_pct",
             "cleanup_pct", "replines", "abs", "wal_call"],
}
# The captive prime shelves share one parser (auto_parse_prime.py); it checks the trust it read
# against the row's deal_name.
PRIME = ("ford", "toyota", "honda", "gmcar", "woart", "narot")
FAMILY = {"slm": "ffelp", "navient": "ffelp", "eart": "auto", "carmax": "auto", "ally": "auto",
          "hyundai": "auto", "sdart": "auto", "drive": "auto", **{k: "auto" for k in PRIME}}
PARSER = {"slm": ffelp_parse, "navient": ffelp_parse, "eart": auto_parse, "carmax": auto_parse_carmax,
          "ally": auto_parse_ally, "hyundai": auto_parse_hyundai, "sdart": auto_parse_sdart,
          "drive": auto_parse_sdart, **{k: auto_parse_prime for k in PRIME}}


def download(url: str, ua: str) -> Path:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / f"{url.split('/data/')[-1].replace('/', '_')}"
    if not path.exists():
        req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "identity"})
        with urllib.request.urlopen(req, timeout=120) as r:
            path.write_bytes(r.read())
        time.sleep(0.2)  # SEC's fair-access limit is 10 requests a second
    return path


def resolve_url(row: dict, ua: str) -> str:
    """A row with no URL: find the deal's 424(b) through EDGAR full-text search, by its exact name.
    Refuses unless exactly one 424(b) filing names the deal."""
    import urllib.parse
    q = urllib.parse.urlencode({"q": f'"{row["deal_name"]}"', "forms": "424B2,424B3,424B5"})
    req = urllib.request.Request(f"https://efts.sec.gov/LATEST/search-index?{q}",
                                 headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=60) as r:
        hits = json.load(r)["hits"]["hits"]
    found = set()
    for h in hits:
        src = h["_source"]
        # The whole filer name ("Drive Auto Receivables Trust 2024-2" is inside "Santander Drive ...").
        names = [re.sub(r"\s*\(CIK \d+\)\s*$", "", n).strip().lower() for n in src.get("display_names", [])]
        if row["deal_name"].lower() not in names:
            continue
        adsh, fname = h["_id"].split(":", 1)
        cik = str(int(src["ciks"][0]))
        found.add(f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{fname}")
    if len(found) != 1:
        raise ValueError(f"EDGAR search for {row['deal_name']!r} found {len(found)} 424(b) documents: {sorted(found)[:4]}")
    return found.pop()


def check(facts: dict, kind: str) -> list[str]:
    missing = [k for k in NEEDS[kind] if facts.get(k) in (None, [], {}, "")]
    if kind == "ffelp" and any(c.get("wal_rate") is None for c in facts.get("classes") or []):
        missing.append("classes[].wal_rate")
    if kind == "ffelp" and facts.get("speed_basis") != "CPR":
        # A PPC runs consolidation and non-consolidation loans at different CPRs; the engine runs
        # one prepayment assumption for the whole pool, so these tables cannot be run as printed.
        missing.append(f"tables printed at CPR (they are printed at {facts.get('speed_basis') or 'an unread basis'}"
                       + (f": {facts['ppc']['consolidation_cpr']:g}% CPR on consolidation and "
                          f"{facts['ppc']['non_consolidation_cpr']:g}% on non-consolidation loans at 100%" if facts.get("ppc") else "")
                       + "; the pool runs at one CPR)")
    # The special allowance index: one-month LIBOR, or three-month commercial paper before the switch.
    if kind == "ffelp" and not (facts.get("libor") is not None and facts.get("sap_margin_libor") is not None) \
            and not (facts.get("cp") is not None and facts.get("sap_margin_cp") is not None):
        missing.append("special allowance index level and spread (one-month LIBOR or three-month CP)")
    if kind == "ffelp" and (facts.get("tbill_share") or 0) > 0 and (facts.get("tbill") is None or facts.get("sap_margin_tbill") is None):
        missing.append("91-day Treasury bill level and spread")
    if kind == "auto" and isinstance(facts.get("oc_classes"), list) and facts.get("classes"):
        # "A" in the offered classes stands for every Class A-n.
        oc = set(facts["oc_classes"])
        outside = [c["name"] for c in facts["classes"] if c["name"] not in oc and not ("A" in oc and c["name"].startswith("A"))]
        if outside:
            # The engine measures overcollateralization against every note, so a class paid only
            # from what is left after the target cannot be run as the document pays it.
            missing.append(f"a structure the builder runs: Class {', '.join(outside)} is paid outside the "
                           "overcollateralization (from funds left after its target), which the builder does not model")
    if kind == "auto" and facts.get("classes") and set(facts.get("wal_call", {})) - {c["name"] for c in facts["classes"]}:
        missing.append("classes (a class with a WAL table has no balance)")
    return missing


def diff_fixture(facts: dict, deal_id: str) -> list[str]:
    fx = HERE / "fixtures" / f"{deal_id}.facts.json"
    if not fx.exists():
        return []
    want = json.loads(fx.read_text())
    out = []
    for k, v in want.items():
        if k.startswith("_") or k in ("source", "deal_id", "decrement", "decrement_dates"):
            continue
        got = facts.get(k)
        if k == "classes":  # the fixtures carry name, balance and the rate the tables assume
            got = [{kk: c.get(kk) for kk in w} for c, w in zip(got or [], v)] if len(got or []) == len(v) else got
        if got != v:
            out.append(f"{k}: parsed {json.dumps(got)[:120]} vs fixture {json.dumps(v)[:120]}")
    return out


def safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]+", "_", s).strip("_")


def dump(dump_dir, stem: str, html: str | None = None, facts: dict | None = None) -> None:
    """--dump-text: the text the parser saw (Doc.text) and a refused deal's facts, for adapting a parser."""
    if not dump_dir:
        return
    dump_dir.mkdir(parents=True, exist_ok=True)
    if html is not None:
        (dump_dir / f"{stem}.txt").write_text(ffelp_parse.Doc(html).text)
    if facts is not None:
        (dump_dir / f"{stem}.facts.json").write_text(json.dumps(facts, indent=1, default=str))


def one(row: dict, ua: str, engine: str, dump_dir: Path | None = None, parse_only: bool = False) -> dict:
    kind = FAMILY[row["family"]]
    if not row.get("url"):
        row["url"] = resolve_url(row, ua)
    src = download(row["url"], ua)
    html = src.read_text(errors="replace")
    facts = PARSER[row["family"]].parse(html)
    deal_id = facts.get("deal_id")
    stem = deal_id or safe_name(row["deal_name"])
    dump(dump_dir, stem, html=html)
    out = {"deal_id": deal_id, "url": row["url"]}
    if row["family"] in PRIME and facts.get("name") and facts["name"].lower() != row["deal_name"].lower():
        facts["_refuse"] = "; ".join(x for x in (facts.get("_refuse"), f"the document is {facts['name']!r}, not {row['deal_name']!r}") if x)
    if facts.get("_refuse"):
        dump(dump_dir, stem, facts=facts)
        return {**out, "status": "refused", "reason": facts["_refuse"]}
    missing = check(facts, kind)
    if kind == "auto" and facts.get("oc_floor_pct_cutoff") is None and facts.get("oc_floor_amt") is None \
            and facts.get("oc_base") != "initial":
        missing.append("oc_floor_pct_cutoff or oc_floor_amt")
    if missing:
        why = facts.get("_unread") or {}
        dump(dump_dir, stem, facts=facts)
        return {**out, "status": "refused", "reason": "missing: " + ", ".join(missing),
                **({"unread": why} if why else {})}
    diffs = diff_fixture(facts, deal_id)
    if parse_only:
        return {**out, "status": "parsed", "fixture_diffs": diffs}
    work = CACHE / deal_id
    work.mkdir(parents=True, exist_ok=True)
    (work / "facts.json").write_text(json.dumps(facts, indent=1))
    run = calibrate.calibrate(facts, verbose=False) if kind == "ffelp" else auto.build_run(facts)
    (work / "run.json").write_text(json.dumps(run, indent=1))
    kind_name = "prospectus-" + (row.get("form") or "424B").lower()
    rc = export.main(["--library", str(LIB), "--facts", str(work / "facts.json"),
                      "--run", str(work / "run.json"), "--source-url", row["url"],
                      "--source-file", str(src), "--kind", kind_name,
                      "--builder", f"abs-{kind}-1", "--engine", engine])
    return {**out, "status": "filed" if rc == 0 else "gate-or-validator-failed", "fixture_diffs": diffs}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", type=Path, default=HERE / "deals.csv")
    ap.add_argument("--only", nargs="*", help="substrings of deal_name")
    ap.add_argument("--family", nargs="*")
    ap.add_argument("--dump-text", type=Path, metavar="DIR",
                    help="write each document's parsed text to DIR/<deal>.txt and a refused deal's facts to DIR/<deal>.facts.json")
    ap.add_argument("--parse-only", action="store_true",
                    help="download, parse, check and compare with fixtures; build and file nothing")
    a = ap.parse_args(argv)
    ua = os.environ.get("SEC_USER_AGENT")
    if not ua:
        sys.exit("set SEC_USER_AGENT to '<Company> <contact email>' (SEC fair-access policy)")
    engine = os.environ.get("GATE_ENGINE", "http://127.0.0.1:5200")
    os.environ["GATE_ENGINE"] = engine
    rows = list(csv.DictReader(a.list.open()))
    if a.family:
        rows = [r for r in rows if r["family"] in a.family]
    if a.only:  # e.g. --only "Navient Student Loan Trust 2014-7" or just "2014-7"
        rows = [r for r in rows if any(o in r["deal_name"] for o in a.only)]
    CACHE.mkdir(exist_ok=True)
    with (CACHE / "status.jsonl").open("a") as log:
        for r in rows:
            try:
                res = one(r, ua, engine, a.dump_text, a.parse_only)
            except Exception as e:
                res = {"url": r["url"], "status": "error", "reason": f"{type(e).__name__}: {e}",
                       "trace": traceback.format_exc()[-1500:]}
            log.write(json.dumps(res) + "\n")
            print(json.dumps({k: v for k, v in res.items() if k != "trace"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
