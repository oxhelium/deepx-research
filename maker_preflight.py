import json
import random
import urllib.request
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
from pathlib import Path

BASE = "https://api-testnet.deepx.fi"
SYMBOLS = ["SUI-USDC", "HYPE-USDC", "DOGE-USDC", "SOL-USDC", "ZEC-USDC"]
CONFIG = Path.home() / "deepx-research" / "market_config.json"

def D(x):
    return Decimal(str(x))

def snap(value, step, rounding):
    return (value / step).to_integral_value(rounding=rounding) * step

def get_json(url):
    req = urllib.request.Request(
        url, headers={"User-Agent": "DeepX-Maker-Preflight/1.0"}
    )
    with urllib.request.urlopen(req, timeout=12) as r:
        return json.loads(r.read())

def main():
    configs = json.loads(CONFIG.read_text())
    by_symbol = {x["symbol"]: x for x in configs}

    print("DEEPX TESTNET — MAKER PREFLIGHT")
    print("READ ONLY: NO ORDERS WILL BE SENT\n")

    for symbol in SYMBOLS:
        print("=" * 58)
        try:
            cfg = by_symbol[symbol]
            book = get_json(
                f"{BASE}/v1/perp/markets/{symbol}/orderbook?limit=5"
            )

            bids = book["bids"]
            asks = book["asks"]
            if not bids or not asks:
                raise ValueError("Empty orderbook")

            best_bid = D(bids[0][0])
            best_ask = D(asks[0][0])
            if best_bid <= 0 or best_ask <= best_bid:
                raise ValueError("Invalid/crossed orderbook")

            tick = D(cfg["tick_size"])
            step = D(cfg["step_size"])
            min_qty = D(cfg["min_qty"])
            decimals = int(cfg["base_decimal"])

            side = random.choice(["BUY", "SELL"])
            target = D(str(random.uniform(4000, 4900)))
            reference = (best_bid + best_ask) / 2

            # Maker price: BUY joins best bid; SELL joins best ask.
            price = best_bid if side == "BUY" else best_ask
            rounding = ROUND_FLOOR if side == "BUY" else ROUND_CEILING
            price = snap(price, tick, rounding)

            qty = snap(target / reference, step, ROUND_CEILING)
            if qty < min_qty:
                qty = min_qty

            notional = qty * price

            if not (D("4000") <= notional <= D("5000")):
                raise ValueError(
                    f"Rounded notional outside $4000-$5000: {notional}"
                )

            raw_size = int(qty * (Decimal(10) ** decimals))
            raw_price = int(price * Decimal(10**6))

            if side == "BUY" and price >= best_ask:
                raise ValueError("BUY price would cross Ask")
            if side == "SELL" and price <= best_bid:
                raise ValueError("SELL price would cross Bid")

            print("Symbol       :", symbol)
            print("Side         :", side)
            print("Best Bid     :", best_bid)
            print("Best Ask     :", best_ask)
            print("Maker Price  :", price)
            print("Quantity     :", qty)
            print("Notional USD :", notional)
            print("Raw Size     :", raw_size)
            print("Raw Price    :", raw_price)
            print("Post Only    : MustPostOnly (1)")
            print("Result       : PREFLIGHT PASS")

        except Exception as e:
            print("Symbol       :", symbol)
            print("Result       : PREFLIGHT FAILED")
            print("Reason       :", str(e))

    print("\nPreflight complete. No transaction was submitted.")

if __name__ == "__main__":
    main()
