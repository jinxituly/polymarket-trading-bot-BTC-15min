"""
utils.py – Shared helpers: logging, timestamping, session tracking.
"""

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import config


# ── Session Logger (JSONL) ───────────────────────────────────────────────────
_session_start = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
_session_file = config.LOG_DIR / f"session_{_session_start}.jsonl"


def log_event(event_type: str, data: Dict[str, Any]) -> None:
    """Append a structured JSON line to the session log."""
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event": event_type,
        **data,
    }
    with open(_session_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


# ── Console Logger ───────────────────────────────────────────────────────────
def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.flush = lambda: sys.stdout.flush()  # force immediate output
        fmt = logging.Formatter(
            "[%(asctime)s] %(levelname)-8s %(name)s  %(message)s",
            datefmt="%H:%M:%S",
        )
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    logger.setLevel(getattr(logging, config.LOG_LEVEL.upper(), logging.INFO))
    logger.propagate = False
    return logger


# ── Helpers ──────────────────────────────────────────────────────────────────
def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ts_iso() -> str:
    return utcnow().isoformat()


def safe_float(val: Any, default: float = 0.0) -> float:
    """Safely convert a value to float."""
    try:
        return float(val)
    except (TypeError, ValueError):
        return default
