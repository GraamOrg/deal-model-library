#!/usr/bin/env python3
"""Run a deal and print its cashflows.

A deal's run.json holds the scenarios its offering document prints (a prepayment speed, to call
or to maturity, an index level). This runs one of them on the engine, exactly as the gate does,
and shows what each class is paid. You can also replace the scenario's prepayment, default and
severity assumptions with your own, and run it to call or to maturity.

    python tools/run.py DEAL                         # the deal's scenarios and classes
    python tools/run.py DEAL 3                       # scenario 3: a summary of every class
    python tools/run.py DEAL "walToCall 1.5 ABS"     # the same, by name
    python tools/run.py DEAL 3 --class A2            # class A2 period by period
    python tools/run.py DEAL 3 --collateral          # the pool period by period, group by group
    python tools/run.py DEAL 3 --group 2             # group 2's pool only
    python tools/run.py DEAL 3 --csv flows.csv       # every class, every period, every field
    python tools/run.py DEAL 3 --collateral --csv pool.csv       # the pool's rows, with their group
    python tools/run.py DEAL 3 --cpr 10 --cdr 2 --severity 40    # your own assumptions
    python tools/run.py DEAL 3 --index Sofr30Avg=4.5 # a floating index held at 4.5%
    python tools/run.py DEAL 3 --to maturity         # the same scenario with the call not exercised

DEAL is a deal folder (deals/consumer/auto-loan/eart/2023/EART-2023-1). Rates are percents:
--cdr 2 is 2% a year. The engine must be running; see the README, or --engine URL.

The collateral shown is what the waterfall was paid from. A group backed by classes of other deals
shows what those classes pay it, the deal's share, not the loans behind them. Those loans are pools
of their own, in full, and print when named: --group 2025-029:1.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

import gate
import held

#: What a class's period-by-period table shows. The CSV carries every field the engine returns.
CLASS_COLUMNS = [
    ("period", "period", 6), ("date", "cashflowDate", 10), ("begin balance", "beginBalance", 18),
    ("principal", None, 16), ("interest", "interest", 16), ("writedown", "writedown", 14),
    ("end balance", "balance", 18), ("coupon", "coupon", 7),
]
POOL_COLUMNS = [
    ("period", "period", 6), ("date", "cashflowDate", 10), ("begin balance", "beginBalance", 18),
    ("sched prin", "scheduledPrincipal", 16), ("prepaid", "unscheduledPrincipal", 16),
    ("defaulted", "defaultedPrincipal", 14), ("recovered", "recoveryPrincipal", 14),
    ("loss", "collateralLoss", 14), ("interest", "interest", 16), ("end balance", "balance", 18),
]


class Recorder(gate.Engine):
    """The engine, keeping the pool's cashflows the waterfall was paid from: the rows posted to it,
    after the gate has put them under their groups and subgroups and applied any adjustment."""

    collateral: list[dict] = []
    notes: list[str] = []

    def post(self, route: str, body: dict) -> dict:
        res = super().post(route, body)
        if route == "Waterfall":
            self.collateral = body.get("collateralCashflows") or []
        if route == "CalcCollateral":
            # The engine's notes on the pool matter to the bonds only where a loan's rate floats.
            floating = any((a.get("interestRateType") or "FRM").upper() != "FRM"
                           for a in body.get("assets") or [])
            self.notes = _warnings(res) if floating else []
        return res


def _warnings(res: dict) -> list[str]:
    out: list[str] = []
    for key, value in res.items():
        if key.endswith("Resolution") and isinstance(value, dict):
            out += [str(w) for w in value.get("warnings") or []]
    return out


def load(folder: Path) -> dict:
    """The deal's run file, with any deal it holds classes of resolved as the gate resolves it."""
    path = folder / "run.json"
    if not path.is_file():
        raise SystemExit(f"{folder}: no run.json here. Give a deal folder, such as "
                         "deals/consumer/auto-loan/eart/2023/EART-2023-1")
    run = json.loads(path.read_text())
    if run.get("graamflowsRun") != 1:
        raise SystemExit(f"{path}: not a graam-flows run file, version 1")
    if gate.is_revolving(run):
        raise SystemExit(f"{folder.name} is a revolving trust; this tool runs amortizing deals")
    try:
        for body in (run, *(run.get("scenarios") or [])):
            if (body.get("waterfall") or {}).get("deal"):
                body["waterfall"]["deal"] = held.resolve(body["waterfall"]["deal"])
    except held.PointerError as e:
        manifest = yaml.safe_load((folder / "manifest.yaml").read_text()) or {}
        needs = " ".join(f"deals/{u}" for u in manifest.get("underlying") or [])
        raise SystemExit(f"{folder.name} holds classes of other deals in the library, and one is "
                         f"not in this checkout ({e}).\nFetch them:  git sparse-checkout add {needs}")
    return run


