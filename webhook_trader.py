"""
ES / NQ Fully-Auto Paper Trader — TradingView alert -> Tradovate DEMO

PAPER / DEMO ONLY. This code will ONLY talk to demo.tradovateapi.com.
It refuses to use live.tradovateapi.com. Do not change that.

Flow:
  TradingView Pine alert  ->  POST /webhook  ->  guardrails  ->  Tradovate placeOSO
  Primary = Market entry, bracket1 = Limit TP, bracket2 = Stop SL (OCO)

Guardrails (all on by default, edit config.yaml to change them):
  - DRY_RUN=true by default: logs the order, places NOTHING.
    Set DRY_RUN=false only with Tradovate DEMO credentials set.
  - Trade window Mon-Fri 09:45-12:00 America/New_York only.
  - Max 2 trades per day, 1 contract.
  - Only ES / NQ, only LONG / SHORT.
  - Kill switch: create a file named KILL_SWITCH in this folder and
    every webhook is rejected until you delete it.
  - Dedupe: same signal within 60 seconds is ignored.
  - Webhook secret: set WEBHOOK_SECRET env var, TradingView must send it
    as header X-Webhook-Secret or ?secret=...

Secrets: NEVER put them in this file or in config.yaml.
Use environment variables only:
  TRADOVATE_USER, TRADOVATE_PASSWORD, TRADOVATE_CID, TRADOVATE_SEC,
  TRADOVATE_ACCOUNT_ID, TRADOVATE_ACCOUNT_SPEC, WEBHOOK_SECRET

Run:
  pip install -r requirements.txt
  DRY_RUN=true python webhook_trader.py
  # test (in another terminal):
  curl -X POST http://127.0.0.1:5000/webhook -H 'Content-Type: application/json' \
    -d '{"action":"LONG","symbol":"ES","entry":6023.16,"sl":6016.78,"tp":6035.92}'

Tradovate docs used:
  - Demo host: https://demo.tradovateapi.com/v1
  - Auth: POST /v1/auth/accessTokenRequest, token lasts 80 minutes
  - placeOSO: primary order + bracket1 + bracket2, brackets are OCO
"""
import json
import os
import re
import sys
from datetime import datetime, date
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import yaml
from flask import Flask, request, jsonify

BASE = Path(__file__).resolve().parent
CONFIG = yaml.safe_load((BASE / "config.yaml").read_text()) if (BASE / "config.yaml").exists() else {}

# --- HARD SAFETY: demo only, never live ---
TRADOVATE_BASE = "https://demo.tradovateapi.com/v1"
assert "live" not in TRADOVATE_BASE, "Live trading is blocked in this file."

ET = ZoneInfo("America/New_York")
app = Flask(__name__)

LOG = BASE / "trades-log.jsonl"
_seen = {}   # signal key -> timestamp, dedupe
_trades_today = {"date": None, "count": 0}
_token = {"access": None, "expires": None, "user_id": None}


def env(name, default=""):
    return os.environ.get(name, default)


def dry_run():
    return env("DRY_RUN", str(CONFIG.get("dry_run", True))).lower() in ("1", "true", "yes")


def log_trade(record):
    record["logged_at"] = datetime.now(ET).isoformat()
    with LOG.open("a") as f:
        f.write(json.dumps(record) + "\n")
    print(json.dumps(record), flush=True)


def kill_switch_on():
    return (BASE / "KILL_SWITCH").exists()


def in_trade_window(now=None):
    if env("BYPASS_WINDOW_FOR_TEST", "0") == "1":
        return True
    now = now or datetime.now(ET)
    if now.weekday() >= 5:  # Sat / Sun
        return False
    start = CONFIG.get("trade_window_start", "09:45")
    end = CONFIG.get("trade_window_end", "12:00")
    sh, sm = map(int, start.split(":"))
    eh, em = map(int, end.split(":"))
    return (sh * 60 + sm) <= (now.hour * 60 + now.minute) < (eh * 60 + em)


