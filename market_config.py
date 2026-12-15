import json
import sys
import types
import urllib.request
from decimal import Decimal
from pathlib import Path

ROOT = Path.home() / "deepx-python-sdk"
RESEARCH = Path.home() / "deepx-research"
SDK = ROOT / "src"

sys.path.insert(0, str(SDK))

# Read-only import: signing backend disabled.
pkg = types.ModuleType("deepx_sdk")
pkg.__path__ = [str(SDK / "deepx_sdk")]
sys.modules["deepx_sdk"] = pkg

stub = types.ModuleType("deepx_sdk._signing_backend")

class ReadOnlyNoSigning:
    def __init__(self, *args, **kwargs):
        raise RuntimeError("Signing disabled")

stub.NativeKeypair = ReadOnlyNoSigning
sys.modules["deepx_sdk._signing_backend"] = stub

from deepx_sdk._substrate import get_perp_price_bounds

API = "https://api-testnet.deepx.fi"
SUBSTRATE_WS = "wss://rpc-testnet.deepx.fi"
PRICE_SCALE = Decimal("1000000")


def get_json(url):
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "DeepX-ReadOnly-Bot/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.loads(response.read().decode())


def decimal_value(value):
    return Decimal(str(value))


def discover_markets():
    data = get_json(f"{API}/v1/perp/markets")

    if isinstance(data, dict):
        data = data.get("data", data.get("markets", []))

    return [
        m for m in data
        if str(m.get("status", "")).upper() == "TRADING"
    ]


def build_config():
    markets = discover_markets()
    result = []

    print(f"Discovered {len(markets)} TRADING markets")

    for rest in markets:
        symbol = rest["symbol"]
        market_id = int(rest["marketId"])

        print(f"\nChecking {symbol} (ID {market_id})")

        bounds = get_perp_price_bounds(SUBSTRATE_WS, market_id)

        base_scale = Decimal(10) ** bounds.base_decimal

        config = {
            "symbol": symbol,
            "market_id": market_id,
            "base_decimal": bounds.base_decimal,

            "mark_price": Decimal(bounds.mark_price) / PRICE_SCALE,
            "lower_price": Decimal(bounds.lower) / PRICE_SCALE,
            "upper_price": Decimal(bounds.upper) / PRICE_SCALE,

            "tick_size": Decimal(bounds.tick_size) / PRICE_SCALE,
            "step_size": Decimal(bounds.step_size) / base_scale,
            "min_qty": Decimal(bounds.min_order_size) / base_scale,

            # Keep raw until its scale is independently verified.
            "min_notional_raw": bounds.min_notional,

            "rest_tick_size": decimal_value(rest["tickSize"]),
            "rest_step_size": decimal_value(rest["stepSize"]),
            "rest_min_qty": decimal_value(rest["minQty"]),
        }

        checks = {
            "tick": config["tick_size"] == config["rest_tick_size"],
            "step": config["step_size"] == config["rest_step_size"],
            "min_qty": config["min_qty"] == config["rest_min_qty"],
        }

        config["precision_valid"] = all(checks.values())

        if not config["precision_valid"]:
            raise RuntimeError(
                f"Precision mismatch for {symbol}: {checks}"
            )

        print("  Mark:", config["mark_price"])
        print("  Tick:", config["tick_size"])
        print("  Step:", config["step_size"])
        print("  Min qty:", config["min_qty"])
        print("  Precision:", checks)

        result.append(config)

    output = RESEARCH / "market_config.json"

    # Decimal values stored as strings to preserve exact precision.
    serializable = []
    for item in result:
        serializable.append({
            k: str(v) if isinstance(v, Decimal) else v
            for k, v in item.items()
        })

    output.write_text(json.dumps(serializable, indent=2))

    print(f"\nSUCCESS: {len(result)} markets configured")
    print(f"Saved: {output}")


if __name__ == "__main__":
    build_config()
