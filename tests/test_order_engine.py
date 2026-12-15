import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import order_engine as oe


class FakePerp:
    def __init__(self):
        self.active = [SimpleNamespace(market_id=8, order_id=10)]
        self.modified = None
        self.placed = None

    def place_perp_order_limit(self, **kwargs):
        self.placed = kwargs
        return SimpleNamespace(order_id=10)

    def modify_order(self, **kwargs):
        self.modified = kwargs
        self.active = [SimpleNamespace(market_id=8, order_id=11)]
        return SimpleNamespace(order_id=11, canceled_order_id=10)

    def user_active_orders(self, **kwargs):
        return self.active

    def order_info(self, **kwargs):
        oid = int(kwargs["order_id"])
        if oid == 10:
            return SimpleNamespace(size_filled=0, size_remain=500,
                                   status=0, price=100 * oe.PRICE_SCALE)
        return SimpleNamespace(size_filled=0, size_remain=0,
                               status=1, price=101 * oe.PRICE_SCALE)


class FakeChain:
    def __init__(self):
        self.perp_market = FakePerp()


class OrderEngineTests(unittest.TestCase):

    def test_open_is_post_only(self):
        async def run():
            chain = FakeChain()
            oid = await oe.place_maker(
                chain, 8, "BUY", oe.D("0.5"),
                oe.D("100"), 3, "ZEC-USDC"
            )
            self.assertEqual(oid, 10)
            self.assertEqual(chain.perp_market.placed["post_only"], 1)
            self.assertNotIn("reduce_only", chain.perp_market.placed)
            self.assertEqual(chain.perp_market.placed["size"], 500)

        asyncio.run(run())

    def test_reprice_keeps_remaining_quantity(self):
        async def run():
            chain = FakeChain()

            async def fake_wait():
                return None

            async def fake_book():
                return {oe.D("101"): 1}, {oe.D("102"): 1}

            with patch.object(oe, "wait_reprice", fake_wait):
                result, final_id = await oe.monitor_maker_order(
                    chain, "fake-user", 8, 10, "BUY",
                    fake_book, oe.D("1"), "ZEC-USDC"
                )

            self.assertEqual(result, "FILLED")
            self.assertEqual(final_id, 11)
            args = chain.perp_market.modified
            self.assertEqual(args["size"], 500)
            self.assertEqual(args["price"], oe.raw_price(oe.D("101")))
            self.assertEqual(args["post_only"], 1)
            self.assertNotIn("reduce_only", args)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main(verbosity=2)


class LifecycleTests(unittest.TestCase):

    def test_open_close_until_flat(self):
        async def run():
            chain = FakeChain()
            placed = []
            monitor_sides = []
            states = [
                ({"quantity": 0, "is_long": None}, []),
                ({"quantity": 22000, "is_long": True}, []),
                ({"quantity": 0, "is_long": None}, []),
            ]

            async def fake_clear(*args):
                return True

            async def fake_book():
                return {oe.D("100"): 1}, {oe.D("101"): 1}

            async def fake_place(chain, market_id, side, qty, price, decimals, symbol, **kwargs):
                placed.append({
                    "side": side,
                    "qty": qty,
                    "price": price,
                })
                return len(placed) + 100

            async def fake_monitor(chain, subaccount, market_id, order_id, side, get_book, tick, symbol, **kwargs):
                monitor_sides.append(side)
                return "FILLED", order_id

            async def fake_reconcile(*args):
                return states.pop(0)

            with (
                patch.object(oe, "ENABLE_TESTNET_ORDERS", True),
                patch.object(oe, "market_is_clear", fake_clear, create=True),
                patch.object(oe, "place_maker", fake_place),
                patch.object(oe, "monitor_maker_order", fake_monitor),
                patch.object(oe, "reconcile_market", fake_reconcile),
            ):
                result = await oe.run_cycle(
                    chain, "fake-user", 8, "ZEC-USDC",
                    {
                        "side": "BUY",
                        "target_usd": oe.D("2200"),
                    },
                    fake_book, 3, oe.D("1"),
                    oe.D("1"), oe.D("0.01"),
                )

            self.assertEqual(result, "CYCLE_DONE")
            self.assertEqual([x["side"] for x in placed], ["BUY", "SELL"])
            self.assertEqual(placed[0]["qty"], oe.D("22"))
            self.assertEqual(placed[1]["qty"], oe.D("22"))
            self.assertEqual(monitor_sides, ["BUY", "SELL"])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main(verbosity=2)