def trades_today_count():
    today = date.today().isoformat()
    if _trades_today["date"] != today:
        _trades_today["date"] = today
        _trades_today["count"] = 0
    return _trades_today["count"]


def parse_alert(raw):
    """Accept JSON or the Pine alert text:
       LONG ES | Entry 6023.16 | SL 6016.78 | TP 6035.92
       SHORT NQ | Entry 27437 | SL 27716.5 | TP 26878
    Returns dict or None."""
    if isinstance(raw, dict):
        action = str(raw.get("action", raw.get("side", ""))).upper()
        symbol = str(raw.get("symbol", raw.get("ticker", ""))).upper()
        # TradingView sends ES! / NQ! — strip the !
        symbol = symbol.replace("!", "").replace("CME:", "")
        # "ES" from "ES1!" etc.
        symbol = re.sub(r"[^A-Z]", "", symbol)[:2]
        try:
            return {"action": action, "symbol": symbol,
                    "entry": float(raw.get("entry", raw.get("price", 0))),
                    "sl": float(raw.get("sl", raw.get("stop", 0))),
                    "tp": float(raw.get("tp", raw.get("target", 0)))}
        except (TypeError, ValueError):
            return None
    text = str(raw or "")
    m = re.search(r"(LONG|SHORT)\s+([A-Z]{2})[^0-9]*?Entry\s*([0-9.]+).*?SL\s*([0-9.]+).*?TP\s*([0-9.]+)",
                  text, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    return {"action": m.group(1).upper(), "symbol": m.group(2).upper(),
            "entry": float(m.group(3)), "sl": float(m.group(4)), "tp": float(m.group(5))}


def get_token():
    """Tradovate accessTokenRequest. Token lasts 80 minutes, renew via cache."""
    import time
    if _token["access"] and _token["expires"] and time.time() < _token["expires"] - 60:
        return _token["access"]
    body = {
        "name": env("TRADOVATE_USER"),
        "password": env("TRADOVATE_PASSWORD"),
        "appId": "Bjorn Auto Trader",
        "appVersion": "1.0",
        "cid": int(env("TRADOVATE_CID", "0") or 0),
        "sec": env("TRADOVATE_SEC"),
    }
    if not all([body["name"], body["password"], body["sec"]]):
        raise RuntimeError("Tradovate credentials missing — set TRADOVATE_USER / PASSWORD / CID / SEC in env vars.")
    r = requests.post(f"{TRADOVATE_BASE}/auth/accessTokenRequest", json=body, timeout=20)
    r.raise_for_status()
    data = r.json()
    _token["access"] = data["accessToken"]
    _token["user_id"] = data.get("userId")
    # expirationTime is ISO; fall back to 75 minutes from now
    _token["expires"] = time.time() + 75 * 60
    return _token["access"]


def place_oso(signal):
    """Place a bracketed market order on Tradovate DEMO via placeOSO.
    bracket1 = TP Limit, bracket2 = SL Stop — they are OCO."""
    token = get_token()
    account_id = int(env("TRADOVATE_ACCOUNT_ID", "0") or 0)
    symbol = CONFIG.get("symbols", {}).get(signal["symbol"], {}).get("tradovate_symbol")
    if not symbol:
        raise RuntimeError(f"No tradovate_symbol in config.yaml for {signal['symbol']} — check the front-month contract, e.g. ESH6 / NQH6.")
    is_long = signal["action"] == "LONG"
    payload = {
        "accountSpec": env("TRADOVATE_ACCOUNT_SPEC", env("TRADOVATE_USER")),
        "accountId": account_id,
        "action": "Buy" if is_long else "Sell",
        "symbol": symbol,
        "orderQty": int(CONFIG.get("contracts", 1)),
        "orderType": "Market",
        "timeInForce": "Day",
        "isAutomated": True,
        "bracket1": {"action": "Sell" if is_long else "Buy", "orderType": "Limit", "price": signal["tp"]},
        "bracket2": {"action": "Sell" if is_long else "Buy", "orderType": "Stop", "stopPrice": signal["sl"]},
    }
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token}"}
    r = requests.post(f"{TRADOVATE_BASE}/order/placeOSO", json=payload, headers=headers, timeout=20)
    r.raise_for_status()
    return r.json()


