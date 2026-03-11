"""
Currency normalizer.

Amounts are already converted to ILS by the Excel parser
(sourced from the billing column סכום החיוב).
This module only validates and ensures the DataFrame has
the correct columns — no external API calls.
"""

import pandas as pd
from config import logger


def apply_conversion(df: pd.DataFrame) -> pd.DataFrame:
    """
    Ensure DataFrame has consistent amount columns.
    The parser already sets amount_ils from the card statement.
    This function is a pass-through that fills defaults if needed.
    """
    df = df.copy()

    # Ensure required columns exist with sensible defaults
    if "original_amount" not in df.columns:
        df["original_amount"] = df.get("amount", df.get("amount_ils"))
    if "original_currency" not in df.columns:
        df["original_currency"] = "ILS"
    if "amount_ils" not in df.columns:
        df["amount_ils"] = df["amount"]

    # amount / currency are ILS aliases
    df["amount"]   = df["amount_ils"]
    df["currency"] = "ILS"

    foreign = (df["original_currency"] != "ILS") & df["original_currency"].notna()
    if foreign.any():
        logger.info(
            f"{foreign.sum()} foreign-currency transactions — "
            "ILS amounts taken directly from card statement billing column"
        )

    return df
