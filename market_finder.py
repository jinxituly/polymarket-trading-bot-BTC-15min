"""
market_finder.py – Discover active Polymarket 15-min Up/Down crypto markets.

Discovery strategy (in order):
  1. Compute slug directly  →  GET /events/slug/{slug}
  2. Tag-based bulk fetch    →  GET /events?tag=up-or-down

Slug format:
  {asset}-updown-15m-{unix_start}
  where unix_start = floor(now, 15 min) as UTC unix timestamp.

The slug timestamp is the START of the 15-minute window.
The market covers [start, start + 900s).
"""

import json as _json
import time as _time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

import requests

import config
from utils import get_logger, safe_float

log = get_logger("market_finder")


# ── Constants ────────────────────────────────────────────────────────────────

WINDOW_SECONDS = 15 * 60  # 900s


# ── Data Models ──────────────────────────────────────────────────────────────

@dataclass
class MarketToken:
    """One outcome token (Up / Down) of a binary market."""
    token_id: str
    outcome: str          # "Up" or "Down"
    price: float = 0.0


@dataclass
class Market15Min:
    """A single 15-min Up/Down crypto market."""
    condition_id: str
    question: str
    asset: str                          # BTC, ETH, SOL, XRP
    end_time: Optional[datetime] = None
    start_time: Optional[datetime] = None
    tokens: List[MarketToken] = field(default_factory=list)
    active: bool = True
    slug: str = ""
    market_id: str = ""
    accepting_orders: bool = True

    @property
    def up_token(self) -> Optional[MarketToken]:
        for t in self.tokens:
            if t.outcome.lower() in ("up", "yes"):
                return t
        return self.tokens[0] if self.tokens else None

    @property
    def yes_token(self) -> Optional[MarketToken]:
        return self.up_token

    @property
    def down_token(self) -> Optional[MarketToken]:
        for t in self.tokens:
            if t.outcome.lower() in ("down", "no"):
                return t
        return self.tokens[1] if len(self.tokens) > 1 else None

    @property
    def no_token(self) -> Optional[MarketToken]:
        return self.down_token

    @property
    def seconds_remaining(self) -> float:
        if not self.end_time:
            return 999.0
        delta = (self.end_time - datetime.now(timezone.utc)).total_seconds()
        return max(delta, 0.0)

    @property
    def is_live(self) -> bool:
        """True if we're inside the [start, end) window."""
        now = datetime.now(timezone.utc)
        if self.start_time and self.end_time:
            return self.start_time <= now < self.end_time
        return self.seconds_remaining > 0

    @property
    def window_id(self) -> str:
        """Unique identifier for this time window (slug or start timestamp)."""
        return self.slug or (str(int(self.start_time.timestamp())) if self.start_time else "")


# ── Helpers ──────────────────────────────────────────────────────────────────

