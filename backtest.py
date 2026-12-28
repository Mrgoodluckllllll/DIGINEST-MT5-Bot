import os
import json
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta
from bisect import bisect_right

TICKERALL_API_KEY = os.environ["TICKERALL_API_KEY"].strip()
MT5_LOGIN = int(os.environ["MT5_LOGIN"])
MT5_PASSWORD = os.environ["MT5_PASSWORD"].strip()
MT5_SERVER = os.environ["MT5_SERVER"].strip()
SYMBOLS = ["XAU/USD"]
HOURS = int(os.environ.get("BACKTEST_HOURS", "2160"))

def parse_time(raw):
    if isinstance(raw, (int, float)):
        ts = raw / 1000 if raw > 10000000000 else raw
        return datetime.fromtimestamp(ts, timezone.utc)
    dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

def session():
    headers = {"Authorization": f"Bearer {TICKERALL_API_KEY}", "Content-Type": "application/json"}
    req = urllib.request.Request("https://api.tickerall.com/v1/sessions", data=json.dumps({"broker": "mt5", "server": MT5_SERVER, "account": MT5_LOGIN, "password": MT5_PASSWORD}).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode())
    if data.get("isDemo") is False:
        raise Exception("No be demo account, blocked")
    return headers, data["accountId"]

HEADERS, ACCOUNT_ID = session()

def get_candles(symbol):
    params = urllib.parse.urlencode({"symbol": symbol.replace("/", ""), "timeframe": "M15", "hours": HOURS})
    req = urllib.request.Request(f"https://api.tickerall.com/v1/accounts/{ACCOUNT_ID}/candles?{params}", headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode())
    raw = data.get("candles") or data.get("data") or data.get("items") or [] if isinstance(data, dict) else data
    candles = []
    for c in raw:
        candles.append({"dt": parse_time(c.get("timestamp") or c.get("time") or c.get("datetime") or c.get("openTime")), "open": float(c["open"]), "high": float(c["high"]), "low": float(c["low"]), "close": float(c["close"])})
    candles.sort(key=lambda c: c["dt"])
    print(symbol, "candles:", len(candles), candles[0]["dt"], "to", candles[-1]["dt"])
    return candles

