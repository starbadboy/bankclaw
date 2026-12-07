// Bankclaw API client — auth, transactions, import, export.
// All functions are exposed on window for use by the React components.

const _TOKEN_KEY = "bc_token";
const _EMAIL_KEY = "bc_email";

function getToken() { return localStorage.getItem(_TOKEN_KEY); }
function getEmail() { return localStorage.getItem(_EMAIL_KEY); }

function _saveSession(token, email) {
  localStorage.setItem(_TOKEN_KEY, token);
  localStorage.setItem(_EMAIL_KEY, email);
}

function clearSession() {
  localStorage.removeItem(_TOKEN_KEY);
  localStorage.removeItem(_EMAIL_KEY);
}

function isLoggedIn() { return !!getToken(); }

async function _fetch(path, options = {}) {
  const token = getToken();
  const headers = { ...(options.headers || {}) };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (!(options.body instanceof FormData)) {
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, { ...options, headers });
  if (res.status === 401) {
    clearSession();
    window.dispatchEvent(new CustomEvent("bc:logout"));
  }
  return res;
}

// ── Auth ──────────────────────────────────────────────────────────────────

async function apiLogin(email, password) {
  const res = await fetch("/api/auth/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Login failed");
  }
  const data = await res.json();
  _saveSession(data.token, data.email);
  return data;
}

async function apiLogout() { clearSession(); }

async function apiGoogleLogin(credential) {
  const res = await fetch("/api/auth/google", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ credential }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Google sign-in failed");
  }
  const data = await res.json();
  _saveSession(data.token, data.email);
  return data;
}

let _publicConfigPromise = null;
function apiFetchPublicConfig() {
  if (_publicConfigPromise) return _publicConfigPromise;
  _publicConfigPromise = fetch("/api/public-config")
    .then((r) => (r.ok ? r.json() : {}))
    .catch(() => ({}));
  return _publicConfigPromise;
}

async function apiResetPassword(email, newPassword) {
  const res = await fetch("/api/auth/reset-password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, new_password: newPassword }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Reset failed");
  }
  return res.json();
}

async function apiChangePassword(currentPassword, newPassword) {
  const res = await _fetch("/api/auth/change-password", {
    method: "POST",
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Change failed");
  }
  return res.json();
}

// ── Transactions ──────────────────────────────────────────────────────────

async function apiFetchTransactions({ start, end, profile_id } = {}) {
  const params = new URLSearchParams();
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  if (profile_id) params.set("profile_id", profile_id);
  const qs = params.toString();
  const res = await _fetch(`/api/transactions${qs ? "?" + qs : ""}`);
  if (!res.ok) return [];
  const data = await res.json();
  return (data.transactions || []).map(normalizeApiTransaction);
}

async function apiCreateTransaction({ date, description, amount, bank, category, profile_id }) {
  const res = await _fetch("/api/transactions", {
    method: "POST",
    body: JSON.stringify({ date, description, amount, bank, category, profile_id }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to add transaction");
  }
  return res.json();
}

async function apiDeleteTransactions(transactions) {
  const res = await _fetch("/api/transactions", {
    method: "DELETE",
    body: JSON.stringify({ transactions }),
  });
  if (!res.ok) throw new Error("Delete failed");
  return res.json();
}

// Maps frontend CATEGORIES id → API category string (inverse of _CAT_MAP)
const _CAT_ID_TO_NAME = {
  food: "Food & Dining", transport: "Transport", shopping: "Shopping",
  entertainment: "Entertainment", utilities: "Utilities", healthcare: "Healthcare",
  travel: "Travel", income: "Income", transfer: "Transfer", other: "Other",
};

// Accepts either a built-in id ("food") or a literal category name ("Investment")
async function apiUpdateCategory(tx, newCategoryIdOrName) {
  const raw = tx._raw || {};
  const apiCategory = _CAT_ID_TO_NAME[newCategoryIdOrName] || newCategoryIdOrName;
  const payload = {
    transaction: {
      date: raw.date, description: raw.description,
      amount: raw.amount, bank: raw.bank,
    },
    category: apiCategory,
  };
  const res = await _fetch("/api/transactions/category", {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Update failed");
  }
  return res.json();
}

// ── Import ────────────────────────────────────────────────────────────────

async function apiImport(files, { password = null, categorize = true, profile_id = null } = {}) {
  const form = new FormData();
  for (const f of files) form.append("files", f);
  if (password) form.append("password", password);
  form.append("categorize", String(categorize));
  if (profile_id) form.append("profile_id", profile_id);
  const token = getToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch("/api/import", { method: "POST", body: form, headers });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Import failed");
  }
  const data = await res.json();
  // normalize transactions in the response too
  if (data.transactions) data.transactions = data.transactions.map(normalizeApiTransaction);
  return data;
}

// ── Categories ────────────────────────────────────────────────────────────

// Returns full category objects: [{ name, glyph, custom }]
async function apiFetchCategories() {
  const res = await _fetch("/api/categories");
  if (!res.ok) {
    return (typeof CATEGORIES !== "undefined" ? CATEGORIES : []).map(c => ({
      name: c.name, glyph: c.glyph, custom: false,
    }));
  }
  const data = await res.json();
  const cats = data.categories || [];
  // Backward-compat: API may return list of strings (older deploy) — normalize to objects
  return cats.map((c) => typeof c === "string"
    ? { name: c, glyph: "•", custom: false }
    : c);
}

async function apiAddCategory(name, glyph) {
  const body = { name };
  if (glyph) body.glyph = glyph;
  const res = await _fetch("/api/categories", { method: "POST", body: JSON.stringify(body) });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || "Failed"); }
  return res.json();
}

async function apiDeleteCategory(name) {
  const res = await _fetch(`/api/categories/${encodeURIComponent(name)}`, { method: "DELETE" });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || "Failed"); }
  return res.json();
}

