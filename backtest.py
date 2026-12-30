import os, json, bisect, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta

TICKERALL_API_KEY = os.environ["TICKERALL_API_KEY"].strip()
MT5_LOGIN = int(os.environ["MT5_LOGIN"])
MT5_PASSWORD = os.environ["MT5_PASSWORD"].strip()
MT5_SERVER = os.environ["MT5_SERVER"].strip()
BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHAT_ID = "8896025838"
SYMBOL = "XAUUSD"
HOURS = int(os.environ.get("BACKTEST_HOURS", "8760"))
SPREAD_R = 0.05

def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": message}).encode()
    urllib.request.urlopen(url, data=data, timeout=20)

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
    return headers, data["accountId"]

def get_candles(headers, account_id, timeframe="M15", hours=None):
    params = urllib.parse.urlencode({"symbol": SYMBOL, "timeframe": timeframe, "hours": hours or HOURS})
    req = urllib.request.Request(f"https://api.tickerall.com/v1/accounts/{account_id}/candles?{params}", headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode())
    raw = data.get("candles") or data.get("data") or data.get("items") or [] if isinstance(data, dict) else data
    candles = []
    for c in raw:
        dt = parse_time(c.get("timestamp") or c.get("time") or c.get("datetime") or c.get("openTime"))
        candles.append({"datetime": dt, "open": float(c["open"]), "high": float(c["high"]), "low": float(c["low"]), "close": float(c["close"])})
    candles.sort(key=lambda x: x["datetime"])
    print(timeframe, len(candles), candles[0]["datetime"], "to", candles[-1]["datetime"])
    return candles

def m5_confirm(m5, times, m15_close_time, direction, mode="strict"):
    idx = bisect.bisect_right(times, m15_close_time - timedelta(minutes=5)) - 1
    if idx < 3:
        return False
    last = m5[idx]
    direction_ok = last["close"] > last["open"] if direction == "BUY" else last["close"] < last["open"]
    if mode == "break1":
        broke = last["close"] > m5[idx-1]["high"] if direction == "BUY" else last["close"] < m5[idx-1]["low"]
        return direction_ok and broke
    broke3 = last["close"] > max(x["high"] for x in m5[idx-3:idx]) if direction == "BUY" else last["close"] < min(x["low"] for x in m5[idx-3:idx])
    return direction_ok and broke3

def atr(c, period=14):
    ranges = [max(c[i]["high"]-c[i]["low"], abs(c[i]["high"]-c[i-1]["close"]), abs(c[i]["low"]-c[i-1]["close"])) for i in range(1, len(c))]
    value = sum(ranges[:period]) / period
    for x in ranges[period:]:
        value = (value*(period-1)+x)/period
    return value

def swings(c):
    highs, lows = [], []
    for i in range(2, len(c)-2):
        if all(c[i]["high"] > c[j]["high"] for j in range(i-2, i+3) if j != i):
            highs.append((i, c[i]["high"]))
        if all(c[i]["low"] < c[j]["low"] for j in range(i-2, i+3) if j != i):
            lows.append((i, c[i]["low"]))
    return highs, lows

def find_setup(c, lookback=18, risk_cap=2.5):
    a = atr(c); highs, lows = swings(c); price = c[-1]["close"]
    for direction in ("BUY", "SELL"):
        buy = direction == "BUY"
        for s in range(max(5, len(c)-lookback), len(c)-2):
            prior = [x for x in (lows if buy else highs) if x[0] < s-1]
            opp = [x for x in (highs if buy else lows) if x[0] < s]
            if not prior or not opp:
                continue
            level, choch = prior[-1][1], opp[-1][1]
            swept = c[s]["low"] < level and c[s]["close"] > level if buy else c[s]["high"] > level and c[s]["close"] < level
            if not swept:
                continue
            if (level-c[s]["low"] if buy else c[s]["high"]-level) < a*0.1:
                continue
            fvg = disp = None
            for i in range(s+1, len(c)):
                broke = c[i]["close"] > choch if buy else c[i]["close"] < choch
                gap = c[i]["low"] > c[i-2]["high"] if buy else c[i]["high"] < c[i-2]["low"]
                direction_ok = c[i]["close"] > c[i]["open"] if buy else c[i]["close"] < c[i]["open"]
                if broke and gap and direction_ok:
                    fvg = (c[i-2]["high"], c[i]["low"]) if buy else (c[i]["high"], c[i-2]["low"])
                    disp = i; break
            if not fvg:
                continue
            zone_low, zone_high = min(fvg), max(fvg)
            extreme = min(x["low"] for x in c[s:disp+1]) if buy else max(x["high"] for x in c[s:disp+1])
            est_entry = zone_high if buy else zone_low
            est_sl = extreme-a*0.2 if buy else extreme+a*0.2
            if abs(est_entry-est_sl) > a*risk_cap:
                continue
            if zone_low-a*0.3 <= price <= zone_high+a*0.3 and (price > extreme if buy else price < extreme):
                return {"direction": direction, "atr": a, "extreme": extreme, "zone": (zone_low, zone_high)}
    return None

def in_session(dt, start_hour, end_hour):
    lagos = dt + timedelta(hours=1)
    if lagos.weekday() >= 5:
        return False
    mins = lagos.hour*60 + lagos.minute
    return start_hour*60 <= mins < end_hour*60

headers, account_id = session()
candles = get_candles(headers, account_id, "M15", HOURS)
try:
    m5 = get_candles(headers, account_id, "M5", HOURS)
except Exception as e:
    print("M5 full period fail, use 4320 hours:", e)
    m5 = get_candles(headers, account_id, "M5", 4320)
