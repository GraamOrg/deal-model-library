#!/usr/bin/env python3
"""The gate: build each deal's tie-out by running its model through the engine.

A deal's author supplies the model as a graam-flows run file (run.json): the engine requests for
every scenario its documents print tables for, with the printed numbers beside each scenario.
The gate runs every scenario on the engine release named in gate.yaml, as the graam-flows CLI
replays a run file, compares each printed number with the engine's, and writes the tie-out:
tieout/issuance.csv, tieout/issuance.xlsx and the manifest's tieout block. Nobody else writes
those.

    python tools/gate.py                           # gate every deal, write the tie-outs
    python tools/gate.py deals/agency/...          # just these deals
    python tools/gate.py --check                   # rebuild and fail if anything committed differs
    python tools/gate.py --check --since origin/main   # only deals changed since a ref
    python tools/gate.py --jobs 4 ...              # gate four deals at once

The engine must be running: `docker run -p 5200:5200 <image>:<version>` from gate.yaml, or
--engine URL to point elsewhere.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import subprocess
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

import held

ROOT = Path(__file__).resolve().parent.parent
DEALS = ROOT / "deals"
POLICY = yaml.safe_load((ROOT / "gate.yaml").read_text())
TOL = POLICY["tolerances"]
BRACKET = POLICY.get("io_tail_bracket") or {}
#: An accumulated interest shortfall below this is a deferred sub-cent tail, not a shortfall.
SUB_CENT_CARRY = 0.05

CSV_COLUMNS = [
    "table", "basis", "scenario", "class", "metric", "printed", "modeled", "diff",
    "tolerance", "status", "price", "price_source", "page", "note",
]
CSV_FILE = "tieout/issuance.csv"
XLSX_FILE = "tieout/issuance.xlsx"
# A revolving trust (credit card master trust) is held to its monthly trustee reports, not to an
# offering document's tables: its tie-out is tieout/trustee.csv, scored on the trustee bands.
TRUSTEE = POLICY.get("trustee") or {}
TRUSTEE_CSV = "tieout/trustee.csv"
TRUSTEE_XLSX = "tieout/trustee.xlsx"


class EngineError(Exception):
    pass


class Engine:
    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def health(self) -> None:
        try:
            with urllib.request.urlopen(f"{self.url}/health", timeout=10) as r:
                if r.status != 200:
                    raise EngineError(f"engine at {self.url} answered {r.status}")
        except OSError as e:
            raise EngineError(f"no engine at {self.url}: {e}") from e

    def post(self, route: str, body: dict) -> dict:
        data = json.dumps(body).encode()
        req = urllib.request.Request(f"{self.url}/api/{route}", data=data,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise EngineError(f"{route} {e.code}: {e.read()[:300].decode(errors='replace')}") from e


def fmt(x: Any, places: int | None = None) -> str:
    if x is None:
        return ""
    if places is None:
        return f"{float(x):.10g}"
    return f"{round(float(x), places):.{places}f}"


def pricing_cashflows(cfs: list[dict]) -> list[dict]:
    """A class's waterfall cashflows in the shape the engine's pricing call takes."""
    return [
        {
            "date": cf.get("cashflowDate", ""),
            "interest": cf.get("interest", 0),
            "principal": cf.get("scheduledPrincipal", 0) + cf.get("unscheduledPrincipal", 0),
            "balance": cf.get("balance", 0),
            "indexValue": cf.get("indexValue"),
            "prepaymentPenalty": cf.get("prepaymentPenalty") or 0.0,
        }
        for cf in cfs
    ]


def balance_at_settle(cfs: list[dict], settle: str) -> float:
    for cf in cfs:
        if str(cf.get("cashflowDate", ""))[:10] >= settle:
            return float(cf.get("beginBalance") or 0)
    return float(cfs[0].get("beginBalance") or 0) if cfs else 0.0


#: Pricing terms the library adds; everything else in a class's terms is the engine's Pricing params.
LIBRARY_TERMS = ("addAccrued", "statedAccruedPct", "ioTailCheck", "rates")


def cents_owed(cfs: list[dict]) -> list[dict]:
    """``cfs`` with each period's interest as owed that period, to the cent, with no carry: the
    interest plus the change in the engine's accumulated interest shortfall, where that shortfall
    is a sub-cent tail (under SUB_CENT_CARRY before and after). The engine pays an interest-only
    class's interest under a cent later, caught up with the next period's; this is the other way
    to pay it. A real shortfall is left as the engine paid it."""
    out, prev = [], 0.0
    for cf in cfs:
        row = dict(cf)
        accum = float(cf.get("accumInterestShortfall") or 0.0)
        if max(accum, prev) < SUB_CENT_CARRY:
            row["interest"] = round(float(cf.get("interest") or 0.0) + accum - prev, 2)
        prev = accum
        out.append(row)
    return out


def cent_rounded(cfs: list[dict], step: float) -> list[dict]:
    """``cfs`` with every period's interest moved by ``step`` (half a cent up or down, gate.yaml
    io_tail_bracket.cent_rounding), never below zero: the most the supplement's payments, rounded
    to the cent, can differ from the engine's."""
    out = []
    for cf in cfs:
        row = dict(cf)
        interest = float(cf.get("interest") or 0.0)
        if interest > 0:
            row["interest"] = max(0.0, interest + step)
        out.append(row)
    return out


