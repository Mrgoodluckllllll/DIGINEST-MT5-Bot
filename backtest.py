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

def load_news():
    try:
        req = urllib.request.Request("https://nfs.faireconomy.media/ff_calendar_thisweek.json", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            events = json.loads(r.read().decode())
        return [parse_time(e["date"]) for e in events if e.get("impact") == "High" and e.get("country") == "USD"]
    except Exception:
        return []

def m5_confirm(m5, times, dt, direction):
    if not times or dt < times[0]:
        return True
    idx = bisect.bisect_left(times, dt) - 1
    if idx < 3:
        return False
    last = m5[idx]
    if direction == "BUY":
        return last["close"] > last["open"] and last["close"] > max(x["high"] for x in m5[idx-3:idx])
    return last["close"] < last["open"] and last["close"] < min(x["low"] for x in m5[idx-3:idx])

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

def find_setup(c):
    a = atr(c); highs, lows = swings(c); price = c[-1]["close"]
    midpoint = (max(x["high"] for x in c[-96:]) + min(x["low"] for x in c[-96:])) / 2
    for direction in ("BUY", "SELL"):
        buy = direction == "BUY"
        for s in range(max(5, len(c)-18), len(c)-2):
            prior = [x for x in (lows if buy else highs) if x[0] < s-1]
            opp = [x for x in (highs if buy else lows) if x[0] < s]
            if not prior or not opp:
                continue
            level, choch = prior[-1][1], opp[-1][1]
            swept = c[s]["low"] < level and c[s]["close"] > level if buy else c[s]["high"] > level and c[s]["close"] < level
            if not swept:
                continue
            sweep_depth = level-c[s]["low"] if buy else c[s]["high"]-level
            if sweep_depth < a*0.1:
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
            if abs(est_entry-est_sl) > a*2.5:
                continue
            if zone_low-a*0.3 <= price <= zone_high+a*0.3 and (price > extreme if buy else price < extreme):
                zone_mid = (zone_low+zone_high)/2
                return {"direction": direction, "atr": a, "extreme": extreme, "zone": (zone_low, zone_high), "pd_ok": zone_mid < midpoint if buy else zone_mid > midpoint}
    return None

headers, account_id = session()
candles = get_candles(headers, account_id, "M15", HOURS)
m5 = get_candles(headers, account_id, "M5", min(HOURS, 4320))
m5_times = [c["datetime"] for c in m5]
news = load_news()

def simulate(pd=False, tp1_r=1.5, tp2_r=3, m15_confirm=False, midpoint_entry=False, tight_sl=False):
    trades, i = [], 200
    while i < len(candles)-1:
        lagos = candles[i]["datetime"] + timedelta(hours=1)
        mins = lagos.hour*60+lagos.minute
        if lagos.weekday() >= 5 or not ((9*60 <= mins < 12*60) or (14*60 <= mins < 17*60+30)):
            i += 1; continue
        setup = find_setup(candles[i-199:i+1])
        if not setup or (pd and not setup["pd_ok"]):
            i += 1; continue
        if any(abs((candles[i]["datetime"]-n).total_seconds()) <= 1800 for n in news):
            i += 1; continue
        if not m5_confirm(m5, m5_times, candles[i]["datetime"], setup["direction"]):
            i += 1; continue
        buy = setup["direction"] == "BUY"
        zone_low, zone_high = setup["zone"]
        zone_mid = (zone_low+zone_high)/2
        if m15_confirm:
            confirmed = candles[i]["close"] > zone_high and candles[i]["close"] > candles[i]["open"] if buy else candles[i]["close"] < zone_low and candles[i]["close"] < candles[i]["open"]
            if not confirmed:
                i += 1; continue
        if midpoint_entry:
            if not (candles[i]["low"] <= zone_mid <= candles[i]["high"]):
                i += 1; continue
            entry = zone_mid
        else:
            entry = candles[i]["close"]
        sl = zone_low-setup["atr"]*0.2 if tight_sl and buy else zone_high+setup["atr"]*0.2 if tight_sl else setup["extreme"]-setup["atr"]*0.2 if buy else setup["extreme"]+setup["atr"]*0.2
        risk = entry-sl if buy else sl-entry
        if risk <= 0 or risk > setup["atr"]*2.5:
            i += 1; continue
        tp1 = entry+risk*tp1_r if buy else entry-risk*tp1_r
        tp2 = entry+risk*tp2_r if buy else entry-risk*tp2_r
        result, exit_i, hit_tp1, r = "OPEN", i, False, 0
        for j in range(i+1, min(len(candles), i+96)):
            h, l = candles[j]["high"], candles[j]["low"]
            if (l <= sl if buy else h >= sl):
                result, exit_i = ("TP1_THEN_SL" if hit_tp1 else "SL"), j
                r = (tp1_r-1)/2 if hit_tp1 else -1
                break
            if (h >= tp2 if buy else l <= tp2):
                result, exit_i, r = "TP2", j, (tp1_r+tp2_r)/2
                break
            if (h >= tp1 if buy else l <= tp1):
                hit_tp1 = True
        trades.append({"time": candles[i]["datetime"], "direction": setup["direction"], "result": result, "r": r})
        i = exit_i+2
    return trades

def summary(name, trades):
    wins = sum(1 for t in trades if t["r"] > 0)
    losses = sum(1 for t in trades if t["r"] < 0)
    total = sum(t["r"] for t in trades)
    rate = wins/len(trades)*100 if trades else 0
    return f"{name}: {len(trades)} trades, {wins}W/{losses}L, {rate:.1f}%, {total:+.2f}R"

lines = [
    summary("A Sweep quality", simulate()),
    summary("B Sweep + PD", simulate(pd=True)),
    summary("C B + 1/2R", simulate(pd=True, tp1_r=1, tp2_r=2)),
    summary("D M15 confirm", simulate(m15_confirm=True)),
    summary("E Midpoint entry", simulate(midpoint_entry=True)),
    summary("F Tight SL zone", simulate(tight_sl=True)),
    summary("G B + Tight SL", simulate(pd=True, tight_sl=True)),
    summary("H B + Midpoint + Tight", simulate(pd=True, midpoint_entry=True, tight_sl=True)),
    summary("I Midpoint + PD", simulate(pd=True, midpoint_entry=True)),
    summary("J Midpoint + 1/2R", simulate(midpoint_entry=True, tp1_r=1, tp2_r=2)),
]
msg = f"🔍 DIAGNOSTIC V4 ENTRY\nPeriod: {candles[0]['datetime'].date()} to {candles[-1]['datetime'].date()}\nM5 from: {m5[0]['datetime'].date()}\n\n" + "\n".join(lines)
print(msg)
send_telegram(msg)
   
