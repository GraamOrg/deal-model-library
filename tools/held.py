#!/usr/bin/env python3
"""A model that holds classes of another deal in this library (a re-REMIC) points to that deal; it
never carries a copy of it. This module turns a pointer into what the engine runs.

A pointer stands in a parent's run.json where the engine takes an underlying deal, in the
``underlying`` list of ``unifiedWaterfall`` (its first group) or of one of its ``groups``:

    {"model": "agency/cmo/fannie/2021/FNMA-2021-041",   the held deal's folder, under deals/
     "modelSha256": "9ab2...",                          its run.json, as the parent was tied on
     "factorMonth": "2024-06",                          the month the balances are of
     "collateralGroups": {"10": "2021-041:1"},          each held group, by the held model's own
                                                        number, and the parent's rows of its loans
     "currentBalances": {"DA": 962626962.5, "IA": 192525392.5},
                                                        every class of those groups then; 0 once
                                                        paid off. No other class is run
     "holdings": [{"class": "DA", "fraction": 0.0759877152}]}

The loans are the parent's own statement (its document prints their rate, term and age): rows of its
``calcCollateral`` under the group numbers above. The held deal supplies its classes and waterfall,
unchanged but for three things: only the held groups are run, numbered from 1 as the engine reads
them; each class stands at the balance stated; and the deal pays first on the parent's first
payment date.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterator

DEALS = Path(__file__).resolve().parent.parent / "deals"
FIELDS = {"model", "modelSha256", "factorMonth", "collateralGroups", "currentBalances",
          "holdings", "subgroup", "underlying"}
OPTIONAL = {"subgroup", "underlying"}
GROUP = "GROUP_"
#: What a model says of its document and its tables, not of what it pays. A held model's scenarios
#: may differ here (a table's speeds in CPR beside others in PSA) and be one deal.
NOTES = ("walScenarios", "poolStratification", "pool", "fieldProvenance", "agencyCoverage",
         "modelGaps", "assemblyDisclosures")


class PointerError(ValueError):
    pass


def entries(deal: dict) -> Iterator[dict]:
    """Every underlying entry the deal states: its first group's, then each other group's."""
    wf = deal.get("unifiedWaterfall") or {}
    for holder in (wf, *(wf.get("groups") or [])):
        yield from holder.get("underlying") or []


def deals_of(run: dict) -> Iterator[dict]:
    """Every statement of the deal in a run file: the shared one and a scenario's own."""
    for body in (run, *(run.get("scenarios") or [])):
        deal = (body.get("waterfall") or {}).get("deal")
        if deal:
            yield deal


def pointers(run: dict) -> list[dict]:
    """The pointers a run file states, each once."""
    found: list[dict] = []
    for deal in deals_of(run):
        found += [e for e in entries(deal) if "model" in e and e not in found]
    return found


def every(found: list[dict]) -> Iterator[dict]:
    """Each pointer, and each one inside it."""
    for e in found:
        yield e
        for below in (e.get("underlying") or {}).values():
            yield from every(below)


def model_file(pointer: dict, deals: Path = DEALS) -> Path:
    path = (deals / str(pointer["model"]) / "run.json").resolve()
    if deals.resolve() not in path.parents or not path.is_file():
        raise PointerError(f"held deal {pointer['model']!r} is not in the library")
    return path


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def _minus_days_30_360(date: str, days: int) -> str:
    y, m, d = (int(x) for x in date.split("-"))
    n = y * 360 + (m - 1) * 30 + min(d, 30) - 1 - days
    return f"{n // 360:04d}-{n % 360 // 30 + 1:02d}-{n % 30 + 1:02d}"


#: LIBOR's last day. From the first reset after it a class on one-month LIBOR is on its statutory
#: replacement (Regulation ZZ, 12 CFR 253.4): 30-day Average SOFR for a Fannie Mae or Freddie Mac
#: class (253.4(b)(3)), one-month CME Term SOFR for a Ginnie Mae one (253.4(b)(1)(ii)), each plus
#: 0.11448% (253.4(c)(2)); its floor, cap and multiplier stand.
LAST_LIBOR_DATE = "2023-06-30"
LIBOR_SPREAD = 0.11448
REPLACEMENT = {"fannie": ("Sofr30Avg", "sofr_30avg"), "freddie": ("Sofr30Avg", "sofr_30avg"),
               "ginnie": ("TermSofr1M", "term_sofr_1m")}


