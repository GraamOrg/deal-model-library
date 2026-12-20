# Tie-out files

A tie-out compares the model's output with the numbers the deal's documents print. Each deal
keeps its tie-outs under `tieout/`, as a CSV (the record) and an Excel copy of the same rows for
reading. Both are written by the gate ([docs/gate.md](gate.md)); CI refuses any other edit.

| file | compares the model against |
|------|---------------------------|
| `issuance.csv` / `.xlsx` | the offering document's tables: decrement / weighted average life tables, yield and price tables, sensitivity grids |
| `trustee.csv` / `.xlsx` | the trustee's monthly distribution reports (EDGAR 10-D), for revolving trusts such as credit card master trusts ([docs/gate.md](gate.md#revolving-trusts-credit-card-master-trusts)) |

## Columns

One row per printed number.

| column | meaning |
|--------|---------|
| `table` | which printed table the number comes from: `wal-to-maturity`, `wal-to-call` |
| `basis` | the prepayment convention of the table (`PSA`, `CPR`, `CPY`, `ABS`, ...) |
| `scenario` | the column of the table (`100 PSA`, `10 CPR`), with any other stated assumption after `@` (`5 CPR @ CER 1% / RM 0%`) |
| `class` | the class (tranche) |
| `metric` | `wal` or `yield` (decrement tables are listed but not yet scored) |
| `printed` | the number the document prints (`< x` for a cell the document prints as "less than x") |
| `modeled` | the number this model produces |
| `diff` | `modeled - printed` |
| `tolerance` | the band `diff` was scored against |
| `status` | `tie`, `break` or `not-run` (the model produced no number for this cell) |
| `price` | for yield rows, the price the modeled yield was struck at |
| `price_source` | `published` (the document states the price) or `default` (par, plus accrued interest where the class states its accrual terms) |
| `page` | the document page the printed number is on, where the model records it |
| `note` | why a cell was not run, or how its price was chosen |

Percent values are in percent (`5.25` means 5.25%), not fractions. WAL is in years.
