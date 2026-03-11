"""Fetch and cache YNAB category groups and categories."""

import requests
from config import YNAB_TOKEN, YNAB_BUDGET_ID, logger

BASE_URL = "https://api.ynab.com/v1"


def _headers() -> dict:
    return {"Authorization": f"Bearer {YNAB_TOKEN}"}


def fetch_categories(budget_id: str = None) -> list[dict]:
    """
    Fetch all non-deleted categories from YNAB.
    Returns list of {id, name, group_name, hidden, deleted}.
    """
    budget_id = budget_id or YNAB_BUDGET_ID
    if not YNAB_TOKEN or not budget_id:
        raise ValueError("YNAB_API_TOKEN and YNAB_BUDGET_ID must be set in .env")

    url = f"{BASE_URL}/budgets/{budget_id}/categories"
    resp = requests.get(url, headers=_headers(), timeout=15)
    resp.raise_for_status()

    groups = resp.json()["data"]["category_groups"]
    categories = []
    for group in groups:
        if group.get("deleted"):
            continue
        for cat in group.get("categories", []):
            categories.append({
                "id":         cat["id"],
                "name":       cat["name"],
                "group_name": group["name"],
                "hidden":     int(cat.get("hidden", False)),
                "deleted":    int(cat.get("deleted", False)),
            })

    logger.info(f"Fetched {len(categories)} YNAB categories")
    return categories
