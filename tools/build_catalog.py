#!/usr/bin/env python3
"""Write catalog.csv: one row per deal in the library, from the deals' manifests.

    python tools/build_catalog.py           # rewrite catalog.csv
    python tools/build_catalog.py --check   # exit 1 if catalog.csv is out of date
"""
from __future__ import annotations

import csv
import io
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "catalog.csv"
COLUMNS = [
    "deal_id", "name", "sector", "subsector", "shelf", "vintage", "collateral",
    "offering_type", "closing_date", "tieout_status", "cells", "tie", "break", "not_run",
    "model_version", "updated", "path",
]


def render() -> str:
    rows = []
    for mpath in sorted((ROOT / "deals").glob("*/*/*/*/*/manifest.yaml")):
        m = yaml.safe_load(mpath.read_text(encoding="utf-8")) or {}
        c, o, t = m.get("classification") or {}, m.get("offering") or {}, m.get("tieout") or {}
        counts, h = t.get("counts") or {}, m.get("history") or [{}]
        rows.append({
            "deal_id": m.get("deal_id"),
            "name": m.get("name"),
            "sector": c.get("sector"),
            "subsector": c.get("subsector"),
            "shelf": c.get("shelf"),
            "vintage": c.get("vintage"),
            "collateral": ";".join(c.get("collateral") or []),
            "offering_type": o.get("type"),
            "closing_date": o.get("closing_date"),
            "tieout_status": t.get("status"),
            "cells": counts.get("cells"),
            "tie": counts.get("tie"),
            "break": counts.get("break"),
            "not_run": counts.get("not_run"),
            "model_version": h[-1].get("version"),
            "updated": h[-1].get("date"),
            "path": mpath.parent.relative_to(ROOT).as_posix(),
        })
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def catalog_is_current() -> bool:
    return CATALOG.is_file() and CATALOG.read_text(encoding="utf-8") == render()


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        ok = catalog_is_current()
        print("catalog.csv is current" if ok else "catalog.csv is out of date")
        sys.exit(0 if ok else 1)
    CATALOG.write_text(render(), encoding="utf-8")
    print(f"wrote {CATALOG.relative_to(ROOT)}")