async function apiRenameCategory(oldName, { name, glyph } = {}) {
  const body = {};
  if (name) body.name = name;
  if (glyph) body.glyph = glyph;
  const res = await _fetch(`/api/categories/${encodeURIComponent(oldName)}`, {
    method: "PATCH",
    body: JSON.stringify(body),
  });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || "Failed"); }
  return res.json();
}

// ── Export ────────────────────────────────────────────────────────────────

async function apiExportCsv({ start, end } = {}) {
  const params = new URLSearchParams();
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  const qs = params.toString();
  const token = getToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(`/api/export/csv${qs ? "?" + qs : ""}`, { headers });
  if (!res.ok) throw new Error("Export failed");
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = "transactions.csv"; a.click();
  URL.revokeObjectURL(url);
}

// ── Normalization ─────────────────────────────────────────────────────────
// Maps API bank_name strings → frontend BANKS ids
const _BANK_MAP = {
  // DBS / POSB
  Dbs: "dbs", dbs: "dbs", DBS: "dbs", "DBS/POSB": "dbs", POSB: "dbs",
  // OCBC
  Ocbc: "ocbc", ocbc: "ocbc", OCBC: "ocbc",
  // UOB
  Uob: "uob", uob: "uob", UOB: "uob",
  // Chase
  Chase: "chase", chase: "chase",
  // Standard Chartered
  Sc: "sc", sc: "sc", StandardChartered: "sc", "Standard Chartered": "sc",
  // Maybank
  Maybank: "maybank",
  // HSBC
  Hsbc: "hsbc", HSBC: "hsbc",
  // Revolut (parsed by webapp/revolut.py, not monopoly-core)
  Revolut: "revolut",
  // Generic
  GenericBank: "other",
};

// Maps API category strings → frontend CATEGORIES ids
const _CAT_MAP = {
  "Food & Dining": "food",
  "Transport": "transport",
  "Shopping": "shopping",
  "Entertainment": "entertainment",
  "Utilities": "utilities",
  "Healthcare": "healthcare",
  "Travel": "travel",
  "Income": "income",
  "Transfer": "transfer",
  "Other": "other",
};

let _txCounter = 0;

function normalizeApiTransaction(t) {
  _txCounter++;
  const bankId = _BANK_MAP[t.bank] || "other";
  // Built-in names map to the internal id; custom names keep the raw name
  const catId = _CAT_MAP[t.category] || t.category || "other";
  // Ensure ISO date string
  const dateStr = t.date && t.date.includes("T") ? t.date : `${t.date}T00:00:00.000Z`;
  return {
    id: t._id || `tx_api_${_txCounter}`,
    date: dateStr,
    description: t.description || "",
    amount: parseFloat(t.amount) || 0,
    bank: bankId,
    category: catId,
    reference: t.reference || `REF${String(_txCounter).padStart(6, "0")}`,
    profile_id: t.profile_id || null,
    _raw: t,  // keep original for delete/recategorize
  };
}

