# The gate

A deal's tie-out is built by the gate, never by the deal's author. The author supplies the model
and the numbers the deal's documents print; `tools/gate.py` runs the model on the engine release
pinned in [`gate.yaml`](../gate.yaml), compares each printed number with the engine's, and writes
the result. CI runs the gate before every push and refuses a deal whose committed tie-out is not
exactly what the gate builds.

## What the author supplies

| file | what it is |
|------|-----------|
| `run.json` | the model, as a graam-flows **run file**: the engine requests for every scenario the documents print a table for, with the printed numbers beside each scenario |
| `manifest.yaml` | identity, sources, change log; everything except the `tieout` block and `model.sha256` / `model.engine*` |

### run.json

A run file is the format the graam-flows CLI replays (`dotnet run --project src/GraamFlows.Cli -- wal-tests run.json` in graam-flows), so
anyone can rerun a model with the public engine alone. It holds the requests themselves, not a
description of the deal that a reader would have to rebuild:

```json
{
  "graamflowsRun": 1,
  "dealName": "GNMA 2026-172",
  "collateralDate": "2026-09-01",
  "calcCollateral": { "assets": ["..."], "projectionDate": "2026-09-30", "settleDate": "2026-09-30" },
  "waterfall": { "deal": { "tranches": ["..."], "unifiedWaterfall": {} }, "settleDate": "2026-09-30" },
  "walField": "balanceWal",
  "scenarios": [
    {
      "name": "walToMaturity 5 CPY",
      "basis": "walToMaturity", "speed": 5, "prepaymentType": "CPY",
      "calcCollateral": { "assumptions": { "cpr": 5, "prepaymentType": "CPY" } },
      "waterfall": {},
      "expectedWal": { "A": 6.9, "AC": 8.2 },
      "expectedYield": { "IO": { "yield": 6.2, "price": 6.819 } },
      "referenceWal": { "A": 6.9031, "AC": 8.1712 }
    }
  ],
  "pricing": {
    "IO": { "dayCount": "30/360", "compounding": "SemiAnnual", "payDelay": 15, "isIo": true,
            "startAccrualPeriod": "2026-09-16", "addAccrued": true }
  },
  "unscored": [
    { "basis": "walToCall", "speed": 25, "class": "A", "metric": "wal", "printed": 4.1,
      "reason": "the model runs no scenario for this column" }
  ]
}
```

- `calcCollateral` / `waterfall` are the request bodies every scenario shares. Each scenario
  states only the top-level keys that differ (its speed, a call trigger, an index level, a
  different loan set for a 0% column), merged over the shared body.
