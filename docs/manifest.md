# manifest.yaml

Every deal folder has one `manifest.yaml`. It is the deal's record: what the deal is, which
documents the model was built from, which model file is current, how that model tied out, and
what changed between versions. `tools/validate.py` checks every field below.

The author writes the identity, sources and history. The gate ([docs/gate.md](gate.md)) writes
the `tieout` block, `model.sha256`, `model.engine*` and the last history entry's `tieout`.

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
  file: run.json
  sha256: 9ab2...                      # gate: of run.json, as committed
  builder_version: harmony-479b287fc   # the Graam build that wrote run.json
  engine: graam-flows                  # gate
  engine_version: 2026.12.13-d38d96d   # gate: the release the tie-out was run on

tieout:                                # written by the gate
  status: breaks                       # tied | breaks | unscored | no-tieout
  as_of: 2026-12-18
  engine: graam-flows 2026.12.13-d38d96d
  files:
    - tieout/issuance.csv
    - tieout/issuance.xlsx
  tolerances:                          # gate.yaml, the bands the status column was scored against
    wal_years: 0.15
    yield_pct: 0.15
  counts:                              # equal to the counts in the CSV
    cells: 81
    tie: 79
    break: 2
    not_run: 0
  breaks:                              # one entry per class + metric that breaks
    - class: AI
      metric: yield
      cells: 2
      worst_diff: -4.77
      reason: Class AI stays unpaid; a certificate below the strike can bind its floor.  # author, optional

history:                               # newest last; one entry per published model version
  - version: 1
    date: 2026-12-01
    change: Initial model.
    tieout: 75/81
  - version: 2
    date: 2026-12-18
    change: IO strike floor read from the paired fixed class.
    tieout: 79/81

notes:                                 # optional; one per class, written by the exporter
  - class: FA
    note: Coupon formula read from the offering document; the document prints no yield for this
      class, so no published number tests the coupon.
```

## Status

| status | meaning |
|--------|---------|
| `tied` | every compared cell is within tolerance (`break == 0`, `cells > 0`) |
| `breaks` | at least one compared cell is outside tolerance; each class + metric is listed in `breaks` |
| `unscored` | the documents print numbers, but the model runs none of their scenarios; every printed number is in the CSV as `not-run` |
| `no-tieout` | the documents print nothing to compare against |

Deals with breaks are published. The breaks are part of the record. An author may add a `reason`
to a break; the gate keeps it as long as that class and metric still break.

## History

`history` is the change log a reader sees. Each entry is one published version of the model:
what changed (written by the author) and what the tie-out was afterwards, as `tie/cells` (written
by the gate). Git history keeps the exact diffs.


## Notes

`notes` lists, per class, what in the model no printed number tests. Today that is a coupon
formula (floating, inverse floating, WAC or toggle) read from the offering document for a class the
document prints no yield for: its WALs and every printed yield tie, but nothing published checks
the coupon itself. A coupon set by hand, not read from the document, is not published on a note:
it needs a printed yield that ties.
