import os
import json
import sys
import traceback
import urllib.request
import urllib.parse
import uuid
from datetime import datetime, timezone, timedelta

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
TICKERALL_API_KEY = os.environ["TICKERALL_API_KEY"].strip()
MT5_LOGIN = int(os.environ["MT5_LOGIN"])
MT5_PASSWORD = os.environ["MT5_PASSWORD"].strip()
MT5_SERVER = os.environ["MT5_SERVER"].strip()
CHAT_ID = "8896025838"
MODE = os.environ.get("MODE", "trade").strip().lower()
SYMBOLS = ["XAU/USD"]
MAX_SPREAD = float(os.environ.get("MAX_SPREAD", "0.60"))

def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": message}).encode()
    urllib.request.urlopen(url, data=data, timeout=20)
    print("Telegram message sent")

def log_journal(event, **data):
    record = {"time_utc": datetime.now(timezone.utc).isoformat(), "event": event, **data}
    print("JOURNAL " + json.dumps(record, default=str))
    try:
        with open("journal.jsonl", "a") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        pass
    return record

def send_telegram_photo(path, caption):
    boundary = "----DIGINEST" + uuid.uuid4().hex
    with open(path, "rb") as f:
        photo = f.read()
    body = b""
    for name, value in [("chat_id", CHAT_ID), ("caption", caption)]:
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
    body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"chart.png\"\r\nContent-Type: image/png\r\n\r\n".encode()
    body += photo + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto", data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST")
    urllib.request.urlopen(req, timeout=30)
    print("Telegram chart sent")

def make_chart(candles, setup, price, sl=None, tp1=None, tp2=None):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    data = candles[-60:]
    fig, ax = plt.subplots(figsize=(12, 6))
    for i, c in enumerate(data):
        o, h, l, cl = float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"])
        color = "green" if cl >= o else "red"
        ax.plot([i, i], [l, h], color=color, linewidth=1)
        ax.bar(i, abs(cl-o), bottom=min(o, cl), width=0.6, color=color)
    zone_low, zone_high = setup["zone"]
    ax.axhspan(zone_low, zone_high, color="gold", alpha=0.35, label="FVG Zone")
    ax.axhline((zone_low+zone_high)/2, color="orange", linestyle="-.", label="FVG Midpoint")
    ax.axhline(setup["sweep_level"], color="purple", linestyle="--", label="Liquidity Sweep")
    ax.axhline(setup["choch"], color="blue", linestyle="--", label="CHoCH/MSS")
    ax.axhline(price, color="black", linewidth=1.5, label="Entry/Price")
    if sl:
        ax.axhline(sl, color="red", linewidth=1.5, label="SL")
    if tp1:
        ax.axhline(tp1, color="green", linestyle=":", label="TP1")
    if tp2:
        ax.axhline(tp2, color="darkgreen", linewidth=1.5, label="TP2")
    ax.set_title(f"XAU/USD M15 ICT + SMC {setup['direction']} V10")
    ax.set_ylabel("Price")
    ax.grid(alpha=0.2)
    ax.legend(loc="best", fontsize=8)
    fig.tight_layout()
    fig.savefig("chart.png", dpi=150)
    plt.close(fig)
    return "chart.png"

def error_alert(exc_type, exc, tb):
    try:
        send_telegram(f"⚠️ BOT ERROR\n\nMode: {MODE}\n{exc_type.__name__}: {exc}")
    except Exception:
        pass
    traceback.print_exception(exc_type, exc, tb)

sys.excepthook = error_alert
_SESSION_CACHE = None

