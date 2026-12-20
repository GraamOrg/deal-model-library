# Ginnie export from an agency pipeline run (no database)

The exporter behind the Ginnie deals on main since be3cf4b. It is not meant for main: it lives
on this branch so every machine exporting Ginnie deals writes the same manifests.

- `export_deal_library_f197.py`: harmony's `scripts/export_deal_library.py` at f197099e7,
  verbatim (harmony #7148).
- `dml_export.py`: changes one thing. The deal JSON is the agency pipeline's own build of the
  series (`stages.read` + `stages.assemble`, LLM-free), not a row of the production database, and
  no database is opened at all.

Run it from a harmony checkout at the commit that tied the series, with the pinned engine local:

    APIPE_SRC=<harmony>/src BIGQUERY_PROJECT_ID=graam-477320 GRAAMFLOWS_URL=http://127.0.0.1:<port> \
      <env without PG*/LLM vars> <harmony>/.venv/bin/python dml_export.py \
      --library <library checkout> --held <dir> --status <file.jsonl> \
      --builder harmony-<commit> 2025-205 2025-206 ...

It reads the Ginnie catalog at `~/workspace/graam/ginnie-census/catalog.json` (series, closing
dates). Each deal is accepted only when the library's validator passes it, the gate scores it
`tied` on the pinned engine, and the gate's tie-out equals harmony's cell for cell. Anything
else is moved to `--held` with the reason.
