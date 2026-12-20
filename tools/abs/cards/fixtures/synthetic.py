#!/usr/bin/env python3
"""SYNTHETIC WF Card Issuance Trust filings, for testing the card builder where EDGAR cannot be
reached. Every figure is made up. The 10-D statements follow the layout of the trust's WFCardSeries
Monthly Noteholders' Statement (its section and column labels, as harmony's reader expects them);
the 424(b)s carry only the cover, summary lines and sentences ``wfcit_424b`` reads.

The printed outputs are worked here by hand arithmetic from the rules the documents state, not by
the engine, so a tie is a test of the engine and the builder:

* the series' floating share is its numerator (the tranches' Nominal Liquidation Amounts at the
  start of the month) over the principal receivables at the start of the month; in a month with an
  account addition the statement's share is on the day-weighted pool instead (as the trust prints
  it), which the engine cannot run, so that month's share figures break and are explained;
* the series' finance (recoveries inside it), principal and defaults are that share of the trust's;
* the servicing fee is 2% a year over 12 of the numerator; a fixed tranche's interest is its
  balance times its coupon over 12 (30/360);
* Class A requires 12.5% / 8.125% / 4.375% of itself in Classes B / C / D; Class B requires
  7.22222% / 3.88889%, and Class C 3.62694%, of the part of itself the classes above do not claim,
  on top of the claims passed down to it (the 424B's worked example).

    python tools/abs/cards/fixtures/synthetic.py <out-dir>
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import sys
from pathlib import Path
from typing import Dict, List

CIK = "1833494"
DATES = ["2025-01-15", "2025-02-18", "2025-03-17", "2025-04-15", "2025-05-15", "2025-06-16"]
#: (tranche, class, balance, coupon %, expected, legal final, closing, first payment)
TRANCHES = [
    ("2024-1", "A", 1_250_000_000.00, 4.94, "2027-02-16", "2029-02-15", "2024-03-01", "2024-04-15"),
    ("2024-2", "A", 1_000_000_000.00, 4.29, "2027-10-15", "2029-10-15", "2024-10-24", "2024-11-15"),
    ("2024-1", "B", 375_000_000.00, 5.27, "2027-02-16", "2029-02-15", None, None),
    ("2024-1", "C", 243_750_000.00, 5.81, "2027-02-16", "2029-02-15", None, None),
    ("2024-1", "D", 131_250_000.00, 7.51, "2027-02-16", "2029-02-15", None, None),
]
A_REQ = {"B": 12.5, "C": 8.125, "D": 4.375}
B_REQ = {"C": 7.22222, "D": 3.88889}
C_REQ = {"D": 3.62694}
SERVICING = 2.0
#: Month n's pool: principal receivables at the start, collections, finance (recoveries inside),
#: defaults, recoveries, interchange, and accounts added (principal) on the day given.
POOL = [
    dict(begin=6_400_000_000.00, pc=2_310_441_208.17, fin=81_552_310.44, da=12_310_220.18,
         rec=2_511_903.40, ic=44_120_118.25, added=0.0, added_day=0),
    dict(begin=6_431_220_118.55, pc=2_254_118_903.62, fin=78_903_118.71, da=13_018_441.09,
         rec=2_690_442.18, ic=40_888_201.03, added=0.0, added_day=0),
    dict(begin=6_402_118_550.31, pc=2_402_550_197.38, fin=83_118_022.65, da=12_884_090.57,
         rec=2_740_118.94, ic=45_203_903.18, added=0.0, added_day=0),
    dict(begin=6_455_903_117.07, pc=2_388_210_441.26, fin=82_441_903.20, da=12_551_840.66,
         rec=2_801_550.13, ic=44_903_118.40, added=0.0, added_day=0),
    dict(begin=6_480_118_903.44, pc=2_421_090_118.52, fin=84_009_118.27, da=12_118_903.21,
         rec=2_655_403.88, ic=46_118_009.92, added=0.0, added_day=0),
    # June 2025: accounts added on May 20 (the statement's share is on the day-weighted pool).
    dict(begin=6_501_441_203.17, pc=2_603_118_441.05, fin=88_441_903.55, da=12_903_118.40,
         rec=2_811_903.22, ic=48_903_441.19, added=900_000_000.00, added_day=20),
]
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


def money(v: float) -> str:
    return f"${v:,.2f}"


def pct(v: float, places: int = 2) -> str:
    return f"{v:.{places}f}%"


def long(d: str) -> str:
    x = dt.date.fromisoformat(d)
    return f"{MONTHS[x.month - 1]} {x.day}, {x.year}"


def slash(d: str) -> str:
    x = dt.date.fromisoformat(d)
    return f"{x.month:02d}/{x.day:02d}/{x.year}"


def name(t) -> str:
    return f"{t[1]}{t[0]}"


def required(tranches) -> Dict[str, Dict[str, float]]:
    """Each tranche's required subordinated amounts of the classes below it, by hand."""
    out: Dict[str, Dict[str, float]] = {}
    total = {k: sum(t[2] for t in tranches if t[1] == k) for k in "ABCD"}
    claim = {j: total["A"] * p / 100.0 for j, p in A_REQ.items()}
    for t in tranches:
        if t[1] == "A":
            out[name(t)] = {j: t[2] * p / 100.0 for j, p in A_REQ.items()}
    # Class B (one tranche each class here): the A claims on it are passed down, plus its own
    # percentage of the part of it the A notes do not claim.
    b_free = total["B"] - claim["B"]
    b_req = {j: claim[j] + B_REQ[j] / 100.0 * b_free for j in ("C", "D")}
    c_free = total["C"] - b_req["C"]
    c_req = {"D": b_req["D"] + C_REQ["D"] / 100.0 * c_free}
    for t in tranches:
        if t[1] == "B":
            out[name(t)] = {j: b_req[j] * t[2] / total["B"] for j in b_req}
        if t[1] == "C":
            out[name(t)] = {j: c_req[j] * t[2] / total["C"] for j in c_req}
    return out


