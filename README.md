# Deal Model Library

Cashflow models of public structured-finance deals, free to use. Each model is published with
its tie-out: a row-by-row comparison of what the model produces against the numbers the deal's
own offering document prints. You can see how well a model matches before you rely on it, and
you can rerun the comparison yourself.

The models run on [graam-flows](https://github.com/GraamOrg/graam-flows), Graam's
source-available cashflow engine. [Graam](https://graam.ai) builds and maintains them.

Banks, issuers, hedge funds and asset managers can use the models inside their own firm at no
charge. Offering a deal model service to others is not allowed ([Licence](#licence)).

## Why this is public

The deals here are public. Their offering documents are filed with the SEC or published by the
agencies, and anyone can read them. The cashflow models built from those documents have mostly
sat behind paid licences, so two people looking at the same bond could not easily check each
other's numbers. This library puts the models, and the evidence that they match the documents,
where anyone can read them, run them and challenge them. A model that is wrong gets found
faster when everyone can see it.

## What is here

More than 8,300 deals, closed between 2002 and 2026:

| Sector | Deals | Shelves |
|--------|-------|---------|
| Agency CMO / REMIC | 6,600+ | Ginnie Mae, Freddie Mac, Fannie Mae |
| Agency credit risk transfer | 160+ | STACR, CAS |
| CMBS conduit | 590+ | 35 shelves (BANK, Benchmark, WFCM, COMM, BBCMS, ...) |
| Auto loans | 730+ | 30 shelves (prime, subprime and captive) |
| Auto leases | 170+ | 9 shelves |
| Student loans | 26 | Navient, SLM |

Counts are as of 30 December 2026 and grow as deals are added. [`catalog.csv`](catalog.csv)
is the current list: one row per deal, with its sector, shelf, vintage, closing date, tie-out
status and counts. It opens in Excel.

Across the library the models reproduce more than 3 million printed numbers within the
tolerances below.

## What "tied out" means

An offering document prints tables of results: the weighted average life of each class at each
prepayment speed, and for some classes the yield at a price. A model that is right reproduces
those tables. The tie-out lists every printed number with the model's number beside it.

From [Exeter Automobile Receivables Trust 2023-1](deals/consumer/auto-loan/eart/2023/EART-2023-1),
weighted average life to call at 1.5% ABS, in years:

| Class | Prospectus | Model | Result |
|-------|-----------|-------|--------|
| A1 | 0.13 | 0.125 | tie |
| A2 | 0.53 | 0.513 | tie |
| A3 | 1.07 | 1.059 | tie |
| B | 1.64 | 1.631 | tie |
| C | 2.41 | 2.400 | tie |
| D | 3.33 | 3.318 | tie |

All 72 numbers that prospectus prints tie. The full table is in the deal's
[`tieout/issuance.csv`](deals/consumer/auto-loan/eart/2023/EART-2023-1/tieout/issuance.csv).

A number ties when the model is within 0.15 years on weighted average life, or 0.15 percentage
points on yield. Some interest-only yields turn on payments of less than a cent, or on a few
dollars paid many years out; those have their own rules. The tolerances and the rules are set
once for the whole library in [`gate.yaml`](gate.yaml).

Four things a tie-out does not tell you:

- It tests the model at issuance, against the scenarios the document prints. It does not test
  the deal's performance since.
- It checks interest only where the document prints yields. Yields are compared on more than
  5,500 agency deals, and on none of the CMBS, auto or student loan deals. There the tie-out
  compares average life, which can match even when a class is paid the wrong interest.
- A printed number the model runs no scenario for is listed as `not-run`, not left out. About
  one printed number in twelve is not run today. The counts are in every manifest and in the
  catalog.
- A deal with breaks is still published. Its manifest lists each break and, where known, the reason.

## Find a deal

Deals are filed by sector, subsector, shelf, vintage and deal id:

```
deals/<sector>/<subsector>/<shelf>/<vintage>/<deal_id>/
    manifest.yaml        what the deal is, its sources, its tie-out and its change log
    run.json             the model: a graam-flows run file of every printed scenario,
                         with the printed numbers beside each one
    tieout/              written by the gate, never by hand
        issuance.csv     model against the offering document's tables
        issuance.xlsx    the same rows, formatted
```

For example:

```
deals/agency/cmo/ginnie/2025/GNMA-2025-121/
deals/agency/cmo/freddie/2024/FHLMC-5378/
deals/agency/crt/stacr/2025/STACR-2025-DNA1/
deals/cmbs/conduit/wfcm/2017/WFCM-2017-C38/
deals/consumer/auto-loan/eart/2023/EART-2023-1/
deals/consumer/auto-lease/gmalt/2024/GMALT-2024-1/
```

Sectors and subsectors are listed in [`taxonomy.yaml`](taxonomy.yaml). The vintage is the year
the deal closed. A deal id is the shelf ticker and the series as printed on the cover.

What each file tells you:

- **manifest.yaml**: the deal's identity and classification, the public documents the model was
  built from (by URL and sha256), the engine release it was tied out on, the tie-out status and
  counts, every known break with its reason, and the history of model versions. See
  [docs/manifest.md](docs/manifest.md).
- **run.json**: the model, in the run-file format the graam-flows engine replays, with the
  printed numbers it is scored against. See [docs/gate.md](docs/gate.md).
- **tieout/**: one row per printed number with the modeled value beside it. See
  [docs/tieout.md](docs/tieout.md).

## Check a tie-out yourself

You need git, Docker and Python 3. The whole library is about 2 GB, so this fetches the tools
and one deal:

```bash
git clone --depth 1 --filter=blob:none --sparse https://github.com/GraamOrg/deal-model-library.git
cd deal-model-library
git sparse-checkout set tools docs deals/consumer/auto-loan/eart/2023/EART-2023-1
```

Start the engine release named in [`gate.yaml`](gate.yaml). The port is published to your own
machine only:

```bash
docker run -d --name graam-flows -p 127.0.0.1:5200:5200 \
  -e BIND_ADDRESS=0.0.0.0 -e GRAAMFLOWS_ALLOW_UNAUTHENTICATED=true \
  rusted26/graam-flows:2026.12.29-518bebc
```

Rebuild the deal's tie-out and compare it with the published one:

```bash
pip install pyyaml openpyxl
python tools/gate.py --check deals/consumer/auto-loan/eart/2023/EART-2023-1
```

`1 deal(s) gated, 0 problem(s)` means the published tie-out is exactly what the model produces
on that engine. Without `--check`, the gate writes the tie-out files instead of comparing them.

## Run a deal and print its cashflows

With the engine running (above), [`tools/run.py`](tools/run.py) runs a deal and shows what
each class is paid. Give it a deal folder to see the scenarios its offering document prints:

```bash
python tools/run.py deals/consumer/auto-loan/eart/2023/EART-2023-1
```

```
Exeter Automobile Receivables Trust 2023-1

scenarios:
    1  walToCall 0 ABS
    2  walToCall 1 ABS
    3  walToCall 1.5 ABS
    ...
classes: A1, A2, A3, B, C, D, E, RESERVE, CERTIFICATE
```

Add a scenario, by its number or its name, for a summary of every class:

```bash
python tools/run.py deals/consumer/auto-loan/eart/2023/EART-2023-1 3
```

```
Exeter Automobile Receivables Trust 2023-1: walToCall 1.5 ABS

class                          balance  WAL (yrs)           principal          interest       writedown
A1                       63,000,000.00      0.125       63,000,000.00        393,761.21            0.00
A2                      135,000,000.00      0.513      135,000,000.00      4,048,928.02            0.00
A3                       52,020,000.00      1.059       52,020,000.00      3,251,589.56            0.00
B                        75,720,000.00      1.631       75,720,000.00      7,385,567.96            0.00
...
```

Then choose what to print:

```bash
D=deals/consumer/auto-loan/eart/2023/EART-2023-1
python tools/run.py $D 3 --class A2            # one class, period by period
python tools/run.py $D 3 --collateral          # the pool, period by period, group by group
python tools/run.py $D 3 --csv flows.csv       # every class, every period, every field
python tools/run.py $D 3 --collateral --csv pool.csv    # the pool's rows, with their group
```

```
class A2
period        date       begin balance         principal          interest       writedown         end balance   coupon
     1  2023-03-15      135,000,000.00              0.00        372,937.50            0.00      135,000,000.00    5.850
     2  2023-04-15      135,000,000.00              0.00        658,125.00            0.00      135,000,000.00    5.850
     3  2023-05-15      135,000,000.00      4,054,010.03        658,125.00            0.00      130,945,989.97    5.850
...
```

A deal with several groups prints a table for each, and `--group` picks one:

```bash
python tools/run.py deals/agency/cmo/ginnie/2025/GNMA-2025-198 2 --group 2
```

```
group 2
group  period        date       begin balance        sched prin           prepaid  ...
    2       1  2025-11-28       72,666,666.00         73,211.39         36,396.93  ...
    2       2  2025-12-28       72,557,057.68         73,540.56         48,500.44  ...
...
```

The rows are the ones the waterfall was paid from. A group paid by subgroup has a table for each
subgroup. A group backed by classes of other deals (a re-REMIC) shows what those classes pay it,
at the share the deal holds. The loans behind them are listed at the end, and `--group` prints
those too, in full. With `--collateral` or `--group`, `--csv` writes the collateral rows shown
instead of the classes, with `group`, `subgroup` and `held_deals` columns first. Interest in the
table is before servicing and guaranty fees; `netInterest` in the CSV is after them.

To run your own assumptions in place of the scenario's, state them. Rates are percents:
`--cdr 2` is 2% a year.

```bash
python tools/run.py $D 3 --cpr 15 --cdr 8 --severity 50     # prepayment, defaults, loss severity
python tools/run.py $D 3 --cpr 300 --prepay-type PSA        # a speed in another convention
python tools/run.py $D 3 --to maturity                      # the same scenario, call not exercised
python tools/run.py $D 9 --to call --cdr 8 --severity 50    # your losses, run to the call
python tools/run.py deals/agency/cmo/ginnie/2025/GNMA-2025-121 2 --index Sofr30Avg=4.5   # a floating index
```

Each assumption you state replaces the scenario's; the rest stay as the scenario has them.

`--to call` and `--to maturity` run any scenario either way. To call, the deal's call is
exercised as the model's own to-call scenarios exercise it; a deal whose offering document
prints no to-call table has no call in its model, and the tool says so.

A deal with a floating class lists its index when you run it with no scenario. If you set no
level and the scenario carries none, the engine assumes one and the tool says so.

If you fetched one deal as above, fetch another the same way before you run it:
`git sparse-checkout add deals/agency/cmo/ginnie/2025/GNMA-2025-121`. A deal that holds classes
of other deals (a re-REMIC) needs those deals too; the tool names the folders to fetch.

## The gate

Tie-outs are built by the gate, not by whoever wrote the model. [`tools/gate.py`](tools/gate.py)
runs every printed scenario on the engine release pinned in `gate.yaml`, compares each printed
number with the engine's under the library's tolerances, and writes the tie-out files and the
manifest's tie-out block. A deal's author cannot change the tolerances or the engine for one
deal: a change to `gate.yaml` re-gates the whole library.

Two checks run before every push (`tools/ci.sh`):

- `tools/gate.py --check` refuses a tie-out that is not exactly what the model produces.
- `tools/validate.py` checks that each deal is filed where its manifest says, that `run.json`
  matches the checksum in the manifest and carries the model's inputs only (never projected
  cashflows), that the counts in the manifest agree with the tie-out rows, and that
  `catalog.csv` is up to date.

See [docs/gate.md](docs/gate.md).

## Where the deals come from

Every model is built from the deal's public offering document:

- Ginnie Mae, Freddie Mac and Fannie Mae REMICs, from the offering circular supplements the
  agencies publish.
- Freddie Mac STACR and Fannie Mae CAS, from the offering documents the agencies post on their
  capital markets sites.
- CMBS, auto and student loan deals registered with the SEC, from the prospectus filed on EDGAR.

Documents are linked, not copied. A manifest stores each document's URL and checksum, so you
can open the same document the model was built from.

We are setting up automatic intake: new deals will be added as they are published on EDGAR and
the agency sites.

## Graam

The library and the engine are free to use. [Graam](https://graam.ai) is the analyst built on
top of them: it prices bonds, runs bid lists, builds rate sheets and structures deals, and it
calculates on these models with this engine.

The models here describe each deal at issuance. Updated collateral and factors are available on
the [Graam](https://graam.ai) platform.

## Corrections and new deals

- **A number looks wrong.** Open an issue with the deal id and the number. A wrong model is a
  bug and is fixed in the open: the manifest's history records each change and the tie-out after it.
- **You want a deal added.** Open an issue with a link to the offering document.
- **You issue deals.** Write to hello@graam.ai to have your shelf modeled and kept current here.
- **Pull requests.** Welcome for the tools and the docs. A pull request that adds or changes a
  model is gated by a maintainer on a disposable runner before it is merged
  ([docs/gate.md](docs/gate.md#models-from-outside-contributors)).

Report a security problem privately to security@graam.ai, not in an issue.

## No warranty, no advice

The models are provided as they are, with no warranty. They describe each deal as its offering
document does at issuance and may contain errors. Nothing here is investment advice or an offer
to buy or sell a security. Check a model against the deal's own documents before you rely on it.

Graam is not affiliated with, and the library is not endorsed by, Ginnie Mae, Freddie Mac,
Fannie Mae, or any issuer, sponsor, servicer or trustee of a deal modeled here. Deal and shelf
names belong to their owners and are used only to identify the deals.

## Licence

[Business Source License 1.1](LICENSE). You may use the models to analyse, price, monitor or
trade the securities they describe, including inside your own firm, at no charge. You may not
use them to offer a deal model service to others. Each version converts to Apache 2.0 on the
change date in the licence. For other arrangements write to licensing@graam.ai.
