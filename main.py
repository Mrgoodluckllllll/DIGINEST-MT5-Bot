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
SYMBOLS = ["EUR/JPY", "XAU/USD"]
def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": message}).encode()
    urllib.request.urlopen(url, data=data, timeout=20)
    print("Telegram message sent")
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
def manage_breakeven():
    try:
        headers, account_id = tickerall_session()
        positions = get_positions(headers, account_id)
        print("Manager positions:", positions)
        for p in positions:
            ticket = p.get("ticket") or p.get("id") or p.get("positionId")
            side = str(p.get("side") or p.get("type") or p.get("direction") or "").upper()
            entry = float(p.get("openPrice") or p.get("entryPrice") or p.get("priceOpen") or p.get("open_price") or 0)
            current = float(p.get("currentPrice") or p.get("priceCurrent") or p.get("marketPrice") or p.get("current_price") or 0)
            sl = float(p.get("stopLoss") or p.get("sl") or 0)
            if not ticket or not entry or not current or not sl:
                print("Manager skip, missing field:", p)
                continue
            risk = abs(entry - sl)
            is_buy = "BUY" in side or side == "0"
            hit = current >= entry + risk if is_buy else current <= entry - risk
            already = sl >= entry if is_buy else sl <= entry
            print("Manager check:", p.get("symbol"), side, entry, current, sl, "hit:", hit, "already BE:", already)
            if hit and not already:
                be_decimals = 2 if "XAU" in str(p.get("symbol", "")).upper() else 3
                req = urllib.request.Request(f"https://api.tickerall.com/v1/accounts/{account_id}/positions/{ticket}", data=json.dumps({"stopLoss": round(entry, be_decimals)}).encode(), headers=headers, method="PATCH")
                with urllib.request.urlopen(req, timeout=60) as r:
                    print("Breakeven result:", r.read().decode())
                send_telegram(f"🛡️ BREAKEVEN SET\n\nPair: {p.get('symbol')}\nEntry: {entry}\nSL don move go entry. Risk-free now.")
    except Exception as e:
        print("Manager error:", e)
def session_open(symbol):
    lagos = datetime.now(timezone.utc) + timedelta(hours=1)
    if lagos.weekday() >= 5:
        return False
    if symbol == "XAU/USD":
        return 9 <= lagos.hour < 20
    return 8 <= lagos.hour < 20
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
        return history.get("history") or history.get("trades") or history.get("data") or history.get("items") or []
    return history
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
    try:
        headers, account_id = tickerall_session()
        positions = get_positions(headers, account_id)
        trades = get_history_trades(headers, account_id)
        times = []
        for t in list(positions) + list(trades):
            if not isinstance(t, dict):
                continue
            raw = t.get("openTime") or t.get("openedAt") or t.get("open_time") or t.get("brokerOpenTime") or t.get("closeTime") or t.get("closedAt") or t.get("time")
            if raw:
                try:
                    times.append(parse_time(raw))
                except Exception:
                    pass
        if not times:
            return False
        age = (datetime.now(timezone.utc) - max(times)).total_seconds()
        print(f"Cooldown check: last trade {int(age/60)} mins ago")
        return age < 1800
    except Exception as e:
        print("Cooldown check error, block for safety:", e)
        return True
def daily_report():
    headers, account_id = tickerall_session()
    profits = today_profits(headers, account_id)
    wins = sum(1 for p in profits if p > 0)
    losses = sum(1 for p in profits if p < 0)
    positions = get_positions(headers, account_id)
    lagos_today = (datetime.now(timezone.utc) + timedelta(hours=1)).date().isoformat()
    send_telegram(f"📊 DAILY REPORT - {lagos_today}\n\nClosed trades: {len(profits)}\nWins: {wins}\nLosses: {losses}\nTotal profit: {sum(profits):+.2f} USD\nStill open: {len(positions)}")
