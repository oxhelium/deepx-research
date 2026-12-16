import asyncio
import itertools
import time
from decimal import Decimal, ROUND_DOWN, ROUND_UP

from bot_log import order as log_order
from bot_log import position as log_position
from bot_log import close as log_close
from bot_log import error as log_error

PRICE_SCALE = Decimal("1000000")
PCT_BY_SYMBOL = {
    "SOL-USDC": Decimal("0.00015"),
    "HYPE-USDC": Decimal("0.00015"),
    "SUI-USDC": Decimal("0.00015"),
}
ORDER_LIFETIME = 15
POLL_INTERVAL = 0.20
CANCEL_CONFIRM_SECONDS = 4

# Independent signed-transaction writer and priority gate per market.
_WRITERS = {}
_ORDER_GATE = {}
_CLOSE_PENDING = {}
_WRITE_SEQUENCE = itertools.count()


def D(value):
    return Decimal(str(value))


def field(obj, *names, default=None):
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if hasattr(obj, name):
            return getattr(obj, name)
    return default


def unwrap(value):
    return getattr(value, "value", value)


def start_writer(market_ids):
    for market_id in market_ids:
        mid = int(market_id)
        if mid not in _WRITERS:
            _WRITERS[mid] = {"queue": asyncio.PriorityQueue(), "task": None}
            _ORDER_GATE[mid] = asyncio.Lock()
            _CLOSE_PENDING[mid] = asyncio.Event()
        task = _WRITERS[mid].get("task")
        if task is None or task.done():
            _WRITERS[mid]["task"] = asyncio.create_task(
                _writer_loop(mid, _WRITERS[mid]["queue"]),
                name=f"deepx-writer-{mid}",
            )


async def stop_writer():
    tasks = []
    for state in _WRITERS.values():
        task = state.get("task")
        if task is not None and not task.done():
            task.cancel()
            tasks.append(task)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    for state in _WRITERS.values():
        state["task"] = None


async def _writer_loop(market_id, queue):
    while True:
        priority, sequence, fn, args, future = await queue.get()
        try:
            if future.cancelled():
                continue
            result = await asyncio.to_thread(fn, *args)
            if not future.done():
                future.set_result(result)
        except Exception as exc:
            if not future.done():
                future.set_exception(exc)
        finally:
            queue.task_done()


async def _submit_write(market_id, priority, fn, *args):
    mid = int(market_id)
    state = _WRITERS.get(mid)
    if state is None:
        raise RuntimeError(f"Writer is not running for market_id={mid}")
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    state["queue"].put_nowait(
        (priority, next(_WRITE_SEQUENCE), fn, args, future)
    )
    return await future


def raw_price(price):
    return int((D(price) * PRICE_SCALE).to_integral_value(rounding=ROUND_DOWN))


def raw_size(qty, decimals):
    return int(
        (D(qty) * (Decimal(10) ** int(decimals))).to_integral_value(
            rounding=ROUND_DOWN
        )
    )


def human_size(raw, decimals):
    return D(raw) / (Decimal(10) ** int(decimals))


def snap_qty(qty, step):
    step = D(step)
    if step <= 0:
        raise ValueError("Invalid step_size")
    return (D(qty) / step).to_integral_value(rounding=ROUND_DOWN) * step


def maker_price(side, bids, asks, tick, symbol):
    if not bids or not asks:
        raise RuntimeError("Empty orderbook")
    bid, ask = max(map(D, bids)), min(map(D, asks))
    if bid <= 0 or ask <= 0 or bid >= ask:
        raise RuntimeError("Invalid orderbook")
    mid = (bid + ask) / Decimal(2)
    pct = PCT_BY_SYMBOL[symbol]
    tick = D(tick)
    if side == "BUY":
        target = mid * (Decimal(1) - pct)
        price = (target / tick).to_integral_value(rounding=ROUND_DOWN) * tick
        if price >= ask:
            raise RuntimeError("BUY price would cross ask")
    else:
        target = mid * (Decimal(1) + pct)
        price = (target / tick).to_integral_value(rounding=ROUND_UP) * tick
        if price <= bid:
            raise RuntimeError("SELL price would cross bid")
    if price <= 0:
        raise RuntimeError("Invalid calculated price")
    return price


