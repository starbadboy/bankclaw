"""Revolut account statements.

monopoly-core has no Revolut bank and its generic parser cannot read the layout, so these are parsed here:

    Date          Description                         Money out    Money in     Balance
    Nov 1, 2026   Grab                                  S$58.40                S$355.79
                  To: Grab* A-abc123, Singapore
                  Card: 123456******0000
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from monopoly.constants import Direction
from monopoly.statements import Transaction

BANK_NAME = "Revolut"

_MONEY = r"\S*?(?P<{name}>\d[\d,]*\.\d{{2}})"
_HEADER = re.compile(r"Date\s+Description\s+Money out\s+Money in\s+Balance")
_ROW = re.compile(
    r"^\s*(?P<date>[A-Z][a-z]{2} \d{1,2}, \d{4})\s+(?P<title>.+?)\s{2,}"
    + _MONEY.format(name="amount")
    + r"\s+"
    + _MONEY.format(name="balance")
    + r"\s*$"
)
# Who the money went to or came from. "Card:", "Fee:" and exchange-rate lines are left out.
_DETAIL = re.compile(r"^\s*((?:To|From|Reference): .+?)\s*$")
_TOTAL = re.compile(
    r"^\s*Total\s+"
    + r"\s+".join(_MONEY.format(name=name) for name in ("opening", "money_out", "money_in", "closing"))
    + r"\s*$"
)


@dataclass(frozen=True)
class RevolutStatement:
    transactions: list[Transaction]
    # None when the statement has no summary row to reconcile against
    totals_match: bool | None


def is_revolut_statement(text: str) -> bool:
    return "Revolut" in text and _HEADER.search(text) is not None


def _number(text: str) -> float:
    return float(text.replace(",", ""))


def parse_revolut_statement(pages: list[list[str]]) -> RevolutStatement:
    """Read every transaction row; `pages` holds each page's layout-preserved text lines."""
    rows: list[dict] = []
    totals: tuple[float, float] | None = None

    for lines in pages:
        # Amounts are right-aligned under their heading, and each page has its own column positions.
        money_out_end = money_in_end = None
        for line in lines:
            if total := _TOTAL.match(line):
                totals = (_number(total["money_out"]), _number(total["money_in"]))
            if _HEADER.search(line):
                money_out_end = line.index("Money out") + len("Money out")
                money_in_end = line.index("Money in") + len("Money in")
            elif money_out_end is None:
                continue
            elif row := _ROW.match(line):
                amount_end = row.end("amount")
                is_money_in = abs(amount_end - money_in_end) < abs(amount_end - money_out_end)
                rows.append({
                    "date": datetime.strptime(row["date"], "%b %d, %Y").date().isoformat(),  # noqa: DTZ007
                    "description": row["title"],
                    "amount": _number(row["amount"]),
                    "direction": Direction.CREDIT if is_money_in else Direction.DEBIT,
                })
            elif rows and (detail := _DETAIL.match(line)):
                rows[-1] = {**rows[-1], "description": f"{rows[-1]['description']} {detail[1]}"}

    transactions = [
        Transaction(
            transaction_date=row["date"],
            description=row["description"],
            amount=row["amount"],
            direction=row["direction"],  # the model signs the amount: debits negative, credits positive
        )
        for row in rows
    ]
    return RevolutStatement(transactions=transactions, totals_match=_totals_match(transactions, totals))


def _totals_match(transactions: list[Transaction], totals: tuple[float, float] | None) -> bool | None:
    if totals is None:
        return None
    money_out = -sum(tx.amount for tx in transactions if tx.amount < 0)
    money_in = sum(tx.amount for tx in transactions if tx.amount > 0)
    return (round(money_out, 2), round(money_in, 2)) == totals