def in_tail_bracket(printed: float, modeled: float, other: float | None,
                    rounded: tuple = ()) -> bool:
    """gate.yaml io_tail_bracket: a deep-negative interest-only yield ties when the printed yield
    lies between the engine's yield and its yield with the sub-cent tail paid as owed, or the
    yields with every interest payment half a cent either way (``rounded``), within the yield
    tolerance."""
    if other is None or not BRACKET or printed > float(BRACKET["at_or_below_pct"]):
        return False
    ys = [modeled, other, *(y for y in rounded if y is not None)]
    return min(ys) - TOL["yield_pct"] <= printed <= max(ys) + TOL["yield_pct"]


def price_class(engine: Engine, cfs: list[dict], terms: dict, settle: str, price: float,
                input_type: str = "price") -> dict:
    if not any(str(cf.get("cashflowDate", ""))[:10] >= settle and
               (cf.get("interest", 0) or cf.get("scheduledPrincipal", 0) or cf.get("unscheduledPrincipal", 0))
               for cf in cfs):
        raise EngineError("the class pays nothing after settlement in this scenario")
    balance = balance_at_settle(cfs, settle)
    if not balance:
        raise EngineError("the class has no balance at settlement in this scenario")
    params = {k: v for k, v in terms.items() if k not in LIBRARY_TERMS}
    params.update({"inputType": input_type, "inputValue": price, "settleDate": settle, "balance": balance})
    body: dict = {"cashflows": pricing_cashflows(cfs), "params": params}
    if terms.get("rates"):
        body["rates"] = terms["rates"]
    return engine.post("Pricing", body)


BASIS_TABLE = {"walToMaturity": "wal-to-maturity", "walToCall": "wal-to-call"}


def redeemed(cfs: list[dict], date: str) -> list[dict]:
    """``cfs`` of a class redeemed on the payment date in ``date``'s month: as they are before it,
    on it the balance at its start with that month's interest (an accrual class's in cash too), and
    nothing after. "The Holders of the Callable Class will receive, on the Redemption Date, the
    remaining principal balance of their CPCs and 30 days' interest accrued during the preceding
    calendar month" (Freddie Mac 4212, p. S-3)."""
    out = []
    for cf in cfs:
        month = str(cf.get("cashflowDate") or "")[:7]
        if month > date[:7]:
            break
        row = dict(cf)
        if month == date[:7]:
            begin = float(cf.get("beginBalance") or 0.0)
            paid = sum(float(cf.get(k) or 0.0) for k in ("scheduledPrincipal", "unscheduledPrincipal"))
            accreted = float(cf.get("balance") or 0.0) - begin + paid
            row["interest"] = float(cf.get("interest") or 0.0) + accreted
            row.update(scheduledPrincipal=begin, unscheduledPrincipal=0.0, balance=0.0)
        out.append(row)
    return out


def years_30_360(a: str, b: str) -> float:
    y1, m1, d1 = (int(x) for x in a[:10].split("-"))
    y2, m2, d2 = (int(x) for x in b[:10].split("-"))
    return ((y2 - y1) * 360 + (m2 - m1) * 30 + (min(d2, 30) - min(d1, 30))) / 360.0


def net_reduction_wal(cfs: list[dict], settle: str) -> float | None:
    """The WAL a HECM REMIC supplement defines: each net reduction of the class's balance (or
    notional) from one distribution date to the next, times the 30/360 years from issuance to
    that date, summed, over the sum of the reductions. An increase (accrual, a growing notional)
    is no reduction. None when the class never reduces."""
    num = den = 0.0
    for cf in cfs:
        when = str(cf.get("cashflowDate") or "")[:10]
        prev, bal = cf.get("beginBalance"), cf.get("balance")
        if not when or prev is None or bal is None or when < settle[:10]:
            continue
        cut = max(0.0, float(prev) - float(bal))
        num += cut * years_30_360(settle, when)
        den += cut
    return num / den if den > 0.01 else None