def _extract_order_id(result):
    value = field(result, "order_id", "id", default=None)
    if value is None and isinstance(result, dict):
        data = result.get("data")
        if isinstance(data, dict):
            value = data.get("order_id", data.get("id"))
    if value is None:
        raise RuntimeError("Order response did not contain order_id")
    return str(unwrap(value))


def _place_maker_sync(chain, market_id, side, qty, price, decimals, reduce_only, raw_qty_override=None):
    raw_qty = int(raw_qty_override) if raw_qty_override is not None else raw_size(qty, decimals)
    if raw_qty <= 0:
        raise ValueError("Invalid order quantity")
    result = chain.perp_market.place_perp_order_limit(
        market_id=int(market_id),
        is_long=(side == "BUY"),
        size=raw_qty,
        price=raw_price(price),
        **({"reduce_only": True} if reduce_only else {}),
        post_only=1,
        wait_for_finalized=False,
    )
    return _extract_order_id(result)


async def place_maker(
    chain, market_id, side, qty, price, decimals, reduce_only=False,
    raw_qty_override=None
):
    mid = int(market_id)
    gate = _ORDER_GATE.get(mid)
    pending = _CLOSE_PENDING.get(mid)
    if gate is None or pending is None:
        raise RuntimeError(f"Order gate is not initialized for market_id={mid}")

    if reduce_only:
        pending.set()
        try:
            async with gate:
                return await _submit_write(
                    mid, 0, _place_maker_sync,
                    chain, mid, side, qty, price, decimals, True, raw_qty_override
                )
        finally:
            pending.clear()

    while True:
        if pending.is_set():
            await asyncio.sleep(0.02)
            continue
        async with gate:
            if pending.is_set():
                continue
            return await _submit_write(
                mid, 10, _place_maker_sync,
                chain, mid, side, qty, price, decimals, False
            )


def _cancel_sync(chain, market_id, order_id):
    return chain.perp_market.cancel_order(
        market_id=int(market_id), order_id=order_id
    )


async def cancel_maker(chain, market_id, order_id, close_order=False):
    mid = int(market_id)
    gate = _ORDER_GATE.get(mid)
    pending = _CLOSE_PENDING.get(mid)
    if gate is None or pending is None:
        raise RuntimeError(f"Order gate is not initialized for market_id={mid}")

    if close_order:
        pending.set()
        try:
            async with gate:
                return await _submit_write(
                    mid, 0, _cancel_sync, chain, mid, order_id
                )
        finally:
            pending.clear()

    return await _submit_write(
        mid, 5, _cancel_sync, chain, mid, order_id
    )


def _read_position_sync(chain, subaccount, market_id):
    return chain.perp_market.user_perp_positions(
        user=subaccount, market_ids=[int(market_id)]
    )


def _position_from_result(result, market_id):
    rows = field(result, "positions", "data", default=result)
    if isinstance(rows, dict):
        rows = rows.get("positions", rows.get("data", [rows]))
    if rows is None:
        return None
    if not isinstance(rows, (list, tuple)):
        rows = [rows]

    for p in rows:
        mid = field(p, "market_id", "marketId", default=market_id)
        try:
            if int(unwrap(mid)) != int(market_id):
                continue
        except Exception:
            pass

        raw_field = None
        raw_value = 0
        for name in (
            "base_asset_amount", "baseAssetAmount", "size",
            "quantity", "position_size"
        ):
            candidate = field(p, name, default=None)
            if candidate is not None:
                raw_field, raw_value = name, candidate
                break
        try:
            signed_raw = int(unwrap(raw_value))
        except Exception:
            signed_raw = 0
        if signed_raw == 0:
            continue

        direction = unwrap(field(p, "is_long", "isLong", "is_buy", default=None))
        # DeepX PerpPositionInfo defines is_long as the position direction.
        # base_asset_amount is used for size, not direction, when is_long exists.
        if direction is not None:
            if isinstance(direction, str):
                is_long = direction.strip().upper() in (
                    "LONG", "BUY", "TRUE", "1"
                )
            else:
                is_long = bool(direction)
        else:
            is_long = signed_raw > 0

        entry_name = None
        entry_value = None
        for name in (
            "entry_price_e6", "entryPriceE6", "entry_price",
            "entryPrice", "average_entry_price", "avg_entry_price",
            "avgEntryPrice"
        ):
            candidate = field(p, name, default=None)
            if candidate is not None:
                entry_name, entry_value = name, candidate
                break
        try:
            entry = D(unwrap(entry_value or 0))
            if entry_name in ("entry_price_e6", "entryPriceE6"):
                entry /= PRICE_SCALE
        except Exception:
            entry = Decimal(0)

        return {
            "quantity_raw": abs(signed_raw),
            "signed_raw": signed_raw,
            "is_long": is_long,
            "entry_price": entry,
        }
    return None


