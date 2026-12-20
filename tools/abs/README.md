# Consumer ABS: student loans and auto loans

Deterministic builders that read a deal's public prospectus from SEC EDGAR, model it on the pinned
graam-flows release and file it in this library through the same gate as every other deal. No
model or LLM is involved anywhere in the path: parsing is BeautifulSoup and regular expressions,
modelling is arithmetic, and the tie-out is `tools/gate.py`.

| family | shelf | deals in `deals.csv` | parser | builder |
|---|---|---|---|---|
| FFELP student loans | SLM Student Loan Trust 2010-1 to 2014-2 | 19 | `ffelp_parse.py` | `calibrate.py` + `ffelp.py` |
| FFELP student loans | Navient Student Loan Trust 2014-1 to 2015-3 | 11 | `ffelp_parse.py` | `calibrate.py` + `ffelp.py` |
| Auto loans | Exeter Automobile Receivables Trust | 2 (2023-1, 2026-2) | `auto_parse.py` | `auto.py` |
| Auto loans | CarMax Select Receivables Trust | 1 (2024-A) | `auto_parse_carmax.py` | `auto.py` |
| Auto loans | Ally Auto Receivables Trust | 1 (2026-1) | `auto_parse_ally.py` | `auto.py` |
| Auto loans | Hyundai Auto Receivables Trust | 2 (2026-B, 2026-C) | `auto_parse_hyundai.py` | `auto.py` |
| Auto loans | Santander Drive / Drive Auto Receivables Trust | 3 (SDART 2025-1, 2025-4; DRIVE 2024-2) | `auto_parse_sdart.py` | `auto.py` |

Exeter also lists eight more deals (2021-3 to 2026-1). Rows with no URL are found by EDGAR
full-text search on the exact trust name; a name with no single 424(b) (a 144A deal) is refused.

`deals.csv` lists each deal's 424(b) on EDGAR (family, name, CIK, accession, form, filing date, URL).

## Run it (on a machine that can reach www.sec.gov)

```bash
cd <deal-model-library checkout> && git checkout claude/consumer-abs
pip install pyyaml openpyxl numpy scipy beautifulsoup4 lxml
docker run -d --name dml-engine -e PORT=5200 -e BIND_ADDRESS=0.0.0.0 \
  -e GRAAMFLOWS_ALLOW_UNAUTHENTICATED=true -p 127.0.0.1:5200:5200 \
  rusted26/graam-flows:<engine.version in gate.yaml>   # as tools/ci.sh starts it
export GATE_ENGINE=http://127.0.0.1:5200
export SEC_USER_AGENT="<company> <contact email>"   # SEC's fair-access policy requires one

# the two deals already tied from hand-checked facts first: their parse is compared with
# fixtures/ and any difference is printed in the status line
python tools/abs/build_deals.py --only "Navient Student Loan Trust 2014-7" "Exeter Automobile Receivables Trust 2023-1"

# then everything
python tools/abs/build_deals.py
python tools/build_catalog.py
python tools/validate.py
tools/ci.sh                                         # validate all + gate the deals changed vs origin/main
git add deals/consumer catalog.csv && git commit -m "Consumer ABS: <n> deals"
```

Each deal prints one JSON status line and is appended to `tools/abs/.cache/status.jsonl`
(git-ignored, with the downloaded filings):

- `filed`: the folder is written under `deals/consumer/<subsector>/<shelf>/<vintage>/<deal>/`, the
  gate wrote its tie-out and the validator passed it. The manifest's source records the EDGAR URL
  and the sha256 of the bytes downloaded.
- `refused`: the parser could not read a fact the model needs, the deal has a feature its parser
  does not read yet (e.g. an Ally deal with a YSOC discount rate), or a structure the builder does
  not run (named in `reason`; `unread` says why a pattern failed). Nothing is written. Fix the
  parser for that template; never type a fact in. Each fact is read on its own, so one unread fact
  never hides the others.
- `gate-or-validator-failed` / `error`: read the reason and the trace.

A deal that is filed with breaks is still filed: the library publishes breaks with the reason.

## How each family is modelled