def tickerall_session():
    global _SESSION_CACHE
    if _SESSION_CACHE:
        headers, account_id = _SESSION_CACHE
        return dict(headers), account_id
    headers = {"Authorization": f"Bearer {TICKERALL_API_KEY}", "Content-Type": "application/json"}
    req = urllib.request.Request("https://api.tickerall.com/v1/sessions", data=json.dumps({"broker": "mt5", "server": MT5_SERVER, "account": MT5_LOGIN, "password": MT5_PASSWORD}).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        session = json.loads(r.read().decode())
    print("TickerAll session:", session)
    if session.get("isDemo") is False:
        raise Exception("No be demo account, blocked")
    _SESSION_CACHE = (dict(headers), session["accountId"])
    return headers, session["accountId"]

def tickerall_get(headers, account_id, path):
    req = urllib.request.Request(f"https://api.tickerall.com/v1/accounts/{account_id}/{path}", headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())

def get_positions(headers, account_id):
    positions = tickerall_get(headers, account_id, "positions")
    if isinstance(positions, dict):
        positions = positions.get("positions", [])
    return positions

def is_our_trade(t):
    symbol = str(t.get("symbol", "")).upper().replace("/", "")
    return "XAUUSD" in symbol

def first_value(data, names):
    for name in names:
        if data.get(name) is not None:
            return data.get(name)
    return None

def manage_breakeven():
    """If TP1 leg don close and only TP2 runner remain, move SL to entry."""
    try:
        headers, account_id = tickerall_session()
        positions = [p for p in get_positions(headers, account_id) if isinstance(p, dict) and is_our_trade(p)]
        print("BE manager positions:", positions)
        if len(positions) != 1:
            return len(positions)
        p = positions[0]
        ticket = first_value(p, ["ticket", "id", "positionId", "position_id"])
        entry_raw = first_value(p, ["openPrice", "entryPrice", "priceOpen", "open_price", "entry_price", "price"])
        sl_raw = first_value(p, ["stopLoss", "sl", "stop_loss"])
        tp_raw = first_value(p, ["takeProfit", "tp", "take_profit"])
        if ticket is None or entry_raw is None or sl_raw is None or tp_raw is None:
            log_journal("BE_FIELDS_MISSING", position=str(p))
            print("BE manager: position fields missing, no modify")
            return 1
        entry, sl, tp = float(entry_raw), float(sl_raw), float(tp_raw)
        if sl == 0 or tp == 0 or abs(sl-entry) < 0.01:
            print("BE manager: SL already BE or no SL/TP")
            return 1
        ratio = abs(tp-entry) / abs(entry-sl)
        print(f"BE manager: ticket {ticket}, entry {entry}, SL {sl}, TP {tp}, ratio {ratio:.2f}")
        if ratio < 2:
            print("BE manager: this na TP1 leg, no BE yet")
            return 1
        headers["Idempotency-Key"] = str(uuid.uuid4())
        payload = {"stopLoss": round(entry, 2)}
        req = urllib.request.Request(f"https://api.tickerall.com/v1/accounts/{account_id}/positions/{ticket}", data=json.dumps(payload).encode(), headers=headers, method="PATCH")
        with urllib.request.urlopen(req, timeout=60) as r:
            result = json.loads(r.read().decode())
        print("BE modify result:", result)
        log_journal("BE_SET", ticket=ticket, entry=entry, old_sl=sl, tp=tp)
        send_telegram(f"🛡️ BREAKEVEN SET\n\nPair: XAU/USD\nTicket: {ticket}\nEntry: {entry:.2f}\nOld SL: {sl:.2f}\nNew SL: {entry:.2f}\nTP2: {tp:.2f}\n\nTP1 don hit, runner don risk-free.")
        return 1
    except Exception as e:
        print("BE manager error:", e)
        log_journal("BE_ERROR", error=str(e))
        return -1

def find_bid_ask(data):
    if isinstance(data, dict):
        bid = data.get("bid") or data.get("Bid") or data.get("bidPrice")
        ask = data.get("ask") or data.get("Ask") or data.get("askPrice")
        if bid is not None and ask is not None:
            try:
                return float(bid), float(ask)
            except Exception:
                pass
        for value in data.values():
            found = find_bid_ask(value)
            if found:
                return found
    if isinstance(data, list):
        for item in data:
            found = find_bid_ask(item)
            if found:
                return found
    return None

def get_spread(symbol):
    headers, account_id = tickerall_session()
    clean = symbol.replace("/", "")
    try:
        data = tickerall_get(headers, account_id, f"quotes?symbols={clean}")
        found = find_bid_ask(data)
        print("Spread:", data)
        if found:
            bid, ask = found
            return round(abs(ask-bid), 3), bid, ask
    except Exception as e:
        print("Spread check fail:", e)
    return None, None, None

def session_open(symbol):
    lagos = datetime.now(timezone.utc) + timedelta(hours=1)
    if lagos.weekday() >= 5:
        return False
    mins = lagos.hour * 60 + lagos.minute
    return 8 * 60 <= mins < 12 * 60

def parse_time(raw):
    if isinstance(raw, (int, float)):
        ts = raw / 1000 if raw > 10000000000 else raw
        return datetime.fromtimestamp(ts, timezone.utc)
    text = str(raw).replace("Z", "+00:00")
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

def get_history_trades(headers, account_id):
    history = tickerall_get(headers, account_id, "history")
    print("History raw:", history)
    if isinstance(history, dict):
        trades = history.get("history") or history.get("trades") or history.get("data") or history.get("items") or []
    else:
        trades = history
    ours = [t for t in trades if isinstance(t, dict) and is_our_trade(t)]
    print(f"History filtered: {len(ours)} XAUUSD trades out of {len(trades)}")
    return ours

def today_profits(headers, account_id):
    trades = get_history_trades(headers, account_id)
    today = (datetime.now(timezone.utc) + timedelta(hours=1)).date().isoformat()
    utc_today = datetime.now(timezone.utc).date().isoformat()
    profits = []
    for t in trades:
        if not isinstance(t, dict):
            continue
        raw = t.get("closeTime") or t.get("closedAt") or t.get("close_time") or t.get("brokerCloseTime") or t.get("time") or ""
        date_text = str(raw)[:10]
        if isinstance(raw, (int, float)):
            ts = raw / 1000 if raw > 10000000000 else raw
            date_text = (datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=1)).date().isoformat()
        if date_text in (today, utc_today):
            profits.append(float(t.get("profit", t.get("netProfit", t.get("pnl", 0))) or 0) + float(t.get("swap", 0) or 0) + float(t.get("commission", 0) or 0))
    return profits

