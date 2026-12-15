import json
import sys
from pathlib import Path
from decimal import Decimal
from getpass import getpass

sys.path.insert(0, str(Path.home() / "deepx-python-sdk" / "src"))

import deepx_sdk as dx
from deepx_sdk._substrate import get_perp_price_bounds

CONFIG = Path.home() / "deepx-research" / "market_config.json"
WS = "wss://rpc-testnet.deepx.fi"
SCALE = Decimal("1000000")

markets = json.loads(CONFIG.read_text())
if isinstance(markets, dict):
    markets = markets.get("markets", [])

subaccount = input("Testnet subaccount: ").strip()
private_key = getpass("Testnet private key: ")

chain = dx.ChainClient(
    net="testnet",
    wait_for_finalized=False,
    private_key=private_key,
    subaccount=subaccount,
)

ids = [int(m["market_id"]) for m in markets]
positions = chain.perp_market.user_perp_positions(
    user=subaccount,
    market_ids=ids,
)

by_id = {int(p.market_id): p for p in positions}

print("\nREAD-ONLY POSITION PRECISION REPORT")
print("=" * 65)

for market in markets:
    symbol = market["symbol"]
    mid = int(market["market_id"])

    bounds = get_perp_price_bounds(WS, mid)
    mark_raw = int(bounds.mark_price)
    mark = Decimal(mark_raw) / SCALE

    p = by_id.get(mid)

    print(f"\n{symbol} | market_id={mid}")
    print(f"Mark raw: {mark_raw}")
    print(f"Mark / 1e6: {mark}")

    if p is None or int(p.base_asset_amount) == 0:
        print("Position: FLAT (no existing position)")
        continue

    entry_raw = int(p.entry_price)
    tp_raw = int(p.take_profit)
    sl_raw = int(p.stop_loss)

    print("Position:", "LONG" if p.is_long else "SHORT")
    print("Quantity raw:", int(p.base_asset_amount))
    print("Entry raw:", entry_raw)
    print("Entry / 1e6:", Decimal(entry_raw) / SCALE)
    print("Entry / Mark:", Decimal(entry_raw) / Decimal(mark_raw)
          if mark_raw else "N/A")

    print("TP raw:", tp_raw)
    print("TP / 1e6:", Decimal(tp_raw) / SCALE if tp_raw else 0)
    print("SL raw:", sl_raw)
    print("SL / 1e6:", Decimal(sl_raw) / SCALE if sl_raw else 0)

print("\nREAD COMPLETE. No orders or transactions were sent.")
