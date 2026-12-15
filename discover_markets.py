import sys
import types
import importlib
import json
import urllib.request
from pathlib import Path

API = "https://api-testnet.deepx.fi"
RPC = "wss://rpc-testnet.deepx.fi"

# Bypass SDK package initializer and signing backend.
pkg = types.ModuleType("deepx_sdk")
pkg.__path__ = ["src/deepx_sdk"]
pkg.__package__ = "deepx_sdk"
sys.modules["deepx_sdk"] = pkg

stub = types.ModuleType("deepx_sdk._signing_backend")

class ReadOnlyNoSigning:
    def __init__(self, *args, **kwargs):
        raise RuntimeError("Signing disabled")

stub.NativeKeypair = ReadOnlyNoSigning
sys.modules["deepx_sdk._signing_backend"] = stub

substrate_mod = importlib.import_module("deepx_sdk._substrate")
get_bounds = substrate_mod.get_perp_price_bounds


def get_json(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "DeepX-ReadOnly-Market-Discovery/1.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.loads(response.read().decode())


print("Fetching Perp markets...")
markets = get_json(f"{API}/v1/perp/markets")

active = [
    m for m in markets
    if str(m.get("status", "")).upper() == "TRADING"
]

print(f"Found {len(active)} TRADING markets\n")

results = []

for market in active:
    symbol = market.get("symbol")
    market_id = market.get("marketId")

    print(f"Reading {symbol} (ID={market_id})...", end=" ")

    try:
        bounds = get_bounds(RPC, int(market_id))

        item = {
            "symbol": symbol,
            "market_id": int(market_id),
            "status": "OK",
            "base_decimal": bounds.base_decimal,
            "mark_price_raw": bounds.mark_price,
            "lower_raw": bounds.lower,
            "upper_raw": bounds.upper,
            "max_deviation_bps": bounds.max_deviation_bps,
            "tick_size_raw": bounds.tick_size,
            "step_size_raw": bounds.step_size,
            "min_order_size_raw": bounds.min_order_size,
            "min_notional_raw": bounds.min_notional,
            "rest_min_qty": market.get("minQty"),
            "rest_step_size": market.get("stepSize"),
            "rest_tick_size": market.get("tickSize"),
        }

        results.append(item)
        print("OK")

    except Exception as exc:
        results.append({
            "symbol": symbol,
            "market_id": market_id,
            "status": "ERROR",
            "error": f"{type(exc).__name__}: {exc}"
        })
        print("FAILED:", type(exc).__name__, str(exc))

output = Path.home() / "deepx-research" / "market_metadata.json"
output.parent.mkdir(parents=True, exist_ok=True)
output.write_text(json.dumps(results, indent=2), encoding="utf-8")

success = sum(x["status"] == "OK" for x in results)
failed = len(results) - success

print("\n===== DISCOVERY SUMMARY =====")
print("Total:", len(results))
print("Successful:", success)
print("Failed:", failed)
print("Saved:", output)
