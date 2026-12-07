from datetime import date
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from webapp.repository import (
    archive_custom_category,
    delete_transactions,
    get_category_memory,
    get_custom_categories,
    get_transactions_by_date_range,
    save_category_memory,
    save_custom_category,
    save_transactions,
    update_transaction_category,
    with_occurrence_seq,
)
from webapp.user_repository import authenticate_user, create_user


def _sample_df():
    return pd.DataFrame([
        {
            "date": date(2024, 1, 10),
            "description": "Salary",
            "amount": 5000.0,
            "bank": "DBS",
            "category": "Income",
        }
    ])


def test_create_user_inserts_new_user_document():
    mock_users = MagicMock()
    mock_users.find_one.return_value = None
    mock_db = {"users": mock_users}

    with patch("webapp.user_repository.get_db", return_value=mock_db):
        created = create_user("user@example.com", "hashed-password")

    assert created is True
    args, _ = mock_users.insert_one.call_args
    assert args[0]["email"] == "user@example.com"
    assert args[0]["password_hash"] == "hashed-password"


def test_authenticate_user_returns_document_for_existing_user():
    mock_users = MagicMock()
    mock_users.find_one.return_value = {"email": "user@example.com", "password_hash": "stored_hash_value"}
    mock_db = {"users": mock_users}

    with patch("webapp.user_repository.get_db", return_value=mock_db):
        user = authenticate_user("user@example.com")

    assert user is not None
    assert user["email"] == "user@example.com"


def test_save_and_read_transactions_are_user_scoped():
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection
    mock_collection.find.return_value = [
        {
            "user_email": "u@example.com",
            "date": "2024-01-10",
            "description": "Salary",
            "amount": 5000.0,
            "bank": "DBS",
            "category": "Income",
            "saved_at": "2026-03-05T00:00:00Z",
        }
    ]

    with patch("webapp.repository.get_db", return_value=mock_db):
        saved_count = save_transactions(_sample_df(), user_email="u@example.com")
        loaded = get_transactions_by_date_range(
            "2024-01-01",
            "2024-01-31",
            user_email="u@example.com",
        )

    assert saved_count == 1
    upsert_filter = mock_collection.bulk_write.call_args_list[0].args[0][0]._filter
    assert upsert_filter["user_email"] == "u@example.com"

    find_filter = mock_collection.find.call_args[0][0]
    assert find_filter["user_email"] == "u@example.com"
    assert not loaded.empty


def test_save_transactions_creates_unique_compound_index():
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection

    with patch("webapp.repository.get_db", return_value=mock_db):
        save_transactions(_sample_df(), user_email="u@example.com")

    index_spec = mock_collection.create_index.call_args[0][0]
    index_kwargs = mock_collection.create_index.call_args[1]
    assert ("user_email", 1) in index_spec
    assert ("description", 1) in index_spec
    assert ("amount", 1) in index_spec
    assert index_kwargs["unique"] is True


def test_delete_transactions_uses_user_scoped_filter():
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection
    mock_collection.delete_one.return_value.deleted_count = 1

    delete_df = pd.DataFrame([
        {
            "date": "2024-01-10",
            "description": "Salary",
            "amount": 5000.0,
            "bank": "DBS",
        }
    ])

    with patch("webapp.repository.get_db", return_value=mock_db):
        deleted_count = delete_transactions(delete_df, user_email="u@example.com")

    assert deleted_count == 1
    delete_filter = mock_collection.delete_one.call_args[0][0]
    assert delete_filter["user_email"] == "u@example.com"
    assert delete_filter["description"] == "Salary"


