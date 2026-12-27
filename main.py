import os
import json
import requests
from datetime import datetime, timedelta, timezone

MODE = os.getenv("MODE", "live")
TWELVE_API_KEY = os.getenv("TWELVE_API_KEY", "")
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

LIVE_SYMBOLS = ["EUR/JPY", "XAU/USD"]
BACKTEST_SYMBOLS = ["EUR/JPY", "XAU/USD", "GBP/JPY", "USD/JPY"]
BACKTEST_DAYS = 180
WARMUP_DAYS = 40

ADX_MIN = 22
EMA_FAST = 21
EMA_TREND = 50
MAX_DISTANCE_ATR = 1.0
SWING = 2
STATE_FILE = "state.json"

def send_telegram(message):
    print(message)
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return
    try:
        requests.post(f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
                      json={"chat_id": TELEGRAM_CHAT_ID, "text": message}, timeout=20)
    except Exception as e:
        print("Telegram error:", e)

def parse_time(s):
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)

def get_candles(symbol, days=30):
    # FIX: fetch by DATE, not bar count. Weekend gap no go spoil am.
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    collected = {}
    end_date = None
    while True:
        params = {"symbol": symbol, "interval": "15min", "outputsize": 5000,
                  "apikey": TWELVE_API_KEY, "format": "JSON", "timezone": "UTC"}
        if end_date:
            params["end_date"] = end_date
        data = requests.get("https://api.twelvedata.com/time_series", params=params, timeout=30).json()
        if "values" not in data or not data["values"]:
            print("API error", symbol, data)
            break
        values = data["values"]
        for c in values:
            collected[c["datetime"]] = c
        earliest = min(c["datetime"] for c in values)
        if parse_time(earliest) <= cutoff:
            break
        new_end = (parse_time(earliest) - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        if new_end == end_date:
            break
        end_date = new_end
    candles = [collected[k] for k in sorted(collected)]
    return [c for c in candles if parse_time(c["datetime"]) >= cutoff]

def ema(values, period):
    if len(values) < period:
        return values[-1]
    k = 2 / (period + 1)
    result = sum(values[:period]) / period
    for v in values[period:]:
        result = v * k + result * (1 - k)
    return result

def atr_value(candles, period=14):
    trs = []
    for i in range(1, len(candles)):
        high, low = float(candles[i]["high"]), float(candles[i]["low"])
        prev_close = float(candles[i-1]["close"])
        trs.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    return sum(trs[-period:]) / period if len(trs) >= period else (sum(trs)/len(trs) if trs else 0)

def adx(candles, period=14):
    if len(candles) < period * 2 + 1:
        return 0
    plus_dm, minus_dm, trs = [], [], []
    for i in range(1, len(candles)):
        high, low = float(candles[i]["high"]), float(candles[i]["low"])
        prev_high, prev_low = float(candles[i-1]["high"]), float(candles[i-1]["low"])
        prev_close = float(candles[i-1]["close"])
        up, down = high - prev_high, prev_low - low
        plus_dm.append(up if up > down and up > 0 else 0)
        minus_dm.append(down if down > up and down > 0 else 0)
        trs.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    def smooth(arr):
        s = sum(arr[:period]); out = [s]
        for v in arr[period:]:
            s = s - (s / period) + v; out.append(s)
        return out
    dxs = []
    for tr, p, m in zip(smooth(trs), smooth(plus_dm), smooth(minus_dm)):
        if not tr: continue
        plus_di, minus_di = 100*p/tr, 100*m/tr
        if plus_di + minus_di:
            dxs.append(100*abs(plus_di-minus_di)/(plus_di+minus_di))
    return sum(dxs[-period:]) / period if len(dxs) >= period else (sum(dxs)/len(dxs) if dxs else 0)

def resample(candles, minutes):
    buckets, order = {}, []
    for c in candles:
        dt = parse_time(c["datetime"])
        if minutes == 60:
            bucket_dt = dt.replace(minute=0, second=0)
        else:
            bucket_dt = dt.replace(hour=(dt.hour//4)*4, minute=0, second=0)
        key = bucket_dt.strftime("%Y-%m-%d %H:%M:%S")
        if key not in buckets:
            buckets[key] = {"datetime": key, "open": c["open"], "high": c["high"],
                            "low": c["low"], "close": c["close"]}
            order.append(key)
        else:
            b = buckets[key]
            b["high"] = str(max(float(b["high"]), float(c["high"])))
            b["low"] = str(min(float(b["low"]), float(c["low"])))
            b["close"] = c["close"]
    return [buckets[k] for k in order]

def closed_resampled(history, minutes, current_dt):
    if minutes == 60:
        current_bucket = current_dt.replace(minute=0, second=0)
    else:
        current_bucket = current_dt.replace(hour=(current_dt.hour//4)*4, minute=0, second=0)
    return [c for c in resample(history, minutes) if parse_time(c["datetime"]) < current_bucket]

def swing_points(candles, swing=2):
    highs, lows = [], []
    for i in range(swing, len(candles)-swing):
        high, low = float(candles[i]["high"]), float(candles[i]["low"])
        if all(high > float(candles[j]["high"]) for j in range(i-swing, i+swing+1) if j != i):
            highs.append((i, high))
        if all(low < float(candles[j]["low"]) for j in range(i-swing, i+swing+1) if j != i):
            lows.append((i, low))
    return highs, lows

def choch_direction(candles, atr, swing=2):
    highs, lows = swing_points(candles[-60:], swing)
    price, prev_close = float(candles[-1]["close"]), float(candles[-2]["close"])
    return (bool(highs and prev_close <= highs[-1][1] < price),
            bool(lows and prev_close >= lows[-1][1] > price))

def retest_confirmation(candles, atr):
    highs, lows = swing_points(candles[-80:-12], SWING)
    recent, price = candles[-12:], float(candles[-1]["close"])
    retest_up = retest_down = False
    if highs:
        level = highs[-1][1]
        retest_up = (any(float(c["close"]) > level for c in recent[:-1]) and
                     any(float(c["low"]) <= level + atr*0.25 for c in recent) and price > level)
    if lows:
        level = lows[-1][1]
        retest_down = (any(float(c["close"]) < level for c in recent[:-1]) and
                       any(float(c["high"]) >= level - atr*0.25 for c in recent) and price < level)
    return retest_up, retest_down

def simulate_trade(candles_all, start_index, direction, entry, sl, tp1, tp2):
    risk = abs(entry - sl)
    be_level = entry + risk if direction == "BUY" else entry - risk
    moved_be = partial_done = False
    current_sl = sl
    for j in range(start_index, min(start_index+96, len(candles_all))):
        high, low = float(candles_all[j]["high"]), float(candles_all[j]["low"])
        if direction == "BUY":
            if low <= current_sl:
                return 0.75 if partial_done else (0.0 if moved_be else -1.0)
            if high >= be_level:
                moved_be = True; current_sl = max(current_sl, entry)
            if high >= tp1:
                partial_done = True; current_sl = max(current_sl, entry)
            if high >= tp2: return 2.0
        else:
            if high >= current_sl:
                return 0.75 if partial_done else (0.0 if moved_be else -1.0)
            if low <= be_level:
                moved_be = True; current_sl = min(current_sl, entry)
            if low <= tp1:
                partial_done = True; current_sl = min(current_sl, entry)
            if low <= tp2: return 2.0
    return 0.75 if partial_done else 0.0

def analyse(candles_all, index=None):
    if index is None:
        index = len(candles_all) - 1
    candles = candles_all[index-199:index+1]
    # FIX: limit history, 2000 bars = 125 x 4H bars, enough for EMA50. No timeout.
    history = candles_all[max(0, index-2000):index+1]
    current_dt = parse_time(candles_all[index]["datetime"])
    candles_1h = closed_resampled(history, 60, current_dt)
    candles_4h = closed_resampled(history, 240, current_dt)
    if len(candles) < 200 or len(candles_1h) < 60 or len(candles_4h) < 60:
        return None
    price = float(candles[-1]["close"])
    prices = [float(c["close"]) for c in candles]
    prices_1h = [float(c["close"]) for c in candles_1h]
    prices_4h = [float(c["close"]) for c in candles_4h]
    ema21 = ema(prices, EMA_FAST)
    trend_up = prices_1h[-1] > ema(prices_1h, EMA_TREND) and prices_4h[-1] > ema(prices_4h, EMA_TREND)
    trend_down = prices_1h[-1] < ema(prices_1h, EMA_TREND) and prices_4h[-1] < ema(prices_4h, EMA_TREND)
    atr = atr_value(candles, 14)
    choch_up, choch_down = choch_direction(candles, atr, swing=SWING)
    retest_up, retest_down = retest_confirmation(candles, atr)
    return {"price": price, "ema21": ema21, "atr": atr, "adx": adx(candles),
            "trend_up": trend_up, "trend_down": trend_down,
            "structure_up": retest_up or choch_up, "structure_down": retest_down or choch_down,
            "distance": abs(price-ema21)/atr if atr else 99, "candles": candles}

def make_levels(direction, entry, atr, candles):
    if direction == "BUY":
        sl = min(entry - atr*1.2, min(float(c["low"]) for c in candles[-6:]) - atr*0.2)
        risk = entry - sl
        return sl, entry + risk*1.5, entry + risk*2.5
    sl = max(entry + atr*1.2, max(float(c["high"]) for c in candles[-6:]) + atr*0.2)
    risk = sl - entry
    return sl, entry - risk*1.5, entry - risk*2.5

def run_backtest():
    all_trades = []
    funnel_total = {"checked":0,"trend":0,"ema_side":0,"distance":0,"adx":0,"structure":0,"signal":0}
    backtest_start = datetime.now(timezone.utc) - timedelta(days=BACKTEST_DAYS)
    for symbol in BACKTEST_SYMBOLS:
        candles_all = get_candles(symbol, days=BACKTEST_DAYS + WARMUP_DAYS)
        print(symbol, "candles:", len(candles_all),
              candles_all[0]["datetime"] if candles_all else "-",
              "to", candles_all[-1]["datetime"] if candles_all else "-")
        results, trades_by_day, last_trade_index = [], {}, -100
        funnel = {"checked":0,"trend":0,"ema_side":0,"distance":0,"adx":0,"structure":0,"signal":0}
        start_index = next((i for i,c in enumerate(candles_all)
                            if parse_time(c["datetime"]) >= backtest_start), 250)
        for i in range(max(250, start_index), len(candles_all)-97):
            if i - last_trade_index < 2: continue
            day = candles_all[i]["datetime"][:10]
            if trades_by_day.get(day, 0) >= 2: continue
            dt = parse_time(candles_all[i]["datetime"]) + timedelta(hours=1)
            if dt.weekday() >= 5: continue
            if symbol == "XAU/USD" and not (9 <= dt.hour < 20): continue
            if symbol != "XAU/USD" and not (8 <= dt.hour < 20): continue
            a = analyse(candles_all, i)
            if not a: continue
            funnel["checked"] += 1
            if not (a["trend_up"] or a["trend_down"]): continue
            funnel["trend"] += 1
            if not ((a["trend_up"] and a["price"] > a["ema21"]) or
                    (a["trend_down"] and a["price"] < a["ema21"])): continue
            funnel["ema_side"] += 1
            if a["distance"] > MAX_DISTANCE_ATR: continue
            funnel["distance"] += 1
            if a["adx"] < ADX_MIN: continue
            funnel["adx"] += 1
            if not ((a["trend_up"] and a["structure_up"] and not a["structure_down"]) or
                    (a["trend_down"] and a["structure_down"] and not a["structure_up"])): continue
            funnel["structure"] += 1
            funnel["signal"] += 1
            direction = "BUY" if a["trend_up"] else "SELL"
            entry = float(candles_all[i+1]["open"])
            sl, tp1, tp2 = make_levels(direction, entry, a["atr"], a["candles"])
            r_result = simulate_trade(candles_all, i+1, direction, entry, sl, tp1, tp2)
            results.append(r_result)
            all_trades.append((candles_all[i]["datetime"], symbol, r_result))
            trades_by_day[day] = trades_by_day.get(day, 0) + 1
            last_trade_index = i
            print("BACKTEST", symbol, candles_all[i]["datetime"], direction,
                  "ADX:", round(a["adx"],1), "R:", r_result)
        for key in funnel_total: funnel_total[key] += funnel[key]
        wins = sum(1 for r in results if r > 0)
        losses = sum(1 for r in results if r < 0)
        print(f"BACKTEST RESULT {symbol}: trades={len(results)} wins={wins} losses={losses} total_R={sum(results):.2f}")
        print(f"FUNNEL {symbol}: {funnel}")
    all_trades.sort(key=lambda x: x[0])
    all_results = [r for _,_,r in all_trades]
    wins = sum(1 for r in all_results if r > 0)
    losses = sum(1 for r in all_results if r < 0)
    win_rate = wins/len(all_results)*100 if all_results else 0
    equity = peak = max_dd = 0
    for r in all_results:
        equity += r; peak = max(peak, equity); max_dd = max(max_dd, peak-equity)
    send_telegram(
        f"🧪 BACKTEST RESEARCH 4PAIRS 180DAYS FIXED\n\n"
        f"Trades: {len(all_results)}\nWins: {wins}\nLosses: {losses}\n"
        f"Win rate: {win_rate:.1f}%\nTotal: {sum(all_results):+.2f}R\nMax drawdown: {max_dd:.2f}R\n\n"
        f"Funnel checked: {funnel_total['checked']}\nTrend pass: {funnel_total['trend']}\n"
        f"EMA side pass: {funnel_total['ema_side']}\nDistance pass: {funnel_total['distance']}\n"
        f"ADX pass: {funnel_total['adx']}\nStructure pass: {funnel_total['structure']}\nSignal: {funnel_total['signal']}"
    )

def load_state():
    try:
        with open(STATE_FILE) as f: return json.load(f)
    except Exception:
        return {}

def save_state(state):
    with open(STATE_FILE, "w") as f: json.dump(state, f)

def run_live():
    state = load_state()
    now_wat = datetime.now(timezone.utc) + timedelta(hours=1)
    for symbol in LIVE_SYMBOLS:
        if now_wat.weekday() >= 5:
            print(symbol, "NO TRADE weekend"); continue
        if symbol == "XAU/USD" and not (9 <= now_wat.hour < 20):
            print(symbol, "NO TRADE session"); continue
        if symbol != "XAU/USD" and not (8 <= now_wat.hour < 20):
            print(symbol, "NO TRADE session"); continue
        candles_all = get_candles(symbol, days=30)
        if len(candles_all) < 300:
            print(symbol, "NO TRADE not enough data"); continue
        a = analyse(candles_all)
        if not a:
            print(symbol, "NO TRADE analyse failed"); continue
        reason = None
        if not (a["trend_up"] or a["trend_down"]): reason = "trend no align"
        elif not ((a["trend_up"] and a["price"] > a["ema21"]) or
                  (a["trend_down"] and a["price"] < a["ema21"])): reason = "EMA21 side"
        elif a["distance"] > MAX_DISTANCE_ATR: reason = f"distance {a['distance']:.2f} ATR"
        elif a["adx"] < ADX_MIN: reason = f"ADX {a['adx']:.1f}"
        elif not ((a["trend_up"] and a["structure_up"] and not a["structure_down"]) or
                  (a["trend_down"] and a["structure_down"] and not a["structure_up"])):
            reason = "no structure trigger"
        if reason:
            print(symbol, "NO TRADE", reason); continue
        candle_time = candles_all[-1]["datetime"]
        if state.get(symbol) == candle_time:
            print(symbol, "NO TRADE duplicate"); continue
        direction = "BUY" if a["trend_up"] else "SELL"
        entry = a["price"]
        sl, tp1, tp2 = make_levels(direction, entry, a["atr"], a["candles"])
        decimals = 2 if symbol == "XAU/USD" else 3
        send_telegram(f"🚨 {direction} {symbol}\n\nEntry: {entry:.{decimals}f}\nSL: {sl:.{decimals}f}\n"
                      f"TP1 1.5R: {tp1:.{decimals}f}\nTP2 2.5R: {tp2:.{decimals}f}\n\n"
                      f"ADX: {a['adx']:.1f}\nDistance: {a['distance']:.2f} ATR\n"
                      f"Plan: partial TP for TP1, breakeven after 1R, runner chase TP2")
        state[symbol] = candle_time
        save_state(state)

if __name__ == "__main__":
    run_backtest() if MODE == "backtest" else run_live()
