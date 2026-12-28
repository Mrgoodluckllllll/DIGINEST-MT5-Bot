import os
import requests
import pandas as pd
import numpy as np
from zoneinfo import ZoneInfo

BASE = "https://api.tickerall.com/v1"
KEY = os.environ["TICKERALL_API_KEY"]
HEAD = {"Authorization": f"Bearer {KEY}"}
SPREAD = 0.35

VARIANTS = {
    "B1": dict(tp_r=2.0, be_r=1.0, strong=0.25, end_hour=12),
    "B2": dict(tp_r=2.5, be_r=1.5, strong=0.25, end_hour=12),
    "B3": dict(tp_r=2.0, be_r=None, strong=0.25, end_hour=12),
    "B4": dict(tp_r=2.0, be_r=1.0, strong=0.40, end_hour=12),
    "B5": dict(tp_r=2.0, be_r=1.0, strong=0.25, end_hour=16),
}

def session():
    r = requests.post(
        f"{BASE}/sessions",
        headers=HEAD,
        json={
            "broker": "mt5",
            "account": int(os.environ["MT5_LOGIN"]),
            "password": os.environ["MT5_PASSWORD"],
            "server": os.environ["MT5_SERVER"],
        },
        timeout=60,
    )
    print("session", r.status_code, r.text[:300])
    r.raise_for_status()
    return r.json()["accountId"]

AID = session()

def resolve_symbol():
    r = requests.get(f"{BASE}/accounts/{AID}/symbols", headers=HEAD, timeout=60)
    print("symbols", r.status_code, r.text[:1000])
    r.raise_for_status()
    data = r.json()
    items = data.get("symbols", data if isinstance(data, list) else [])
    names = []
    for item in items:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict):
            names.append(item.get("symbol") or item.get("name") or "")
    gold = [n for n in names if "XAU" in n.upper() or "GOLD" in n.upper()]
    print("gold symbols:", gold)
    if not gold:
        raise RuntimeError(f"No gold symbol found. Symbols sample: {names[:50]}")
    for preferred in ["XAUUSD", "XAUUSDm", "XAUUSD.", "GOLD"]:
        if preferred in gold:
            return preferred
    return gold[0]

SYMBOL = resolve_symbol()
print("Using symbol:", SYMBOL)

def fetch(timeframe, count):
    r = requests.get(
        f"{BASE}/accounts/{AID}/candles",
        headers=HEAD,
        params={"symbol": SYMBOL, "timeframe": timeframe, "count": count},
        timeout=60,
    )
    print(timeframe, r.status_code, r.text[:300])
    r.raise_for_status()
    data = r.json()
    candles = data.get("candles", data if isinstance(data, list) else [])
    df = pd.DataFrame(candles)
    if df.empty:
        raise RuntimeError(f"No {timeframe} candles for {SYMBOL}")
    time_col = next(c for c in ["timestamp", "time", "datetime"] if c in df.columns)
    df["time"] = pd.to_datetime(df[time_col], utc=True)
    for c in ["open", "high", "low", "close"]:
        df[c] = df[c].astype(float)
    return df.drop_duplicates("time").sort_values("time").reset_index(drop=True)

def add_indicators(df):
    df = df.copy()
    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / df["atr"]
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1/14, adjust=False).mean() / df["atr"]
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    df["adx"] = dx.ewm(alpha=1/14, adjust=False).mean()
    return df

def prepare():
    m15 = add_indicators(fetch("M15", 30000))
    h1 = fetch("H1", 8000)
    h1["ema50"] = h1["close"].ewm(span=50, adjust=False).mean()
    h1["ema50_prev"] = h1["ema50"].shift(1)
    h1["available"] = h1["time"] + pd.Timedelta(hours=1)
    m15["available"] = m15["time"] + pd.Timedelta(minutes=15)
    df = pd.merge_asof(
        m15.sort_values("available"),
        h1[["available", "close", "ema50", "ema50_prev"]]
            .rename(columns={"close": "h1_close"})
            .sort_values("available"),
        on="available",
        direction="backward",
    )
    df["london"] = df["time"].dt.tz_convert(ZoneInfo("Europe/London"))
    df["date"] = df["london"].dt.date
    df["hour"] = df["london"].dt.hour
    return df.reset_index(drop=True)