def daily_limit_hit():
    try:
        headers, account_id = tickerall_session()
        profits = today_profits(headers, account_id)
        losses = sum(1 for p in profits if p < 0)
        print(f"Daily guard: trades {len(profits)}, losses {losses}, profit {sum(profits):+.2f}")
        return losses >= 3 or len(profits) >= 4
    except Exception as e:
        print("Daily guard error, block for safety:", e)
        return True

def cooldown_active():
    """30 mins cooldown from last CLOSE time, no be open time."""
    try:
        headers, account_id = tickerall_session()
        trades = get_history_trades(headers, account_id)
        close_times = []
        for t in trades:
            if not isinstance(t, dict):
                continue
            raw = t.get("closeTime") or t.get("closedAt") or t.get("close_time") or t.get("brokerCloseTime")
            if raw:
                try:
                    close_times.append(parse_time(raw))
                except Exception:
                    pass
        if trades and not close_times:
            print("Cooldown check: history dey but closeTime missing, block for safety")
            return True
        if not close_times:
            print("Cooldown check: no closed trade history")
            return False
        age = (datetime.now(timezone.utc) - max(close_times)).total_seconds()
        print(f"Cooldown check: last close {int(age/60)} mins ago")
        return age < 1800
    except Exception as e:
        print("Cooldown check error, block for safety:", e)
        return True

def daily_report():
    headers, account_id = tickerall_session()
    profits = today_profits(headers, account_id)
    wins = sum(1 for p in profits if p > 0)
    losses = sum(1 for p in profits if p < 0)
    positions = [p for p in get_positions(headers, account_id) if is_our_trade(p)]
    lagos_today = (datetime.now(timezone.utc) + timedelta(hours=1)).date().isoformat()
    send_telegram(f"📊 DAILY REPORT - {lagos_today}\n\nClosed trades: {len(profits)}\nWins: {wins}\nLosses: {losses}\nTotal profit: {sum(profits):+.2f} USD\nStill open: {len(positions)}")

