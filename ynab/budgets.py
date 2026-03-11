"""Fetch YNAB budgets and accounts."""

import requests
from config import YNAB_TOKEN, logger

BASE_URL = "https://api.ynab.com/v1"


def _headers() -> dict:
    return {"Authorization": f"Bearer {YNAB_TOKEN}"}


def fetch_budgets() -> list[dict]:
    """Fetch all budgets from YNAB. Returns [{id, name}, ...]."""
    if not YNAB_TOKEN:
        raise ValueError("YNAB_API_TOKEN not set in .env")
    resp = requests.get(f"{BASE_URL}/budgets", headers=_headers(), timeout=15)
    resp.raise_for_status()
    budgets = resp.json()["data"]["budgets"]
    result = [{"id": b["id"], "name": b["name"]} for b in budgets]
    logger.info(f"Fetched {len(result)} YNAB budgets")
    return result


def fetch_accounts(budget_id: str) -> list[dict]:
    """
    Fetch all open (non-deleted, non-closed) accounts for a budget.
    Returns [{id, name, type, balance, on_budget}, ...].
    YNAB account types: creditCard, lineOfCredit, checking, savings, cash,
                        otherAsset, otherLiability, mortgage, etc.
    """
    if not YNAB_TOKEN:
        raise ValueError("YNAB_API_TOKEN not set in .env")
    resp = requests.get(
        f"{BASE_URL}/budgets/{budget_id}/accounts",
        headers=_headers(),
        timeout=15,
    )
    resp.raise_for_status()
    accounts = resp.json()["data"]["accounts"]
    result = [
        {
            "id":        a["id"],
            "name":      a["name"],
            "type":      a["type"],
            "balance":   a["balance"] / 1000,
            "on_budget": a.get("on_budget", True),
        }
        for a in accounts
        if not a.get("deleted", False) and not a.get("closed", False)
    ]
    logger.info(f"Fetched {len(result)} YNAB accounts for budget {budget_id}")
    return result
