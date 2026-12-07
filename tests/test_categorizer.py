from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from webapp.categorizer import VALID_CATEGORIES, categorize_transactions, merchant_key
from webapp.repository import normalize_description


def make_response(*categories, start=0):
    return SimpleNamespace(choices={
        f"transaction_{start + idx}": SimpleNamespace(choice=category)
        for idx, category in enumerate(categories)
    })


def make_df():
    return pd.DataFrame([
        {"date": "2024-01-15", "description": "GRAB TAXI", "amount": -12.50, "bank": "DBS"},
        {"date": "2024-01-16", "description": "NTUC FAIRPRICE", "amount": -45.30, "bank": "DBS"},
    ])


def test_categorize_raises_when_no_api_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    df = make_df()
    with pytest.raises(ValueError, match="TYPESAFE_API_KEY"):
        categorize_transactions(df)


def test_categorize_returns_df_with_category_column(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = make_df()

    mock_completion = make_response('Transport', 'Food & Dining')

    with patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df)

    assert "category" in result.columns
    assert list(result["category"]) == ["Transport", "Food & Dining"]


def test_invalid_category_falls_back_to_other(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = make_df()

    mock_completion = make_response('INVALID_CATEGORY', 'Food & Dining')

    with patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df)

    assert result.iloc[0]["category"] == "Other"


def test_valid_categories_list():
    assert "Food & Dining" in VALID_CATEGORIES
    assert "Transport" in VALID_CATEGORIES
    assert "Other" in VALID_CATEGORIES
    assert len(VALID_CATEGORIES) == 10


def test_categorize_processes_in_batches_and_preserves_order(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "GRAB TAXI", "amount": -12.50, "bank": "DBS"},
        {"date": "2024-01-16", "description": "NTUC FAIRPRICE", "amount": -45.30, "bank": "DBS"},
        {"date": "2024-01-17", "description": "SP GROUP", "amount": -90.00, "bank": "DBS"},
    ])

    first_completion = make_response("Transport", "Food & Dining")
    second_completion = make_response("Utilities", start=2)

    with patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.side_effect = [first_completion, second_completion]
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df, batch_size=2)

    assert list(result["category"]) == ["Transport", "Food & Dining", "Utilities"]
    assert mock_client.system_one.call_count == 2


def test_categorize_reuses_exact_category_memory_without_ai(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "GRAB TAXI", "amount": -12.50, "bank": "DBS"},
    ])
    memory_df = pd.DataFrame([
        {
            "normalized_description": "grab taxi",
            "last_raw_description": "GRAB TAXI",
            "category": "Transport",
            "source": "manual",
            "updated_at": "2026-03-05T00:00:00Z",
        }
    ])

    with patch("webapp.categorizer.get_category_memory", return_value=memory_df), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        result = categorize_transactions(df, user_email="user@example.com")

    assert list(result["category"]) == ["Transport"]
    MockTypeSafeClient.assert_not_called()


def test_categorize_reuses_similar_category_memory_above_threshold(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "GRAB TAXI SINGAPORE", "amount": -12.50, "bank": "DBS"},
    ])
    memory_df = pd.DataFrame([
        {
            "normalized_description": "grab taxi singapore pte ltd",
            "last_raw_description": "GRAB TAXI SINGAPORE PTE LTD",
            "category": "Transport",
            "source": "manual",
            "updated_at": "2026-03-05T00:00:00Z",
        }
    ])

    with patch("webapp.categorizer.get_category_memory", return_value=memory_df), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        result = categorize_transactions(df, user_email="user@example.com")

    assert list(result["category"]) == ["Transport"]
    MockTypeSafeClient.assert_not_called()


def test_categorize_uses_ai_only_for_rows_without_memory_match(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "GRAB TAXI", "amount": -12.50, "bank": "DBS"},
        {"date": "2024-01-16", "description": "NTUC FAIRPRICE", "amount": -45.30, "bank": "DBS"},
    ])
    memory_df = pd.DataFrame([
        {
            "normalized_description": "grab taxi",
            "last_raw_description": "GRAB TAXI",
            "category": "Transport",
            "source": "manual",
            "updated_at": "2026-03-05T00:00:00Z",
        }
    ])

    mock_completion = make_response('Food & Dining', start=1)

    with patch("webapp.categorizer.get_category_memory", return_value=memory_df), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df, user_email="user@example.com")

    assert list(result["category"]) == ["Transport", "Food & Dining"]
    assert mock_client.system_one.call_count == 1


