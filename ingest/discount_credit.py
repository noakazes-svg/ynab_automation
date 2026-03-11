"""
Parser for Discount bank credit card Excel export (Hebrew: כרטיסי אשראי).

Currency handling:
  The Excel billing column (סכום החיוב) already contains the final ILS
  amount charged to the account — including bank conversion for foreign
  transactions. We read it directly; no external exchange-rate API is needed.

  For each transaction:
    original_amount   = סכום העסקה   (amount in original currency)
    original_currency = מטבע העסקה   (ISO code, e.g. USD / EUR / ILS)
    amount_ils        = סכום החיוב   (ILS billed amount — source of truth)

  When billing amount is 0 or missing (pending / not yet billed),
  amount_ils falls back to original_amount (ILS transactions only).
"""

import calendar
import hashlib
import re
from datetime import date as _date
from datetime import datetime
from pathlib import Path

import openpyxl
import pandas as pd

# Column header row marker
_H0 = "\u05db\u05e8\u05d8\u05d9\u05e1"        # כרטיס
_H1 = "\u05d1\u05d9\u05ea \u05e2\u05e1\u05e7" # בית עסק

# Column names
_COL_CARD        = "\u05db\u05e8\u05d8\u05d9\u05e1"
_COL_MERCHANT    = "\u05d1\u05d9\u05ea \u05e2\u05e1\u05e7"
_COL_DATE_TXN    = "\u05ea\u05d0\u05e8\u05d9\u05da \u05e2\u05e1\u05e7\u05d4"
_COL_AMOUNT_TXN  = "\u05e1\u05db\u05d5\u05dd \u05d4\u05e2\u05e1\u05e7\u05d4"
_COL_MEMO        = "\u05e4\u05d9\u05e8\u05d5\u05d8"
_COL_DATE_BILL   = "\u05ea\u05d0\u05e8\u05d9\u05da \u05d4\u05d7\u05d9\u05d5\u05d1"
_COL_AMOUNT_BILL = "\u05e1\u05db\u05d5\u05dd \u05d4\u05d7\u05d9\u05d5\u05d1"
_COL_CURRENCY    = "\u05de\u05d8\u05d1\u05e2 \u05d4\u05e2\u05e1\u05e7\u05d4"

# Amount embedded in memo, e.g. "13.50 ש\"ח שהועברו כזיכוי לעו\"ש"
_MEMO_AMOUNT_RE = re.compile(r'(\d+\.?\d*)\s+ש["\u05f4]ח')

# Installment patterns in memo (פירוט).
# Slash notation (e.g. "2/12") is intentionally NOT matched — it causes false
# positives with month/year references such as "08/25" in fee descriptions.
#
# Supported Hebrew formats (Discount bank):
#   "תשלום 10 מתוך 12"  full form
#   "10 מתוך 12"         without prefix
#   "10 מ - 12"          actual format: מ with space-dash-space separator
#   "10 מ 12"            מ with plain space
#   "מ - 10 12"          מ as header with dash
_INST_RE_HEB = re.compile(
    r'(?:\u05ea\u05e9\u05dc\u05d5\u05dd\s+)?(\d+)\s+\u05de(?:\u05ea\u05d5\u05da)?[\s\-]+(\d+)'
    r'|\u05de[\s\-]+(\d+)[\s\-]+(\d+)'
)


def _add_months(date_str: str, months: int) -> str:
    """Return date_str shifted forward by `months` calendar months."""
    if not date_str:
        return date_str
    d = _date.fromisoformat(date_str)
    m = d.month - 1 + months
    year = d.year + m // 12
    month = m % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return _date(year, month, day).strftime("%Y-%m-%d")


def _parse_installment(memo: str):
    """Return (current, total) installment numbers, or (None, None).
    Slash notation (08/25, 2/12) is intentionally not matched — too ambiguous.
    """
    if not memo:
        return None, None
    m = _INST_RE_HEB.search(memo)
    if m:
        # Two alternative capture groups: (1,2) for "N מ M" forms, (3,4) for "מ N M"
        if m.group(1) is not None:
            return int(m.group(1)), int(m.group(2))
        else:
            return int(m.group(3)), int(m.group(4))
    return None, None


def _is_header_row(row):
    return len(row) >= 2 and row[0] == _H0 and row[1] == _H1


def _is_transaction_row(row, col_idx):
    card_val = row[col_idx.get(_COL_CARD, 0)]
    if not isinstance(card_val, str):
        return False
    # Hebrew card name + 4-digit number, e.g. "ויזה 5448"
    return bool(re.match(r"^[\u05d0-\u05ea]+\s+\d{4}", card_val.strip()))


def _make_id(date, ils_amount, merchant, card):
    raw = "DISC:{}:{:.2f}:{}:{}".format(date, ils_amount, merchant, card)
    return hashlib.md5(raw.encode()).hexdigest()


def _parse_date(val):
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def _safe_float(val):
    try:
        return float(val) if val is not None else None
    except (ValueError, TypeError):
        return None


