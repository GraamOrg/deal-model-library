#!/usr/bin/env python3
"""Offline test of the card builder on SYNTHETIC filings (fixtures/synthetic.py): read every
statement and 424(b), check the reads against the figures the generator printed, build each Class A
tranche's deal and, with --engine, gate and validate it in a scratch copy of the library (never in
this checkout's deals/).

    python tools/abs/cards/test_cards.py                         # reads and builds only
    python tools/abs/cards/test_cards.py --engine http://127.0.0.1:5200 [--scratch /tmp/cards/lib]

The synthetic sources carry made-up https URLs (sha256 of the synthetic bytes), so a deal filed
here is for testing only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parent.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "fixtures"))

import build_cards  # noqa: E402
import cards_build  # noqa: E402
import synthetic  # noqa: E402
import wfcit_10d  # noqa: E402
import wfcit_424b  # noqa: E402
import wfcit_program as wp  # noqa: E402

FAKE = "https://www.sec.gov/Archives/edgar/data/1833494/SYNTHETIC-TEST/"


def check(cond: bool, what: str, failures: list) -> None:
    if not cond:
        failures.append(what)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine")
    ap.add_argument("--scratch", type=Path, help="scratch library root (default: a temp dir)")
    a = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="cards-synthetic-"))
    synthetic.main(work / "filings")
    idx = json.loads((work / "filings" / "index.json").read_text())
    failures: list = []

    statements, sources = [], {}
    for s in idx["statements"]:
        raw = (work / "filings" / s["file"]).read_bytes()
        st = wfcit_10d.read_10d(raw)
        check(st.status == "ok", f"{s['date']}: read {st.status} {st.failures[:3]}", failures)
        check(st.distribution_date == s["date"], f"{s['date']}: read date {st.distribution_date}", failures)
        missing = [k for k in wp.POOL_KEYS if st.collateral.get(k) is None]
        check(not missing, f"{s['date']}: pool keys not read: {missing}", failures)
        check(len(st.classes) == len(synthetic.TRANCHES), f"{s['date']}: {len(st.classes)} tranches", failures)
        statements.append(st)
        sources[st.distribution_date] = {"kind": build_cards.STATEMENT_KIND, "url": FAKE + s["file"],
                                         "sha256": hashlib.sha256(raw).hexdigest()}
    reads = {}
    for p in idx["prospectuses"]:
        raw = (work / "filings" / p["file"]).read_bytes()
        read = wfcit_424b.read_424b(raw)
        check(wfcit_424b.refusal(read) is None, f"{p['series']}: {wfcit_424b.refusal(read)}", failures)
        check(read.get("principal_steps") == [dict(s) for s in wp.PRINCIPAL_STEPS],
              f"{p['series']}: principal list read as {read.get('principal_steps')}", failures)
        reads[read["series"]] = (read, {"kind": "prospectus-424b2", "url": FAKE + p["file"],
                                        "sha256": hashlib.sha256(raw).hexdigest()})
    all_reads = [r for r, _ in reads.values()]
    for series, (read, _src) in sorted(reads.items()):
        built = cards_build.build_run(series, statements, all_reads, read.get("required_transferor_pct"))
        print(json.dumps({"series": series, "months": built["used"], "refused": built["refused"],
                          "moved": built["moved"], "cells": sum(len(s["expected"]) for s in built["run"]["scenarios"])}))
        check(len(built["used"]) == 3, f"{series}: {len(built['used'])} months built", failures)
    if a.engine:
        scratch = a.scratch or work / "lib"
        if scratch.exists():
            shutil.rmtree(scratch)
        scratch.mkdir(parents=True)
        for name in ("tools", "gate.yaml", "taxonomy.yaml"):
            src = LIB / name
            (shutil.copytree if src.is_dir() else shutil.copy)(src, scratch / name)
        (scratch / "deals").mkdir()
        for series, (read, src) in sorted(reads.items()):
            res = build_cards.file_deal(series, read, src, statements, sources, all_reads,
                                        cards_build.WINDOW, a.engine, lib=scratch)
            print(json.dumps(res))
            check(res["status"] == "filed", f"{series}: {res['status']}", failures)
            check(not res["breaks_unexplained"], f"{series}: unexplained breaks {res['breaks_unexplained']}", failures)
    for f in failures:
        print("FAIL", f)
    print("ok" if not failures else f"{len(failures)} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