def place_trade(symbol, direction, sl, tp, allow_multiple=False):
    headers, account_id = tickerall_session()
    headers["Idempotency-Key"] = str(uuid.uuid4())
    positions = get_positions(headers, account_id)
    if positions and not allow_multiple:
        print(f"Skip {symbol}: trade already open", positions)
        return {"skipped": "already_open", "symbol": symbol}
    order_decimals = 2 if symbol == "XAU/USD" else 3
    payload = {"type": "market", "symbol": symbol.replace("/", ""), "side": direction, "volume": 0.01, "stopLoss": round(sl, order_decimals), "takeProfit": round(tp, order_decimals), "comment": "PocketSignalBot"}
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
    currencies = ["EUR", "JPY"] if symbol == "EUR/JPY" else ["USD"]
    now = datetime.now(timezone.utc)
    for event in events:
        if event.get("impact") != "High" or event.get("country") not in currencies:
            continue
        try:
            event_time = datetime.fromisoformat(event["date"].replace("Z", "+00:00"))
        except Exception:
            continue
        minutes = abs((event_time - now).total_seconds()) / 60
        if minutes <= 30:
            return f"{event.get('country')} {event.get('title')} in {int((event_time-now).total_seconds()/60)} mins"
    return None
def get_candles(symbol, hours=504):
    headers, account_id = tickerall_session()
    params = urllib.parse.urlencode({"symbol": symbol.replace("/", ""), "timeframe": "M15", "hours": hours})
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
    if len(candles) < 100:
        raise Exception(f"MT5 candles too small {symbol}: {len(candles)} raw={data}")
    print(symbol, "DATA SOURCE: MT5 ONLY", "candles:", len(candles), "last:", candles[-1])
    return candles
def resample(candles, minutes):
    groups = {}
    order = []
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
def ema(prices, period):
    k = 2 / (period + 1)
    v = prices[0]
    for p in prices[1:]:
        v = p * k + v * (1 - k)
    return v
