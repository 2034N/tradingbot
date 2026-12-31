import json
import os
import tempfile
import unittest
import urllib.request
from datetime import datetime, timezone
from unittest.mock import patch

import waveomkering as bot_module


class FakeExchange:
    def __init__(self, candles=None, price=100.0, positions=None):
        self.candles = candles or []
        self.price = price
        self.positions = positions or []
        self.closed = []
        self.sl_orders = []
        self.amended = []
        self.created_orders = []
        self.fills = []
        self.order_rows = []
        self.algo_rows = []
        self.omit_algo_id = False
        self.confirm_fill = True
        self.register_algo = True
        self._order_counter = 0
        self._algo_counter = 0

    def get_xperp_instid(self, coin):
        return f"{coin}-USD_UM_XPERP"

    def fetch_ohlcv(self, inst_id, interval="1H", limit=300):
        return self.candles

    def fetch_ticker_price(self, inst_id):
        return self.price

    def fetch_usd_balance_details(self):
        return {"total": 1000.0, "avail": 1000.0, "frozen": 0.0, "ccy": "USDC"}

    def fetch_positions(self):
        return self.positions

    def set_leverage(self, inst_id, leverage, mgn_mode="isolated"):
        return {"ok": True}

    def create_market_order(self, inst_id, side, size, td_mode="isolated", leverage=None, reduce_only=False, cl_ord_id=""):
        self._order_counter += 1
        order_id = f"order-{self._order_counter}"
        self.created_orders.append({"instId": inst_id, "side": side, "size": size, "clOrdId": cl_ord_id})
        if self.confirm_fill:
            fill = {"instId": inst_id, "ordId": order_id, "side": side, "fillPx": str(self.price), "fillSz": str(size)}
            self.fills.append(fill)
            self.order_rows.append({"instId": inst_id, "ordId": order_id, "clOrdId": cl_ord_id, "side": side, "state": "filled", "avgPx": str(self.price), "accFillSz": str(size)})
            pos = size if side == "buy" else -size
            self.positions = [{"instId": inst_id, "pos": str(pos), "avgPx": str(self.price)}]
        return {"ok": True, "result": {"data": [{"ordId": order_id}]}}

    def fetch_order(self, inst_id, order_id="", cl_ord_id=""):
        for row in self.order_rows:
            if row.get("instId") != inst_id:
                continue
            if order_id and row.get("ordId") == order_id:
                return row
            if cl_ord_id and row.get("clOrdId") == cl_ord_id:
                return row
        return None

    def find_recent_fill(self, inst_id, side=None, order_id=None):
        if not order_id:
            return None
        for row in self.fills:
            if row.get("instId") == inst_id and row.get("ordId") == order_id:
                if side is None or row.get("side") == side:
                    return row
        return None

    def close_position_market(self, inst_id, mgn_mode="isolated"):
        self.closed.append(inst_id)
        self.positions = [row for row in self.positions if row.get("instId") != inst_id]
        return {"ok": True}

    def cancel_algo(self, inst_id, algo_id):
        return {"ok": True}

    def find_algo_for_inst(self, inst_id, algo_cl_ord_id=""):
        for row in self.algo_rows:
            if row.get("instId") != inst_id:
                continue
            if algo_cl_ord_id and row.get("algoClOrdId") != algo_cl_ord_id:
                continue
            return row
        return None

    def place_sl_only_algo(self, inst_id, side, size, sl_trigger_px, td_mode="isolated", algo_cl_ord_id=""):
        self._algo_counter += 1
        algo_id = f"algo-{self._algo_counter}"
        self.sl_orders.append((inst_id, side, size, sl_trigger_px, algo_cl_ord_id))
        row = {"instId": inst_id, "algoId": algo_id, "algoClOrdId": algo_cl_ord_id, "slTriggerPx": str(sl_trigger_px)}
        if self.register_algo:
            self.algo_rows.append(row)
        response_row = {} if self.omit_algo_id else {"algoId": algo_id}
        return {"ok": True, "result": {"data": [response_row]}}

    def amend_algo(self, inst_id, algo_id, new_sl, close_side):
        self.amended.append((inst_id, algo_id, new_sl, close_side))
        return {"ok": True}


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        return self.payload


