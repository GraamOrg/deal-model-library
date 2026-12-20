#!/usr/bin/env python3
"""Export Graam's public deal models to the deal model library (GraamOrg/deal-model-library).

For each selected deal: run harmony's own tie-out of the stored public model (database opened
READ-ONLY, a local engine), record every engine call it makes, and write the library's inputs for
the deal: ``run.json`` (a graam-flows run file, as the requests were posted) and
``manifest.yaml`` (identity, sources, history). Then run the LIBRARY's validator and gate on the
folder and accept the deal only when the validator passes it, the gate scores it ``tied`` AND its
tie-out equals harmony's own cell for cell. A deal that fails any step is moved out of the
library to ``--held`` with the reason, so the library checkout only ever holds deals that are
ready to commit.

    cd <graam-harmony checkout>
    PYTHONPATH=src:../harmony/src:../graam-primitives/src GRAAMFLOWS_URL=http://127.0.0.1:5391 \\
      .venv/bin/python scripts/export_deal_library.py --library <library checkout> \\
        --held <dir> --status <file.jsonl> --select ginnie-tied [--shard 1/3] [--limit N]
    ... or name deals instead of --select:  ... ginnie-2026-172 edgar-<cik>-<accession>

Selections (``--list`` prints one without exporting):

* ``ginnie-tied`` — public Ginnie REMICs whose stored validation passed with every printed table
  read (``_build.validation.passed``, grid evidence present).
* ``cmbs-conduit-tied`` — public registered multi-loan CMBS whose printed WAL table ran with no
  error in any check.

The engine must be local (``GRAAMFLOWS_URL`` on 127.0.0.1 / localhost) and run the release the
library's ``gate.yaml`` pins. Nothing is written to the database: writes are refused at the
adapter and the connection is read-only.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ENGINE_URL = os.environ.get("GRAAMFLOWS_URL", "")
if urlparse(ENGINE_URL).hostname not in ("127.0.0.1", "localhost"):
    sys.exit("GRAAMFLOWS_URL must name a local engine (127.0.0.1 / localhost)")
# The whole deal on every run: a group-scoped run posts a different deal per group, and the run
# file must pair each collateral post with one waterfall post of the same deal.
os.environ["GRAAM_GROUP_SCOPE"] = "0"

import asyncpg

_orig_pool, _orig_connect = asyncpg.create_pool, asyncpg.connect


def _read_only(kw: dict[str, Any]) -> dict[str, Any]:
    ss = dict(kw.pop("server_settings", None) or {})
    ss["default_transaction_read_only"] = "on"
    kw["server_settings"] = ss
    return kw


asyncpg.create_pool = lambda *a, **kw: _orig_pool(*a, **_read_only(kw))
asyncpg.connect = lambda *a, **kw: _orig_connect(*a, **_read_only(kw))

from harmony.db import db_adapter

_orig_exec = db_adapter.execute_query
_WRITES = {"CREATE", "ALTER", "DROP", "INSERT", "UPDATE", "DELETE", "TRUNCATE"}


async def _no_writes(query, *a, **kw):
    # A tie-out persists its evidence; the export only reads.
    if query.lstrip().split(None, 1)[0].upper() in _WRITES:
        return None
    return await _orig_exec(query, *a, **kw)


db_adapter.execute_query = _no_writes

from graam.tools.graamflows import client as gf_client
from graam.tools.graamflows import sensitivity_tieout as st

# ---- recording ---------------------------------------------------------------------------------
# Every engine post the tie-out makes, with the tie-out's own coordinates for it (slice, basis,
# speed, class priced), read off the calling frames. One deal at a time: cleared per deal.
CALLS: list[dict[str, Any]] = []
SLICES: list[dict[str, Any]] = []
_orig_post = gf_client._post_json
_orig_rst = st.run_sensitivity_tieout


def _frame_locals(name: str) -> dict[str, Any] | None:
    f = sys._getframe(1)
    while f is not None:
        if f.f_code.co_name == name:
            return f.f_locals
        f = f.f_back
    return None


async def _recording_post(client, url, payload):
    rst = _frame_locals("run_sensitivity_tieout")
    wrap = _frame_locals("_recording_rst")
    dirty = _frame_locals("_dirty_par_for") is not None
    resp = await _orig_post(client, url, payload)
    try:
        body = resp.json()
    except Exception:
        body = {"_status": resp.status_code}
    rec = {
        "url": url.rsplit("/api/", 1)[-1],
        "status": resp.status_code,
        "request": payload,
        "response": body,
        "dirty_par": dirty,
    }
    if rst is not None:
        rec["slice"] = wrap.get("_slice_idx") if wrap else None
        for k in ("basis", "cpr", "tn", "price_pct", "price_source"):
            rec[k] = rst.get(k)
    CALLS.append(rec)
    return resp


async def _recording_rst(deal_json, expected, **kw):
    _slice_idx = len(SLICES)
    keep = (
        "cer_pct",
        "rm_pct",
        "index_rate_pct",
        "index_name",
        "index_rates",
        "wal_types",
        "severity_pct",
        "settle_date",
    )
    SLICES.append({"expected": expected, "kw": {k: v for k, v in kw.items() if k in keep}})
    return await _orig_rst(deal_json, expected, **kw)


st.run_sensitivity_tieout = _recording_rst
gf_client._post_json = _recording_post


class Held(Exception):
    """The deal is not ready for the library; the message says why."""


# ---- selection ---------------------------------------------------------------------------------
_N_ERRORS = (
    "(SELECT coalesce(sum((x->>'n_errors')::int),0) "
    "FROM jsonb_array_elements(d.deal_json->'_build'->'validation'->'checks') x)"
)
SELECTIONS = {
    "ginnie-tied": f"""
        SELECT d.deal_slug, d.deal_name, d.updated_at, NULL::text AS doc_meta, NULL::text AS doc_hash
        FROM ag.modeled_deals d
        WHERE d.org_id IS NULL AND d.deal_slug LIKE 'ginnie-%'
          AND d.deal_json->'_build'->>'stage' = 'delivered'
          AND (d.deal_json->'_build'->'validation'->>'passed')::bool
          AND jsonb_typeof(d.deal_json->'_build'->'validation'->'grid_evidence') = 'object'
          AND {_N_ERRORS} = 0
        ORDER BY d.deal_slug""",
    "cmbs-conduit-tied": f"""
        SELECT d.deal_slug, d.deal_name, d.updated_at, doc.meta::text AS doc_meta,
               doc.file_hash AS doc_hash
        FROM ag.modeled_deals d JOIN ag.documents doc ON doc.document_id = d.source_document_id
        WHERE d.org_id IS NULL AND d.issuer_cik IS NOT NULL
          AND d.deal_json->>'_assetClass' = 'cmbs'
          AND (d.deal_json->'poolInformation'->>'loanCount')::numeric > 1
          AND jsonb_typeof(d.deal_json->'_build'->'validation'->'grid_evidence') = 'object'
          AND {_N_ERRORS} = 0
        ORDER BY d.deal_slug""",
}
BY_SLUG = """
    SELECT d.deal_slug, d.deal_name, d.updated_at, doc.meta::text AS doc_meta,
           doc.file_hash AS doc_hash
    FROM ag.modeled_deals d LEFT JOIN ag.documents doc ON doc.document_id = d.source_document_id
    WHERE d.org_id IS NULL AND d.deal_slug = ANY(?::text[])
    ORDER BY d.deal_slug"""

# ---- identity ----------------------------------------------------------------------------------
#: A CMBS shelf's library folder and ticker, by the trust name before its series. A shelf not
#: listed files under its name, slugified, with its initials as the ticker.
CMBS_SHELVES = {
    "BBCMS Mortgage Trust": ("bbcms", "BBCMS"),
    "Benchmark": ("benchmark", "BMARK"),
    "BANK": ("bank", "BANK"),
    "BANK5": ("bank5", "BANK5"),
    "BANK5 Trust": ("bank5", "BANK5"),
    "Wells Fargo Commercial Mortgage Trust": ("wfcm", "WFCM"),
    "Morgan Stanley Capital I Trust": ("msc", "MSC"),
    "UBS Commercial Mortgage Trust": ("ubs", "UBSCM"),
    "GS Mortgage Securities Trust": ("gsms", "GSMS"),
    "Morgan Stanley Bank of America Merrill Lynch Trust": ("msbam", "MSBAM"),
    "COMM": ("comm", "COMM"),
    "MSWF Commercial Mortgage Trust": ("mswf", "MSWF"),
    "JPMCC Commercial Mortgage Securities Trust": ("jpmcc", "JPMCC"),
    "J.P. Morgan Chase Commercial Mortgage Securities Trust": ("jpmcc", "JPMCC"),
    "CD": ("cd", "CD"),
    "DBGS": ("dbgs", "DBGS"),
    "Bank of America Merrill Lynch Commercial Mortgage Trust": ("bamll", "BAMLL"),
    "CCUBS Commercial Mortgage Trust": ("ccubs", "CCUBS"),
    "D2-Natixis Multifamily Mortgage Trust": ("d2-natixis", "D2NX"),
    "AXDB": ("axdb", "AXDB"),
    "DBJPM": ("dbjpm", "DBJPM"),
    "FIVE": ("five", "FIVE"),
    "JPMF1 Multifamily Mortgage Trust": ("jpmf1", "JPMF1"),
    "Citigroup Commercial Mortgage Trust": ("cgcmt", "CGCMT"),
    "CSAIL Commercial Mortgage Trust": ("csail", "CSAIL"),
    "BMO": ("bmo", "BMO"),
    "3650R Commercial Mortgage Trust": ("3650r", "3650R"),
}
_SERIES = re.compile(r"^(?P<shelf>.*?)\s*(?P<year>(?:19|20)\d\d)-(?P<series>[A-Za-z0-9]+)\b")
#: The shelf map by lower-cased name: some trusts file under an all-capitals name.
_SHELF_KEYS = {k.lower(): k for k in CMBS_SHELVES}


def canonical_trust_name(name: str) -> str:
    """A filer's all-capitals trust name in the shelf map's spelling ("WELLS FARGO COMMERCIAL
    MORTGAGE TRUST 2021-C59" -> "Wells Fargo Commercial Mortgage Trust 2021-C59"); any other
    name as it is."""
    m = _SERIES.match(name.strip())
    key = _SHELF_KEYS.get(m["shelf"].strip().lower()) if m else None
    if not key or not name.isupper() or key.isupper():
        return name
    return key + name.strip()[len(m["shelf"].strip()) :]


def cmbs_identity(trust_name: str) -> tuple[str, str]:
    """``(shelf folder, deal_id)`` of a CMBS trust from its name ("Benchmark 2026-V22 Mortgage
    Trust" -> ("benchmark", "BMARK-2026-V22"))."""
    m = _SERIES.match(trust_name.strip())
    if not m:
        raise Held(f"no YEAR-SERIES in the trust name {trust_name!r}")
    prefix = m["shelf"].strip()
    shelf, ticker = CMBS_SHELVES.get(_SHELF_KEYS.get(prefix.lower(), prefix)) or (
        re.sub(r"[^a-z0-9]+", "-", prefix.lower()).strip("-"),
        "".join(w[0] for w in re.findall(r"[A-Za-z0-9]+", prefix)).upper(),
    )
    if not shelf or not ticker:
        raise Held(f"no shelf in the trust name {trust_name!r}")
    return shelf, f"{ticker}-{m['year']}-{m['series'].upper()}"


INTERNAL_KEY = re.compile(
    r"^_?(source_document_id|document_id|org_id|notebook_id|user_id|context_id|file_id|"
    r"extracted_by|changed_by)$",
    re.IGNORECASE,
)


def strip_internal(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: strip_internal(v) for k, v in node.items() if not INTERNAL_KEY.match(k)}
    if isinstance(node, list):
        return [strip_internal(v) for v in node]
    return node


def _renamed(node: Any, old: str, new: str) -> Any:
    if isinstance(node, dict):
        return {k: _renamed(v, old, new) for k, v in node.items()}
    if isinstance(node, list):
        return [_renamed(v, old, new) for v in node]
    return new if node == old else node


def _pct(v: float) -> str:
    # Every digit that was posted: two tables at one printed rate are told apart by a nudge of
    # the rate (5.03 and 5.03000001), and ``:g`` would give both scenarios one name.
    return f"{float(v):.10g}"


def slice_label(sl: dict[str, Any]) -> str:
    parts = []
    if sl.get("cer_pct") or sl.get("rm_pct"):
        parts.append(f"CER {_pct(sl.get('cer_pct') or 0)}% / RM {_pct(sl.get('rm_pct') or 0)}%")
    if sl.get("index_rate_pct") is not None:
        parts.append(f"{sl.get('index_name') or 'index'} {_pct(sl['index_rate_pct'])}%")
    if sl.get("index_rates"):
        parts.append(", ".join(f"{k} {_pct(v)}%" for k, v in sl["index_rates"].items()))
    return "; ".join(parts)


# ---- one deal ----------------------------------------------------------------------------------
async def export_deal(row: dict[str, Any], lib: Path, builder: str) -> tuple[Path, list]:
    """Write ``row``'s deal into ``lib``; returns (folder, harmony's own tie-out rows)."""
    from graam.primitives.exec_context import ExecContext

    from graam.bridge.deals.handle_io import DealHandle
    from graam.bridge.deals.sensitivity import sensitivity_tieout
    from graam.tools.graamflows.engine_file import RecordedRun, build_run_file

    CALLS.clear()
    SLICES.clear()
    slug, name = row["deal_slug"], row["deal_name"]
    deal_json = json.loads(await _fetch_deal_json(slug))
    edgar = (json.loads(row.get("doc_meta") or "{}") or {}).get("edgar") or {}
    if edgar.get("entity"):
        # The filer's own name for the trust, not a name read off the document's text.
        name = canonical_trust_name(str(edgar["entity"]).strip())
    handle = DealHandle(deal_slug=slug, deal_json=deal_json, deal_name=name)
    tie = await sensitivity_tieout(handle, slices="all", exec_context=ExecContext())
    rows = [dict(r) for r in (tie.rows or [])]
    if not rows:
        raise Held("harmony's tie-out scored no cell")

    cc = [c for c in CALLS if c["url"] == "CalcCollateral"]
    wf = [c for c in CALLS if c["url"] == "Waterfall"]
    pr = [c for c in CALLS if c["url"] == "Pricing"]
    refused = [c for c in cc + wf if c["status"] != 200]
    if refused:
        raise Held(f"{len(refused)} engine post(s) refused during harmony's tie-out")
    pairs, last = [], None
    for c in CALLS:
        if c["url"] == "CalcCollateral":
            last = c
        elif c["url"] == "Waterfall":
            if last is None or (last["slice"], last["basis"], last["cpr"]) != (
                c["slice"],
                c["basis"],
                c["cpr"],
            ):
                raise Held("a waterfall post does not pair with its collateral post")
            pairs.append((last, c))
    if not pairs:
        raise Held("harmony's tie-out posted no run")

    recorded, extra, ran = [], [], set()
    for c, w in pairs:
        sl = SLICES[c["slice"]]
        unit = (c["request"].get("assumptions") or {}).get("prepaymentType") or "CPR"
        label = slice_label(sl["kw"])
        sc_name = f"{c['basis']} {c['cpr']:g} {unit}" + (f" @ {label}" if label else "")
        ewal, eyld = {}, {}
        for (basis, cls, cpr), e in sl["expected"].items():
            if basis != c["basis"] or float(cpr) != float(c["cpr"]):
                continue
            ran.add((c["slice"], basis, cls, float(cpr)))
            if e.get("wal") is not None:
                ewal[cls] = float(e["wal"])
            if e.get("yield") is not None or e.get("yield_max") is not None:
                eyld[cls] = {
                    k: float(e[src])
                    for k, src in (
                        ("yield", "yield"),
                        ("yieldMax", "yield_max"),
                        ("price", "price"),
                    )
                    if e.get(src) is not None
                }
        recorded.append(
            RecordedRun(
                name=sc_name,
                basis=c["basis"],
                calc_request=c["request"],
                calc_response=c["response"],
                waterfall_request=w["request"],
                waterfall_response=w["response"],
                expected_wal=ewal,
            )
        )
        extra.append(eyld)
    collateral_date = deal_json.get("cutoffDate") or deal_json.get("closingDate")
    run = build_run_file(
        deal_name=name,
        collateral_date=str(collateral_date)[:10] if collateral_date else None,
        runs=recorded,
        description="",
        wal_tolerance=0.15,
        wal_diff_decimals=3,
        asset_subgroups=True,
    )
    for sc, eyld in zip(run["scenarios"], extra):
        if eyld:
            sc["expectedYield"] = eyld

    # Each class's pricing terms, read off the tie-out's cell pricing posts.
    pricing: dict[str, dict[str, Any]] = {}
    tinfo = {
        t.get("trancheName"): t
        for t in (recorded[0].waterfall_request["deal"].get("tranches") or [])
    }
    for p in pr:
        if p["dirty_par"] or not p.get("tn"):
            continue
        params = {
            k: v
            for k, v in p["request"]["params"].items()
            if k not in ("inputType", "inputValue", "settleDate", "balance")
        }
        info = tinfo.get(p["tn"]) or {}
        params["addAccrued"] = (
            bool(info.get("firstSettleDate")) and info.get("payDelay") is not None
        )
        if "rates" in p["request"]:
            params["rates"] = p["request"]["rates"]
        prev = pricing.setdefault(p["tn"], params)
        if prev != params:
            raise Held(f"pricing terms for {p['tn']} differ across runs")
    if (deal_json.get("walScenarios") or {}).get("hecmSlices"):
        # A HECM REMIC supplement defines its own WAL (net reductions), states the accrued
        # interest its IO yield table added to the printed price, and its IO yields can be
        # decided by a tail no model reproduces.
        from graam.tools.graamflows.sensitivity_tieout import hecm_io_accrued_pct

        run["walDefinition"] = "net-reduction"
        settle_d = recorded[0].waterfall_request.get("settleDate")
        for tn, terms in pricing.items():
            pct = hecm_io_accrued_pct(deal_json, tn, settle_d)
            if pct is not None:
                terms["statedAccruedPct"] = float(pct)
            if str((tinfo.get(tn) or {}).get("cashflowType") or "").upper() == "IO":
                terms["ioTailCheck"] = True
    if pricing:
        run["pricing"] = pricing

    # Printed numbers no recorded run covers: listed, so the tie-out counts them.
    unscored = []
    for si, sl in enumerate(SLICES):
        label = slice_label(sl["kw"])
        for (basis, cls, cpr), e in sorted(
            sl["expected"].items(), key=lambda kv: (kv[0][0], kv[0][2], kv[0][1])
        ):
            if (si, basis, cls, float(cpr)) in ran:
                continue
            for metric, v in (("wal", e.get("wal")), ("yield", e.get("yield"))):
                if v is not None:
                    unscored.append(
                        {
                            "basis": basis,
                            "speed": float(cpr),
                            "slice": label,
                            "class": cls,
                            "metric": metric,
                            "printed": float(v),
                            "reason": "the model runs no scenario for this column",
                        }
                    )
    if unscored:
        run["unscored"] = unscored
    run = strip_internal(run)
    if name != row["deal_name"]:
        # The stored model's own name field (a text-read slip) goes out as the filer's name: the
        # engine reports it, it changes no number.
        run = _renamed(run, row["deal_name"], name)
    run["description"] = (
        f"{name}: every column of the published tables, posted exactly as Graam's tie-out "
        "posted it. expectedWal / expectedYield are the printed tables; referenceWal is "
        "what Graam's run of the same request gave."
    )

    # ---- identity and where it goes ------------------------------------------------------------
    closing = deal_json.get("closingDate") or recorded[0].waterfall_request.get("settleDate")
    if not closing:
        raise Held("no closing date")
    m = re.fullmatch(r"ginnie-(\d{4})-(\w+)", slug)
    if m:
        year, ser = m.groups()
        deal_id = f"GNMA-{year}-{ser.upper()}"
        src = GINNIE_CATALOG.get(f"{year}-{ser}".lower())
        if src is None:
            raise Held(f"Ginnie {year}-{ser} is not in the census catalog (no public source)")
        sector, sub, shelf, offering = "agency", "cmo", "ginnie", "agency"
        sources = [
            {
                "kind": "offering-circular-supplement",
                "url": src["source_url"],
                "sha256": src["sha256"],
                "pages": src["pages"],
            }
        ]
        ptypes = {(c["request"].get("assumptions") or {}).get("prepaymentType") for c in cc}
        collateral = (
            "hecm"
            if (deal_json.get("walScenarios") or {}).get("hecmSlices")
            else (
                "multifamily"
                if "CPY" in ptypes
                else "single-family" if "PSA" in ptypes else "agency"
            )
        )
        vintage = int(year)
    else:
        if not str(edgar.get("url", "")).startswith("https://www.sec.gov/") or not re.fullmatch(
            r"[0-9a-f]{64}", str(row.get("doc_hash") or "")
        ):
            raise Held("no public EDGAR source document (url + sha256) on the deal")
        trust = name
        shelf, deal_id = cmbs_identity(trust)
        sector, sub, offering = "cmbs", "conduit", "registered"
        sources = [
            {
                "kind": f"prospectus-{str(edgar.get('form') or '424B').lower()}",
                "url": edgar["url"],
                "sha256": row["doc_hash"],
            }
        ]
        collateral = "multifamily" if "multifamily" in trust.lower() else "commercial"
        vintage = int(str(closing)[:4])
    folder = lib / "deals" / sector / sub / shelf / str(vintage) / deal_id
    if (folder / "manifest.yaml").exists():
        raise Held(f"{folder.relative_to(lib)} is already in the library (a second model of it?)")
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True, default=str) + "\n")
    import yaml

    manifest = {
        "schema_version": 1,
        "deal_id": deal_id,
        "name": name,
        "classification": {
            "sector": sector,
            "subsector": sub,
            "shelf": shelf,
            "vintage": vintage,
            "collateral": [collateral],
        },
        "offering": {"type": offering, "closing_date": dt.date.fromisoformat(str(closing)[:10])},
        "sources": sources,
        "model": {
            "file": "run.json",
            "sha256": hashlib.sha256((folder / "run.json").read_bytes()).hexdigest(),
            "builder_version": builder,
        },
        "history": [{"version": 1, "date": dt.date.today(), "change": "Initial model."}],
    }
    (folder / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False, width=100))
    return folder, rows


