"""Import existing YNAB transaction history into the local database."""

import requests
import pandas as pd
from config import YNAB_TOKEN, YNAB_BUDGET_ID, YNAB_ACCOUNT_ID, logger

BASE_URL = "https://api.ynab.com/v1"


def _headers() -> dict:
    return {"Authorization": f"Bearer {YNAB_TOKEN}"}


def fetch_history(since_date: str | None = None, budget_id: str = None, account_id: str = None) -> pd.DataFrame:
    """
    Fetch all transactions from YNAB for the given (or configured) account.

    Args:
        since_date: ISO date string "YYYY-MM-DD" (optional, fetches all if None)
        budget_id:  Override YNAB_BUDGET_ID from .env
        account_id: Override YNAB_ACCOUNT_ID from .env

    Returns:
        DataFrame with standard transaction schema
    """
    budget_id  = budget_id  or YNAB_BUDGET_ID
    account_id = account_id or YNAB_ACCOUNT_ID
    if not all([YNAB_TOKEN, budget_id, account_id]):
        raise ValueError("YNAB_API_TOKEN, YNAB_BUDGET_ID, and YNAB_ACCOUNT_ID must be set")

    url = f"{BASE_URL}/budgets/{budget_id}/accounts/{account_id}/transactions"
    params = {}
    if since_date:
        params["since_date"] = since_date

    resp = requests.get(url, headers=_headers(), params=params, timeout=30)
    resp.raise_for_status()

    raw = resp.json()["data"]["transactions"]
    logger.info(f"Fetched {len(raw)} transactions from YNAB history")

    if not raw:
        return pd.DataFrame()

    rows = []
    for t in raw:
        # YNAB amounts are in milliunits; negative = outflow (expense)
        amount_milli = t.get("amount", 0)
        amount_ils   = -amount_milli / 1000  # invert: expense = positive number

        rows.append({
            "transaction_id":      t.get("import_id") or f"YNAB:{t['id']}",
            "account_name":        t.get("account_name", ""),
            "date":                t.get("date", ""),
            "merchant":            t.get("payee_name", "") or "",
            "memo":                t.get("memo", "") or "",
            "original_amount":     amount_ils,
            "original_currency":   "ILS",
            "amount_ils":          amount_ils,
            "amount":              amount_ils,
            "currency":            "ILS",
            "category":            t.get("category_name", "") or "",
            "category_id":         t.get("category_id", "") or "",
            "ynab_transaction_id": t["id"],
            "source":              "ynab_import",
            "source_file":         "ynab_history",
        })

    return pd.DataFrame(rows)