def on_replacement(tranche: dict, model: str) -> None:
    """A held class on LIBOR as a run after LIBOR's last day pays it. Mutates ``tranche``."""
    index, formula = tranche.get("floaterIndex"), str(tranche.get("couponFormula") or "")
    read = set(re.findall(r"\blibor_\w+", formula)) | (
        {str(index)} if str(index or "").startswith("Libor") else set())
    if not read:
        return
    agency = next((a for a in REPLACEMENT if a in model.split("/")), None)
    if read - {"libor_1m", "Libor1M"} or agency is None:
        raise PointerError(f"{model}: class {tranche['trancheName']} is on {', '.join(sorted(read))}, "
                           "which has no replacement here")
    member, symbol = REPLACEMENT[agency]
    if index:
        tranche["floaterIndex"] = member
    if formula:
        tranche["couponFormula"] = re.sub(r"\blibor_1m\b", f"({symbol} + {LIBOR_SPREAD})", formula)
    if tranche.get("floaterSpread") is not None:  # basis points
        slope = float(tranche["resetSlope"]) if tranche.get("resetSlope") is not None else 1.0
        tranche["floaterSpread"] = round(
            float(tranche["floaterSpread"]) + slope * LIBOR_SPREAD * 100, 8)


def _place(entry: dict) -> tuple:
    """What a pointer inside a held deal must share with that deal's own: the deal, what it holds of
    it, and where its rows go. The month and the balances are the parent's."""
    return (entry.get("model"), entry.get("subgroup"),
            sorted((h["class"], round(float(h["fraction"]), 9)) for h in entry.get("holdings") or []))


def cut(held: dict, pointer: dict, first_payment: str, closing: str, cutoff: str) -> dict:
    """The held deal's own model, run on the pointer's groups and classes from the parent's first
    payment date. Pure."""
    who = pointer["model"]
    deal = copy.deepcopy(held)
    for key in ("groupFirstPayDates", "collateralSubgroups", *NOTES):
        deal.pop(key, None)
    wf = deal["unifiedWaterfall"]
    bodies = {str(g["groupNum"]): g for g in wf.get("groups") or []}
    if wf.get("steps"):
        bodies["1"] = {"steps": wf["steps"], "underlying": wf.get("underlying")}
    below = pointer.get("underlying") or {}  # a held group itself paid by deals it holds
    wanted = sorted({*map(str, pointer["collateralGroups"]), *map(str, below)}, key=lambda g: (len(g), g))
    lost = [g for g in wanted if g not in bodies]
    if lost or not wanted:
        raise PointerError(f"{who} runs no group {', '.join(lost) or '(none is named)'}")
    for g in wanted:
        if [_place(e) for e in bodies[g].get("underlying") or []] != [_place(e) for e in below.get(g) or []]:
            raise PointerError(f"{who}: the pointer does not state the deals its group {g} holds, as its "
                               "own model does")
        if below.get(g):
            bodies[g]["underlying"] = copy.deepcopy(below[g])
    number = {g: str(i) for i, g in enumerate(wanted, start=1)}

    keep = set(pointer["currentBalances"])
    tranches = {t["trancheName"]: t for t in deal["tranches"]}
    if keep - set(tranches):
        raise PointerError(f"{who} states no class {', '.join(sorted(keep - set(tranches)))}")
    # A step may name the residual, which has no balance to state.
    named = {s for g in wanted for s in _strings(bodies[g]["steps"]) if s in tranches}
    unstated = sorted(n for n in named - keep if float(tranches[n].get("originalBalance") or 0) > 0)
    if unstated:
        raise PointerError(f"{who}: the pointer states no balance for class {', '.join(unstated)}")
    keep |= named
    deal["tranches"] = [t for t in deal["tranches"] if t["trancheName"] in keep]

    def renumbered(reference: str) -> str:
        if not reference.startswith(GROUP):
            return reference
        if reference[len(GROUP):] not in number:
            raise PointerError(f"{who}: a held class follows group {reference[len(GROUP):]}, not held")
        return GROUP + number[reference[len(GROUP):]]

    def in_run(group: Any) -> Any:
        """A group's number in this run, a number or a text as the model writes it."""
        return type(group)(number[str(group)])

    for t in deal["tranches"]:
        if str(t.get("groupNum")) in number:
            t["groupNum"] = in_run(t["groupNum"])
        if isinstance(t.get("notionalReference"), str):
            t["notionalReference"] = ",".join(
                renumbered(r.strip()) for r in t["notionalReference"].split(","))
        if isinstance(t.get("notionalWeights"), dict):
            t["notionalWeights"] = {renumbered(k): v for k, v in t["notionalWeights"].items()}
        if "firstPayDate" in t:
            t["firstPayDate"] = first_payment
        if "firstSettleDate" in t:
            paid = f"{first_payment[:7]}-{int(t.get('payDay') or first_payment[8:10]):02d}"
            t["firstSettleDate"] = _minus_days_30_360(paid, 30 + int(t.get("payDelay") or 0))
    if closing > LAST_LIBOR_DATE:
        for t in deal["tranches"]:
            on_replacement(t, who)
    deal["exchangeShares"] = [x for x in deal.get("exchangeShares") or []
                              if x.get("exchangeTranche") in keep]
    deal["triggers"] = [{**v, **({"groupNum": in_run(v["groupNum"])} if "groupNum" in v else {})}
                        for v in deal.get("triggers") or []
                        if "groupNum" not in v or str(v["groupNum"]) in number]
    # A schedule is read by its name alone; some models number it as the document does (GNMA
    # 2012-057's Group 3, run as group 1).
    used = set(re.findall(r"\w+", json.dumps(
        [[bodies[g] for g in wanted], deal["tranches"], deal["triggers"]])))
    deal["scheduledVariables"] = [v for v in deal.get("scheduledVariables") or []
                                  if str(v["variableName"]) in used]

    kinds = {s["type"] for b in bodies.values() for s in b["steps"]}
    ran = {s["type"] for g in wanted for s in bodies[g]["steps"]}
    for g in wanted:
        for s in bodies[g]["steps"]:
            if "groupNum" in s:
                s["groupNum"] = type(s["groupNum"])(number[g])
    wf["steps"] = bodies[wanted[0]]["steps"]
    wf["groups"] = [{**bodies[g], "groupNum": number[g]} for g in wanted[1:]]
    wf.pop("underlying", None)
    if below.get(wanted[0]):
        wf["underlying"] = bodies[wanted[0]]["underlying"]
    if wf.get("executionOrder"):
        wf["executionOrder"] = [k for k in wf["executionOrder"] if k in ran or k not in kinds]
    deal.update(firstPaymentDate=first_payment, closingDate=closing, cutoffDate=cutoff)
    return deal