async def _fetch_deal_json(slug: str) -> str:
    r = await db_adapter.fetch_one(
        "SELECT deal_json::text AS j FROM ag.modeled_deals WHERE org_id IS NULL AND deal_slug = ?",
        [slug],
    )
    if not r:
        raise Held("the deal is not stored")
    return r["j"]


# ---- acceptance: the library's gate, against harmony's own rows ---------------------------------
def validate(lib: Path, folder: Path) -> None:
    """The library's own validator on the one folder: a deal it rejects is not ready."""
    out = subprocess.run(
        [sys.executable, str(lib / "tools" / "validate.py"), str(folder)],
        cwd=lib,
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise Held(f"the library's validator: {(out.stdout + out.stderr).strip()[-300:]}")


def gate(lib: Path, folder: Path) -> str:
    out = subprocess.run(
        [sys.executable, str(lib / "tools" / "gate.py"), "--engine", ENGINE_URL, str(folder)],
        cwd=lib,
        capture_output=True,
        text=True,
    )
    if out.returncode != 0:
        raise Held(f"the gate failed: {(out.stdout + out.stderr).strip()[-300:]}")
    import yaml

    return (yaml.safe_load((folder / "manifest.yaml").read_text()).get("tieout") or {}).get(
        "status", "?"
    )


def compare(folder: Path, hrows: list) -> tuple[int, int, int, list]:
    """The gate's CSV vs harmony's rows, cell by cell: (same, differ, harmony-only, examples)."""
    rows = {}
    for r in csv.DictReader(open(folder / "tieout" / "issuance.csv")):
        speed, _, rest = r["scenario"].partition(" ")
        sl = rest.split("@ ", 1)[1] if "@ " in rest else ""
        rows[(r["table"], float(speed), sl, r["class"], r["metric"])] = r
    same = diff = only_h = 0
    examples = []
    bases = {"walToMaturity": "wal-to-maturity", "walToCall": "wal-to-call"}
    for h in hrows:
        table = bases.get(h.get("basis"), h.get("basis"))
        sl = slice_label(h)
        for metric, exp_key, act_key, price_key in (
            ("wal", "expected_wal", "actual_wal", None),
            ("yield", "expected_yield", "actual_yield", "actual_price"),
        ):
            if h.get(exp_key) is None and not (
                metric == "yield" and h.get("expected_yield_max") is not None
            ):
                continue
            g = rows.get((table, float(h["cpr_pct"]), sl, h["class"], metric))
            if g is None:
                only_h += 1
                examples.append(("missing in gate", table, h["cpr_pct"], sl, h["class"], metric))
                continue
            hv = h.get(act_key)
            gv = None if g["modeled"] == "" else float(g["modeled"])
            ok = (hv is None and gv is None) or (
                hv is not None and gv is not None and abs(round(hv, 3) - gv) <= 0.0011
            )
            if ok and price_key and h.get(price_key) is not None and g["price"]:
                ok = abs(float(h[price_key]) - float(g["price"])) < 1e-4
            if ok:
                same += 1
            else:
                diff += 1
                examples.append(("differs", table, h["cpr_pct"], sl, h["class"], metric, hv, gv))
    return same, diff, only_h, examples


# ---- driver ------------------------------------------------------------------------------------
GINNIE_CATALOG: dict[str, dict[str, Any]] = {}


def _load_ginnie_catalog() -> None:
    path = Path.home() / "workspace/graam/ginnie-census/catalog.json"
    if path.is_file():
        for s in json.loads(path.read_text())["supplements"]:
            GINNIE_CATALOG[str(s["series"]).lower()] = s


async def select(args) -> list[dict[str, Any]]:
    if args.slugs:
        bad = [s for s in args.slugs if not re.fullmatch(r"[a-z0-9-]+", s)]
        if bad:
            sys.exit(f"not a deal slug: {bad}")
        rows = await db_adapter.fetch_all(BY_SLUG, [args.slugs])
    else:
        rows = await db_adapter.fetch_all(SELECTIONS[args.select])
    rows = [dict(r) for r in (rows or [])]
    if args.shard:
        i, n = (int(x) for x in args.shard.split("/"))
        rows = rows[i - 1 :: n]
    return rows[: args.limit] if args.limit else rows


async def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("slugs", nargs="*")
    ap.add_argument("--select", choices=sorted(SELECTIONS))
    ap.add_argument("--library", type=Path, help="the library checkout to write into")
    ap.add_argument("--held", type=Path, help="where a deal that is not ready is moved")
    ap.add_argument("--status", type=Path, help="one JSON line per deal is appended here")
    ap.add_argument("--shard", help="i/n: every n-th selected deal from the i-th")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--list", action="store_true", help="print the selection and stop")
    args = ap.parse_args(argv)
    if bool(args.slugs) == bool(args.select):
        ap.error("name deals or give --select, not both")

    from harmony.config import set_config

    from graam.config import create_harmony_config

    set_config(create_harmony_config())
    await db_adapter.init_pg_pool()
    ro = await db_adapter.fetch_one("SHOW default_transaction_read_only")
    if (ro or {}).get("default_transaction_read_only") != "on":
        sys.exit(f"the database connection is not read-only: {ro}")
    rows = await select(args)
    if args.list:
        for r in rows:
            print(r["deal_slug"], r["deal_name"], sep="\t")
        print(f"{len(rows)} deal(s)", file=sys.stderr)
        return 0
    if not (args.library and args.held and args.status):
        ap.error("--library, --held and --status are required to export")
    lib, held = args.library.resolve(), args.held.resolve()
    if not (lib / "gate.yaml").is_file():
        sys.exit(f"{lib} is not a deal model library checkout")
    _load_ginnie_catalog()
    builder = (
        "harmony-"
        + subprocess.run(
            ["git", "-C", str(Path(__file__).resolve().parent), "rev-parse", "--short=9", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )

    accepted = 0
    for n, row in enumerate(rows, 1):
        slug, t0 = row["deal_slug"], time.time()
        rec: dict[str, Any] = {"slug": slug, "name": row["deal_name"]}
        folder = None
        try:
            folder, hrows = await export_deal(row, lib, builder)
            rec["folder"] = folder.relative_to(lib).as_posix()
            rec["gate"] = gate(lib, folder)
            validate(lib, folder)  # after the gate, which writes the manifest's tie-out
            same, diff, only_h, examples = compare(folder, hrows)
            rec.update(same=same, differ=diff, harmony_only=only_h)
            if rec["gate"] != "tied":
                raise Held(f"the gate scores it {rec['gate']}")
            if diff or only_h:
                raise Held(
                    f"the gate's tie-out is not harmony's: {diff} differ, {only_h} missing; "
                    f"e.g. {examples[:2]}"
                )
            rec["result"] = "accepted"
            accepted += 1
        except Held as e:
            rec.update(result="held", reason=str(e))
        except Exception as e:
            rec.update(result="held", reason=f"export failed: {e!r}"[:500])
            rec["trace"] = traceback.format_exc()[-1500:]
        if rec["result"] != "accepted" and folder is not None and folder.exists():
            dest = held / folder.relative_to(lib)
            if dest.exists():
                shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(dest))
        rec["seconds"] = round(time.time() - t0, 1)
        with open(args.status, "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")
        print(
            f"[{n}/{len(rows)}] {slug}: {rec['result']}"
            + (f" ({rec.get('reason')})" if rec["result"] != "accepted" else "")
            + f" {rec['seconds']}s",
            flush=True,
        )
    print(f"{accepted} of {len(rows)} accepted", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