WAL_DEFINITIONS = {"balance": None, "net-reduction": net_reduction_wal}


def accreting_classes(deal: dict) -> set[str]:
    """The classes a deal's ACCRETING_PASS_THROUGH steps pay principal, and the exchange classes made
    with one of them (GNMA 2018-135's ZY, of CZ and GZ): their balance grows with the certificates
    behind them, growth the engine's balanceWal nets off."""
    wf = (deal or {}).get("unifiedWaterfall") or {}
    steps = [*(wf.get("steps") or []), *(s for g in wf.get("groups") or [] for s in g.get("steps") or [])]
    paid = {c for s in steps if s.get("type") == "ACCRETING_PASS_THROUGH"
            for c in s.get("principalClasses") or []}
    made = {e.get("exchangeTranche") for e in (deal or {}).get("exchangeShares") or []
            if any(x.get("trancheName") in paid for x in e.get("shares") or [])}
    return paid | made


def class_wal_problems(run: dict) -> list[str]:
    """What a run file's ``classWalDefinitions`` gets wrong: a definition the gate does not know,
    or a class no ACCRETING_PASS_THROUGH step pays, itself or through a class it is exchanged for, for
    which the engine's WAL stands."""
    stated = run.get("classWalDefinitions") or {}
    deals = [((b.get("waterfall") or {}).get("deal")) for b in (run, *(run.get("scenarios") or []))]
    accreting = set().union(*(accreting_classes(d) for d in deals if d))
    return [
        *(f"run.json classWalDefinitions {c}: {d!r} is not one of {sorted(WAL_DEFINITIONS)}"
          for c, d in stated.items() if d not in WAL_DEFINITIONS),
        *(f"run.json classWalDefinitions {c}: no ACCRETING_PASS_THROUGH step pays it"
          for c in stated if c not in accreting),
    ]


def io_tail(cfs: list[dict], settle: str, yield_pct: float, compounding: str) -> str | None:
    """Why an interest-only yield is not checked: when, discounted at the printed yield, most of
    its present value is a few dollars paid decades out (gate.yaml io_tail), the printed number
    is decided by cents no model reproduces. None when the cell is checked."""
    rule = POLICY.get("io_tail") or {}
    per_year = {"Annual": 1, "SemiAnnual": 2, "Quarterly": 4, "Monthly": 12}.get(compounding, 2)
    base = 1.0 + yield_pct / 100.0 / per_year
    if not rule or base <= 0:
        return None
    total = tail = tail_cash = 0.0
    for cf in cfs:
        when = str(cf.get("cashflowDate") or "")[:10]
        if len(when) != 10 or when < settle[:10]:
            continue
        cash = sum(float(cf.get(k) or 0.0) for k in ("interest", "scheduledPrincipal", "unscheduledPrincipal"))
        if cash <= 0:
            continue
        years = years_30_360(settle, when)
        pv = cash * base ** (-per_year * years)
        total += pv
        if years > rule["after_years"]:
            tail += pv
            tail_cash += cash
    if total <= 0 or tail / total < rule["pv_share"] or tail_cash >= rule["cash_usd"]:
        return None
    return (f"not checked: {tail / total * 100:.1f}% of its present value at the printed yield comes "
            f"from ${tail_cash:,.2f} paid after year {rule['after_years']:g}")


def cash_after_first(cfs: list[dict], settle: str) -> float:
    """What the class is paid after its first payment following settlement, or the most interest it is
    owed after it if that is more (gate.yaml io_no_cash)."""
    later = [cf for cf in cfs if str(cf.get("cashflowDate") or "")[:10] >= settle[:10]][1:]
    paid = sum(float(cf.get(k) or 0.0) for cf in later
               for k in ("interest", "scheduledPrincipal", "unscheduledPrincipal"))
    return max([paid, *(float(cf.get("accumInterestShortfall") or 0.0) for cf in later)])


def not_checked_without_cash(cells: list[tuple[dict, str, float]]) -> None:
    """gate.yaml io_no_cash, over one class's yields as (row, index level, cash_after_first): a yield
    that misses where the class is paid nothing after its first payment is not checked, when each of
    its yields where it is paid ties, at least one of them at another index level."""
    limit = float((POLICY.get("io_no_cash") or {}).get("later_cash_usd") or 0.0)
    paid = [(r, level) for r, level, cash in cells if cash >= limit]
    if not limit or any(r["status"] != "tie" for r, _level in paid):
        return
    for r, level, cash in cells:
        if cash < limit and r["status"] == "break" and any(other != level for _r, other in paid):
            why = (f"not checked: the class is paid ${cash:,.2f} after its first payment, its group's "
                   "bonds at their rate cap and no deferred interest owed; every yield where it is "
                   "paid more ties")
            r.update(status="not-run", diff="", note="; ".join(x for x in (r["note"], why) if x))


