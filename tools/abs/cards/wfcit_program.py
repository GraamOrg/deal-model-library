"""WF Card Issuance Trust (WFCIT): the program the engine runs its WFCardSeries notes on, as
``POST /api/revolving`` takes it. Every term here is either stated by the trust's documents
(each cited) or an owner decision Graam's harmony recorded for this trust; nothing is read by a
model, and nothing is defaulted.

Ported from Graam harmony's ``graam.edgar.programs`` (``WFCIT_FINANCE_STEPS``,
``WFCIT_PRINCIPAL_STEPS``, ``WFCIT_TRIGGER``, ``STATED_TERMS_BY_CIK``, ``PRINCIPAL_FREEZE_BY_CIK``,
``ACTION_LAG_BY_CIK``) and ``graam.edgar.delinked_replay`` (the ``WFCIT`` note trust).
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Optional, Sequence

#: The trust's CIK, its 10-Ds and its 424Bs file under it (SEC's form is unpadded: 1833494).
CIK = "0001833494"
TRUST_NAME = "WF Card Issuance Trust"
#: The note series, as the engine groups its tranches and the statements name it.
NOTE_SERIES = "WFCardSeries"
#: The trust's classes, senior first: A to D (each Class A 424B's list names four).
CLASS_ORDER = ("A", "B", "C", "D")

# ---- the owner's decisions (no filing states them) ------------------------------------------------

#: OWNER DECISION (harmony #6122, decision 13; ``programs.PRINCIPAL_FREEZE_BY_CIK``): an accumulating
#: tranche's principal share is frozen on its numerator, not its percentage. No WFCIT tranche had
#: accumulated when it was decided, so no statement separated the two readings; it rests on the
#: 424B's frozen numerator, as Capital One's did.
PRINCIPAL_FREEZE = "FROZEN_NUMERATOR"
#: OWNER DECISION (harmony #6122, decision 13; ``programs.ACTION_LAG_BY_CIK``): months between the
#: early redemption test tripping and its action, 0. No month has tested it; the trust's tightest
#: 3-month excess available funds percentage was 17.63% (2026-08) when it was decided.
ACTION_LAG = 0
#: OWNER DECISION (harmony #6122, replay option; ``delinked_replay.Options`` as its WFCIT tests run
#: it): a tranche deposits to its principal funding sub-account in the months, and by the amounts,
#: its statements print. The servicer may postpone accumulation (424B) and that election is printed
#: nowhere, so the deposits are inputs and a deposit, funding balance or paydown cell tests only a
#: shortfall. (Decision 14's one deposit in the expected month is the forecast's default, not the
#: replay's.)
ACCUMULATION = "printed"

# ---- what the documents state ---------------------------------------------------------------------

#: "Application of WFCardSeries Available Funds" (each Class A 424B, e.g. Class A(2026-1)): "first, to
#: make the targeted deposits to the interest funding account" (Classes A to D in turn when short);
#: "second, to pay the WFCardSeries's share of the issuing entity's servicing fee" (2% a year, printed
#: as the servicer interchange, 0.75%, and the net servicing fee, 1.25%); "third ... an amount equal to
#: the amount of Investor Default Amounts"; "fourth ... the Nominal Liquidation Amount Deficits";
#: "fifth, to make the targeted deposit to the accumulation reserve account". The sixth and seventh
#: fund the Class C and Class D reserve accounts, which no verb holds and which have held nothing to
#: date. "Ninth, to be treated as shared excess available funds" (the trust's only series), "tenth,
#: to, or at the direction of, the issuing entity".
FINANCE_STEPS = (
    {"verb": "PAY_INTEREST", "class": "A"},
    {"verb": "PAY_INTEREST", "class": "B"},
    {"verb": "PAY_INTEREST", "class": "C"},
    {"verb": "PAY_INTEREST", "class": "D"},
    {"verb": "PAY_FEE", "fee": "servicing"},
    {"verb": "COVER_DEFAULTS", "class": "A"},
    {"verb": "COVER_DEFAULTS", "class": "B"},
    {"verb": "COVER_DEFAULTS", "class": "C"},
    {"verb": "COVER_DEFAULTS", "class": "D"},
    {"verb": "REIMBURSE_CHARGEOFF", "class": "A"},
    {"verb": "REIMBURSE_CHARGEOFF", "class": "B"},
    {"verb": "REIMBURSE_CHARGEOFF", "class": "C"},
    {"verb": "REIMBURSE_CHARGEOFF", "class": "D"},
    {"verb": "FUND_RESERVE"},
    {"verb": "SHARE_EXCESS"},
    {"verb": "RELEASE_TRANSFEROR"},
)


def bearers(letter: str, order: Sequence[str] = CLASS_ORDER) -> List[str]:
    """The classes a class's shortfall is reallocated from, junior-most first."""
    return list(reversed(order[order.index(letter) + 1 :]))