// ── Profiles ─────────────────────────────────────────────────────────────

async function apiFetchProfiles() {
  const res = await _fetch("/api/profiles");
  if (!res.ok) return [];
  const data = await res.json();
  return data.profiles || [];
}

async function apiCreateProfile(name, color) {
  const res = await _fetch("/api/profiles", {
    method: "POST",
    body: JSON.stringify({ name, color }),
  });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || "Failed"); }
  return res.json();
}

async function apiUpdateProfile(id, { name, color } = {}) {
  const res = await _fetch(`/api/profiles/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify({ name, color }),
  });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || "Failed"); }
  return res.json();
}

async function apiAiReview({ range_days = 90, profile_id = null, force_refresh = false } = {}) {
  const res = await _fetch("/api/ai/review", {
    method: "POST",
    body: JSON.stringify({ range_days, profile_id, force_refresh }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "AI review failed");
  }
  return res.json();
}

// ── AI assistant ──────────────────────────────────────────────────────────

async function _assistantJson(res, fallback) {
  if (res.ok) return res.json();
  const err = await res.json().catch(() => ({}));
  throw new Error(err.detail || fallback);
}

async function apiAssistantSend({ message, thread_id = null, profile_id = null } = {}) {
  const res = await _fetch("/api/assistant/messages", {
    method: "POST",
    body: JSON.stringify({ message, thread_id, profile_id }),
  });
  return _assistantJson(res, "Assistant unavailable — try again");
}

async function apiAssistantThreads() {
  return _assistantJson(await _fetch("/api/assistant/threads"), "Failed to load chats");
}

async function apiAssistantThread(id) {
  const data = await _assistantJson(await _fetch(`/api/assistant/threads/${encodeURIComponent(id)}`), "Failed to load chat");
  return data.thread;
}

async function apiAssistantDeleteThread(id) {
  const res = await _fetch(`/api/assistant/threads/${encodeURIComponent(id)}`, { method: "DELETE" });
  return _assistantJson(res, "Failed to delete chat");
}

async function apiDeleteProfile(id) {
  const res = await _fetch(`/api/profiles/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || "Failed"); }
  return res.json();
}

// ── Portfolio ─────────────────────────────────────────────────────────────

async function apiFetchPortfolio() {
  const res = await _fetch("/api/portfolio");
  if (!res.ok) return { assets: [], debts: [] };
  const data = await res.json();
  return { assets: data.assets || [], debts: data.debts || [] };
}

