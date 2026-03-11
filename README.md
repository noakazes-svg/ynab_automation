# YNAB Automation - Discount Credit Card Importer

A local web dashboard that parses Discount Bank credit card Excel exports and uploads transactions to YNAB via the YNAB API.

---

## Features

- Parse Discount Bank Hebrew credit card Excel files
- Automatic ILS billing amount extraction; foreign-currency original amounts preserved
- Installment detection with per-payment date shifting
- Rule-based merchant categorization with editable mapping
- SQLite local database - no external DB required
- Push transactions to YNAB with duplicate prevention (import_id)
- **Force Re-upload** - deletes previous YNAB transactions and re-uploads with new import IDs
- Dark-theme RTL/Hebrew dashboard

---

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Create `.env`

```env
YNAB_API_TOKEN=your_token_here
YNAB_BUDGET_ID=your_budget_uuid
YNAB_ACCOUNT_ID=your_account_uuid

# Set to true to simulate uploads without sending to YNAB
YNAB_TEST_MODE=false
```

Get your token from https://app.ynab.com/settings/developer

### 3. Run

```bash
python app.py
```

Open http://localhost:5001

---

## Usage

1. **Select budget & account** from the dropdowns at the top
2. **Upload** a Discount Bank Excel file (drag-and-drop or file picker; multiple files supported)
3. Review parsed transactions in the **Transactions** table
4. Click **Upload** next to a file to push it to YNAB
5. Use **Force** to delete the previous YNAB upload for that file and re-upload fresh

---

## Project Structure

```
app.py                   Flask web app (port 5001)
config.py                Environment config and logging
requirements.txt

ingest/
  discount_credit.py     Discount Bank Excel parser

transform/
  categorizer.py         Rule-based categorizer (merchant_mapping.json)
  currency.py            Currency/FX helpers

db/
  database.py            SQLite layer (auto-init on import)

ynab/
  uploader.py            YNAB API v1 uploader
  budgets.py             Fetch budgets & accounts
  categories.py          Fetch & sync categories
  history.py             Import transaction history from YNAB

templates/
  index.html             Dashboard UI

uploads/                 Saved Excel files (canonical name: credit_YYYY-MM.xlsx)
logs/
  app.log                Application log
ynab.db                  SQLite database
```

---

## Excel Format (Discount Bank)

| Column | Hebrew | Description |
|--------|--------|-------------|
| Card | כרטיס | Card name + last 4 digits |
| Merchant | בית עסק | Payee name |
| Txn date | תאריך עסקה | Purchase date |
| Txn amount | סכום העסקה | Amount in original currency |
| Memo | פירוט | Detail / installment info |
| Billing date | תאריך החיוב | Date charged to account |
| Billing amount | סכום החיוב | ILS amount (source of truth) |
| Currency | מטבע העסקה | ISO currency code |

Installment rows (e.g. `10 מ - 12`) are detected automatically.  
The transaction date is shifted forward by (installment_number - 1) months.

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `YNAB_API_TOKEN` | - | YNAB personal access token |
| `YNAB_BUDGET_ID` | - | Default budget UUID |
| `YNAB_ACCOUNT_ID` | - | Default account UUID |
| `YNAB_TEST_MODE` | `false` | When `true`, skips all YNAB API writes |