def merge(shared: dict, overrides: dict | None) -> dict:
    """A scenario's request: the file's shared body with the scenario's top-level keys over it
    (the graam-flows CLI's RunFile.Merge)."""
    out = dict(shared or {})
    out.update(overrides or {})
    return out


def run_scenario(engine: Engine, run: dict, sc: dict) -> dict:
    """POST one scenario as the graam-flows CLI replays it; returns the waterfall response. The
    engine projects the collateral from the model's inputs: a model never carries projections."""
    if sc.get("collateralCashflows") is not None:
        raise EngineError("the model carries projected collateral cashflows; a model is inputs only")
    col = engine.post("CalcCollateral", merge(run.get("calcCollateral"), sc.get("calcCollateral")))
    rows = col.get("cashflows", [])
    # A group paid by subgroup: each row projected under a subgroup's own number is posted as a
    # row of its group stating the subgroup ({"2A": "2"}; the CLI's RunFileRunner.ApplySubgroups).
    subgroups = sc.get("collateralSubgroups") or run.get("collateralSubgroups") or {}
    for row in rows:
        key = next((k for k in row if k.lower() == "groupnum"), None)
        if key is not None and str(row[key]) in subgroups:
            row["subgroup"] = str(row[key])
            row[key] = subgroups[str(row[key])]
    for adj in sc.get("collateralAdjustments") or []:
        row = rows[adj["row"]]
        for field, amount in adj["add"].items():
            key = next((k for k in row if k.lower() == field.lower()), field)
            row[key] = (row.get(key) or 0.0) + amount
    body = merge(run.get("waterfall"), sc.get("waterfall"))
    body["collateralCashflows"] = rows
    return engine.post("Waterfall", body)


def split_name(sc: dict) -> tuple[str, str]:
    """(table, scenario) for the CSV off a scenario's basis and name."""
    table = BASIS_TABLE.get(sc.get("basis") or "", sc.get("basis") or "")
    name = sc.get("name") or ""
    if sc.get("basis") and name.startswith(sc["basis"] + " "):
        name = name[len(sc["basis"]) + 1:]
    return table, name