async def get_position(chain, subaccount, market_id, decimals):
    result = await asyncio.to_thread(
        _read_position_sync, chain, subaccount, market_id
    )
    state = _position_from_result(result, market_id)
    if state is None:
        return {
            "quantity_raw": 0, "quantity": Decimal(0),
            "is_long": None, "entry_price": Decimal(0)
        }
    state["quantity"] = human_size(state["quantity_raw"], decimals)
    return state


def _active_order_ids_sync(chain, subaccount):
    result = chain.perp_market.user_active_orders(user=subaccount)
    rows = field(result, "orders", "data", default=result)
    if isinstance(rows, dict):
        rows = rows.get("orders", rows.get("data", [rows]))
    if rows is None:
        return set()
    if not isinstance(rows, (list, tuple)):
        rows = [rows]
    ids = set()
    for item in rows:
        oid = field(item, "order_id", "id", default=None)
        if oid is not None:
            ids.add(str(unwrap(oid)))
    return ids


def _active_orders_sync(chain, subaccount):
    result = chain.perp_market.user_active_orders(user=subaccount)
    rows = field(result, "orders", "data", default=result)
    if isinstance(rows, dict):
        rows = rows.get("orders", rows.get("data", [rows]))
    if rows is None:
        return []
    if not isinstance(rows, (list, tuple)):
        rows = [rows]
    return list(rows)


async def active_orders(chain, subaccount):
    return await asyncio.to_thread(
        _active_orders_sync, chain, subaccount
    )


async def active_order_ids(chain, subaccount):
    return await asyncio.to_thread(_active_order_ids_sync, chain, subaccount)


async def cancel_and_confirm(
    chain, subaccount, market_id, order_id, symbol, close_order=False
):
    try:
        await cancel_maker(
            chain, market_id, order_id, close_order=close_order
        )
    except Exception:
        # It may already have filled/disappeared; confirm from active orders.
        pass

    deadline = time.monotonic() + CANCEL_CONFIRM_SECONDS
    while time.monotonic() < deadline:
        try:
            active = await active_order_ids(chain, subaccount)
            if str(order_id) not in active:
                return True
        except Exception:
            pass
        await asyncio.sleep(POLL_INTERVAL)

    log_error(symbol, "Cancel confirmation timeout; replacement stopped")
    return False