class RecordingSession:
    def __init__(self, payload=None, error=None):
        self.payload = payload or {"code": "0", "data": []}
        self.error = error
        self.calls = []
        self.headers = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error:
            raise self.error
        return FakeResponse(self.payload)


def make_config(directory, **overrides):
    env = {
        "BASE_COINS": "ETH",
        "TRADING_MODE": "PAPER",
        "STATE_FILE": os.path.join(directory, "state.json"),
        "PAPER_START_USDC": "1000",
        "COOLDOWN_SEC": "0",
        "SLIPPAGE_ETH": "0.001",
        "FEE_RATE": "0.0002",
        "TRAILING_STOP_MIN_STEP_PCT": "0",
    }
    env.update(overrides)
    return bot_module.Config(env)


def make_position(side="LONG", entry=100.0, sl=95.0, atr=2.0):
    return bot_module.Position(
        coin="ETH",
        symbol="ETH-USD_UM_XPERP",
        side=side,
        entry_price=entry,
        size=10,
        sl_price=sl,
        initial_sl_price=sl,
        sl_distance_pct_at_entry=abs(entry - sl) / entry,
        atr_at_entry=atr,
        entry_time=datetime.now(timezone.utc),
        contract_size=0.001,
        tick_size=0.01,
        fee_rate=0.0002,
        slippage_pct=0.001,
    )


def candles_with_prices(prices):
    result = []
    for index, price in enumerate(prices):
        result.append(bot_module.Candle(
            ts=index * 3600000,
            open=price,
            high=price + 0.5,
            low=price - 0.5,
            close=price,
        ))
    return result


class WaveTrendTests(unittest.TestCase):
    def test_blue_gives_long_and_purple_gives_short(self):
        candles = candles_with_prices([100 + index * 0.2 for index in range(60)])
        with patch.object(bot_module, "wavetrend_compute") as compute:
            compute.return_value = (
                [1.0] * 60,
                [0.0] * 60,
                [False] * 60,
                [False] * 60,
            )
            analysis = bot_module.analyse_entry_1h(candles, cfg=make_config(tempfile.mkdtemp()))
        self.assertTrue(analysis["long_entry"])
        self.assertFalse(analysis["short_entry"])

        with patch.object(bot_module, "wavetrend_compute") as compute:
            compute.return_value = (
                [0.0] * 60,
                [1.0] * 60,
                [False] * 60,
                [False] * 60,
            )
            analysis = bot_module.analyse_entry_1h(candles, cfg=make_config(tempfile.mkdtemp()))
        self.assertFalse(analysis["long_entry"])
        self.assertTrue(analysis["short_entry"])

    def test_only_opposite_crossover_exits(self):
        long_analysis = {"ok": True, "wt_bear_reversal_now": True, "wt_bull_reversal_now": False}
        short_analysis = {"ok": True, "wt_bear_reversal_now": False, "wt_bull_reversal_now": True}
        self.assertEqual(bot_module.wavetrend_reversal_exit_side("LONG", long_analysis), "LONG")
        self.assertEqual(bot_module.wavetrend_reversal_exit_side("SHORT", short_analysis), "SHORT")
        self.assertIsNone(bot_module.wavetrend_reversal_exit_side("LONG", short_analysis))
        self.assertIsNone(bot_module.wavetrend_reversal_exit_side("SHORT", long_analysis))

    def test_no_removed_indicators_or_target_fields(self):
        self.assertFalse(hasattr(bot_module, "smc_lite_zones_compute"))
        self.assertFalse(hasattr(bot_module, "htf_stochastic_direction"))
        self.assertFalse(hasattr(bot_module.Position, "tp_price"))
        self.assertFalse(hasattr(bot_module, "compute_partial_tp_prices"))

    def test_paper_bot_opens_blue_and_closes_on_purple_reversal(self):
        directory = tempfile.mkdtemp()
        cfg = make_config(directory)
        candles = candles_with_prices([100.0] * 60)
        exchange = FakeExchange(candles=candles, price=100.0)
        bot = bot_module.TradingBot(cfg, exchange)
        blue = ([1.0] * 60, [0.0] * 60, [False] * 60, [False] * 60)
        with patch.object(bot_module, "wavetrend_compute", return_value=blue):
            bot._tick_coin("ETH")
        self.assertIsNotNone(bot.get_position("ETH"))
        purple_wt1 = [1.0] * 60
        purple_wt1[58] = -1.0
        purple = (purple_wt1, [0.0] * 60, [False] * 60, [False] * 60)
        exchange.price = 110.0
        with patch.object(bot_module, "wavetrend_compute", return_value=purple):
            bot._tick_coin("ETH")
        self.assertIsNone(bot.get_position("ETH"))
        self.assertEqual(bot.closed_trades[-1].exit_reason, "WT_REVERSAL")
        self.assertGreater(bot.closed_trades[-1].realized_pnl, 0.0)


class StopLossTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.cfg = make_config(self.directory)
        self.exchange = FakeExchange()
        self.bot = bot_module.TradingBot(self.cfg, self.exchange)

    def test_break_even_includes_costs_for_long_and_short(self):
        long_sl, long_changed = bot_module.compute_breakeven_sl(100, 95, "LONG", "ETH", self.cfg)
        short_sl, short_changed = bot_module.compute_breakeven_sl(100, 105, "SHORT", "ETH", self.cfg)
        self.assertTrue(long_changed)
        self.assertTrue(short_changed)
        self.assertGreater(long_sl, 100)
        self.assertLess(short_sl, 100)
        expected_buffer = bot_module.get_be_sl_cost_buffer_pct("ETH", self.cfg)
        self.assertAlmostEqual(long_sl, 100 * (1 + expected_buffer), places=2)
        self.assertAlmostEqual(short_sl, 100 * (1 - expected_buffer), places=2)

    def test_break_even_is_not_weakened(self):
        old_sl = 102.0
        new_sl, changed = bot_module.compute_breakeven_sl(100, old_sl, "LONG", "ETH", self.cfg)
        self.assertFalse(changed)
        self.assertEqual(new_sl, old_sl)
        old_short_sl = 98.0
        new_short_sl, changed = bot_module.compute_breakeven_sl(100, old_short_sl, "SHORT", "ETH", self.cfg)
        self.assertFalse(changed)
        self.assertEqual(new_short_sl, old_short_sl)

    def test_long_be_and_trailing_move_only_up(self):
        position = make_position("LONG", 100, 95, 2)
        self.bot.positions.append(position)
        self.bot._ensure_breakeven_sl_locked(position, 101)
        self.assertTrue(position.be_sl_applied)
        self.assertGreater(position.sl_price, 100)
        self.bot._update_trailing_stop_locked(position, 110)
        trailing_sl = position.sl_price
        self.assertTrue(position.trailing_active)
        self.bot._update_trailing_stop_locked(position, 105)
        self.assertEqual(position.sl_price, trailing_sl)

    def test_short_be_and_trailing_move_only_down(self):
        position = make_position("SHORT", 100, 105, 2)
        self.bot.positions.append(position)
        self.bot._ensure_breakeven_sl_locked(position, 99)
        self.assertTrue(position.be_sl_applied)
        self.assertLess(position.sl_price, 100)
        self.bot._update_trailing_stop_locked(position, 90)
        trailing_sl = position.sl_price
        self.assertTrue(position.trailing_active)
        self.bot._update_trailing_stop_locked(position, 95)
        self.assertEqual(position.sl_price, trailing_sl)

    def test_paper_reversal_closes_and_realizes_pnl(self):
        position = make_position("LONG", 100, 95, 2)
        self.bot.positions.append(position)
        self.bot.last_tick_status["ETH"] = {"bar_ts": "123"}
        before = self.bot.paper_balance
        self.assertTrue(self.bot._close_position_locked(position, 110, "WT_REVERSAL"))
        self.assertEqual(self.bot.positions, [])
        self.assertEqual(self.bot.closed_trades[0].exit_reason, "WT_REVERSAL")
        self.assertGreater(self.bot.paper_balance, before)
        self.assertEqual(self.bot._last_exit_bar["ETH"], "123")

    def test_state_mode_is_isolated(self):
        state_path = self.cfg.STATE_FILE
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump({"mode": "PAPER", "positions": [bot_module.serialize_position(make_position())]}, handle)
        live_cfg = make_config(self.directory, TRADING_MODE="LIVE", ALLOW_LIVE="true", OKX_API_KEY="key", OKX_API_SECRET="secret", OKX_API_PASSPHRASE="pass")
        live_bot = bot_module.TradingBot(live_cfg, self.exchange)
        self.assertEqual(live_bot.positions, [])

    def test_state_restores_exit_bar_and_current_atr(self):
        position = make_position()
        position.atr_current = 4.0
        self.bot.positions.append(position)
        self.bot._last_exit_bar["ETH"] = "123"
        self.bot.save_state()
        restored = bot_module.TradingBot(self.cfg, FakeExchange())
        self.assertEqual(restored._last_exit_bar["ETH"], "123")
        self.assertEqual(restored.positions[0].atr_current, 4.0)

    def test_trailing_uses_current_atr(self):
        position = make_position("LONG", 100, 95, 2)
        position.atr_current = 4.0
        self.bot.positions.append(position)
        self.bot._update_trailing_stop_locked(position, 110)
        self.assertEqual(position.sl_price, 106.0)


class LiveOrderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.cfg = make_config(
            self.directory,
            TRADING_MODE="LIVE",
            ALLOW_LIVE="true",
            OKX_API_KEY="key",
            OKX_API_SECRET="secret",
            OKX_API_PASSPHRASE="pass",
            ORDER_FILL_ATTEMPTS="1",
            ORDER_FILL_POLL_SEC="0",
        )
        self.exchange = FakeExchange()
        self.bot = bot_module.TradingBot(self.cfg, self.exchange)

    def test_live_entry_uses_confirmed_fill_and_client_ids(self):
        opened = self.bot._open_position("ETH", "LONG", 100.0, 2.0, {"bar_ts": "123"})
        self.assertTrue(opened)
        position = self.bot.get_position("ETH")
        self.assertIsNotNone(position)
        self.assertEqual(position.entry_price, 100.0)
        self.assertEqual(position.okx_order_id, "order-1")
        self.assertTrue(position.okx_algo_clord_id)
        self.assertTrue(self.exchange.created_orders[0]["clOrdId"])
        self.assertEqual(self.exchange.order_rows[0]["clOrdId"], self.exchange.created_orders[0]["clOrdId"])
        self.assertEqual(self.exchange.sl_orders[0][4], position.okx_algo_clord_id)

    def test_live_entry_without_fill_is_not_booked(self):
        self.exchange.confirm_fill = False
        opened = self.bot._open_position("ETH", "LONG", 100.0, 2.0, {"bar_ts": "123"})
        self.assertFalse(opened)
        self.assertEqual(self.bot.positions, [])

    def test_missing_algo_id_is_recovered_without_duplicate(self):
        self.exchange.omit_algo_id = True
        position = make_position()
        position.okx_algo_clord_id = "client-sl"
        self.bot.positions.append(position)
        self.assertTrue(self.bot._ensure_sl_order(position))
        self.assertEqual(position.okx_algo_id, "algo-1")
        self.assertEqual(len(self.exchange.sl_orders), 1)
        self.assertTrue(self.bot._ensure_sl_order(position, 94.0))
        self.assertEqual(len(self.exchange.sl_orders), 1)
        self.assertEqual(len(self.exchange.amended), 1)

    def test_unconfirmed_algo_is_not_recreated_immediately(self):
        self.exchange.omit_algo_id = True
        self.exchange.register_algo = False
        position = make_position()
        position.okx_algo_clord_id = "client-sl"
        self.bot.positions.append(position)
        self.assertFalse(self.bot._ensure_sl_order(position))
        self.assertFalse(self.bot._ensure_sl_order(position))
        self.assertEqual(len(self.exchange.sl_orders), 1)

    def test_external_close_requires_confirmation(self):
        self.cfg.RECONCILE_EMPTY_CONFIRM = 2
        position = make_position()
        self.bot.positions.append(position)
        self.exchange.positions = []
        self.bot._refresh_okx_positions()
        self.assertEqual(len(self.bot.positions), 1)
        self.bot._refresh_okx_positions()
        self.assertEqual(self.bot.positions, [])
        self.assertEqual(self.bot.closed_trades[0].exit_reason, "RECONCILE_EXTERNAL")
        self.assertEqual(self.exchange.closed, [])

    def test_lot_size_rounds_down(self):
        self.cfg.set_dynamic_lot_size("ETH", 10.0)
        self.assertEqual(bot_module.normalize_contract_size("ETH", 19.9, self.cfg), 10.0)
        self.assertEqual(bot_module.normalize_contract_size("ETH", 9.9, self.cfg), 0.0)


