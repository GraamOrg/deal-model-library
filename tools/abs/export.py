#!/usr/bin/env python3
"""Write one deal into the deal model library checkout and gate it.

    python export.py --library <checkout> --facts facts.json --run run.json \
        --source-url <EDGAR URL> --source-file <downloaded copy> [--kind prospectus-424b5]

Writes deals/consumer/<subsector>/<shelf>/<vintage>/<deal_id>/{manifest.yaml,run.json}, runs the
library's gate on the folder (which writes tieout/ and the manifest's tieout block), then its
validator. Prints the gate's counts. Never commits.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import yaml

SUBSECTOR = {"student_abs": "student-loan", "auto_abs": "auto-loan"}
SHELF = {"navient": "navient", "slm": "slm"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--library", required=True, type=Path)
    ap.add_argument("--facts", required=True, type=Path)
    ap.add_argument("--run", required=True, type=Path)
    ap.add_argument("--source-url", required=True)
    ap.add_argument("--source-file", required=True, type=Path)
    ap.add_argument("--kind", default="prospectus-424b5")
    ap.add_argument("--pages", type=int)
    ap.add_argument("--builder", default="abs-ffelp-1")
    ap.add_argument("--engine", default="http://127.0.0.1:5200")
    a = ap.parse_args(argv)

    f = json.loads(a.facts.read_text())
    run = json.loads(a.run.read_text())
    deal = run["waterfall"]["deal"]
    sector, sub = "consumer", SUBSECTOR[deal["dealType"]]
    shelf = SHELF.get(f["shelf"], f["shelf"])
    vintage = int(f["closing"][:4])
    folder = a.library / "deals" / sector / sub / shelf / str(vintage) / f["deal_id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text(json.dumps(run, indent=1) + "\n")

    src = {"kind": a.kind, "url": a.source_url, "sha256": sha256(a.source_file)}
    if a.pages:
        src["pages"] = a.pages
    manifest = {
        "schema_version": 1,
        "deal_id": f["deal_id"],
        "name": f["name"],
        "classification": {"sector": sector, "subsector": sub, "shelf": shelf, "vintage": vintage,
                           "collateral": f.get("collateral_tags", ["ffelp"])},
        "offering": {"type": "registered", "closing_date": dt.date.fromisoformat(f["closing"])},
        "sources": [src],
        "model": {"file": "run.json", "builder_version": a.builder},
        "history": [{"version": 1, "date": dt.date.today(), "change": "Initial model."}],
    }
    (folder / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    tools = a.library / "tools"
    g = subprocess.run([sys.executable, str(tools / "gate.py"), "--engine", a.engine, str(folder)],
                       capture_output=True, text=True, cwd=a.library)
    print(g.stdout[-2000:], g.stderr[-2000:])
    v = subprocess.run([sys.executable, str(tools / "validate.py"), str(folder)], capture_output=True,
                       text=True, cwd=a.library)
    print(v.stdout[-2000:], v.stderr[-2000:])
    m = yaml.safe_load((folder / "manifest.yaml").read_text())
    print(json.dumps(m.get("tieout", {}).get("counts")), m.get("tieout", {}).get("status"))
    return 0 if g.returncode == 0 and v.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