**FFELP (SLM, Navient).** Exhibit I prints the weighted average lives, expected maturities and each
class's percentages of original principal at 0% to 8% (or 12%) CPR, run on 700 to 1,700 rep lines
it does not print. The pool here is a set of level-pay lines (non-negative least squares over
terms of 3 to 360 months) fitted so the engine's own 0% CPR run reproduces the printed 0% note
run-off and the expected maturity at every printed speed (each is the 10% optional redemption; the
pool at a constant CPR is the 0% pool times the survival, so each one pins the 0% pool in its tail,
where the notes say least about it). `calibrate.py` iterates the fit against the engine and keeps
the iteration whose calls land on the printed expected maturities and whose notes come closest to
the printed 0% run-off. So the 0% column ties largely by construction and every other CPR column's
weighted average lives are the test. Structure: notes sequential, interest A pro
rata then B, the Exhibit I assumed note rates, servicing at $x per borrower capped at 1/12 of y%,
the administration fee, the reserve at its first percentage, and the Specified
Overcollateralization Amount as an OC target on the pool (a fixed-dollar Specified OC, as on the
2010-2011 trusts, is the engine's `sum_of` target: F less the reserve's share of the pool, since the
Adjusted Pool Balance includes the reserve). The fit may also use lines that are interest-only for
3 to 24 months before they amortize (the engine's `ioTerm`): Stafford pools carry loans in school,
grace, deferment and forbearance that pay no principal until their status ends. A capitalized interest
account (the 2010-2012 SLM trusts) is cash in the Adjusted Pool Balance released into Available
Funds on the dates Exhibit I gives: it is run as one line per release (`CapInt-<month>`) at the
assumed reinvestment rate, interest-only until it pays in full in the collection month before its
distribution date, at 0% CPR and with no servicing fee (the fee formula takes the account's balance,
a scheduled variable, off the pool), and the clean-up threshold is restated on the pool with its
cash (the account is empty long before the call). The pool earns its special allowance
index (one-month LIBOR, or the three-month commercial paper rate on trusts that predate the switch)
plus margin (floor income is rebated), carried as the borrower rate less a fee so it still
amortizes at the borrower rate. Servicing tiered by status (in-school, grace, all other) runs every borrower at the all-other rate;
a cap split between consolidation and other loans is weighted by their shares at the cutoff; both
are said in the fee's description. Not modelled, and said so: the reserve's step-down date and
dollar floor, the Specified OC dollar floor on the Adjusted Pool Balance, the Adjusted Pool
Balance dropping the reserve once the pool is 40% of the Initial Pool Balance or less (the engine
holds one OC target), floor income, the class B interest subordination test. Refused: tables printed at a PPC (one CPR for consolidation loans and
another for the rest; the engine runs one prepayment assumption for the pool).

**Auto (Exeter).** The prospectus prints the hypothetical pools its tables were run on, so the pool
is exactly those lines; every ABS speed is a test. Each line's original balance is back-solved so
the engine's level payment amortizes its cutoff balance over its remaining term, as the
prospectus assumes. Structure: sequential notes at the assumed rates and day counts, the servicing
fee (with its first-period fraction), other trust fees, the reserve at its percentage of the
cutoff pool, the overcollateralization target with its floor and the clean-up call. ABS is counted
from each pool's origination (the prospectuses define it on the original number of receivables):
in month n of its life a pool prepays ABS / (1 - ABS x (n - 1)) of its balance, all of it once that
reaches 1, run as per-asset SMM vectors. Pro rata classes (A-2a/A-2b principal, class A interest),
an OC target on the cutoff pool (on the Adjusted Pool Balance when there is a YSOC), the OC
target as the larger of or the sum of its share and its floor (Santander Drive), a YSOC schedule,
lines whose first payment comes later (interest only until then, as stated payments), and a first distribution that carries more than
one collection month (the engine's Fold) are all supported.
Refused: a class paid outside the overcollateralization (a Class N paid from funds left after the
target): the engine measures the target against every note.

## Results (2026-12-20, engine 2026.12.20-160bfc0, all 47 deals in `deals.csv`)

41 filed, 6 refused. All 41 filed deals tie every cell (1,550 WAL cells; the largest difference is
0.144 years, SLMA-2012-6 class A-1). Every deal with a fixture reads the fixture's facts exactly.

| deal | tie-out |
|---|---|
| ALLYA-2026-1, CARMS-2024-A | 56/56 each |
| DRIVE-2024-2 | 60/60 |
| EART-2021-3, 2023-1, 2023-2, 2024-1, 2024-3, 2025-2, 2025-3, 2025-5 | 72/72 each |
| HART-2026-B, -C; SDART-2025-1, -4 | 84/84 each |
| NAVSL-2014-2, -3, -4, -5, -6, -7 | 10/10 each |
| NAVSL-2014-8 | 28/28 |
| NAVSL-2015-2 | 16/16 |
| SLMA-2010-1, -2, 2011-3, 2012-2 | 10/10 each |
| SLMA-2011-1, -2 | 15/15 each |
| SLMA-2012-1, -5 | 20/20 each |
| SLMA-2012-6, -7, 2013-1, -3, -5, -6, 2014-1, -2 | 28/28 each |
| SLMA-2013-2, -4 | 14/14 each |

Refused: NAVSL-2014-1, NAVSL-2015-1 and NAVSL-2015-3 (tables printed at PPC); SLMA-2012-3 (states
the special allowance spread to the 91-day T-bill only, not to one-month LIBOR, on which 96% of the
pool pays); EART-2026-1 and EART-2026-2 (Class N, paid outside the overcollateralization).

The EART-2023-1 fixture had the clean-up call at 10%; the document says 5% (and the notes are paid
before either, so no WAL moves). It now also holds class D's printed WALs. The SDART-2025-1 and
ALLYA-2026-1 cells that were unreadable in the indexed copy read from the EDGAR filing.

## Credit card master trusts

A card trust's prospectus prints no weighted average life or yield table: its notes are soft
bullets on a revolving pool. A card deal is held to the trust's monthly trustee reports (10-D)
instead, through the engine's revolving route (`route: revolving`, `tieout/trustee.csv`;
[docs/gate.md](../../docs/gate.md#revolving-trusts-credit-card-master-trusts)). Everything is in
`tools/abs/cards/`, deterministic end to end: the readers are regular expressions over the filings'
HTML, the program is the documents' stated terms plus the owner decisions Graam recorded for the
trust, and no model is called anywhere.

**Trust: WF Card Issuance Trust (WFCIT, CIK 1833494), shelf `wfcit`.** It is the one card trust whose
whole program is fixed in code in Graam's backend: its finance and principal waterfalls, its early
redemption test, its recovery treatment and pool measure are stated terms (`STATED_TERMS_BY_CIK`),
and its freeze and action lag are owner decisions, so nothing in its program comes from a model's
read of a prospectus. BA Credit Card Trust and Capital One's COMET were the first choices, but
their finance steps and triggers exist in Graam only as a model-labelled read of their 424Bs: porting
either needs those steps written out from the 424B text first.

| file | what it is (ported from Graam harmony, unchanged in what it reads or sends) |
|---|---|
| `html_pages.py` | an EDGAR HTML filing as pages of raw text and data tables (`ingest.html_layer`) |
| `statement.py` | the statement and class records and the readers' shared helpers (`remittance`, `card_common`) |
| `delinked_notes.py` | the de-linked trusts' tranche tables (`card_delinked`) |
| `wfcit_10d.py` | the WFCardSeries Monthly Noteholders' Statement, 10-D EX-99.1 (`card_wells`) |
| `wfcit_424b.py` | a Class A tranche's 424(b): cover, summary terms, the worked example of required subordinated amounts, the principal list (`revolving_series`, `delinked_program`) |
| `wfcit_program.py` | the program: stated terms, each cited, and the owner decisions as named constants (`programs`, `delinked_replay.WFCIT`) |
| `wfcit_replay.py` | a statement → one `POST /api/revolving` request and the printed figures it is held to (`delinked_replay`) |
| `cards_build.py` | a tranche's run.json and manifest |
| `build_cards.py` | the driver: EDGAR, download, read, build, gate, validate |
| `test_cards.py`, `fixtures/synthetic.py` | the offline test on synthetic filings |

One deal per public tranche: each Class A tranche has its own 424(b) (`WFCIT-2024-A1` is Class
A(2024-1)); no Class B, C or D note has one, so they ride in every request but are no deal. A deal
holds the last 24 statements that print its tranche, **one request a month**: the month opens on the
printed state the statement before leaves (each tranche's outstanding amount and funding balance,
its prior numerator), the three statements before it seed the 3-month early redemption test, and
every pool figure (receivables, collections, finance with recoveries, defaults, the trust's
interchange, which the series takes whole) goes in as printed. What comes out is compared with the
same statement. Graam's own replay chains the window month to month on the engine's close; a
library file is a set of independent requests, so each month here is Graam's replay of a one-month
window, and the request is byte for byte what Graam's replay posts for that window (checked on 8
real months).

Held to, each month: the note series' numerator (the Weighted Average Available Funds Allocation
Amount), its share of finance, principal and defaults, and its servicing fee; for the deal's
tranche, its opening and closing Nominal Liquidation Amount, outstanding amount, principal paid,
deposit and funding balance, interest, and its required subordinated amounts of the classes below.

Not modelled, or not compared, and why:

- the floating and principal investor percentages: the engine reports the numerator they are taken
  on, which is compared, but not the percentage itself;
- usage of a class's subordinated amount is compared only where the statement prints a non-zero
  amount: the engine reports a class it used and leaves out one it did not;
- a statement-only tranche's first interest (its closing date is worked back from it);
- accumulation: deposits are inputs, in the months and amounts the statements print (the servicer
  may postpone accumulation, and that election is printed nowhere), so a deposit, funding balance or
  paydown cell tests only a shortfall;
- a month whose share moves within it (a tranche issued, accounts added): the statement takes each
  day's collections at that day's share, and the engine runs one share a month. Those months break,
  and the builder gives the break its reason only where the statement proves the move;
- the series' share is applied by the servicer to 6 decimal places of a percent, so a share of a
  multi-billion-dollar trust total can sit a dollar or two off the gate's $0.05 band; such a break
  is given that reason only where it is within half a unit of that place on the month's trust total;
- floating-rate tranches (none outstanding): refused, as the request carries no index history;
- the Class C and D reserve accounts (no verb; none has held anything), investment earnings on the
  funding accounts (not printed).

### Run it (on a machine that can reach www.sec.gov)

```bash
cd <deal-model-library checkout>
pip install pyyaml openpyxl
docker run -d --name dml-engine -e PORT=5200 -e DOTNET_PROCESSOR_COUNT=4 -e BIND_ADDRESS=0.0.0.0 \
  -e GRAAMFLOWS_ALLOW_UNAUTHENTICATED=true -p 127.0.0.1:5200:5200 \
  rusted26/graam-flows:<engine.version in gate.yaml>     # as tools/ci.sh starts it
export GATE_ENGINE=http://127.0.0.1:5200
export SEC_USER_AGENT="<company> <contact email>"       # SEC's fair-access policy requires one

python tools/abs/cards/test_cards.py --engine $GATE_ENGINE   # the offline test first: must print ok
python tools/abs/cards/build_cards.py                         # every WFCIT Class A tranche
```

It prints one JSON line for the trust (statements on file, how many read clean), one for each 10-D
or 424(b) that did not read clean, and one for each deal, all appended to
`tools/abs/.cache/cards/status.jsonl` with the downloaded filings (git-ignored):

- `filed`: the folder is written under `deals/consumer/credit-card/wfcit/<vintage>/<deal>/`, gated
  and validated. `tieout` is ties/cells; `breaks_unexplained` lists each class and figure that
  breaks with no reason the builder could prove. `refused_months` names each month left out.
- a 10-D line with `status` `check_failed` or `unreadable`: the statement's layout differs from the
  one the reader knows (its `failures` say where). A month whose statement, or one of the three
  before it, did not read clean is left out of every deal.
- a 424(b) line with `status` `refused`: a term did not read, or its principal list does not read as
  the program's.

When the real filings do not read, adapt the reader, never the figures:

```bash
python tools/abs/cards/build_cards.py --dump-text <accession>   # the pages and tables as the reader sees them
```

Change the label patterns in `wfcit_10d.py` (or `wfcit_424b.py`) to the layout the filing prints,
keep `python tools/abs/cards/test_cards.py --engine $GATE_ENGINE` passing, and run the build again.
Never type a figure in, and never widen a tolerance in the builder: a break the builder cannot
explain stays in the tie-out, unexplained. Then:

```bash
python tools/build_catalog.py
tools/ci.sh                                   # validate everything, gate the deals changed
git add deals/consumer/credit-card catalog.csv && git commit -m "Credit cards: WFCIT tranches"
```

### Other card trusts

Each needs its own statement reader (Graam has one per trust: `card_bacct`, `card_comet`,
`card_chase`, `card_citi`, `card_amex`, ...) and a program whose every term is stated in code. For
BA Credit Card Trust and Capital One, Graam's finance steps and triggers are a model-labelled read
of the 424B: write them out from the prospectus, cited, as `wfcit_program.py` does, before porting.
A series-stack trust (Amex, Barclays, First National, World Financial Network) runs a window of
fixed-rate series as one request, chained inside the engine (Graam's `revolving_replay.run_body`),
which fits a library scenario as it is until a series joins or a floater needs its printed rate.

## Not here yet

- **Other auto shelves** (Ford, Toyota, Honda, GM Financial, World Omni, Nissan, ...):
  the builder is shelf-agnostic; each needs its own reading of the same pieces (pools, ABS
  tables, OC/YSOC, fees) added to `auto_parse.py`. Captive shelves print a yield supplement OC
  schedule, which the engine takes as `ocTarget.ysoc`.
- **Other credit card trusts** (BA Credit Card Trust, Capital One, Chase, Citi, Amex, ...): see
  [Credit card master trusts](#credit-card-master-trusts) for why WFCIT came first and what each
  other trust needs.
