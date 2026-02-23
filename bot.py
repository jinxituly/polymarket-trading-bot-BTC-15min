#!/usr/bin/env python3
"""
bot.py – Main Polymarket Up/Down crypto bot.

Lifecycle:
    1. Authenticate with CLOB (private key → signer + API creds)
    2. Discover active Up/Down markets for BTC, ETH, SOL, XRP
    3. Poll order books every second, feed data to strategy engine
    4. When entry conditions are met → place limit orders at ≤46c
    5. Seamlessly rotate to new markets as old ones close

Run:
    python bot.py
"""

from __future__ import annotations

import signal
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set
from py_clob_client.client import ClobClient
from py_clob_client.clob_types import ApiCreds, OrderArgs, OrderType
from py_clob_client.order_builder.constants import BUY, SELL
import config
from derive_keys import ensure_api_creds
from market_finder import Market15Min, MarketFinder
from orderbook import OrderBookAnalyzer
from strategies import StrategyEngine
import trade_journal
from utils import get_logger, log_event, ts_iso

log = get_logger("bot")


# ── Data Types ───────────────────────────────────────────────────────────────

@dataclass
class Position:
    token_id: str
    side: str           # "yes" or "no"
    asset: str
    size: float
    entry_price: float
    condition_id: str = ""
    order_id: str = ""
    filled: bool = False
    closed: bool = False
    close_reason: str = ""
    high_water_mark: float = 0.0
    trailing_stop_level: float = 0.0
    entry_time: float = 0.0
    trade_id: str = ""
    is_leg_in: bool = False  # solo entry waiting for pair completion

    def __post_init__(self):
        if self.high_water_mark == 0.0:
            self.high_water_mark = self.entry_price
        if self.trailing_stop_level == 0.0 and config.TRAILING_STOP_ENABLED:
            self.trailing_stop_level = max(
                self.entry_price - config.TRAILING_STOP_DISTANCE, 0.01
            )
        if self.entry_time == 0.0:
            self.entry_time = time.time()


@dataclass
class BotState:
    running: bool = True
    total_exposure: float = 0.0
    bankroll: float = 0.0
    positions: List[Position] = field(default_factory=list)
    active_order_ids: Set[str] = field(default_factory=set)
    markets: Dict[str, Market15Min] = field(default_factory=dict)
    cycle: int = 0
    _active_slugs: Dict[str, str] = field(default_factory=dict)
    # Track last logged state per asset to reduce spam
    _last_log: Dict[str, str] = field(default_factory=dict)
    # Per-asset cooldown after stop-out (asset -> timestamp of last stop-out)
    _cooldowns: Dict[str, float] = field(default_factory=dict)
    # Drawdown circuit breaker: asset -> pause-until timestamp
    _asset_paused_until: Dict[str, float] = field(default_factory=dict)
    # Per-asset rolling PnL for drawdown tracking
    _rolling_pnl: Dict[str, float] = field(default_factory=dict)
    # Trade counter for auto-summary and validation
    _closed_trade_count: int = 0
    _last_summary_at: int = 0


# ── Bot Core ─────────────────────────────────────────────────────────────────