def _resolve(deal: dict, deals: Path, first_payment: str, closing: str, cutoff: str) -> None:
    """Each pointer in ``deal`` replaced by the held deal, on the parent's dates, and each pointer
    in that one likewise. Mutates ``deal``."""
    for e in entries(deal):
        if "model" not in e:
            continue
        text = model_file(e, deals).read_bytes()
        sha = hashlib.sha256(text).hexdigest()
        if sha != e.get("modelSha256"):
            raise PointerError(f"held deal {e['model']} has changed since this model was tied on it")
        stated = [{k: v for k, v in d.items() if k not in NOTES} for d in deals_of(json.loads(text))]
        if not stated or any(d != stated[0] for d in stated[1:]):
            raise PointerError(f"held deal {e['model']} is not one deal in every scenario")
        groups = {*map(str, e["collateralGroups"]), *map(str, e.get("underlying") or {})}
        number = {g: str(i) for i, g in enumerate(sorted(groups, key=lambda g: (len(g), g)), start=1)}
        rows = {number[str(g)]: row for g, row in e["collateralGroups"].items()}
        held = cut(stated[0], e, first_payment, closing, cutoff)
        _resolve(held, deals, first_payment, closing, cutoff)
        for key in ("model", "modelSha256", "factorMonth", "underlying"):
            e.pop(key, None)
        e.update(deal=held, collateralGroups=rows)


def resolve(deal: dict, deals: Path = DEALS) -> dict:
    """The parent's deal with each pointer replaced by what the engine runs. A deal with none is
    returned as it is."""
    if not any("model" in e for e in entries(deal)):
        return deal
    deal = copy.deepcopy(deal)
    _resolve(deal, deals, deal["firstPaymentDate"], deal["closingDate"], deal["cutoffDate"])
    return deal


def problems(run: dict, underlying: list[str], deals: Path = DEALS) -> list[str]:
    """What a run file's pointers get wrong, for the validator: ``underlying`` is the manifest's
    list."""
    out = []
    for e in every(pointers(run)):
        who = str(e.get("model"))
        missing = sorted(FIELDS - OPTIONAL - set(e))
        extra = sorted(set(e) - FIELDS)
        if missing or extra:
            out.append(f"pointer to {who}: missing {missing}, unknown {extra}")
            continue
        try:
            if hashlib.sha256(model_file(e, deals).read_bytes()).hexdigest() != e["modelSha256"]:
                out.append(f"held deal {who} has changed since this model was tied on it")
        except PointerError as x:
            out.append(str(x))
        if who not in underlying:
            out.append(f"held deal {who} is not in the manifest's underlying list")
        for h in e["holdings"]:
            if h.get("class") not in e["currentBalances"]:
                out.append(f"pointer to {who}: held class {h.get('class')} states no balance")
            if not 0 < float(h.get("fraction") or 0) <= 1:
                out.append(f"pointer to {who}: class {h.get('class')}'s share is not in (0, 1]")
    return out
