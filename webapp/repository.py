from contextlib import suppress
from datetime import datetime, timezone
import re

import pandas as pd
from pymongo import ASCENDING, UpdateOne
from pymongo.errors import OperationFailure

from webapp.db import get_db

_COLLECTION = "transactions"
_CATEGORY_MEMORY_COLLECTION = "category_memory"
_CUSTOM_CATEGORY_COLLECTION = "custom_categories"

_EMPTY_COLUMNS = ["user_email", "date", "description", "amount", "bank", "category", "saved_at", "profile_id"]
_MEMORY_EMPTY_COLUMNS = [
    "user_email",
    "normalized_description",
    "last_raw_description",
    "category",
    "source",
    "updated_at",
]
_CUSTOM_CATEGORY_EMPTY_COLUMNS = [
    "user_email",
    "name",
    "normalized_name",
    "is_active",
    "created_at",
    "updated_at",
]


def normalize_description(description: str) -> str:
    normalized = re.sub(r"[^a-z0-9\s]", " ", description.lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized


_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
# DBS statement footer that the PDF parser sometimes appends to (or substitutes for) the merchant.
_STATEMENT_FOOTER = re.compile(r"\bsg\d{8,} \d{2} \d{4} dbs co reg\b.*")
_DAY_MONTH = re.compile(rf"\b\d{{1,2}} (?:{_MONTHS})\b")
# Bank wording that says how the money moved, not who it went to.
_BOILERPLATE_TOKENS = frozenset(
    """
    debit card transaction misc dr cr purchase point of sale nets qr payment payments fast receipt paynow
    transfer funds trf inward giro ibg collection collections via to from othr other ref no xx uen mobile
    si sg sgp singapore pte ltd
    """.split()
)


def merchant_key(description: str) -> str:
    """Who a transaction is with: the description minus dates, card numbers, references and bank boilerplate.

    Returns "" when nothing but boilerplate is left (e.g. "Funds Transfer").
    """
    text = _DAY_MONTH.sub(" ", _STATEMENT_FOOTER.sub(" ", normalize_description(description)))
    tokens = [
        token
        for token in text.split()
        if len(token) > 1 and not any(char.isdigit() for char in token) and token not in _BOILERPLATE_TOKENS
    ]
    return " ".join(tokens)


def memory_key(description: str) -> str:
    return merchant_key(description) or normalize_description(description)


def _normalize_category_name(name: str) -> str:
    return " ".join(name.split()).casefold()


_TRANSACTION_IDENTITY_INDEX = [
    ("user_email", ASCENDING),
    ("date", ASCENDING),
    ("description", ASCENDING),
    ("amount", ASCENDING),
    ("bank", ASCENDING),
]


def with_occurrence_seq(df: pd.DataFrame) -> pd.DataFrame:
    """Number identical rows of one statement 0, 1, 2… so two same-day, same-amount transactions both survive.

    Call it per statement, not on several statements combined: the same transaction appearing in two
    overlapping statements must stay occurrence 0 in both, so that it is still saved only once.
    """
    return df.assign(seq=df.groupby(["date", "description", "amount", "bank"]).cumcount())


def save_transactions(
    df: pd.DataFrame,
    user_email: str,
    batch_size: int = 200,
    profile_id: str | None = None,
) -> int:
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than 0")

    db = get_db()
    collection = db[_COLLECTION]

    collection.create_index([*_TRANSACTION_IDENTITY_INDEX, ("seq", ASCENDING)], unique=True, background=True)
    # The index from before `seq` existed would still reject the second of two identical rows.
    with suppress(OperationFailure):  # already dropped
        collection.drop_index(_TRANSACTION_IDENTITY_INDEX)

    saved_count = 0
    operations: list[UpdateOne] = []
    for _, row in df.iterrows():
        date_str = str(row["date"])
        seq = int(row.get("seq", 0))
        identity = {
            "user_email": user_email,
            "date": date_str,
            "description": str(row["description"]),
            "amount": float(row["amount"]),
            "bank": str(row["bank"]),
        }
        # Rows saved before `seq` existed have none; the first occurrence adopts them instead of duplicating.
        filter_doc = {**identity, "seq": seq or {"$in": [0, None]}}
        set_doc = {
            **identity,
            "seq": seq,
            "category": str(row.get("category", "Other")),
            "saved_at": datetime.now(tz=timezone.utc).isoformat(),
        }
        if profile_id:
            set_doc["profile_id"] = profile_id
        update_doc = {"$set": set_doc}
        operations.append(UpdateOne(filter_doc, update_doc, upsert=True))

        if len(operations) >= batch_size:
            collection.bulk_write(operations, ordered=False)
            saved_count += len(operations)
            operations = []

    if operations:
        collection.bulk_write(operations, ordered=False)
        saved_count += len(operations)

    return saved_count


def save_category_memory(
    df: pd.DataFrame,
    user_email: str,
    source: str = "manual",
    batch_size: int = 200,
) -> int:
    if batch_size <= 0:
        raise ValueError("batch_size must be greater than 0")

    db = get_db()
    collection = db[_CATEGORY_MEMORY_COLLECTION]

    collection.create_index(
        [
            ("user_email", ASCENDING),
            ("normalized_description", ASCENDING),
        ],
        unique=True,
        background=True,
    )
    collection.create_index(
        [
            ("user_email", ASCENDING),
            ("updated_at", ASCENDING),
        ],
        background=True,
    )

    normalized_rows: dict[str, dict[str, str]] = {}
    for _, row in df.iterrows():
        raw_description = str(row["description"])
        normalized_description = memory_key(raw_description)
        if not normalized_description:
            continue
        normalized_rows[normalized_description] = {
            "last_raw_description": raw_description,
            "category": str(row["category"]),
        }

    if source == "auto":
        # An auto guess never replaces a manual decision, and "Other" teaches the matcher nothing.
        manual_keys = {
            doc["normalized_description"]
            for doc in collection.find(
                {
                    "user_email": user_email,
                    "source": "manual",
                    "normalized_description": {"$in": list(normalized_rows)},
                },
                {"_id": 0, "normalized_description": 1},
            )
        }
        normalized_rows = {
            key: row
            for key, row in normalized_rows.items()
            if key not in manual_keys and row["category"] != "Other"
        }

    saved_count = 0
    operations: list[UpdateOne] = []
    for normalized_description, row in normalized_rows.items():
        filter_doc = {
            "user_email": user_email,
            "normalized_description": normalized_description,
        }
        update_doc = {
            "$set": {
                **filter_doc,
                "last_raw_description": row["last_raw_description"],
                "category": row["category"],
                "source": source,
                "updated_at": datetime.now(tz=timezone.utc).isoformat(),
            }
        }
        operations.append(UpdateOne(filter_doc, update_doc, upsert=True))

        if len(operations) >= batch_size:
            collection.bulk_write(operations, ordered=False)
            saved_count += len(operations)
            operations = []

    if operations:
        collection.bulk_write(operations, ordered=False)
        saved_count += len(operations)

    return saved_count


def get_category_memory(user_email: str) -> pd.DataFrame:
    db = get_db()
    collection = db[_CATEGORY_MEMORY_COLLECTION]

    cursor = collection.find(
        {"user_email": user_email},
        {"_id": 0},
        sort=[("updated_at", ASCENDING)],
    )
    records = list(cursor)

    if not records:
        return pd.DataFrame(columns=_MEMORY_EMPTY_COLUMNS)

    return pd.DataFrame(records)


def save_custom_category(name: str, user_email: str, glyph: str | None = None) -> int:
    if not isinstance(name, str):
        raise ValueError("Category name must be a string")

    cleaned_name = " ".join(name.split())
    if not cleaned_name:
        raise ValueError("Category name cannot be blank")

    cleaned_glyph = (glyph or "").strip() or "•"

    normalized_name = _normalize_category_name(cleaned_name)
    now = datetime.now(tz=timezone.utc).isoformat()
    db = get_db()
    collection = db[_CUSTOM_CATEGORY_COLLECTION]

    collection.create_index(
        [
            ("user_email", ASCENDING),
            ("normalized_name", ASCENDING),
        ],
        unique=True,
        background=True,
    )
    collection.create_index(
        [
            ("user_email", ASCENDING),
            ("updated_at", ASCENDING),
        ],
        background=True,
    )

    filter_doc = {
        "user_email": user_email,
        "normalized_name": normalized_name,
    }
    update_doc = {
        "$set": {
            **filter_doc,
            "name": cleaned_name,
            "glyph": cleaned_glyph,
            "is_active": True,
            "updated_at": now,
        },
        "$setOnInsert": {
            "created_at": now,
        },
    }
    collection.bulk_write([UpdateOne(filter_doc, update_doc, upsert=True)], ordered=False)
    return 1


def get_custom_categories(user_email: str, include_inactive: bool = False) -> pd.DataFrame:
    db = get_db()
    collection = db[_CUSTOM_CATEGORY_COLLECTION]
    query = {"user_email": user_email}
    if not include_inactive:
        query["is_active"] = True

    cursor = collection.find(
        query,
        {"_id": 0},
        sort=[("updated_at", ASCENDING)],
    )
    records = list(cursor)
    if not records:
        return pd.DataFrame(columns=_CUSTOM_CATEGORY_EMPTY_COLUMNS)

    return pd.DataFrame(records)


def archive_custom_category(name: str, user_email: str) -> int:
    if not isinstance(name, str):
        raise ValueError("Category name must be a string")

    normalized_name = _normalize_category_name(" ".join(name.split()))
    if not normalized_name:
        raise ValueError("Category name cannot be blank")

    db = get_db()
    collection = db[_CUSTOM_CATEGORY_COLLECTION]
    result = collection.update_one(
        {
            "user_email": user_email,
            "normalized_name": normalized_name,
        },
        {
            "$set": {
                "is_active": False,
                "updated_at": datetime.now(tz=timezone.utc).isoformat(),
            }
        },
    )
    return result.modified_count


def get_transactions_by_date_range(
    start_date: str,
    end_date: str,
    user_email: str,
    profile_id: str | None = None,
    main_profile_id: str | None = None,
) -> pd.DataFrame:
    """Fetch transactions. When ``profile_id`` is provided, filter to that
    profile — for the main profile, also include rows missing ``profile_id``
    so pre-migration transactions show up."""
    db = get_db()
    collection = db[_COLLECTION]

    query: dict = {
        "user_email": user_email,
        "date": {"$gte": start_date, "$lte": end_date},
    }
    if profile_id:
        if main_profile_id and profile_id == main_profile_id:
            query["$or"] = [
                {"profile_id": profile_id},
                {"profile_id": {"$exists": False}},
                {"profile_id": None},
            ]
        else:
            query["profile_id"] = profile_id

    cursor = collection.find(query, {"_id": 0, "seq": 0}, sort=[("date", ASCENDING)])
    records = list(cursor)

    if not records:
        return pd.DataFrame(columns=_EMPTY_COLUMNS)

    return pd.DataFrame(records)


def rename_custom_category(
    *, user_email: str, old_name: str, new_name: str | None = None, new_glyph: str | None = None
) -> dict:
    """Rename and/or re-glyph a custom category. Also re-tags matching transactions
    and category_memory rows so the rest of the app picks up the new name."""
    if not isinstance(old_name, str) or not old_name.strip():
        raise ValueError("Old category name required")

    old_clean = " ".join(old_name.split())
    old_norm = _normalize_category_name(old_clean)

    do_rename = bool(new_name) and _normalize_category_name(" ".join((new_name or "").split())) != old_norm
    new_clean = " ".join((new_name or "").split()) if do_rename else old_clean
    new_norm = _normalize_category_name(new_clean) if do_rename else old_norm

    if do_rename and not new_clean:
        raise ValueError("New category name cannot be blank")

    cleaned_glyph = (new_glyph or "").strip() or None
    now = datetime.now(tz=timezone.utc).isoformat()

    db = get_db()
    custom = db[_CUSTOM_CATEGORY_COLLECTION]

    if do_rename:
        # reject rename into a name that already exists (active or not)
        clash = custom.find_one({"user_email": user_email, "normalized_name": new_norm, "is_active": True})
        if clash:
            raise ValueError("A category with that name already exists")

    set_doc: dict = {"updated_at": now}
    if do_rename:
        set_doc["name"] = new_clean
        set_doc["normalized_name"] = new_norm
    if cleaned_glyph is not None:
        set_doc["glyph"] = cleaned_glyph

    result = custom.update_one(
        {"user_email": user_email, "normalized_name": old_norm},
        {"$set": set_doc},
    )

    tx_modified = 0
    mem_modified = 0
    if do_rename and result.matched_count:
        tx_res = db[_COLLECTION].update_many(
            {"user_email": user_email, "category": old_clean},
            {"$set": {"category": new_clean}},
        )
        tx_modified = tx_res.modified_count
        mem_res = db[_CATEGORY_MEMORY_COLLECTION].update_many(
            {"user_email": user_email, "category": old_clean},
            {"$set": {"category": new_clean}},
        )
        mem_modified = mem_res.modified_count

    return {
        "matched": result.matched_count,
        "modified": result.modified_count,
        "transactions_retagged": tx_modified,
        "memory_retagged": mem_modified,
        "name": new_clean,
    }


def update_transaction_category(
    *, user_email: str, date: str, description: str, amount: float, bank: str, category: str
) -> int:
    db = get_db()
    collection = db[_COLLECTION]
    # update_many: identical transactions (same day, description, amount, bank) share a category
    result = collection.update_many(
        {
            "user_email": user_email,
            "date": str(date),
            "description": str(description),
            "amount": float(amount),
            "bank": str(bank),
        },
        {"$set": {"category": str(category)}},
    )
    return result.modified_count


def delete_transactions(df: pd.DataFrame, user_email: str) -> int:
    db = get_db()
    collection = db[_COLLECTION]

    deleted_count = 0
    for _, row in df.iterrows():
        result = collection.delete_one(
            {
                "user_email": user_email,
                "date": str(row["date"]),
                "description": str(row["description"]),
                "amount": float(row["amount"]),
                "bank": str(row["bank"]),
            }
        )
        deleted_count += result.deleted_count

    return deleted_count
