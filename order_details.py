import getpass
import json
from pathlib import Path

import deepx_sdk as dx
from deepx_sdk._perp_market import order_info

CONFIG = Path.home() / "deepx-research" / "market_config.json"
SYMBOLS = {"SUI-USDC", "HYPE-USDC", "DOGE-USDC", "SOL-USDC", "ZEC-USDC"}

data = json.loads(CONFIG.read_text())
markets = data if isinstance(data, list) else data.get("markets", [])
ids = {
    int(x["market_id"]): x["symbol"]
    for x in markets if x.get("symbol") in SYMBOLS
}

subaccount = input("Testnet subaccount address: ").strip()
private_key = getpass.getpass("Testnet private key (hidden): ").strip()

chain = dx.ChainClient(
    net="testnet",
    wait_for_finalized=False,
    private_key=private_key,
    subaccount=subaccount,
)

orders = chain.perp_market.user_active_orders(user=subaccount)

print("\n===== EXISTING ORDER DETAILS =====")

for active in orders:
    if int(active.market_id) not in ids:
        continue

    try:
        info = order_info(
            evm_rpc_url=chain.evm_rpc_url,
            precompile_address=chain.perp_precompile_address,
            user=subaccount,
            order_id=int(active.order_id),
        )

        print(json.dumps({
            "symbol": ids[int(active.market_id)],
            "order_id": info.order_id,
            "market_id": info.market_id,
            "is_long": info.is_long,
            "size": info.size,
            "size_filled": info.size_filled,
            "size_remain": info.size_remain,
            "price": info.price,
            "order_type": info.order_type,
            "status": info.status,
            "take_profit": info.take_profit,
            "stop_loss": info.stop_loss,
        }, indent=2))

    except Exception as exc:
        print(json.dumps({
            "order_id": int(active.order_id),
            "symbol": ids[int(active.market_id)],
            "error": str(exc),
            "action": "NO AUTOMATIC MODIFICATION",
        }, indent=2))

print("\nREAD ONLY. No order was modified or submitted.")
