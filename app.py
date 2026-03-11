"""Flask web app - YNAB automation dashboard."""

import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from flask import Flask, jsonify, render_template, request

from config import UPLOAD_DIR, YNAB_TEST_MODE, logger
from db.database import (
    delete_file,
    get_categories,
    get_conn,
    get_files,
    get_recent_transactions,
    get_setting,
    get_transactions_page,
    get_upload_logs,
    get_ynab_ids_for_file,
    insert_transactions,
    log_upload,
    mark_file_uploaded,
    mark_uploaded,
    reset_local_data,
    reset_upload_status_for_file,
    set_setting,
    store_ynab_ids,
    update_transaction_category,
    upsert_categories,
    upsert_file,
)
from ingest.discount_credit import parse_excel
from transform.categorizer import categorize
from transform.currency import apply_conversion
from ynab.uploader import delete_transactions, get_account_balance, upload

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB


def _extract_month(filename: str, df) -> str:
    m = re.search(r"_(\d{2})(\d{2})(\d{4})_", filename)
    if m:
        day, month, year = m.groups()
        return f"{year}-{month}"
    if not df.empty and "date" in df.columns:
        earliest = df["date"].min()
        if earliest and len(str(earliest)) >= 7:
            return str(earliest)[:7]
    return "unknown"


def _billing_month_from_df(df) -> str:
    """Return the most common YYYY-MM billing month from df["date"]."""
    if df.empty or "date" not in df.columns:
        return None
    from collections import Counter
    months = [str(d)[:7] for d in df["date"] if d and len(str(d)) >= 7]
    if not months:
        return None
    return Counter(months).most_common(1)[0][0]


def _history_key(budget_id: str, account_id: str) -> str:
    """Return the settings key for the history-import date, per account."""
    if budget_id and account_id:
        return f"last_history_import_date::{budget_id}::{account_id}"
    return "last_history_import_date"


# ── Pages ─────────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


# ── API: Status ───────────────────────────────────────────────────────────────

@app.route("/api/status")
def api_status():
    budget_id  = request.args.get("budget_id")
    account_id = request.args.get("account_id")

    with get_conn() as conn:
        total   = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        pending = conn.execute("SELECT COUNT(*) FROM transactions WHERE ynab_uploaded=0 AND source='file_upload'").fetchone()[0]
    ynab_balance = get_account_balance(budget_id=budget_id, account_id=account_id)
    logs = get_upload_logs()

    return jsonify({
        "total_transactions": total,
        "pending_upload":     pending,
        "ynab_balance":       ynab_balance,
        "test_mode":          YNAB_TEST_MODE,
        "history_imported_up_to": get_setting(_history_key(budget_id, account_id)),
        "recent_uploads": [
            {
                "filename":       l["filename"],
                "rows_parsed":    l["rows_parsed"],
                "rows_new":       l["rows_new"],
                "rows_dup":       l["rows_dup"],
                "first_txn_date": l["first_txn_date"],
                "last_txn_date":  l["last_txn_date"],
                "uploaded_at":    l["uploaded_at"],
            }
            for l in logs
        ],
    })


# ── API: Transactions (paginated) ─────────────────────────────────────────────