def run_deal(folder: Path, engine: Engine) -> list[dict]:
    """Every printed number of the deal beside the engine's, one dict per CSV row."""
    run = json.loads((folder / "run.json").read_text())
    if run.get("graamflowsRun") != 1:
        raise ValueError("run.json is not a graam-flows run file, version 1")
    if is_revolving(run):
        return run_revolving(run, engine)
    for body in (run, *(run.get("scenarios") or [])):
        if (body.get("waterfall") or {}).get("deal"):
            body["waterfall"]["deal"] = held.resolve(body["waterfall"]["deal"])
    pricing = run.get("pricing") or {}
    wal_field = POLICY.get("wal_field", "balanceWal")
    wal_definition = run.get("walDefinition") or "balance"
    if wal_definition not in WAL_DEFINITIONS:
        raise ValueError(f"run.json walDefinition {wal_definition!r} is not one of {sorted(WAL_DEFINITIONS)}")
    wal_of = WAL_DEFINITIONS[wal_definition]
    if class_wal_problems(run):
        raise ValueError("; ".join(class_wal_problems(run)))
    class_wal = {c: WAL_DEFINITIONS[d] for c, d in (run.get("classWalDefinitions") or {}).items()}
    rows: list[dict] = []

    def row(table, basis, scenario, cls, metric, printed, page="") -> dict:
        r = {"table": table, "basis": basis, "scenario": scenario, "class": cls, "metric": metric,
             "printed": printed, "modeled": "", "diff": "", "tolerance": "", "status": "not-run",
             "price": "", "price_source": "", "page": page, "note": ""}
        if metric == "wal":
            r["tolerance"] = fmt(TOL["wal_years"])
        elif metric == "yield":
            r["tolerance"] = fmt(TOL["yield_pct"])
        rows.append(r)
        return r

    # A class's accrued interest at settlement: the first period's interest over the elapsed part
    # of the accrual window. Prepayment speed changes neither, an index level can (a floater's
    # first coupon), so it is asked once per class and first coupon, and at a yield (always
    # solvable) rather than a price an interest-only class may never return.
    accrued: dict[tuple, float] = {}
    io_yields: dict[str, list[tuple[dict, str, float]]] = {}  # class -> its yields, for io_no_cash
    for sc in run.get("scenarios") or []:
        ewal, eyld = sc.get("expectedWal") or {}, sc.get("expectedYield") or {}
        if not ewal and not eyld:
            continue
        table, scenario = split_name(sc)
        basis = sc.get("prepaymentType") or ""
        try:
            res = run_scenario(engine, run, sc)
            error = None
        except EngineError as e:
            res, error = {}, str(e)
        cfs_by = res.get("trancheCashflows") or {}
        if sc.get("redemptionDate"):
            if ewal:
                raise ValueError(f"run.json scenario {sc.get('name')!r}: a redemptionDate scenario "
                                 "states yields only")
            cfs_by = {k: redeemed(v or [], sc["redemptionDate"]) for k, v in cfs_by.items()}
        summary = (res.get("summary") or {}).get("tranchesSummary") or {}
        settle = merge(run.get("waterfall"), sc.get("waterfall")).get("settleDate") or \
            merge(run.get("calcCollateral"), sc.get("calcCollateral")).get("settleDate")
        for cls in sorted(set(ewal) | set(eyld)):
            if cls in ewal:
                r = row(table, basis, scenario, cls, "wal", fmt(ewal[cls]))
                measure = class_wal.get(cls, wal_of)
                if measure is None:
                    wal = (summary.get(cls) or {}).get(wal_field)
                else:
                    wal = measure(cfs_by.get(cls) or [], settle) if not error else None
                if error:
                    r["note"] = error
                elif wal is None:
                    r["note"] = "the engine reported no WAL for this class"
                else:
                    modeled = round(float(wal), 3)
                    diff = round(modeled - float(ewal[cls]), 3)
                    r.update(modeled=fmt(modeled, 3), diff=fmt(diff, 3),
                             status="tie" if abs(diff) <= TOL["wal_years"] else "break")
            if cls in eyld:
                e = eyld[cls]
                printed = fmt(e["yield"]) if e.get("yield") is not None else "< " + fmt(e["yieldMax"])
                r = row(table, basis, scenario, cls, "yield", printed)
                terms = pricing.get(cls)
                if error:
                    r["note"] = error
                    continue
                if terms is None:
                    r["note"] = "run.json states no pricing terms for this class"
                    continue
                published = e.get("price")
                price = float(published) if published is not None else 100.0
                cfs = cfs_by.get(cls) or []
                try:
                    if published is not None and terms.get("statedAccruedPct") is not None:
                        # The accrued interest the document says it added to its printed price.
                        price += float(terms["statedAccruedPct"])
                    elif terms.get("addAccrued"):
                        first = next((cf for cf in cfs if str(cf.get("cashflowDate", ""))[:10] >= settle), {})
                        key = (cls, str(first.get("cashflowDate", ""))[:10], round(float(first.get("interest") or 0.0), 6))
                        if key not in accrued:
                            accrued[key] = float(price_class(
                                engine, cfs, terms, settle, 0.0, input_type="yield"
                            ).get("accruedInterest") or 0.0)
                        price += accrued[key]
                    out = price_class(engine, cfs, terms, settle, price)
                except EngineError as ex:
                    r["note"] = f"not priced: {ex}"
                    continue
                r.update(price=fmt(price, 4), price_source="published" if published is not None else "default")
                notes = []
                if published is None:
                    notes.append("the document prints no price for this yield; priced at par"
                                 + (" plus accrued interest" if terms.get("addAccrued") else ""))
                r["note"] = "; ".join(notes)
                if out.get("yield") is None:
                    r["note"] = "the engine returned no yield"
                    continue
                modeled = round(float(out["yield"]), 3)
                r["modeled"] = fmt(modeled, 3)
                why = io_tail(cfs, settle, float(e["yield"]), terms.get("compounding") or "SemiAnnual") \
                    if terms.get("ioTailCheck") and e.get("yield") is not None else None
                if why:
                    r["note"] = "; ".join(x for x in (r["note"], why) if x)
                elif e.get("yield") is not None:
                    if terms.get("ioTailCheck"):
                        level = scenario.partition(" @ ")[2]
                        io_yields.setdefault(cls, []).append((r, level, cash_after_first(cfs, settle)))
                    diff = round(modeled - float(e["yield"]), 3)
                    r.update(diff=fmt(diff, 3), status="tie" if abs(diff) <= TOL["yield_pct"] else "break")
                    if r["status"] == "break" and terms.get("isIo") and BRACKET and \
                            float(e["yield"]) <= float(BRACKET["at_or_below_pct"]):
                        try:
                            o = price_class(engine, cents_owed(cfs), terms, settle, price).get("yield")
                        except EngineError:
                            o = None
                        other = round(float(o), 3) if o is not None else None
                        rounded: tuple = ()
                        half = float(BRACKET.get("cent_rounding") or 0.0)
                        if other is not None and half and not in_tail_bracket(float(e["yield"]), modeled, other):
                            # The lower of the two ways of paying the tail with every payment half
                            # a cent down, the higher with every payment half a cent up.
                            owed = cents_owed(cfs)
                            low, high = (cfs, owed) if modeled <= other else (owed, cfs)
                            ys = []
                            for flows, step in ((low, -half), (high, half)):
                                try:
                                    y = price_class(engine, cent_rounded(flows, step), terms, settle, price).get("yield")
                                except EngineError:
                                    y = None
                                ys.append(round(float(y), 3) if y is not None else None)
                            rounded = tuple(ys)
                        if in_tail_bracket(float(e["yield"]), modeled, other):
                            r["status"] = "tie"
                            r["note"] = "; ".join(x for x in (r["note"], (
                                f"ties between the engine's two ways of paying the sub-cent tail "
                                f"interest ({fmt(modeled, 3)} carried, {fmt(other, 3)} as owed)")) if x)
                        elif in_tail_bracket(float(e["yield"]), modeled, other, rounded):
                            r["status"] = "tie"
                            r["note"] = "; ".join(x for x in (r["note"], (
                                f"ties with its payments rounded to the cent ({fmt(rounded[0], 3)} to "
                                f"{fmt(rounded[1], 3)} with every interest payment half a cent down "
                                f"or up)")) if x)
                else:
                    r["status"] = "tie" if modeled < float(e["yieldMax"]) else "break"

    for cells in io_yields.values():
        not_checked_without_cash(cells)
    for u in run.get("unscored") or []:
        scenario = f"{u.get('speed', 0):g}" + (f" @ {u['slice']}" if u.get("slice") else "")
        r = row(BASIS_TABLE.get(u.get("basis") or "", u.get("basis") or ""), "", scenario,
                u["class"], u["metric"], fmt(u.get("printed")))
        r["note"] = u.get("reason") or "not run"
    return rows


