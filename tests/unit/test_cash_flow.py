from datetime import datetime, timedelta, timezone

import pandas as pd

from webapp.ai_coach import build_aggregate
from webapp.assistant import cash_flow_summary
from webapp.cash_flow import cash_flow

_RECENT = (datetime.now(tz=timezone.utc) - timedelta(days=3)).date().isoformat()
_ROWS = [
    {"date": _RECENT, "description": "SALARY", "amount": 5000.0, "category": "Income"},
    {"date": _RECENT, "description": "UNIQLO", "amount": -300.0, "category": "Shopping"},
    {"date": _RECENT, "description": "UNIQLO REFUND", "amount": 50.0, "category": "Shopping"},
    {"date": _RECENT, "description": "TO SAVINGS", "amount": -9000.0, "category": "Transfer"},
    {"date": _RECENT, "description": "FROM CURRENT", "amount": 9000.0, "category": "Transfer"},
]


def test_rule_transfers_are_nothing_only_income_rows_are_income_other_money_in_reduces_spending():
    assert cash_flow(-9000.0, "Transfer") == (0.0, 0.0)
    assert cash_flow(5000.0, " income ") == (5000.0, 0.0)
    assert cash_flow(-300.0, "Shopping") == (0.0, 300.0)
    assert cash_flow(50.0, "Shopping") == (0.0, -50.0)


def test_ai_review_totals_follow_the_rule():
    out = build_aggregate(pd.DataFrame(_ROWS), range_days=30)

    assert (out["income"], out["spend"], out["net"]) == (5000.0, 250.0, 4750.0)
    assert out["savings_rate_pct"] == 95.0
    assert [(c["category"], c["total"]) for c in out["by_category"]] == [("Shopping", 250.0)]
    assert [m["merchant"] for m in out["top_merchants"]] == ["UNIQLO"]


def test_assistant_totals_follow_the_rule():
    out = cash_flow_summary(_ROWS)

    assert (out["income"], out["spend"]) == (5000.0, 250.0)
    assert {g["key"]: g["spend"] for g in out["groups"]} == {"Shopping": 250.0, "Income": 0.0}
