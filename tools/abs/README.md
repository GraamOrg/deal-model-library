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
- `refused`: the parser could not read a fact the model needs (named in `reason`), or the deal
  has a feature its parser does not read yet (e.g. an Ally deal with a YSOC discount rate). Nothing
  is written. Fix the parser for that template; never type a fact in.
- `gate-or-validator-failed` / `error`: read the reason and the trace.

A deal that is filed with breaks is still filed: the library publishes breaks with the reason.

## How each family is modelled

**FFELP (SLM, Navient).** Exhibit I prints the weighted average lives, expected maturities and each
class's percentages of original principal at 0% to 8% (or 12%) CPR, run on 700 to 1,700 rep lines
it does not print. The pool here is a set of level-pay lines (non-negative least squares over
terms of 3 to 360 months) fitted so the engine's own 0% CPR run reproduces the printed 0% note
run-off and the 0% expected maturity (the 10% optional redemption). `calibrate.py` iterates the
fit against the engine until the note path converges. So the 0% column ties largely by
construction and every other CPR column is the test. Structure: notes sequential, interest A pro
rata then B, the Exhibit I assumed note rates, servicing at $x per borrower capped at 1/12 of y%,
the administration fee, the reserve at its first percentage, and the Specified
Overcollateralization Amount as an OC target on the pool. The pool earns its special allowance
index plus margin (floor income is rebated), carried as the borrower rate less a fee so it still
amortizes at the borrower rate. Not modelled, and said so: the reserve's step-down date and dollar
floor, the Specified OC dollar floor on the Adjusted Pool Balance, floor income, the class B
interest subordination test.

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

## Results so far (on the pinned engine, from hand-checked facts in `fixtures/`)

- NAVSL-2014-7: 10/10 WAL cells tie (class A -0.04 at 0% to -0.13 at 8% CPR; class B within 0.09).
- EART-2023-1: 60/60 WAL cells tie (to call and to maturity, |diff| at most 0.03).
- CARMS-2024-A: 56/56 WAL cells tie (|diff| at most 0.006).
- HART-2026-B: 84/84 WAL cells tie (|diff| at most 0.057).
- SDART-2025-1: 77/77 WAL cells tie (|diff| at most 0.03); the 3.00% ABS to-maturity cells were
  unreadable in the indexed copy.
- ALLYA-2026-1: 52/52 WAL cells tie (|diff| at most 0.006); the 1.80% ABS to-maturity cells were
  unreadable in the indexed copy and are left out of the fixture.

The parsers were written to these templates but could not be run against the EDGAR HTML from the
environment they were written in (no route to sec.gov), so expect to adjust a regular expression
or two on the first real run; `fixtures/` shows the values each should read.

## Not here yet

- **Other auto shelves** (Ford, Toyota, Honda, GM Financial, World Omni, Nissan, ...):
  the builder is shelf-agnostic; each needs its own reading of the same pieces (pools, ABS
  tables, OC/YSOC, fees) added to `auto_parse.py`. Captive shelves print a yield supplement OC
  schedule, which the engine takes as `ocTarget.ysoc`.
- **Credit cards** print no WAL or yield tables (soft bullets). They need the engine's revolving
  endpoint in the gate and a tie-out to the monthly 10-D reports (`tieout/trustee.csv`, planned);
  that is a change to the gate for the whole library.
