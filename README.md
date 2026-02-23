<p align="center">
  <img src="https://img.shields.io/badge/Polymarket-Up%2FDown%20Bot-blueviolet?style=for-the-badge&logo=ethereum&logoColor=white" alt="Polymarket Bot"/>
  <br/>
  <img src="https://img.shields.io/badge/Python-3.10+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python"/>
  <img src="https://img.shields.io/badge/Network-Polygon-8247E5?style=flat-square&logo=polygon&logoColor=white" alt="Polygon"/>
  <img src="https://img.shields.io/badge/Markets-15min%20Crypto-F7931A?style=flat-square&logo=bitcoin&logoColor=white" alt="15min"/>
  <img src="https://img.shields.io/badge/Mode-DryRun%20%7C%20Live-success?style=flat-square" alt="Mode"/>
</p>

<h1 align="center">🤖 Polymarket Up/Down Crypto Bot</h1>

<p align="center">
  Automated trading bot for Polymarket's 15-minute <strong>Up/Down</strong> crypto prediction markets.<br/>
  Supports <strong>BTC</strong>, <strong>ETH</strong>, <strong>SOL</strong>, and <strong>XRP</strong> with 6 built-in reversal-detection strategies.
</p>

---

## 📋 Table of Contents

- [🔑 Quick Start — The Only Thing You Need](#-quick-start--the-only-thing-you-need)
- [⚙️ How It Works](#️-how-it-works)
- [📁 Project Structure](#-project-structure)
- [🧠 The 6 Strategies](#-the-6-strategies)
- [🛡️ Risk Management](#️-risk-management)
- [🎛️ Configuration Reference](#️-configuration-reference)
- [📊 Trade Journal & Logs](#-trade-journal--logs)
- [❓ FAQ](#-faq)

---

## 🔑 Quick Start — The Only Thing You Need

> **You only need your Private Key (Signer) from Polymarket.**
> The bot will auto-generate all API credentials for you.

### Step 1 — Clone the Repository

```bash
git clone https://github.com/jinxituly/polymarket-trading-bot-BTC-15min
cd polymarket-trading-bot-BTC-15min
```

### Step 2 — Get Your Private Key from Polymarket

1. Go to [polymarket.com](https://polymarket.com) and log in
2. Open your browser **DevTools** → `F12` or `Ctrl+Shift+I`
3. Go to the **Console** tab
4. Type the following command and press Enter:

```js
copy(JSON.parse(localStorage.getItem("polymarket-auth"))?.signer)
```

5. Your **private key** is now copied to your clipboard ✅
   - It looks like: `0x04431770e1c3...7714a61a7`

> 💡 This is the **Magic Reveal** method — it extracts the signer key that Polymarket generated for your account.

### Step 3 — Add Your Private Key to `.env`

1. Open the `.env` file in the project root
2. Paste your private key on the `PRIVATE_KEY=` line:

```env
PRIVATE_KEY=0xYOUR_PRIVATE_KEY_HERE
```

3. Leave the API credential fields **empty** — they will be auto-filled:

```env
API_KEY=
API_SECRET=
API_PASSPHRASE=
```

4. Save the file ✅

### Step 4 — Install Dependencies

```bash
pip install -r requirements.txt
```

### Step 5 — Run the Bot

```bash
python bot.py
```

🎉 **That's it!** On startup, the bot will:

1. 🔐 Read your `PRIVATE_KEY` from `.env`
2. 🔄 Derive fresh `API_KEY`, `API_SECRET`, and `API_PASSPHRASE`
3. 📝 Auto-write the new credentials back into `.env`
4. 🚀 Start scanning markets and trading

> The credentials are re-derived **every time** the bot starts, so you never need to worry about expired keys.

---

## ⚙️ How It Works

```
┌─────────────────────────────────────────────────────────────────┐
│                        BOT LIFECYCLE                            │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  1. 🔐 Authenticate                                            │
│     └─ Private Key → derive API creds → connect to CLOB        │
│                                                                 │
│  2. 🔍 Discover Markets                                        │
│     └─ Find active 15-min Up/Down markets (BTC/ETH/SOL/XRP)    │
│                                                                 │
│  3. 📊 Poll Order Books (every 1 second)                       │
│     └─ Fetch bids/asks → compute mid-price, spread, depth      │
│                                                                 │
│  4. 🧠 Run 6 Strategies                                        │
│     └─ RSI + Imbalance + Velocity + Mean-Rev + S/R + Direction  │
│                                                                 │
│  5. 💰 Place Orders                                             │
│     └─ When confidence ≥ threshold → limit buy at ≤ target      │
│                                                                 │
│  6. 🛡️ Manage Risk                                             │
│     └─ Stop-loss, trailing stop, time exit, drawdown breaker    │
│                                                                 │
│  7. 🔄 Rotate Markets                                          │
│     └─ When 15-min window closes → find next active market      │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

### 🔁 The Loop

The bot runs in a continuous loop, polling order books every **1 second**:

```
while running:
    ├── Refresh markets (every 30 cycles)
    ├── For each tracked asset (SOL, XRP, etc.):
    │   ├── Fetch order book snapshot
    │   ├── Feed price data to strategy engine
    │   ├── If composite confidence ≥ threshold → ENTER trade
    │   ├── If position open → check exit conditions
    │   └── Log state changes
    └── Sleep 1 second
```

---

## 📁 Project Structure

```
5-strats/
├── 🤖 bot.py              Main bot — lifecycle, order placement, position management
├── ⚙️ config.py            Central config — loads all values from .env
├── 🔑 derive_keys.py       Auto-derives API credentials from private key
├── 🔍 market_finder.py     Discovers active 15-min Up/Down markets via Gamma API
├── 📊 orderbook.py         Fetches & analyzes CLOB order books (bid/ask/depth)
├── 🧠 strategies.py        6 reversal-detection strategies + composite scoring
├── 📒 trade_journal.py     Per-asset trade logging, summaries & comparisons
├── 🔧 utils.py             Shared helpers (logging, timestamps, safe parsing)
├── 📄 .env                 Your configuration (private key + all settings)
│
├── 📂 logs/                Session logs (JSONL format)
│   └── session_*.jsonl
│
└── 📂 trades/              Trade records (JSON per trade)
    ├── BTC/
    ├── ETH/
    ├── SOL/
    ├── XRP/
    ├── _summary.json       Global aggregate stats
    └── _comparison.json    Side-by-side asset comparison
```

---

## 🧠 The 6 Strategies

Each strategy independently produces a signal from **-1** (bearish/Down) to **+1** (bullish/Up). The engine combines them into a **composite confidence score**.

| # | Strategy | What It Detects | Signal |
|---|----------|----------------|--------|
| 1 | 📈 **RSI Momentum Reversal** | Oversold/overbought on fast 8-period RSI | Reversal incoming |
| 2 | 📚 **Order-Book Imbalance** | Bid depth vs ask depth ratio | Which side has more support |
| 3 | 🏎️ **Price Velocity/Deceleration** | Speed + acceleration of price movement | Trend exhaustion |
| 4 | 📏 **Mean-Reversion Band** | Z-score deviation from rolling mean | Stretched price snapping back |
| 5 | 🧱 **Support/Resistance** | Large resting orders in the book | Price floors & ceilings |
| 6 | 🧭 **Price Direction** | Simple trend over recent window | Overall momentum |

> 🎯 A trade is placed when the **composite confidence** meets the threshold (default: 30%) and the entry price is ≤ $0.49.

---

## 🛡️ Risk Management

The bot has **multiple layers** of protection:

| Feature | Default | Description |
|---------|---------|-------------|
| 🛑 **Stop-Loss** | $0.22 | Hard floor — exit immediately if price drops below |
| 📉 **Trailing Stop** | 15¢ distance | Follows price up, locks in profits |
| 🚨 **Emergency Exit** | $0.20 | Absolute bottom — force exit no matter what |
| ⏱️ **Time-Based Exit** | 60s before expiry | Exit before the market closes |
| ⏳ **Min Hold** | 30s | Don't panic-sell too early |
| ❄️ **Cooldown** | 60s after stop-out | Wait before re-entering after a loss |
| 📊 **Drawdown Breaker** | -$15 | Pause asset if rolling PnL drops too far |
| 🔒 **Max Exposure** | $200 | Total capital at risk across all positions |
| 🏊 **Mid-Life Underwater** | 50% life / 30% loss | Exit stale losing trades early |

---

## 🎛️ Configuration Reference

All settings live in `.env`. Here's the full reference:

### 🔐 Authentication (auto-generated)

| Variable | Description |
|----------|-------------|
| `PRIVATE_KEY` | ⭐ **Your signer key** — the only thing you need to set |
| `API_KEY` | Auto-derived on startup |
| `API_SECRET` | Auto-derived on startup |
| `API_PASSPHRASE` | Auto-derived on startup |
| `CHAIN_ID` | `137` (Polygon Mainnet) |
| `SIGNATURE_TYPE` | `1` (POLY_PROXY) |

### 💰 Trading

| Variable | Default | Description |
|----------|---------|-------------|
| `DRY_RUN` | `true` | Paper trading mode (no real orders) |
| `TARGET_ENTRY_PRICE` | `0.49` | Max price to pay for an entry |
| `ENTRY_SIZE_USDC` | `10` | USDC per trade |
| `MAX_POSITION_SIZE` | `50` | Max single position size |
| `MAX_TOTAL_EXPOSURE` | `200` | Max total capital at risk |
| `BANKROLL` | `1000` | Starting bankroll for tracking |

### 📊 Asset Selection

| Variable | Default | Description |
|----------|---------|-------------|
| `ACTIVE_ASSETS` | `SOL,XRP` | Which assets to trade (comma-separated) |
| `BLOCKED_ASSETS` | `BTC,ETH` | Assets to exclude |
| `SIZE_MULTIPLIER_SOL` | `1.0` | Position size multiplier per asset |
| `SIZE_MULTIPLIER_XRP` | `1.2` | Position size multiplier per asset |

### 🧠 Strategy Tuning

| Variable | Default | Description |
|----------|---------|-------------|
| `STRATEGY_CONFIDENCE_THRESHOLD` | `0.30` | Min confidence to enter (0-1) |
| `RSI_PERIOD` | `8` | RSI lookback (samples at 1s poll) |
| `RSI_OVERSOLD` | `35` | RSI oversold threshold |
| `RSI_OVERBOUGHT` | `65` | RSI overbought threshold |
| `IMBALANCE_THRESHOLD` | `1.0` | Order-book imbalance trigger |
| `MEAN_REVERSION_STD` | `1.5` | Z-score threshold for mean reversion |
| `YES_CONFIDENCE_PREMIUM` | `0.15` | Extra confidence needed for YES-side |

---

## 📊 Trade Journal & Logs

### 📒 Trade Records

Every trade is saved as a JSON file in `trades/<ASSET>/`:

```
trades/
├── SOL/
│   ├── 20260223_152334_b91690bb.json    ← individual trade
│   └── _summary.json                    ← SOL-specific stats
├── XRP/
│   ├── 20260223_182516_f97373d8.json
│   └── _summary.json
├── _summary.json                        ← global stats
└── _comparison.json                     ← side-by-side dashboard
```

### 📜 Session Logs

Real-time session logs are saved in `logs/` as JSONL (one JSON object per line):

```
logs/session_20260223_150533.jsonl
```

---

## ❓ FAQ

**Q: Do I need to manually derive API keys?**
> No! Just add your `PRIVATE_KEY` to `.env` and the bot handles the rest automatically on every startup.

**Q: Where do I get the private key?**
> From Polymarket's browser console — see [Step 1](#step-1--get-your-private-key-from-polymarket) above.

**Q: Is it safe to run in DRY_RUN mode?**
> Yes — with `DRY_RUN=true` (the default), no real orders are placed. The bot simulates everything.

**Q: How do I switch to live trading?**
> Set `DRY_RUN=false` in `.env`. **Make sure you understand the risks first.**

**Q: Can I trade only specific assets?**
> Yes — set `ACTIVE_ASSETS=SOL` or `BLOCKED_ASSETS=BTC,ETH` in `.env`.

**Q: What happens when a 15-min market expires?**
> The bot automatically discovers and rotates to the next active market window.

**Q: How do I stop the bot?**
> Press `Ctrl+C` — it handles graceful shutdown.

---

<p align="center">
  <sub>Built for Polymarket 15-minute Up/Down crypto prediction markets on Polygon.</sub><br/>
  <sub>⚠️ Trading involves risk. Use at your own discretion.</sub>
</p>
