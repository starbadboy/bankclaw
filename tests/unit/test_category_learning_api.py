import asyncio
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient

from webapp.api import _current_user, app, patch_transaction_category

USER = "owner@example.com"
TX = {"date": "2026-01-02", "description": "SHENG SIONG SUPERMARKE", "amount": -12.5, "bank": "Dbs"}


class _JsonRequest:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


def _patch_category(**memory_kwargs):
    with (
        patch("webapp.api._MONGO", True),
        patch("webapp.api.update_transaction_category", return_value=1),
        patch("webapp.api.save_category_memory", **memory_kwargs) as save_memory,
    ):
        out = asyncio.run(patch_transaction_category(_JsonRequest({"transaction": TX, "category": "Groceries"}), user=USER))
    return out, save_memory


def test_manual_category_edit_is_remembered_as_manual():
    out, save_memory = _patch_category()

    assert out == {"modified": 1}
    memory_df = save_memory.call_args.args[0]
    assert memory_df.to_dict("records") == [{"description": TX["description"], "category": "Groceries"}]
    assert save_memory.call_args.kwargs == {"user_email": USER, "source": "manual"}


def test_manual_category_edit_survives_memory_failure():
    out, _ = _patch_category(side_effect=RuntimeError("memory unavailable"))

    assert out == {"modified": 1}


def test_import_offers_the_users_custom_categories():
    categories = ["Transport", "Groceries", "Other"]
    fixture = Path(__file__).parents[1] / "fixtures" / "example_statement.pdf"

    def categorize(df, **_kwargs):
        return df.assign(category="Groceries")

    with (
        patch.dict(app.dependency_overrides, {_current_user: lambda: USER}),
        patch("webapp.api._MONGO", True),
        patch("webapp.api.get_effective_categories", return_value=categories) as effective,
        patch("webapp.api.ensure_main_profile", return_value={"id": "main"}),
        patch("webapp.api.save_transactions", return_value=1) as save,
        patch("webapp.api.save_category_memory"),
        patch("webapp.categorizer.categorize_transactions", side_effect=categorize) as categorizer,
        TestClient(app) as browser_api,
    ):
        response = browser_api.post(
            "/api/import",
            files={"files": (fixture.name, fixture.read_bytes(), "application/pdf")},
            data={"categorize": "true"},
        )

    assert response.status_code == 200
    effective.assert_called_once_with(USER)
    assert categorizer.call_args.kwargs == {"user_email": USER, "allowed_categories": categories}
    assert isinstance(categorizer.call_args.args[0], pd.DataFrame)
    # identical rows of one statement are numbered so saving keeps them apart
    assert "seq" in save.call_args.args[0].columns
