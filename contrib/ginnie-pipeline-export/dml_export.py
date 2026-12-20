"""Export pipeline-tied Ginnie deals to the deal model library with harmony PR #7148's exporter
(commit f197099e7, copied verbatim to export_deal_library_f197.py), changing ONE thing: the deal
JSON is the agency pipeline's own build of the series (read + assemble, LLM-free, no database),
not a row of the production database. No database is opened at all.

    dml_export.py --library LIB --held DIR --status FILE --builder harmony-<commit> SERIES...
"""
import argparse, asyncio, importlib.util, json, shutil, sys, time, traceback
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "export_deal_library", str(Path(__file__).with_name("export_deal_library_f197.py")))
ex = importlib.util.module_from_spec(spec); spec.loader.exec_module(ex)

from graam.agency_pipeline import stages
from graam.tools.graamflows.synthetic_pool_tape import persistence_off

DEALS: dict = {}

async def _pipeline_deal_json(slug: str) -> str:
    if slug not in DEALS:
        raise ex.Held("the pipeline built no deal for it")
    return json.dumps(DEALS[slug])

ex._fetch_deal_json = _pipeline_deal_json

async def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("series", nargs="+")
    ap.add_argument("--library", type=Path, required=True)
    ap.add_argument("--held", type=Path, required=True)
    ap.add_argument("--status", type=Path, required=True)
    ap.add_argument("--builder", required=True)
    a = ap.parse_args(argv)
    lib, held = a.library.resolve(), a.held.resolve()
    assert (lib / "gate.yaml").is_file()
    ex._load_ginnie_catalog()
    accepted = 0
    for n, series in enumerate(a.series, 1):
        t0 = time.time(); slug = f"ginnie-{series.lower()}"
        rec = {"slug": slug, "series": series}; folder = None
        try:
            d = BUILT.get(series)
            if not isinstance(d, dict):
                raise ex.Held(f"the pipeline refused to build it: {str(d)[:200]}")
            DEALS[slug] = d
            row = {"deal_slug": slug, "deal_name": d.get("dealName") or f"GNMA {series}",
                   "doc_meta": None, "doc_hash": None}
            rec["name"] = row["deal_name"]
            with persistence_off():
                folder, hrows = await ex.export_deal(row, lib, a.builder)
            rec["folder"] = folder.relative_to(lib).as_posix()
            rec["gate"] = ex.gate(lib, folder)
            ex.validate(lib, folder)
            same, diff, only_h, examples = ex.compare(folder, hrows)
            rec.update(same=same, differ=diff, harmony_only=only_h)
            if rec["gate"] != "tied":
                raise ex.Held(f"the gate scores it {rec['gate']}")
            if diff or only_h:
                raise ex.Held(f"the gate's tie-out is not harmony's: {diff} differ, {only_h} missing; e.g. {examples[:2]}")
            rec["result"] = "accepted"; accepted += 1
        except ex.Held as e:
            rec.update(result="held", reason=str(e))
        except Exception as e:
            rec.update(result="held", reason=f"export failed: {e!r}"[:500]); rec["trace"] = traceback.format_exc()[-1500:]
        if rec["result"] != "accepted" and folder is not None and folder.exists():
            dest = held / folder.relative_to(lib)
            if dest.exists(): shutil.rmtree(dest)
            dest.parent.mkdir(parents=True, exist_ok=True); shutil.move(str(folder), str(dest))
        rec["seconds"] = round(time.time() - t0, 1)
        with open(a.status, "a") as f: f.write(json.dumps(rec, default=str) + "\n")
        print(f"[{n}/{len(a.series)}] {series}: {rec['result']}" + (f" ({rec.get('reason')})" if rec["result"] != "accepted" else "") + f" {rec['seconds']}s", flush=True)
    print(f"{accepted} of {len(a.series)} accepted", file=sys.stderr)

BUILT: dict = {}

if __name__ == "__main__":
    # Build first, outside any event loop: the pipeline's stages run their own.
    for s in [x for x in sys.argv[1:] if not x.startswith("--")]:
        if "-" in s and s[:4].isdigit():
            try:
                p, _ = stages.read(s); d, _k = stages.assemble(p); BUILT[s] = d
            except Exception as e:
                BUILT[s] = f"build failed: {e!r}"
    asyncio.run(main(sys.argv[1:]))
