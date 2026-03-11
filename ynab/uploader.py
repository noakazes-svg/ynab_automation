"""YNAB API uploader with TEST_MODE support."""

import hashlib
import math
import requests
import pandas as pd
from config import YNAB_TOKEN, YNAB_BUDGET_ID, YNAB_ACCOUNT_ID, YNAB_TEST_MODE, logger

BASE_URL = "https://api.ynab.com/v1"


def _headers() -> dict:
    return {"Authorization": f"Bearer {YNAB_TOKEN}", "Content-Type": "application/json"}


def _to_milliunits(amount: float) -> int:
    """ILS -> YNAB milliunits. Expenses are negative."""
    return -round(amount * 1000)


def _safe_float(val) -> float:
    """Return float val, treating None/NaN/invalid as 0.0."""
    try:
        f = float(val)
        return 0.0 if math.isnan(f) or math.isinf(f) else f
    except (TypeError, ValueError):
        return 0.0


def _safe_str(val, default="") -> str:
    """Return string, treating None/NaN as default."""
    if val is None:
        return default
    try:
        if math.isnan(float(val)):
            return default
    except (TypeError, ValueError):
        pass
    return str(val)


def _safe_id(val):
    """Return value or None, treating NaN as None."""
    if val is None:
        return None
    try:
        if math.isnan(float(val)):
            return None
    except (TypeError, ValueError):
        pass
    return val if val else None


def _build_transaction(row: pd.Series, account_id: str) -> dict:
    amount = _safe_float(row.get("amount_ils")) or _safe_float(row.get("amount"))
    return {
        "account_id":  account_id,
        "date":        _safe_str(row.get("date"))[:10],
        "amount":      _to_milliunits(amount),
        "payee_name":  _safe_str(row.get("merchant"))[:200],
        "memo":        _safe_str(row.get("memo"))[:200],
        "category_id": _safe_id(row.get("category_id")),
        "cleared":     "cleared",
        "import_id":   _safe_str(row.get("transaction_id")),
    }


def upload(df: pd.DataFrame, budget_id: str = None, account_id: str = None, force_suffix: str = None) -> dict:
    """Upload transactions to YNAB. In TEST_MODE, simulates without API call.
    force_suffix: when set, appended to each import_id so YNAB treats them as new.
    """
    budget_id  = budget_id  or YNAB_BUDGET_ID
    account_id = account_id or YNAB_ACCOUNT_ID

    if df.empty:
        return {"uploaded": 0, "duplicates": 0, "errors": [], "transaction_ids": [], "test_mode": YNAB_TEST_MODE}

    # Replace all NaN/NaT values with None so JSON serialization never sees nan
    df = df.where(pd.notna(df), other=None)

    # Keep original IDs for local DB marking; suffix only the YNAB import_id
    original_ids = df["transaction_id"].tolist() if "transaction_id" in df.columns else []
    if force_suffix:
        df = df.copy()
        # Re-hash so the result is always 32 chars (well within YNAB's 36-char limit)
        df["transaction_id"] = df["transaction_id"].astype(str).apply(
            lambda tid: hashlib.md5((tid + force_suffix).encode()).hexdigest()
        )

    transactions = [_build_transaction(row, account_id) for _, row in df.iterrows()]

    if YNAB_TEST_MODE:
        logger.info(f"[TEST MODE] Would upload {len(transactions)} transactions to YNAB (not sent)")
        return {
            "uploaded":        len(transactions),
            "duplicates":      0,
            "errors":          [],
            "transaction_ids": original_ids or [t["import_id"] for t in transactions],
            "test_mode":       True,
        }

    if not YNAB_TOKEN:
        raise ValueError("YNAB_API_TOKEN not set in .env")
    if not budget_id:
        raise ValueError("YNAB_BUDGET_ID not set (no .env value and none passed)")
    if not account_id:
        raise ValueError("YNAB_ACCOUNT_ID not set (no .env value and none passed)")

    url     = f"{BASE_URL}/budgets/{budget_id}/transactions"
    payload = {"transactions": transactions}

    logger.info(f"Uploading {len(transactions)} transactions to YNAB budget={budget_id}...")
    resp = requests.post(url, json=payload, headers=_headers(), timeout=30)

    if resp.status_code not in (200, 201):
        raise RuntimeError(f"YNAB API error {resp.status_code}: {resp.text[:500]}")

    data       = resp.json().get("data", {})
    duplicates = data.get("duplicate_import_ids", [])
    created    = data.get("transactions", [])

    logger.info(f"YNAB upload: {len(created)} created, {len(duplicates)} duplicates")

    # Build import_id → ynab_uuid map for local storage
    ynab_id_map = {t.get("import_id"): t.get("id") for t in created if t.get("import_id") and t.get("id")}

    # When force-uploading, import_ids are hashed — map back to original transaction_ids
    if force_suffix and original_ids:
        orig_import_ids = [_safe_str(tid) for tid in original_ids]
        forced_import_ids = [hashlib.md5((tid + force_suffix).encode()).hexdigest() for tid in orig_import_ids]
        orig_ynab_map = {}
        for orig_tid, forced_iid in zip(orig_import_ids, forced_import_ids):
            if forced_iid in ynab_id_map:
                orig_ynab_map[orig_tid] = ynab_id_map[forced_iid]
        ynab_id_map = orig_ynab_map
        local_ids = list(ynab_id_map.keys())
    else:
        local_ids = [t.get("import_id") for t in created]

    return {
        "uploaded":           len(created),
        "duplicates":         len(duplicates),
        "errors":             [],
        "transaction_ids":    local_ids,
        "ynab_id_map":        ynab_id_map,
        "ynab_duplicate_ids": [] if force_suffix else duplicates,
        "test_mode":          False,
        "forced":             bool(force_suffix),
    }


def delete_transactions(ynab_txn_ids: list, budget_id: str = None) -> int:
    """Delete transactions from YNAB by their YNAB UUIDs. Returns count deleted."""
    budget_id = budget_id or YNAB_BUDGET_ID
    if not ynab_txn_ids or not YNAB_TOKEN or not budget_id:
        return 0
    deleted = 0
    for ynab_id in ynab_txn_ids:
        url = f"{BASE_URL}/budgets/{budget_id}/transactions/{ynab_id}"
        try:
            resp = requests.delete(url, headers=_headers(), timeout=10)
            if resp.status_code in (200, 204):
                deleted += 1
            else:
                logger.warning(f"Could not delete YNAB txn {ynab_id}: {resp.status_code}")
        except Exception as e:
            logger.warning(f"Error deleting YNAB txn {ynab_id}: {e}")
    logger.info(f"Deleted {deleted}/{len(ynab_txn_ids)} transactions from YNAB")
    return deleted


def get_account_balance(budget_id: str = None, account_id: str = None) -> float | None:
    budget_id  = budget_id  or YNAB_BUDGET_ID
    account_id = account_id or YNAB_ACCOUNT_ID
    if YNAB_TEST_MODE or not all([YNAB_TOKEN, budget_id, account_id]):
        return None
    url = f"{BASE_URL}/budgets/{budget_id}/accounts/{account_id}"
    try:
        resp = requests.get(url, headers=_headers(), timeout=10)
        resp.raise_for_status()
        return resp.json()["data"]["account"]["balance"] / 1000
    except Exception as e:
        logger.warning(f"Could not fetch YNAB balance: {e}")
        return None
