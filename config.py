"""
config.py – Central configuration for the Polymarket Up/Down crypto bot.
Loads values from .env and exposes typed constants.

Tuned for 15-min prediction markets with thin order books.
"""

import os
from pathlib import Path
from typing import Dict, List
from dotenv import load_dotenv

# ── Load .env ────────────────────────────────────────────────────────────────
env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=env_path)

# ── Wallet / Auth ────────────────────────────────────────────────────────────
PRIVATE_KEY: str = os.getenv("PRIVATE_KEY", "")
API_KEY: str = os.getenv("API_KEY", "")
API_SECRET: str = os.getenv("API_SECRET", "")
API_PASSPHRASE: str = os.getenv("API_PASSPHRASE", "")
CHAIN_ID: int = int(os.getenv("CHAIN_ID", "137"))
SIGNATURE_TYPE: int = int(os.getenv("SIGNATURE_TYPE", "0"))

# ── API Hosts ────────────────────────────────────────────────────────────────
CLOB_HOST: str = os.getenv("CLOB_HOST", "https://clob.polymarket.com")
GAMMA_HOST: str = os.getenv("GAMMA_HOST", "https://gamma-api.polymarket.com")

# ── Mode ─────────────────────────────────────────────────────────────────────
DRY_RUN: bool = os.getenv("DRY_RUN", "true").lower() == "true"

# ── Trading Parameters ──────────────────────────────────────────────────────
TARGET_ENTRY_PRICE: float = float(os.getenv("TARGET_ENTRY_PRICE", "0.49"))
MAX_POSITION_SIZE: float = float(os.getenv("MAX_POSITION_SIZE", "50"))
MAX_TOTAL_EXPOSURE: float = float(os.getenv("MAX_TOTAL_EXPOSURE", "200"))
MIN_TIME_REMAINING_SEC: int = int(os.getenv("MIN_TIME_REMAINING_SEC", "120"))
STRATEGY_CONFIDENCE_THRESHOLD: float = float(
    os.getenv("STRATEGY_CONFIDENCE_THRESHOLD", "0.30")
)
POLL_INTERVAL_SEC: float = float(os.getenv("POLL_INTERVAL_SEC", "1"))

# ── Stop-Loss Parameters ─────────────────────────────────────────────────────
STOP_LOSS_ENABLED: bool = os.getenv("STOP_LOSS_ENABLED", "true").lower() == "true"
STOP_LOSS_PRICE: float = float(os.getenv("STOP_LOSS_PRICE", "0.22"))
TRAILING_STOP_ENABLED: bool = os.getenv("TRAILING_STOP_ENABLED", "true").lower() == "true"
TRAILING_STOP_DISTANCE: float = float(os.getenv("TRAILING_STOP_DISTANCE", "0.15"))
EMERGENCY_EXIT_PRICE: float = float(os.getenv("EMERGENCY_EXIT_PRICE", "0.20"))
TIME_BASED_EXIT_SEC: int = int(os.getenv("TIME_BASED_EXIT_SEC", "60"))
MIN_HOLD_SEC: float = float(os.getenv("MIN_HOLD_SEC", "30"))
COOLDOWN_AFTER_STOPOUT_SEC: float = float(os.getenv("COOLDOWN_AFTER_STOPOUT_SEC", "60"))
PAIR_EXIT_THRESHOLD: float = float(os.getenv("PAIR_EXIT_THRESHOLD", "0.93"))
SOLO_MAX_OPPOSITE_PRICE: float = float(os.getenv("SOLO_MAX_OPPOSITE_PRICE", "0.55"))

# ── Bankroll & Position Sizing ───────────────────────────────────────────────
BANKROLL: float = float(os.getenv("BANKROLL", "1000"))
ENTRY_SIZE_USDC: float = float(os.getenv("ENTRY_SIZE_USDC", "10"))

# ── Tracked Assets ──────────────────────────────────────────────────────────
TRACKED_ASSETS = ["BTC", "ETH", "SOL", "XRP"]