def test_save_category_memory_upserts_user_scoped_normalized_records():
    memory_df = pd.DataFrame([
        {
            "description": "GRAB TAXI",
            "category": "Transport",
        }
    ])
    mock_collection = MagicMock()
    mock_db = MagicMock()

    def _get_collection(name):  # noqa: ANN001
        return mock_collection

    mock_db.__getitem__.side_effect = _get_collection

    with patch("webapp.repository.get_db", return_value=mock_db):
        saved_count = save_category_memory(memory_df, user_email="u@example.com", source="manual")

    assert saved_count == 1
    index_spec = mock_collection.create_index.call_args_list[0][0][0]
    assert ("user_email", 1) in index_spec
    assert ("normalized_description", 1) in index_spec
    operation = mock_collection.bulk_write.call_args.args[0][0]
    assert operation._filter["user_email"] == "u@example.com"
    assert operation._filter["normalized_description"] == "grab taxi"
    assert operation._doc["$set"]["category"] == "Transport"
    assert operation._doc["$set"]["source"] == "manual"


def test_get_category_memory_returns_user_scoped_records():
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection
    mock_collection.find.return_value = [
        {
            "user_email": "u@example.com",
            "normalized_description": "grab taxi",
            "last_raw_description": "GRAB TAXI",
            "category": "Transport",
            "source": "manual",
            "updated_at": "2026-03-05T00:00:00Z",
        }
    ]

    with patch("webapp.repository.get_db", return_value=mock_db):
        result = get_category_memory(user_email="u@example.com")

    assert isinstance(result, pd.DataFrame)
    assert len(result) == 1
    assert result.iloc[0]["category"] == "Transport"
    find_filter = mock_collection.find.call_args.args[0]
    assert find_filter["user_email"] == "u@example.com"


def test_save_category_memory_deduplicates_same_normalized_description():
    memory_df = pd.DataFrame([
        {
            "description": "GRAB-TAXI",
            "category": "Transport",
        },
        {
            "description": "GRAB TAXI",
            "category": "Other",
        },
    ])
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection

    with patch("webapp.repository.get_db", return_value=mock_db):
        saved_count = save_category_memory(memory_df, user_email="u@example.com", source="manual")

    assert saved_count == 1
    operations = mock_collection.bulk_write.call_args.args[0]
    assert len(operations) == 1
    assert operations[0]._filter["normalized_description"] == "grab taxi"
    assert operations[0]._doc["$set"]["category"] == "Other"


def test_save_custom_category_upserts_user_scoped_normalized_record():
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection

    with patch("webapp.repository.get_db", return_value=mock_db):
        saved_count = save_custom_category(" Pet Care ", user_email="u@example.com")

    assert saved_count == 1
    first_index = mock_collection.create_index.call_args_list[0]
    second_index = mock_collection.create_index.call_args_list[1]
    assert ("user_email", 1) in first_index.args[0]
    assert ("normalized_name", 1) in first_index.args[0]
    assert first_index.kwargs["unique"] is True
    assert ("updated_at", 1) in second_index.args[0]

    operation = mock_collection.bulk_write.call_args.args[0][0]
    assert operation._filter == {
        "user_email": "u@example.com",
        "normalized_name": "pet care",
    }
    assert operation._doc["$set"]["name"] == "Pet Care"
    assert operation._doc["$set"]["is_active"] is True
    assert "created_at" in operation._doc["$setOnInsert"]


def test_get_custom_categories_returns_user_scoped_records():
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection
    mock_collection.find.return_value = [
        {
            "user_email": "u@example.com",
            "name": "Pet Care",
            "normalized_name": "pet care",
            "is_active": True,
            "created_at": "2026-03-10T00:00:00Z",
            "updated_at": "2026-03-10T00:00:00Z",
        }
    ]

    with patch("webapp.repository.get_db", return_value=mock_db):
        result = get_custom_categories(user_email="u@example.com")

    assert isinstance(result, pd.DataFrame)
    assert len(result) == 1
    assert result.iloc[0]["name"] == "Pet Care"
    find_filter = mock_collection.find.call_args.args[0]
    assert find_filter["user_email"] == "u@example.com"
    assert find_filter["is_active"] is True