def run_variant(df, cfg):
    trades = []
    for date, day in df.groupby("date"):
        asia = day[(day["hour"] >= 0) & (day["hour"] < 8)]
        if len(asia) < 24:
            continue
        asia_high, asia_low = asia["high"].max(), asia["low"].min()
        mid = (asia_high + asia_low) / 2
        width_pct = (asia_high - asia_low) / mid * 100
        if not (0.30 <= width_pct <= 1.60):
            continue

        window = day[(day["hour"] >= 8) & (day["hour"] < cfg["end_hour"])]
        signal = direction = level = None
        for idx, c in window.iterrows():
            if c["close"] > asia_high:
                signal, direction, level = idx, 1, asia_high
                break
            if c["close"] < asia_low:
                signal, direction, level = idx, -1, asia_low
                break
        if signal is None or signal + 1 >= len(df):
            continue

        c = df.loc[signal]
        atr = c["atr"]
        if pd.isna(atr) or atr <= 0 or c["adx"] < 18:
            continue
        if c["london"].weekday() == 4 and c["hour"] >= 12:
            continue

        candle_range = c["high"] - c["low"]
        if candle_range <= 0:
            continue
        body_ratio = abs(c["close"] - c["open"]) / candle_range
        close_pos = (c["close"] - c["low"]) / candle_range
        strong_close = abs(c["close"] - level) >= cfg["strong"] * atr

        if direction == 1:
            trend_ok = c["h1_close"] > c["ema50"] and c["ema50"] > c["ema50_prev"]
            shape_ok = c["close"] > c["open"] and close_pos >= 0.70
        else:
            trend_ok = c["h1_close"] < c["ema50"] and c["ema50"] < c["ema50_prev"]
            shape_ok = c["close"] < c["open"] and close_pos <= 0.30

        if not (strong_close and body_ratio >= 0.50 and shape_ok and trend_ok):
            continue

        entry_idx = signal + 1
        entry = df.loc[entry_idx, "open"] + direction * SPREAD / 2
        if abs(entry - level) > 0.60 * atr:
            continue

        sl = level - direction * 0.35 * atr
        risk = abs(entry - sl)
        if risk < 0.60 * atr:
            sl = entry - direction * 0.60 * atr
            risk = 0.60 * atr
        if risk > 1.20 * atr:
            continue

        tp = entry + direction * cfg["tp_r"] * risk
        be_price = None if cfg["be_r"] is None else entry + direction * cfg["be_r"] * risk
        active_sl, be_armed, result_r, exit_reason = sl, False, None, None

        for j in range(entry_idx, min(entry_idx + 96, len(df))):
            bar = df.loc[j]
            if j > entry_idx and bar["date"] == date and bar["time"].hour >= 20:
                exit_price = bar["open"] - direction * SPREAD / 2
                result_r = direction * (exit_price - entry) / risk
                exit_reason = "TIME"
                break
            hit_sl = bar["low"] <= active_sl if direction == 1 else bar["high"] >= active_sl
            hit_tp = bar["high"] >= tp if direction == 1 else bar["low"] <= tp
            if hit_sl:
                result_r = direction * (active_sl - entry) / risk
                exit_reason = "BE" if be_armed else "SL"
                break
            if hit_tp:
                result_r, exit_reason = cfg["tp_r"], "TP"
                break
            if be_price is not None and not be_armed:
                reached = bar["high"] >= be_price if direction == 1 else bar["low"] <= be_price
                if reached:
                    active_sl, be_armed = entry, True

        if result_r is None:
            continue
        trades.append({
            "date": date,
            "direction": "BUY" if direction == 1 else "SELL",
            "entry": round(entry, 2),
            "sl": round(sl, 2),
            "tp": round(tp, 2),
            "result_r": round(result_r, 3),
            "exit": exit_reason,
            "range_pct": round(width_pct, 3),
        })
    return pd.DataFrame(trades)

def metrics(t):
    if t.empty:
        return "No trades"
    wins = t[t["result_r"] > 0]["result_r"].sum()
    losses = abs(t[t["result_r"] < 0]["result_r"].sum())
    pf = wins / losses if losses else np.inf
    equity = t["result_r"].cumsum()
    drawdown = (equity - equity.cummax()).min()
    half = len(t) // 2
    return (
        f"trades={len(t)} win%={(t['result_r'] > 0).mean()*100:.1f} "
        f"PF={pf:.2f} totalR={t['result_r'].sum():.2f} "
        f"avgR={t['result_r'].mean():.3f} maxDD_R={drawdown:.2f} "
        f"half1R={t.iloc[:half]['result_r'].sum():.2f} "
        f"half2R={t.iloc[half:]['result_r'].sum():.2f}"
    )

if __name__ == "__main__":
    df = prepare()
    print(f"M15 candles: {len(df)} | {df['time'].min()} to {df['time'].max()}")
    for name, cfg in VARIANTS.items():
        trades = run_variant(df, cfg)
        print(name, metrics(trades))
        trades.to_csv(f"strategy_b_{name}.csv", index=False)