def parse_excel(file_path):
    """
    Parse a Discount bank credit card Excel export.

    Returns a DataFrame with columns:
        transaction_id, account_name, date, merchant, memo,
        original_amount, original_currency,
        amount_ils, amount, currency,
        category, source_file
    """
    wb = openpyxl.load_workbook(file_path, data_only=True)
    ws = wb.active
    all_rows = list(ws.iter_rows(values_only=True))

    # Extract account name (row containing "חשבון:")
    account_name = ""
    for row in all_rows[:5]:
        cell = row[0]
        if isinstance(cell, str) and "\u05d7\u05e9\u05d1\u05d5\u05df:" in cell:
            account_name = cell.strip()
            break

    transactions = []
    col_idx = {}

    for row in all_rows:
        if all(v is None for v in row):
            continue

        if _is_header_row(row):
            col_idx = {str(v).strip(): i for i, v in enumerate(row) if v is not None}
            continue

        if not col_idx:
            continue

        if not _is_transaction_row(row, col_idx):
            continue

        # ── Basic fields ────────────────────────────────────────────────────
        merchant = str(row[col_idx[_COL_MERCHANT]]).strip() if _COL_MERCHANT in col_idx else ""
        memo     = str(row[col_idx[_COL_MEMO]]).strip()     if _COL_MEMO     in col_idx else ""
        card     = str(row[col_idx[_COL_CARD]]).strip()     if _COL_CARD     in col_idx else ""

        # ── Dates ───────────────────────────────────────────────────────────
        date_bill = _parse_date(row[col_idx[_COL_DATE_BILL]]) if _COL_DATE_BILL in col_idx else None
        date_txn  = _parse_date(row[col_idx[_COL_DATE_TXN]])  if _COL_DATE_TXN  in col_idx else None
        # date is resolved after installment detection below

        # ── Currency and amounts ────────────────────────────────────────────
        # original_currency: what the merchant charged in (USD / EUR / ILS)
        currency_val = row[col_idx[_COL_CURRENCY]] if _COL_CURRENCY in col_idx else None
        original_currency = str(currency_val).strip() if currency_val else "ILS"

        # original_amount: transaction amount in the original currency
        original_amount = _safe_float(
            row[col_idx[_COL_AMOUNT_TXN]] if _COL_AMOUNT_TXN in col_idx else None
        ) or 0.0

        # amount_ils: the ILS amount already printed on the card statement.
        # This is the authoritative value — it includes the bank's exchange
        # rate and fees. We do NOT call any external API.
        bill_val = _safe_float(
            row[col_idx[_COL_AMOUNT_BILL]] if _COL_AMOUNT_BILL in col_idx else None
        )

        if bill_val is not None and bill_val != 0:
            # Billing amount present — use it as the ILS amount
            amount_ils = bill_val
        else:
            # Not yet billed (pending) — transaction is in ILS already
            amount_ils = original_amount
            original_currency = "ILS"  # treat as domestic if not yet converted

        # Last resort: both columns are 0 but memo contains "X ש"ח" (e.g. discount credit)
        if amount_ils == 0 and memo:
            m_amt = _MEMO_AMOUNT_RE.search(memo)
            if m_amt:
                val = float(m_amt.group(1))
                # זיכוי = credit/refund → negative amount_ils → positive in YNAB
                amount_ils = -val if "\u05d6\u05d9\u05db\u05d5\u05d9" in memo else val

        # For ILS transactions, don't store redundant original fields
        is_foreign = original_currency != "ILS"

        # ── Installment enrichment ──────────────────────────────────────────
        inst_curr, inst_total = _parse_installment(memo)
        # The Hebrew מתוך/מ pattern is the sole installment gate — no amount check,
        # since some banks store only the per-installment amount in both columns.
        is_installment = bool(inst_curr and inst_total and inst_total > 1 and not is_foreign)
        if is_installment:
            total_price = original_amount if original_amount and original_amount > amount_ils else amount_ils * inst_total
            # Store installment fraction separately; keep memo clean for YNAB
            installment = f"{inst_curr}/{inst_total}"
            # Strip Hebrew installment text, leave anything else (e.g. merchant detail)
            clean = _INST_RE_HEB.sub("", memo).strip().strip(" -–/")
            final_memo = (f"{clean} | " if clean else "") + f"Payment {inst_curr}/{inst_total} (\u20aa{total_price:.0f} total)"
            # Date = purchase date + (installment_number - 1) months
            date = _add_months(date_txn or date_bill or "", inst_curr - 1)
        else:
            installment = None
            final_memo = memo.strip() if memo and memo.strip() else ""
            # Regular transaction: use purchase date
            date = date_txn or date_bill or ""

        tid = _make_id(date, amount_ils, merchant, card)

        transactions.append({
            "transaction_id":    tid,
            "account_name":      account_name,
            "date":              date,
            "txn_date":          date_txn or "",    # original purchase date (for reference)
            "merchant":          merchant,
            "memo":              final_memo,
            "installment":       installment,       # e.g. "3/12", None for non-installments
            # Original currency info (only meaningful for foreign transactions)
            "original_amount":   original_amount if is_foreign else None,
            "original_currency": original_currency if is_foreign else "ILS",
            # ILS amounts — what goes to YNAB
            "amount_ils":        amount_ils,
            "amount":            amount_ils,
            "currency":          "ILS",
            "category":          None,
            "source_file":       str(Path(file_path).name),
        })

    return pd.DataFrame(transactions)