def test_archive_custom_category_marks_matching_record_inactive():
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection
    mock_collection.update_one.return_value.modified_count = 1

    with patch("webapp.repository.get_db", return_value=mock_db):
        archived_count = archive_custom_category("Pet Care", user_email="u@example.com")

    assert archived_count == 1
    archive_filter = mock_collection.update_one.call_args.args[0]
    assert archive_filter == {
        "user_email": "u@example.com",
        "normalized_name": "pet care",
    }
    archive_update = mock_collection.update_one.call_args.args[1]
    assert archive_update["$set"]["is_active"] is False


def test_archived_custom_categories_are_excluded_from_default_reads():
    docs = []

    class FakeCollection:
        def create_index(self, *args, **kwargs):  # noqa: ANN002, ANN003
            return None

        def bulk_write(self, operations, ordered=False):  # noqa: ANN001, FBT002
            del ordered
            for operation in operations:
                document = {
                    **operation._filter,
                    **operation._doc["$setOnInsert"],
                    **operation._doc["$set"],
                }
                docs.append(document)

        def update_one(self, filter_doc, update_doc):  # noqa: ANN001
            modified_count = 0
            for document in docs:
                if all(document.get(key) == value for key, value in filter_doc.items()):
                    document.update(update_doc["$set"])
                    modified_count = 1
                    break

            result = MagicMock()
            result.modified_count = modified_count
            return result

        def find(self, filter_doc, projection, sort=None):  # noqa: ANN001
            del projection, sort
            return [
                dict(document)
                for document in docs
                if all(document.get(key) == value for key, value in filter_doc.items())
            ]

    mock_db = MagicMock()
    mock_db.__getitem__.return_value = FakeCollection()

    with patch("webapp.repository.get_db", return_value=mock_db):
        save_custom_category("Pet Care", user_email="u@example.com")
        archive_custom_category("Pet Care", user_email="u@example.com")
        active_result = get_custom_categories(user_email="u@example.com")
        all_result = get_custom_categories(user_email="u@example.com", include_inactive=True)

    assert active_result.empty
    assert len(all_result) == 1
    assert not bool(all_result.iloc[0]["is_active"])


@pytest.mark.parametrize("name", [None, 123, "", "   "])
def test_save_custom_category_rejects_invalid_names(name):
    with pytest.raises(ValueError):
        save_custom_category(name, user_email="u@example.com")


@pytest.mark.parametrize("name", [None, 123, "", "   "])
def test_archive_custom_category_rejects_invalid_names(name):
    with pytest.raises(ValueError):
        archive_custom_category(name, user_email="u@example.com")


def _memory_collection(manual_keys=()):
    collection = MagicMock()
    collection.find.return_value = [{"normalized_description": key} for key in manual_keys]
    db = MagicMock()
    db.__getitem__.return_value = collection
    return collection, db


def test_save_category_memory_auto_does_not_store_other():
    memory_df = pd.DataFrame([
        {"description": "GRAB TAXI", "category": "Transport"},
        {"description": "MYSTERY SHOP", "category": "Other"},
    ])
    collection, db = _memory_collection()

    with patch("webapp.repository.get_db", return_value=db):
        saved_count = save_category_memory(memory_df, user_email="u@example.com", source="auto")

    assert saved_count == 1
    operations = collection.bulk_write.call_args.args[0]
    assert [op._filter["normalized_description"] for op in operations] == ["grab taxi"]


def test_save_category_memory_auto_does_not_overwrite_manual_rows():
    memory_df = pd.DataFrame([
        {"description": "GRAB TAXI", "category": "Food & Dining"},
        {"description": "NTUC FAIRPRICE", "category": "Shopping"},
    ])
    collection, db = _memory_collection(manual_keys=["grab taxi"])

    with patch("webapp.repository.get_db", return_value=db):
        saved_count = save_category_memory(memory_df, user_email="u@example.com", source="auto")

    assert saved_count == 1
    operations = collection.bulk_write.call_args.args[0]
    assert [op._filter["normalized_description"] for op in operations] == ["ntuc fairprice"]
    manual_filter = collection.find.call_args.args[0]
    assert manual_filter["user_email"] == "u@example.com"
    assert manual_filter["source"] == "manual"


