"""Rule-based categorizer: maps merchant names to YNAB category IDs."""

import json
from pathlib import Path

import pandas as pd

MAPPING_FILE = Path(__file__).parent / "merchant_mapping.json"


def _load_mapping() -> dict:
    if MAPPING_FILE.exists():
        return json.loads(MAPPING_FILE.read_text(encoding="utf-8"))
    return {}


def categorize(df: pd.DataFrame) -> pd.DataFrame:
    """
    Add a 'category_id' column by matching merchant names (case-insensitive,
    partial match) against merchant_mapping.json.

    merchant_mapping.json format:
        { "NETFLIX": "<ynab-category-uuid>", ... }

    Merchant keys are matched as substrings of the transaction merchant.
    """
    mapping = _load_mapping()

    # Normalise keys to uppercase for matching
    mapping_upper = {k.upper(): v for k, v in mapping.items()}

    def _match(merchant: str) -> str | None:
        m = merchant.upper()
        for key, cat_id in mapping_upper.items():
            if key in m:
                return cat_id
        return None

    df = df.copy()
    df["category_id"] = df["merchant"].apply(_match)
    return df


def save_mapping(mapping: dict):
    MAPPING_FILE.write_text(json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