@app.route("/api/transactions")
def api_transactions():
    page     = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 50))
    rows, total = get_transactions_page(page, per_page)
    total_pages = max(1, -(-total // per_page))
    return jsonify({
        "transactions": [dict(r) for r in rows],
        "page":         page,
        "per_page":     per_page,
        "total":        total,
        "total_pages":  total_pages,
    })


@app.route("/api/transactions/<transaction_id>/category", methods=["PATCH"])
def api_update_category(transaction_id):
    data = request.get_json()
    update_transaction_category(transaction_id, data.get("category_id", ""), data.get("category_name", ""))
    return jsonify({"ok": True})


# ── API: Files ────────────────────────────────────────────────────────────────

@app.route("/api/files")
def api_files():
    return jsonify([dict(f) for f in get_files()])


@app.route("/api/files/<path:filename>", methods=["DELETE"])
def api_delete_file(filename):
    """Delete a file's transactions and log entries from local DB."""
    try:
        delete_file(filename)
        # Also remove the physical file from uploads dir if it still exists
        phys = UPLOAD_DIR / filename
        if phys.exists():
            phys.unlink()
        logger.info(f"Deleted file '{filename}' and its transactions")
        return jsonify({"ok": True})
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500


# ── API: Upload ───────────────────────────────────────────────────────────────

@app.route("/api/upload", methods=["POST"])
def api_upload():
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f = request.files["file"]
    if not f.filename:
        return jsonify({"error": "Empty filename"}), 400

    # Save to a temporary path first
    save_path = UPLOAD_DIR / f.filename
    f.save(save_path)

    try:
        df = parse_excel(save_path)
        if df.empty:
            return jsonify({"error": "No transactions found in file"}), 400

        df = apply_conversion(df)
        df = categorize(df)
        df["source"] = "file_upload"

        # Derive canonical filename from billing month in the data
        billing_month = _billing_month_from_df(df)
        if billing_month:
            std_filename = f"credit_{billing_month}.xlsx"
        else:
            std_filename = f.filename

        # Rename the saved file to the canonical name
        std_path = UPLOAD_DIR / std_filename
        if std_path != save_path:
            import shutil
            shutil.move(str(save_path), str(std_path))

        # Stamp every row with the canonical filename
        df["source_file"] = std_filename

        month = billing_month or _extract_month(f.filename, df)
        rows  = df.to_dict(orient="records")
        inserted, skipped = insert_transactions(rows)

        # Use purchase date (txn_date) for the range display; fall back to billing date
        import pandas as pd
        date_col = "txn_date" if ("txn_date" in df.columns and df["txn_date"].replace("", None).notna().any()) else "date"
        first_date = last_date = None
        if not df.empty and date_col in df.columns:
            valid = df[date_col].replace("", None).dropna()
            if not valid.empty:
                first_date = str(valid.min())[:10]
                last_date  = str(valid.max())[:10]

        log_upload(std_filename, len(rows), inserted, skipped, first_date, last_date)
        upsert_file(std_filename, month, len(rows))

        logger.info(f"Upload '{std_filename}': {inserted} new, {skipped} duplicates")
        return jsonify({
            "parsed":     len(rows),
            "inserted":   inserted,
            "duplicates": skipped,
            "month":      month,
            "filename":   std_filename,
        })
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500


# ── API: Push to YNAB ─────────────────────────────────────────────────────────

@app.route("/api/push-to-ynab", methods=["POST"])
def api_push_to_ynab():
    filename   = request.args.get("filename")
    body       = request.get_json(silent=True) or {}
    budget_id  = request.args.get("budget_id")  or body.get("budget_id")
    account_id = request.args.get("account_id") or body.get("account_id")

    with get_conn() as conn:
        if filename:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE ynab_uploaded=0 AND source_file=? ORDER BY date",
                (filename,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM transactions WHERE ynab_uploaded=0 AND source='file_upload' ORDER BY date"
            ).fetchall()

    if not rows:
        return jsonify({"message": "Nothing to upload", "uploaded": 0, "duplicates": 0, "test_mode": YNAB_TEST_MODE})

    import pandas as pd
    df = pd.DataFrame([dict(r) for r in rows])

    try:
        result = upload(df, budget_id=budget_id, account_id=account_id)

        # Mark newly created transactions as uploaded and store YNAB IDs
        if result.get("transaction_ids"):
            mark_uploaded(result["transaction_ids"])
        if result.get("ynab_id_map"):
            store_ynab_ids(result["ynab_id_map"])

        # Also mark YNAB-side duplicates as uploaded — they already exist in YNAB
        # so they should not remain as "Pending" in our local DB.
        if result.get("ynab_duplicate_ids"):
            mark_uploaded(result["ynab_duplicate_ids"])

        if filename:
            mark_file_uploaded(filename, result.get("uploaded", 0))
        return jsonify(result)
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500



# ── API: Force Push to YNAB ───────────────────────────────────────────────────────

@app.route("/api/force-push-to-ynab", methods=["POST"])
def api_force_push_to_ynab():
    """Delete existing YNAB transactions for a file, then re-upload fresh."""
    import time, json as _json
    filename   = request.args.get("filename")
    body       = request.get_json(silent=True) or {}
    budget_id  = request.args.get("budget_id")  or body.get("budget_id")
    account_id = request.args.get("account_id") or body.get("account_id")
    settings_key = f"force_ynab_ids::{filename}" if filename else "force_ynab_ids"

    try:
        # Step 1: delete previously force-uploaded YNAB transactions for this file
        stored = get_setting(settings_key)
        if stored:
            ynab_ids = _json.loads(stored)
            if ynab_ids:
                deleted = delete_transactions(ynab_ids, budget_id=budget_id)
                logger.info(f"Force push: deleted {deleted} YNAB transactions for '{filename}'")
            set_setting(settings_key, _json.dumps([]))

        # Step 2: reset local upload flags
        if filename:
            reset_upload_status_for_file(filename)

        # Step 3: fetch all transactions for the file
        with get_conn() as conn:
            if filename:
                rows = conn.execute(
                    "SELECT * FROM transactions WHERE source_file=? ORDER BY date",
                    (filename,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM transactions WHERE source='file_upload' ORDER BY date"
                ).fetchall()

        if not rows:
            return jsonify({"message": "Nothing to upload", "uploaded": 0, "duplicates": 0})

        import pandas as pd
        df = pd.DataFrame([dict(r) for r in rows])

        # Always use a new suffix so YNAB accepts even if import_ids were seen before
        suffix = f":f{int(time.time())}"
        result = upload(df, budget_id=budget_id, account_id=account_id, force_suffix=suffix)

        # Store the new YNAB UUIDs so next Force push can delete them
        new_ynab_ids = list(result.get("ynab_id_map", {}).values())
        set_setting(settings_key, _json.dumps(new_ynab_ids))

        if result.get("transaction_ids"):
            mark_uploaded(result["transaction_ids"])
        if result.get("ynab_id_map"):
            store_ynab_ids(result["ynab_id_map"])

        if filename:
            mark_file_uploaded(filename, result.get("uploaded", 0))
        return jsonify(result)
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500

# ── API: Reset ────────────────────────────────────────────────────────────────

@app.route("/api/reset", methods=["POST"])
def api_reset():
    """Clear all local data (transactions, files, logs). Does NOT touch YNAB."""
    try:
        reset_local_data()
        for f in UPLOAD_DIR.iterdir():
            if f.is_file():
                f.unlink()
        from config import LOG_PATH
        LOG_PATH.write_text("", encoding="utf-8")
        logger.info("Environment reset via /api/reset")
        return jsonify({"ok": True, "message": "Local data cleared. YNAB data untouched."})
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500


# ── API: YNAB Budgets ─────────────────────────────────────────────────────────

@app.route("/api/ynab/budgets")
def api_ynab_budgets():
    from ynab.budgets import fetch_budgets
    try:
        budgets = fetch_budgets()
        if YNAB_TEST_MODE:
            budgets = [b for b in budgets if "TEST" in b["name"].upper()]
        return jsonify(budgets)
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500


# ── API: YNAB Accounts ────────────────────────────────────────────────────────

@app.route("/api/ynab/accounts")
def api_ynab_accounts():
    from ynab.budgets import fetch_accounts
    budget_id = request.args.get("budget_id")
    if not budget_id:
        return jsonify({"error": "budget_id is required"}), 400
    try:
        accounts = fetch_accounts(budget_id)
        return jsonify(accounts)
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500


# ── API: YNAB Categories ──────────────────────────────────────────────────────

@app.route("/api/ynab/categories")
def api_ynab_categories_get():
    return jsonify([dict(c) for c in get_categories()])


@app.route("/api/ynab/categories/sync", methods=["POST"])
def api_ynab_categories_sync():
    from ynab.categories import fetch_categories
    body      = request.get_json(silent=True) or {}
    budget_id = body.get("budget_id") or request.args.get("budget_id")
    try:
        cats = fetch_categories(budget_id=budget_id)
        upsert_categories(cats)
        return jsonify({"synced": len(cats), "categories": cats})
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500


# ── API: YNAB History ─────────────────────────────────────────────────────────

@app.route("/api/ynab/import-history", methods=["POST"])
def api_import_history():
    from ynab.history import fetch_history
    body       = request.get_json(silent=True) or {}
    since      = body.get("since_date")
    budget_id  = body.get("budget_id")
    account_id = body.get("account_id")
    try:
        df = fetch_history(since_date=since, budget_id=budget_id, account_id=account_id)
        if df.empty:
            return jsonify({"message": "No transactions found", "imported": 0})

        rows = df.to_dict(orient="records")
        inserted, skipped = insert_transactions(rows)

        if not df.empty and "date" in df.columns:
            latest = df["date"].max()
            if latest:
                hist_key = _history_key(budget_id, account_id)
                set_setting(hist_key, str(latest)[:10])

        return jsonify({
            "imported":      inserted,
            "duplicates":    skipped,
            "total_fetched": len(rows),
            "latest_date":   get_setting(_history_key(budget_id, account_id)),
        })
    except Exception as e:
        logger.error(traceback.format_exc())
        return jsonify({"error": str(e)}), 500


# ── API: Merchant mapping ─────────────────────────────────────────────────────

@app.route("/api/merchant-mapping", methods=["GET"])
def api_get_mapping():
    from transform.categorizer import _load_mapping
    return jsonify(_load_mapping())


@app.route("/api/merchant-mapping", methods=["POST"])
def api_save_mapping():
    from transform.categorizer import save_mapping
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify({"error": "Expected JSON object"}), 400
    save_mapping(data)
    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(debug=True, port=5001)