def _two_identical_topups():
    return pd.DataFrame([
        {"date": "2026-09-04", "description": "Deposit", "amount": 500.0, "bank": "Revolut", "category": "Transfer"},
        {"date": "2026-09-04", "description": "Coffee", "amount": -5.0, "bank": "Revolut", "category": "Food & Dining"},
        {"date": "2026-09-04", "description": "Deposit", "amount": 500.0, "bank": "Revolut", "category": "Transfer"},
    ])


def _saved_operations(df):
    collection, db = _memory_collection()
    with patch("webapp.repository.get_db", return_value=db):
        save_transactions(df, user_email="u@example.com")
    return collection, collection.bulk_write.call_args.args[0]


def test_with_occurrence_seq_numbers_identical_rows_within_a_statement():
    assert list(with_occurrence_seq(_two_identical_topups())["seq"]) == [0, 0, 1]


def test_save_transactions_keeps_identical_rows_of_one_statement_apart():
    _, operations = _saved_operations(with_occurrence_seq(_two_identical_topups()))

    assert [op._doc["$set"]["seq"] for op in operations] == [0, 0, 1]
    assert operations[2]._filter["seq"] == 1
    assert operations[0]._filter != operations[2]._filter


def test_save_transactions_first_occurrence_adopts_rows_saved_before_seq_existed():
    _, operations = _saved_operations(with_occurrence_seq(_two_identical_topups()))

    assert operations[0]._filter["seq"] == {"$in": [0, None]}


def test_save_transactions_without_seq_column_treats_every_row_as_first_occurrence():
    _, operations = _saved_operations(_two_identical_topups())

    assert [op._doc["$set"]["seq"] for op in operations] == [0, 0, 0]


def test_save_transactions_replaces_the_unique_index_with_one_that_includes_seq():
    collection, _ = _saved_operations(_sample_df())

    assert ("seq", 1) in collection.create_index.call_args[0][0]
    assert collection.create_index.call_args[1]["unique"] is True
    dropped = collection.drop_index.call_args.args[0]
    assert ("seq", 1) not in dropped
    assert ("description", 1) in dropped


def test_save_transactions_tolerates_the_old_index_already_being_gone():
    from pymongo.errors import OperationFailure

    collection, db = _memory_collection()
    collection.drop_index.side_effect = OperationFailure("index not found", code=27)

    with patch("webapp.repository.get_db", return_value=db):
        assert save_transactions(_sample_df(), user_email="u@example.com") == 1


def test_loaded_transactions_do_not_expose_seq():
    collection, db = _memory_collection()

    with patch("webapp.repository.get_db", return_value=db):
        get_transactions_by_date_range("2024-01-01", "2024-01-31", user_email="u@example.com")

    assert collection.find.call_args.args[1] == {"_id": 0, "seq": 0}


def test_category_update_applies_to_every_identical_transaction():
    collection, db = _memory_collection()
    collection.update_many.return_value.modified_count = 2

    with patch("webapp.repository.get_db", return_value=db):
        modified = update_transaction_category(
            user_email="u@example.com",
            date="2026-09-04",
            description="Deposit",
            amount=500.0,
            bank="Revolut",
            category="Transfer",
        )

    assert modified == 2
    assert "seq" not in collection.update_many.call_args.args[0]


def test_save_category_memory_keeps_one_row_per_merchant():
    memory_df = pd.DataFrame([
        {"description": "DEBIT CARD TRANSACTION KOUFU PTE LTD 12 NOV 4521", "category": "Food & Dining"},
        {"description": "DEBIT CARD TRANSACTION KOUFU PTE LTD 30 NOV 4521", "category": "Food & Dining"},
    ])
    mock_collection = MagicMock()
    mock_db = MagicMock()
    mock_db.__getitem__.return_value = mock_collection

    with patch("webapp.repository.get_db", return_value=mock_db):
        saved_count = save_category_memory(memory_df, user_email="u@example.com", source="manual")

    assert saved_count == 1
    operations = mock_collection.bulk_write.call_args.args[0]
    assert operations[0]._filter["normalized_description"] == "koufu"
