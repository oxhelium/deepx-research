import json
import time
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

API = "https://api-testnet.deepx.fi"
ROOT = Path.home() / "deepx-research"
CONFIG_FILE = ROOT / "market_config.json"
OUTPUT_FILE = ROOT / "market_data.json"

INTERVAL = "1m"
CANDLE_LIMIT = 100
ORDERBOOK_LIMIT = 5


def get_json(path):
    url = API + path
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "DeepX-ReadOnly-Bot/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.loads(response.read().decode())


def dec(value):
    if value is None:
        return None
    return str(Decimal(str(value)))


def unwrap(data):
    if isinstance(data, dict):
        return data.get("data", data)
    return data


def collect_market(symbol):
    result = {"symbol": symbol}

    endpoints = {
        "prices": f"/v1/perp/markets/{symbol}/prices",
        "orderbook": f"/v1/perp/markets/{symbol}/orderbook?limit={ORDERBOOK_LIMIT}",
        "candles": f"/v1/perp/markets/{symbol}/candles?interval={INTERVAL}&limit={CANDLE_LIMIT}",
        "funding": f"/v1/perp/markets/{symbol}/funding-rate",
        "open_interest": f"/v1/perp/markets/{symbol}/open-interest",
        "long_short": f"/v1/perp/markets/{symbol}/long-short-ratio",
    }

    for name, path in endpoints.items():
        try:
            result[name] = unwrap(get_json(path))
        except Exception as exc:
            result[name] = {"error": str(exc)}

    return result


def main():
    configs = json.loads(CONFIG_FILE.read_text())
    symbols = [m["symbol"] for m in configs if m["precision_valid"]]

    print(f"Collecting data for {len(symbols)} markets")

    # All-market price snapshot
    try:
        all_prices = unwrap(get_json("/v1/perp/prices"))
    except Exception as exc:
        all_prices = {"error": str(exc)}

    collected = []

    for symbol in symbols:
        print(f"Collecting {symbol} ...")
        collected.append(collect_market(symbol))
        time.sleep(0.15)

    output = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": API,
        "symbols": symbols,
        "all_prices": all_prices,
        "markets": collected,
    }

    OUTPUT_FILE.write_text(json.dumps(output, indent=2))

    print("\n===== COLLECTION SUMMARY =====")
    for market in collected:
        errors = [
            key for key, value in market.items()
            if isinstance(value, dict) and "error" in value
        ]
        print(
            market["symbol"],
            "OK" if not errors else f"ERROR: {errors}"
        )

    print(f"\nSaved: {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