# Active/Blocked asset filter — ACTIVE_ASSETS takes precedence
_active_str = os.getenv("ACTIVE_ASSETS", "")  # comma-separated, e.g. "SOL,XRP"
_blocked_str = os.getenv("BLOCKED_ASSETS", "")  # comma-separated, e.g. "BTC,ETH"
ACTIVE_ASSETS: List[str] = (
    [a.strip().upper() for a in _active_str.split(",") if a.strip()]
    if _active_str else TRACKED_ASSETS
)
BLOCKED_ASSETS: List[str] = (
    [a.strip().upper() for a in _blocked_str.split(",") if a.strip()]
    if _blocked_str else []
)
# Final tradeable set: ACTIVE minus BLOCKED
TRADEABLE_ASSETS: List[str] = [
    a for a in ACTIVE_ASSETS if a not in BLOCKED_ASSETS
]

# ── YES-Side Confidence Premium ─────────────────────────────────────────────
YES_CONFIDENCE_PREMIUM: float = float(os.getenv("YES_CONFIDENCE_PREMIUM", "0.15"))

# ── Entry Timing Filter ─────────────────────────────────────────────────────
MAX_ENTRY_TIME_REMAINING_SEC: float = float(os.getenv("MAX_ENTRY_TIME_REMAINING_SEC", "600"))

# ── Position Sizing by Asset ────────────────────────────────────────────────
SIZE_MULTIPLIERS: Dict[str, float] = {}
for _asset in TRACKED_ASSETS:
    _env_key = f"SIZE_MULTIPLIER_{_asset}"
    SIZE_MULTIPLIERS[_asset] = float(os.getenv(_env_key, "1.0"))

# ── Drawdown Circuit Breaker ────────────────────────────────────────────────
DRAWDOWN_PAUSE_THRESHOLD: float = float(os.getenv("DRAWDOWN_PAUSE_THRESHOLD", "-15.0"))
DRAWDOWN_PAUSE_HOURS: float = float(os.getenv("DRAWDOWN_PAUSE_HOURS", "2"))

# ── Mid-Life Underwater Exit ────────────────────────────────────────────────
MIDLIFE_EXIT_FRACTION: float = float(os.getenv("MIDLIFE_EXIT_FRACTION", "0.50"))
MIDLIFE_EXIT_LOSS_PCT: float = float(os.getenv("MIDLIFE_EXIT_LOSS_PCT", "0.30"))

# ── Auto-Summary ────────────────────────────────────────────────────────────
AUTO_SUMMARY_INTERVAL: int = int(os.getenv("AUTO_SUMMARY_INTERVAL", "50"))

# ── Strategy Hyper-parameters ────────────────────────────────────────────────
# Tuned for 1-second polling on thin 15-min prediction markets.
# At 1s poll: 8 samples = 8 seconds warmup for RSI (was 14 → 14s+ with old 5s poll = 70s)
RSI_PERIOD: int = int(os.getenv("RSI_PERIOD", "8"))
RSI_OVERSOLD: float = float(os.getenv("RSI_OVERSOLD", "35"))
RSI_OVERBOUGHT: float = float(os.getenv("RSI_OVERBOUGHT", "65"))
IMBALANCE_THRESHOLD: float = float(os.getenv("IMBALANCE_THRESHOLD", "1.0"))
PRICE_DECEL_WINDOW: int = int(os.getenv("PRICE_DECEL_WINDOW", "4"))
MEAN_REVERSION_STD: float = float(os.getenv("MEAN_REVERSION_STD", "1.5"))
MEAN_REVERSION_MIN_SAMPLES: int = int(os.getenv("MEAN_REVERSION_MIN_SAMPLES", "10"))
SUPPORT_MIN_SIZE: float = float(os.getenv("SUPPORT_MIN_SIZE", "30"))
PRICE_HISTORY_MAXLEN: int = int(os.getenv("PRICE_HISTORY_MAXLEN", "500"))

# ── Market Refresh ───────────────────────────────────────────────────────────
MARKET_REFRESH_CYCLES: int = int(os.getenv("MARKET_REFRESH_CYCLES", "30"))

# ── Logging / Paths ──────────────────────────────────────────────────────────
LOG_LEVEL: str = os.getenv("LOG_LEVEL", "INFO")
LOG_DIR: Path = Path(__file__).resolve().parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
TRADES_DIR: Path = Path(__file__).resolve().parent / "trades"
TRADES_DIR.mkdir(exist_ok=True)