class RepriceVerificationTests(unittest.TestCase):
    def test_reprice_rejects_unconfirmed_modify(self):
        async def run():
            chain = FakeChain()

            async def fake_modify(*args, **kwargs):
                return SimpleNamespace(
                    order_id=11,
                    canceled_order_id=10,
                )

            with patch.object(oe, "modify_maker", fake_modify), \
                 patch.object(oe, "is_order_active", return_value=True), \
                 patch.object(oe.asyncio, "sleep", return_value=None):
                with self.assertRaisesRegex(
                    RuntimeError, "modify not confirmed"
                ):
                    await oe.reprice_order(
                        chain, "fake-user", 8, 10, "BUY",
                        {oe.D("101"): 1},
                        {oe.D("102"): 1},
                        oe.D("1"), "ZEC-USDC",
                    )

        asyncio.run(run())


class StartupRecoveryTests(unittest.TestCase):
    def test_existing_position_is_closed_without_new_open(self):
        async def run():
            chain = FakeChain()
            placed = []
            monitored = []
            states = [
                ({"quantity": 45000, "is_long": True}, []),
                ({"quantity": 0, "is_long": None}, []),
            ]

            async def fake_book():
                return {oe.D("100"): 1}, {oe.D("101"): 1}

            async def fake_place(chain, market_id, side, qty, price, decimals, symbol, **kwargs):
                placed.append((side, qty))
                return 200 + len(placed)

            async def fake_monitor(chain, subaccount, market_id, order_id, side, get_book, tick, symbol, **kwargs):
                monitored.append(side)
                return "FILLED", order_id

            async def fake_reconcile(*args):
                return states.pop(0)

            with (
                patch.object(oe, "ENABLE_TESTNET_ORDERS", True),
                patch.object(oe, "place_maker", fake_place),
                patch.object(oe, "monitor_maker_order", fake_monitor),
                patch.object(oe, "reconcile_market", fake_reconcile),
            ):
                result = await oe.run_cycle(
                    chain, "fake-user", 8, "ZEC-USDC",
                    {"side": "BUY", "target_usd": oe.D("4500")},
                    fake_book, 3, oe.D("1"),
                    oe.D("1"), oe.D("0.01"),
                )

            self.assertEqual(result, "CYCLE_DONE")
            self.assertEqual(placed, [("SELL", oe.D("45"))])
            self.assertEqual(monitored, ["SELL"])

        asyncio.run(run())


class ExistingOrderRecoveryTests(unittest.TestCase):
    def test_existing_open_order_is_monitored_without_duplicate(self):
        async def run():
            chain = FakeChain()
            active = [SimpleNamespace(market_id=8, order_id=77)]
            monitored = []
            placed = []

            async def fake_reconcile(*args):
                return {"quantity": 0, "is_long": None}, list(active)

            async def fake_read_order(*args):
                return SimpleNamespace(is_long=True)

            async def fake_monitor(*args, **kwargs):
                monitored.append(args[3:5])
                active.clear()
                return "INACTIVE", 77

            async def fake_place(*args, **kwargs):
                placed.append(args)
                return 88

            async def fake_sleep(*args, **kwargs):
                return None

            with (
                patch.object(oe, "ENABLE_TESTNET_ORDERS", True),
                patch.object(oe, "reconcile_market", fake_reconcile),
                patch.object(oe, "read_order", fake_read_order),
                patch.object(oe, "monitor_maker_order", fake_monitor),
                patch.object(oe, "place_maker", fake_place),
                patch.object(oe.asyncio, "sleep", fake_sleep),
            ):
                result = await oe.run_cycle(
                    chain, "fake-user", 8, "ZEC-USDC",
                    {"side": "BUY", "target_usd": oe.D("4500")},
                    None, 3, oe.D("1"), oe.D("1"), oe.D("0.01"),
                )

            self.assertEqual(result, "OPEN_RECONCILE_REQUIRED")
            self.assertEqual(monitored, [(77, "BUY")])
            self.assertEqual(placed, [])

        asyncio.run(run())