def resample(candles, minutes):
    groups, order = {}, []
    for c in candles:
        bucket = c["dt"].replace(minute=0, second=0, microsecond=0)
        bucket = bucket.replace(hour=(c["dt"].hour // (minutes // 60)) * (minutes // 60))
        if bucket not in groups:
            groups[bucket] = {"dt": bucket, "open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]}
            order.append(bucket)
        else:
            g = groups[bucket]
            g["high"] = max(g["high"], c["high"])
            g["low"] = min(g["low"], c["low"])
            g["close"] = c["close"]
    return [groups[k] for k in order]

def ema_series(prices, period):
    out = [None] * len(prices)
    if len(prices) < period:
        return out
    k = 2 / (period + 1)
    v = sum(prices[:period]) / period
    out[period - 1] = v
    for i in range(period, len(prices)):
        v = prices[i] * k + v * (1 - k)
        out[i] = v
    return out

def rsi_series(prices, period=14):
    out = [None] * len(prices)
    gains = [max(prices[i] - prices[i-1], 0) for i in range(1, len(prices))]
    losses = [max(prices[i-1] - prices[i], 0) for i in range(1, len(prices))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i + 1] = 100 if avg_loss == 0 else 100 - (100 / (1 + avg_gain / avg_loss))
    return out

def atr_series(candles, period=14):
    out = [None] * len(candles)
    ranges = []
    for i in range(1, len(candles)):
        ranges.append(max(candles[i]["high"] - candles[i]["low"], abs(candles[i]["high"] - candles[i-1]["close"]), abs(candles[i]["low"] - candles[i-1]["close"])))
    v = sum(ranges[:period]) / period
    out[period] = v
    for i in range(period, len(ranges)):
        v = (v * (period - 1) + ranges[i]) / period
        out[i + 1] = v
    return out

def adx(candles, period=14):
    trs, plus_dm, minus_dm = [], [], []
    for i in range(1, len(candles)):
        high, low = candles[i]["high"], candles[i]["low"]
        prev_high, prev_low, prev_close = candles[i-1]["high"], candles[i-1]["low"], candles[i-1]["close"]
        up, down = high - prev_high, prev_low - low
        plus_dm.append(up if up > down and up > 0 else 0)
        minus_dm.append(down if down > up and down > 0 else 0)
        trs.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    def wilder(values):
        result = [sum(values[:period])]
        for v in values[period:]:
            result.append(result[-1] - result[-1] / period + v)
        return result
    dx_values = []
    for tr, plus, minus in zip(wilder(trs), wilder(plus_dm), wilder(minus_dm)):
        if tr == 0:
            continue
        plus_di, minus_di = 100 * plus / tr, 100 * minus / tr
        if plus_di + minus_di:
            dx_values.append(100 * abs(plus_di - minus_di) / (plus_di + minus_di))
    if len(dx_values) < period:
        return dx_values[-1] if dx_values else 0
    v = sum(dx_values[:period]) / period
    for dx in dx_values[period:]:
        v = (v * (period - 1) + dx) / period
    return v

def bounce_direction(candles, ema, atr, body_min=0.3):
    last = candles[-1]
    mid = (last["high"] + last["low"]) / 2
    candle_range = last["high"] - last["low"]
    body = abs(last["close"] - last["open"])
    strong_body = candle_range > 0 and body >= candle_range * body_min
    up = strong_body and last["low"] <= ema + atr * 0.25 and last["close"] > ema and last["close"] > last["open"] and last["close"] > mid
    down = strong_body and last["high"] >= ema - atr * 0.25 and last["close"] < ema and last["close"] < last["open"] and last["close"] < mid
    return up, down

def session_open(symbol, dt):
    lagos = dt + timedelta(hours=1)
    if lagos.weekday() >= 5:
        return False
    return 9 <= lagos.hour < 20 if symbol == "XAU/USD" else 8 <= lagos.hour < 20

def run_variant(symbol, candles, tp2_r=2.5):
    prices = [c["close"] for c in candles]
    ema21 = ema_series(prices, 21)
    atrs = atr_series(candles)
    candles_1h, candles_4h = resample(candles, 60), resample(candles, 240)
    closes_1h = [c["close"] for c in candles_1h]
    closes_4h = [c["close"] for c in candles_4h]
    ema_1h, ema_4h = ema_series(closes_1h, 50), ema_series(closes_4h, 50)
    times_1h = [c["dt"] for c in candles_1h]
    times_4h = [c["dt"] for c in candles_4h]
    trades, position, last_exit = [], None, -999
    funnel = {"session": 0, "trend": 0, "ema": 0, "adx": 0, "structure": 0, "blocked": 0}
    for i in range(200, len(candles) - 1):
        c = candles[i]
        if position:
            p = position
            buy = p["direction"] == "BUY"
            hit_sl = c["low"] <= p["sl"] if buy else c["high"] >= p["sl"]
            hit_tp1 = c["high"] >= p["tp1"] if buy else c["low"] <= p["tp1"]
            hit_tp2 = c["high"] >= p["tp2"] if buy else c["low"] <= p["tp2"]
            done = None
            if hit_sl:
                done = p["banked"] - p["remaining"]
            elif hit_tp2:
                done = p["banked"] + (0 if p["tp1_done"] else 0.75) + tp2_r * 0.5
            elif hit_tp1 and not p["tp1_done"]:
                p["banked"] += 0.75
                p["remaining"] = 0.5
                p["tp1_done"] = True
            if done is None and i - p["entry_i"] >= 96:
                move = (c["close"] - p["entry"]) / p["risk"] if buy else (p["entry"] - c["close"]) / p["risk"]
                done = p["banked"] + move * p["remaining"]
            if done is not None:
                trades.append(done)
                position, last_exit = None, i
            continue
        if i - last_exit < 2 or not session_open(symbol, c["dt"]):
            continue
        funnel["session"] += 1
        idx_1h = bisect_right(times_1h, c["dt"] - timedelta(hours=1)) - 1
        idx_4h = bisect_right(times_4h, c["dt"] - timedelta(hours=4)) - 1
        if idx_1h < 50 or idx_4h < 50 or not ema21[i] or not atrs[i]:
            continue
        trend_up = closes_1h[idx_1h] > ema_1h[idx_1h] and closes_4h[idx_4h] > ema_4h[idx_4h]
        trend_down = closes_1h[idx_1h] < ema_1h[idx_1h] and closes_4h[idx_4h] < ema_4h[idx_4h]
        if not trend_up and not trend_down:
            continue
        funnel["trend"] += 1
        price, atr = prices[i], atrs[i]
        if abs(price - ema21[i]) / atr > 1.0:
            continue
        if trend_up and price <= ema21[i]:
            continue
        if trend_down and price >= ema21[i]:
            continue
        funnel["ema"] += 1
        window = candles[i-199:i+1]
        if adx(window) < 28:
            continue
        funnel["adx"] += 1
        structure_up, structure_down = bounce_direction(window, ema21[i], atr, 0.3)
        direction = None
        if trend_up and structure_up and not structure_down:
            direction = "BUY"
        elif trend_down and structure_down and not structure_up:
            direction = "SELL"
        else:
            continue
        funnel["structure"] += 1
        entry = candles[i+1]["open"]
        if abs(entry - price) > atr * 0.35:
            funnel["blocked"] += 1
            continue
        swing_high = max(x["high"] for x in window[-21:-1])
        swing_low = min(x["low"] for x in window[-21:-1])
        if direction == "BUY":
            sl = min(entry - atr * 1.2, min(x["low"] for x in window[-6:]) - atr * 0.2)
            risk = entry - sl
            tp1, tp2 = entry + risk * 1.5, entry + risk * tp2_r
            if entry < swing_high < tp1:
                funnel["blocked"] += 1
                continue
        else:
            sl = max(entry + atr * 1.2, max(x["high"] for x in window[-6:]) + atr * 0.2)
            risk = sl - entry
            tp1, tp2 = entry - risk * 1.5, entry - risk * tp2_r
            if tp1 < swing_low < entry:
                funnel["blocked"] += 1
                continue
        if risk > atr * 2.0 or risk <= 0:
            funnel["blocked"] += 1
            continue
        position = {"direction": direction, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2, "risk": risk, "entry_i": i + 1, "banked": 0, "remaining": 1.0, "tp1_done": False}
    print(symbol, "tp2_r", tp2_r, "FUNNEL", funnel)
    return trades

def report(name, trades):
    wins = [t for t in trades if t > 0]
    losses = [t for t in trades if t < 0]
    pf = sum(wins) / abs(sum(losses)) if losses else 0
    equity, peak, max_dd = 0, 0, 0
    for t in trades:
        equity += t
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    print(f"{name}: trades={len(trades)} win%={100*len(wins)/len(trades) if trades else 0:.1f} totalR={sum(trades):+.2f} PF={pf:.2f} maxDD={max_dd:.2f}R")

variants = [("TP2_20", 2.0), ("TP2_25", 2.5), ("TP2_30", 3.0)]
all_results = {name: [] for name, _ in variants}
for symbol in SYMBOLS:
    candles = get_candles(symbol)
    for name, tp2_r in variants:
        trades = run_variant(symbol, candles, tp2_r)
        report(f"{symbol} {name}", trades)
        all_results[name].extend(trades)
print("\nCOMBINED")
for name, _ in variants:
    report(name, all_results[name])
print("BACKTEST DONE: no trade placed, news/spread no dey inside")