@app.get("/health")
def health():
    return jsonify({"ok": True, "dry_run": dry_run(), "kill_switch": kill_switch_on(),
                    "trades_today": trades_today_count(), "in_window": in_trade_window(),
                    "tradovate_host": TRADOVATE_BASE})


@app.post("/webhook")
def webhook():
    now = datetime.now(ET)
    # --- secret ---
    secret = env("WEBHOOK_SECRET", "")
    if secret:
        got = request.headers.get("X-Webhook-Secret") or request.args.get("secret", "")
        if got != secret:
            return jsonify({"ok": False, "error": "bad webhook secret"}), 401
    if kill_switch_on():
        return jsonify({"ok": False, "error": "kill switch on — no trades"}), 403

    raw = request.get_json(silent=True)
    if raw is None:
        raw = request.get_data(as_text=True)
    signal = parse_alert(raw)
    if not signal or signal["action"] not in ("LONG", "SHORT") or signal["symbol"] not in ("ES", "NQ"):
        log_trade({"status": "rejected", "reason": "unparsable signal", "raw": str(raw)[:500]})
        return jsonify({"ok": False, "error": "could not parse signal — send LONG/SHORT ES/NQ with Entry/SL/TP"}), 400

    # --- dedupe ---
    key = f"{signal['action']}-{signal['symbol']}-{signal['entry']}"
    if key in _seen and (now.timestamp() - _seen[key]) < 60:
        return jsonify({"ok": False, "error": "duplicate signal ignored"}), 200
    _seen[key] = now.timestamp()

    # --- guardrails ---
    if not in_trade_window(now):
        log_trade({"status": "rejected", "reason": "outside trade window 09:45-12:00 ET Mon-Fri", **signal})
        return jsonify({"ok": False, "error": "outside trade window"}), 200
    max_trades = int(CONFIG.get("max_trades_per_day", 2))
    if trades_today_count() >= max_trades:
        log_trade({"status": "rejected", "reason": "max trades per day reached", **signal})
        return jsonify({"ok": False, "error": "max trades per day reached"}), 200
    if not (signal["sl"] and signal["tp"] and signal["entry"]):
        return jsonify({"ok": False, "error": "missing SL/TP/entry"}), 400

    # --- dry run: log only, place nothing ---
    if dry_run():
        _trades_today["count"] += 1
        log_trade({"status": "DRY_RUN — order NOT placed", "mode": "paper-simulated", **signal})
        return jsonify({"ok": True, "dry_run": True, "signal": signal,
                        "note": "DRY_RUN is on. Set DRY_RUN=false + Tradovate DEMO credentials to place real paper orders."})

    # --- live paper (demo only) ---
    try:
        result = place_oso(signal)
    except Exception as e:
        log_trade({"status": "error", "error": str(e), **signal})
        return jsonify({"ok": False, "error": str(e)}), 502
    _trades_today["count"] += 1
    log_trade({"status": "PLACED on Tradovate DEMO", "tradovate": result, **signal})
    return jsonify({"ok": True, "dry_run": False, "signal": signal, "tradovate": result})


if __name__ == "__main__":
    port = int(env("PORT", "5000"))
    print(f"Bjorn auto-trader — DEMO ONLY ({TRADOVATE_BASE}) — DRY_RUN={dry_run()} — port {port}", flush=True)
    print("Kill switch: create a file named KILL_SWITCH in this folder to stop all trading.", flush=True)
    app.run(host="0.0.0.0", port=port)
