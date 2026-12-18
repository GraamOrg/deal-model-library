# manifest.yaml

Every deal folder has one `manifest.yaml`. It is the deal's record: what the deal is, which
documents the model was built from, which model file is current, how that model tied out, and
what changed between versions. `tools/validate.py` checks every field below.

```yaml
schema_version: 1
deal_id: GNMA-2025-121                 # = the folder name
name: Government National Mortgage Association Guaranteed REMIC Trust 2025-121

classification:
  sector: agency                       # taxonomy.yaml
  subsector: cmo                       # taxonomy.yaml
  shelf: ginnie                        # = the shelf folder
  vintage: 2025                        # = the vintage folder (year the deal closed)
  collateral: [single-family]          # free text tags: single-family, multifamily, hecm, ...

offering:
  type: agency                         # taxonomy.yaml offering_types
  closing_date: 2025-07-30

underlying:                            # deals this one is backed by (a re-REMIC's parents)
  - agency/cmo/ginnie/2025/GNMA-2025-076

sources:                               # the public documents the model was built from
  - kind: offering-circular-supplement
    url: https://www.ginniemae.gov/...
    sha256: 4f1c...                    # of the PDF at that URL
    pages: 212

model:
  file: deal.json
  sha256: 9ab2...                      # of deal.json, as committed
  engine: graam-flows
  engine_version: 2026.12.13-d38d96d   # the engine release the tie-out was run on
  builder_version: 2026.12.18-479b287  # the Graam build that wrote deal.json

tieout:
  status: breaks                       # tied | breaks | no-tieout
  as_of: 2026-12-18
  files:
    - tieout/issuance.csv
    - tieout/issuance.xlsx
  tolerances:                          # the bands the status column was scored against
    wal_years: 0.15
    yield_pct: 0.15
  counts:                              # must equal the counts in the CSV files
    cells: 81
    tie: 79
    break: 2
    not_run: 0
  known_breaks:                        # every break explained, one entry per class + metric
    - class: AI
      metric: yield
      reason: Class AI stays unpaid; a certificate below the strike can bind its floor.

history:                               # newest last; one entry per published model version
  - version: 1
    date: 2026-12-01
    change: Initial model.
    tieout: 75/81
  - version: 2
    date: 2026-12-18
    change: IO strike floor read from the paired fixed class.
    tieout: 79/81
```

## Status

| status | meaning |
|--------|---------|
| `tied` | every compared cell is within tolerance (`break == 0`, `cells > 0`) |
| `breaks` | at least one compared cell is outside tolerance; each is listed in `known_breaks` |
| `no-tieout` | the documents publish nothing to compare against, or the comparison has not run |

Deals with breaks are published. The breaks are part of the record, explained by class and metric.

## History

`history` is the change log a reader sees. Each entry is one published version of `deal.json`:
what changed and what the tie-out was afterwards, as `tie/cells`. The last entry's `tieout` must
match `tieout.counts`. Git history keeps the exact diffs.
