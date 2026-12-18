# Tie-out files

A tie-out compares the model's output with the numbers the deal's documents print. Each deal
keeps its tie-outs under `tieout/`, as a CSV (the record, checked by CI) and an Excel copy of the
same rows for reading.

| file | compares the model against |
|------|---------------------------|
| `issuance.csv` / `.xlsx` | the offering document's tables: decrement / weighted average life tables, yield and price tables, sensitivity grids |
| `trustee.csv` / `.xlsx` | the trustee's monthly distribution reports (EDGAR 10-D): balances, interest and principal paid, period by period |

## Columns

One row per printed number.

| column | meaning |
|--------|---------|
| `table` | which printed table the number comes from (e.g. `wal`, `yield`, `decrement`, `distribution`) |
| `basis` | the prepayment / default convention of the table (`PSA`, `CPR`, `CER 0% / RM 0%`, ...) |
| `scenario` | the column of the table (`100 PSA`, `10 CPR`, a payment date for trustee rows) |
| `class` | the class (tranche) |
| `metric` | `wal`, `yield`, `price`, `decrement_pct`, `balance`, `interest`, `principal`, ... |
| `printed` | the number the document prints |
| `modeled` | the number this model produces |
| `diff` | `modeled - printed` |
| `tolerance` | the band `diff` was scored against |
| `status` | `tie`, `break` or `not-run` (the model produced no number for this cell) |
| `price` | for yield rows, the price the modeled yield was struck at |
| `price_source` | `published` (the document states the price) or `default` (the engine supplied it) |
| `page` | the document page the printed number is on |

Percent values are in percent (`5.25` means 5.25%), not fractions. WAL is in years.
