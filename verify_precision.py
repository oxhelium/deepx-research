import json
from decimal import Decimal
from pathlib import Path

path = Path.home() / "deepx-research" / "market_metadata.json"
markets = json.loads(path.read_text())

PRICE_SCALE = Decimal("1000000")

print("===== DEEPX PRECISION VALIDATION =====")

for m in sorted(markets, key=lambda x: x["market_id"]):
    if m["status"] != "OK":
        continue

    base_scale = Decimal(10) ** m["base_decimal"]

    mark = Decimal(m["mark_price_raw"]) / PRICE_SCALE
    lower = Decimal(m["lower_raw"]) / PRICE_SCALE
    upper = Decimal(m["upper_raw"]) / PRICE_SCALE

    tick = Decimal(m["tick_size_raw"]) / PRICE_SCALE
    step = Decimal(m["step_size_raw"]) / base_scale
    min_qty = Decimal(m["min_order_size_raw"]) / base_scale

    rest_tick = Decimal(str(m["rest_tick_size"]))
    rest_step = Decimal(str(m["rest_step_size"]))
    rest_min = Decimal(str(m["rest_min_qty"]))

    checks = {
        "tick": tick == rest_tick,
        "step": step == rest_step,
        "min_qty": min_qty == rest_min,
    }

    print(f"\n{m['symbol']}")
    print("  Mark price :", mark)
    print("  Price range:", lower, "-", upper)
    print("  Tick size  :", tick)
    print("  Step size  :", step)
    print("  Min qty    :", min_qty)
    print("  REST checks:", checks)

    if not all(checks.values()):
        print("  WARNING: PRECISION MISMATCH")
    else:
        print("  PRECISION OK")

print("\nVALIDATION COMPLETE")