class OkxRequestTests(unittest.TestCase):
    def test_post_timeout_is_not_retried_or_sent_to_fallback(self):
        cfg = make_config(
            tempfile.mkdtemp(), OKX_API_KEY="key", OKX_API_SECRET="secret",
            OKX_API_PASSPHRASE="pass", NET_REQUEST_ATTEMPTS="3", NET_RETRY_BACKOFF_SEC="0",
        )
        session = RecordingSession(error=TimeoutError("timeout"))
        exchange = bot_module.OKXExchange(cfg=cfg, session=session)
        result = exchange._private("POST", "/api/v5/trade/order", body={"instId": "ETH-USD_UM_XPERP"})
        self.assertIsNone(result)
        self.assertEqual(len(session.calls), 1)

    def test_market_order_uses_lot_size_and_client_id(self):
        cfg = make_config(
            tempfile.mkdtemp(), OKX_API_KEY="key", OKX_API_SECRET="secret",
            OKX_API_PASSPHRASE="pass",
        )
        cfg.set_dynamic_lot_size("ETH", 10.0)
        session = RecordingSession({"code": "0", "data": [{"ordId": "order-1"}]})
        exchange = bot_module.OKXExchange(cfg=cfg, session=session)
        result = exchange.create_market_order("ETH-USD_UM_XPERP", "buy", 19.9, cl_ord_id="client-1")
        self.assertTrue(result["ok"])
        body = json.loads(session.calls[0][2]["data"])
        self.assertEqual(body["sz"], "10")
        self.assertEqual(body["clOrdId"], "client-1")


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_config(tempfile.mkdtemp(), DASHBOARD_ENABLED="true")
        self.bot = bot_module.TradingBot(self.cfg, FakeExchange())
        self.server = bot_module.DashboardServer(self.bot, "127.0.0.1", 0)
        self.server.start()
        self.base_url = f"http://127.0.0.1:{self.server.port}"

    def tearDown(self):
        self.server.stop()

    def test_dashboard_serves_page_status_and_controls(self):
        with urllib.request.urlopen(self.base_url + "/", timeout=5) as response:
            page = response.read().decode("utf-8")
        self.assertIn("WaveTrend-only Bot", page)
        self.assertIn("Open Posities", page)
        self.assertIn("setInterval(refresh,3000)", page)
        with urllib.request.urlopen(self.base_url + "/api/status", timeout=5) as response:
            status = json.loads(response.read())
        self.assertEqual(status["mode"], "PAPER")
        self.assertEqual(status["coins"], ["ETH"])
        request = urllib.request.Request(
            self.base_url + "/api/control",
            data=json.dumps({"action": "toggle_auto"}).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            result = json.loads(response.read())
        self.assertTrue(result["ok"])
        self.assertFalse(self.bot.auto_trade)
        for action, expected in (("stop", True), ("start", False)):
            request = urllib.request.Request(
                self.base_url + "/api/control",
                data=json.dumps({"action": action}).encode("utf-8"),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                self.assertTrue(json.loads(response.read())["ok"])
            self.assertEqual(self.bot.paused, expected)

    def test_dashboard_manual_trade_and_leverage_validation(self):
        self.bot.ex.candles = candles_with_prices([100.0] * 60)
        blue = ([1.0] * 60, [0.0] * 60, [False] * 60, [False] * 60)
        with patch.object(bot_module, "wavetrend_compute", return_value=blue):
            result = self.bot.handle_dashboard_action({"action": "long", "coin": "ETH"})
        self.assertTrue(result["ok"])
        self.assertIsNotNone(self.bot.get_position("ETH"))
        self.assertTrue(self.bot.handle_dashboard_action({"action": "close", "coin": "ETH"})["ok"])
        self.assertIsNone(self.bot.get_position("ETH"))
        self.assertFalse(self.bot.handle_dashboard_action({"action": "leverage", "coin": "ETH", "leverage": 0})["ok"])

    def test_dashboard_rejects_non_loopback_bind(self):
        with self.assertRaises(ValueError):
            bot_module.DashboardServer(self.bot, "0.0.0.0", 0)


if __name__ == "__main__":
    unittest.main()