- A scenario whose collateral the builder changed before the waterfall (a reserve deposit, a
  modification loss) carries `collateralAdjustments` (amounts added to the engine's rows). A deal
  that pays a group by subgroup states `collateralSubgroups` (`{"2A": "2"}`, on the file or on a
  scenario): each row the engine projects under a subgroup's number is paid as a row of its group
  stating that subgroup. A model
  never carries projected cashflows: a scenario with `collateralCashflows` is refused, by the
  validator and by the gate.
- Since engine 2026.12.20-160bfc0 a deal paid by subgroup can instead state each asset's
  `subgroup` in `calcCollateral` (graam-flows#235): the engine returns the rows as its group's,
  stating the subgroup, and the model needs no `collateralSubgroups`.
- `expectedWal` / `expectedYield` are the printed numbers. A censored yield (printed as "less
  than" a bound) carries `yieldMax` instead of `yield`. `price` is the printed price, when the
  document states one.
- `redemptionDate` (library extension, on a scenario; ignored by the CLI): the printed yields are to
  that date, as a Callable Class's table prints them. Each class is priced on its cashflows up to
  the payment date in that month, when it is paid its remaining balance and the month's interest.
  Such a scenario states yields only, no WALs.
- `referenceWal` is what Graam's own run gave; the gate does not score against it.
- `pricing` (library extension, ignored by the CLI) holds each class's pricing terms: the
  engine's Pricing params, plus
  - `addAccrued`: the class's notes accrue before settlement, so its yields are struck on the
    price plus the accrued interest the engine computes at settlement;
  - `statedAccruedPct`: the accrued interest, in percent of the class balance, that the document
    says it added to its printed prices (a HECM REMIC's IO yield table);
  - `ioTailCheck`: an interest-only yield is not checked when it is decided by its tail (the
    `io_tail` rule in `gate.yaml`), or when it misses where the class is paid nothing after
    its first payment and every yield where the class is paid ties (`io_no_cash`). Such a row keeps
    both yields, its status is `not-run` and its note says why.

  A yield is struck at the printed price, or at par when the document prints none.
- `walDefinition` (library extension): the WAL the document defines. `balance` (the default) is
  the engine's balance-weighted WAL. `net-reduction` is a HECM REMIC supplement's: each net
  reduction of the balance or notional, times the 30/360 years from issuance to its
  distribution date, over the sum of the reductions. The gate computes it from the engine's
  class cashflows. The graam-flows CLI does not read this field, so it scores such a model on
  `balanceWal`.
- `classWalDefinitions` (library extension): the same, for single classes, `{"ZA": "net-reduction"}`.
  Only a class an `ACCRETING_PASS_THROUGH` step pays, or an exchange class made with one (Ginnie Mae
  2018-135's ZY, of CZ and GZ), may be named. Such a class of an ordinary
  re-REMIC (Ginnie Mae 2018-070's ZA) grows with the accrual class behind it, and its supplement
  defines the WAL on "the net reduction, if any" of its balance; `balanceWal` nets the growth off.
  Every other class of the deal keeps the engine's WAL.
- `unscored` (library extension) lists printed numbers the model runs no scenario for, so the
  tie-out counts them as not run instead of leaving them out.

## Deals that hold other deals (re-REMICs)

A model whose loans are classes of another deal in this library points to that deal. It never
carries a copy of it. Where the engine takes an underlying deal (the `underlying` list of
`unifiedWaterfall`, or of one of its `groups`), the run file states a pointer:

```json
{"model": "agency/cmo/fannie/2021/FNMA-2021-041",
 "modelSha256": "9ab2...",
 "factorMonth": "2024-06",
 "collateralGroups": {"10": "2021-041:1"},
 "currentBalances": {"DA": 962626962.5, "IA": 192525392.5},
 "holdings": [{"class": "DA", "fraction": 0.0759877152}]}
```

| field | meaning |
|-------|---------|
| `model` | the held deal, by its folder under `deals/`; the manifest's `underlying` lists the same path |
| `modelSha256` | the held `run.json` this model was tied on |
| `collateralGroups` | each held group, by the held model's own number, and the group number its loans carry in this file's `calcCollateral` |
| `factorMonth`, `currentBalances` | every class of the held groups at its balance that month; 0 once paid off |
| `holdings` | the class held and the share of it |
| `subgroup` | optional: the subgroup of this deal the holding pays |
| `underlying` | optional: for a held group that is itself backed by other deals, `{the held model's group: [pointers]}` |

The loans are the parent's own statement: its document prints their rate, remaining term and age. No
pool data is stored. The held deal supplies its classes and its waterfall.

`tools/held.py` turns a pointer into what the engine runs: the held model on those groups and classes
alone, each class at the balance stated, paying first on the parent's first payment date. It refuses
a held model that has changed since (`modelSha256`) and a class the held waterfall pays with no
balance stated.

A held group paid by subgroup carries its loans by the held model's own subgroup names. A held group
backed by other deals states them again inside the pointer, at the parent's `factorMonth`; they must
be the deals, classes and shares the held model itself states, or the pointer is refused. Every deal
at every level is listed in the manifest's `underlying`.

When a held deal's model changes, every deal that points to it is gated again: `--since` selects
them, and `tools/validate.py` refuses a pointer whose `modelSha256` is not the held file's.

## Revolving trusts (credit card master trusts)

A credit card trust's prospectus prints no weighted average life or yield table: its notes are
soft bullets on a revolving pool. Such a deal is held to its monthly trustee reports (EDGAR
10-D) instead, through the engine's revolving route:

```json
{
  "graamflowsRun": 1,
  "route": "revolving",
  "dealName": "...",
  "revolving": { "...": "the POST /api/revolving body: program, series, printed pool figures" },
  "scenarios": [
    {
      "name": "trustee 2024-01 to 2025-12",
      "revolving": { "...": "top-level keys that differ, e.g. actual_periods for this window" },
      "expected": [
        { "date": "2025-01-15", "series": "2024-A1", "figure": "floatingPct", "unit": "pct",
          "printed": "4.1234", "report": "10-D", "page": 3 },
        { "date": "2025-01-15", "series": "2024-A1", "class": "A", "figure": "interest",
          "unit": "usd", "printed": "1,234,567.89" }
      ]
    }
  ]
}
```

For each scenario the gate posts `POST /api/revolving` (the shared body with the scenario's
top-level keys over it) and reads each printed figure's modeled value off the response: a class
figure from `trancheCashflows["<series>/<class>"]`, a series figure from
`series["<series>"].periods`, a program figure (no series) from `periods`, on the row whose
distribution date is the cell's `date`; `figure` names the field (dotted for a nested one, such
as `tranche.numerator`). `printed` is the figure as the report prints it, a string. Amounts are
scored on `trustee.tolerances.usd` and percentages on `trustee.tolerances.pct` in `gate.yaml`,
widened to half the last printed place for a figure printed to fewer places. The rows go to
`tieout/trustee.csv` and `.xlsx` (table `trustee`, basis the report, scenario the distribution
date, class `series` or `series/class`, metric the figure), and the manifest's tie-out lists
those files and the trustee bands. The model carries the trust's rules and the printed pool
figures it replays, never modeled cashflows.

## What the gate does

For each scenario, exactly as the graam-flows CLI replays a run file:

1. `POST /api/CalcCollateral` with the merged collateral body, then `collateralSubgroups`, then
   any `collateralAdjustments`.
2. `POST /api/Waterfall` with the merged waterfall body, paid from those collateral rows.
3. For each printed WAL: the engine's WAL for the class in `gate.yaml`'s `wal_field`
   (`balanceWal`), or the WAL the model's `walDefinition` names, computed from the engine's
   class cashflows.
4. For each printed yield: `POST /api/Pricing` on the class's cashflows at the cell's price.

Each modeled number is rounded to 3 decimals and scored against the printed one using the
tolerances in `gate.yaml`. The gate then writes:

- `tieout/issuance.csv` and `tieout/issuance.xlsx` (one row per printed number, [docs/tieout.md](tieout.md))
- the manifest's `tieout` block: status, counts, the engine release, and the breaks by class and
  metric, keeping any `reason` an author wrote beside a break
- `model.sha256` (of run.json), `model.engine`, `model.engine_version`, and the last history entry's `tieout`

Not scored yet: decrement tables (the percent of each class outstanding on each date), and
trustee reports. A deal whose documents print no table goes in with status `no-tieout`; one
whose printed tables the model runs no scenario for goes in as `unscored`, with every printed
number in the CSV as `not-run`.

## Running it

```bash
docker run -d --name graam-flows -p 127.0.0.1:5200:5200 \
  -e BIND_ADDRESS=0.0.0.0 -e GRAAMFLOWS_ALLOW_UNAUTHENTICATED=true \
  rusted26/graam-flows:2026.12.29-518bebc                             # the version in gate.yaml
pip install pyyaml openpyxl
python tools/gate.py deals/agency/cmo/ginnie/2026/GNMA-2026-172       # write the tie-out
python tools/gate.py --check --jobs 4                                 # rebuild and compare
```

## CI runs locally

`tools/ci.sh` is the CI: it validates every deal, starts the pinned engine in Docker, and gates
the deals changed since `origin/main` (`tools/ci.sh <ref>` for another base, `--all` for every
deal; `JOBS=8` to gate more at once). Install it as the pre-push hook once per clone:

```bash
git config core.hooksPath tools/hooks
```

The GitHub Actions workflow runs the same steps but only when started by hand, so pushes spend no
Actions minutes.

## Changing the engine or the tolerances

Edit `gate.yaml` and run the gate over the whole library in the same pull request. Every deal's
tie-out moves to the new release at once, and the diff shows exactly which numbers changed.

## Models from outside contributors

The engine evaluates formulas written in a model's deal, so a model is run only where it can do
no harm. A pull request from outside that adds or changes a model is gated on a disposable
runner (the manual workflow, or a throwaway container), never on a maintainer's machine, and is
merged only after a maintainer has read it. Workflows on pull requests from outside
collaborators wait for a maintainer's approval. The same care applies to you: run a model from
a fork or a pull request in a container you can throw away.