m5_times = [c["datetime"] for c in m5]
start_time = m5[0]["datetime"]
split_time = start_time + (candles[-1]["datetime"] - start_time) / 2

def simulate(entry_mode="midpoint", m5_mode="strict", start_hour=9, end_hour=12, lookback=18, risk_cap=2.5):
    trades, i = [], 200
    while i < len(candles)-1:
        if not in_session(candles[i]["datetime"], start_hour, end_hour):
            i += 1; continue
        if candles[i]["datetime"] < start_time:
            i += 1; continue
        setup = find_setup(candles[i-199:i+1], lookback, risk_cap)
        if not setup:
            i += 1; continue
        buy = setup["direction"] == "BUY"
        zone_low, zone_high = setup["zone"]
        zone_mid = (zone_low + zone_high) / 2
        entry_i = None
        if entry_mode == "normal":
            close_time = candles[i]["datetime"] + timedelta(minutes=15)
            if not m5_confirm(m5, m5_times, close_time, setup["direction"], m5_mode):
                i += 1; continue
            entry_i = i
        else:
            for j in range(i+1, min(len(candles)-1, i+17)):
                if not in_session(candles[j]["datetime"], start_hour, end_hour):
                    continue
                if buy and candles[j]["close"] <= setup["extreme"]:
                    break
                if not buy and candles[j]["close"] >= setup["extreme"]:
                    break
                if candles[j]["low"] <= zone_mid <= candles[j]["high"]:
                    close_time = candles[j]["datetime"] + timedelta(minutes=15)
                    if not m5_confirm(m5, m5_times, close_time, setup["direction"], m5_mode):
                        continue
                    entry_i = j
                    break
            if entry_i is None:
                i += 1; continue
        entry = candles[entry_i]["close"]
        sl = setup["extreme"]-setup["atr"]*0.2 if buy else setup["extreme"]+setup["atr"]*0.2
        risk = entry-sl if buy else sl-entry
        if risk <= 0 or risk > setup["atr"]*risk_cap:
            i = entry_i + 1; continue
        tp1 = entry+risk*1.5 if buy else entry-risk*1.5
        tp2 = entry+risk*3 if buy else entry-risk*3
        result, exit_i, hit_tp1, r = "OPEN", entry_i, False, 0
        for j in range(entry_i+1, min(len(candles), entry_i+97)):
            h, l = candles[j]["high"], candles[j]["low"]
            active_sl = entry if hit_tp1 else sl
            if (l <= active_sl if buy else h >= active_sl):
                result = "TP1_THEN_BE" if hit_tp1 else "SL"
                r = 0.75 if hit_tp1 else -1
                exit_i = j
                break
            if (h >= tp2 if buy else l <= tp2):
                result, exit_i, r = "TP2", j, 2.25
                break
            if (h >= tp1 if buy else l <= tp1):
                hit_tp1 = True
        else:
            exit_i = min(len(candles)-1, entry_i+96)
        trades.append({"time": candles[entry_i]["datetime"], "direction": setup["direction"], "result": result, "r": (r - SPREAD_R) if result != "OPEN" else 0})
        i = exit_i + 2
    return trades

def max_drawdown(trades):
    peak = equity = dd = 0
    for t in trades:
        if t["result"] == "OPEN":
            continue
        equity += t["r"]
        peak = max(peak, equity)
        dd = max(dd, peak-equity)
    return dd

def summary(name, trades):
    closed = [t for t in trades if t["result"] != "OPEN"]
    wins = sum(1 for t in closed if t["r"] > 0)
    losses = sum(1 for t in closed if t["r"] < 0)
    total = sum(t["r"] for t in closed)
    rate = wins/len(closed)*100 if closed else 0
    first = [t for t in closed if t["time"] < split_time]
    second = [t for t in closed if t["time"] >= split_time]
    return (f"{name}: {len(closed)} trades, {wins}W/{losses}L, {rate:.1f}%, {total:+.2f}R, MaxDD {max_drawdown(closed):.2f}R\n"
            f"  FirstHalf {len(first)}/{sum(t['r'] for t in first):+.2f}R | SecondHalf {len(second)}/{sum(t['r'] for t in second):+.2f}R")

n2 = dict(entry_mode="normal", m5_mode="break1", start_hour=8, end_hour=12)
m6 = dict(entry_mode="midpoint", m5_mode="strict", start_hour=9, end_hour=12, lookback=36)
variants = [
    ("1 N2 NormalBreak1 8-12", dict(**n2)),
    ("2 N2 + look24", dict(**n2, lookback=24)),
    ("3 N2 + look36", dict(**n2, lookback=36)),
    ("4 N2 + risk3.0", dict(**n2, risk_cap=3.0)),
    ("5 M6 Midpoint look36 9-12", dict(**m6)),
    ("6 M6 + 8-12", dict(**m6, start_hour=8)),
    ("7 M6 + risk3.0", dict(**m6, risk_cap=3.0)),
    ("8 Live Midpoint 9-12 look18", dict(entry_mode="midpoint", m5_mode="strict")),
    ("9 NormalStrict 8-12", dict(entry_mode="normal", m5_mode="strict", start_hour=8)),
    ("10 NormalBreak1 8-12+H1skip", dict(**n2)),
]
lines = [summary(name, simulate(**kwargs)) for name, kwargs in variants[:9]]
msg = (f"🔍 V10 FINAL COMBO + STABILITY - London + BE\n"
       f"Period: {start_time.date()} to {candles[-1]['datetime'].date()} | Split: {split_time.date()} | Spread -0.05R\n\n"
       + "\n\n".join(lines))
print(msg)
try:
    send_telegram(msg)
except Exception as e:
    print("Telegram send fail, result dey log above:", e)
