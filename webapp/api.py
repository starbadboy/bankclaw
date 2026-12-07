"""FastAPI backend — serves the Bankclaw dashboard and all API endpoints."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import io
import logging
import os
import tempfile
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

# Load .env — walk up from project root so worktrees find the file too
load_dotenv(Path(__file__).parent.parent / ".env")
if not os.getenv("MONGODB_URL"):
    load_dotenv(find_dotenv())

import pandas as pd
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from webapp.auth import auth_secret, create_auth_token, hash_password, verify_auth_token
from webapp.category_definitions import DEFAULT_CATEGORIES, get_effective_categories, get_effective_categories_full
from webapp.market_data import RANGES, TICKER_PATTERN, MarketDataError, get_market_history
from webapp.dashboard_assets import render_index

# optional MongoDB — gracefully degrade when not configured
try:
    from webapp.repository import (
        archive_custom_category,
        delete_transactions,
        get_transactions_by_date_range,
        rename_custom_category,
        save_category_memory,
        save_custom_category,
        save_transactions,
        update_transaction_category,
        with_occurrence_seq,
    )
    from webapp.profile_repository import (
        create_profile,
        delete_profile,
        ensure_main_profile,
        list_profiles,
        update_profile,
    )
    from webapp.portfolio_repository import (
        create_asset,
        create_asset_type,
        create_debt,
        create_goal,
        delete_asset,
        delete_asset_type,
        delete_debt,
        delete_goal,
        delete_valuation,
        list_asset_types,
        list_goals,
        list_portfolio,
        list_valuations,
        record_valuation,
        update_asset,
        update_asset_type,
        update_debt,
        update_goal,
    )
    _MONGO = True
except Exception:  # noqa: BLE001
    _MONGO = False

# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
_DUMMY_PASSWORD_HASH = hash_password("timing-equaliser-not-a-real-password")


def check_auth_config() -> None:
    """Refuse to start with the public dev signing secret when real accounts exist."""
    auth_secret()


@asynccontextmanager
async def _lifespan(_app: FastAPI):  # noqa: ANN202
    check_auth_config()
    yield


app = FastAPI(title="Bankclaw API", docs_url="/api/docs", redoc_url=None, lifespan=_lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
_bearer = HTTPBearer(auto_error=False)


def _current_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str:
    if not creds:
        raise HTTPException(status_code=401, detail="Not authenticated")
    email = verify_auth_token(creds.credentials)
    if not email:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    return email


# ---------------------------------------------------------------------------
# Auth endpoints
# ---------------------------------------------------------------------------
@app.post("/api/auth/login")
async def login(request: Request) -> dict:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Email required")
    email = str(body.get("email", "")).strip().lower()
    if not email:
        raise HTTPException(status_code=400, detail="Email required")
    if os.getenv("MONGODB_URL"):  # accounts exist: always verify, fail closed
        password = body.get("password")
        if not isinstance(password, str) or not password:
            raise HTTPException(status_code=401, detail="Invalid credentials")
        from webapp.auth import verify_password  # noqa: PLC0415
        from webapp.user_repository import authenticate_user  # noqa: PLC0415

        try:
            record = await asyncio.to_thread(authenticate_user, email)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("login: user store unavailable: %r", exc)
            raise HTTPException(status_code=503, detail="User accounts unavailable") from exc
        # unknown emails still pay for one PBKDF2 check, so response time does not reveal who has an account
        stored = (record or {}).get("password_hash") or ""
        if not stored.startswith("pbkdf2_"):  # unknown email or Google-only account ("__google__")
            stored = _DUMMY_PASSWORD_HASH
        if not verify_password(password, stored) or stored is _DUMMY_PASSWORD_HASH:
            raise HTTPException(status_code=401, detail="Invalid credentials")
    # else: no database configured — stateless demo mode, there is no user data to protect
    token = create_auth_token(email)
    return {"token": token, "email": email}


@app.get("/api/auth/me")
async def me(user: str = Depends(_current_user)) -> dict:
    return {"email": user}


@app.get("/api/public-config")
async def public_config() -> dict:
    """Non-secret config the frontend needs at boot (e.g. OAuth client ID)."""
    return {"google_client_id": os.getenv("GOOGLE_CLIENT_ID", "")}


@app.post("/api/auth/google")
async def google_auth(request: Request) -> dict:
    """Verify a Google ID token (from GIS) and issue a Bankclaw auth token.

    The frontend obtains the ID token via Google Identity Services and POSTs
    it here. We verify the JWT against Google's certs, require email_verified,
    and upsert a passwordless user record.
    """
    body = await request.json()
    credential = str(body.get("credential") or body.get("id_token") or "").strip()
    if not credential:
        raise HTTPException(status_code=400, detail="Missing Google credential")

    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not client_id:
        raise HTTPException(status_code=503, detail="Google login not configured")

    try:
        from google.auth.transport import requests as google_requests  # noqa: PLC0415
        from google.oauth2 import id_token as google_id_token  # noqa: PLC0415

        claims = google_id_token.verify_oauth2_token(
            credential, google_requests.Request(), client_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=f"Invalid Google credential: {exc}") from exc

    if not claims.get("email_verified"):
        raise HTTPException(status_code=401, detail="Email not verified with Google")

    email = str(claims.get("email", "")).strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=401, detail="No email in Google credential")

    # Upsert the user — passwordless account. Ignore failures so existing
    # email/password accounts with the same address can still sign in via Google.
    try:
        from webapp.user_repository import create_user  # noqa: PLC0415
        create_user(email, password_hash="__google__")
    except Exception:  # noqa: BLE001
        pass

    token = create_auth_token(email)
    return {"token": token, "email": email}


@app.post("/api/auth/reset-password")
async def reset_password(request: Request) -> dict:
    """Disabled: resetting without proving ownership of the email allowed account takeover.
    Returns until the emailed reset-link flow ships."""
    raise HTTPException(
        status_code=410, detail="Password reset is temporarily unavailable. Sign in with Google or contact support."
    )


@app.post("/api/auth/change-password")
async def change_password(request: Request, user: str = Depends(_current_user)) -> dict:
    """Authenticated change — requires current password verification."""
    body = await request.json()
    from webapp.auth import hash_password, verify_password  # noqa: PLC0415
    current_password = str(body.get("current_password", ""))
    new_password = str(body.get("new_password", ""))
    if not current_password:
        raise HTTPException(status_code=400, detail="Current password required")
    if len(new_password) < 8:
        raise HTTPException(status_code=400, detail="New password must be at least 8 characters")
    try:
        from webapp.user_repository import authenticate_user, update_password  # noqa: PLC0415
        record = authenticate_user(user)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="User accounts unavailable") from exc
    if not record:
        raise HTTPException(status_code=404, detail="Account not found")
    if not verify_password(current_password, record.get("password_hash", "")):
        raise HTTPException(status_code=401, detail="Current password is incorrect")
    update_password(user, hash_password(new_password))
    return {"ok": True}


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------
@app.get("/api/transactions")
async def get_transactions(
    start: str | None = None,
    end: str | None = None,
    profile_id: str | None = None,
    user: str = Depends(_current_user),
) -> dict:
    if not _MONGO:
        return {"transactions": [], "total": 0}
    from datetime import datetime, timezone  # noqa: PLC0415
    start_date = start or "2000-01-01"
    end_date = end or datetime.now(tz=timezone.utc).date().isoformat()
    main = ensure_main_profile(user)
    filter_profile = None if (not profile_id or profile_id == "all") else profile_id
    try:
        df = get_transactions_by_date_range(
            start_date, end_date, user,
            profile_id=filter_profile, main_profile_id=main["id"],
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}") from exc
    if df.empty:
        return {"transactions": [], "total": 0}
    records = df.to_dict("records")
    return {"transactions": records, "total": len(records)}


@app.post("/api/transactions")
async def create_transaction(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    required = ("date", "description", "amount", "bank")
    missing = [k for k in required if not body.get(k) and body.get(k) != 0]
    if missing:
        raise HTTPException(status_code=400, detail=f"Missing fields: {', '.join(missing)}")
    try:
        amount = float(body["amount"])
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Amount must be numeric") from exc
    row = {
        "date": str(body["date"]),
        "description": str(body["description"]).strip(),
        "amount": amount,
        "bank": str(body["bank"]),
        "category": str(body.get("category") or "Other"),
    }
    if not row["description"]:
        raise HTTPException(status_code=400, detail="Description cannot be blank")

    profile_id = body.get("profile_id") or ensure_main_profile(user)["id"]
    saved = save_transactions(pd.DataFrame([row]), user, profile_id=profile_id)
    row["profile_id"] = profile_id
    return {"saved": saved, "transaction": row}


@app.delete("/api/transactions")
async def remove_transactions(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        return {"deleted": 0}
    body = await request.json()
    df = pd.DataFrame(body.get("transactions", []))
    if df.empty:
        return {"deleted": 0}
    return {"deleted": delete_transactions(df, user)}


@app.patch("/api/transactions/category")
async def patch_transaction_category(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    tx = body.get("transaction") or {}
    category = body.get("category")
    required = ("date", "description", "amount", "bank")
    if not category or not all(k in tx for k in required):
        raise HTTPException(status_code=400, detail="transaction (date, description, amount, bank) and category required")
    modified = update_transaction_category(
        user_email=user,
        date=tx["date"],
        description=tx["description"],
        amount=float(tx["amount"]),
        bank=tx["bank"],
        category=category,
    )
    try:
        save_category_memory(
            pd.DataFrame([{"description": str(tx["description"]), "category": str(category)}]),
            user_email=user,
            source="manual",
        )
    except Exception as exc:  # noqa: BLE001 — the edit itself succeeded; losing the memory row is not fatal
        logging.getLogger(__name__).warning("category memory save failed for %s: %r", user, exc)
    return {"modified": modified}


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------
@app.get("/api/categories")
async def get_categories(user: str = Depends(_current_user)) -> dict:
    if _MONGO:
        return {"categories": get_effective_categories_full(user)}
    return {"categories": get_effective_categories_full(None)}


@app.post("/api/categories")
async def add_category(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    save_custom_category(body.get("name", ""), user, body.get("glyph"))
    return {"status": "ok"}


@app.delete("/api/categories/{name}")
async def remove_category(name: str, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    archive_custom_category(name, user)
    return {"status": "ok"}


@app.patch("/api/categories/{name}")
async def rename_category(name: str, request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    new_name = body.get("name")
    new_glyph = body.get("glyph")
    if not new_name and not new_glyph:
        raise HTTPException(status_code=400, detail="Provide name or glyph to update")
    try:
        return rename_custom_category(
            user_email=user, old_name=name, new_name=new_name, new_glyph=new_glyph,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Profiles (family / sub-accounts)
# ---------------------------------------------------------------------------
@app.get("/api/profiles")
async def get_profiles(user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        return {"profiles": [{"id": "main", "name": "Main", "color": "#1f2937", "is_main": True}]}
    return {"profiles": list_profiles(user)}


@app.post("/api/profiles")
async def add_profile(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        profile = create_profile(user, body.get("name", ""), body.get("color"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"profile": profile}


@app.patch("/api/profiles/{profile_id}")
async def patch_profile(profile_id: str, request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        profile = update_profile(user, profile_id, name=body.get("name"), color=body.get("color"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"profile": profile}


@app.delete("/api/profiles/{profile_id}")
async def remove_profile(profile_id: str, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        return delete_profile(user, profile_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Portfolio (assets / debts)
# ---------------------------------------------------------------------------
@app.get("/api/portfolio")
async def get_portfolio(user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        return {"assets": [], "debts": []}
    return list_portfolio(user)


@app.get("/api/portfolio/asset-types")
async def get_portfolio_asset_types(user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        return {"asset_types": []}
    return {"asset_types": list_asset_types(user)}


@app.post("/api/portfolio/asset-types")
async def add_portfolio_asset_type(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        asset_type = create_asset_type(user, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"asset_type": asset_type}


@app.patch("/api/portfolio/asset-types/{type_id}")
async def edit_portfolio_asset_type(
    type_id: str,
    request: Request,
    user: str = Depends(_current_user),
) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        asset_type = update_asset_type(user, type_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"asset_type": asset_type}


@app.delete("/api/portfolio/asset-types/{type_id}")
async def remove_portfolio_asset_type(type_id: str, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        return delete_asset_type(user, type_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/portfolio/goals")
async def get_portfolio_goals(user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        return {"goals": []}
    return {"goals": list_goals(user)}


def _portfolio_snapshot(user: str) -> dict:
    """Assets, debts, valuation histories, goals and custom kind names — the input of the AI aggregates."""
    portfolio = list_portfolio(user)
    histories = {
        f"{item_type}:{item['id']}": list_valuations(user, item_type, item["id"])
        for item_type, items in (("asset", portfolio["assets"]), ("debt", portfolio["debts"]))
        for item in items
    }
    return {
        **portfolio,
        "histories": histories,
        "goals": list_goals(user),
        "asset_kind_names": {t["id"]: t["name"] for t in list_asset_types(user)},
    }


@app.post("/api/portfolio/goals/suggestions")
async def get_goal_suggestions(request: Request, user: str = Depends(_current_user)) -> dict:
    """AI goal suggestions from portfolio aggregates. Cached per user; ``force_refresh`` / ``dismiss`` in the body."""
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — empty or non-JSON body means defaults
        body = {}
    body = body if isinstance(body, dict) else {}
    raw_dismiss = body.get("dismiss")
    if raw_dismiss not in (None, "") and not (isinstance(raw_dismiss, str) and len(raw_dismiss) <= 64):
        raise HTTPException(status_code=400, detail="dismiss must be a suggestion id")
    from webapp.goal_advisor import AdvisorBusy, AdvisorNotConfigured, get_suggestions  # noqa: PLC0415 — lazy, like ai_coach

    try:
        return await asyncio.to_thread(
            get_suggestions, user, lambda: _portfolio_snapshot(user), force_refresh=bool(body.get("force_refresh")), dismiss=raw_dismiss or None
        )
    except AdvisorNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AdvisorBusy as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).warning("goal suggestions failed for %s: %r", user, exc)
        raise HTTPException(status_code=502, detail="AI suggestions unavailable") from exc


@app.post("/api/portfolio/goals")
async def add_portfolio_goal(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        goal = create_goal(user, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"goal": goal}


@app.patch("/api/portfolio/goals/{goal_id}")
async def edit_portfolio_goal(
    goal_id: str,
    request: Request,
    user: str = Depends(_current_user),
) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        goal = update_goal(user, goal_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"goal": goal}


@app.delete("/api/portfolio/goals/{goal_id}")
async def remove_portfolio_goal(goal_id: str, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        return delete_goal(user, goal_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/portfolio/assets")
async def add_asset(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        asset = create_asset(user, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"asset": asset}


@app.patch("/api/portfolio/assets/{asset_id}")
async def patch_asset(asset_id: str, request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        asset = update_asset(user, asset_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"asset": asset}


@app.get("/api/portfolio/assets/{asset_id}/market-history")
async def get_asset_market_history(asset_id: str, range: str = "1Y", user: str = Depends(_current_user)) -> dict:  # noqa: A002
    """Price and units×price history for a priced holding, in S$. Display-only."""
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    asset = next((a for a in list_portfolio(user)["assets"] if a["id"] == asset_id), None)
    if asset is None:
        raise HTTPException(status_code=400, detail="Asset not found")
    if not asset.get("ticker") or asset.get("units") is None:
        raise HTTPException(status_code=400, detail="Set a ticker and units on this asset first")
    if range not in RANGES:
        raise HTTPException(status_code=400, detail=f"range must be one of {', '.join(RANGES)}")
    ticker = str(asset["ticker"]).upper()
    if not TICKER_PATTERN.match(ticker):
        raise HTTPException(status_code=400, detail=f"Ticker {asset['ticker']!r} is not a valid symbol; edit it first")
    try:
        # yfinance is blocking HTTP; keep it off the event loop like the PDF imports below.
        return await asyncio.to_thread(get_market_history, ticker, asset["units"], range)
    except MarketDataError as exc:  # our own feed messages (unknown symbol, no FX) are safe to show
        raise HTTPException(status_code=502, detail=f"Market data unavailable: {exc}") from exc
    except Exception as exc:  # noqa: BLE001 — anything else is internal; log it, don't echo it
        logging.getLogger(__name__).warning("market history failed for %s: %r", asset["ticker"], exc)
        raise HTTPException(status_code=502, detail="Market data unavailable") from exc


@app.delete("/api/portfolio/assets/{asset_id}")
async def remove_asset(asset_id: str, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        return delete_asset(user, asset_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/portfolio/debts")
async def add_debt(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        debt = create_debt(user, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"debt": debt}


@app.patch("/api/portfolio/debts/{debt_id}")
async def patch_debt(debt_id: str, request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        debt = update_debt(user, debt_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"debt": debt}


@app.delete("/api/portfolio/debts/{debt_id}")
async def remove_debt(debt_id: str, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        return delete_debt(user, debt_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/portfolio/{item_type}/{item_id}/valuations")
async def get_portfolio_valuations(
    item_type: str,
    item_id: str,
    user: str = Depends(_current_user),
) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        valuations = list_valuations(user, item_type, item_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"valuations": valuations}


@app.post("/api/portfolio/{item_type}/{item_id}/valuations")
async def add_portfolio_valuation(
    item_type: str,
    item_id: str,
    request: Request,
    user: str = Depends(_current_user),
) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json()
    try:
        valuation = record_valuation(user, item_type, item_id, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"valuation": valuation}


@app.delete("/api/portfolio/{item_type}/{item_id}/valuations/{as_of_date}")
async def remove_portfolio_valuation(
    item_type: str,
    item_id: str,
    as_of_date: str,
    user: str = Depends(_current_user),
) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        return delete_valuation(user, item_type, item_id, as_of_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# AI Coach
# ---------------------------------------------------------------------------
@app.post("/api/ai/review")
async def ai_review(request: Request, user: str = Depends(_current_user)) -> dict:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    range_days = int(body.get("range_days") or 90)
    range_days = max(7, min(range_days, 365))
    profile_id = body.get("profile_id")
    force_refresh = bool(body.get("force_refresh"))

    from datetime import datetime, timedelta, timezone  # noqa: PLC0415
    end_date = datetime.now(tz=timezone.utc).date().isoformat()
    start_date = (datetime.now(tz=timezone.utc) - timedelta(days=range_days)).date().isoformat()

    main = ensure_main_profile(user)
    filter_profile = None if (not profile_id or profile_id == "all") else profile_id
    try:
        df = get_transactions_by_date_range(
            start_date, end_date, user,
            profile_id=filter_profile, main_profile_id=main["id"],
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Database unavailable: {exc}") from exc

    try:
        from webapp.ai_coach import generate_review  # noqa: PLC0415
        return generate_review(
            user_email=user, df=df, range_days=range_days,
            profile_id=profile_id, force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"AI review failed: {exc}") from exc


# ---------------------------------------------------------------------------
# AI assistant
# ---------------------------------------------------------------------------
def _load_records(user: str, start: str, end: str, profile_id: str | None) -> list[dict]:
    """The user's transactions in [start, end] for one profile (``all``/empty = every profile), as dicts."""
    main = ensure_main_profile(user)
    filter_profile = None if (not profile_id or profile_id == "all") else profile_id
    df = get_transactions_by_date_range(start, end, user, profile_id=filter_profile, main_profile_id=main["id"])
    return [] if df.empty else df.to_dict("records")