class StartupShortRecoveryTests(unittest.TestCase):
    def test_existing_short_position_closes_despite_buy_intent(self):
        async def run():
            states = [
                ({"quantity": 45000, "is_long": False}, []),
                ({"quantity": 0, "is_long": None}, []),
            ]
            placed = []

            async def fake_reconcile(*args):
                return states.pop(0)

            async def fake_book():
                return {oe.D("99"): oe.D("10")}, {oe.D("101"): oe.D("10")}

            async def fake_place(*args, **kwargs):
                placed.append((args, kwargs))
                return 99

            async def fake_monitor(*args, **kwargs):
                return "FILLED", args[3]

            with (
                patch.object(oe, "ENABLE_TESTNET_ORDERS", True),
                patch.object(oe, "reconcile_market", fake_reconcile),
                patch.object(oe, "maker_price", return_value=oe.D("100")),
                patch.object(oe, "place_maker", fake_place),
                patch.object(oe, "monitor_maker_order", fake_monitor),
            ):
                result = await oe.run_cycle(
                    FakeChain(), "fake-user", 8, "ZEC-USDC",
                    {"side": "BUY", "target_usd": oe.D("4500")},
                    fake_book, 3, oe.D("1"), oe.D("1"), oe.D("0.01"),
                )

            self.assertEqual(result, "CYCLE_DONE")
            self.assertEqual(len(placed), 1)
            self.assertEqual(placed[0][0][2], "BUY")
            self.assertEqual(placed[0][0][3], oe.D("45"))
            self.assertIs(placed[0][1].get("reduce_only"), True)

        asyncio.run(run())


class MultipleActiveOrdersRecoveryTests(unittest.TestCase):
    def test_multiple_active_orders_block_new_orders(self):
        async def run():
            orders = [
                SimpleNamespace(market_id=8, order_id=77),
                SimpleNamespace(market_id=8, order_id=78),
            ]
            placed = []
            monitored = []

            async def fake_reconcile(*args):
                return {"quantity": 0, "is_long": None}, orders

            async def fake_place(*args, **kwargs):
                placed.append(args)
                return 99

            async def fake_monitor(*args, **kwargs):
                monitored.append(args)
                return "INACTIVE", args[3]

            with (
                patch.object(oe, "ENABLE_TESTNET_ORDERS", True),
                patch.object(oe, "reconcile_market", fake_reconcile),
                patch.object(oe, "place_maker", fake_place),
                patch.object(oe, "monitor_maker_order", fake_monitor),
            ):
                result = await oe.run_cycle(
                    FakeChain(), "fake-user", 8, "ZEC-USDC",
                    {"side": "BUY", "target_usd": oe.D("4500")},
                    None, 3, oe.D("1"), oe.D("1"), oe.D("0.01"),
                )

            self.assertEqual(result, "RECOVERY_WAIT")
            self.assertEqual(placed, [])
            self.assertEqual(monitored, [])

        asyncio.run(run())


class OpeningRemainderRecoveryTests(unittest.TestCase):
    def test_same_direction_order_is_cancelled_before_close(self):
        async def run():
            states = [
                ({"quantity": 45000, "is_long": True},
                 [SimpleNamespace(market_id=8, order_id=77)]),
                ({"quantity": 45000, "is_long": True}, []),
                ({"quantity": 0, "is_long": None}, []),
            ]
            actions = []

            async def fake_reconcile(*args):
                return states.pop(0)

            async def fake_read_order(*args):
                return SimpleNamespace(is_long=True)

            async def fake_cancel(*args):
                actions.append("CANCEL_VERIFIED")

            async def fake_place(*args, **kwargs):
                actions.append(("PLACE", args[2], args[3]))
                return 88

            async def fake_monitor(*args, **kwargs):
                actions.append(("MONITOR", args[4]))
                return "FILLED", args[3]

            async def fake_book():
                return {oe.D("99"): oe.D("10")}, {oe.D("101"): oe.D("10")}

            with (
                patch.object(oe, "ENABLE_TESTNET_ORDERS", True),
                patch.object(oe, "reconcile_market", fake_reconcile),
                patch.object(oe, "read_order", fake_read_order),
                patch.object(oe, "cancel_and_verify", fake_cancel),
                patch.object(oe, "maker_price", return_value=oe.D("100")),
                patch.object(oe, "place_maker", fake_place),
                patch.object(oe, "monitor_maker_order", fake_monitor),
            ):
                result = await oe.run_cycle(
                    FakeChain(), "fake-user", 8, "ZEC-USDC",
                    {"side": "BUY", "target_usd": oe.D("4500")},
                    fake_book, 3, oe.D("1"), oe.D("1"), oe.D("0.01"),
                )

            self.assertEqual(result, "CYCLE_DONE")
            self.assertEqual(actions[0], "CANCEL_VERIFIED")
            self.assertEqual(actions[1], ("PLACE", "SELL", oe.D("45")))
            self.assertEqual(actions[2], ("MONITOR", "SELL"))

        asyncio.run(run())