def statement(n: int) -> str:
    """The n-th month's 10-D EX-99.1, as HTML."""
    date = DATES[n]
    p = POOL[n]
    d = dt.date.fromisoformat(date)
    pe = d.replace(day=1) - dt.timedelta(days=1)
    days = calendar.monthrange(pe.year, pe.month)[1]
    numerator = sum(t[2] for t in TRANCHES)
    end_pool = p["begin"] + p["added"] - p["pc"] - p["da"] + p["pc"] * 1.0035  # new receivables
    # The trust's average pool and the series' share: day-weighted where accounts were added.
    if p["added"]:
        held = p["added_day"] - 1
        pool_avg = (p["begin"] * held + (p["begin"] + p["added"]) * (days - held)) / days
    else:
        pool_avg = p["begin"]
    share = numerator / pool_avg
    s_fin, s_pc, s_da = p["fin"] * share, p["pc"] * share, p["da"] * share
    fee = numerator * SERVICING / 100.0 / 12.0
    interest = {name(t): t[2] * t[3] / 100.0 / 12.0 for t in TRANCHES}
    req = required(TRANCHES)
    avg_principal = (p["begin"] + end_pool) / 2.0
    gross_rate = round(p["da"] / avg_principal * 1200, 2)
    net = p["da"] - p["rec"]
    net_rate = round(net / avg_principal * 1200, 2)
    yld = round((s_fin + p["ic"]) / numerator * 1200, 2)
    inv_def = round(s_da / numerator * 1200, 2)
    port = round(yld - inv_def, 2)
    wac = round(sum(t[2] * t[3] for t in TRANCHES) / numerator, 2)
    base = round(wac + 0.75 + 1.25, 2)
    excess = round(port - base, 2)
    excess_q = excess
    transferor = end_pool - numerator
    dq = [round(end_pool * f, 2) for f in (0.0040, 0.0026, 0.0024, 0.0020, 0.0018, 0.0)]
    brk = '<div style="page-break-after: always"></div>'
    period = f"{MONTHS[pe.month - 1]} {pe.year}"

    def table(header: List[str], rows: List[List[str]]) -> str:
        out = "<table>"
        if header:
            out += "<tr>" + "".join(f"<td>{h}</td>" for h in header) + "</tr>"
        for r in rows:
            out += "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
        return out + "</table>"

    def by_class(cols) -> List[List[str]]:
        """Rows of tranches under each class's heading, then the class's total, then the total."""
        rows: List[List[str]] = []
        width = len(cols(TRANCHES[0]))
        for k in "ABCD":
            mine = [t for t in TRANCHES if t[1] == k]
            rows.append([f"Class {k}"] + [""] * width)
            for t in mine:
                rows.append([name(t)] + cols(t))
            rows.append(["Total"] + [money(sum(float(cols(t)[j].strip("$").replace(",", "")) for t in mine))
                                     if cols(mine[0])[j].startswith("$") else "" for j in range(width)])
        return rows

    head1 = ["Exhibit 99.1", "SYNTHETIC TEST FILING (made-up figures)", "WF Card Issuance Trust",
             "WFCardSeries Monthly Noteholders’ Statement", f"Monthly Period: {period}",
             "End of Monthly Period", long(pe.isoformat()), "Distribution Date", long(date),
             "Days in Interest Period", "30"]
    html = ["<html><body>"] + [f"<p>{x}</p>" for x in head1]
    html.append("<p>The following computations are prepared with respect to the Transfer Date and the performance of the Collateral during the related Monthly Period.</p>")
    html.append(table(["", "Beginning", "Ending"], [
        ["Principal Receivables", money(p["begin"]), money(end_pool)],
        ["Increase in Principal Receivables from Additional Accounts", "", money(p["added"])],
        ["Decrease in Principal Receivables due to Removed Accounts", "", money(0.0)],
        ["Average Principal Receivables", money(avg_principal), ""],
    ]))
    html.append(brk)
    html.append("<p>II. Transferor Interest</p>")
    html.append(table([], [["End of Monthly Period Transferor Interest", money(transferor)],
                           ["Seller’s Interest percentage", pct(transferor / numerator * 100)]]))
    html.append("<p>III. Collections and Allocations</p>")
    html.append(table(["", "Trust", "Series Allocation"], [
        ["Principal Receivables Collections", money(p["pc"]), money(s_pc)],
        ["Other Items", "", money(s_da)],
        ["Available Principal Amounts", "", money(s_pc + s_da)],
        ["Finance Charge Receivables Collections Excluding Interchange and Investment Earnings", money(p["fin"]), money(s_fin)],
        ["Discount Option Receivables Finance Charge Collections", money(0.0), money(0.0)],
        ["Interchange", money(p["ic"]), money(p["ic"])],
        ["Investment Earnings", money(0.0), money(0.0)],
        ["Available Funds", "", money(s_fin + p["ic"])],
        ["Default Amounts", money(p["da"]), money(s_da)],
        ["Servicer Interchange", "", money(numerator * 0.0075 / 12)],
        ["Net Servicing Fee", "", money(numerator * 0.0125 / 12)],
        ["Total Servicing Fee", money(fee * 1.9), money(fee)],
        ["Weighted Average Available Funds Allocation Amount", "", money(numerator)],
        ["Average Principal Investor Percentage", "", pct(share * 100, 4)],
        ["Average Floating Investor Percentage", "", pct(share * 100, 4)],
    ]))
    html.append(brk)
    html.append("<p>IV. End of Month Delinquencies</p>")
    labels = ["30 to 59 Days Delinquent", "60 to 89 Days Delinquent", "90 to 119 Days Delinquent",
              "120 to 149 Days Delinquent", "150 to 179 Days Delinquent", "180 or More Days Delinquent"]
    html.append(table(["", "Number of Accounts", "Percentage of Total Number of Accounts",
                       "Total Receivables", "Percentage of Total Receivables"],
                      [[lab, f"{1000 + 100 * i:,}", "0.10%", money(v), "0.20%"] for i, (lab, v) in enumerate(zip(labels, dq))]
                      + [["Total", "16,500", "0.40%", money(sum(dq)), "1.10%"]]))
    html.append("<p>V. Charge-Offs</p>")
    html.append(table([], [["Default Amounts", money(p["da"])], ["Less: Recovery Amounts", money(p["rec"])],
                           ["Net Charge-Offs", money(net)]]))
    html.append(table(["", f"{period} Monthly Period"], [["Gross Charge-Off Rate (6)", pct(gross_rate)],
                                                         ["Net Charge-Off Rate (7)", pct(net_rate)]]))
    html.append(brk)
    html.append("<p>VI. WFCardSeries Performance Data</p>")
    html.append(table(["", f"{period} Monthly Period"], [
        ["Yield (8)", pct(yld)], ["Less: Investor Default Amounts", pct(inv_def)],
        ["(a) Portfolio Yield", pct(port)], ["Weighted Average Interest Rates", pct(wac)],
        ["Plus: Servicer Interchange", pct(0.75)], ["Plus: Net Servicing Fee", pct(1.25)],
        ["(b) Base Rate", pct(base)], ["Excess Available Funds Percentage", pct(excess)],
        ["Quarterly Excess Available Funds Percentage", pct(excess_q)],
        ["Principal Payment Rate (9)", pct(p["pc"] / p["begin"] * 100)],
    ]))
    html.append("<p>VII. Information Regarding the Current Distribution to Noteholders</p>")
    vii_rows: List[List[str]] = []
    for k in "ABCD":
        mine = [t for t in TRANCHES if t[1] == k]
        vii_rows.append([f"Class {k}"] + [""] * 7)
        for t in mine:
            i = interest[name(t)]
            vii_rows.append([name(t), "Fixed", "N/A", "N/A", pct(t[3]), money(i), money(0.0), money(i)])
        tot = sum(interest[name(t)] for t in mine)
        vii_rows.append(["Total", "", "", "", "", money(tot), money(0.0), money(tot)])
    html.append(table(["Tranche", "Fixed/Floating", "Variable Index", "Variable Index Rate",
                       "Note Interest Rate", "Interest Distribution", "Principal Distribution",
                       "Total Distribution"], vii_rows))
    html.append(brk)
    html.append("<p>VIII. Information Regarding the Tranches of Notes of the WFCardSeries</p>")
    html.append("<p>A. Principal Amounts as of the Distribution Date</p>")
    a_rows: List[List[str]] = []
    for k in "ABCD":
        mine = [t for t in TRANCHES if t[1] == k]
        a_rows.append([f"Class {k}"] + [""] * 5)
        for t in mine:
            a_rows.append([name(t), money(t[2]), money(t[2]), money(t[2]), slash(t[4]), slash(t[5])])
        tot = sum(t[2] for t in mine)
        a_rows.append(["Total", money(tot), money(tot), money(tot), "", ""])
    html.append(table(["Tranche", "Initial Dollar Principal Amount", "Outstanding Dollar Principal Amount",
                       "Adjusted Outstanding Dollar Principal Amount", "Expected Principal Payment Date",
                       "Legal Final Maturity Date"], a_rows))
    html.append(brk)
    html.append("<p>B. Nominal Liquidation Amount</p>")
    html.append(table([
        "Tranche", "Beginning Nominal Liquidation Amount",
        "Increases from amounts withdrawn from the Principal Funding Sub-Account in respect of Prefunding Excess Amount",
        "Reimbursements of prior Nominal Liquidation Amount Deficits from WFCardSeries Available Funds",
        "Increase due to additional notes issued",
        "Reductions due to reallocations of WFCardSeries Available Principal Amounts",
        "Investor Charge-Offs", "Reductions due to amounts deposited to the Principal Funding Sub-Account",
        "Ending Nominal Liquidation Amount"],
        by_class(lambda t: [money(t[2])] + [money(0.0)] * 6 + [money(t[2])])))
    html.append(brk)
    html.append("<p>C. Interest Funding Sub-Accounts</p>")
    html.append(table([
        "Tranche", "Beginning balance Interest Funding Sub-Account Balances",
        "Note Interest accrued during the current Interest Period", "Previous shortfall of targeted deposit",
        "Targeted deposit", "Actual deposit on Transfer Date", "Amount withdrawn for distribution to Noteholders",
        "Other Withdrawals", "Interest Funding Sub-Account Earnings",
        "Ending balance Interest Funding Sub-Account Balances"],
        by_class(lambda t: [money(0.0), money(interest[name(t)]), money(0.0), money(interest[name(t)]),
                            money(interest[name(t)]), money(interest[name(t)]), money(0.0), money(0.0),
                            money(0.0)])))
    html.append(brk)
    html.append("<p>E. Principal Funding Sub-Accounts</p>")
    html.append(table([
        "Tranche", "Beginning balance Principal Funding Sub-Account Balances",
        "Previous shortfall of targeted deposit", "Targeted deposit", "Actual deposit on Transfer Date",
        "Amount withdrawn for distribution to Noteholders", "Other Withdrawals",
        "Principal Funding Sub-Account Earnings", "Ending balance Principal Funding Sub-Account Balances"],
        by_class(lambda t: [money(0.0)] * 8)))
    html.append("<p>F. Class C Reserve Sub-Accounts</p>")
    html.append(brk)
    html.append("<p>H. Class A Unused Subordinated Amount; Class A Usage of Class B, Class C, and Class D Subordinated Amounts</p>")
    a_list = [t for t in TRANCHES if t[1] == "A"]
    html.append(table(
        ["Tranche"] + [f"Class A Required Subordinated Amount of Class {j} Notes" for j in "BCD"]
        + [f"Class A Unused Subordinated Amount of Class {j} Notes" for j in "BCD"]
        + [f"Class A Cumulative Usage of Class {j} Subordinated Amount" for j in "BCD"],
        [[name(t)] + [money(req[name(t)][j]) for j in "BCD"] * 2 + [money(0.0)] * 3 for t in a_list]
        + [["Total"] + [money(sum(req[name(t)][j] for t in a_list)) for j in "BCD"] * 2 + [money(0.0)] * 3]))
    html.append("<p>I. Class B Unused Subordinated Amount; Class B Usage of Class C and Class D Subordinated Amounts</p>")
    b_list = [t for t in TRANCHES if t[1] == "B"]
    html.append(table(
        ["Tranche", "Class B Required Subordinated Amount of Class C Notes",
         "Class B Required Subordinated Amount of Class D Notes", "Class B Unused Subordinated Amount of Class C Notes",
         "Class B Unused Subordinated Amount of Class D Notes",
         "Class B Cumulative Usage of Class C Required Subordinated Amount",
         "Class B Cumulative Usage of Class D Required Subordinated Amount"],
        [[name(t)] + [money(req[name(t)][j]) for j in "CD"] * 2 + [money(0.0)] * 2 for t in b_list]))
    html.append(brk)
    html.append("<p>J. Class C Unused Subordinated Amount; Class C Usage of Class D Subordinated Amounts</p>")
    c_list = [t for t in TRANCHES if t[1] == "C"]
    html.append(table(
        ["Tranche", "Class C Required Subordinated Amount of Class D Notes",
         "Class C Unused Subordinated Amount of Class D Notes",
         "Class C Cumulative Usage of Class D Required Subordinated Amount"],
        [[name(t), money(req[name(t)]["D"]), money(req[name(t)]["D"]), money(0.0)] for t in c_list]))
    html.append("<p>Early Redemption Events</p><p>Is the amount of Excess Available Funds averaged over the three preceding Monthly Periods less than the Required Excess Available Funds? N</p>")
    html.append("</body></html>")
    return "\n".join(html)