#: "Application of WFCardSeries Available Principal Amounts" (every cached Class A 424B reads the
#: same): principal reallocated to Class A's, then Class B's, then Class C's interest, then to their
#: servicing fee, each from the classes below it, junior-most first; the targeted deposits; shared;
#: then to the issuing entity. ``wfcit_424b.principal_steps`` reads the list from each 424B, and the
#: build refuses a 424B whose list differs.
PRINCIPAL_STEPS = tuple(
    [
        {"verb": "REALLOCATE_PRINCIPAL", "class": senior, "from": bearers(senior), "covers": covers}
        for covers in ("INTEREST", "FEE")
        for senior in ("A", "B", "C")
    ]
    + [{"verb": "DEPOSIT_PFA"}, {"verb": "SHARE_PRINCIPAL"}, {"verb": "RELEASE_TRANSFEROR"}]
)
#: The early redemption test as every statement prints it (IX, "Is the amount of Excess Available
#: Funds averaged over the three preceding Monthly Periods less than the Required Excess Available
#: Funds?"), the required amount zero: a 3-month average below zero.
TRIGGER = {
    "name": "EXCESS_SPREAD_BELOW_ZERO",
    "metric": "EXCESS_SPREAD",
    "window": 3,
    "comparison": "BELOW",
    "level": 0.0,
    "action": "EARLY_AMORTIZATION",
}
#: Recoveries "are treated as collections of finance charge receivables" (424B).
RECOVERY_BUCKET = "FINANCE"
#: The series' share is its Weighted Average Available Funds Allocation Amount over the principal
#: receivables at the start of the month (to the share's 6th place in every month it holds one share
#: all month).
POOL_MEASURE = "PERIOD_START"
#: WFCIT's 424Bs set no finance aside for funded principal.
SEGREGATED_FINANCE = False

# ---- how its statements print (harmony ``delinked_replay.WFCIT``) --------------------------------

#: The month's gross charge-offs, and the pool the floating share is measured on.
GROSS_LOSSES = "defaulted_amount"
ALLOCATION_BASE = ("beginning_principal_receivables",)
#: The series takes 100% of the trust's interchange (section VI's footnote (8); printed equal 29 of 29
#: months): it goes in each month as finance the series alone receives.
SERIES_ONLY_FINANCE = "series_interchange"
#: The note series' figures the statements print, by the replay's name: (metric, printed key).
NOTE_FIGURES = (
    ("numerator", "weighted_allocation_amount"),
    ("floating_pct", "floating_allocation_pct"),
    ("principal_pct", "principal_allocation_pct"),
    ("series_finance", "series_finance"),
    ("series_principal", "series_principal"),
    ("series_default", "series_default"),
    ("series_fee", "series_servicing_fee"),
)
#: The pool figures a month cannot run without.
POOL_KEYS = (
    "beginning_principal_receivables",
    "ending_principal_receivables",
    "principal_collections",
    "finance_collections",
    GROSS_LOSSES,
    ALLOCATION_BASE[0],
    SERIES_ONLY_FINANCE,
    "weighted_allocation_amount",
)


def engine_program(required_transferor_pct: Optional[float]) -> Dict[str, Any]:
    """The program as ``POST /api/revolving`` takes it, key for key as harmony's de-linked replay
    sends it (``programs.with_owner_decisions`` then ``delinked_program.note_program``): the
    stored program's keys, the documents' stated terms over them, the principal steps, the
    ``delinked`` block, and the owner's freeze and lag."""
    program: Dict[str, Any] = {
        "name": TRUST_NAME,
        "recoveryBucket": RECOVERY_BUCKET,
        "poolMeasure": POOL_MEASURE,
        "actionLag": ACTION_LAG,
        "principalFreeze": PRINCIPAL_FREEZE,
        "groupSteps": [],
        "financeSteps": [dict(s) for s in FINANCE_STEPS],
        "principalSteps": [copy.deepcopy(s) for s in PRINCIPAL_STEPS],
        "triggers": [dict(TRIGGER)],
    }
    if required_transferor_pct is not None:
        program["requiredTransferorPct"] = required_transferor_pct
    program["delinked"] = {"classOrder": list(CLASS_ORDER), "segregatedFinance": SEGREGATED_FINANCE}
    return program
