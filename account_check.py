import getpass
import json
from pathlib import Path
from dataclasses import asdict, is_dataclass

import deepx_sdk as dx

CONFIG = Path.home() / "deepx-research" / "market_config.json"

SYMBOLS = [
    "SUI-USDC",
    "HYPE-USDC",
    "DOGE-USDC",
    "SOL-USDC",
    "ZEC-USDC",
]


def fields(obj):
    if is_dataclass(obj):
        return asdict(obj)
    if hasattr(obj, "__dict__"):
        return vars(obj)
    return str(obj)


def main():
    config = json.loads(CONFIG.read_text())
    markets = config if isinstance(config, list) else config.get("markets", [])

    selected = {
        x["symbol"]: int(x["market_id"])
        for x in markets
        if x.get("symbol") in SYMBOLS
    }

    if set(selected) != set(SYMBOLS):
        raise RuntimeError("Five-market config validation failed.")

    print("DEEPX TESTNET — READ ONLY ACCOUNT CHECK")
    print("No orders will be submitted, modified or cancelled.\n")

    subaccount = input("Your Testnet subaccount address: ").strip()
    if not subaccount:
        raise RuntimeError("Subaccount address is required.")

    private_key = getpass.getpass(
        "Testnet private key (hidden, never shared): "
    ).strip()

    if not private_key:
        raise RuntimeError("Private key is required for SDK initialization.")

    chain = dx.ChainClient(
        net="testnet",
        wait_for_finalized=False,
        private_key=private_key,
        subaccount=subaccount,
    )

    print("\nReading positions...")
    positions = chain.perp_market.user_perp_positions(
        user=subaccount,
        market_ids=list(selected.values()),
    )

    print("\nReading active orders...")
    orders = chain.perp_market.user_active_orders(
        user=subaccount,
    )

    print("\n========== POSITIONS ==========")
    found_positions = 0

    for position in positions:
        item = fields(position)
        market_id = int(item.get("market_id", -1))
        symbol = next(
            (s for s, mid in selected.items() if mid == market_id),
            f"UNKNOWN({market_id})",
        )

        size = int(item.get("base_asset_amount", 0))
        if size == 0:
            continue

        found_positions += 1
        print(json.dumps({
            "symbol": symbol,
            "market_id": market_id,
            "side": "LONG" if item.get("is_long") else "SHORT",
            "base_asset_amount_raw": size,
            "entry_price_raw": item.get("entry_price"),
            "liquidate_price_raw": item.get("liquidate_price"),
        }, indent=2))

    if found_positions == 0:
        print("No open positions in the five selected markets.")

    print("\n========== ACTIVE ORDERS ==========")
    found_orders = 0

    for order in orders:
        item = fields(order)
        market_id = int(item.get("market_id", -1))

        if market_id not in selected.values():
            continue

        found_orders += 1
        symbol = next(
            s for s, mid in selected.items() if mid == market_id
        )

        print(json.dumps({
            "symbol": symbol,
            "order_id": item.get("order_id"),
            "side": "LONG/BUY" if item.get("order_side") else "SHORT/SELL",
            "order_type": item.get("order_type"),
            "price_raw": item.get("price"),
            "created_at": item.get("created_at"),
        }, indent=2))

    if found_orders == 0:
        print("No active orders in the five selected markets.")

    print("\nREAD-ONLY CHECK COMPLETE.")
    print("No transaction was submitted.")


if __name__ == "__main__":
    main()
