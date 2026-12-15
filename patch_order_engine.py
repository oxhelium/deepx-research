from pathlib import Path
import re

p = Path("order_engine.py")
s = p.read_text()

pct = '''PCT_BY_SYMBOL = {
    "DOGE-USDC": D("0.00015"),
    "SUI-USDC": D("0.00015"),
    "SOL-USDC": D("0.00015"),
    "HYPE-USDC": D("0.0005"),
    "ZEC-USDC": D("0.0005"),
    "GOLD-USDC": D("0.0005"),
    "BTC-USDC": D("0.001"),
    "ETH-USDC": D("0.004"),
}
TP_SL_PCT = PCT_BY_SYMBOL
'''

# Insert the one shared percentage map.
if "PCT_BY_SYMBOL = {" not in s:
    old = "PRICE_SCALE = 10**6"
    assert s.count(old) == 1, "PRICE_SCALE location not unique"
    s = s.replace(old, old + "\n\n" + pct, 1)

# Replace maker_price's local duplicate map and lookup.
pattern = r'    pct_map = \{.*?\n    \}\n\s*pct = pct_map\.get\(symbol\)'
s, n = re.subn(
    pattern,
    '    pct = PCT_BY_SYMBOL.get(symbol)',
    s,
    count=1,
    flags=re.S,
)
assert n == 1, "Could not safely replace maker_price PCT map"

# Remove the old duplicate TP_SL_PCT map.
pattern = r'\nTP_SL_PCT = \{.*?\n\}'
s, n = re.subn(pattern, '', s, count=1, flags=re.S)
assert n == 1, "Could not safely replace old TP_SL_PCT map"

# Fix duplicated positional argument if present.
bad = '''await asyncio.to_thread(
        perp.update_tp_sl,
        perp.update_tp_sl,
        market_id=market_id,'''
good = '''await asyncio.to_thread(
        perp.update_tp_sl,
        market_id=market_id,'''
if bad in s:
    s = s.replace(bad, good, 1)
    print("Fixed duplicate update_tp_sl argument.")
else:
    print("Duplicate argument pattern not found; left call unchanged.")

p.write_text(s)
print("Shared PCT map installed.")
print("TP_SL_PCT now uses PCT_BY_SYMBOL.")