def pick(run: dict, which: str) -> dict:
    """A scenario by its number in the list (from 1) or by its name."""
    scenarios = run.get("scenarios") or []
    if which.isdigit():
        n = int(which)
        if not 1 <= n <= len(scenarios):
            raise SystemExit(f"scenario {n}: the deal has scenarios 1 to {len(scenarios)}")
        return scenarios[n - 1]
    named = [s for s in scenarios if s.get("name") == which]
    if not named:
        named = [s for s in scenarios if s.get("name", "").lower() == which.lower()]
    if len(named) != 1:
        raise SystemExit(f"no scenario named {which!r}; run the deal with no scenario to list them")
    return named[0]


def call_of(run: dict) -> list[dict] | None:
    """How the model exercises the deal's call: the forced triggers its to-call scenarios state.
    None when the model has no to-call scenario, which is a document that prints no such table."""
    for sc in run.get("scenarios") or []:
        forecasts = (sc.get("waterfall") or {}).get("triggerForecasts")
        if sc.get("basis") == "walToCall" and forecasts:
            return json.loads(json.dumps(forecasts))
    return None


def with_assumptions(run: dict, sc: dict, cpr: float | None, cdr: float | None,
                     severity: float | None, prepay_type: str | None,
                     indices: list[str] | None = None,
                     to: str | None = None) -> tuple[dict, list[str]]:
    """The scenario with the caller's assumptions over its own, and what was changed. Each one
    given replaces the scenario's; the others stay as the scenario states them. A prepayment
    speed replaces any per-loan prepayment curve the scenario carries, so it is the only speed."""
    if (cpr is None and cdr is None and severity is None and prepay_type is None
            and not indices and to is None):
        return sc, []
    sc = json.loads(json.dumps(sc))
    cc = sc.setdefault("calcCollateral", {})
    base = (run.get("calcCollateral") or {}).get("assumptions") or {}
    a = cc["assumptions"] = {**base, **(cc.get("assumptions") or {})}
    changed: list[str] = []
    if cpr is not None or prepay_type is not None:
        if cpr is None:
            raise SystemExit("--prepay-type needs --cpr: a convention with no speed changes nothing")
        kind = (prepay_type or "CPR").upper()
        a["cpr"], a["prepaymentType"] = cpr, kind
        for per_asset in (cc.get("assetAssumptions") or {}).values():
            for key in [k for k in per_asset if k.lower() in ("cprvector", "cpr", "prepaymenttype")]:
                del per_asset[key]
        changed.append(f"prepayment {cpr:g} {kind}")
    if cdr is not None:
        a["cdr"] = cdr
        changed.append(f"defaults {cdr:g} CDR")
    if severity is not None:
        a["severity"] = severity
        changed.append(f"severity {severity:g}%")
    if indices:
        wf = sc.setdefault("waterfall", {})
        rates = wf["marketRates"] = {**((run.get("waterfall") or {}).get("marketRates") or {}),
                                     **(wf.get("marketRates") or {})}
        for item in indices:
            name, _, level = item.partition("=")
            try:
                rates[name] = [[0.0, float(level)]]
            except ValueError:
                raise SystemExit(f"--index {item}: write it as NAME=PERCENT, such as Sofr30Avg=4.5")
            changed.append(f"{name} {float(level):g}%")
    if to is not None:
        wf = sc.setdefault("waterfall", {})
        if to == "call":
            forecasts = call_of(run)
            if forecasts is None:
                raise SystemExit("--to call: the model states no call. The deal's offering document "
                                 "prints no to-call table, so there is no call here to exercise.")
            wf["triggerForecasts"] = forecasts
        else:
            wf["triggerForecasts"] = []
        if sc.get("basis") != {"call": "walToCall", "maturity": "walToMaturity"}[to]:
            changed.append(f"run to {to}")
    return sc, changed


