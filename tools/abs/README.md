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
| Auto loans | Ford Credit, Toyota, Honda, GM Financial, World Omni, Nissan (not run yet) | 42 | `auto_parse_prime.py` | `auto.py` |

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

## Results (2026-12-20, engine 2026.12.20-160bfc0, the 47 deals then in `deals.csv`)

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

## Captive prime shelves (Ford, Toyota, Honda, GM Financial, World Omni, Nissan)

`deals.csv` lists 42 public (424(b)) retail loan trusts of 2024 to 2026 with no URL; the resolver
finds each by EDGAR full-text search on its exact trust name (Toyota, Honda and Nissan put the
series inside the name: "Toyota Auto Receivables 2025-A Owner Trust"). Family = shelf key:

| family | trust | ticker | rows |
|---|---|---|---|
| `ford` | Ford Credit Auto Owner Trust 2024-A to 2025-C | FCAOT | 7 |
| `toyota` | Toyota Auto Receivables 2024-A to 2026-A Owner Trust | TAOT | 9 |
| `honda` | Honda Auto Receivables 2024-1 to 2025-4 Owner Trust | HAROT | 8 |
| `gmcar` | GM Financial Consumer Automobile Receivables Trust 2024-1 to 2025-4 | GMCAR | 8 |
| `woart` | World Omni Auto Receivables Trust 2024-A to 2025-C | WOART | 6 |
| `narot` | Nissan Auto Receivables 2024-A to 2025-B Owner Trust | NAROT | 4 |

All six are read by one parser, `auto_parse_prime.py`, generalised from the Ally and Hyundai
parsers (captive prime templates: hypothetical pools, assumed note rates, a YSOC schedule, OC
targets on the initial or adjusted pool, clean-up calls). **It was written without any of these
shelves' documents** (this repo's last builder had no sec.gov access): it reads each fact with a
list of known phrasings (Ally's, Hyundai's and the common variants of each), and reproduces the
ALLYA-2026-1 and HART-2026-B fixtures exactly from documents in those two templates. Expect most
of these deals to be refused on the first run, each with a precise reason; the run below adapts
the parser to the real wording.

What it reads, and the forms it accepts:

