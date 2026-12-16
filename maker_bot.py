import threading
import sys
import collections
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



_DASHBOARD_LOGS = collections.deque(maxlen=300)
_DASHBOARD_LOCK = threading.Lock()


class _DashboardLogCapture:
    def __init__(self, original):
        self.original = original
        self.pending = ""

    def write(self, data):
        result = self.original.write(data)
        if data:
            self.pending += str(data)
            while "\n" in self.pending:
                line, self.pending = self.pending.split("\n", 1)
                with _DASHBOARD_LOCK:
                    _DASHBOARD_LOGS.append(line.rstrip())
        return result

    def flush(self):
        return self.original.flush()

    def __getattr__(self, name):
        return getattr(self.original, name)


def _install_dashboard_log_capture():
    if not isinstance(sys.stdout, _DashboardLogCapture):
        sys.stdout = _DashboardLogCapture(sys.stdout)
    if not isinstance(sys.stderr, _DashboardLogCapture):
        sys.stderr = _DashboardLogCapture(sys.stderr)


_DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#080d1b">
<title>Jojo Automated Bot</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#080d1b;color:#edf2ff;font-family:Inter,system-ui,Arial,sans-serif}
main{max-width:1200px;margin:auto;padding:28px 20px 100px}
.hero{padding:42px 30px;border:1px solid #26385b;border-radius:25px;
background:radial-gradient(ellipse at 80% 0%,#263d78 0,transparent 48%),linear-gradient(130deg,#111d38,#101326);
box-shadow:0 20px 70px #0007}
.eyebrow{color:#8daeff;font-size:12px;letter-spacing:4px;font-weight:800}
h1{font-size:clamp(38px,8vw,76px);line-height:1.05;margin:15px 0 12px;
font-weight:900;letter-spacing:-3px;background:linear-gradient(90deg,#fff,#9dbaff);
-webkit-background-clip:text;background-clip:text;color:transparent}
.sub{color:#a9b8d7;font-size:15px}
.pills{display:flex;gap:10px;flex-wrap:wrap;margin-top:25px}
.pill{padding:9px 14px;border:1px solid #34466b;border-radius:30px;background:#172441;color:#dce7ff;font-size:12px}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:#32e6a1;margin-right:7px;box-shadow:0 0 12px #32e6a1}
.section{margin:30px 0 14px;font-size:19px;font-weight:800}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:15px}
.card{background:linear-gradient(145deg,#141f37,#101729);border:1px solid #253653;border-radius:18px;padding:21px;box-shadow:0 10px 30px #0003}
.card small{color:#8fa2c6;font-size:11px;letter-spacing:1.5px}
.value{font-size:25px;font-weight:850;margin:10px 0 5px}
.muted{color:#91a2c2;font-size:13px}
.symbol{font-size:18px;font-weight:800}
.logs{background:#080f1d;border:1px solid #263653;border-radius:18px;overflow:hidden}
.loghead{padding:16px 20px;border-bottom:1px solid #263653;display:flex;justify-content:space-between;gap:10px;align-items:center}
.live{color:#4ce6ad;font-size:12px;font-weight:800}
#logs{padding:10px 18px;max-height:480px;overflow:auto}
.entry{padding:12px 14px;margin:7px 0;border:1px solid #263653;border-left:4px solid #718096;border-radius:9px;background:#111b2d;font:12px/1.7 ui-monospace,monospace;overflow-wrap:anywhere;transition:background .2s,border-color .2s}
.entry:hover{background:#1a2942}
.entry.buy{color:#55efad;border-color:#176b50;border-left-color:#32e6a1;background:linear-gradient(90deg,#10352855,#111b2d 75%)}
.entry.sell{color:#ff858e;border-color:#783b4b;border-left-color:#ff5968;background:linear-gradient(90deg,#451b2a66,#111b2d 75%)}
.entry.error{color:#ff858e;border-color:#a52c43;border-left-color:#ff334f;background:#381725}
.entry.warning{color:#ffd477;border-color:#80602b;border-left-color:#ffbd4a;background:#302717}
.entry.info{color:#9fc5ff;border-color:#294c7c;border-left-color:#579aff}
.entry:last-child{margin-bottom:0}
.empty{color:#8192b3;padding:25px 5px;text-align:center}
footer{position:fixed;bottom:0;left:0;width:100%;overflow:hidden;
background:linear-gradient(90deg,#172b55,#263d78,#172b55);
border-top:1px solid #6688ce;padding:13px 0;white-space:nowrap}
.marquee{display:inline-block;padding-left:100%;animation:scroll 18s linear infinite;
font-weight:800;font-size:16px;color:#fff;letter-spacing:1px}
@keyframes scroll{to{transform:translateX(-100%)}}
@media(max-width:600px){main{padding:15px 12px 85px}.hero{padding:30px 20px}h1{letter-spacing:-2px}}
</style>
</head>
<body>
<main>
<section class="hero">
<div class="eyebrow">AUTOMATED TRADING SYSTEM · TESTNET</div>
<h1>Jojo Automated Bot</h1>
<div class="sub">Intelligent execution · Maker-only trading · Live activity monitor</div>
<div class="pills">
<span class="pill"><i class="dot"></i><span id="status">CONNECTING</span></span>
<span class="pill">NETWORK: DEEPX TESTNET</span>
<span class="pill" id="mode">MODE: --</span>
</div>
</section>

<div class="section">System Overview</div>
<section class="grid">
<div class="card"><small>BOT STATUS</small><div class="value" id="botstatus">Connecting...</div><div class="muted">Application health</div></div>
<div class="card"><small>TRADING MODE</small><div class="value" id="tradingmode">--</div><div class="muted">Testnet environment</div></div>
<div class="card"><small>LIVE LOG BUFFER</small><div class="value" id="logcount">0</div><div class="muted">Recent activity entries</div></div>
</section>

<div class="section">Assigned Markets</div>
<section class="grid">
<div class="card"><div class="symbol">SOL-USDC</div><div class="value">BUY</div><div class="muted">Configured opening direction</div></div>
<div class="card"><div class="symbol">HYPE-USDC</div><div class="value">BUY</div><div class="muted">Configured opening direction</div></div>
<div class="card"><div class="symbol">SUI-USDC</div><div class="value">SELL</div><div class="muted">Configured opening direction</div></div>
</section>

<div class="section">Live Activity Logs</div>
<section class="logs">
<div class="loghead"><strong>Bot Event Stream</strong><span class="live">● LIVE UPDATES</span></div>
<div id="logs"><div class="empty">Waiting for bot logs...</div></div>
</section>
</main>
<footer><div class="marquee">প্রোগ্রামিং মোঃ সাদেকুল ইসলাম</div></footer>
<script>
async function refresh(){
 try{
  const r=await fetch('/api/logs',{cache:'no-store'});
  if(!r.ok)throw Error('API unavailable');
  const d=await r.json();
  document.getElementById('status').textContent='ONLINE';
  document.getElementById('botstatus').textContent='RUNNING';
  document.getElementById('tradingmode').textContent=d.mode;
  document.getElementById('mode').textContent='MODE: '+d.mode;
  document.getElementById('logcount').textContent=d.logs.length;
  const box=document.getElementById('logs');
  box.replaceChildren();
  if(!d.logs.length){box.innerHTML='<div class="empty">No log entries yet.</div>';return;}
  d.logs.slice().reverse().forEach(line=>{
   const clean=String(line).replace(/\\x1B\\[[0-?]*[ -/]*[@-~]/g,'').trim();
   const upper=clean.toUpperCase();
   const el=document.createElement('div');
   el.className='entry';
   if(/\\bERROR\\b|\\bEXCEPTION\\b|\\bFAILED\\b|\\bTRACEBACK\\b/.test(upper)){
    el.classList.add('error');
   }else if(/\\bWARNING\\b|\\bRETRY\\b|\\bCANCEL/.test(upper)){
    el.classList.add('warning');
   }else if(/\\bSELL\\b/.test(upper)){
    el.classList.add('sell');
   }else if(/\\bBUY\\b/.test(upper)){
    el.classList.add('buy');
   }else{
    el.classList.add('info');
   }
   el.textContent=clean;
   box.appendChild(el);
  });
 }catch(e){
  document.getElementById('status').textContent='RECONNECTING';
  document.getElementById('botstatus').textContent='WAITING';
 }
}
refresh();
setInterval(refresh,2000);
</script>
</body>
</html>"""


async def _health_handler(reader, writer):
    try:
        request = await reader.readuntil(b"\r\n\r\n")
        first = request.split(b"\r\n", 1)[0].decode("latin1", "replace")
        parts = first.split()
        path = parts[1].split("?", 1)[0] if len(parts) > 1 else "/"

        if path == "/api/logs":
            with _DASHBOARD_LOCK:
                logs = list(_DASHBOARD_LOGS)
            mode = "LIVE" if os.getenv(
                "ENABLE_TESTNET_ORDERS", ""
            ).strip() == "YES" else "DRY RUN"
            body = json.dumps(
                {"status": "running", "mode": mode, "logs": logs},
                ensure_ascii=False
            ).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        elif path == "/health":
            body = b"OK\n"
            content_type = "text/plain; charset=utf-8"
        else:
            body = _DASHBOARD_HTML.encode("utf-8")
            content_type = "text/html; charset=utf-8"

        header = (
            b"HTTP/1.1 200 OK\r\n"
            + f"Content-Type: {content_type}\r\n".encode()
            + f"Content-Length: {len(body)}\r\n".encode()
            + b"Cache-Control: no-store\r\n"
            + b"Connection: close\r\n\r\n"
        )
        writer.write(header + body)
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
            continue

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
    _install_dashboard_log_capture()
    markets = load_markets()
    chain_clients = {}
    subaccount = None
    writer_started = False

    if LIVE:
        subaccount = os.getenv("TESTNET_SUBACCOUNT", "").strip()
        private_key = os.getenv("TESTNET_PRIVATE_KEY", "").strip()
        if not subaccount:
            raise ValueError("TESTNET_SUBACCOUNT environment variable is required")
        if not private_key:
            raise ValueError("TESTNET_PRIVATE_KEY environment variable is required")

        try:
            # One independent ChainClient per assigned market.
            for symbol in SYMBOLS:
                chain_clients[symbol] = dx.ChainClient(
                    net="testnet",
                    wait_for_finalized=False,
                    private_key=private_key,
                    subaccount=subaccount,
                )

            market_ids = [
                int(markets[symbol]["market_id"]) for symbol in SYMBOLS
            ]
            oe.start_writer(market_ids)
            writer_started = True

            # Recovery completes before any strategy worker starts.
            await startup_recovery(
                chain_clients[SYMBOLS[0]], markets, subaccount
            )
        except Exception:
            if writer_started:
                await oe.stop_writer()
            for client in chain_clients.values():
                close = getattr(client, "close", None)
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
            worker(
                symbol,
                markets[symbol],
                chain_clients.get(symbol),
                subaccount,
            ),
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

        if writer_started:
            await oe.stop_writer()

        for client in chain_clients.values():
            close = getattr(client, "close", None)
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
