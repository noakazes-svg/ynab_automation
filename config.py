"""Configuration and logging setup."""

import logging
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR   = Path(__file__).parent
UPLOAD_DIR = BASE_DIR / "uploads"
DB_PATH    = BASE_DIR / "ynab.db"
LOG_PATH   = BASE_DIR / "logs" / "app.log"

UPLOAD_DIR.mkdir(exist_ok=True)
LOG_PATH.parent.mkdir(exist_ok=True)

# YNAB
YNAB_TOKEN     = os.getenv("YNAB_API_TOKEN", "")
YNAB_BUDGET_ID = os.getenv("YNAB_BUDGET_ID", "")
YNAB_ACCOUNT_ID = os.getenv("YNAB_ACCOUNT_ID", "")

# TEST_MODE: when True, no data is sent to YNAB (safe for development)
YNAB_TEST_MODE = os.getenv("YNAB_TEST_MODE", "false").lower() == "true"


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("ynab")
    if logger.handlers:
        return logger
    logger.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(ch)
    return logger


logger = setup_logging()

if YNAB_TEST_MODE:
    logger.warning("YNAB_TEST_MODE is ON — no data will be sent to YNAB")