def _optional_id(body: dict, name: str) -> str | None:
    value = body.get(name)
    if value in (None, ""):
        return None
    if not (isinstance(value, str) and len(value) <= 64):
        raise HTTPException(status_code=400, detail=f"{name} must be an id")
    return value


async def _assistant_call(fn, *args):  # noqa: ANN001, ANN202
    """Run a blocking assistant function off the event loop and map its errors to HTTP statuses."""
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    from pymongo.errors import PyMongoError  # noqa: PLC0415

    from webapp.assistant import AssistantInputError, AssistantNotConfigured, ThreadNotFound  # noqa: PLC0415

    try:
        return await asyncio.to_thread(fn, *args)
    except AssistantInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ThreadNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except AssistantNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PyMongoError as exc:
        logging.getLogger(__name__).warning("assistant database error: %r", exc)
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).warning("assistant call failed: %r", exc)
        raise HTTPException(status_code=502, detail="Assistant unavailable — try again") from exc


@app.post("/api/assistant/messages")
async def assistant_message(request: Request, user: str = Depends(_current_user)) -> dict:
    """One chat turn. Body: ``{message, thread_id?, profile_id?}``; a thread is created on the first reply."""
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — empty or non-JSON body is an invalid message below
        body = {}
    body = body if isinstance(body, dict) else {}
    thread_id = _optional_id(body, "thread_id")
    profile_id = _optional_id(body, "profile_id")
    from webapp.assistant import send_message  # noqa: PLC0415 — lazy, like goal_advisor

    return await _assistant_call(
        send_message, user, profile_id, thread_id, body.get("message"),
        lambda start, end, profile: _load_records(user, start, end, profile), lambda: _portfolio_snapshot(user),
    )


