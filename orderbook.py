"""
orderbook.py – Fetch, parse, and analyse CLOB order-book data.

Provides real-time best bid/ask, mid-price, spread, depth analysis,
and raw book snapshots used by the strategy engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from py_clob_client.client import ClobClient

import config
from utils import get_logger, safe_float

log = get_logger("orderbook")


# ── Data Classes ─────────────────────────────────────────────────────────────
@dataclass
class BookLevel:
    price: float
    size: float


@dataclass
class BookSnapshot:
    """Point-in-time snapshot of one token's order book."""
    token_id: str
    bids: List[BookLevel] = field(default_factory=list)
    asks: List[BookLevel] = field(default_factory=list)

    # ── Derived metrics ──────────────────────────────────────────────────
    @property
    def best_bid(self) -> float:
        return self.bids[0].price if self.bids else 0.0

    @property
    def best_ask(self) -> float:
        return self.asks[0].price if self.asks else 1.0

    @property
    def mid_price(self) -> float:
        return (self.best_bid + self.best_ask) / 2.0

    @property
    def spread(self) -> float:
        return self.best_ask - self.best_bid

    @property
    def spread_pct(self) -> float:
        mid = self.mid_price
        return (self.spread / mid * 100.0) if mid > 0 else 0.0

    @property
    def total_bid_depth(self) -> float:
        return sum(l.size for l in self.bids)

    @property
    def total_ask_depth(self) -> float:
        return sum(l.size for l in self.asks)

    @property
    def bid_ask_imbalance(self) -> float:
        """
        Ratio of bid depth to ask depth.
        > 1 means more buy pressure, < 1 means more sell pressure.
        """
        ask_d = self.total_ask_depth
        if ask_d == 0:
            return 10.0 if self.total_bid_depth > 0 else 1.0
        return self.total_bid_depth / ask_d

    def depth_at_price(self, price: float, side: str = "bid", tolerance: float = 0.02) -> float:
        """Total size within *tolerance* of a given price."""
        levels = self.bids if side == "bid" else self.asks
        return sum(l.size for l in levels if abs(l.price - price) <= tolerance)

    def support_levels(self, min_size: float = config.SUPPORT_MIN_SIZE) -> List[BookLevel]:
        """Return bid levels with size >= min_size (potential support)."""
        return [l for l in self.bids if l.size >= min_size]

    def resistance_levels(self, min_size: float = config.SUPPORT_MIN_SIZE) -> List[BookLevel]:
        """Return ask levels with size >= min_size (potential resistance)."""
        return [l for l in self.asks if l.size >= min_size]


# ── Order Book Fetcher ───────────────────────────────────────────────────────
class OrderBookAnalyzer:
    """Wraps the ClobClient to fetch and cache order books."""

    def __init__(self, clob_client: ClobClient):
        self.client = clob_client
        self._cache: Dict[str, BookSnapshot] = {}

    def fetch(self, token_id: str) -> BookSnapshot:
        """Fetch live order book for a token and return a BookSnapshot."""
        try:
            raw_book = self.client.get_order_book(token_id)
            snapshot = self._parse_book(token_id, raw_book)
            self._cache[token_id] = snapshot
            return snapshot
        except Exception as e:
            log.error("Failed to fetch book for %s: %s", token_id[:16], e)
            return self._cache.get(token_id, BookSnapshot(token_id=token_id))

    def fetch_pair(
        self, yes_token_id: str, no_token_id: str
    ) -> Tuple[BookSnapshot, BookSnapshot]:
        """Fetch books for both YES and NO tokens of a market."""
        yes_book = self.fetch(yes_token_id)
        no_book = self.fetch(no_token_id)
        return yes_book, no_book

    def get_real_price(self, token_id: str, side: str = "buy", size: float = 10.0) -> float:
        """
        Calculate the real effective price to buy/sell *size* shares
        by walking the order book (accounts for slippage).
        """
        book = self.fetch(token_id)
        levels = book.asks if side == "buy" else book.bids

        if not levels:
            return book.mid_price

        remaining = size
        total_cost = 0.0

        for level in levels:
            fill = min(remaining, level.size)
            total_cost += fill * level.price
            remaining -= fill
            if remaining <= 0:
                break

        filled = size - remaining
        if filled == 0:
            return levels[0].price if levels else 0.0
        return total_cost / filled

    def cached(self, token_id: str) -> Optional[BookSnapshot]:
        return self._cache.get(token_id)

    # ── Internal ─────────────────────────────────────────────────────────
    @staticmethod
    def _parse_book(token_id: str, raw: Any) -> BookSnapshot:
        """Convert raw API response to BookSnapshot."""
        bids: List[BookLevel] = []
        asks: List[BookLevel] = []

        # Handle both dict and object responses
        raw_bids = getattr(raw, "bids", None) or (raw.get("bids") if isinstance(raw, dict) else [])
        raw_asks = getattr(raw, "asks", None) or (raw.get("asks") if isinstance(raw, dict) else [])

        if raw_bids is None:
            raw_bids = []
        if raw_asks is None:
            raw_asks = []

        for entry in raw_bids:
            price = safe_float(entry.get("price") if isinstance(entry, dict) else getattr(entry, "price", 0))
            size = safe_float(entry.get("size") if isinstance(entry, dict) else getattr(entry, "size", 0))
            if price > 0:
                bids.append(BookLevel(price=price, size=size))

        for entry in raw_asks:
            price = safe_float(entry.get("price") if isinstance(entry, dict) else getattr(entry, "price", 0))
            size = safe_float(entry.get("size") if isinstance(entry, dict) else getattr(entry, "size", 0))
            if price > 0:
                asks.append(BookLevel(price=price, size=size))

        # Sort: bids descending, asks ascending
        bids.sort(key=lambda l: l.price, reverse=True)
        asks.sort(key=lambda l: l.price)

        return BookSnapshot(token_id=token_id, bids=bids, asks=asks)