def _floor_to_window(dt: datetime) -> datetime:
    """Round a datetime down to the nearest 15-minute boundary."""
    minute = (dt.minute // 15) * 15
    return dt.replace(minute=minute, second=0, microsecond=0)


def _candidate_timestamps(now: Optional[datetime] = None) -> List[int]:
    """
    Unix timestamps for candidate windows to probe:
    previous, current, next, next+1, next+2.
    """
    now = now or datetime.now(timezone.utc)
    base = _floor_to_window(now)
    return [
        int((base + timedelta(minutes=offset)).timestamp())
        for offset in (-15, 0, 15, 30, 45)
    ]


# ── Market Finder ────────────────────────────────────────────────────────────

class MarketFinder:
    """
    Discover active 15-min Up/Down crypto markets.

    Primary: compute slug → fetch by slug (fast, deterministic).
    Fallback: tag-based bulk fetch from Gamma /events endpoint.

    Exposes:
      find_active_markets()  — best live market per asset
      find_next_market()     — specifically targets the upcoming window
      wait_for_next_market() — blocks until next window is accepting orders
    """

    SLUG_TEMPLATE = "{asset}-updown-15m-{ts}"

    ASSET_NAMES = {
        "BTC": "bitcoin",
        "ETH": "ethereum",
        "SOL": "solana",
        "XRP": "xrp",
    }

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json",
            "User-Agent": "polymarket-bot/1.0",
        })
        # Brief slug cache to avoid hammering the API within a single tick
        self._slug_cache: Dict[str, Optional[dict]] = {}
        self._cache_ts: Dict[str, float] = {}

    # ── Public API ───────────────────────────────────────────────────────

    def find_active_markets(self) -> Dict[str, Market15Min]:
        """
        Return {asset: Market15Min} for each tracked asset.
        Prefers the currently-live window; falls back to next upcoming.
        """
        now = datetime.now(timezone.utc)
        markets: Dict[str, Market15Min] = {}

        for asset in config.TRADEABLE_ASSETS:
            market = self._find_by_slug(asset, now)
            if not market:
                market = self._find_by_tag(asset, now)
            if market:
                markets[asset] = market

        return markets

    def find_next_market(self, asset: str) -> Optional[Market15Min]:
        """
        Find the NEXT upcoming window for an asset (the one after the
        current window). Useful for pre-loading before current expires.
        """
        now = datetime.now(timezone.utc)
        base = _floor_to_window(now)

        for offset in (15, 30, 45, 60):
            ts = int((base + timedelta(minutes=offset)).timestamp())
            slug = self.SLUG_TEMPLATE.format(asset=asset.lower(), ts=ts)
            evt = self._fetch_event_by_slug(slug, skip_cache=True)
            if not evt:
                continue
            parsed = self._parse_event(evt, asset)
            if parsed and parsed.accepting_orders and parsed.end_time and parsed.end_time > now:
                log.info(
                    "[prefetch] %s next: %s (starts %s)",
                    asset, slug,
                    parsed.start_time.strftime("%H:%M:%S") if parsed.start_time else "?",
                )
                return parsed
        return None

    def wait_for_next_market(
        self, asset: str, timeout: float = 120, poll_interval: float = 3
    ) -> Optional[Market15Min]:
        """
        Block until the next accepting-orders market appears, or timeout.
        """
        deadline = _time.monotonic() + timeout
        log.info("[%s] Waiting for next market (timeout=%.0fs) …", asset, timeout)

        while _time.monotonic() < deadline:
            self._slug_cache.clear()
            self._cache_ts.clear()

            market = self._find_by_slug(asset, datetime.now(timezone.utc))
            if market and market.accepting_orders and market.seconds_remaining > config.MIN_TIME_REMAINING_SEC:
                log.info("[%s] Next market ready: %s", asset, market.slug)
                return market

            _time.sleep(poll_interval)

        log.warning("[%s] Timed out waiting for next market.", asset)
        return None

    def clear_cache(self) -> None:
        """Force fresh fetches on next call."""
        self._slug_cache.clear()
        self._cache_ts.clear()

    # ── Slug-based discovery (primary) ───────────────────────────────────

    def _find_by_slug(self, asset: str, now: datetime) -> Optional[Market15Min]:
        """Compute candidate slugs, fetch, pick best live market."""
        candidates = _candidate_timestamps(now)
        live: Optional[Market15Min] = None
        upcoming: Optional[Market15Min] = None

        for ts in candidates:
            slug = self.SLUG_TEMPLATE.format(asset=asset.lower(), ts=ts)
            evt = self._fetch_event_by_slug(slug)
            if not evt:
                continue

            parsed = self._parse_event(evt, asset)
            if not parsed or not parsed.accepting_orders:
                continue
            if not parsed.end_time or parsed.end_time <= now:
                continue

            if parsed.start_time and parsed.start_time <= now < parsed.end_time:
                if live is None or parsed.end_time < live.end_time:
                    live = parsed
            elif parsed.start_time and parsed.start_time > now:
                if upcoming is None or parsed.start_time < upcoming.start_time:
                    upcoming = parsed

        best = live or upcoming
        if best and best.seconds_remaining > 0:
            status = "LIVE" if best.is_live else "upcoming"
            log.info("[slug] %s %s: %s (ends in %.0fs)", asset, status, best.slug, best.seconds_remaining)
        return best

    def _fetch_event_by_slug(self, slug: str, skip_cache: bool = False) -> Optional[dict]:
        """GET /events/slug/{slug} with brief TTL cache."""
        now = _time.monotonic()
        if not skip_cache and slug in self._slug_cache and now - self._cache_ts.get(slug, 0) < 10:
            return self._slug_cache[slug]

        try:
            resp = self.session.get(
                f"{config.GAMMA_HOST}/events/slug/{slug}",
                timeout=10,
            )
            result = None
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("markets"):
                    result = data
                elif isinstance(data, list) and data:
                    result = data[0]
                elif isinstance(data, dict):
                    result = data

            self._slug_cache[slug] = result
            self._cache_ts[slug] = now
            return result

        except Exception as e:
            log.debug("Slug fetch failed for %s: %s", slug, e)
            return None

    # ── Tag-based discovery (fallback) ───────────────────────────────────

    def _find_by_tag(self, asset: str, now: datetime) -> Optional[Market15Min]:
        all_events = self._fetch_updown_events()
        full_name = self.ASSET_NAMES.get(asset.upper(), asset.lower())
        prefix = f"{asset.lower()}-updown-15m-"

        candidates: List[Market15Min] = []
        for evt in all_events:
            slug = evt.get("slug", "")
            title = (evt.get("title", "") or "").lower()
            if not (slug.startswith(prefix) or full_name in title or asset.lower() in title):
                continue
            parsed = self._parse_event(evt, asset)
            if parsed and parsed.accepting_orders and parsed.end_time and parsed.end_time > now:
                candidates.append(parsed)

        live = [c for c in candidates if c.start_time and c.start_time <= now < c.end_time]
        if live:
            live.sort(key=lambda m: m.end_time)
            return live[0]

        future = [c for c in candidates if c.end_time and c.end_time > now]
        if future:
            future.sort(key=lambda m: m.end_time)
            return future[0]
        return None

    def _fetch_updown_events(self) -> list:
        try:
            resp = self.session.get(
                f"{config.GAMMA_HOST}/events",
                params={
                    "tag": "up-or-down",
                    "active": "true",
                    "closed": "false",
                    "limit": "100",
                    "order": "endDate",
                    "ascending": "true",
                },
                timeout=15,
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list):
                return data
            if isinstance(data, dict):
                return data.get("data", data.get("events", []))
            return []
        except Exception as e:
            log.error("Tag-based fetch failed: %s", e)
            return []

    # ── Event parsing ────────────────────────────────────────────────────

    def _parse_event(self, evt: dict, asset: str) -> Optional[Market15Min]:
        raw_markets = evt.get("markets", [])
        if not raw_markets:
            return None

        mkt = raw_markets[0]
        if not mkt.get("acceptingOrders", False):
            return None

        condition_id = str(mkt.get("conditionId", "") or mkt.get("condition_id", ""))
        if not condition_id:
            return None

        question = mkt.get("question", "") or evt.get("title", "")
        slug = evt.get("slug", "") or mkt.get("slug", "")
        market_id = str(mkt.get("id", ""))

        end_time = self._parse_dt(mkt.get("endDate") or evt.get("endDate"))
        start_time = self._parse_dt(mkt.get("eventStartTime") or evt.get("startTime"))

        # Derive from slug if API doesn't return times
        if slug and (not start_time or not end_time):
            slug_ts = self._extract_slug_timestamp(slug)
            if slug_ts:
                if not start_time:
                    start_time = datetime.fromtimestamp(slug_ts, tz=timezone.utc)
                if not end_time:
                    end_time = (start_time or datetime.fromtimestamp(slug_ts, tz=timezone.utc)) + timedelta(seconds=WINDOW_SECONDS)

        tokens = []
        clob_ids = self._parse_json_field(mkt.get("clobTokenIds", "[]"), [])
        outcome_labels = self._parse_json_field(mkt.get("outcomes", '["Up", "Down"]'), ["Up", "Down"])
        outcome_prices = self._parse_json_field(mkt.get("outcomePrices", "[]"), [])

        for i, tid in enumerate(clob_ids):
            label = outcome_labels[i] if i < len(outcome_labels) else ("Up" if i == 0 else "Down")
            price = safe_float(outcome_prices[i]) if i < len(outcome_prices) else 0.0
            tokens.append(MarketToken(token_id=str(tid), outcome=str(label), price=price))

        if not tokens:
            return None

        return Market15Min(
            condition_id=condition_id,
            question=question,
            asset=asset,
            end_time=end_time,
            start_time=start_time,
            tokens=tokens,
            active=True,
            slug=slug,
            market_id=market_id,
            accepting_orders=True,
        )

    @staticmethod
    def _extract_slug_timestamp(slug: str) -> Optional[int]:
        parts = slug.rsplit("-", 1)
        if len(parts) == 2:
            try:
                return int(parts[-1])
            except ValueError:
                pass
        return None

    @staticmethod
    def _parse_dt(val) -> Optional[datetime]:
        if not val:
            return None
        try:
            if isinstance(val, str):
                return datetime.fromisoformat(val.replace("Z", "+00:00"))
            return datetime.fromtimestamp(float(val), tz=timezone.utc)
        except Exception:
            return None

    @staticmethod
    def _parse_json_field(val, default):
        if isinstance(val, str):
            try:
                return _json.loads(val)
            except Exception:
                return default
        return val if isinstance(val, list) else default


# ── Quick test ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    finder = MarketFinder()
    active = finder.find_active_markets()
    if not active:
        print("\nNo active Up/Down markets found right now.")
    for asset, mkt in active.items():
        print(f"\n[{asset}] {mkt.question}")
        print(f"  slug          : {mkt.slug}")
        print(f"  condition_id  : {mkt.condition_id}")
        print(f"  accepting     : {mkt.accepting_orders}")
        print(f"  start         : {mkt.start_time.isoformat() if mkt.start_time else '?'}")
        print(f"  ends in       : {mkt.seconds_remaining:.0f}s")
        for tok in mkt.tokens:
            print(f"  {tok.outcome:5s} token  : {tok.token_id[:24]}...  @ ${tok.price:.4f}")