def rsi(prices, period=14):
    gains = [max(prices[i]-prices[i-1], 0) for i in range(1, len(prices))]
    losses = [max(prices[i-1]-prices[i], 0) for i in range(1, len(prices))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100
    return 100 - (100 / (1 + avg_gain / avg_loss))
def atr_value(candles, period=14):
    ranges = []
    for i in range(1, len(candles)):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        prev_close = float(candles[i-1]["close"])
        ranges.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    value = sum(ranges[:period]) / period
    for item in ranges[period:]:
        value = (value * (period - 1) + item) / period
    return value
def efficiency_ratio(prices, period=20):
    if len(prices) <= period:
        return 0
    net_move = abs(prices[-1] - prices[-1-period])
    total_move = sum(abs(prices[i] - prices[i-1]) for i in range(len(prices)-period, len(prices)))
    return net_move / total_move if total_move else 0
def adx(candles, period=14):
    trs, plus_dm, minus_dm = [], [], []
    for i in range(1, len(candles)):
        high, low = float(candles[i]["high"]), float(candles[i]["low"])
        prev_high, prev_low = float(candles[i-1]["high"]), float(candles[i-1]["low"])
        prev_close = float(candles[i-1]["close"])
        up, down = high - prev_high, prev_low - low
        plus_dm.append(up if up > down and up > 0 else 0)
        minus_dm.append(down if down > up and down > 0 else 0)
        trs.append(max(high-low, abs(high-prev_close), abs(low-prev_close)))
    def wilder(values):
        result = [sum(values[:period])]
        for v in values[period:]:
            result.append(result[-1] - result[-1] / period + v)
        return result
    tr_smooth, plus_smooth, minus_smooth = wilder(trs), wilder(plus_dm), wilder(minus_dm)
    dx_values = []
    for tr, plus, minus in zip(tr_smooth, plus_smooth, minus_smooth):
        if tr == 0:
            continue
        plus_di = 100 * plus / tr
        minus_di = 100 * minus / tr
        if plus_di + minus_di:
            dx_values.append(100 * abs(plus_di - minus_di) / (plus_di + minus_di))
    if len(dx_values) < period:
        return dx_values[-1] if dx_values else 0
    value = sum(dx_values[:period]) / period
    for dx in dx_values[period:]:
        value = (value * (period - 1) + dx) / period
    return value
def choch_direction(candles, atr, lookback=60, swing=2):
    use = candles[-lookback:]
    swing_highs = []
    swing_lows = []
    for i in range(swing, len(use) - swing):
        high = float(use[i]["high"])
        low = float(use[i]["low"])
        if all(high > float(use[i-j]["high"]) and high > float(use[i+j]["high"]) for j in range(1, swing+1)):
            swing_highs.append((i, high))
        if all(low < float(use[i-j]["low"]) and low < float(use[i+j]["low"]) for j in range(1, swing+1)):
            swing_lows.append((i, low))
    choch_up = False
    choch_down = False
    if len(swing_highs) >= 2 and len(swing_lows) >= 2:
        last_high, prev_high = swing_highs[-1][1], swing_highs[-2][1]
        last_low, prev_low = swing_lows[-1][1], swing_lows[-2][1]
        recent = use[-4:]
        recent_closes = [float(c["close"]) for c in recent]
        break_body = abs(float(recent[-1]["close"]) - float(recent[-1]["open"]))
        strong_break = break_body >= atr * 0.5
        buffer = atr * 0.05
        up_structure = last_high > prev_high and last_low > prev_low
        down_structure = last_high < prev_high and last_low < prev_low
        if strong_break and up_structure and recent_closes[-1] < last_low - buffer and any(c >= last_low for c in recent_closes[:-1]):
            choch_down = True
        if strong_break and down_structure and recent_closes[-1] > last_high + buffer and any(c <= last_high for c in recent_closes[:-1]):
            choch_up = True
    return choch_up, choch_down
def retest_confirmation(candles, atr):
    if len(candles) < 40:
        return False, False
    tolerance = atr * 0.25
    retest_up = False
    retest_down = False
    for bos_index in range(len(candles) - 9, len(candles) - 1):
        before = candles[max(0, bos_index - 20):bos_index]
        if len(before) < 10:
            continue
        swing_high = max(float(c["high"]) for c in before)
        swing_low = min(float(c["low"]) for c in before)
        bos_close = float(candles[bos_index]["close"])
        after = candles[bos_index + 1:]
        if not after:
            continue
        last = after[-1]
        last_open = float(last["open"])
        last_high = float(last["high"])
        last_low = float(last["low"])
        last_close = float(last["close"])
        if bos_close > swing_high:
            touched = last_low <= swing_high + tolerance
            held = last_close > swing_high
            rejection = last_close > last_open and last_close > (last_high + last_low) / 2
            if touched and held and rejection:
                retest_up = True
        if bos_close < swing_low:
            touched = last_high >= swing_low - tolerance
            held = last_close < swing_low
            rejection = last_close < last_open and last_close < (last_high + last_low) / 2
            if touched and held and rejection:
                retest_down = True
    return retest_up, retest_down
def simulate_trade(candles_all, start_index, direction, entry, sl, tp1, tp2):
    risk = abs(entry - sl)
    be_price = entry + risk if direction == "BUY" else entry - risk
    tp1_hit = False
    be_hit = False
    for c in candles_all[start_index:start_index + 96]:
        high = float(c["high"])
        low = float(c["low"])
        if direction == "BUY":
            if low <= sl and not be_hit:
                return -1.0 if not tp1_hit else 0.25
            if be_hit and low <= entry:
                return 0.75 if tp1_hit else 0.0
            if high >= be_price:
                be_hit = True
            if high >= tp1:
                tp1_hit = True
            if high >= tp2:
                return 2.0
        else:
            if high >= sl and not be_hit:
                return -1.0 if not tp1_hit else 0.25
            if be_hit and high >= entry:
                return 0.75 if tp1_hit else 0.0
            if low <= be_price:
                be_hit = True
            if low <= tp1:
                tp1_hit = True
            if low <= tp2:
                return 2.0
    return 0.75 if tp1_hit else 0.0
def run_backtest():
    all_results = []
    for symbol in SYMBOLS:
        candles_all = get_candles(symbol, hours=4320)
        results = []
        last_trade_index = -100
        trades_by_day = {}
        for i in range(250, len(candles_all) - 97):
            if i - last_trade_index < 2:
                continue
            day = candles_all[i]["datetime"][:10]
            if trades_by_day.get(day, 0) >= 2:
                continue
            dt = parse_time(candles_all[i]["datetime"]) + timedelta(hours=1)
            if dt.weekday() >= 5:
                continue
            if symbol == "XAU/USD" and not (9 <= dt.hour < 20):
                continue
            if symbol != "XAU/USD" and not (8 <= dt.hour < 20):
                continue
            candles = candles_all[i-199:i+1]
            history = candles_all[:i+1]
            candles_1h = resample(history, 60)[:-1]
            candles_4h = resample(history, 240)[:-1]
            if len(candles_1h) < 60 or len(candles_4h) < 60:
                continue
            price = float(candles[-1]["close"])
            prices = [float(c["close"]) for c in candles]
            prices_1h = [float(c["close"]) for c in candles_1h]
            prices_4h = [float(c["close"]) for c in candles_4h]
            ema13 = ema(prices, 13)
            ema34_1h = ema(prices_1h, 34)
            ema34_1h_old = ema(prices_1h[:-3], 34)
            ema34_4h = ema(prices_4h, 34)
            ema34_4h_old = ema(prices_4h[:-3], 34)
            trend_up = prices_1h[-1] > ema34_1h and ema34_1h > ema34_1h_old and prices_4h[-1] > ema34_4h and ema34_4h > ema34_4h_old
            trend_down = prices_1h[-1] < ema34_1h and ema34_1h < ema34_1h_old and prices_4h[-1] < ema34_4h and ema34_4h < ema34_4h_old
            atr = atr_value(candles, 14)
            er_value = efficiency_ratio(prices, 20)
            choch_up, choch_down = choch_direction(candles, atr, swing=1)
            retest_up, retest_down = retest_confirmation(candles, atr)
            structure_up = retest_up or choch_up
            structure_down = retest_down or choch_down
            distance = abs(price - ema13) / atr if atr else 99
            direction = None
            if trend_up and price > ema13 and distance <= 1.2 and er_value >= 0.25 and structure_up and not structure_down:
                direction = "BUY"
            elif trend_down and price < ema13 and distance <= 1.2 and er_value >= 0.25 and structure_down and not structure_up:
                direction = "SELL"
            if not direction:
                continue
            entry = float(candles_all[i+1]["open"])
            if direction == "BUY":
                recent_low = min(float(c["low"]) for c in candles[-6:])
                sl = min(entry - atr * 1.2, recent_low - atr * 0.2)
                risk = entry - sl
                tp1 = entry + risk * 1.5
                tp2 = entry + risk * 2.5
            else:
                recent_high = max(float(c["high"]) for c in candles[-6:])
                sl = max(entry + atr * 1.2, recent_high + atr * 0.2)
                risk = sl - entry
                tp1 = entry - risk * 1.5
                tp2 = entry - risk * 2.5
            r_result = simulate_trade(candles_all, i+1, direction, entry, sl, tp1, tp2)
            results.append(r_result)
            all_results.append(r_result)
            trades_by_day[day] = trades_by_day.get(day, 0) + 1
            last_trade_index = i
            print("BACKTEST", symbol, candles_all[i]["datetime"], direction, "ER:", round(er_value, 2), "R:", r_result)
        wins = sum(1 for r in results if r > 0)
        losses = sum(1 for r in results if r < 0)
        total_r = sum(results)
        print(f"BACKTEST RESULT {symbol}: trades={len(results)} wins={wins} losses={losses} total_R={total_r:.2f}")
    wins = sum(1 for r in all_results if r > 0)
    losses = sum(1 for r in all_results if r < 0)
    total_r = sum(all_results)
    win_rate = wins / len(all_results) * 100 if all_results else 0
    equity = 0
    peak = 0
    max_dd = 0
    for r in all_results:
        equity += r
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    message = f"🧪 BACKTEST FAST-V2 180DAYS\n\nTrades: {len(all_results)}\nWins: {wins}\nLosses: {losses}\nWin rate: {win_rate:.1f}%\nTotal: {total_r:+.2f}R\nMax drawdown: {max_dd:.2f}R"
    print(message)
    send_telegram(message)
if MODE == "backtest":
    run_backtest()
    exit()
if MODE == "test":
    for symbol in SYMBOLS:
        get_candles(symbol)
    print("TEST DONE: MT5 M15 candle check only, no trade")
    exit()
if MODE == "report":
    daily_report()
    exit()
manage_breakeven()
minute = datetime.now(timezone.utc).minute
if MODE != "force" and minute % 15 not in (3, 4, 5, 6, 7):
    exit(print(f"Manager only run, minute {minute}, signal check skip"))
if MODE != "force" and cooldown_active():
    exit(print("Cooldown active"))
if MODE != "force" and daily_limit_hit():
    exit(print("Daily limit hit, bot rest till tomorrow"))
for symbol in SYMBOLS:
    if MODE != "force" and not session_open(symbol):
        print(symbol, "Session closed, skip")
        continue
    candles_all = get_candles(symbol)
    candle_time = parse_time(candles_all[-1]["datetime"])
    candle_age = (datetime.now(timezone.utc) - candle_time).total_seconds() / 60
    print(symbol, "Last candle:", candles_all[-1]["datetime"], "Age mins:", round(candle_age, 1))
    if MODE != "force" and candle_age > 45:
        print(symbol, "BLOCK: stale candle / market close")
        continue
    candles_1h = resample(candles_all, 60)[:-1]
    candles_4h = resample(candles_all, 240)[:-1]
    candles = candles_all[-200:-1]
    if len(candles) < 100 or len(candles_1h) < 60 or len(candles_4h) < 60:
        print(symbol, "BLOCK: candle history no reach")
        continue
    price = float(candles_all[-1]["close"])
    closed_close = float(candles[-1]["close"])
    prices = [float(c["close"]) for c in candles]
    prices_1h = [float(c["close"]) for c in candles_1h]
    prices_4h = [float(c["close"]) for c in candles_4h]
    ema21 = ema(prices, 21)
    trend_1h_up = prices_1h[-1] > ema(prices_1h, 50)
    trend_1h_down = prices_1h[-1] < ema(prices_1h, 50)
    trend_4h_up = prices_4h[-1] > ema(prices_4h, 50)
    trend_4h_down = prices_4h[-1] < ema(prices_4h, 50)
    rsi_value = rsi(prices)
    atr = atr_value(candles, 14)
    adx_value = adx(candles)
    swing_high = max(float(c["high"]) for c in candles[-21:-1])
    swing_low = min(float(c["low"]) for c in candles[-21:-1])
    bos_up = closed_close > swing_high
    bos_down = closed_close < swing_low
    choch_up, choch_down = choch_direction(candles, atr)
    retest_up, retest_down = retest_confirmation(candles, atr)
    structure_up = retest_up or choch_up
    structure_down = retest_down or choch_down
    distance = abs(price - ema21) / atr if atr else 99
    decimals = 2 if symbol == "XAU/USD" else 3
    fmt = lambda x: f"{x:.{decimals}f}"
    print(symbol, fmt(price), "4H:", "UP" if trend_4h_up else "DOWN", "1H:", "UP" if trend_1h_up else "DOWN", "EMA21:", fmt(ema21), "DIST_ATR:", round(distance, 2), "ADX:", round(adx_value, 1), "RSI:", round(rsi_value, 1), "ATR:", fmt(atr), "BOS_UP:", bos_up, "BOS_DOWN:", bos_down, "CHOCH_UP:", choch_up, "CHOCH_DOWN:", choch_down, "RETEST_UP:", retest_up, "RETEST_DOWN:", retest_down)
    direction = None
    reasons = []
    if trend_4h_up and trend_1h_up and price > ema21 and distance <= 1.0 and adx_value >= 22 and structure_up and not structure_down:
        direction = "BUY"
    elif trend_4h_down and trend_1h_down and price < ema21 and distance <= 1.0 and adx_value >= 22 and structure_down and not structure_up:
        direction = "SELL"
    else:
        if not ((trend_4h_up and trend_1h_up) or (trend_4h_down and trend_1h_down)):
            reasons.append("4H/1H trend no align")
        if adx_value < 22:
            reasons.append(f"ADX {adx_value:.1f} below 22")
        if not structure_up and not structure_down:
            reasons.append("No BOS retest/CHoCH trigger")
        if structure_up and structure_down:
            reasons.append("Structure conflict")
        if distance > 1.0:
            reasons.append(f"Price chase EMA21 distance {distance:.2f} ATR")
        if trend_4h_up and trend_1h_up and price <= ema21:
            reasons.append("BUY trend but price below EMA21")
        if trend_4h_down and trend_1h_down and price >= ema21:
            reasons.append("SELL trend but price above EMA21")
        print(symbol, "NO TRADE:", "; ".join(reasons) if reasons else "Gate no complete")
        continue
    if direction == "BUY":
        recent_low = min(float(c["low"]) for c in candles[-6:])
        sl = min(price - (atr * 1.2), recent_low - (atr * 0.2))
        risk = price - sl
        tp1 = price + (risk * 1.5)
        tp2 = price + (risk * 2.5)
        if price < swing_high < tp1:
            print(symbol, "BLOCK: swing high resistance dey before TP1", fmt(swing_high))
            continue
    else:
        recent_high = max(float(c["high"]) for c in candles[-6:])
        sl = max(price + (atr * 1.2), recent_high + (atr * 0.2))
        risk = sl - price
        tp1 = price - (risk * 1.5)
        tp2 = price - (risk * 2.5)
        if tp1 < swing_low < price:
            print(symbol, "BLOCK: swing low support dey before TP1", fmt(swing_low))
            continue
    blocked_news = news_block(symbol)
    if blocked_news:
        print(symbol, "BLOCK: news", blocked_news)
        continue
    trade1 = place_trade(symbol, direction, sl, tp1)
    if isinstance(trade1, dict) and trade1.get("skipped"):
        print(symbol, "Trade skipped:", trade1.get("skipped"))
        continue
    trade2 = place_trade(symbol, direction, sl, tp2, allow_multiple=True)
    print(symbol, "Partial TP trades:", trade1, trade2)
    structure_text = "BOS + Retest" if (retest_up or retest_down) else "CHoCH"
    send_telegram(f"🚨 TRADE PLACED\n\nPair: {symbol}\nDirection: {direction}\nEntry: {fmt(price)}\nSL: {fmt(sl)}\nTP1: {fmt(tp1)}\nTP2: {fmt(tp2)}\n\nTrend: 4H + 1H aligned ✅\nStructure: {structure_text} ✅\nADX: {adx_value:.1f}\nRSI: {rsi_value:.1f} (info only)\nEMA21 distance: {distance:.2f} ATR\nNews: Clear ✅\nLot: 0.01 x2 (Partial TP)")
    break