def is_revolving(run: dict) -> bool:
    return run.get("route") == "revolving"


def _revolving_value(res: dict, cell: dict) -> float | None:
    """The engine's number for one printed trustee figure: a class row (``series/class`` in
    trancheCashflows), a series row (series[...].periods) or the program row (periods), the one
    whose distribution date is the cell's date."""
    date = cell["date"]
    if cell.get("class"):
        rows = (res.get("trancheCashflows") or {}).get(f"{cell['series']}/{cell['class']}") or []
        key = "cashflowDate"
    elif cell.get("series"):
        rows = ((res.get("series") or {}).get(cell["series"]) or {}).get("periods") or []
        key = "distributionDate"
    else:
        rows = res.get("periods") or []
        key = "distributionDate"
    for r in rows:
        if str(r.get(key, ""))[:10] == date:
            v = r
            for part in cell["figure"].split("."):
                v = v.get(part) if isinstance(v, dict) else None
            return None if v is None else float(v)
    return None


def run_revolving(run: dict, engine: "Engine") -> list[dict]:
    """A revolving trust's scenarios: each is one POST /api/revolving (the file's shared body with
    the scenario's top-level keys over it) that replays the trust's printed monthly figures; every
    printed trustee figure the scenario lists is scored against the engine's on the trustee bands
    in gate.yaml (``usd`` for amounts, ``pct`` for percentages)."""
    tol = TRUSTEE.get("tolerances") or {}
    rows: list[dict] = []
    for sc in run.get("scenarios") or []:
        cells = sc.get("expected") or []
        try:
            res = engine.post("revolving", merge(run.get("revolving"), sc.get("revolving")))
            error = None
        except EngineError as e:
            res, error = {}, str(e)
        for c in cells:
            unit = c.get("unit", "usd")
            # The printed figure, as the report prints it (a string): a figure printed to fewer
            # places than the band is scored to half its last printed place.
            printed = str(c["printed"]).replace(",", "")
            shown = len(printed.split(".")[1]) if "." in printed else 0
            band = max(float(tol[unit]), 0.5 * 10.0 ** -shown)
            who = c.get("series") or "program"
            if c.get("class"):
                who += "/" + c["class"]
            r = {"table": "trustee", "basis": c.get("report", "10-D"), "scenario": c["date"],
                 "class": who, "metric": c["figure"], "printed": printed, "modeled": "",
                 "diff": "", "tolerance": fmt(band), "status": "not-run", "price": "",
                 "price_source": "", "page": c.get("page", ""), "note": ""}
            v = None if error else _revolving_value(res, c)
            if error:
                r["note"] = error
            elif v is None:
                r["note"] = "the engine reported no such figure for this date"
            else:
                places = 2 if unit == "usd" else 6
                modeled = round(v, places)
                diff = round(modeled - float(printed), places)
                r.update(modeled=fmt(modeled, places), diff=fmt(diff, places),
                         status="tie" if abs(diff) <= band + 1e-9 else "break")
            rows.append(r)
    return rows


