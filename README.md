# ES / NQ Fully-Auto Paper Trader — TradingView alert → Tradovate DEMO

**PAPER / DEMO ONLY. This code only talks to `demo.tradovateapi.com`.**
It will not use `live.tradovateapi.com`. Do not change that.

## What it does

```
TradingView Pine alert
  "LONG ES | Entry 6023.16 | SL 6016.78 | TP 6035.92"
        ↓  POST /webhook
Bjorn auto-trader (this server)
  - checks webhook secret, kill switch, trade window, max 2/day, dedupe
        ↓  (only if DRY_RUN=false)
Tradovate DEMO — placeOSO
  Market entry + Limit TP + Stop SL, as one OCO bracket
```

Tradovate docs used:
- Demo host is `https://demo.tradovateapi.com/v1`, live is `live.tradovateapi.com` — this code hard-codes demo.
- Auth: `POST /v1/auth/accessTokenRequest`, token lasts 80 minutes.
- placeOSO: primary order + `bracket1` + `bracket2`, brackets are linked as OCO, so filling one cancels the other.

## Guardrails (on by default)

- `dry_run: true` in `config.yaml` — logs the order, places nothing. This is the default.
- Trade window Mon–Fri **09:45–12:00 ET** only.
- Max **2 trades/day, 1 contract**.
- Only ES / NQ, only LONG / SHORT.
- Kill switch: create a file named `KILL_SWITCH` in this folder — every webhook is rejected until you delete it.
- Dedupe: same signal within 60 seconds is ignored.
- Webhook secret: set `WEBHOOK_SECRET`, TradingView must send it as header `X-Webhook-Secret` or `?secret=...`

## Step 1 — Get Tradovate DEMO API access (you do this, ~10 min)

1. Log in at `trader.tradovate.com` with your **demo / paper** account — not live.
2. Settings → **API Access** → accept the API docs / attestation if it asks.
3. Generate an API key. Save the **cid** and **sec** (secret) — you only see the secret once.
4. Note your demo account ID and account name/spec (e.g. `DEMO123456`).
5. Check the front-month contract symbol in Tradovate for ES and NQ, and put them in `config.yaml` under `tradovate_symbol` (e.g. `ESH6` / `NQH6` in Dec 2026 — update every Mar/Jun/Sep/Dec roll).

You need API access granted on the account — if Settings → API Access is missing, contact Tradovate/NinjaTrader support to enable it. Do not use a live account for this.

## Step 2 — Run it (dry run first)

```bash
cd auto-trader
pip install -r requirements.txt
DRY_RUN=true python webhook_trader.py
# server on http://127.0.0.1:5000
```

Test it (in another terminal — this bypasses the trade window just for the test):

```bash
BYPASS_WINDOW_FOR_TEST=1 curl -X POST http://127.0.0.1:5000/webhook \
  -H 'Content-Type: application/json' \
  -d '{"action":"LONG","symbol":"ES","entry":6023.16,"sl":6016.78,"tp":6035.92}'
```

You should get `{"ok": true, "dry_run": true, ...}` and a line in `trades-log.jsonl`.
Check `GET /health` too — it shows dry_run, kill switch, trades today, in-window.

## Step 3 — Put it on a server that stays on

TradingView needs a public HTTPS URL. A laptop that sleeps won't work.

Easiest: **Railway** or **Render** (free tier is enough to start).
1. Upload this `auto-trader` folder to GitHub, connect it to Railway/Render.
2. Set these env vars in Railway/Render — never in the code:
   - `DRY_RUN=true` (keep true until the test below passes)
   - `WEBHOOK_SECRET=` — pick a long random string
   - `TRADOVATE_USER=`, `TRADOVATE_PASSWORD=`, `TRADOVATE_CID=`, `TRADOVATE_SEC=`
   - `TRADOVATE_ACCOUNT_ID=`, `TRADOVATE_ACCOUNT_SPEC=`
   - `PORT=` — Railway/Render sets this automatically
3. Deploy, copy your public URL, e.g. `https://your-app.up.railway.app`
4. Test the public URL the same way as Step 2, with `?secret=YOUR_SECRET`.

## Step 4 — TradingView alert → webhook

1. In TradingView, open your ES! 5m chart with the fixed Pine strategy on it.
2. Alerts → Create Alert.
3. Condition: `SMC ORB ES/NQ` → `alert() function calls only`
4. **Webhook URL:** paste `https://your-app.up.railway.app/webhook?secret=YOUR_SECRET`
   - TradingView webhooks need a paid plan (Essential+). If you don't have it, this won't work — use the semi-auto alerts instead.
5. Message: leave the Pine `alert()` text as-is. The server parses:
   `LONG ES | Entry 6023.16 | SL 6016.78 | TP 6035.92`
   It also accepts JSON: `{"action":"LONG","symbol":"ES","entry":6023.16,"sl":6016.78,"tp":6035.92}`
6. Turn on Notifications so you still see every trade it takes.

## Step 5 — Go live-paper (Tradovate DEMO only)

Only after the dry-run test passes and you've watched it log 2–3 real alerts correctly:

1. In Railway/Render, set `DRY_RUN=false`.
2. Redeploy, check `/health` says `dry_run: false`.
3. Wait for the next alert in the 09:45–12:00 ET window. Check Tradovate demo — the order should appear as a Market entry with TP Limit + SL Stop brackets.
4. Watch it for 2 weeks on paper. Log is in `trades-log.jsonl`.

**Kill it instantly:** create the `KILL_SWITCH` file in the app folder, or in Railway/Render set `DRY_RUN=true` and redeploy. Also close any open demo position in Tradovate itself — the kill switch stops *new* trades, it does not close an open one.

## What you can change (no code)

Edit `config.yaml` and restart:
- `dry_run`, `max_trades_per_day`, `contracts`
- `trade_window_start` / `trade_window_end`
- `tradovate_symbol` per ES / NQ

## What this does NOT do

- No live / funded trading. No Tradeify account. No TradingView login taken.
- No position sizing beyond 1 contract in config.
- It does not close a position if the server dies mid-trade — check Tradovate demo each morning.
- Tradovate tokens expire after 80 minutes — the server re-authenticates automatically, but if Tradovate locks the account for 2FA / password, it will log an error and place nothing.

## Files

- `webhook_trader.py` — Flask server, guardrails, Tradovate placeOSO
- `config.yaml` — your editable settings
- `requirements.txt` — flask, requests, pyyaml
- `trades-log.jsonl` — created on first trade, one JSON line per signal