@app.get("/api/assistant/threads")
async def assistant_list_threads(user: str = Depends(_current_user)) -> dict:
    from webapp.assistant import is_configured, list_threads  # noqa: PLC0415

    return {"threads": await _assistant_call(list_threads, user), "configured": is_configured()}


@app.get("/api/assistant/threads/{thread_id}")
async def assistant_get_thread(thread_id: str, user: str = Depends(_current_user)) -> dict:
    from webapp.assistant import get_thread  # noqa: PLC0415

    return {"thread": await _assistant_call(get_thread, user, thread_id)}


@app.delete("/api/assistant/threads/{thread_id}")
async def assistant_delete_thread(thread_id: str, user: str = Depends(_current_user)) -> dict:
    from webapp.assistant import delete_thread  # noqa: PLC0415

    await _assistant_call(delete_thread, user, thread_id)
    return {"deleted": True}


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
@app.post("/api/import")
async def import_statements(
    files: list[UploadFile] = File(...),
    password: str | None = Form(default=None),
    categorize: str = Form(default="true"),
    profile_id: str | None = Form(default=None),
    user: str = Depends(_current_user),
) -> dict:
    from monopoly.pdf import MissingPasswordError, PdfDocument  # noqa: PLC0415
    from webapp.processing import process_pdf  # noqa: PLC0415

    do_categorize = categorize.lower() not in ("false", "0", "no")

    # Read all uploads up-front (FastAPI UploadFile reads must happen on the event loop)
    uploads: list[tuple[str, bytes]] = [(u.filename or "upload.pdf", await u.read()) for u in files]

    # Process up to MAX_CONCURRENT_IMPORTS PDFs in parallel. PDF parsing is sync/CPU-bound,
    # so each task is dispatched to a worker thread via asyncio.to_thread.
    MAX_CONCURRENT_IMPORTS = 2
    sem = asyncio.Semaphore(MAX_CONCURRENT_IMPORTS)

    def _process_one_sync(filename: str, content: bytes) -> tuple[dict, pd.DataFrame | None]:
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp.write(content)
                tmp_path = tmp.name

            doc = PdfDocument(file_bytes=content)
            doc._name = filename  # noqa: SLF001

            if doc.is_encrypted:
                if password:
                    doc.authenticate(password)
                    if doc.is_encrypted:
                        return {"filename": filename, "status": "error", "error": "Wrong password"}, None
                else:
                    return {"filename": filename, "status": "error", "error": "Password required"}, None

            result = process_pdf(doc, password=None)
            rows = [
                {
                    "date": str(t.date),
                    "description": t.description,
                    "amount": float(t.amount),
                    "bank": result.file.metadata.bank_name,
                }
                for t in result.file.transactions
            ]
            df = pd.DataFrame(rows)
            if _MONGO and rows:
                # numbered per statement so two identical same-day rows are both saved
                df = with_occurrence_seq(df)
            return (
                {
                    "filename": filename,
                    "bank": result.file.metadata.bank_name,
                    "transaction_count": len(rows),
                    "warnings": [{"level": w.level, "message": w.message} for w in result.warnings],
                    "status": "ok",
                },
                df,
            )
        except Exception as exc:  # noqa: BLE001
            return {"filename": filename, "status": "error", "error": str(exc)}, None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)

    async def _process_one(filename: str, content: bytes) -> tuple[dict, pd.DataFrame | None]:
        async with sem:
            return await asyncio.to_thread(_process_one_sync, filename, content)

    processed = await asyncio.gather(*(_process_one(name, blob) for name, blob in uploads))
    results = [r for r, _ in processed]
    all_dfs = [df for _, df in processed if df is not None]

    if not all_dfs:
        return {"results": results, "transactions": [], "saved": 0}

    combined = pd.concat(all_dfs, ignore_index=True)

    if do_categorize:
        try:
            from webapp.categorizer import categorize_transactions  # noqa: PLC0415
            allowed_categories = get_effective_categories(user) if _MONGO else None
            combined = categorize_transactions(combined, user_email=user, allowed_categories=allowed_categories)
        except Exception:  # noqa: BLE001
            combined["category"] = "Other"
    else:
        combined["category"] = "Other"

    saved = 0
    effective_profile_id = profile_id or (ensure_main_profile(user)["id"] if _MONGO else None)
    if _MONGO:
        try:
            saved = save_transactions(combined, user_email=user, profile_id=effective_profile_id)
            save_category_memory(combined, user_email=user, source="auto")
        except Exception:  # noqa: BLE001
            pass  # return extracted transactions even if DB save fails

    if effective_profile_id:
        combined["profile_id"] = effective_profile_id

    return {
        "results": results,
        "transactions": combined.to_dict("records"),
        "saved": saved,
    }


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
@app.get("/api/export/csv")
async def export_csv(
    start: str | None = None,
    end: str | None = None,
    user: str = Depends(_current_user),
) -> StreamingResponse:
    if not _MONGO:
        raise HTTPException(status_code=503, detail="Database not available")
    from datetime import datetime, timezone  # noqa: PLC0415
    start_date = start or "2000-01-01"
    end_date = end or datetime.now(tz=timezone.utc).date().isoformat()
    df = get_transactions_by_date_range(start_date, end_date, user)
    csv_bytes = df.to_csv(index=False).encode("utf-8")
    return StreamingResponse(
        io.BytesIO(csv_bytes),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=transactions.csv"},
    )


