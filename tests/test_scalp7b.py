import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ["OKX_API_KEY"] = ""
os.environ["OKX_API_SECRET"] = ""
os.environ["OKX_API_PASSPHRASE"] = ""

import numpy as np
import pandas as pd

import Scalp7b as bot_module


class SignatureTests(unittest.TestCase):
    def make_bot(self, ttl=3600):
        instance = object.__new__(bot_module.TradingBot)
        instance.lock = threading.RLock()
        instance.cfg = SimpleNamespace(
            ENTRY_SIGNATURE_TTL_SEC=ttl,
            COOLDOWN_SEC=300,
        )
        instance._last_entry_signature = {}
        instance._last_entry_signature_ts = {}
        instance._last_signature_skip_log = {}
        instance.last_tick_status = {}
        instance.log_lines = []
        return instance

    def test_signature_is_scoped_to_coin_direction_and_signal(self):
        instance = self.make_bot()
        instance._remember_entry_signature("ETH", "LONG", "LONG:bar-1")
        self.assertTrue(instance._entry_signature_active("ETH", "LONG", "LONG:bar-1"))
        self.assertFalse(instance._entry_signature_active("ETH", "SHORT", "LONG:bar-1"))
        self.assertFalse(instance._entry_signature_active("ETH", "LONG", "LONG:bar-2"))
        self.assertFalse(instance._entry_signature_active("SOL", "LONG", "LONG:bar-1"))

    def test_signature_expires_after_ttl(self):
        instance = self.make_bot(ttl=3600)
        instance._remember_entry_signature("ETH", "LONG", "LONG:bar-1")
        instance._last_entry_signature_ts["ETH:LONG"] = time.time() - 3601
        self.assertFalse(instance._entry_signature_active("ETH", "LONG", "LONG:bar-1"))
        self.assertNotIn("ETH:LONG", instance._last_entry_signature)

    def test_missing_timestamp_does_not_block_forever(self):
        instance = self.make_bot(ttl=3600)
        instance._last_entry_signature["ETH:LONG"] = "LONG:bar-1"
        self.assertFalse(instance._entry_signature_active("ETH", "LONG", "LONG:bar-1"))

    def test_zero_ttl_disables_time_expiry(self):
        instance = self.make_bot(ttl=0)
        instance._remember_entry_signature("ETH", "LONG", "LONG:bar-1")
        instance._last_entry_signature_ts["ETH:LONG"] = time.time() - 100000
        self.assertTrue(instance._entry_signature_active("ETH", "LONG", "LONG:bar-1"))


class EntryAnalysisTests(unittest.TestCase):
    def analyse(self, crsi, trend=1, adaptive=True, atr_value=1.0,
                last_open=100.0, last_close=105.0):
        n = 300
        index = pd.date_range("2026-01-01", periods=n, freq="5min")
        open_values = np.full(n, 100.0)
        close_values = np.full(n, 100.0)
        open_values[-2] = last_open
        close_values[-2] = last_close
        open_values[-1] = last_close
        close_values[-1] = last_close + (1.0 if trend == 1 else -1.0)
        frame = pd.DataFrame({
            "open": open_values,
            "high": close_values + 1.0,
            "low": close_values - 1.0,
            "close": close_values,
        }, index=index)
        crsi = np.asarray(crsi, dtype=float)
        crsi_series = pd.Series(crsi, index=index)
        low_band = pd.Series(np.full(n, 40.0), index=index)
        high_band = pd.Series(np.full(n, 60.0), index=index)
        fast_value = 110.0 if trend == 1 else 90.0
        clouds = {
            "ema_fast": pd.Series(fast_value, index=index),
            "ema_slow": pd.Series(100.0, index=index),
            "ema_cloud_top": pd.Series(max(fast_value, 100.0), index=index),
            "ema_cloud_bottom": pd.Series(min(fast_value, 100.0), index=index),
        }
        rsi_result = {
            "crsi_series": crsi_series,
            "crsi_low_band_series": low_band,
            "crsi_high_band_series": high_band,
            "cyclicmemory": 68,
        }
        atr = pd.Series(atr_value, index=index)
        atr_result = {
            "atr": atr,
            "atr_sl_long_series": frame["low"] - 1.5 * atr,
            "atr_sl_short_series": frame["high"] + 1.5 * atr,
            "atr_sl_mult": 1.5,
        }
        with mock.patch.object(bot_module, "ripster_ema_clouds", return_value=clouds), \
                mock.patch.object(bot_module, "rsi_cyclic_smoothed", return_value=rsi_result), \
                mock.patch.object(bot_module, "atr_stop_loss_finder", return_value=atr_result), \
                mock.patch.object(bot_module.CONFIG, "RSI_ADAPTIVE_BANDS_ENABLED", adaptive), \
                mock.patch.object(bot_module.CONFIG, "ENTRY_SIGNAL_CLOSED_BAR", True), \
                mock.patch.object(bot_module.CONFIG, "SETUP_MAX_AGE_BARS", 12), \
                mock.patch.object(bot_module.CONFIG, "RISK_REWARD", 1.5):
            return bot_module.analyse_entry_5m(frame, coin="ETH")

    def long_crsi(self):
        values = np.full(300, 50.0)
        values[290] = 40.0
        values[291] = 45.0
        return values

    def test_adaptive_lower_band_creates_long_entry(self):
        result = self.analyse(self.long_crsi())
        self.assertTrue(result["ok"])
        self.assertTrue(result["long_setup"])
        self.assertTrue(result["long_entry"])
        self.assertIsNotNone(result["signal_ts_long"])

    def test_adaptive_bands_can_be_disabled(self):
        result = self.analyse(self.long_crsi(), adaptive=False)
        self.assertTrue(result["ok"])
        self.assertFalse(result["long_setup"])
        self.assertFalse(result["long_entry"])

    def test_adaptive_upper_band_creates_short_entry(self):
        values = np.full(300, 50.0)
        values[290] = 60.0
        values[291] = 55.0
        result = self.analyse(
            values,
            trend=-1,
            last_open=105.0,
            last_close=100.0,
        )
        self.assertTrue(result["ok"])
        self.assertTrue(result["short_setup"])
        self.assertTrue(result["short_entry"])
        self.assertIsNotNone(result["signal_ts_short"])

    def test_extreme_without_recovery_does_not_enter(self):
        values = np.full(300, 50.0)
        values[-2] = 40.0
        result = self.analyse(values)
        self.assertTrue(result["ok"])
        self.assertFalse(result["long_setup"])
        self.assertFalse(result["long_entry"])

    def test_invalid_atr_invalidates_entry(self):
        result = self.analyse(self.long_crsi(), atr_value=0.0)
        self.assertTrue(result["ok"])
        self.assertFalse(result["long_entry"])
        self.assertIsNone(result["long_sl"])
        self.assertIsNone(result["long_tp"])


if __name__ == "__main__":
    unittest.main()
