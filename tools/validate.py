#!/usr/bin/env python3
"""Check every deal folder in the library (or the ones named) against the library's rules.

    python tools/validate.py                       # every deal under deals/
    python tools/validate.py deals/agency/cmo/...  # just these folders

Exits 1 and prints one line per problem if anything fails. The rules are in README.md,
docs/manifest.md, docs/tieout.md and docs/gate.md. tools/gate.py --check is the other half:
it proves each committed tie-out is what the model produces on the pinned engine.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

import yaml

import held
from build_catalog import catalog_is_current
from gate import CSV_COLUMNS, WAL_DEFINITIONS, class_wal_problems

ROOT = Path(__file__).resolve().parent.parent
DEALS = ROOT / "deals"

TIEOUT_COLUMNS = CSV_COLUMNS
TIEOUT_STATUSES = {"tie", "break", "not-run"}
DEAL_STATUSES = {"tied", "breaks", "unscored", "no-tieout"}
ALLOWED_FILES = re.compile(
    r"^(manifest\.yaml|run\.json|tieout/(issuance|trustee)\.(csv|xlsx))$"
)
# GitHub refuses a file over 100 MB and warns over 50 MB; a deal must stay under the warning.
MAX_FILE_BYTES = 50 * 1024 * 1024
DEAL_ID = re.compile(r"^[A-Z0-9]+(-[A-Z0-9]+)+$")
SHELF = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# Keys that carry Graam-internal identifiers. The export strips them; a run.json that still
# has one was not exported cleanly.
INTERNAL_KEY = re.compile(
    r"^_?(source_document_id|document_id|org_id|notebook_id|user_id|context_id|file_id|"
    r"extracted_by|changed_by)$",
    re.IGNORECASE,
)
# Values that point into Graam's machines or storage.
INTERNAL_VALUE = re.compile(r"(/Users/|/home/|/private/tmp|gs://|s3://|postgres(ql)?://)")
# sha256 of lowercased words that must not appear in a published file (names we do not
# publish). Hashed so this public file does not itself carry them.
BANNED_WORD_SHA256 = {
    "d357c386a4ca593089aa798021dc63260010523452b89e7bafab61339a79227f",
    "09e7725dbaa59820a9ae5e72eb290f3b2d9d50de901a10d11c18ab2650228860",
}
WORD = re.compile(r"[a-z]+")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_taxonomy() -> dict:
    return yaml.safe_load((ROOT / "taxonomy.yaml").read_text())


def deal_folders(args: list[str]) -> list[Path]:
    if args:
        return [Path(a).resolve() for a in args]
    return sorted(p.parent for p in DEALS.glob("*/*/*/*/*/manifest.yaml"))


def stray_files() -> list[str]:
    """Files under deals/ that are not inside a correctly-deep deal folder."""
    out = []
    for p in DEALS.rglob("*"):
        if p.is_file() and p.name != ".gitkeep":
            rel = p.relative_to(DEALS).parts
            if len(rel) < 6:
                out.append(f"deals/{'/'.join(rel)}: file outside a deal folder")
    return out


def walk_json(node, path="$"):
    if isinstance(node, dict):
        for k, v in node.items():
            yield path, k, None
            yield from walk_json(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk_json(v, f"{path}[{i}]")
    elif isinstance(node, str):
        yield path, None, node


def check_text_hygiene(rel: str, text: str, errors: list[str]) -> None:
    if INTERNAL_VALUE.search(text):
        errors.append(f"{rel}: contains a local path or internal storage URL")
    for w in set(WORD.findall(text.lower())):
        if hashlib.sha256(w.encode()).hexdigest() in BANNED_WORD_SHA256:
            errors.append(f"{rel}: contains a name the library does not publish")


def read_tieout(path: Path, rel: str, errors: list[str]) -> dict[str, int]:
    counts = {"cells": 0, "tie": 0, "break": 0, "not_run": 0}
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != TIEOUT_COLUMNS:
            errors.append(f"{rel}: columns must be exactly {','.join(TIEOUT_COLUMNS)}")
            return counts
        for n, row in enumerate(reader, start=2):
            status = row["status"]
            if status not in TIEOUT_STATUSES:
                errors.append(f"{rel}:{n}: status {status!r} not one of {sorted(TIEOUT_STATUSES)}")
                continue
            if not row["class"] or not row["metric"]:
                errors.append(f"{rel}:{n}: class and metric are required")
            if status != "not-run" and (row["printed"] == "" or row["modeled"] == ""):
                errors.append(f"{rel}:{n}: a {status} row needs printed and modeled values")
            counts["cells"] += 1
            counts[status.replace("-", "_")] += 1
    return counts


def validate_deal(folder: Path, taxonomy: dict) -> list[str]:
    errors: list[str] = []
    try:
        rel_parts = folder.relative_to(DEALS).parts
    except ValueError:
        return [f"{folder}: not under deals/"]
    where = "deals/" + "/".join(rel_parts)
    if len(rel_parts) != 5:
        return [f"{where}: a deal folder is deals/<sector>/<subsector>/<shelf>/<vintage>/<deal_id>"]
    sector, subsector, shelf, vintage, deal_id = rel_parts

    mpath = folder / "manifest.yaml"
    if not mpath.is_file():
        return [f"{where}: no manifest.yaml"]
    try:
        m = yaml.safe_load(mpath.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        return [f"{where}/manifest.yaml: not valid YAML ({e})"]

    def err(msg: str) -> None:
        errors.append(f"{where}: {msg}")

    # Files in the folder.
    for p in folder.rglob("*"):
        if p.is_file():
            r = p.relative_to(folder).as_posix()
            if p.stat().st_size > MAX_FILE_BYTES:
                err(f"{r} is {p.stat().st_size / 2**20:.0f} MB; a file must be under "
                    f"{MAX_FILE_BYTES // 2**20} MB (GitHub's limit)")
            elif not ALLOWED_FILES.match(r):
                err(f"unexpected file {r} (allowed: manifest.yaml, run.json, "
                    "tieout/issuance|trustee.csv|xlsx)")
            elif p.suffix in (".yaml", ".json", ".csv"):
                check_text_hygiene(f"{where}/{r}", p.read_text(encoding="utf-8"), errors)

    # Identity and placement.
    if m.get("schema_version") != 1:
        err("schema_version must be 1")
    if m.get("deal_id") != deal_id:
        err(f"deal_id {m.get('deal_id')!r} does not match the folder name {deal_id!r}")
    if not DEAL_ID.match(deal_id):
        err(f"deal_id {deal_id!r} must be TICKER-SERIES in capitals (e.g. GNMA-2025-121)")
    if not m.get("name"):
        err("name is required")

    c = m.get("classification") or {}
    sectors = taxonomy["sectors"]
    if c.get("sector") != sector:
        err(f"classification.sector {c.get('sector')!r} does not match the folder {sector!r}")
    if sector not in sectors:
        err(f"sector {sector!r} is not in taxonomy.yaml")
    elif subsector not in sectors[sector]["subsectors"]:
        err(f"subsector {subsector!r} is not listed under {sector!r} in taxonomy.yaml")
    if c.get("subsector") != subsector:
        err(f"classification.subsector {c.get('subsector')!r} does not match the folder {subsector!r}")
    if c.get("shelf") != shelf:
        err(f"classification.shelf {c.get('shelf')!r} does not match the folder {shelf!r}")
    if not SHELF.match(shelf):
        err(f"shelf {shelf!r} must be lowercase and hyphenated")
    if str(c.get("vintage")) != vintage or not re.fullmatch(r"(19|20)\d\d", vintage):
        err(f"classification.vintage {c.get('vintage')!r} does not match the folder {vintage!r}")
    if not isinstance(c.get("collateral"), list) or not c.get("collateral"):
        err("classification.collateral must be a non-empty list")

    o = m.get("offering") or {}
    if o.get("type") not in taxonomy["offering_types"]:
        err(f"offering.type {o.get('type')!r} is not published by this library "
            f"(allowed: {', '.join(taxonomy['offering_types'])})")
    if not isinstance(o.get("closing_date"), dt.date):
        err("offering.closing_date must be a date (YYYY-MM-DD)")

    for u in m.get("underlying") or []:
        if not (DEALS / u / "manifest.yaml").is_file():
            err(f"underlying deal {u!r} is not in the library")

    # Sources: public documents by URL and checksum.
    sources = m.get("sources") or []
    if not sources:
        err("sources must list at least one document")
    for i, s in enumerate(sources):
        if not str(s.get("url", "")).startswith("https://"):
            err(f"sources[{i}].url must be an https URL")
        if not re.fullmatch(r"[0-9a-f]{64}", str(s.get("sha256", ""))):
            err(f"sources[{i}].sha256 must be a sha256 hex digest")
        if not s.get("kind"):
            err(f"sources[{i}].kind is required")

    # Model: a graam-flows run file.
    mo = m.get("model") or {}
    run_json = folder / "run.json"
    if mo.get("file") != "run.json":
        err("model.file must be run.json")
    if not run_json.is_file():
        err("run.json is missing")
    else:
        try:
            run = json.loads(run_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            err(f"run.json is not valid JSON ({e})")
            run = None
        if mo.get("sha256") != sha256_file(run_json):
            err("model.sha256 does not match run.json")
        if run is not None:
            if run.get("graamflowsRun") != 1:
                err("run.json must be a graam-flows run file (graamflowsRun: 1)")
            if (run.get("walDefinition") or "balance") not in WAL_DEFINITIONS:
                err(f"run.json walDefinition must be one of {sorted(WAL_DEFINITIONS)}")
            for problem in class_wal_problems(run):
                err(problem)
            scs = run.get("scenarios") or []
            revolving = run.get("route") == "revolving"
            if revolving and not (run.get("revolving") or {}).get("series"):
                err("run.json: a revolving model needs revolving.series (the POST /api/revolving body)")
            names = [s.get("name") for s in scs]
            if len(names) != len(set(names)):
                err("run.json scenario names must be unique")
            for i, s_ in enumerate(scs):
                if s_.get("redemptionDate") is not None and (
                    not re.fullmatch(r"\d{4}-\d\d-\d\d", str(s_["redemptionDate"])) or s_.get("expectedWal")
                ):
                    err(f"run.json scenarios[{i}].redemptionDate must be a date (YYYY-MM-DD), on a "
                        "scenario that states yields only")
                if "collateralCashflows" in s_:
                    err(f"run.json scenarios[{i}] carries projected collateral cashflows; "
                        "a model is inputs only")
                elif revolving:
                    for j, c in enumerate(s_.get("expected") or []):
                        if not (c.get("date") and c.get("figure") and isinstance(c.get("printed"), str)
                                and c.get("unit") in ("usd", "pct")):
                            err(f"run.json scenarios[{i}].expected[{j}] needs date, figure, unit "
                                "(usd or pct) and printed (as printed, a string)")
                elif not (
                    run.get("calcCollateral", {}).get("assets") or (s_.get("calcCollateral") or {}).get("assets")
                ):
                    err(f"run.json scenarios[{i}] has no collateral assets")
            for i, u in enumerate(run.get("unscored") or []):
                if not (u.get("class") and u.get("metric") and u.get("reason")):
                    err(f"run.json unscored[{i}] needs class, metric and reason")
            for problem in held.problems(run, m.get("underlying") or []):
                err(f"run.json {problem}")
            for jpath, key, _ in walk_json(run):
                if key is not None and INTERNAL_KEY.match(key):
                    err(f"run.json {jpath}.{key}: internal identifier key must be stripped")
    for k in ("engine", "engine_version", "builder_version"):  # engine*: written by the gate
        if not mo.get(k):
            err(f"model.{k} is required")

    # Tie-out (written by tools/gate.py; tools/gate.py --check proves it matches the model).
    t = m.get("tieout") or {}
    status = t.get("status")
    if status not in DEAL_STATUSES:
        err(f"tieout.status {status!r} must be one of {sorted(DEAL_STATUSES)}")
    files = t.get("files") or []
    totals = {"cells": 0, "tie": 0, "break": 0, "not_run": 0}
    for f in files:
        p = folder / f
        if not p.is_file():
            err(f"tieout file {f} is missing")
        elif p.suffix == ".csv":
            for k, v in read_tieout(p, f"{where}/{f}", errors).items():
                totals[k] += v
    for f in files:
        if f.endswith(".xlsx") and f[:-5] + ".csv" not in files:
            err(f"{f} has no CSV beside it; the CSV is the record")
    counts = t.get("counts") or {}
    if {k: counts.get(k) for k in totals} != totals:
        err(f"tieout.counts {counts} do not match the CSV rows {totals}")
    if status == "tied" and not (totals["tie"] > 0 and totals["break"] == 0):
        err("tieout.status is tied but the CSVs have breaks or no compared rows")
    if status == "breaks" and totals["break"] == 0:
        err("tieout.status is breaks but the CSVs have no break rows")
    if status == "unscored" and not (totals["cells"] > 0 and totals["tie"] + totals["break"] == 0):
        err("tieout.status is unscored but the CSVs have no rows or have compared rows")
    if status == "no-tieout" and totals["cells"] > 0:
        err("tieout.status is no-tieout but the CSVs have rows")
    if status != "no-tieout":
        if not isinstance(t.get("as_of"), dt.date):
            err("tieout.as_of must be a date")
        if not t.get("tolerances"):
            err("tieout.tolerances are required")
    if sum(int(b.get("cells") or 0) for b in t.get("breaks") or []) != totals["break"]:
        err("tieout.breaks do not account for every break row in the CSVs")
    for i, b in enumerate(t.get("breaks") or []):
        if not (b.get("class") and b.get("metric") and b.get("cells")):
            err(f"tieout.breaks[{i}] needs class, metric and cells")

    # History.
    h = m.get("history") or []
    if not h:
        err("history must have at least one entry")
    else:
        versions = [e.get("version") for e in h]
        if versions != list(range(1, len(h) + 1)):
            err(f"history versions must run 1, 2, 3, ... (got {versions})")
        for i, e in enumerate(h):
            if not isinstance(e.get("date"), dt.date) or not e.get("change"):
                err(f"history[{i}] needs a date and a change")
        dates = [e.get("date") for e in h if isinstance(e.get("date"), dt.date)]
        if dates != sorted(dates):
            err("history dates must not go backwards")
        last = str(h[-1].get("tieout", ""))
        want = f"{totals['tie']}/{totals['cells']}" if totals["cells"] else "none"
        if last != want:
            err(f"history's last tieout {last!r} does not match the current tie-out {want!r}")

    # Notes (optional): one per class, about something in the model no printed number tests.
    notes = m.get("notes")
    if notes is not None:
        if not isinstance(notes, list):
            err("notes must be a list")
        else:
            for i, n in enumerate(notes):
                if not (isinstance(n, dict) and n.get("class") and n.get("note")):
                    err(f"notes[{i}] needs a class and a note")
    return errors


def main(argv: list[str]) -> int:
    taxonomy = load_taxonomy()
    folders = deal_folders(argv)
    errors = [] if argv else stray_files()
    for folder in folders:
        errors += validate_deal(folder, taxonomy)
    if not argv:
        if not catalog_is_current():
            errors.append("catalog.csv is out of date: run python tools/build_catalog.py")
    for e in errors:
        print(e)
    print(f"{len(folders)} deal(s) checked, {len(errors)} problem(s)", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