def test_categorize_falls_back_to_ai_when_memory_lookup_fails(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "GRAB TAXI", "amount": -12.50, "bank": "DBS"},
    ])

    mock_completion = make_response('Transport')

    with patch("webapp.categorizer.get_category_memory", side_effect=RuntimeError("db unavailable")), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df, user_email="user@example.com")

    assert list(result["category"]) == ["Transport"]
    mock_client.system_one.assert_called_once()


def test_categorize_does_not_reuse_memory_for_different_short_merchant_name(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "GRAB PAY", "amount": -12.50, "bank": "DBS"},
    ])
    memory_df = pd.DataFrame([
        {
            "normalized_description": "grab taxi",
            "last_raw_description": "GRAB TAXI",
            "category": "Transport",
            "source": "manual",
            "updated_at": "2026-03-05T00:00:00Z",
        }
    ])

    mock_completion = make_response('Transfer')

    with patch("webapp.categorizer.get_category_memory", return_value=memory_df), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df, user_email="user@example.com")

    assert list(result["category"]) == ["Transfer"]
    mock_client.system_one.assert_called_once()


def test_categorize_does_not_reuse_memory_for_generic_payment_wording(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "FAST PAYMENT TO BOB", "amount": -12.50, "bank": "DBS"},
    ])
    memory_df = pd.DataFrame([
        {
            "normalized_description": "fast payment to alice",
            "last_raw_description": "FAST PAYMENT TO ALICE",
            "category": "Transfer",
            "source": "manual",
            "updated_at": "2026-03-05T00:00:00Z",
        }
    ])

    mock_completion = make_response('Other')

    with patch("webapp.categorizer.get_category_memory", return_value=memory_df), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df, user_email="user@example.com")

    assert list(result["category"]) == ["Other"]
    mock_client.system_one.assert_called_once()


def test_categorize_uses_allowed_categories_for_choices_and_output_validation(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "DOG GROOMER", "amount": -45.00, "bank": "DBS"},
    ])
    allowed_categories = ["Transport", "Pet Care", "Other"]

    mock_completion = make_response('Pet Care')

    with patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(df, allowed_categories=allowed_categories)

    assert list(result["category"]) == ["Pet Care"]
    question = mock_client.system_one.call_args.kwargs["questions"]["transaction_0"]
    assert set(question.criteria) == set(allowed_categories)


def test_categorize_ignores_memory_category_not_in_allowed_categories(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "DOG GROOMER", "amount": -45.00, "bank": "DBS"},
    ])
    memory_df = pd.DataFrame([
        {
            "normalized_description": "dog groomer",
            "last_raw_description": "DOG GROOMER",
            "category": "Archived Category",
            "source": "manual",
            "updated_at": "2026-03-05T00:00:00Z",
        }
    ])

    mock_completion = make_response('Other')

    with patch("webapp.categorizer.get_category_memory", return_value=memory_df), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = mock_completion
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client

        result = categorize_transactions(
            df,
            user_email="user@example.com",
            allowed_categories=["Transport", "Other"],
        )

    assert list(result["category"]) == ["Other"]
    mock_client.system_one.assert_called_once()


def test_categorize_requires_other_in_allowed_categories(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    df = pd.DataFrame([
        {"date": "2024-01-15", "description": "DOG GROOMER", "amount": -45.00, "bank": "DBS"},
    ])

    with pytest.raises(ValueError, match="allowed_categories must include 'Other'"):
        categorize_transactions(df, allowed_categories=["Transport", "Pet Care"])


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Debit Card transaction LAZADA SG SINGAPORE SGP 09FEB 1111-2222-3333-4444 000002064909493", "lazada"),
        ("Misc DR-Debit Card 26 SEP 0133 6358505 Lazada SG SINGAPORE SG", "lazada"),
        ("DEBIT PURCHASE 24/02/26 xx-1234 Tesla Motors Singapore S", "tesla motors"),
        ("DEBIT PURCHASE 11/08/27 xx-1234 Tesla Motors Singapore S", "tesla motors"),
        ("KOUFU PTE LTD Singapore Ref No. : 75420896143109170702205", "koufu"),
        ("NETS QR 69706501 NETS QR PURCHASE HE LIN 1", "he lin"),
        ("FAST PAYMENT via PayNow-UEN to Qashier-560 MACP OTHR-qsb-sqr-sg-382501193 139", "qashier macp qsb sqr"),
        ("Inward DR - GIRO TAXS S1234567H IRAS Income Tax", "taxs iras income tax"),
        (
            "Debit Card transaction SHENG SIONG SUPERMARKE SI SGP 31MAR SG40020000876 (08/2014) "
            "DBS Co. Reg. No. 196800306E GST Reg No: MR-8500180-3 / POSB Biz Reg No. 52880148A",
            "sheng siong supermarke",
        ),
        ("Interest Earned", "interest earned"),
        ("Funds Transfer", ""),
    ],
)
def test_merchant_key_strips_dates_cards_references_and_boilerplate(description, expected):
    assert merchant_key(description) == expected


