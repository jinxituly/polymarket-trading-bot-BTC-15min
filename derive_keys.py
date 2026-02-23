"""
derive_keys.py – Derive Polymarket API credentials from the private key
and write them back into .env so they're available to config.py on import.

Usage:
    # Standalone
    python derive_keys.py

    # Programmatic (called by bot.py at startup)
    from derive_keys import ensure_api_creds
    ensure_api_creds()
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from dotenv import load_dotenv
from py_clob_client.client import ClobClient


ENV_PATH = Path(__file__).resolve().parent / ".env"

# Keys that get derived
_CRED_KEYS = ("API_KEY", "API_SECRET", "API_PASSPHRASE")


def _read_env_raw() -> str:
    """Return the raw .env text."""
    return ENV_PATH.read_text(encoding="utf-8")

def _upsert_env(key: str, value: str, text: str) -> str:
    """Insert or replace KEY=value in the raw .env text."""
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.MULTILINE)
    new_line = f"{key}={value}"
    if pattern.search(text):
        return pattern.sub(new_line, text)
    # Not present yet → append after the PRIVATE_KEY block
    return text.rstrip("\n") + f"\n{new_line}\n"


def derive_and_write() -> dict:
    """
    Derive fresh API credentials from PRIVATE_KEY and write them into .env.

    Returns the dict ``{"API_KEY": ..., "API_SECRET": ..., "API_PASSPHRASE": ...}``.
    """
    load_dotenv(dotenv_path=ENV_PATH, override=True)

    private_key = os.getenv("PRIVATE_KEY", "")
    if not private_key:
        raise RuntimeError("PRIVATE_KEY is not set in .env")

    chain_id = int(os.getenv("CHAIN_ID", "137"))
    sig_type = int(os.getenv("SIGNATURE_TYPE", "0"))
    host = os.getenv("CLOB_HOST", "https://clob.polymarket.com")

    print(f"[derive_keys] Deriving API credentials (chain={chain_id}, sig_type={sig_type}) …")

    client = ClobClient(
        host=host,
        key=private_key,
        chain_id=chain_id,
        signature_type=sig_type,
    )
    creds = client.derive_api_key()

    new_vals = {
        "API_KEY": creds.api_key,
        "API_SECRET": creds.api_secret,
        "API_PASSPHRASE": creds.api_passphrase,
    }

    # Patch the .env file
    env_text = _read_env_raw()
    for k, v in new_vals.items():
        env_text = _upsert_env(k, v, env_text)
    ENV_PATH.write_text(env_text, encoding="utf-8")

    print("[derive_keys] .env updated with fresh credentials ✓")
    return new_vals


def ensure_api_creds(force: bool = False) -> dict:
    """
    If API_KEY / API_SECRET / API_PASSPHRASE are already in .env and
    ``force`` is False, return them as-is.  Otherwise derive fresh ones.

    Always returns ``{"API_KEY": ..., "API_SECRET": ..., "API_PASSPHRASE": ...}``.
    """
    load_dotenv(dotenv_path=ENV_PATH, override=True)

    existing = {k: os.getenv(k, "") for k in _CRED_KEYS}

    if not force and all(existing.values()):
        print("[derive_keys] Existing API credentials found in .env – reusing.")
        return existing

    return derive_and_write()


# ── CLI ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    result = derive_and_write()
    for k, v in result.items():
        print(f"  {k} = {v}")