def indices_of(run: dict) -> list[str]:
    """The floating indices the deal's classes read (and those of any deal it holds)."""
    found: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            name = node.get("floaterIndex")
            if isinstance(name, str) and name and name not in found:
                found.append(name)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(run.get("waterfall"))
    return found


def money(x) -> str:
    return "" if x is None else f"{x:,.2f}"


def cell(row: dict, field: str | None) -> str:
    if field is None:  # principal paid: scheduled plus unscheduled
        return money((row.get("scheduledPrincipal") or 0) + (row.get("unscheduledPrincipal") or 0))
    v = row.get(field)
    if field == "cashflowDate":
        return str(v)[:10]
    if field in ("period", "groupNum", "subgroup"):
        return "" if v is None else str(v)
    if field == "coupon":
        return "" if v is None else f"{v:.3f}"
    return money(v)


@dataclass
class Pool:
    """One group's collateral, or one subgroup's: loans, or classes of other deals it holds."""
    group: str
    subgroup: str
    rows: list[dict]
    holds: list[str] = field(default_factory=list)  # "38.85% of GNMA 2025-140 class K"
    held_deals: list[str] = field(default_factory=list)
    behind: bool = False                            # the loans behind a held class, in full

    def title(self) -> str:
        out = f"group {self.group}" + (f", subgroup {self.subgroup}" if self.subgroup else "")
        if self.holds:
            out += ": " + "; ".join(self.holds)
        return out + (": the loans behind a class this deal holds, in full" if self.behind else "")


def pools_of(rows: list[dict], res: dict, deal_name: str) -> list[Pool]:
    """The deal's collateral by group and subgroup, in group order: the rows the waterfall was
    posted, and for a group that holds classes of other deals the rows it reports paying from
    them. The loans behind held classes come last. The engine numbers a posted row's period on from
    one group to the next; here each pool's periods count from 1, as a class's do."""
    held_flows = res.get("underlyingCashflows") or []
    behind = {str(label) for u in held_flows for label in (u.get("collateralGroups") or {}).values()}
    loans: dict[tuple, Pool] = {}
    for r in rows:
        key = str(r.get("groupNum") or ""), str(r.get("subgroup") or "")
        loans.setdefault(key, Pool(*key, rows=[], behind=key[0] in behind)).rows.append(r)
    held_pools: dict[tuple, Pool] = {}
    for u in held_flows:
        if u.get("holder") != deal_name:
            continue  # what a held deal is itself paid from
        key = str(u.get("groupNum") or ""), str(u.get("subgroup") or "")
        # The engine states the group's whole flow beside each deal it holds: take it once.
        pool = held_pools.setdefault(key, Pool(*key, rows=u.get("groupCollateral") or []))
        pool.held_deals.append(u["dealName"])
        pool.holds += [f"{h['fraction'] * 100:.4g}% of {u['dealName']} class {h['class']}"
                       for h in u.get("holdings") or []]

    pools = [*loans.values(), *held_pools.values()]
    for pool in pools:
        pool.rows = [{**r, "period": n} for n, r in enumerate(pool.rows, 1)]

    def order(pool: Pool) -> tuple:
        g = pool.group
        return (pool.behind, not g.isdigit(), int(g) if g.isdigit() else 0, g, pool.subgroup)

    return sorted(pools, key=order)


def group_names(pools: list[Pool], behind: bool = False) -> list[str]:
    return list(dict.fromkeys(p.group for p in pools if p.behind == behind))


def choose(pools: list[Pool], group: str | None) -> list[Pool]:
    """The deal's own groups, or the one asked for. Empty when the deal has no such group."""
    if group is None:
        return [p for p in pools if not p.behind]
    return [p for p in pools if p.group.lower() == group.lower()]