async def close_position(
    chain, subaccount, cfg, get_book, symbol, opening_order_id=None
):
    market_id = int(cfg["market_id"])
    decimals = int(cfg["base_decimal"])
    tick = D(cfg["tick_size"])
    step = D(cfg["step_size"])
    opening_cancelled = opening_order_id is None

    while True:
        state = await get_position(chain, subaccount, market_id, decimals)
        if state["quantity_raw"] <= 0:
            return

        close_side = "SELL" if state["is_long"] else "BUY"
        bids, asks = await asyncio.to_thread(get_book)
        price = maker_price(close_side, bids, asks, tick, symbol)
        step_raw = raw_size(step, decimals)
        if step_raw <= 0:
            raise RuntimeError("Invalid raw step size")
        close_raw = (int(state["quantity_raw"]) // step_raw) * step_raw
        qty = human_size(close_raw, decimals)
        if close_raw <= 0 or qty <= 0:
            raise RuntimeError("Close quantity rounded to zero")

        # Close submission has highest priority and happens BEFORE cancelling
        # the opening remainder or servicing another coin's new opening order.
        try:
            order_id = await place_maker(
                chain, market_id, close_side, qty, price, decimals,
                reduce_only=True, raw_qty_override=close_raw
            )
        except Exception as exc:
            if "InvalidReduceOnlySize" not in str(exc):
                raise

            log_error(
                symbol,
                "Reduce-only size rejected; refreshing position before retry"
            )
            await asyncio.sleep(POLL_INTERVAL)
            continue

        log_close(symbol, close_side, price, qty)

        if not opening_cancelled:
            opening_cancelled = True
            try:
                active = await active_order_ids(chain, subaccount)
                if str(opening_order_id) in active:
                    await cancel_and_confirm(
                        chain, subaccount, market_id, opening_order_id,
                        symbol, close_order=False
                    )
            except Exception as exc:
                log_error(symbol, f"Opening remainder cancel: {exc}")

        started = time.monotonic()
        reprice = False
        while time.monotonic() - started < ORDER_LIFETIME:
            current = await get_position(
                chain, subaccount, market_id, decimals
            )
            if current["quantity_raw"] <= 0:
                try:
                    active = await active_order_ids(chain, subaccount)
                    if str(order_id) in active:
                        await cancel_and_confirm(
                            chain, subaccount, market_id, order_id,
                            symbol, close_order=True
                        )
                except Exception:
                    pass
                return

            try:
                active = await active_order_ids(chain, subaccount)
                if str(order_id) not in active:
                    # It may have partially filled or been rejected; refresh
                    # position and submit a close for the remaining quantity.
                    reprice = True
                    break
            except Exception:
                pass
            await asyncio.sleep(POLL_INTERVAL)

        if not reprice:
            # At 15 seconds cancel the old close first. The replacement is
            # queued at priority 0, ahead of all priority-10 opening orders.
            if not await cancel_and_confirm(
                chain, subaccount, market_id, order_id, symbol,
                close_order=True
            ):
                raise RuntimeError("Close order still active; no duplicate")
        # Loop immediately: re-read remaining quantity/book and submit new close.


async def run_cycle(
    chain, subaccount, cfg, get_book, symbol, target_usd, side
):
    market_id = int(cfg["market_id"])
    decimals = int(cfg["base_decimal"])
    tick = D(cfg["tick_size"])
    step = D(cfg["step_size"])
    min_qty = D(cfg["min_qty"])

    while True:
        bids, asks = await asyncio.to_thread(get_book)
        price = maker_price(side, bids, asks, tick, symbol)
        qty = snap_qty(D(target_usd) / price, step)
        if qty < min_qty:
            raise RuntimeError("Calculated quantity below minimum")

        order_id = await place_maker(
            chain, market_id, side, qty, price, decimals,
            reduce_only=False
        )
        log_order(symbol, side, price, qty)

        started = time.monotonic()
        replace_now = False
        while time.monotonic() - started < ORDER_LIFETIME:
            state = await get_position(
                chain, subaccount, market_id, decimals
            )
            if state["quantity_raw"] > 0:
                log_position(
                    symbol,
                    "LONG" if state["is_long"] else "SHORT",
                    state["entry_price"],
                )
                # Close first. Do not wait for opening remainder cancellation.
                await close_position(
                    chain, subaccount, cfg, get_book, symbol,
                    opening_order_id=order_id
                )
                return

            try:
                active = await active_order_ids(chain, subaccount)
                if str(order_id) not in active:
                    replace_now = True
                    break
            except Exception:
                pass
            await asyncio.sleep(POLL_INTERVAL)

        if not replace_now:
            if not await cancel_and_confirm(
                chain, subaccount, market_id, order_id, symbol,
                close_order=False
            ):
                raise RuntimeError("Opening order still active; no duplicate")

        # A fill can occur while the opening cancellation is being processed.
        state = await get_position(chain, subaccount, market_id, decimals)
        if state["quantity_raw"] > 0:
            log_position(
                symbol,
                "LONG" if state["is_long"] else "SHORT",
                state["entry_price"],
            )
            await close_position(
                chain, subaccount, cfg, get_book, symbol,
                opening_order_id=order_id
            )
            return
        # Unfilled opening: same side/notional, fresh book, immediate replace.