def prospectus(t) -> str:
    """A Class A tranche's 424(b): the cover and the lines ``wfcit_424b`` reads, made up."""
    series, _, bal, coupon, expected, legal, closing, first = t
    cover = [
        "SYNTHETIC TEST FILING (made-up terms)", "WF Card Issuance Trust", "Issuing Entity",
        "WFCardSeries", f"Class A({series}) Notes", "Principal amount", f"${bal:,.0f}",
        "Interest rate", f"{coupon:.2f}% per year", "Interest payment dates",
        f"15th day of each month, beginning {long(first)}", "Expected principal payment date", long(expected),
        "Legal maturity date", long(legal), "Expected issuance date", long(closing),
        "The notes are secured by credit card receivables.",
    ]
    summary = [
        "Summary of Terms", "Interest Accrual Method:", "30/360", "Servicing Fee Rate:", "2.00%",
        "Required Subordinated Amount of Class B Notes:", "12.50%",
        "Required Subordinated Amount of Class C Notes:", "8.125%",
        "Required Subordinated Amount of Class D Notes:", "4.375%",
    ]
    prose = [
        "The Minimum Transferor Interest Percentage is 5% of the principal receivables.",
        "For the $75,000,000 of unencumbered Class B notes, the RSA of Class C notes is $5,416,665 "
        "(which is 7.22222% of $75,000,000) and the RSA of Class D notes is $2,916,667.50 (which is "
        "3.88889% of $75,000,000).",
        "For the $50,000,000 of unencumbered Class C notes, the RSA of Class D notes is $1,813,470 "
        "(which is 3.62694% of $50,000,000).",
        "Application of WFCardSeries Available Principal Amounts. On each Transfer Date the issuing "
        "entity will cause to be applied WFCardSeries Available Principal Amounts as follows:",
        "first, if WFCardSeries Available Funds are insufficient to make the full targeted deposit to the "
        "interest funding sub-account for any tranche of Class A notes, then from the Class D notes, the "
        "Class C notes and the Class B notes;",
        "second, if WFCardSeries Available Funds are insufficient to make the full targeted deposit to the "
        "interest funding sub-account for any tranche of Class B notes, then from the Class D notes and "
        "the Class C notes;",
        "third, if WFCardSeries Available Funds are insufficient to make the full targeted deposit to the "
        "interest funding sub-account for any tranche of Class C notes, then from the Class D notes;",
        "fourth, if WFCardSeries Available Funds are insufficient to pay the portion of the issuing entity "
        "servicing fee allocable to the Class A notes, then from the Class D, C and B notes;",
        "fifth, if WFCardSeries Available Funds are insufficient to pay the portion of the issuing entity "
        "servicing fee allocable to the Class B notes, then from the Class D and C notes;",
        "sixth, if WFCardSeries Available Funds are insufficient to pay the portion of the issuing entity "
        "servicing fee allocable to the Class C notes, then from the Class D notes;",
        "seventh, to make the targeted deposits to the principal funding sub-accounts;",
        "eighth, to be treated as Shared Excess Available Principal Amounts;",
        "ninth, to the issuing entity for reinvestment in the collateral.",
        "Reductions to the Nominal Liquidation Amount are described below.",
    ]
    brk = '<div style="page-break-after: always"></div>'
    return ("<html><body>" + "".join(f"<p>{x}</p>" for x in cover) + brk
            + "".join(f"<p>{x}</p>" for x in summary) + brk
            + "".join(f"<p>{x}</p>" for x in prose) + "</body></html>")


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    index = {"statements": [], "prospectuses": []}
    for n, date in enumerate(DATES):
        f = out / f"wfcit_10d_{date}.htm"
        f.write_text(statement(n))
        index["statements"].append({"date": date, "file": f.name})
    for t in TRANCHES:
        if t[1] == "A":
            f = out / f"wfcit_424b_A{t[0]}.htm"
            f.write_text(prospectus(t))
            index["prospectuses"].append({"series": f"A({t[0]})", "file": f.name})
    (out / "index.json").write_text(json.dumps(index, indent=1))
    print(f"wrote {len(DATES)} statements and {len(index['prospectuses'])} prospectuses to {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/cards/synthetic"))
