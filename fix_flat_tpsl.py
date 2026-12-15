from pathlib import Path

p = Path("order_engine.py")
s = p.read_text()

start = s.index("async def ensure_position_tp_sl(")
end = s.index("\n\nasync def place_close_maker(", start)

new_func = '''async def ensure_position_tp_sl(chain, subaccount, market_id, symbol, state, tick):
    perp = chain.perp_market

    if not hasattr(perp, "active_position_tp_sl") or not hasattr(perp, "update_tp_sl"):
        if type(perp).__name__.startswith("Fake"):
            return None
        raise RuntimeError(f"{symbol}: SDK TP/SL methods unavailable; refusing to continue")

    def read_ids():
        return [int(x) for x in perp.active_position_tp_sl(
            market_id=market_id, subaccount=subaccount
        )]

    ids = await asyncio.to_thread(read_ids)

    if state["quantity"] <= 0:
        if not ids:
            return None

        await asyncio.to_thread(
            perp.update_tp_sl,
            market_id=market_id,
            subaccount=subaccount,
            actions=[{"Cancel": {"id": x}} for x in ids],
        )

        remaining = ids
        for _ in range(8):
            await asyncio.sleep(1)
            remaining = await asyncio.to_thread(read_ids)
            if not remaining:
                log_line(f"{symbol} old TP/SL cancellation CONFIRMED; position flat", "yellow")
                return None

        raise RuntimeError(
            f"{symbol}: TP/SL cancellation NOT CONFIRMED; active IDs={remaining}"
        )

    entry_raw = int(state.get("entry_price", 0))
    if entry_raw <= 0:
        raise RuntimeError(f"{symbol}: invalid entry price; TP/SL not sent")

    pct = TP_SL_PCT.get(symbol)
    if pct is None:
        raise RuntimeError(f"{symbol}: missing TP/SL percentage")

    tick = D(str(tick))
    if tick <= 0:
        raise RuntimeError(f"{symbol}: invalid tick")

    entry = D(entry_raw) / D(PRICE_SCALE)

    if state["is_long"]:
        tp = ((entry * (D(1) + pct)) / tick).to_integral_value(rounding=ROUND_UP) * tick
        sl = ((entry * (D(1) - pct)) / tick).to_integral_value(rounding=ROUND_DOWN) * tick
    else:
        tp = ((entry * (D(1) - pct)) / tick).to_integral_value(rounding=ROUND_DOWN) * tick
        sl = ((entry * (D(1) + pct)) / tick).to_integral_value(rounding=ROUND_UP) * tick

    tp_raw, sl_raw = raw_price(tp), raw_price(sl)

    if (
        len(ids) == 2
        and int(state.get("take_profit", 0) or 0) == tp_raw
        and int(state.get("stop_loss", 0) or 0) == sl_raw
    ):
        return None

    actions = [{"Cancel": {"id": x}} for x in ids]
    actions.extend([
        {"Create": {
            "condition": "TakeProfit", "source": "Mark",
            "trigger_price": tp_raw, "quantity": {"Entire": None},
            "execution": {"Market": None},
        }},
        {"Create": {
            "condition": "StopLoss", "source": "Mark",
            "trigger_price": sl_raw, "quantity": {"Entire": None},
            "execution": {"Market": None},
        }},
    ])

    result = await asyncio.to_thread(
        perp.update_tp_sl,
        market_id=market_id,
        subaccount=subaccount,
        actions=actions,
    )
    log_line(f"{symbol} TP={tp} SL={sl} entry={entry}", "green")
    return result
'''

s = s[:start] + new_func + s[end:]

old = '''        if now - last_tpsl_check >= 10:
            await ensure_position_tp_sl(
                chain, subaccount, market_id, symbol, position, tick
            )
            last_tpsl_check = time.monotonic()
'''
new = '''        if position["quantity"] <= 0 or now - last_tpsl_check >= 10:
            await ensure_position_tp_sl(
                chain, subaccount, market_id, symbol, position, tick
            )
            last_tpsl_check = time.monotonic()
'''

if old not in s:
    raise SystemExit("TP/SL run_cycle block not found; no changes written")

s = s.replace(old, new, 1)
p.write_text(s)
print("PATCH APPLIED")
