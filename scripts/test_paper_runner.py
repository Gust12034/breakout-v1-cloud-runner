from __future__ import annotations

import unittest

from paper_runner import (
    adverse_price,
    bar_exit_fill,
    evaluate_calm_market_filter,
    initial_paper_ledger,
    paper_account_snapshot,
    paper_position_size,
    remaining_stop_risk,
    to_candles,
)
from strategy import Candle, StrategyConfig
from unittest.mock import patch


class PaperExecutionTests(unittest.TestCase):
    def setUp(self):
        self.long_trade = {
            "position_id": "PAPER-BTCUSDT-Buy-1",
            "side": "Buy",
            "entry_price": 100.0,
            "qty": 1.0,
            "sl_px": 95.0,
            "trail": 97.0,
            "tp_px": 110.0,
            "tp_active": True,
        }

    def _daily_window(self, last_close: float = 102.0):
        rows = []
        for i in range(31):
            close = 100.0 if i < 30 else last_close
            rows.append(Candle(
                start_ms=i * 86_400_000,
                open=close,
                high=close * 1.01,
                low=close * 0.99,
                close=close,
                volume=1000.0,
            ))
        return rows

    def test_calm_market_gate_passes_only_when_btc_adx_and_30d_return_are_calm(self):
        candles = self._daily_window(102.0)
        with patch("paper_runner.latest_daily_adx", return_value=24.99):
            result = evaluate_calm_market_filter(candles, StrategyConfig())
        self.assertTrue(result["ready"])
        self.assertTrue(result["allowed"])
        self.assertTrue(result["adx_ok"])
        self.assertTrue(result["return_ok"])
        self.assertAlmostEqual(result["btc_abs_30d_return_pct"], 2.0)

    def test_calm_market_gate_blocks_adx_at_threshold(self):
        with patch("paper_runner.latest_daily_adx", return_value=25.0):
            result = evaluate_calm_market_filter(self._daily_window(), StrategyConfig())
        self.assertTrue(result["ready"])
        self.assertFalse(result["allowed"])
        self.assertFalse(result["adx_ok"])
        self.assertEqual(result["reason"], "BTC_daily_ADX_at_or_above_threshold")

    def test_calm_market_gate_blocks_absolute_30d_return_above_ten_percent(self):
        with patch("paper_runner.latest_daily_adx", return_value=20.0):
            result = evaluate_calm_market_filter(self._daily_window(111.0), StrategyConfig())
        self.assertTrue(result["ready"])
        self.assertFalse(result["allowed"])
        self.assertFalse(result["return_ok"])
        self.assertGreater(result["btc_abs_30d_return_pct"], 10.0)

    def test_calm_market_gate_fails_closed_when_daily_data_is_incomplete(self):
        with patch("paper_runner.latest_daily_adx", return_value=20.0):
            result = evaluate_calm_market_filter(self._daily_window()[:20], StrategyConfig())
        self.assertFalse(result["ready"])
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "insufficient_completed_BTC_daily_candles")

    def test_calm_market_gate_fails_closed_on_missing_adx(self):
        with patch("paper_runner.latest_daily_adx", return_value=None):
            result = evaluate_calm_market_filter(self._daily_window(), StrategyConfig())
        self.assertFalse(result["ready"])
        self.assertFalse(result["allowed"])

    def test_calm_market_gate_fails_closed_on_gap_in_daily_window(self):
        candles = self._daily_window()
        candles[-2] = Candle(
            start_ms=candles[-2].start_ms + 3_600_000,
            open=candles[-2].open, high=candles[-2].high, low=candles[-2].low,
            close=candles[-2].close, volume=candles[-2].volume,
        )
        with patch("paper_runner.latest_daily_adx", return_value=20.0):
            result = evaluate_calm_market_filter(candles, StrategyConfig())
        self.assertFalse(result["ready"])
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "BTC_daily_candle_gap_in_30d_window")

    def test_disabling_calm_market_gate_does_not_change_base_pine_signal_logic(self):
        result = evaluate_calm_market_filter([], StrategyConfig(), enabled=False)
        self.assertTrue(result["allowed"])
        self.assertFalse(result["enabled"])
        self.assertEqual(result["reason"], "disabled")

    def test_entry_and_exit_slippage_are_adverse(self):
        self.assertAlmostEqual(adverse_price(100.0, "Buy", 10.0, opening=True), 100.1)
        self.assertAlmostEqual(adverse_price(100.0, "Sell", 10.0, opening=True), 99.9)
        self.assertAlmostEqual(adverse_price(100.0, "Buy", 10.0, opening=False), 99.9)
        self.assertAlmostEqual(adverse_price(100.0, "Sell", 10.0, opening=False), 100.1)

    def test_stop_wins_when_stop_and_target_both_hit_in_same_candle(self):
        bar = Candle(10, 100.0, 112.0, 96.0, 105.0, 1000.0)
        result = bar_exit_fill(self.long_trade, bar, 0)
        self.assertEqual(result["reason"], "stop_loss")
        self.assertEqual(result["raw_price"], 97.0)

    def test_gap_through_long_stop_fills_at_candle_open_not_stop(self):
        bar = Candle(10, 93.0, 101.0, 92.0, 99.0, 1000.0)
        result = bar_exit_fill(self.long_trade, bar, 0)
        self.assertEqual(result["reason"], "stop_gap")
        self.assertEqual(result["raw_price"], 93.0)

    def test_short_position_stop_gap_and_target(self):
        short = {"side": "Sell", "trail": 105.0, "tp_px": 90.0, "tp_active": True}
        gap = bar_exit_fill(short, Candle(10, 108.0, 109.0, 95.0, 100.0, 100), 0)
        self.assertEqual(gap["reason"], "stop_gap")
        target = bar_exit_fill(short, Candle(20, 100.0, 103.0, 89.0, 94.0, 100), 0)
        self.assertEqual(target["reason"], "take_profit")
        self.assertEqual(target["raw_price"], 90.0)

    def test_completed_candle_filter_excludes_open_candle(self):
        raw = [
            {"start_ms": 0, "open": 100, "high": 102, "low": 99, "close": 101, "volume": 10},
            {"start_ms": 14_400_000, "open": 101, "high": 103, "low": 100, "close": 102, "volume": 11},
        ]
        rows = to_candles(raw, 14_400_000, 14_400_001)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].start_ms, 0)

    def test_ledger_does_not_adopt_legacy_exchange_positions(self):
        state = {"symbols": {"BTCUSDT": {"trade": {"position_id": "old-demo"}}}}
        ledger = initial_paper_ledger(state, 10_000.0)
        self.assertEqual(ledger["positions"], {})
        self.assertIn("symbols", state)
        self.assertEqual(state["symbols"]["BTCUSDT"]["trade"]["position_id"], "old-demo")

    def test_position_sizing_obeys_shared_risk_and_notional_budgets(self):
        settings = {
            "max_open_positions": 2,
            "portfolio_risk_pct": 4.0,
            "portfolio_max_notional_x": 2.0,
        }
        sized = paper_position_size(1000.0, {}, "Buy", 100.0, 95.0, settings, min_notional=1)
        self.assertAlmostEqual(sized["risk_budget_usdt"], 20.0)
        self.assertAlmostEqual(sized["notional_budget_usdt"], 1000.0)
        self.assertAlmostEqual(sized["qty"], 4.0)
        self.assertLessEqual(sized["estimated_stop_risk_usdt"], 20.0)
        self.assertLessEqual(sized["actual_notional_usdt"], 1000.0)

    def test_sizing_respects_remaining_portfolio_exposure(self):
        settings = {
            "max_open_positions": 2,
            "portfolio_risk_pct": 4.0,
            "portfolio_max_notional_x": 2.0,
        }
        opened = {
            "ETHUSDT": {
                "side": "Buy", "qty": 4.0, "entry_price": 100.0, "trail": 95.0, "sl_px": 95.0,
            }
        }
        sized = paper_position_size(1000.0, opened, "Buy", 100.0, 95.0, settings, min_notional=1)
        self.assertAlmostEqual(sized["risk_budget_usdt"], 20.0)
        self.assertAlmostEqual(sized["notional_budget_usdt"], 1000.0)
        self.assertAlmostEqual(sized["qty"], 4.0)

    def test_profitable_long_and_short_trailing_stops_have_no_downside_risk(self):
        long = {"side": "Buy", "qty": 2.0, "entry_price": 100.0, "trail": 110.0}
        short = {"side": "Sell", "qty": 2.0, "entry_price": 100.0, "trail": 90.0}
        self.assertEqual(remaining_stop_risk(long), 0.0)
        self.assertEqual(remaining_stop_risk(short), 0.0)

    def test_profit_locked_stop_does_not_consume_new_position_risk_budget(self):
        settings = {
            "max_open_positions": 2,
            "portfolio_risk_pct": 4.0,
            "portfolio_max_notional_x": 2.0,
        }
        opened = {
            "ETHUSDT": {
                "side": "Buy", "qty": 4.0, "entry_price": 100.0, "trail": 115.0, "sl_px": 95.0,
            }
        }
        sized = paper_position_size(1000.0, opened, "Buy", 100.0, 95.0, settings, min_notional=1)
        self.assertAlmostEqual(sized["risk_budget_usdt"], 20.0)
        self.assertAlmostEqual(sized["qty"], 4.0)

    def test_lifetime_closed_trade_count_is_not_limited_by_retained_history(self):
        ledger = {
            "initial_capital": 10000.0,
            "cash_balance": 10000.0,
            "realized_pnl": 0.0,
            "gross_realized_pnl": 0.0,
            "fees_paid": 0.0,
            "wins": 450,
            "losses": 150,
            "closed_trades": [{} for _ in range(500)],
            "closed_trade_count": 600,
            "positions": {},
        }
        account = paper_account_snapshot(ledger, {}, 0.06)
        self.assertEqual(account["closed_trades"], 600)
        self.assertAlmostEqual(account["win_rate_pct"], 75.0)

    def test_legacy_paper_ledger_migrates_closed_trade_count(self):
        state = {
            "paper_simulation": {
                "initial_capital": 10000.0,
                "cash_balance": 10000.0,
                "closed_trades": [{}, {}],
                "positions": {},
                "symbols": {},
            }
        }
        ledger = initial_paper_ledger(state, 10000.0)
        self.assertEqual(ledger["closed_trade_count"], 2)

    def test_minimum_notional_blocks_tiny_simulated_position(self):
        settings = {
            "max_open_positions": 1,
            "portfolio_risk_pct": 1.0,
            "portfolio_max_notional_x": 1.0,
        }
        sized = paper_position_size(20.0, {}, "Buy", 100.0, 90.0, settings, min_notional=5)
        self.assertEqual(sized["qty"], 0.0)


if __name__ == "__main__":
    unittest.main()