- the trust (the one of the six named most often; `build_deals.py` refuses it if it is not the
  row's `deal_name`), cutoff, closing, first payment date and payment day;
- classes: a vertical class table ("Class | Initial Principal Amount | Interest Rate"), a
  horizontal one ("Class X Notes" headers over a "Principal Balance" row), "Class X Notes with/in
  an initial principal balance of $" sentences, and assumed class sizes that differ from the cover;
  the assumed note rates ("Class X Notes at/of y%", or the cover's rates when the assumptions say
  so), day counts ("actual number of days" / "360-day year consisting of twelve 30-day months"),
  Class A interest pro rata, A-2a/A-2b principal pro rata (only with a sentence that says so);
- servicing fee (and its first-period day count), other fees (zero only when the assumptions say
  so or name no other fee), reserve, OC target: a share of the initial pool / initial adjusted
  pool (`oc_base` "initial", `oc_cutoff_base` "pool" or "adjusted"), or the greater of a share of
  the current pool and a floor on the initial pool (`oc_floor_amt` computed from the pools and the
  YSOC), the clean-up call, the ABS definition;
- the YSOC schedule: tables headed "<Payment/Distribution Date | Month> ... Yield Supplement
  Overcollateralization Amount" (or YSOC), rows by month, date or payment number, in one or
  several column pairs, with a closing-date row or a sentence giving the YSOC at the cutoff;
- hypothetical pools: columns found by their headings (balance, APR, remaining term, original
  term and/or age, optional next payment month), the first payment month per pool or from one
  sentence; the pools must add to the table's Total row (or the stated cutoff pool balance);
- decrement tables: one class a table or two side by side, the class named in the caption or in
  the table, "Weighted Average Life ... to Call / to Maturity" rows; a table for Class A-2 is
  each of A-2a and A-2b.

It refuses (in `_refuse`, every reason at once) when a fact the builder needs is not read (naming
the phrasings tried), when the pools do not add to their total, the class balances do not add to
the printed notes total (or no total is printed), a class has no assumed rate or day count, a WAL
table's class has no balance, the tables print different speeds, a WAL row is short or says
neither call nor maturity, an OC target has a form it does not read (step-downs, "plus"), a
target is on the adjusted pool but no YSOC schedule was read, the YSOC schedule skips a month,
or the deal has a yield supplement account (cash). `parse()` never raises.

### Run it (a session on a machine that can reach www.sec.gov)

```bash
cd <deal-model-library checkout> && git checkout claude/auto-captive-shelves   # or main, once merged
pip install pyyaml openpyxl numpy scipy beautifulsoup4 lxml
# the engine release pinned in gate.yaml (engine.version), started as tools/ci.sh starts it
docker run -d --rm --name dml-engine --cpus 4 -e PORT=5200 -e DOTNET_PROCESSOR_COUNT=4 \
  -e BIND_ADDRESS=0.0.0.0 -e GRAAMFLOWS_ALLOW_UNAUTHENTICATED=true \
  -p 127.0.0.1:5200:5200 \
  rusted26/graam-flows:$(python3 -c "import yaml; print(yaml.safe_load(open('gate.yaml'))['engine']['version'])")
until curl -sf http://127.0.0.1:5200/health; do sleep 2; done
export GATE_ENGINE=http://127.0.0.1:5200
export SEC_USER_AGENT="<company> <contact email>"   # SEC's fair-access policy requires one
cd tools/abs
```

1. **Read every document, build nothing.** One shelf at a time (or all six at once):

   ```bash
   python build_deals.py --family ford --parse-only --dump-text /tmp/prime-dump
   ```

   Each deal prints one status line: `parsed` (every fact read, every check passed) or `refused`
   with its reasons. `/tmp/prime-dump/<DEAL>.txt` is exactly the text the parser saw (paragraphs
   one a line; a table as rows joined by " | ", cells by " ; "), and a refused deal's
   `/tmp/prime-dump/<DEAL>.facts.json` shows what it did read (`_found` says where, `_unread`
   lists the phrasings tried). An `error` from the resolver (no or two 424(b)s for the name) is a
   wrong or 144A series name: drop the row.
2. **Adapt `auto_parse_prime.py` to the real wording.** For each refusal, find the fact in the
   .txt and add its phrasing as one more `(label, pattern)` entry in that fact's list (or a column
   heading / caption form to the table readers). Never type a fact in, never widen a pattern to
   something that could read another fact, and never loosen a consistency check to get a deal
   through: a deal whose numbers do not add up stays refused. A structure the builder does not run
   (e.g. a class paid outside the OC, a target with a step-down) stays refused, with its reason.
   After every change, check the two templates it came from still read exactly, on their real
   documents (in `.cache/` after the step above has run for them):

   ```bash
   python build_deals.py --family ally hyundai --parse-only   # downloads them to .cache/ if needed
   ls .cache/   # a download is named after its EDGAR path: <cik>_<accession>_<file>
   python auto_parse_prime.py .cache/<Ally 2026-1 file> --fixture fixtures/ALLYA-2026-1.facts.json
   python auto_parse_prime.py .cache/<Hyundai 2026-B file> --fixture fixtures/HART-2026-B.facts.json
   ```

   then rerun step 1 for the shelf until every deal is `parsed` or refused for a reason that is
   real.
3. **One fixture a shelf.** Pick one deal of each shelf, check each fact of its parse against the
   document by eye (dates, every class's balance, rate and day count, fees, reserve, OC target and
   base, clean-up, the YSOC's first and last rows, the pool count and total, every WAL cell), and
   save the checked facts (without `_found`/`_unread`/`_notes`) as `fixtures/<DEAL>.facts.json`.
   Then check it ties on the engine:

   ```bash
   python auto.py fixtures/<DEAL>.facts.json /tmp/<DEAL>.json && python score.py /tmp/<DEAL>.json --compact | tail -1
   ```

   A cell that does not tie is a modelling question (YSOC on the pool or the adjusted pool, ABS
   from origination, first-period servicing days, a pool's first payment month): fix the reading
   or `auto.py`, never the fixture, and rerun the existing fixtures (ALLYA-2026-1, HART-2026-B,
   CARMS-2024-A, EART-2023-1, SDART-2025-1) to see nothing else moved.
4. **Build and file.**

   ```bash
   python build_deals.py --family ford toyota honda gmcar woart narot --dump-text /tmp/prime-dump
   cd ../.. && python tools/build_catalog.py && python tools/validate.py && tools/ci.sh
   git add deals/consumer catalog.csv tools/abs && git commit
   ```

   Update this README's table and Results with what was filed and refused (and why).

## Not here yet

- **Other auto shelves** (subprime and non-captive prime beyond those above): the builder is
  shelf-agnostic; each needs its own reading of the same pieces (pools, ABS tables, OC/YSOC, fees).
- **Credit cards** print no WAL or yield tables (soft bullets). They need the engine's revolving
  endpoint in the gate and a tie-out to the monthly 10-D reports (`tieout/trustee.csv`, planned);
  that is a change to the gate for the whole library.
