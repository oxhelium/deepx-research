import asyncio
import json
import os
import random
from decimal import Decimal, ROUND_DOWN
from pathlib import Path

import deepx_sdk as dx
from deepx_sdk.api import ApiClient

import order_engine as oe
from bot_log import order as log_order
from bot_log import error as log_error

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "market_config.json"

# Only these four markets are enabled.
SYMBOLS = ["SOL-USDC", "HYPE-USDC", "SUI-USDC"]

SIDE_BY_SYMBOL = {"SOL-USDC": "BUY", "HYPE-USDC": "BUY", "SUI-USDC": "SELL"}

LIVE = os.getenv("ENABLE_TESTNET_ORDERS", "").strip() == "YES"


def D(value):
    return Decimal(str(value))


def load_markets():
    if not CONFIG.exists():
        raise FileNotFoundError("market_config.json not found")

    data = json.loads(CONFIG.read_text())
    if isinstance(data, dict):
        data = data.get("markets", data.get("data", []))

    markets = {
        row["symbol"]: row
        for row in data
        if isinstance(row, dict) and row.get("symbol")
    }

    for symbol in SYMBOLS:
        if symbol not in markets:
            raise RuntimeError(f"{symbol}: missing market config")
        cfg = markets[symbol]
        for key in ("market_id", "base_decimal", "tick_size", "step_size", "min_qty"):
            if key not in cfg:
                raise RuntimeError(f"{symbol}: missing {key}")
        if cfg.get("precision_valid") is False:
            raise RuntimeError(f"{symbol}: invalid precision config")
        if D(cfg["tick_size"]) <= 0 or D(cfg["step_size"]) <= 0:
            raise RuntimeError(f"{symbol}: invalid tick/step")
    return markets


def _get(obj, *names, default=None):
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if hasattr(obj, name):
            return getattr(obj, name)
    return default


def _unwrap(value):
    return getattr(value, "value", value)


def _check_account_sync(chain, markets, subaccount):
    market_ids = [int(markets[s]["market_id"]) for s in SYMBOLS]
    pres = chain.perp_market.user_perp_positions(
        user=subaccount, market_ids=market_ids
    )
    positions = _get(pres, "positions", "data", default=pres)
    if isinstance(positions, dict):
        positions = positions.get("positions", positions.get("data", [positions]))
    if positions is None:
        positions = []
    if not isinstance(positions, (list, tuple)):
        positions = [positions]

    for p in positions:
        raw = _get(p, "base_asset_amount", "size", "quantity", default=0)
        try:
            if int(_unwrap(raw)) != 0:
                raise RuntimeError("Startup blocked: account has existing positions")
        except (TypeError, ValueError):
            continue

    ores = chain.perp_market.user_active_orders(user=subaccount)
    orders = _get(ores, "orders", "data", default=ores)
    if isinstance(orders, dict):
        orders = orders.get("orders", orders.get("data", [orders]))
    if orders is None:
        orders = []
    if not isinstance(orders, (list, tuple)):
        orders = [orders]
    if orders:
        raise RuntimeError("Startup blocked: account has existing orders")


def parse_book(response):
    data = _get(response, "data", default=response)
    if isinstance(data, dict) and "data" in data:
        data = data["data"]
    if not isinstance(data, dict):
        raise RuntimeError("Invalid orderbook response")

    def side_prices(rows):
        out = []
        for row in rows or []:
            if isinstance(row, dict):
                value = row.get("price")
            elif isinstance(row, (list, tuple)):
                value = row[0]
            else:
                value = _get(row, "price")
            if value is not None:
                out.append(D(value))
        return out

    bids = side_prices(data.get("bids", []))
    asks = side_prices(data.get("asks", []))
    if not bids or not asks:
        raise RuntimeError("Empty orderbook")
    return bids, asks


def get_book_function(market_api, symbol):
    def get_book():
        response = market_api.v1.perp.orderbook(symbol=symbol, limit=20)
        return parse_book(response)
    return get_book




def make_intent(cfg, bids, asks, symbol):
    side = SIDE_BY_SYMBOL[symbol]
    target_usd = Decimal("2000.00")
    price = oe.maker_price(
        side, bids, asks, D(cfg["tick_size"]), symbol
    )
    step = D(cfg["step_size"])
    qty = (target_usd / price / step).to_integral_value(
        rounding=ROUND_DOWN
    ) * step
    if qty < D(cfg["min_qty"]):
        raise RuntimeError("Generated quantity below minimum")
    return side, target_usd, qty, price


async def worker(symbol, cfg, chain, subaccount):
    market_api = ApiClient(net="testnet")
    get_book = get_book_function(market_api, symbol)

    while True:
        try:
            bids, asks = await asyncio.to_thread(get_book)
            side, target_usd, qty, price = make_intent(
                cfg, bids, asks, symbol
            )
            if not LIVE:
                log_order(symbol, side, price, qty)
                await asyncio.sleep(float(os.getenv("DRY_RUN_INTERVAL_SECONDS", "10")))
                continue

            await oe.run_cycle(
                chain=chain,
                subaccount=subaccount,
                cfg=cfg,
                get_book=get_book,
                symbol=symbol,
                target_usd=target_usd,
                side=side,
            )
            # A fresh random side/notional is selected after a full close.
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_error(symbol, f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(0.5)


async def _health_handler(reader, writer):
    try:
        await reader.readline()
        while True:
            line = await reader.readline()
            if line in (b"\r\n", b"\n", b""):
                break
        body = b"DeepX Testnet Dry-run is running\n"
        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            + f"Content-Length: {len(body)}\r\n".encode()
            + b"Connection: close\r\n\r\n"
            + body
        )
        writer.write(response)
        await writer.drain()
    except Exception:
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

