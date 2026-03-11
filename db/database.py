"""SQLite database layer."""

import sqlite3
from pathlib import Path
from config import DB_PATH


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS transactions (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                transaction_id      TEXT UNIQUE,
                account_name        TEXT,
                date                TEXT NOT NULL,
                merchant            TEXT,
                memo                TEXT,
                original_amount     REAL,
                original_currency   TEXT DEFAULT 'ILS',
                amount_ils          REAL,
                amount              REAL,
                currency            TEXT DEFAULT 'ILS',
                category            TEXT,
                category_id         TEXT,
                ynab_transaction_id TEXT,
                source              TEXT DEFAULT 'file_upload',
                source_file         TEXT,
                ynab_uploaded       INTEGER DEFAULT 0,
                created_at          TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS files (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                filename            TEXT UNIQUE NOT NULL,
                month               TEXT,
                status              TEXT DEFAULT 'parsed',
                transaction_count   INTEGER DEFAULT 0,
                ynab_uploaded_count INTEGER DEFAULT 0,
                created_at          TEXT DEFAULT (datetime('now')),
                ynab_uploaded_at    TEXT
            );

            CREATE TABLE IF NOT EXISTS ynab_categories (
                id          TEXT PRIMARY KEY,
                name        TEXT NOT NULL,
                group_name  TEXT,
                hidden      INTEGER DEFAULT 0,
                deleted     INTEGER DEFAULT 0,
                last_synced TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS upload_log (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                filename        TEXT,
                rows_parsed     INTEGER,
                rows_new        INTEGER,
                rows_dup        INTEGER,
                first_txn_date  TEXT,
                last_txn_date   TEXT,
                uploaded_at     TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS settings (
                key        TEXT PRIMARY KEY,
                value      TEXT,
                updated_at TEXT DEFAULT (datetime('now'))
            );
        """)
    _migrate(get_conn())


def _migrate(conn: sqlite3.Connection):
    with conn:
        # transactions table
        txn_existing = {row[1] for row in conn.execute("PRAGMA table_info(transactions)")}
        txn_cols = {
            "original_amount":     "REAL",
            "original_currency":   "TEXT DEFAULT 'ILS'",
            "amount_ils":          "REAL",
            "category_id":         "TEXT",
            "ynab_transaction_id": "TEXT",
            "source":              "TEXT DEFAULT 'file_upload'",
            "installment":         "TEXT",
            "txn_date":            "TEXT",
        }
        for col, col_type in txn_cols.items():
            if col not in txn_existing:
                conn.execute(f"ALTER TABLE transactions ADD COLUMN {col} {col_type}")

        # upload_log table
        log_existing = {row[1] for row in conn.execute("PRAGMA table_info(upload_log)")}
        log_cols = {
            "first_txn_date": "TEXT",
            "last_txn_date":  "TEXT",
        }
        for col, col_type in log_cols.items():
            if col not in log_existing:
                conn.execute(f"ALTER TABLE upload_log ADD COLUMN {col} {col_type}")


# ── Transactions ──────────────────────────────────────────────────────────────

def insert_transactions(rows: list) -> tuple:
    inserted, skipped = 0, 0
    with get_conn() as conn:
        for row in rows:
            r = dict(row)
            r.setdefault("amount",            r.get("amount_ils", r.get("original_amount", 0)))
            r.setdefault("currency",          "ILS")
            r.setdefault("original_currency", "ILS")
            r.setdefault("amount_ils",        r.get("amount", 0))
            r.setdefault("source",            "file_upload")
            r.setdefault("installment",       None)
            r.setdefault("txn_date",          None)
            try:
                conn.execute(
                    """INSERT INTO transactions
                       (transaction_id, account_name, date, txn_date, merchant, memo,
                        original_amount, original_currency, amount_ils,
                        amount, currency, category, category_id,
                        source_file, source, installment)
                       VALUES (:transaction_id, :account_name, :date, :txn_date, :merchant, :memo,
                               :original_amount, :original_currency, :amount_ils,
                               :amount, :currency, :category, :category_id,
                               :source_file, :source, :installment)""",
                    r,
                )
                inserted += 1
            except sqlite3.IntegrityError:
                skipped += 1
    return inserted, skipped


def get_transactions_page(page: int = 1, per_page: int = 50) -> tuple:
    """Returns (rows, total_count) for the given page."""
    offset = (page - 1) * per_page
    with get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        rows  = conn.execute(
            "SELECT * FROM transactions ORDER BY date DESC, id DESC LIMIT ? OFFSET ?",
            (per_page, offset),
        ).fetchall()
    return rows, total


def get_recent_transactions(limit: int = 100) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM transactions ORDER BY date DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()


def update_transaction_category(transaction_id: str, category_id: str, category_name: str):
    with get_conn() as conn:
        conn.execute(
            "UPDATE transactions SET category_id=?, category=? WHERE transaction_id=?",
            (category_id, category_name, transaction_id),
        )


def mark_uploaded(transaction_ids: list):
    with get_conn() as conn:
        conn.executemany(
            "UPDATE transactions SET ynab_uploaded=1 WHERE transaction_id=?",
            [(tid,) for tid in transaction_ids],
        )


def store_ynab_ids(id_map: dict):
    """Store YNAB transaction UUIDs. id_map = {local_transaction_id: ynab_uuid}."""
    with get_conn() as conn:
        conn.executemany(
            "UPDATE transactions SET ynab_transaction_id=? WHERE transaction_id=?",
            [(ynab_id, tid) for tid, ynab_id in id_map.items()],
        )


def get_ynab_ids_for_file(filename: str) -> list:
    """Return YNAB UUIDs stored for a file (for deletion)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT ynab_transaction_id FROM transactions WHERE source_file=? AND ynab_transaction_id IS NOT NULL",
            (filename,),
        ).fetchall()
    return [r[0] for r in rows]


def reset_upload_status_for_file(filename: str):
    """Mark all transactions in a file as not uploaded (for re-upload)."""
    with get_conn() as conn:
        conn.execute(
            "UPDATE transactions SET ynab_uploaded=0, ynab_transaction_id=NULL WHERE source_file=?",
            (filename,),
        )


# ── Files ─────────────────────────────────────────────────────────────────────

def upsert_file(filename: str, month: str, transaction_count: int):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO files (filename, month, transaction_count)
               VALUES (?, ?, ?)
               ON CONFLICT(filename) DO UPDATE SET
                 transaction_count=excluded.transaction_count""",
            (filename, month, transaction_count),
        )


def mark_file_uploaded(filename: str, uploaded_count: int):
    with get_conn() as conn:
        conn.execute(
            """UPDATE files SET status='uploaded', ynab_uploaded_count=?,
               ynab_uploaded_at=datetime('now') WHERE filename=?""",
            (uploaded_count, filename),
        )


def get_files() -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM files ORDER BY month DESC, created_at DESC"
        ).fetchall()


# ── Categories ────────────────────────────────────────────────────────────────

def upsert_categories(categories: list):
    with get_conn() as conn:
        conn.executemany(
            """INSERT INTO ynab_categories (id, name, group_name, hidden, deleted)
               VALUES (:id, :name, :group_name, :hidden, :deleted)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, group_name=excluded.group_name,
                 hidden=excluded.hidden, deleted=excluded.deleted,
                 last_synced=datetime('now')""",
            categories,
        )


def get_categories() -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM ynab_categories WHERE hidden=0 AND deleted=0 ORDER BY group_name, name"
        ).fetchall()


# ── Settings ──────────────────────────────────────────────────────────────────

def set_setting(key: str, value: str):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO settings (key, value, updated_at)
               VALUES (?, ?, datetime('now'))
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=datetime('now')""",
            (key, value),
        )


def get_setting(key: str, default: str = None) -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


# ── Logs ──────────────────────────────────────────────────────────────────────

def get_upload_logs() -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM upload_log ORDER BY uploaded_at DESC LIMIT 20"
        ).fetchall()


def log_upload(filename: str, rows_parsed: int, rows_new: int, rows_dup: int,
               first_txn_date: str = None, last_txn_date: str = None):
    with get_conn() as conn:
        conn.execute(
            """INSERT INTO upload_log
               (filename, rows_parsed, rows_new, rows_dup, first_txn_date, last_txn_date)
               VALUES (?,?,?,?,?,?)""",
            (filename, rows_parsed, rows_new, rows_dup, first_txn_date, last_txn_date),
        )


# ── Reset ─────────────────────────────────────────────────────────────────────

def delete_file(filename: str):
    """Delete a file and all its transactions/log entries from the local DB."""
    with get_conn() as conn:
        conn.execute("DELETE FROM transactions WHERE source_file=?", (filename,))
        conn.execute("DELETE FROM upload_log WHERE filename=?", (filename,))
        conn.execute("DELETE FROM files WHERE filename=?", (filename,))


def reset_local_data():
    """Delete all local data (transactions, files, logs). Does NOT touch YNAB."""
    with get_conn() as conn:
        for table in ("transactions", "files", "upload_log"):
            conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))


init_db()