def _memory(*rows):
    return pd.DataFrame([
        {
            "normalized_description": normalize_description(description),
            "last_raw_description": description,
            "category": category,
            "source": source,
            "updated_at": f"2026-03-{idx + 1:02d}T00:00:00Z",
        }
        for idx, (description, category, source) in enumerate(rows)
    ])


def _categorize_from_memory(description, memory_df, **kwargs):
    df = pd.DataFrame([{"date": "2024-01-15", "description": description, "amount": -12.50, "bank": "DBS"}])
    with patch("webapp.categorizer.get_category_memory", return_value=memory_df), \
         patch("webapp.categorizer.TypeSafeClient") as MockTypeSafeClient:
        mock_client = MagicMock()
        mock_client.system_one.return_value = make_response("Other")
        MockTypeSafeClient.return_value.__enter__.return_value = mock_client
        result = categorize_transactions(df, user_email="user@example.com", **kwargs)
    return result["category"].iloc[0], mock_client.system_one.call_count


def test_categorize_matches_same_merchant_on_a_different_date_and_card(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    memory_df = _memory(("DEBIT PURCHASE 24/02/26 xx-1234 Tesla Motors Singapore S", "Transport", "manual"))

    category, ai_calls = _categorize_from_memory("DEBIT PURCHASE 03/11/27 xx-9999 Tesla Motors Singapore S", memory_df)

    assert (category, ai_calls) == ("Transport", 0)


def test_categorize_does_not_match_a_different_merchant_sharing_boilerplate(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    memory_df = _memory(
        ("Debit Card transaction CHAGEE SINGAPORE SGP 05FEB 1111-2222-3333-4444 000002064909493", "Food & Dining", "manual")
    )

    category, ai_calls = _categorize_from_memory(
        "Debit Card transaction LAZADA SG SINGAPORE SGP 05FEB 1111-2222-3333-4444 000002064909777", memory_df
    )

    assert (category, ai_calls) == ("Other", 1)


def test_categorize_prefers_manual_memory_over_more_numerous_auto_guesses(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    memory_df = _memory(
        ("DEBIT PURCHASE 01/02/26 xx-1234 Tesla Motors Singapore S", "Transport", "manual"),
        ("DEBIT PURCHASE 02/02/26 xx-1234 Tesla Motors Singapore S", "Shopping", "auto"),
        ("DEBIT PURCHASE 03/02/26 xx-1234 Tesla Motors Singapore S", "Shopping", "auto"),
    )

    category, _ = _categorize_from_memory("DEBIT PURCHASE 09/09/26 xx-1234 Tesla Motors Singapore S", memory_df)

    assert category == "Transport"


def test_categorize_uses_majority_then_most_recent_memory_for_a_merchant(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    majority = _memory(
        ("KOUFU PTE LTD Singapore Ref No. : 111", "Food & Dining", "auto"),
        ("KOUFU PTE LTD Singapore Ref No. : 222", "Food & Dining", "auto"),
        ("KOUFU PTE LTD Singapore Ref No. : 333", "Shopping", "auto"),
    )
    tie = _memory(
        ("KOUFU PTE LTD Singapore Ref No. : 111", "Food & Dining", "auto"),
        ("KOUFU PTE LTD Singapore Ref No. : 333", "Shopping", "auto"),
    )

    assert _categorize_from_memory("KOUFU PTE LTD Singapore Ref No. : 999", majority)[0] == "Food & Dining"
    assert _categorize_from_memory("KOUFU PTE LTD Singapore Ref No. : 999", tie)[0] == "Shopping"


def test_categorize_matches_description_without_a_merchant_only_exactly(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    memory_df = _memory(("Funds Transfer", "Transfer", "manual"))

    assert _categorize_from_memory("Funds Transfer", memory_df) == ("Transfer", 0)
    assert _categorize_from_memory("Funds Trf - FAST PIB2510177880736291", memory_df) == ("Other", 1)