async def startup_recovery(chain, markets, subaccount):
    market_ids = {
        symbol: int(markets[symbol]["market_id"])
        for symbol in SYMBOLS
    }
    assigned_ids = set(market_ids.values())

    market_api = ApiClient(net="testnet")
    book_functions = {
        symbol: get_book_function(market_api, symbol)
        for symbol in SYMBOLS
    }

    log_error("RECOVERY", "Taking responsibility for assigned markets")

    while True:
        # Cancel every old order in assigned markets only.
        orders = await oe.active_orders(chain, subaccount)
        targets = []

        for item in orders:
            mid = oe.field(item, "market_id", default=None)
            oid = oe.field(item, "order_id", default=None)
            if mid is None or oid is None:
                raise RuntimeError(
                    "Recovery cannot identify an active order safely"
                )
            mid = int(oe.unwrap(mid))
            oid = str(oe.unwrap(oid))
            if mid in assigned_ids:
                targets.append((mid, oid))

        for mid, oid in targets:
            try:
                await oe.cancel_maker(
                    chain, mid, oid, close_order=False
                )
            except Exception as exc:
                log_error("RECOVERY", f"Cancel {mid}/{oid}: {exc}")

        # Confirm that no assigned-market order remains.
        deadline = asyncio.get_running_loop().time() + 4
        remaining = True

        while asyncio.get_running_loop().time() < deadline:
            current = await oe.active_orders(chain, subaccount)
            remaining = any(
                int(oe.unwrap(oe.field(x, "market_id", default=-1)))
                in assigned_ids
                for x in current
            )
            if not remaining:
                break
            await asyncio.sleep(0.2)

        if remaining:
            log_error(
                "RECOVERY",
                "Old orders still active; retrying cancellation"
            )
            await asyncio.sleep(0.5)
            continue

        # Close existing positions one market at a time.
        retry = False

        for symbol in SYMBOLS:
            cfg = markets[symbol]
            state = await oe.get_position(
                chain, subaccount, market_ids[symbol],
                int(cfg["base_decimal"])
            )

            if state["quantity_raw"] <= 0:
                continue

            retry = True
            log_error(
                "RECOVERY",
                f"{symbol}: existing position found; closing"
            )

            try:
                await oe.close_position(
                    chain=chain,
                    subaccount=subaccount,
                    cfg=cfg,
                    get_book=book_functions[symbol],
                    symbol=symbol,
                )
            except Exception as exc:
                log_error(
                    "RECOVERY",
                    f"{symbol} close attempt failed: {exc}"
                )
                await asyncio.sleep(1)
                break

        if retry:
            # Recheck orders and positions on the next pass.
            continue

        # Final verification before normal workers are allowed.
        final_orders = await oe.active_orders(chain, subaccount)
        if any(
            int(oe.unwrap(oe.field(x, "market_id", default=-1)))
            in assigned_ids
            for x in final_orders
        ):
            await asyncio.sleep(0.5)
            continue

        all_flat = True
        for symbol in SYMBOLS:
            state = await oe.get_position(
                chain, subaccount, market_ids[symbol],
                int(markets[symbol]["base_decimal"])
            )
            if state["quantity_raw"] > 0:
                all_flat = False
                break

        if all_flat:
            log_error(
                "RECOVERY",
                "All assigned markets verified clear; starting workers"
            )
            return


async def main():
    markets = load_markets()
    chain = None
    subaccount = None

    if LIVE:
        subaccount = os.getenv("TESTNET_SUBACCOUNT", "").strip()
        private_key = os.getenv("TESTNET_PRIVATE_KEY", "").strip()
        if not subaccount:
            raise ValueError("TESTNET_SUBACCOUNT environment variable is required")
        if not private_key:
            raise ValueError("TESTNET_PRIVATE_KEY environment variable is required")
        chain = dx.ChainClient(
            net="testnet",
            wait_for_finalized=False,
            private_key=private_key,
            subaccount=subaccount,
        )
        oe.start_writer()
        try:
            await startup_recovery(chain, markets, subaccount)
        except Exception:
            await oe.stop_writer()
            close = getattr(chain, "close", None)
            if callable(close):
                try:
                    await asyncio.to_thread(close)
                except Exception:
                    pass
            raise
    else:
        print("DRY-RUN: no private key and no order submission.")

    tasks = [
        asyncio.create_task(
            worker(symbol, markets[symbol], chain, subaccount),
            name=symbol,
        )
        for symbol in SYMBOLS
    ]
    port = int(os.getenv("PORT", "10000"))
    server = await asyncio.start_server(
        _health_handler, "0.0.0.0", port
    )
    print(f"HTTP health server listening on port {port}", flush=True)

    try:
        async with server:
            await asyncio.gather(*tasks)
    finally:
        server.close()
        await server.wait_closed()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await oe.stop_writer()
        if chain is not None:
            close = getattr(chain, "close", None)
            if callable(close):
                try:
                    await asyncio.to_thread(close)
                except Exception:
                    pass


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        log_error("BOT", f"{type(exc).__name__}: {exc}")
