import json
from pathlib import Path
from decimal import Decimal, getcontext

getcontext().prec = 28

ROOT = Path.home() / "deepx-research"
DATA_FILE = ROOT / "market_data.json"
CONFIG_FILE = ROOT / "market_config.json"
OUTPUT_FILE = ROOT / "signals.json"

D = Decimal
ZERO = D("0")
ONE = D("1")


def dec(value):
    return D(str(value))


def ema(values, period):
    if len(values) < period:
        raise ValueError("Not enough values for EMA")

    alpha = D("2") / D(period + 1)
    result = values[0]

    for value in values[1:]:
        result = value * alpha + result * (ONE - alpha)

    return result


def rsi(values, period=14):
    if len(values) <= period:
        raise ValueError("Not enough values for RSI")

    changes = [values[i] - values[i - 1]
               for i in range(1, len(values))]

    gains = [max(x, ZERO) for x in changes]
    losses = [max(-x, ZERO) for x in changes]

    avg_gain = sum(gains[:period]) / D(period)
    avg_loss = sum(losses[:period]) / D(period)

    for i in range(period, len(changes)):
        avg_gain = (
            avg_gain * D(period - 1) + gains[i]
        ) / D(period)

        avg_loss = (
            avg_loss * D(period - 1) + losses[i]
        ) / D(period)

    if avg_loss == ZERO:
        return D("100") if avg_gain > ZERO else D("50")

    rs = avg_gain / avg_loss
    return D("100") - D("100") / (ONE + rs)


def analyze(market, config):
    symbol = market["symbol"]

    candles = market["candles"]
    if not isinstance(candles, list) or len(candles) < 60:
        raise ValueError("Insufficient candles")

    # শেষ candle বাদ: এটি অসম্পূর্ণ হতে পারে।
    candles = candles[:-1]

    # Candle format validation
    for candle in candles:
        if len(candle) != 10:
            raise ValueError("Invalid candle format")

    times = [int(c[0]) for c in candles]
    if times != sorted(times) or len(set(times)) != len(times):
        raise ValueError("Invalid candle timestamps")

    opens = [dec(c[1]) for c in candles]
    closes = [dec(c[4]) for c in candles]
    volumes = [dec(c[5]) for c in candles]

    close = closes[-1]
    previous_close = closes[-2]
    candle_open = opens[-1]

    ema9 = ema(closes, 9)
    ema21 = ema(closes, 21)

    rsi14 = rsi(closes, 14)

    ema12 = ema_series(closes, 12)
    ema26 = ema_series(closes, 26)

    macd_values = [
        ema12[i] - ema26[i]
        for i in range(len(closes))
    ]

    macd_signal = ema(macd_values, 9)
    macd_line = macd_values[-1]

    # Last closed candle volume vs previous 20 candles
    avg_volume = sum(volumes[-21:-1]) / D(20)
    volume_ratio = (
        volumes[-1] / avg_volume
        if avg_volume > ZERO else ZERO
    )

    # Orderbook top-5 notional imbalance
    book = market["orderbook"]
    bids = book["bids"]
    asks = book["asks"]

    if not bids or not asks:
        raise ValueError("Empty orderbook")

    bid_value = sum(dec(p) * dec(q) for p, q in bids)
    ask_value = sum(dec(p) * dec(q) for p, q in asks)

    total_book = bid_value + ask_value
    imbalance = (
        (bid_value - ask_value) / total_book
        if total_book > ZERO else ZERO
    )

    price_data = market["prices"]
    mark_price = dec(price_data["markPrice"])

    funding = market.get("funding", {})
    oi = market.get("open_interest", {})
    ls = market.get("long_short", {})

    score = 0
    reasons = []

    # EMA trend
    if ema9 > ema21:
        score += 1
        reasons.append("EMA bullish")
    elif ema9 < ema21:
        score -= 1
        reasons.append("EMA bearish")

    # MACD
    if macd_line > macd_signal:
        score += 1
        reasons.append("MACD bullish")
    elif macd_line < macd_signal:
        score -= 1
        reasons.append("MACD bearish")

    # RSI
    if rsi14 >= D("55"):
        score += 1
        reasons.append("RSI bullish")
    elif rsi14 <= D("45"):
        score -= 1
        reasons.append("RSI bearish")

    # Orderbook imbalance
    if imbalance >= D("0.15"):
        score += 1
        reasons.append("Bid pressure")
    elif imbalance <= D("-0.15"):
        score -= 1
        reasons.append("Ask pressure")

    # Volume confirmation
    if volume_ratio >= D("1.2"):
        if close > candle_open:
            score += 1
            reasons.append("High bullish volume")
        elif close < candle_open:
            score -= 1
            reasons.append("High bearish volume")

    if score >= 3:
        signal = "BUY"
    elif score <= -3:
        signal = "SELL"
    else:
        signal = "WAIT"

    return {
        "symbol": symbol,
        "signal": signal,
        "score": score,
        "last_closed_candle_time": times[-1],
        "mark_price": str(mark_price),
        "closed_candle_close": str(close),
        "previous_close": str(previous_close),
        "ema9": str(ema9),
        "ema21": str(ema21),
        "rsi14": str(rsi14),
        "macd": str(macd_line),
        "macd_signal": str(macd_signal),
        "volume_ratio": str(volume_ratio),
        "orderbook_imbalance": str(imbalance),
        "funding_rate": funding.get("fundingRate"),
        "open_interest": oi.get("openInterest"),
        "long_short_ratio": ls.get("longShortRatio"),
        "reasons": reasons,
    }


def ema_series(values, period):
    alpha = D("2") / D(period + 1)
    result = [values[0]]

    for value in values[1:]:
        result.append(
            value * alpha + result[-1] * (ONE - alpha)
        )

    return result


def main():
    data = json.loads(DATA_FILE.read_text())
    configs = json.loads(CONFIG_FILE.read_text())

    config_by_symbol = {
        item["symbol"]: item for item in configs
    }

    results = []

    print("\n===== DEEPX MULTI-MARKET SIGNALS =====")
    print("Read-only | No orders | Incomplete last candle excluded\n")

    for market in data["markets"]:
        symbol = market["symbol"]

        try:
            config = config_by_symbol[symbol]
            result = analyze(market, config)
            results.append(result)

            print(
                f"{symbol:12} {result['signal']:5} "
                f"Score={result['score']:+d} "
                f"RSI={D(result['rsi14']):.2f} "
                f"Imbalance={D(result['orderbook_imbalance']):.3f}"
            )

        except Exception as exc:
            print(f"{symbol:12} ERROR: {exc}")
            results.append({
                "symbol": symbol,
                "signal": "ERROR",
                "error": str(exc),
            })

    output = {
        "source": "DeepX Testnet public market data",
        "input_timestamp": data["timestamp"],
        "signal_method": "EMA + MACD + RSI + volume + orderbook",
        "execution_enabled": False,
        "results": results,
    }

    OUTPUT_FILE.write_text(json.dumps(output, indent=2))

    print("\n===== SUMMARY =====")
    for name in ("BUY", "SELL", "WAIT", "ERROR"):
        count = sum(1 for r in results if r["signal"] == name)
        print(f"{name}: {count}")

    print(f"\nSaved: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