class PolymarketBot:

    def __init__(self):
        self.state = BotState()
        self.strategy = StrategyEngine()
        self.finder = MarketFinder()

        self.state.bankroll = trade_journal.get_current_bankroll(config.BANKROLL)
        log.info("Bankroll: $%.2f  (initial=$%.2f)", self.state.bankroll, config.BANKROLL)

        # Derive fresh API credentials and update .env
        log.info("Deriving API credentials from private key …")
        fresh = ensure_api_creds(force=True)
        # Reload config so it picks up the new values
        config.API_KEY = fresh["API_KEY"]
        config.API_SECRET = fresh["API_SECRET"]
        config.API_PASSPHRASE = fresh["API_PASSPHRASE"]

        log.info("Initialising CLOB client …")
        self.client = ClobClient(
            host=config.CLOB_HOST,
            key=config.PRIVATE_KEY,
            chain_id=config.CHAIN_ID,
            signature_type=config.SIGNATURE_TYPE,
        )
        self.client.set_api_creds(
            ApiCreds(
                api_key=config.API_KEY,
                api_secret=config.API_SECRET,
                api_passphrase=config.API_PASSPHRASE,
            )
        )
        log.info("API credentials derived and loaded ✓")

        self.book_analyzer = OrderBookAnalyzer(self.client)
        log.info("Bot initialised ✓")

    # ── Main Loop ────────────────────────────────────────────────────────

    def run(self) -> None:
        log.info("═══ Polymarket Up/Down Crypto Bot Started ═══")
        if config.DRY_RUN:
            log.info("⚠ DRY-RUN MODE ─ no real orders will be placed")
        else:
            log.info("LIVE MODE ─ real orders will be placed!")
        log.info(
            "Tracking: %s  |  Target ≤$%.2f  |  Size $%.2f  |  Bankroll $%.2f  |  Poll %.1fs  |  Confidence ≥%.2f",
            ", ".join(config.TRADEABLE_ASSETS),
            config.TARGET_ENTRY_PRICE,
            config.ENTRY_SIZE_USDC,
            self.state.bankroll,
            config.POLL_INTERVAL_SEC,
            config.STRATEGY_CONFIDENCE_THRESHOLD,
        )
        if config.STOP_LOSS_ENABLED:
            log.info(
                "Stop-Loss: hard=$%.2f  trailing=%s(dist=$%.2f)  emergency=$%.2f  time-exit=%ds  grace=%ds  cooldown=%ds",
                config.STOP_LOSS_PRICE,
                "ON" if config.TRAILING_STOP_ENABLED else "OFF",
                config.TRAILING_STOP_DISTANCE,
                config.EMERGENCY_EXIT_PRICE,
                config.TIME_BASED_EXIT_SEC,
                int(config.MIN_HOLD_SEC),
                int(config.COOLDOWN_AFTER_STOPOUT_SEC),
            )
        log.info(
            "Filters: YES_premium=+%.0f%%  max_entry_time=%ds  midlife_exit=%.0f%%@%.0f%%loss  drawdown_pause=$%.0f/%dh",
            config.YES_CONFIDENCE_PREMIUM * 100,
            int(config.MAX_ENTRY_TIME_REMAINING_SEC),
            config.MIDLIFE_EXIT_FRACTION * 100,
            config.MIDLIFE_EXIT_LOSS_PCT * 100,
            config.DRAWDOWN_PAUSE_THRESHOLD,
            int(config.DRAWDOWN_PAUSE_HOURS),
        )
        if config.BLOCKED_ASSETS:
            log.info("Blocked assets: %s", ", ".join(config.BLOCKED_ASSETS))
        log_event("bot_start", {
            "assets": config.TRADEABLE_ASSETS,
            "blocked": config.BLOCKED_ASSETS,
            "target_price": config.TARGET_ENTRY_PRICE,
            "threshold": config.STRATEGY_CONFIDENCE_THRESHOLD,
            "yes_premium": config.YES_CONFIDENCE_PREMIUM,
            "max_entry_time": config.MAX_ENTRY_TIME_REMAINING_SEC,
            "poll_interval": config.POLL_INTERVAL_SEC,
        })

        while self.state.running:
            try:
                self.state.cycle += 1
                self._tick()
                time.sleep(config.POLL_INTERVAL_SEC)
            except KeyboardInterrupt:
                break
            except Exception as e:
                log.exception("Tick error: %s", e)
                log_event("error", {"msg": str(e)})
                time.sleep(config.POLL_INTERVAL_SEC * 3)

        log.info("Bot stopped.")
        log_event("bot_stop", {"cycles": self.state.cycle})

    # ── Single Tick ──────────────────────────────────────────────────────

    def _tick(self) -> None:
        self._check_stop_losses()
        self._check_pair_exits()

        needs_refresh = self._expire_stale_markets()

        refresh_interval = config.MARKET_REFRESH_CYCLES
        if needs_refresh or self.state.cycle % refresh_interval == 1 or not self.state.markets:
            self._refresh_markets()

        for asset, market in list(self.state.markets.items()):
            remaining = market.seconds_remaining
            if remaining <= 0:
                continue

            if remaining < config.MIN_TIME_REMAINING_SEC:
                continue

            yes_tok = market.yes_token
            no_tok = market.no_token
            if not yes_tok or not no_tok:
                continue

            # Fetch order books
            yes_book, no_book = self.book_analyzer.fetch_pair(
                yes_tok.token_id, no_tok.token_id
            )

            # Record prices
            now_ts = time.time()
            self.strategy.record_price(yes_tok.token_id, now_ts, yes_book.mid_price)
            self.strategy.record_price(no_tok.token_id, now_ts, no_book.mid_price)

            # Evaluate
            eval_result = self.strategy.evaluate_dual_entry(
                yes_book=yes_book,
                no_book=no_book,
                yes_token_id=yes_tok.token_id,
                no_token_id=no_tok.token_id,
                time_remaining=remaining,
            )

            log_event("eval", {
                "asset": asset,
                "cycle": self.state.cycle,
                "yes_price": eval_result["yes_price"],
                "no_price": eval_result["no_price"],
                "total_cost": eval_result["total_cost"],
                "composite": eval_result["strategy_result"].composite_score,
                "confidence": eval_result["strategy_result"].confidence,
                "signals": eval_result["strategy_result"].signals,
                "reason": eval_result.get("reason", ""),
            })

            # ── Execute or log ───────────────────────────────────────
            if eval_result["buy_both"]:
                log.info("[%s] ★ PAIR TRADE: %s", asset, eval_result["reason"])
                self._place_order(asset, market, "yes", eval_result["yes_price"],
                                  eval_result, yes_book, no_book, remaining)
                self._place_order(asset, market, "no", eval_result["no_price"],
                                  eval_result, yes_book, no_book, remaining)

            elif eval_result["buy_yes"]:
                log.info("[%s] ▲ %s", asset, eval_result["reason"])
                self._place_order(asset, market, "yes", eval_result["yes_price"],
                                  eval_result, yes_book, no_book, remaining,
                                  is_leg_in=True)

            elif eval_result["buy_no"]:
                log.info("[%s] ▼ %s", asset, eval_result["reason"])
                self._place_order(asset, market, "no", eval_result["no_price"],
                                  eval_result, yes_book, no_book, remaining,
                                  is_leg_in=True)

            else:
                # ── Pair completion: we hold one side, other side dips ≤ target ──
                self._check_pair_completion(
                    asset, market, eval_result, yes_book, no_book, remaining
                )

                # Reduce log spam: only log "no signal" every 10 seconds
                # or when the reason text changes
                reason_key = eval_result.get("reason", "")[:60]
                last = self.state._last_log.get(asset)
                if last != reason_key or self.state.cycle % 10 == 0:
                    strat = eval_result["strategy_result"]
                    log.info(
                        "[%s] ◌ %.0fs left  Y=%.2f N=%.2f  conf=%.2f  comp=%+.3f  samples=%d  bank=$%.2f",
                        asset, remaining,
                        eval_result["yes_price"], eval_result["no_price"],
                        strat.confidence, strat.composite_score,
                        len(self.strategy.get_history(yes_tok.token_id)),
                        self.state.bankroll,
                    )
                    self.state._last_log[asset] = reason_key

    # ── Pair Completion ────────────────────────────────────────────────

    def _check_pair_completion(
        self, asset: str, market, eval_result: dict,
        yes_book, no_book, time_remaining: float,
    ) -> None:
        """If we hold one side on THIS market and the opposite is now ≤ target,
        buy it to complete the pair (guaranteed profit at resolution)."""
        target = config.TARGET_ENTRY_PRICE
        cid = market.condition_id

        # Find open positions on this specific market
        open_sides = set()
        for pos in self.state.positions:
            if not pos.closed and pos.asset == asset and pos.condition_id == cid:
                open_sides.add(pos.side)

        if not open_sides or len(open_sides) >= 2:
            return  # nothing to complete, or already paired

        held_side = next(iter(open_sides))
        other_side = "no" if held_side == "yes" else "yes"
        other_price = eval_result["no_price"] if other_side == "no" else eval_result["yes_price"]

        if other_price <= target:
            log.info(
                "[%s] ★ PAIR COMPLETE: hold %s, buying %s @ %.4f → locked profit $%.4f/share",
                asset, held_side.upper(), other_side.upper(), other_price,
                1.0 - (target + other_price),
            )
            # Clear leg-in flag on existing position — now it's a pair
            for pos in self.state.positions:
                if (not pos.closed and pos.asset == asset
                        and pos.condition_id == cid and pos.is_leg_in):
                    pos.is_leg_in = False
            self._place_order(
                asset, market, other_side, other_price,
                eval_result, yes_book, no_book, time_remaining,
                is_pair_completion=True,
            )

    # ── Market Expiry & Rotation ─────────────────────────────────────────

    def _expire_stale_markets(self) -> bool:
        expired = []
        for asset, market in list(self.state.markets.items()):
            if market.seconds_remaining <= 0:
                expired.append(asset)

        for asset in expired:
            old_slug = self.state.markets[asset].slug
            old_market = self.state.markets[asset]
            log.info("[%s] Market %s expired, rotating …", asset, old_slug)

            # Close any open positions on this expired market
            for pos in self.state.positions:
                if (not pos.closed and pos.asset == asset
                        and pos.condition_id == old_market.condition_id):
                    book = self.book_analyzer.cached(pos.token_id)
                    if not book:
                        book = self.book_analyzer.fetch(pos.token_id)
                    bid = book.best_bid if book else 0.0
                    # Phase 4: Track if price was moving toward or against at expiry
                    direction = "neutral"
                    if bid > pos.entry_price:
                        direction = "favorable"
                    elif bid < pos.entry_price:
                        direction = "adverse"
                    self._exit_position(
                        pos, bid,
                        f"MARKET EXPIRED: {old_slug} ended (direction={direction}, "
                        f"bid={bid:.4f} vs entry={pos.entry_price:.4f})",
                        exit_type="market_expired",
                    )

            del self.state.markets[asset]
            self.state._active_slugs.pop(asset, None)
            self.state._last_log.pop(asset, None)

        return len(expired) > 0

    # ── Market Refresh ───────────────────────────────────────────────────

    def _refresh_markets(self) -> None:
        log.info("Scanning for active Up/Down markets …")
        try:
            self.finder.clear_cache()
            found = self.finder.find_active_markets()

            for asset, market in found.items():
                new_slug = market.slug
                old_slug = self.state._active_slugs.get(asset)

                if old_slug and old_slug != new_slug:
                    log.info(
                        "[%s] Window rotated: %s → %s (clearing history)",
                        asset, old_slug, new_slug,
                    )
                    old_market = self.state.markets.get(asset)
                    if old_market:
                        for tok in old_market.tokens:
                            self.strategy.clear_history(tok.token_id)

                self.state._active_slugs[asset] = new_slug

            self.state.markets.update(found)

            if found:
                summaries = []
                for a, m in found.items():
                    status = "LIVE" if m.is_live else "upcoming"
                    summaries.append(f"{a}({status},{m.seconds_remaining:.0f}s)")
                log.info("Markets: %s", "  ".join(summaries))
            else:
                log.warning("No active markets found. Will retry.")

        except Exception as e:
            log.error("Market refresh failed: %s", e)

    # ── Order Placement ──────────────────────────────────────────────────

    def _place_order(
        self, asset: str, market: Market15Min, side: str, price: float,
        eval_result: dict, yes_book, no_book, time_remaining: float,
        is_pair_completion: bool = False, is_leg_in: bool = False,
    ) -> None:
        # ── Phase 3: Entry timing filter — skip entries too early in market life ──
        if not is_pair_completion and time_remaining > config.MAX_ENTRY_TIME_REMAINING_SEC:
            log.info(
                "[%s] Skipped: too_early (%.0fs remaining > max %.0fs)",
                asset, time_remaining, config.MAX_ENTRY_TIME_REMAINING_SEC,
            )
            log_event("skipped_entry", {
                "asset": asset, "side": side, "price": price,
                "reason": "too_early",
                "time_remaining": time_remaining,
                "max_allowed": config.MAX_ENTRY_TIME_REMAINING_SEC,
            })
            return

        # ── Drawdown circuit breaker — pause asset if rolling PnL too negative ──
        if not is_pair_completion:
            pause_until = self.state._asset_paused_until.get(asset, 0)
            if time.time() < pause_until:
                remaining_pause = pause_until - time.time()
                log.info("[%s] ⛔ Asset paused (drawdown breaker, %.0fs left)", asset, remaining_pause)
                return

        # ── Cooldown check: skip if recently stopped out (unless pair completion) ───
        if not is_pair_completion:
            last_stopout = self.state._cooldowns.get(asset, 0)
            if time.time() - last_stopout < config.COOLDOWN_AFTER_STOPOUT_SEC:
                remaining_cd = config.COOLDOWN_AFTER_STOPOUT_SEC - (time.time() - last_stopout)
                log.info("[%s] ⏳ Cooldown active (%.0fs left), skipping entry.", asset, remaining_cd)
                return

        # ── Block deeply OTM entries ─────────────────────────────────────
        if price <= config.EMERGENCY_EXIT_PRICE:
            log.warning(
                "[%s] Blocked OTM entry: price %.4f <= emergency exit %.4f",
                asset, price, config.EMERGENCY_EXIT_PRICE,
            )
            return
        # ── Dedup: only 1 position per side per market (condition_id) ───
        for pos in self.state.positions:
            if (not pos.closed and pos.asset == asset
                    and pos.side == side
                    and pos.condition_id == market.condition_id):
                log.debug(
                    "[%s] Already hold %s on this market, skipping.",
                    asset, side.upper(),
                )
                return
        if self.state.total_exposure >= config.MAX_TOTAL_EXPOSURE:
            log.warning("[%s] Max exposure ($%.2f) reached.", asset, config.MAX_TOTAL_EXPOSURE)
            return

        # ── Phase 5: Per-asset position sizing ─────────────────────────────
        size_mult = config.SIZE_MULTIPLIERS.get(asset, 1.0)
        order_size = config.ENTRY_SIZE_USDC * size_mult
        order_size = min(
            order_size,
            config.MAX_TOTAL_EXPOSURE - self.state.total_exposure,
            self.state.bankroll,
        )
        if order_size <= 0:
            log.warning("[%s] Insufficient bankroll ($%.2f).", asset, self.state.bankroll)
            return

        price = min(price, config.TARGET_ENTRY_PRICE)

        token = market.yes_token if side == "yes" else market.no_token
        if not token:
            log.error("[%s] No %s token found!", asset, side)
            return

        order_id = ""
        strat = eval_result["strategy_result"]

        try:
            if config.DRY_RUN:
                import uuid as _uuid
                order_id = "DRY_" + _uuid.uuid4().hex[:12]
                log.info(
                    "[%s] [DRY] BUY %s  size=%.2f  price=%.4f  id=%s",
                    asset, side.upper(), order_size, price, order_id,
                )
            else:
                log.info(
                    "[%s] BUY %s  size=%.2f  price=%.4f  token=%s…",
                    asset, side.upper(), order_size, price, token.token_id[:16],
                )
                order_args = OrderArgs(
                    price=price,
                    size=order_size,
                    side=BUY,
                    token_id=token.token_id,
                )
                signed_order = self.client.create_order(order_args)
                resp = self.client.post_order(signed_order, OrderType.GTC)

                if isinstance(resp, dict):
                    order_id = resp.get("orderID", resp.get("id", ""))
                elif hasattr(resp, "orderID"):
                    order_id = resp.orderID
                else:
                    order_id = str(resp)

            market_end = market.end_time.isoformat() if market.end_time else None

            trade_id = trade_journal.open_trade(
                asset=asset, side=side, token_id=token.token_id,
                entry_price=price, size=order_size, order_id=order_id,
                condition_id=market.condition_id, market_question=market.question,
                market_end_time=market_end, time_remaining_sec=time_remaining,
                dry_run=config.DRY_RUN,
                composite_score=strat.composite_score, confidence=strat.confidence,
                recommended_side=strat.recommended_side, signals=strat.signals,
                eval_reason=strat.reason,
                yes_best_bid=yes_book.best_bid, yes_best_ask=yes_book.best_ask,
                yes_mid=yes_book.mid_price, yes_spread_pct=yes_book.spread_pct,
                yes_bid_depth=yes_book.total_bid_depth, yes_ask_depth=yes_book.total_ask_depth,
                no_best_bid=no_book.best_bid, no_best_ask=no_book.best_ask,
                no_mid=no_book.mid_price, no_spread_pct=no_book.spread_pct,
                no_bid_depth=no_book.total_bid_depth, no_ask_depth=no_book.total_ask_depth,
                stop_loss_price=config.STOP_LOSS_PRICE,
                trailing_stop_distance=config.TRAILING_STOP_DISTANCE,
                emergency_exit_price=config.EMERGENCY_EXIT_PRICE,
                target_entry_price=config.TARGET_ENTRY_PRICE,
                strategy_threshold=config.STRATEGY_CONFIDENCE_THRESHOLD,
                bankroll=self.state.bankroll,
            )

            pos = Position(
                token_id=token.token_id, side=side, asset=asset,
                size=order_size, entry_price=price, order_id=order_id,
                condition_id=market.condition_id,
                trade_id=trade_id,
                is_leg_in=is_leg_in,
            )
            self.state.positions.append(pos)
            self.state.active_order_ids.add(order_id)
            entry_cost = order_size * price
            self.state.total_exposure += entry_cost
            self.state.bankroll -= entry_cost

            log_event("order_placed", {
                "asset": asset, "side": side, "size": order_size,
                "price": price, "order_id": order_id, "trade_id": trade_id,
                "token_id": token.token_id, "dry_run": config.DRY_RUN,
                "total_exposure": self.state.total_exposure,
                "bankroll": self.state.bankroll,
                "trade_metadata": {
                    "confidence": strat.confidence,
                    "composite": strat.composite_score,
                    "time_remaining": time_remaining,
                    "side": side,
                    "entry_price": price,
                    "mid_price": (yes_book.mid_price if side == "yes" else no_book.mid_price),
                    "spread_pct": (yes_book.spread_pct if side == "yes" else no_book.spread_pct),
                    "is_leg_in": is_leg_in,
                    "is_pair_completion": is_pair_completion,
                    "size_multiplier": size_mult,
                },
            })

            mode = "[DRY] " if config.DRY_RUN else ""
            log.info(
                "[%s] %s✓ trade=%s  exposure=$%.2f  bankroll=$%.2f",
                asset, mode, trade_id, self.state.total_exposure, self.state.bankroll,
            )

        except Exception as e:
            log.error("[%s] Order failed: %s", asset, e)
            log_event("order_error", {"asset": asset, "side": side, "price": price, "error": str(e)})

    # ── Stop-Loss Monitor ────────────────────────────────────────────

    def _check_pair_exits(self) -> None:
        """For completed pairs, sell the winning side at $0.99 and close
        the losing side.  This frees capital without waiting for resolution."""
        # Group open positions by condition_id (same market)
        market_positions: Dict[str, List[Position]] = {}
        for pos in self.state.positions:
            if not pos.closed and pos.condition_id:
                market_positions.setdefault(pos.condition_id, []).append(pos)

        for cid, positions in market_positions.items():
            sides = {p.side for p in positions}
            if len(sides) < 2:
                continue  # not a completed pair

            # Fetch bids for both sides
            for pos in positions:
                book = self.book_analyzer.cached(pos.token_id)
                if not book:
                    book = self.book_analyzer.fetch(pos.token_id)
                bid = book.best_bid

                if bid >= config.PAIR_EXIT_THRESHOLD:
                    # Winner found — sell at threshold and close the losing side
                    log.info(
                        "[%s] ★ PAIR EXIT: %s bid=%.4f ≥ $%.2f — cashing out pair",
                        pos.asset, pos.side.upper(), bid, config.PAIR_EXIT_THRESHOLD,
                    )
                    self._exit_position(
                        pos, bid,
                        f"PAIR WIN: {pos.side.upper()} hit ${bid:.2f}",
                        exit_type="pair_win",
                    )
                    # Close the other side(s) at current bid
                    for other in positions:
                        if other is not pos and not other.closed:
                            other_book = self.book_analyzer.cached(other.token_id)
                            if not other_book:
                                other_book = self.book_analyzer.fetch(other.token_id)
                            self._exit_position(
                                other, other_book.best_bid,
                                f"PAIR CLOSE: opposite of winning {pos.side.upper()}",
                                exit_type="pair_close",
                            )
                    break  # done with this asset

    # ── Stop-Loss Monitor ────────────────────────────────────────────────

    def _check_stop_losses(self) -> None:
        if not config.STOP_LOSS_ENABLED:
            return

        # Build set of condition_ids that have a completed pair (both sides open)
        # Paired positions are guaranteed profit — never stop them out
        cid_sides: Dict[str, set] = {}
        for pos in self.state.positions:
            if not pos.closed and pos.condition_id:
                cid_sides.setdefault(pos.condition_id, set()).add(pos.side)
        paired_cids = {c for c, sides in cid_sides.items() if len(sides) >= 2}

        for pos in self.state.positions:
            if pos.closed:
                continue

            # Skip SL on paired positions — one side will naturally go to ~0
            if pos.condition_id in paired_cids:
                continue

            # Skip SL on leg-in positions — they're waiting for pair completion
            # Only use emergency exit (bid → 0) to protect against total wipeout
            if pos.is_leg_in:
                book = self.book_analyzer.cached(pos.token_id)
                if not book:
                    book = self.book_analyzer.fetch(pos.token_id)
                current_bid = book.best_bid
                if current_bid > 0 and current_bid <= config.EMERGENCY_EXIT_PRICE:
                    self._exit_position(pos, current_bid,
                        f"EMERGENCY (leg-in): bid {current_bid:.4f} <= {config.EMERGENCY_EXIT_PRICE}",
                        exit_type="emergency")
                continue

            book = self.book_analyzer.cached(pos.token_id)
            if not book:
                book = self.book_analyzer.fetch(pos.token_id)

            current_bid = book.best_bid
            if current_bid <= 0:
                continue

            age = time.time() - pos.entry_time
            in_grace = age < config.MIN_HOLD_SEC

            # Only ratchet HWM after grace period so the first cached bid
            # doesn't set an artificially tight trailing stop
            if not in_grace and current_bid > pos.high_water_mark:
                pos.high_water_mark = current_bid
                if config.TRAILING_STOP_ENABLED:
                    pos.trailing_stop_level = max(
                        pos.high_water_mark - config.TRAILING_STOP_DISTANCE, 0.01
                    )

            # Emergency exit always fires (even during grace period)
            if current_bid <= config.EMERGENCY_EXIT_PRICE:
                self._exit_position(pos, current_bid,
                    f"EMERGENCY: bid {current_bid:.4f} <= {config.EMERGENCY_EXIT_PRICE}",
                    exit_type="emergency")
                continue

            # Skip hard SL and trailing stop during grace period
            if in_grace:
                continue

            if current_bid <= config.STOP_LOSS_PRICE:
                self._exit_position(pos, current_bid,
                    f"STOP LOSS: bid {current_bid:.4f} <= {config.STOP_LOSS_PRICE}",
                    exit_type="stop_loss")
                continue

            if config.TRAILING_STOP_ENABLED and current_bid <= pos.trailing_stop_level:
                self._exit_position(pos, current_bid,
                    f"TRAILING: bid {current_bid:.4f} <= trail {pos.trailing_stop_level:.4f} (peak {pos.high_water_mark:.4f})",
                    exit_type="trailing_stop")
                continue

            market = self.state.markets.get(pos.asset)
            if market and market.seconds_remaining <= config.TIME_BASED_EXIT_SEC:
                if current_bid < pos.entry_price:
                    self._exit_position(pos, current_bid,
                        f"TIME EXIT: {market.seconds_remaining:.0f}s left, bid {current_bid:.4f} < entry {pos.entry_price:.4f}",
                        exit_type="time_exit")
                    continue

            # ── Phase 4: Mid-life underwater exit ────────────────────
            # If position is >50% through market life and deeply underwater, exit
            if market:
                total_life = market.seconds_remaining + (time.time() - pos.entry_time)
                life_elapsed_frac = (time.time() - pos.entry_time) / total_life if total_life > 0 else 0
                loss_pct = (pos.entry_price - current_bid) / pos.entry_price if pos.entry_price > 0 else 0
                if (life_elapsed_frac >= config.MIDLIFE_EXIT_FRACTION
                        and loss_pct >= config.MIDLIFE_EXIT_LOSS_PCT):
                    self._exit_position(pos, current_bid,
                        f"MIDLIFE EXIT: {life_elapsed_frac:.0%} through life, "
                        f"down {loss_pct:.0%} (bid {current_bid:.4f} vs entry {pos.entry_price:.4f})",
                        exit_type="midlife_exit")
                    continue

    def _exit_position(
        self, pos: Position, sell_price: float, reason: str,
        exit_type: str = "stop_loss",
    ) -> None:
        try:
            pnl = (sell_price - pos.entry_price) * pos.size
            log.warning(
                "[%s] ✖ EXIT %s  size=%.2f  entry=%.4f  exit=%.4f  P/L=$%.4f  %s",
                pos.asset, pos.side.upper(), pos.size,
                pos.entry_price, sell_price, pnl, reason,
            )

            exit_order_id = ""

            if config.DRY_RUN:
                import uuid as _uuid
                exit_order_id = "DRY_EXIT_" + _uuid.uuid4().hex[:12]
            else:
                order_args = OrderArgs(
                    price=sell_price, size=pos.size,
                    side=SELL, token_id=pos.token_id,
                )
                signed_order = self.client.create_order(order_args)
                resp = self.client.post_order(signed_order, OrderType.GTC)
                if isinstance(resp, dict):
                    exit_order_id = resp.get("orderID", resp.get("id", ""))
                elif hasattr(resp, "orderID"):
                    exit_order_id = resp.orderID
                else:
                    exit_order_id = str(resp)

            pos.closed = True
            pos.close_reason = reason
            entry_cost = pos.size * pos.entry_price
            self.state.total_exposure -= entry_cost
            self.state.total_exposure = max(0, self.state.total_exposure)
            self.state.bankroll += entry_cost + pnl

            # Set cooldown on this asset if exited via stop-loss/emergency/trailing
            if exit_type in ("stop_loss", "emergency", "trailing_stop"):
                self.state._cooldowns[pos.asset] = time.time()
                log.info("[%s] Cooldown set for %ds after %s",
                         pos.asset, int(config.COOLDOWN_AFTER_STOPOUT_SEC), exit_type)

            orderbook_exit = None
            book = self.book_analyzer.cached(pos.token_id)
            if book:
                orderbook_exit = {
                    "best_bid": book.best_bid, "best_ask": book.best_ask,
                    "mid": book.mid_price, "spread_pct": round(book.spread_pct, 4),
                    "bid_depth": round(book.total_bid_depth, 2),
                    "ask_depth": round(book.total_ask_depth, 2),
                }

            time_remaining = None
            market = self.state.markets.get(pos.asset)
            if market:
                time_remaining = market.seconds_remaining

            if pos.trade_id:
                trade_journal.close_trade(
                    pos.trade_id, exit_price=sell_price, exit_reason=reason,
                    exit_type=exit_type, exit_order_id=exit_order_id,
                    high_water_mark=pos.high_water_mark,
                    trailing_stop_level=pos.trailing_stop_level,
                    time_remaining_sec=time_remaining,
                    orderbook_exit=orderbook_exit,
                )

            log_event("exit", {
                "asset": pos.asset, "side": pos.side, "pnl": pnl,
                "exit_type": exit_type, "trade_id": pos.trade_id,
                "bankroll": self.state.bankroll,
            })

            # ── Phase 5: Rolling PnL & drawdown circuit breaker ─────
            self.state._rolling_pnl[pos.asset] = (
                self.state._rolling_pnl.get(pos.asset, 0) + pnl
            )
            asset_rolling = self.state._rolling_pnl[pos.asset]
            if asset_rolling <= config.DRAWDOWN_PAUSE_THRESHOLD:
                pause_secs = config.DRAWDOWN_PAUSE_HOURS * 3600
                self.state._asset_paused_until[pos.asset] = time.time() + pause_secs
                log.warning(
                    "[%s] ⛔ DRAWDOWN BREAKER: rolling PnL $%.2f <= $%.2f, pausing for %.0fh",
                    pos.asset, asset_rolling,
                    config.DRAWDOWN_PAUSE_THRESHOLD,
                    config.DRAWDOWN_PAUSE_HOURS,
                )
                # Reset rolling PnL after pause so it can recover
                self.state._rolling_pnl[pos.asset] = 0

            # ── Phase 6: Auto-summary every N closed trades ─────────
            self.state._closed_trade_count += 1
            if (self.state._closed_trade_count - self.state._last_summary_at
                    >= config.AUTO_SUMMARY_INTERVAL):
                self.state._last_summary_at = self.state._closed_trade_count
                log.info(
                    "📊 AUTO-SUMMARY at trade #%d — generating comparison JSON",
                    self.state._closed_trade_count,
                )
                try:
                    comparison = trade_journal.get_comparison()
                    # Phase 7: Log validation metrics
                    if comparison:
                        assets = comparison.get("assets", {})
                        for a, stats in assets.items():
                            pf = stats.get("profit_factor", 0)
                            wr = stats.get("win_rate_pct", 0)
                            log.info(
                                "  [%s] PF=%.3f  WR=%.1f%%  PnL=$%.2f  trades=%d",
                                a, pf, wr, stats.get("total_pnl", 0),
                                stats.get("closed_trades", 0),
                            )
                        log.info(
                            "  Targets: PF>1.15, WR>52%%, YES PnL>=0"
                        )
                except Exception as e:
                    log.error("Auto-summary failed: %s", e)

        except Exception as e:
            log.error("[%s] Exit FAILED: %s", pos.asset, e)

    def stop(self) -> None:
        self.state.running = False


# ── Entry Point ──────────────────────────────────────────────────────────────

def main() -> None:
    trade_journal.send_startup_alert()
    bot = PolymarketBot()

    def _sig_handler(signum, frame):
        log.info("Interrupt received – shutting down …")
        bot.stop()

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    bot.run()


if __name__ == "__main__":
    main()
