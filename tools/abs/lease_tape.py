#!/usr/bin/env python3
"""A lease pool's schedule from its issuance asset-level tape (Reg AB II ABS-EE, Exhibit 102, auto
lease schema). Deterministic, no model.

World Omni lease deals before 2022 print no lease cash flow schedule: "The tables below were prepared
on the basis of certain assumptions" about the actual leases of the reference pool, whose cut-off data
the issuer filed as the deal's first ABS-EE. This rebuilds the pool's base monthly payments and base
residual values from that tape, lease by lease, in the `lease_schedule` shape the lease builder takes
(FACTS.md), with the printed Securitization Value path.

Per lease, as of the end of the tape's reporting month (the month before the first lease payment
month the tables assume):

* `remainingTermNumber` R counts the reporting month, whose payment is behind it: R - 1 base monthly
  payments remain, one a month from the first lease payment month, and the base residual value comes
  with the last of them. (WOLS-2017-A, all its WAL cells, mean |miss| in years: this 0.0099; R payments
  0.049; R payments, residual with the R - 1st 0.020; R - 1 payments, residual with the R - 2nd 0.037.)
* The tape carries the payment with sales tax (`reportingPeriodScheduledPaymentAmount` runs 1-9% above
  the base payment, by the lessee's state), not the base payment. The base payment is the level payment
  that, with the base residual, discounts to the lease's tape value
  (`reportingPeriodEndActualSecuritizationAmount`) at its tape rate (`securitizationDiscountRate`).
* The prospectus values each lease at "the greater of the Securitization Rate and the Lease Rate": the
  pool's value after each month is each lease's remaining payments and residual at that rate.

The tape's leases are the printed pool's (same count); their value at the greater rate comes within
TAPE_TOLERANCE of the printed aggregate Securitization Value and is scaled to it, the value the tables
assume ("the aggregate Securitization Value as of the Actual Cutoff Date is $...").
"""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET

NS = "{http://www.sec.gov/edgar/document/absee/autolease/assetdata}"
#: |tape pool at the greater rate / printed aggregate Securitization Value - 1|.
TAPE_TOLERANCE = 0.01


def leases(path: str):
    """The tape's leases: (remaining term, tape value, tape rate (annual fraction), base residual)."""
    for _, el in ET.iterparse(path, events=("end",)):
        if el.tag != NS + "assets":
            continue
        g = lambda k: el.findtext(NS + k)  # noqa: E731
        yield (int(g("remainingTermNumber") or 0), float(g("reportingPeriodEndActualSecuritizationAmount") or 0),
               float(g("securitizationDiscountRate") or 0), float(g("baseResidualValue") or 0))
        el.clear()


def _annuity(n: int, i: float) -> float:
    return sum((1 + i) ** -k for k in range(1, n + 1))


def schedule(path: str, securitization_rate: float, balance: float, first_month: str, seasoning: int,
             count: int | None = None) -> dict:
    """`lease_schedule` from the tape at path. securitization_rate in percent; balance = the printed
    aggregate Securitization Value; count = the printed number of leases, when printed."""
    rows = list(leases(path))
    if not rows:
        raise ValueError("the tape holds no leases")
    if count is not None and len(rows) != count:
        raise ValueError(f"the tape holds {len(rows)} leases, the prospectus {count}")
    T = max(r[0] for r in rows) + 1
    cash, sv = [0.0] * T, [0.0] * (T + 1)
    for R, value, rate, brv in rows:
        if R < 1:
            raise ValueError(f"a lease with remaining term {R}")
        i0, im = rate / 12, max(securitization_rate / 100, rate) / 12
        n, m = R - 1, max(R - 1, 1)  # payments left; the month the residual comes
        p = (value - brv * (1 + i0) ** -m) / _annuity(n, i0) if n else 0.0
        for k in range(n):
            cash[k] += p
        cash[m - 1] += brv
        for t in range(m + 1):
            sv[t] += p * _annuity(max(n - t, 0), im) + brv * (1 + im) ** -(m - t)
    while cash and abs(cash[-1]) < 0.005:
        cash.pop()
    opening = sv[0]
    scale = balance / opening
    if abs(scale - 1) > TAPE_TOLERANCE:
        raise ValueError(f"the tape's leases are worth {opening:,.2f} at the greater rate, the prospectus "
                         f"{balance:,.2f}")
    cash = [c * scale for c in cash]
    path_sv = [v * scale for v in sv[1:len(cash) + 1]]
    lo, hi = 0.0, 30.0
    for _ in range(100):
        mid = (lo + hi) / 2
        pv = sum(c / (1 + mid / 1200) ** (k + 1) for k, c in enumerate(cash))
        lo, hi = (mid, hi) if pv > balance else (lo, mid)
    return {"balance": round(balance, 2), "rate": round(lo, 6), "first_month": first_month,
            "seasoning": int(seasoning), "cash": [round(c, 2) for c in cash], "sv": [round(v, 2) for v in path_sv],
            "tape": {"leases": len(rows), "value_at_greater_rate": round(opening, 2), "scale": round(scale, 6)}}


if __name__ == "__main__":
    s = schedule(sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), sys.argv[4], int(sys.argv[5]))
    print(json.dumps({k: v for k, v in s.items() if k not in ("cash", "sv")}), len(s["cash"]), "months")