def collateral(pools: list[Pool], picked: bool = False) -> str:
    """A table for each pool, every row stating its group. The only pool of a deal needs no label,
    unless it was asked for by name or is not simply the deal's loans."""
    if len(pools) == 1 and not (picked or pools[0].subgroup or pools[0].holds):
        return table(pools[0].rows, POOL_COLUMNS)
    labels = [("group", "groupNum", max(5, *(len(p.group) for p in pools)))]
    if any(p.subgroup for p in pools):
        labels.append(("subgroup", "subgroup", max(8, *(len(p.subgroup) for p in pools))))
    return "\n\n".join(f"{p.title()}\n{table(p.rows, labels + POOL_COLUMNS)}" for p in pools)


def unpaid_after(pools: list[Pool], flows: dict) -> str | None:
    """The last date any class is paid, when the pool runs on past it: a deal called, or at its
    legal maturity. The loans go on; the classes do not."""
    last = max((str(cfs[-1].get("cashflowDate"))[:10] for cfs in flows.values() if cfs), default="")
    end = max((str(p.rows[-1].get("cashflowDate"))[:10] for p in pools if p.rows), default="")
    return last if last and end[:7] > last[:7] else None


def table(rows: list[dict], columns: list[tuple]) -> str:
    out = ["  ".join(title.rjust(width) for title, _, width in columns)]
    for r in rows:
        out.append("  ".join(cell(r, field).rjust(width) for _, field, width in columns))
    return "\n".join(out)


def summary(res: dict) -> str:
    """One line per class: where it starts, its weighted average life and what it is paid."""
    by_class = (res.get("summary") or {}).get("tranchesSummary") or {}
    wal_field = gate.POLICY.get("wal_field", "balanceWal")
    out = [f"{'class':<18}{'balance':>20}{'WAL (yrs)':>11}{'principal':>20}{'interest':>18}{'writedown':>16}"]
    for name, cfs in (res.get("trancheCashflows") or {}).items():
        s = by_class.get(name) or {}
        start = cfs[0].get("beginBalance") if cfs else None
        wal = s.get(wal_field)
        out.append(f"{name:<18}{money(start):>20}{'' if wal is None else format(wal, '.3f'):>11}"
                   f"{money(s.get('totalPrincipal')):>20}{money(s.get('totalInterest')):>18}"
                   f"{money(s.get('totalWritedown')):>16}")
    return "\n".join(out)


def write_csv(path: Path, res: dict) -> int:
    """Every class's cashflows, one row per class and period, every field the engine returns."""
    flows = res.get("trancheCashflows") or {}
    fields: list[str] = []
    for cfs in flows.values():
        for r in cfs:
            fields += [k for k in r if k not in fields]
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["class", *fields])
        n = 0
        for name, cfs in flows.items():
            for r in cfs:
                w.writerow([name, *(r.get(k, "") for k in fields)])
                n += 1
    return n


def write_pool_csv(path: Path, pools: list[Pool]) -> int:
    """The pools' cashflows, one row per group, subgroup and period, every field the engine returns.
    held_deals names the deals whose classes pay the row; it is empty on a row of loans."""
    lead = ("groupNum", "subgroup")
    fields = list(dict.fromkeys(k for p in pools for r in p.rows for k in r if k not in lead))
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["group", "subgroup", "held_deals", *fields])
        for p in pools:
            for r in p.rows:
                w.writerow([p.group, p.subgroup, "; ".join(p.held_deals),
                            *(r.get(k, "") for k in fields)])
    return sum(len(p.rows) for p in pools)


