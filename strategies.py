"""
strategies.py – Reversal-detection strategies for Polymarket 15-min
crypto markets, tuned for thin order books and 1-second polling.

Each strategy returns a signal in [-1, +1]:
    +1  →  strong bullish (YES / Up side likely to win)
    -1  →  strong bearish (NO / Down side likely to win)
     0  →  neutral / insufficient data

The StrategyEngine combines signals into a composite score.
Confidence accounts for how many strategies are active (not still
warming up), so the bot can enter as soon as enough data exists.

Strategies:
    1. RSI Momentum Reversal       (fast RSI, 8-sample period)
    2. Order-Book Imbalance        (bid/ask depth ratio)
    3. Price Velocity/Deceleration (1st + 2nd derivative)
    4. Mean-Reversion Band         (z-score from rolling mean)
    5. Support/Resistance          (large resting orders)
    6. Price Direction              (simple trend over recent window)
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional

import numpy as np

import config
from orderbook import BookSnapshot
from utils import get_logger

log = get_logger("strategies")


# ── Price History Store ──────────────────────────────────────────────────────

class PriceHistory:
    """Ring-buffer of (timestamp, mid_price) samples for one token."""

    def __init__(self, maxlen: int = config.PRICE_HISTORY_MAXLEN):
        self.prices: Deque[float] = deque(maxlen=maxlen)
        self.timestamps: Deque[float] = deque(maxlen=maxlen)

    def add(self, ts: float, price: float) -> None:
        self.prices.append(price)
        self.timestamps.append(ts)

    @property
    def values(self) -> np.ndarray:
        return np.array(self.prices, dtype=np.float64)

    def __len__(self) -> int:
        return len(self.prices)


# ── Individual Strategy Signals ──────────────────────────────────────────────

def rsi_signal(history: PriceHistory, period: int = config.RSI_PERIOD) -> float:
    """
    Strategy 1 – RSI Momentum Reversal
    Fast RSI with widened bands (35/65) for noisy prediction markets.
    """
    vals = history.values
    if len(vals) < period + 1:
        return 0.0

    deltas = np.diff(vals[-period - 1:])
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)

    avg_gain = np.mean(gains)
    avg_loss = np.mean(losses)

    if avg_loss == 0:
        rsi = 100.0
    else:
        rs = avg_gain / avg_loss
        rsi = 100.0 - (100.0 / (1.0 + rs))

    if rsi <= config.RSI_OVERSOLD:
        strength = (config.RSI_OVERSOLD - rsi) / config.RSI_OVERSOLD
        return min(strength, 1.0)
    elif rsi >= config.RSI_OVERBOUGHT:
        strength = (rsi - config.RSI_OVERBOUGHT) / (100.0 - config.RSI_OVERBOUGHT)
        return -min(strength, 1.0)
    return 0.0


def imbalance_signal(
    yes_book: BookSnapshot,
    no_book: BookSnapshot,
    threshold: float = config.IMBALANCE_THRESHOLD,
) -> float:
    """
    Strategy 2 – Order-Book Imbalance
    No dead zone — even small imbalances produce a signal.
    """
    yes_imb = yes_book.bid_ask_imbalance
    no_imb = no_book.bid_ask_imbalance
    net = yes_imb - no_imb
    signal = math.tanh(net / threshold)
    return max(-1.0, min(1.0, signal))


def velocity_decel_signal(
    history: PriceHistory,
    window: int = config.PRICE_DECEL_WINDOW,
) -> float:
    """
    Strategy 3 – Price Velocity & Deceleration
    Requires a minimum velocity magnitude to avoid noise.
    """
    vals = history.values
    if len(vals) < window + 2:
        return 0.0

    recent = vals[-window:]
    velocity = np.diff(recent)
    avg_velocity = np.mean(velocity)

    if len(velocity) < 2:
        return 0.0
    accel = np.diff(velocity)
    avg_accel = np.mean(accel)

    vel_mag = abs(avg_velocity) + 1e-9

    # Need minimum velocity to avoid triggering on noise
    if abs(avg_velocity) < 0.001:
        return 0.0

    if avg_velocity < 0 and avg_accel > 0:
        strength = min(abs(avg_accel) / vel_mag, 1.0)
        return strength
    if avg_velocity > 0 and avg_accel < 0:
        strength = min(abs(avg_accel) / vel_mag, 1.0)
        return -strength
    return 0.0


def mean_reversion_signal(
    history: PriceHistory,
    std_mult: float = config.MEAN_REVERSION_STD,
) -> float:
    """
    Strategy 4 – Mean-Reversion Band
    Activates after fewer samples (10 vs 20) with tighter band (1.5σ).
    """
    min_samples = config.MEAN_REVERSION_MIN_SAMPLES
    vals = history.values
    if len(vals) < min_samples:
        return 0.0

    mean = np.mean(vals)
    std = np.std(vals)
    if std < 1e-6:
        return 0.0

    current = vals[-1]
    z_score = (current - mean) / std

    if z_score < -std_mult:
        return min(abs(z_score) / (std_mult * 2), 1.0)
    elif z_score > std_mult:
        return -min(abs(z_score) / (std_mult * 2), 1.0)
    return 0.0


def support_resistance_signal(
    book: BookSnapshot,
    current_price: float,
    min_size: float = config.SUPPORT_MIN_SIZE,
) -> float:
    """
    Strategy 5 – Support / Resistance Detection
    Lower min_size (30), wider proximity window (5 cents).
    """
    supports = book.support_levels(min_size)
    resistances = book.resistance_levels(min_size)

    signal = 0.0

    for lvl in supports:
        dist = current_price - lvl.price
        if 0 < dist <= 0.05:
            proximity = 1.0 - (dist / 0.05)
            signal += 0.4 * proximity * min(lvl.size / (min_size * 2), 1.0)

    for lvl in resistances:
        dist = lvl.price - current_price
        if 0 < dist <= 0.05:
            proximity = 1.0 - (dist / 0.05)
            signal -= 0.4 * proximity * min(lvl.size / (min_size * 2), 1.0)

    return max(-1.0, min(1.0, signal))


def price_direction_signal(history: PriceHistory, window: int = 6) -> float:
    """
    Strategy 6 – Price Direction (simple trend)
    Fires with minimal data — compares current vs N samples ago.
    A 5% move = full signal.
    """
    vals = history.values
    if len(vals) < window:
        return 0.0

    old_price = vals[-window]
    new_price = vals[-1]

    if old_price == 0:
        return 0.0

    pct_change = (new_price - old_price) / old_price
    signal = pct_change / 0.05
    return max(-1.0, min(1.0, signal))


# ── Composite Strategy Engine ───────────────────────────────────────────────

@dataclass
class StrategyResult:
    """Output of the composite strategy evaluation."""
    composite_score: float          # [-1, +1]
    confidence: float               # [0, 1]
    recommended_side: Optional[str] # "yes", "no", or None
    signals: Dict[str, float] = field(default_factory=dict)
    reason: str = ""

    @property
    def should_enter(self) -> bool:
        return (
            self.confidence >= config.STRATEGY_CONFIDENCE_THRESHOLD
            and self.recommended_side is not None
        )


class StrategyEngine:
    """
    Combines all strategy signals into a composite score.

    Confidence is computed from:
      - |composite| magnitude
      - Agreement: fraction of active signals pointing the same direction
      - Readiness: fraction of strategies that are past warmup
    This means the bot CAN enter early (with fewer active strategies)
    if the active ones strongly agree.
    """

    WEIGHTS = {
        "rsi":              0.20,
        "imbalance":        0.20,
        "velocity_decel":   0.15,
        "mean_reversion":   0.10,
        "support_resist":   0.10,
        "price_direction":  0.25,
    }

    def __init__(self):
        self._histories: Dict[str, PriceHistory] = {}

    def get_history(self, token_id: str) -> PriceHistory:
        if token_id not in self._histories:
            self._histories[token_id] = PriceHistory()
        return self._histories[token_id]

    def record_price(self, token_id: str, ts: float, price: float) -> None:
        self.get_history(token_id).add(ts, price)

    def clear_history(self, token_id: str) -> None:
        if token_id in self._histories:
            del self._histories[token_id]

    def evaluate(
        self,
        yes_book: BookSnapshot,
        no_book: BookSnapshot,
        yes_token_id: str,
        no_token_id: str,
        time_remaining: float,
    ) -> StrategyResult:
        yes_hist = self.get_history(yes_token_id)

        # ── Compute individual signals ───────────────────────────────
        signals: Dict[str, float] = {}
        signals["rsi"] = rsi_signal(yes_hist)
        signals["imbalance"] = imbalance_signal(yes_book, no_book)
        signals["velocity_decel"] = velocity_decel_signal(yes_hist)
        signals["mean_reversion"] = mean_reversion_signal(yes_hist)
        signals["support_resist"] = support_resistance_signal(
            yes_book, yes_book.mid_price
        )
        signals["price_direction"] = price_direction_signal(yes_hist)

        # ── Weighted composite ───────────────────────────────────────
        composite = sum(
            self.WEIGHTS[name] * signals[name] for name in self.WEIGHTS
        )

        # ── Confidence from active strategy agreement ────────────────
        active_signals = [v for v in signals.values() if abs(v) > 0.01]
        n_active = len(active_signals)
        n_total = len(signals)

        readiness = n_active / n_total if n_total > 0 else 0

        if n_active >= 2:
            bullish = sum(1 for v in active_signals if v > 0)
            bearish = sum(1 for v in active_signals if v < 0)
            agreement = max(bullish, bearish) / n_active
        else:
            agreement = 0.5

        raw_confidence = abs(composite) * (0.5 + 0.5 * agreement) * (0.5 + 0.5 * readiness)

        # ── Time-decay ───────────────────────────────────────────────
        if time_remaining < 30:
            time_factor = 0.2
        elif time_remaining < 60:
            time_factor = 0.4 + 0.6 * (time_remaining - 30) / 30
        elif time_remaining < 120:
            time_factor = 0.7 + 0.3 * (time_remaining - 60) / 60
        else:
            time_factor = 1.0

        confidence = raw_confidence * time_factor

        # ── Recommended side (dead zone at ±0.05) ────────────────────
        recommended_side: Optional[str] = None

        if composite > 0.05:
            recommended_side = "yes"
        elif composite < -0.05:
            recommended_side = "no"

        reason = (
            f"{'Bullish' if composite > 0.05 else 'Bearish' if composite < -0.05 else 'Neutral'}"
            f"={composite:+.3f} conf={confidence:.2f} "
            f"[rsi={signals['rsi']:+.2f} imb={signals['imbalance']:+.2f} "
            f"vel={signals['velocity_decel']:+.2f} mr={signals['mean_reversion']:+.2f} "
            f"sr={signals['support_resist']:+.2f} dir={signals['price_direction']:+.2f}] "
            f"active={n_active}/{n_total} agree={agreement:.0%}"
        )

        return StrategyResult(
            composite_score=composite,
            confidence=confidence,
            recommended_side=recommended_side,
            signals=signals,
            reason=reason,
        )

    def evaluate_dual_entry(
        self,
        yes_book: BookSnapshot,
        no_book: BookSnapshot,
        yes_token_id: str,
        no_token_id: str,
        time_remaining: float,
    ) -> Dict:
        result = self.evaluate(
            yes_book, no_book, yes_token_id, no_token_id, time_remaining
        )

        yes_price = yes_book.best_ask
        no_price = no_book.best_ask
        total_cost = yes_price + no_price

        output = {
            "strategy_result": result,
            "yes_price": yes_price,
            "no_price": no_price,
            "total_cost": total_cost,
            "pair_profit": max(0, 1.0 - total_cost) if total_cost > 0 else 0,
            "buy_both": False,
            "buy_yes": False,
            "buy_no": False,
        }

        target = config.TARGET_ENTRY_PRICE

        # Pair trade: both sides ≤ target → guaranteed profit at resolution
        if yes_price <= target and no_price <= target and total_cost > 0:
            output["buy_both"] = True
            output["reason"] = (
                f"PAIR TRADE: YES@{yes_price:.4f} + NO@{no_price:.4f} "
                f"= {total_cost:.4f} → guaranteed profit ${1.0 - total_cost:.4f}/share"
            )
            return output

        # ── Solo entry as "first leg" of a pair ──────────────────────────
        # Only enter solo if the opposite side is close enough that pair
        # completion is very likely before the market expires.
        # YES side requires higher confidence (YES_CONFIDENCE_PREMIUM).
        yes_threshold = config.STRATEGY_CONFIDENCE_THRESHOLD + config.YES_CONFIDENCE_PREMIUM
        no_threshold = config.STRATEGY_CONFIDENCE_THRESHOLD

        if yes_price <= target and result.should_enter and result.recommended_side == "yes":
            if result.confidence < yes_threshold:
                output["reason"] = (
                    f"Skipped YES@{yes_price:.4f}: conf={result.confidence:.3f} "
                    f"< yes_threshold={yes_threshold:.3f}. {result.reason}"
                )
            elif no_price <= config.SOLO_MAX_OPPOSITE_PRICE:
                output["buy_yes"] = True
                output["reason"] = (
                    f"LEG-IN YES @ {yes_price:.4f}  (NO={no_price:.4f} pair feasible)  {result.reason}"
                )
            else:
                output["reason"] = (
                    f"Skipped YES@{yes_price:.4f}: NO={no_price:.4f} too expensive for pair.  {result.reason}"
                )
        elif no_price <= target and result.should_enter and result.recommended_side == "no":
            # NO side uses base threshold (already checked in should_enter)
            if yes_price <= config.SOLO_MAX_OPPOSITE_PRICE:
                output["buy_no"] = True
                output["reason"] = (
                    f"LEG-IN NO @ {no_price:.4f}  (YES={yes_price:.4f} pair feasible)  {result.reason}"
                )
            else:
                output["reason"] = (
                    f"Skipped NO@{no_price:.4f}: YES={yes_price:.4f} too expensive for pair.  {result.reason}"
                )
        elif yes_price <= target and no_price <= target:
            output["reason"] = (
                f"Both cheap YES={yes_price:.4f} NO={no_price:.4f} "
                f"conf={result.confidence:.2f}<{config.STRATEGY_CONFIDENCE_THRESHOLD}. Wait."
            )
        else:
            output["reason"] = f"No entry: YES={yes_price:.4f} NO={no_price:.4f}  {result.reason}"

        return output