class ExistingCloseOrderRecoveryTests(unittest.TestCase):
    def test_opposite_direction_order_is_monitored_not_duplicated(self):
        async def run():
            states = [
                ({"quantity": 45000, "is_long": True},
                 [SimpleNamespace(market_id=8, order_id=77)]),
                ({"quantity": 0, "is_long": None}, []),
            ]
            actions = []

            async def fake_reconcile(*args):
                return states.pop(0)

            async def fake_read_order(*args):
                return SimpleNamespace(is_long=False)

            async def fake_monitor(*args, **kwargs):
                actions.append(("MONITOR", args[3], args[4]))
                return "FILLED", args[3]

            async def fake_place(*args, **kwargs):
                actions.append("DUPLICATE_PLACE")
                return 88

            async def fake_cancel(*args):
                actions.append("UNEXPECTED_CANCEL")

            with (
                patch.object(oe, "ENABLE_TESTNET_ORDERS", True),
                patch.object(oe, "reconcile_market", fake_reconcile),
                patch.object(oe, "read_order", fake_read_order),
                patch.object(oe, "monitor_maker_order", fake_monitor),
                patch.object(oe, "place_maker", fake_place),
                patch.object(oe, "cancel_and_verify", fake_cancel),
            ):
                result = await oe.run_cycle(
                    FakeChain(), "fake-user", 8, "ZEC-USDC",
                    {"side": "BUY", "target_usd": oe.D("4500")},
                    None, 3, oe.D("1"), oe.D("1"), oe.D("0.01"),
                )

            self.assertEqual(result, "CYCLE_DONE")
            self.assertEqual(actions, [("MONITOR", 77, "SELL")])

        asyncio.run(run())


class TpSlVerificationTests(unittest.IsolatedAsyncioTestCase):
    class Perp:
        def __init__(self, active=None):
            self.active = list(active or [])
            self.calls = []

        def active_position_tp_sl(self, **kwargs):
            return list(self.active)

        def update_tp_sl(self, **kwargs):
            self.calls.append(kwargs)
            actions = kwargs["actions"]
            if any("Create" in action for action in actions):
                self.active = [101, 102]
            else:
                self.active = []
            return SimpleNamespace(tx_hash="test-tx")

    async def test_long_and_short_tp_sl_are_created_and_confirmed(self):
        async def no_sleep(_):
            return None

        for is_long in (True, False):
            with self.subTest(is_long=is_long):
                perp = self.Perp()
                chain = SimpleNamespace(perp_market=perp)
                entry = 1000 * oe.PRICE_SCALE
                pct = oe.TP_SL_PCT["ZEC-USDC"]

                if is_long:
                    tp = oe.raw_price(oe.D("1000") * (1 + pct))
                    sl = oe.raw_price(oe.D("1000") * (1 - pct))
                else:
                    tp = oe.raw_price(oe.D("1000") * (1 - pct))
                    sl = oe.raw_price(oe.D("1000") * (1 + pct))

                fresh = {
                    "quantity": 100,
                    "is_long": is_long,
                    "entry_price": entry,
                    "take_profit": tp,
                    "stop_loss": sl,
                }

                async def read_state(*args):
                    return fresh

                with patch.object(oe, "read_position_state", read_state), \
                     patch.object(oe.asyncio, "sleep", no_sleep):
                    await oe.ensure_position_tp_sl(
                        chain, "test-user", 8, "ZEC-USDC",
                        fresh, oe.D("0.1")
                    )

                self.assertEqual(len(perp.calls), 1)
                call = perp.calls[0]
                self.assertTrue(call["wait_for_finalized"])
                self.assertEqual(call["timeout_ms"], 30000)

                creates = [
                    action["Create"]
                    for action in call["actions"]
                    if "Create" in action
                ]
                self.assertEqual(len(creates), 2)
                self.assertEqual(
                    {x["condition"] for x in creates},
                    {"TakeProfit", "StopLoss"},
                )
                self.assertEqual(
                    {x["trigger_price"] for x in creates},
                    {tp, sl},
                )
                self.assertEqual(perp.active, [101, 102])

    async def test_flat_position_cancels_and_confirms_old_tp_sl(self):
        async def no_sleep(_):
            return None

        perp = self.Perp(active=[77, 78])
        chain = SimpleNamespace(perp_market=perp)

        with patch.object(oe.asyncio, "sleep", no_sleep):
            await oe.ensure_position_tp_sl(
                chain, "test-user", 8, "ZEC-USDC",
                {"quantity": 0, "is_long": None},
                oe.D("0.1"),
            )

        self.assertEqual(len(perp.calls), 1)
        call = perp.calls[0]
        self.assertTrue(call["wait_for_finalized"])
        self.assertEqual(
            call["actions"],
            [{"Cancel": {"id": 77}}, {"Cancel": {"id": 78}}],
        )
        self.assertEqual(perp.active, [])