def render_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()


def write_xlsx(path: Path, rows: list[dict], title: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Tie-out"
    ws.append(CSV_COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True)
    fills = {"break": PatternFill("solid", fgColor="F8D7DA"), "not-run": PatternFill("solid", fgColor="EEEEEE")}
    numeric = {"printed", "modeled", "diff", "tolerance", "price"}
    for r in rows:
        vals = []
        for col in CSV_COLUMNS:
            v = r[col]
            if col in numeric and v not in ("",) and not str(v).startswith("<"):
                v = float(v)
            vals.append(v)
        ws.append(vals)
        if r["status"] in fills:
            for c in ws[ws.max_row]:
                c.fill = fills[r["status"]]
    for col, width in zip("ABCDEFGHIJKLMN", (16, 8, 22, 8, 8, 10, 10, 9, 10, 8, 10, 12, 6, 60)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    fixed = dt.datetime(2000, 1, 1)
    wb.properties.created = fixed
    wb.properties.modified = fixed
    wb.properties.title = title
    wb.save(path)


def _cell(v: Any) -> Any:
    """A cell value comparable across CSV text and Excel: numbers as floats, the rest as text."""
    if v is None or v == "":
        return ""
    try:
        return float(v)
    except (TypeError, ValueError):
        return str(v)


def xlsx_matches(path: Path, csv_text: str) -> bool:
    """Does the workbook hold exactly the CSV's rows (numbers compared as numbers)?"""
    from openpyxl import load_workbook

    ws = load_workbook(path, read_only=True).active
    assert ws is not None
    got = [[_cell(v) for v in r] for r in ws.iter_rows(values_only=True)]
    want = [[_cell(v) for v in r] for r in csv.reader(io.StringIO(csv_text))]
    return got == want


def counts_of(rows: list[dict]) -> dict:
    c = {"cells": len(rows), "tie": 0, "break": 0, "not_run": 0}
    for r in rows:
        c[r["status"].replace("-", "_")] += 1
    return c


def tieout_block(rows: list[dict], old: dict | None, revolving: bool = False) -> dict:
    counts = counts_of(rows)
    compared = counts["tie"] + counts["break"]
    if not rows:
        status = "no-tieout"
    elif compared == 0:
        status = "unscored"
    else:
        status = "tied" if counts["break"] == 0 else "breaks"
    reasons = {(b.get("class"), b.get("metric")): b.get("reason")
               for b in (old or {}).get("breaks") or [] if b.get("reason")}
    groups: dict[tuple[str, str], list[float]] = {}
    for r in rows:
        if r["status"] == "break":
            groups.setdefault((r["class"], r["metric"]), []).append(float(r["diff"]) if r["diff"] else 0.0)
    breaks = []
    for (cls, metric), diffs in sorted(groups.items()):
        b = {"class": cls, "metric": metric, "cells": len(diffs),
             "worst_diff": round(max(diffs, key=abs), 3)}
        if reasons.get((cls, metric)):
            b["reason"] = reasons[(cls, metric)]
        breaks.append(b)
    block = {
        "status": status,
        "engine": f"{POLICY['engine']['name']} {POLICY['engine']['version']}",
        "files": [TRUSTEE_CSV, TRUSTEE_XLSX] if revolving else [CSV_FILE, XLSX_FILE],
        "tolerances": dict(TRUSTEE.get("tolerances") or {}) if revolving else dict(TOL),
        "counts": counts,
        "breaks": breaks,
    }
    return block


def comparable(block: dict | None) -> dict:
    return {k: v for k, v in (block or {}).items() if k != "as_of"}


def gate_deal(folder: Path, engine: Engine, check: bool) -> list[str]:
    where = folder.relative_to(ROOT).as_posix()
    mpath = folder / "manifest.yaml"
    manifest = yaml.safe_load(mpath.read_text())
    rows = run_deal(folder, engine)
    text = render_csv(rows)
    revolving = is_revolving(json.loads((folder / "run.json").read_text()))
    csv_file, xlsx_file = (TRUSTEE_CSV, TRUSTEE_XLSX) if revolving else (CSV_FILE, XLSX_FILE)
    block = tieout_block(rows, manifest.get("tieout"), revolving)
    counts = block["counts"]
    tie_str = f"{counts['tie']}/{counts['cells']}" if counts["cells"] else "none"
    problems = []
    if check:
        csv_path, xlsx_path = folder / csv_file, folder / xlsx_file
        if not csv_path.is_file() or csv_path.read_text() != text:
            problems.append(f"{where}: {csv_file} differs from what the gate builds")
        if not xlsx_path.is_file() or not xlsx_matches(xlsx_path, text):
            problems.append(f"{where}: {xlsx_file} differs from what the gate builds")
        if comparable(manifest.get("tieout")) != comparable(block):
            problems.append(f"{where}: manifest tieout block differs from what the gate builds")
        if (manifest.get("history") or [{}])[-1].get("tieout") != tie_str:
            problems.append(f"{where}: history's last tieout should read {tie_str!r}")
        if (manifest.get("model") or {}).get("engine_version") != POLICY["engine"]["version"]:
            problems.append(f"{where}: model.engine_version should be {POLICY['engine']['version']}")
        return problems
    (folder / "tieout").mkdir(exist_ok=True)
    (folder / csv_file).write_text(text)
    write_xlsx(folder / xlsx_file, rows, manifest.get("deal_id", ""))
    old = manifest.get("tieout") or {}
    block["as_of"] = old["as_of"] if comparable(old) == comparable(block) and old.get("as_of") else dt.date.today()
    manifest["tieout"] = {"status": block["status"], "as_of": block["as_of"],
                          **{k: v for k, v in block.items() if k not in ("status", "as_of")}}
    model = manifest.setdefault("model", {})
    model["file"] = "run.json"
    model["sha256"] = hashlib.sha256((folder / "run.json").read_bytes()).hexdigest()
    model["engine"] = POLICY["engine"]["name"]
    model["engine_version"] = POLICY["engine"]["version"]
    manifest.setdefault("history", [{"version": 1, "date": dt.date.today(), "change": "Initial model."}])
    manifest["history"][-1]["tieout"] = tie_str
    mpath.write_text(yaml.safe_dump(manifest, sort_keys=False, width=100, allow_unicode=True))
    print(f"{where}: {block['status']} {tie_str} "
          f"(break {counts['break']}, not run {counts['not_run']})")
    return problems


def changed_deals(ref: str) -> list[Path] | None:
    """Deal folders with a file changed since ``ref``; None (= every deal) when the gate itself
    or its policy changed."""
    out = subprocess.run(["git", "diff", "--name-only", f"{ref}...HEAD"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout.split()
    if any(p in ("gate.yaml", "tools/gate.py") for p in out):
        return None
    folders, models = set(), set()
    for p in out:
        parts = p.split("/")
        if parts[0] == "deals" and len(parts) >= 7:
            folders.add(ROOT.joinpath(*parts[:6]))
            if parts[6] == "run.json":
                models.add("/".join(parts[1:6]))
    # A deal that holds classes of another is tied on that deal's model: it is gated again when the
    # model changes, or how a pointer is run does.
    how = "tools/held.py" in out
    if how or models:
        for m in DEALS.glob("*/*/*/*/*/manifest.yaml"):
            text = m.read_text()
            if "\nunderlying:" in text and (
                how or models & set((yaml.safe_load(text) or {}).get("underlying") or [])
            ):
                folders.add(m.parent)
    return sorted(f for f in folders if (f / "manifest.yaml").is_file())


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("deals", nargs="*")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--since")
    ap.add_argument("--engine", default="http://127.0.0.1:5200")
    ap.add_argument("--jobs", type=int, default=1, help="deals gated at once (default 1)")
    a = ap.parse_args(argv)
    if a.deals:
        folders = [Path(d).resolve() for d in a.deals]
    else:
        folders = changed_deals(a.since) if a.since else None
        if folders is None:
            folders = sorted(p.parent for p in DEALS.glob("*/*/*/*/*/manifest.yaml"))
    if not folders:
        print("no deals to gate")
        return 0
    engine = Engine(a.engine)
    engine.health()

    def one(f: Path) -> list[str]:
        try:
            return gate_deal(f, engine, a.check)
        except (KeyError, ValueError, json.JSONDecodeError) as e:
            return [f"{f.relative_to(ROOT).as_posix()}: inputs unreadable: {e!r}"]
        except (EngineError, OSError) as e:
            # The engine itself went away (a scenario the engine refuses is a not-run row instead).
            return [f"{f.relative_to(ROOT).as_posix()}: the engine failed: {e}"]

    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as pool:
        results = list(pool.map(one, folders))
    problems = [p for r in results for p in r]
    for p in problems:
        print(p)
    print(f"{len(folders)} deal(s) gated, {len(problems)} problem(s)", file=sys.stderr)
    return 1 if problems else 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