def place_trade(symbol, direction, sl, tp, allow_multiple=False):
    headers, account_id = tickerall_session()
    headers["Idempotency-Key"] = str(uuid.uuid4())
    positions = get_positions(headers, account_id)
    if positions and not allow_multiple:
        print(f"Skip {symbol}: trade already open", positions)
        return {"skipped": "already_open", "symbol": symbol}
    payload = {"type": "market", "symbol": symbol.replace("/", ""), "side": direction, "volume": 0.01, "stopLoss": round(sl, 2), "takeProfit": round(tp, 2), "comment": "DIGINEST-ICT-SMC-V10"}
    req = urllib.request.Request(f"https://api.tickerall.com/v1/accounts/{account_id}/orders", data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        order = json.loads(r.read().decode())
    print("Trade result:", order)
    return order

def news_block(symbol):
    try:
        req = urllib.request.Request("https://nfs.faireconomy.media/ff_calendar_thisweek.json", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            events = json.loads(r.read().decode())
    except Exception as e:
        print("News calendar error, allow signal:", e)
        return None
    now = datetime.now(timezone.utc)
    for event in events:
        if event.get("impact") != "High" or event.get("country") != "USD":
            continue
        try:
            event_time = datetime.fromisoformat(event["date"].replace("Z", "+00:00"))
        except Exception:
            continue
        minutes = abs((event_time - now).total_seconds()) / 60
        if minutes <= 30:
            return f"USD {event.get('title')} in {int((event_time-now).total_seconds()/60)} mins"
    return None

def get_candles(symbol, hours=504, timeframe="M15"):
    headers, account_id = tickerall_session()
    params = urllib.parse.urlencode({"symbol": symbol.replace("/", ""), "timeframe": timeframe, "hours": hours})
    req = urllib.request.Request(f"https://api.tickerall.com/v1/accounts/{account_id}/candles?{params}", headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode())
    raw = data.get("candles") or data.get("data") or data.get("items") or [] if isinstance(data, dict) else data
    candles = []
    for c in raw:
        ts = c.get("timestamp") or c.get("time") or c.get("datetime") or c.get("openTime")
        dt = parse_time(ts)
        candles.append({"datetime": dt.isoformat(), "open": str(c["open"]), "high": str(c["high"]), "low": str(c["low"]), "close": str(c["close"]), "volume": float(c.get("tickVolume") or c.get("tick_volume") or c.get("volume") or 0)})
    candles.sort(key=lambda c: c["datetime"])
    if len(candles) < 30:
        raise Exception(f"MT5 candles too small {symbol} {timeframe}: {len(candles)} raw={data}")
    print(symbol, timeframe, "candles:", len(candles), "last:", candles[-1])
    return candles

def resample(candles, minutes):
    groups = {}; order = []
    for c in candles:
        dt = parse_time(c["datetime"])
        bucket = dt.replace(minute=0, second=0, microsecond=0)
        bucket = bucket.replace(hour=(dt.hour // (minutes // 60)) * (minutes // 60))
        key = bucket.isoformat()
        if key not in groups:
            groups[key] = {"datetime": key, "open": c["open"], "high": float(c["high"]), "low": float(c["low"]), "close": c["close"], "volume": float(c.get("volume") or 0)}
            order.append(key)
        else:
            groups[key]["high"] = max(groups[key]["high"], float(c["high"]))
            groups[key]["low"] = min(groups[key]["low"], float(c["low"]))
            groups[key]["close"] = c["close"]
            groups[key]["volume"] += float(c.get("volume") or 0)
    return [groups[k] for k in order]

def atr_value(candles, period=14):
    ranges = []
    for i in range(1, len(candles)):
        high = float(candles[i]["high"]); low = float(candles[i]["low"]); prev_close = float(candles[i-1]["close"])
        ranges.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    value = sum(ranges[:period]) / period
    for item in ranges[period:]:
        value = (value * (period - 1) + item) / period
    return value

def swings(candles, left=2, right=2):
    highs, lows = [], []
    for i in range(left, len(candles) - right):
        h = float(candles[i]["high"]); l = float(candles[i]["low"])
        if all(h > float(candles[j]["high"]) for j in range(i-left, i+right+1) if j != i):
            highs.append((i, h))
        if all(l < float(candles[j]["low"]) for j in range(i-left, i+right+1) if j != i):
            lows.append((i, l))
    return highs, lows

def h1_bias(candles_1h):
    highs, lows = swings(candles_1h)
    if len(highs) < 2 or len(lows) < 2:
        return None
    if highs[-1][1] > highs[-2][1] and lows[-1][1] > lows[-2][1]:
        return "BUY"
    if highs[-1][1] < highs[-2][1] and lows[-1][1] < lows[-2][1]:
        return "SELL"
    return None

def find_setup(c):
    atr = atr_value(c, 14)
    highs, lows = swings(c)
    price = float(c[-1]["close"])
    watch = None
    for direction in ("BUY", "SELL"):
        buy = direction == "BUY"
        for s in range(max(5, len(c)-36), len(c)-2):
            prior = [x for x in (lows if buy else highs) if x[0] < s-1]
            opp = [x for x in (highs if buy else lows) if x[0] < s]
            if not prior or not opp:
                continue
            level = prior[-1][1]; choch = opp[-1][1]
            swept = float(c[s]["low"]) < level and float(c[s]["close"]) > level if buy else float(c[s]["high"]) > level and float(c[s]["close"]) < level
            if not swept:
                continue
            sweep_depth = level - float(c[s]["low"]) if buy else float(c[s]["high"]) - level
            if sweep_depth < atr * 0.1:
                continue
            fvg = None; disp = None
            for i in range(s+1, len(c)):
                broke = float(c[i]["close"]) > choch if buy else float(c[i]["close"]) < choch
                gap = float(c[i]["low"]) > float(c[i-2]["high"]) if buy else float(c[i]["high"]) < float(c[i-2]["low"])
                direction_ok = float(c[i]["close"]) > float(c[i]["open"]) if buy else float(c[i]["close"]) < float(c[i]["open"])
                if broke and gap and direction_ok:
                    fvg = (float(c[i-2]["high"]), float(c[i]["low"])) if buy else (float(c[i]["high"]), float(c[i-2]["low"]))
                    disp = i; break
            if not fvg:
                continue
            zone_low, zone_high = min(fvg), max(fvg)
            extreme = min(float(x["low"]) for x in c[s:disp+1]) if buy else max(float(x["high"]) for x in c[s:disp+1])
            est_entry = zone_high if buy else zone_low
            est_sl = extreme - atr * 0.2 if buy else extreme + atr * 0.2
            if abs(est_entry - est_sl) > atr * 2.5:
                continue
            valid = price > extreme if buy else price < extreme
            if not valid:
                continue
            midpoint = (zone_low + zone_high) / 2
            # Zone tolerance fix: chase side tight 0.1 ATR, deep side 0.3 ATR
            if buy:
                in_zone = zone_low - atr*0.3 <= price <= zone_high + atr*0.1
            else:
                in_zone = zone_low - atr*0.1 <= price <= zone_high + atr*0.3
            candidate = {"direction": direction, "atr": atr, "extreme": extreme, "zone": (zone_low, zone_high), "midpoint": midpoint, "sweep_level": level, "choch": choch, "disp_age": len(c) - 1 - disp}
            if in_zone:
                if candidate["disp_age"] >= 15:
                    print(f"Early cancel {direction} in zone: age {candidate['disp_age']}")
                    continue
                return candidate
            waiting = price > midpoint if buy else price < midpoint
            if waiting:
                distance = price - zone_high if buy else zone_low - price
                if candidate["disp_age"] >= 15 or distance > 8:
                    print(f"Early cancel {direction}: age {candidate['disp_age']}, distance {distance:.2f}")
                    continue
                if watch is None:
                    candidate["watch"] = True
                    watch = candidate
    return watch

def m5_confirm(symbol, direction):
    try:
        m5 = get_candles(symbol, hours=48, timeframe="M5")[:-1]
        last, prev = m5[-1], m5[-2]
        if direction == "BUY":
            return float(last["close"]) > float(last["open"]) and float(last["close"]) > float(prev["high"])
        return float(last["close"]) < float(last["open"]) and float(last["close"]) < float(prev["low"])
    except Exception as e:
        print("M5 check fail, BLOCK for safety:", e)
        return False

if MODE == "spreadtest":
    print("Spread result:", get_spread(SYMBOLS[0]))
    print("SPREAD TEST DONE")
    exit()

if MODE == "betest":
    print("BE test positions count:", manage_breakeven())
    print("BE TEST DONE")
    exit()

if MODE == "charttest":
    candles_all = get_candles(SYMBOLS[0])
    candles = candles_all[-200:-1]
    price = float(candles_all[-1]["close"])
    setup = {"direction": "TEST", "zone": (price - 2, price + 2), "sweep_level": min(float(c["low"]) for c in candles[-40:]), "choch": max(float(c["high"]) for c in candles[-40:])}
    send_telegram_photo(make_chart(candles, setup, price), f"🧪 CHART TEST - XAU/USD price {price:.2f}. No trade, na test only.")
    print("CHART TEST DONE")
    exit()

if MODE == "test":
    for symbol in SYMBOLS:
        get_candles(symbol)
        get_candles(symbol, hours=48, timeframe="M5")
    print("TEST DONE: M15 + M5 candle check only, no trade")
    exit()

if MODE == "report":
    daily_report()
    exit()

print("ICT + SMC Gold bot start - V10 NormalBreak1 London 8-12 look36 + BE + EarlyCancel + FirstRunEntry + ZoneTolFix + CooldownFix")
open_count = manage_breakeven()
if open_count < 0:
    log_journal("BE_ERROR_BLOCK")
    exit(print("BE manager error, bot stop this run for safety"))
if open_count > 0:
    log_journal("TRADE_OPEN_MANAGER_ONLY", open_count=open_count)
    exit(print("Trade already open, manager done, no new signal"))
if MODE != "force" and datetime.now(timezone.utc).minute % 15 >= 5:
    log_journal("NOT_FIRST_RUN_MANAGEMENT_ONLY", minute=datetime.now(timezone.utc).minute)
    exit(print("Not first run after M15 close - management only, no new entry"))
if MODE != "force" and cooldown_active():
    log_journal("COOLDOWN_BLOCK")
    exit(print("Cooldown active"))
if MODE != "force" and daily_limit_hit():
    log_journal("DAILY_LIMIT_BLOCK")
    exit(print("Daily limit hit, bot rest till tomorrow"))

for symbol in SYMBOLS:
    if MODE != "force" and not session_open(symbol):
        log_journal("OUTSIDE_KILL_ZONE", symbol=symbol)
        print(symbol, "Outside London 8-12, skip"); continue
    candles_all = get_candles(symbol)
    candle_age = (datetime.now(timezone.utc) - parse_time(candles_all[-1]["datetime"])).total_seconds() / 60
    print(symbol, "Last candle age mins:", round(candle_age, 1))
    if MODE != "force" and candle_age > 45:
        log_journal("STALE_CANDLE_BLOCK", symbol=symbol, candle_age_mins=round(candle_age, 1))
        print(symbol, "BLOCK: stale candle"); continue
    candles_1h = resample(candles_all, 60)[:-1]
    candles = candles_all[-200:-1]
    price = float(candles_all[-1]["close"])
    bias = h1_bias(candles_1h)
    setup = find_setup(candles)
    print(symbol, price, "H1 bias (info only):", bias, "Setup:", setup)
    if not setup:
        log_journal("NO_SETUP", symbol=symbol, price=price, bias=bias)
        print(symbol, "NO TRADE: no sweep + CHoCH + FVG zone setup"); continue
    if setup.get("watch"):
        log_journal("WATCH", symbol=symbol, price=price, bias=bias, direction=setup["direction"], midpoint=round(setup["midpoint"], 2), zone=[round(setup["zone"][0], 2), round(setup["zone"][1], 2)], sweep=round(setup["sweep_level"], 2), choch=round(setup["choch"], 2), atr=round(setup["atr"], 2), disp_age=setup.get("disp_age"))
        if setup.get("disp_age", 99) <= 1:
            send_telegram(f"👀 WATCH - NO TRADE YET\n\nPair: {symbol}\nPossible: {setup['direction']}\nPrice: {price:.2f}\nH1 Bias (info): {bias}\nLiquidity Sweep: {setup['sweep_level']:.2f} ✅\nCHoCH/MSS: {setup['choch']:.2f} ✅\nFVG Zone: {setup['zone'][0]:.2f} - {setup['zone'][1]:.2f}\n\nBot go enter when price enter zone + M5 break1 confirm. London 8-12 only.")
            try:
                send_telegram_photo(make_chart(candles, setup, price), f"👀 {setup['direction']} WATCH chart - FVG zone {setup['zone'][0]:.2f}-{setup['zone'][1]:.2f}")
            except Exception as e:
                print("Chart send fail:", e)
        print(symbol, "WATCH:", setup)
        continue
    direction = setup["direction"]; atr = setup["atr"]
    if not m5_confirm(symbol, direction):
        log_journal("M5_REJECT", symbol=symbol, price=price, bias=bias, direction=direction, midpoint=round(setup["midpoint"], 2), atr=round(atr, 2))
        print(symbol, "WAIT: M5 break1 never confirm"); continue
    blocked_news = news_block(symbol)
    if blocked_news:
        log_journal("NEWS_BLOCK", symbol=symbol, price=price, direction=direction, news=blocked_news)
        print(symbol, "BLOCK: news", blocked_news); continue
    spread, bid, ask = get_spread(symbol)
    if spread is None:
        log_journal("SPREAD_UNKNOWN_BLOCK", symbol=symbol, price=price, direction=direction)
        print(symbol, "BLOCK: spread unknown"); continue
    if spread > MAX_SPREAD:
        log_journal("SPREAD_BLOCK", symbol=symbol, price=price, direction=direction, spread=spread, bid=bid, ask=ask, max_spread=MAX_SPREAD)
        print(symbol, "BLOCK: spread too wide", spread); continue
    entry = ask if direction == "BUY" else bid
    # Entry chase guard: live entry no fit pass zone chase side + 0.1 ATR
    zone_low, zone_high = setup["zone"]
    chase = entry > zone_high + atr*0.1 if direction == "BUY" else entry < zone_low - atr*0.1
    if chase:
        log_journal("ENTRY_CHASE_BLOCK", symbol=symbol, price=price, entry=entry, direction=direction, zone=[round(zone_low, 2), round(zone_high, 2)], atr=round(atr, 2))
        print(symbol, "BLOCK: entry don chase pass zone", entry, "zone", zone_low, zone_high); continue
    if direction == "BUY":
        sl = setup["extreme"] - atr * 0.2
        risk = entry - sl
        tp1, tp2 = entry + risk*1.5, entry + risk*3
    else:
        sl = setup["extreme"] + atr * 0.2
        risk = sl - entry
        tp1, tp2 = entry - risk*1.5, entry - risk*3
    if risk <= 0 or risk > atr * 2.5:
        log_journal("RISK_BLOCK", symbol=symbol, price=price, entry=entry, direction=direction, risk=round(risk, 2), atr=round(atr, 2), sl=round(sl, 2))
        print(symbol, "BLOCK: risk no good", risk, "ATR", atr); continue
    trade1 = place_trade(symbol, direction, sl, tp1)
    if isinstance(trade1, dict) and trade1.get("skipped"):
        log_journal("TRADE_SKIPPED", symbol=symbol, price=price, direction=direction, reason=trade1.get("skipped"))
        print(symbol, "Trade skipped:", trade1.get("skipped")); continue
    trade2_ok = True
    try:
        trade2 = place_trade(symbol, direction, sl, tp2, allow_multiple=True)
        if isinstance(trade2, dict) and trade2.get("skipped"):
            trade2_ok = False
    except Exception as e:
        trade2 = {"error": str(e)}
        trade2_ok = False
    print(symbol, "Partial TP trades:", trade1, trade2)
    log_journal("TRADE_PLACED", symbol=symbol, price=price, bias=bias, direction=direction, entry=round(entry, 2), bid=bid, ask=ask, sl=round(sl, 2), tp1=round(tp1, 2), tp2=round(tp2, 2), risk=round(risk, 2), atr=round(atr, 2), spread=spread, zone=[round(setup["zone"][0], 2), round(setup["zone"][1], 2)], sweep=round(setup["sweep_level"], 2), choch=round(setup["choch"], 2), trade2_ok=trade2_ok)
    warning = "" if trade2_ok else "\n\n⚠️ WARNING: TP2 leg fail, only TP1 leg dey open. Check MT5."
    if not trade2_ok:
        log_journal("TP2_LEG_FAIL", symbol=symbol, direction=direction, trade2=str(trade2))
    send_telegram(f"🚨 ICT + SMC TRADE V10\n\nPair: {symbol}\nDirection: {direction}\nEntry: {entry:.2f}\nSL: {sl:.2f}\nTP1: {tp1:.2f}\nTP2: {tp2:.2f}\nSpread: {spread}\n\nH1 Bias (info): {bias}\nLiquidity Sweep: {setup['sweep_level']:.2f} ✅\nCHoCH/MSS: {setup['choch']:.2f} ✅\nFVG Zone: {setup['zone'][0]:.2f} - {setup['zone'][1]:.2f} ✅\nM5 Break1: ✅\nLondon 8-12: ✅\nNews: Clear ✅\nBE after TP1: Armed ✅\nLot: 0.01 x2{warning}")
    try:
        send_telegram_photo(make_chart(candles, setup, entry, sl, tp1, tp2), f"🚨 {direction} XAU/USD V10 chart - Entry {entry:.2f}, SL {sl:.2f}, TP1 {tp1:.2f}, TP2 {tp2:.2f}")
    except Exception as e:
        print("Chart send fail:", e)
    break