def listing(folder: Path, run: dict) -> str:
    out = [f"{run.get('dealName') or folder.name}", "", "scenarios:"]
    for i, sc in enumerate(run.get("scenarios") or [], 1):
        out.append(f"  {i:>3}  {sc.get('name', '')}")
    deal = gate.merge(run.get("waterfall"), None).get("deal") or {}
    names = [t.get("trancheName") or t.get("name") or "" for t in deal.get("tranches") or []]
    if any(names):
        out += ["", "classes: " + ", ".join(n for n in names if n)]
    if call_of(run) is not None:
        out += ["", "call: add --to call or --to maturity to run any scenario either way"]
    for index in indices_of(run):
        out += ["", f"floating index: {index} (hold it at a level with --index {index}=4.5)"]
    out += ["", f"run one:  python tools/run.py {folder} 1"]
    return "\n".join(out)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="Run a deal and print its cashflows.",
                                 epilog="With no scenario, lists the deal's scenarios.")
    ap.add_argument("deal", type=Path, help="a deal folder under deals/")
    ap.add_argument("scenario", nargs="?", help="a scenario's number in the list, or its name")
    ap.add_argument("--class", dest="cls", help="print this class period by period")
    ap.add_argument("--collateral", action="store_true",
                    help="print the pool period by period, each group's rows together")
    ap.add_argument("--group", help="print this group's collateral only (implies --collateral)")
    ap.add_argument("--csv", type=Path, help="write every class's cashflows to this file; with "
                    "--collateral or --group, the collateral rows shown instead")
    ap.add_argument("--cpr", type=float, help="your prepayment speed, in percent")
    ap.add_argument("--prepay-type", help="what --cpr is: CPR (default), PSA, CPY, ABS, SMM")
    ap.add_argument("--cdr", type=float, help="your default rate, in percent a year")
    ap.add_argument("--severity", type=float, help="your loss severity, in percent")
    ap.add_argument("--index", action="append", metavar="NAME=PERCENT",
                    help="hold a floating index at this level, such as Sofr30Avg=4.5")
    ap.add_argument("--to", choices=("call", "maturity"),
                    help="exercise the deal's call, or do not, whatever the scenario does")
    ap.add_argument("--engine", default="http://127.0.0.1:5200")
    args = ap.parse_args(argv)
    if args.group is not None and args.cls:
        ap.error("--group picks collateral and --class a class: give one of them")

    folder = args.deal
    run = load(folder)
    if args.scenario is None:
        print(listing(folder, run))
        return 0
    sc, changed = with_assumptions(run, pick(run, args.scenario), args.cpr, args.cdr,
                                   args.severity, args.prepay_type, args.index, args.to)
    engine = Recorder(args.engine)
    try:
        engine.health()
        res = gate.run_scenario(engine, run, sc)
    except gate.EngineError as e:
        print(f"{e}\nIs the engine running? See \"Check a tie-out yourself\" in the README.",
              file=sys.stderr)
        return 1

    flows = res.get("trancheCashflows") or {}
    pools: list[Pool] | None = None
    if (args.collateral or args.group is not None) and not args.cls:
        deal = gate.merge(run.get("waterfall"), sc.get("waterfall")).get("deal") or {}
        every = pools_of(engine.collateral, res, deal.get("dealName") or "")
        pools = choose(every, args.group)
        if args.group is not None and not pools:
            print(f"no group {args.group!r}; the deal's groups are: {', '.join(group_names(every))}",
                  file=sys.stderr)
            if group_names(every, behind=True):
                print("loans behind the classes it holds: "
                      + ", ".join(group_names(every, behind=True)), file=sys.stderr)
            return 1
    print(f"{run.get('dealName') or folder.name}: {sc.get('name', '')}")
    if changed:
        print("with your assumptions: " + ", ".join(changed))
    print()
    if args.cls:
        key = next((k for k in flows if k.lower() == args.cls.lower()), None)
        if key is None:
            print(f"no class {args.cls!r}; the deal's classes are: {', '.join(flows)}", file=sys.stderr)
            return 1
        print(f"class {key}")
        print(table(flows[key], CLASS_COLUMNS))
    elif pools is not None:
        print("collateral")
        print(collateral(pools, picked=args.group is not None))
        last = unpaid_after(pools, flows)
        if last:
            print(f"\nno class is paid after {last}; the rows after it are the loans' alone")
        if args.group is None and group_names(every, behind=True):
            print("\nloans behind the classes this deal holds, each a --group: "
                  + ", ".join(group_names(every, behind=True)))
    else:
        print(summary(res))
    if args.csv:
        n = write_csv(args.csv, res) if pools is None else write_pool_csv(args.csv, pools)
        print(f"\nwrote {n:,} rows to {args.csv}")
    # The engine notes an index it had to assume. That concerns a deal with a floating class or a
    # floating loan, and is noise on a deal where every rate is fixed.
    for w in dict.fromkeys(engine.notes + (_warnings(res) if indices_of(run) else [])):
        print(f"\nnote: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