# ---------------------------------------------------------------------------
# Health check (for Railway / Render / Fly probes)
# ---------------------------------------------------------------------------
@app.get("/api/health")
async def health() -> dict[str, str]:
    try:
        app_version = version("statement-sensei")
    except PackageNotFoundError:
        app_version = "unknown"
    return {"status": "ok", "mongo": "enabled" if _MONGO else "disabled", "version": app_version}


# ---------------------------------------------------------------------------
# SPA static file serving (must be last)
# ---------------------------------------------------------------------------
_DASHBOARD = (Path(__file__).parent.parent / "dashboard").resolve()
_INDEX_HEADERS = {"Cache-Control": "no-cache"}  # revalidate the shell every time; the ?v= assets cache freely


@app.get("/")
async def serve_root() -> Response:
    html = render_index(_DASHBOARD)
    if html is not None:
        return HTMLResponse(html, headers=_INDEX_HEADERS)
    return JSONResponse({"status": "api-only"})


@app.get("/{path:path}")
async def serve_spa(path: str) -> Response:
    # Serve static assets directly; everything else falls back to index.html
    with suppress(ValueError, OSError):  # NUL byte / over-long name in the decoded URL path → fall back to the shell
        asset = (_DASHBOARD / path).resolve()
        if asset.is_relative_to(_DASHBOARD) and asset.is_file():  # `path` is URL-decoded; keep `..` inside the dashboard
            return FileResponse(str(asset))
    html = render_index(_DASHBOARD)
    if html is not None:
        return HTMLResponse(html, headers=_INDEX_HEADERS)
    raise HTTPException(status_code=404)