async function _portfolioMutate(path, method, body) {
  const res = await _fetch(path, {
    method,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

async function apiFetchPortfolioAssetTypes() {
  const res = await _fetch("/api/portfolio/asset-types");
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to load asset types");
  }
  const data = await res.json();
  return data.asset_types || [];
}
async function apiCreatePortfolioAssetType(payload) {
  const data = await _portfolioMutate("/api/portfolio/asset-types", "POST", payload);
  return data.asset_type;
}
async function apiUpdatePortfolioAssetType(id, payload) {
  const data = await _portfolioMutate(`/api/portfolio/asset-types/${encodeURIComponent(id)}`, "PATCH", payload);
  return data.asset_type;
}
async function apiDeletePortfolioAssetType(id) {
  return _portfolioMutate(`/api/portfolio/asset-types/${encodeURIComponent(id)}`, "DELETE");
}

async function apiCreatePortfolioAsset(payload) {
  const data = await _portfolioMutate("/api/portfolio/assets", "POST", payload);
  return data.asset;
}
async function apiUpdatePortfolioAsset(id, payload) {
  const data = await _portfolioMutate(`/api/portfolio/assets/${encodeURIComponent(id)}`, "PATCH", payload);
  return data.asset;
}
async function apiDeletePortfolioAsset(id) {
  return _portfolioMutate(`/api/portfolio/assets/${encodeURIComponent(id)}`, "DELETE");
}
async function apiCreatePortfolioDebt(payload) {
  const data = await _portfolioMutate("/api/portfolio/debts", "POST", payload);
  return data.debt;
}
async function apiUpdatePortfolioDebt(id, payload) {
  const data = await _portfolioMutate(`/api/portfolio/debts/${encodeURIComponent(id)}`, "PATCH", payload);
  return data.debt;
}
async function apiDeletePortfolioDebt(id) {
  return _portfolioMutate(`/api/portfolio/debts/${encodeURIComponent(id)}`, "DELETE");
}
async function apiGoalSuggestions({ force_refresh = false, dismiss = null } = {}) {
  const res = await _fetch("/api/portfolio/goals/suggestions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ force_refresh, dismiss }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const error = new Error(err.detail || "Failed to load suggestions");
    error.status = res.status;
    throw error;
  }
  return res.json();
}
async function apiFetchPortfolioGoals() {
  const res = await _fetch("/api/portfolio/goals");
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to load goals");
  }
  const data = await res.json();
  return data.goals || [];
}

async function apiCreatePortfolioGoal(payload) {
  return _portfolioMutate("/api/portfolio/goals", "POST", payload);
}

async function apiUpdatePortfolioGoal(id, payload) {
  return _portfolioMutate(`/api/portfolio/goals/${encodeURIComponent(id)}`, "PATCH", payload);
}

async function apiDeletePortfolioGoal(id) {
  return _portfolioMutate(`/api/portfolio/goals/${encodeURIComponent(id)}`, "DELETE");
}

async function apiFetchPortfolioValuations(itemType, id) {
  const path = `/api/portfolio/${encodeURIComponent(itemType)}/${encodeURIComponent(id)}/valuations`;
  const res = await _fetch(path);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to load valuation history");
  }
  const data = await res.json();
  return data.valuations || [];
}
async function apiFetchAssetMarketHistory(id, range) {
  const path = `/api/portfolio/assets/${encodeURIComponent(id)}/market-history?range=${encodeURIComponent(range)}`;
  const res = await _fetch(path);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to load market data");
  }
  return res.json();
}
async function apiRecordPortfolioValuation(itemType, id, payload) {
  const path = `/api/portfolio/${encodeURIComponent(itemType)}/${encodeURIComponent(id)}/valuations`;
  const data = await _portfolioMutate(path, "POST", payload);
  return data.valuation;
}
async function apiDeletePortfolioValuation(itemType, id, asOfDate) {
  const path = `/api/portfolio/${encodeURIComponent(itemType)}/${encodeURIComponent(id)}/valuations/${encodeURIComponent(asOfDate)}`;
  return _portfolioMutate(path, "DELETE");
}

// Resolve a category id/name to display info. Works for built-ins (by id)
// and for custom categories (by raw name) via window.ALL_CATEGORIES.
function getCatInfo(idOrName) {
  if (!idOrName) return { id: "other", name: "Other", glyph: "•" };
  const cats = typeof CATEGORIES !== "undefined" ? CATEGORIES : [];
  const byId = cats.find((c) => c.id === idOrName);
  if (byId) return byId;
  const all = (typeof window !== "undefined" && window.ALL_CATEGORIES) || [];
  const byName = all.find((c) => c.name === idOrName);
  if (byName) return { id: byName.name, name: byName.name, glyph: byName.glyph || "•" };
  return { id: idOrName, name: idOrName, glyph: "•" };
}
window.getCatInfo = getCatInfo;

Object.assign(window, {
  getToken, getEmail, clearSession, isLoggedIn,
  apiLogin, apiLogout, apiGoogleLogin, apiFetchPublicConfig, apiResetPassword, apiChangePassword,
  apiFetchTransactions, apiCreateTransaction, apiDeleteTransactions, apiUpdateCategory,
  apiImport,
  apiFetchCategories, apiAddCategory, apiDeleteCategory, apiRenameCategory,
  apiFetchProfiles, apiCreateProfile, apiUpdateProfile, apiDeleteProfile,
  apiFetchPortfolio,
  apiFetchPortfolioAssetTypes, apiCreatePortfolioAssetType,
  apiUpdatePortfolioAssetType, apiDeletePortfolioAssetType,
  apiCreatePortfolioAsset, apiUpdatePortfolioAsset, apiDeletePortfolioAsset,
  apiCreatePortfolioDebt, apiUpdatePortfolioDebt, apiDeletePortfolioDebt,
  apiFetchPortfolioValuations, apiRecordPortfolioValuation, apiDeletePortfolioValuation, apiFetchAssetMarketHistory,
  apiFetchPortfolioGoals, apiCreatePortfolioGoal, apiUpdatePortfolioGoal, apiDeletePortfolioGoal, apiGoalSuggestions,
  apiAiReview,
  apiAssistantSend, apiAssistantThreads, apiAssistantThread, apiAssistantDeleteThread,
  apiExportCsv,
  normalizeApiTransaction, getCatInfo,
});
