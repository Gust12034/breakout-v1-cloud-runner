#!/usr/bin/env python3
"""Apply Pine-parity edits to decrypted paper engine/tests in ephemeral CI."""
from __future__ import annotations

import argparse
from pathlib import Path


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one match, found {count}")
    return source.replace(old, new, 1)


def patch_engine(source: str) -> str:
    calm_on = 'calm_filter_enabled = read_bool_env("CALM_MARKET_FILTER_ENABLED", True)'
    calm_off = 'calm_filter_enabled = read_bool_env("CALM_MARKET_FILTER_ENABLED", False)'
    if calm_off in source:
        source = replace_once(source, calm_off, calm_on, "Calm default")
    elif calm_on not in source:
        raise RuntimeError("Calm default: expected legacy ON or Pine-parity OFF")

    old_event = '''        if not monitor_only:
            if calm_filter.get("allowed") is True:
                events.append(event(
                    "calm_market_filter_passed",
                    "✅ فیلتر Calm Market تأیید شد؛ ورودهای جدید طبق استراتژی مجازند.",
                    calm_filter,
                ))
            else:
                events.append(event(
                    "calm_market_filter_blocked",
                    "⛔ فیلتر Calm Market ورودهای جدید را متوقف کرد؛ مدیریت پوزیشن‌های باز ادامه دارد.",
                    calm_filter,
                ))
'''
    new_event = '''        # Report Calm only after signal analysis. A closed optional gate is not
        # a blocked trade unless at least one Pine signal actually exists.
'''
    source = replace_once(source, old_event, new_event, "Premature Calm notification")
    insert_before = '        snapshot["analysis_performed"] = not monitor_only\n'
    insert_block = '''        if not monitor_only and calm_filter.get("allowed") is True:
            events.append(event(
                "calm_market_filter_passed",
                "✅ فیلتر اختیاری Calm Market تأیید شد؛ ورودهای جدید طبق استراتژی مجازند.",
                calm_filter,
            ))
        elif not monitor_only and signals:
            events.append(event(
                "calm_market_filter_blocked",
                f"⛔ فیلتر اختیاری Calm Market تعداد {len(signals)} سیگنال واقعی را مسدود کرد؛ مدیریت پوزیشن‌های باز ادامه دارد.",
                {**calm_filter, "blocked_signal_count": len(signals)},
            ))
'''
    source = replace_once(source, insert_before, insert_block + insert_before, "Signal-aware Calm notification")

    old_signature = '''def manage_paper_position(
    symbol: str, candles: list[Candle], ledger: dict[str, Any], cfg: StrategyConfig,
    slippage_bps: float, commission_pct: float, events: list[dict[str, Any]],
) -> bool:
    """Process each newly completed 4H candle; return True if a trade closed."""
'''
    new_signature = '''def manage_paper_position(
    symbol: str, candles: list[Candle], ledger: dict[str, Any], cfg: StrategyConfig,
    slippage_bps: float, commission_pct: float, events: list[dict[str, Any]],
) -> Optional[int]:
    """Process completed 4H candles; return the exit candle start if a trade closed."""
'''
    source = replace_once(source, old_signature, new_signature, "Position manager return contract")
    source = replace_once(
        source,
        '    if not isinstance(trade, dict) or not candles:\n        return False\n',
        '    if not isinstance(trade, dict) or not candles:\n        return None\n',
        "Position manager empty return",
    )
    source = replace_once(
        source,
        '            close_paper_position(ledger, symbol, trade, exit_data, commission_pct, events)\n            return True\n',
        '            close_paper_position(ledger, symbol, trade, exit_data, commission_pct, events)\n            return int(exit_data["bar_start_ms"])\n',
        "Position manager exit timestamp",
    )
    source = replace_once(
        source,
        '\n    return False\n\n\ndef main() -> int:\n',
        '\n    return None\n\n\ndef may_reenter_after_exit(exit_bar_start_ms: Optional[int], latest_bar_start_ms: int) -> bool:\n'
        '    """Mirror Pine: permit re-entry only when flat on the latest signal candle.\n\n'
        '    If a position closed on an older catch-up candle, do not invent an entry\n'
        '    without replaying all intermediate candles and orders.\n'
        '    """\n'
        '    return exit_bar_start_ms is None or int(exit_bar_start_ms) == int(latest_bar_start_ms)\n\n\n'
        'def main() -> int:\n',
        "Position manager final return and re-entry helper",
    )
    source = replace_once(
        source,
        '        # Manage existing paper positions first; one close prevents same-run re-entry.\n'
        '        closed_this_run: set[str] = set()\n',
        '        # Manage existing positions first. A same-latest-bar exit may be followed\n'
        '        # by a Pine signal at that bar close; older catch-up exits stay conservative.\n'
        '        closed_this_run: dict[str, int] = {}\n',
        "Same-bar re-entry state",
    )
    source = replace_once(
        source,
        '            if manage_paper_position(symbol, candle_map[symbol], ledger, cfg, slippage_bps, float(COMMISSION_PCT_PER_SIDE), events):\n'
        '                closed_this_run.add(symbol)\n',
        '            closed_bar = manage_paper_position(symbol, candle_map[symbol], ledger, cfg, slippage_bps, float(COMMISSION_PCT_PER_SIDE), events)\n'
        '            if closed_bar is not None:\n'
        '                closed_this_run[symbol] = int(closed_bar)\n',
        "Store exit candle timestamp",
    )
    source = replace_once(
        source,
        '                if symbol in closed_this_run or symbol in ledger["positions"]:\n                    continue\n',
        '                if symbol in ledger["positions"]:\n                    continue\n',
        "Remove blanket same-run entry block",
    )
    source = replace_once(
        source,
        '                latest_bar = candles[-1]\n                sym_state = ledger["symbols"].setdefault(symbol, {})\n',
        '                latest_bar = candles[-1]\n'
        '                closed_bar = closed_this_run.get(symbol)\n'
        '                if not may_reenter_after_exit(closed_bar, latest_bar.start_ms):\n'
        '                    blocked_count += 1\n'
        '                    events.append(event(\n'
        '                        "entry_suppressed_after_older_exit",\n'
        '                        f"ℹ️ {symbol}: خروج پوزیشن روی کندل قدیمی‌تری رخ داد؛ برای جلوگیری از ورود جبرانی، این اجرا دوباره وارد نمی‌شود.",\n'
        '                        {"symbol": symbol, "exit_bar_start_ms": closed_bar, "latest_signal_bar_start_ms": latest_bar.start_ms},\n'
        '                    ))\n'
        '                    continue\n'
        '                sym_state = ledger["symbols"].setdefault(symbol, {})\n',
        "Latest-bar re-entry condition",
    )
    source = replace_once(
        source,
        """        calm_blocked_signals = 0
""",
        """        calm_blocked_signals = 0
        entry_path_counts = {
            "existing_position": 0, "missing_candles": 0,
            "older_exit_suppression": 0, "already_processed_bar": 0,
            "signal_not_ready": 0, "no_signal": 0, "calm_market_block": 0,
            "paused_or_paper_disabled": 0, "signal_not_yet_closed": 0,
            "stale_signal": 0, "next_candle_missing": 0, "candle_gap": 0,
            "gap_invalidated": 0, "minimum_qty": 0, "opened": 0,
            "max_open_positions_reached": 0, "portfolio_risk_budget_exhausted": 0,
            "portfolio_notional_budget_exhausted": 0, "below_minimum_notional": 0,
            "max_new_entries_per_run_zero": 0,
        }
        entry_decisions: list[dict[str, Any]] = []
        entry_limit_reached = False

        def record_entry_decision(
            symbol: str, side: Optional[str], bar_start_ms: Optional[int],
            reason: str, detail: Optional[dict[str, Any]] = None,
        ) -> None:
            entry_path_counts[reason] = int(entry_path_counts.get(reason, 0)) + 1
            if len(entry_decisions) < 100:
                row = {
                    "symbol": symbol, "side": side,
                    "bar_start_ms": bar_start_ms, "decision": reason,
                }
                if isinstance(detail, dict):
                    row.update(detail)
                entry_decisions.append(row)
""",
        "Entry path counters and recorder",
    )
    entry_gate_patches = [
        (
            """                if symbol in ledger["positions"]:
                    continue
""",
            """                if symbol in ledger["positions"]:
                    record_entry_decision(symbol, None, None, "existing_position")
                    continue
""",
            "Existing-position gate",
        ),
        (
            """                if not candles:
                    continue
""",
            """                if not candles:
                    record_entry_decision(symbol, None, None, "missing_candles")
                    continue
""",
            "Missing-candle gate",
        ),
        (
            """                if not may_reenter_after_exit(closed_bar, latest_bar.start_ms):
                    blocked_count += 1
""",
            """                if not may_reenter_after_exit(closed_bar, latest_bar.start_ms):
                    blocked_count += 1
                    record_entry_decision(symbol, None, latest_bar.start_ms, "older_exit_suppression",
                                           {"exit_bar_start_ms": closed_bar})
""",
            "Older-exit gate",
        ),
        (
            """                if latest_bar.start_ms <= last_processed:
                    continue
""",
            """                if latest_bar.start_ms <= last_processed:
                    scan_side = rows_by_symbol.get(symbol, {}).get("side")
                    if scan_side:
                        record_entry_decision(symbol, scan_side, latest_bar.start_ms, "already_processed_bar",
                                               {"last_processed_bar_ms": last_processed})
                    else:
                        entry_path_counts["already_processed_bar"] += 1
                    continue
""",
            "Already-processed gate",
        ),
        (
            """                if not signal.get("ready"):
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    continue
""",
            """                if not signal.get("ready"):
                    entry_path_counts["signal_not_ready"] += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    continue
""",
            "Signal-ready gate",
        ),
        (
            """                if not side:
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
""",
            """                if not side:
                    entry_path_counts["no_signal"] += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
""",
            "No-signal gate",
        ),
        (
            """                if calm_filter.get("allowed") is not True:
                    blocked_count += 1
                    calm_blocked_signals += 1
""",
            """                if calm_filter.get("allowed") is not True:
                    blocked_count += 1
                    calm_blocked_signals += 1
                    record_entry_decision(symbol, side, latest_bar.start_ms, "calm_market_block",
                                           {"calm_reason": calm_filter.get("reason")})
""",
            "Calm block gate",
        ),
        (
            """                if paused or not paper_enabled:
                    blocked_count += 1
""",
            """                if paused or not paper_enabled:
                    blocked_count += 1
                    record_entry_decision(symbol, side, latest_bar.start_ms, "paused_or_paper_disabled",
                                           {"paused": paused, "paper_trading_enabled": paper_enabled})
""",
            "Paused/Paper gate",
        ),
        (
            """                if age < 0:
                    continue
""",
            """                if age < 0:
                    entry_path_counts["signal_not_yet_closed"] += 1
                    continue
""",
            "Signal-close timing gate",
        ),
        (
            """                if age > MAX_ENTRY_DELAY_MS:
                    blocked_count += 1
""",
            """                if age > MAX_ENTRY_DELAY_MS:
                    blocked_count += 1
                    record_entry_decision(symbol, side, latest_bar.start_ms, "stale_signal",
                                           {"age_ms": age, "max_entry_delay_ms": MAX_ENTRY_DELAY_MS})
""",
            "Stale-signal gate",
        ),
        (
            """                if not next_rows:
                    # Do not consume the signal if the next candle has not appeared yet.
                    continue
""",
            """                if not next_rows:
                    # Do not consume the signal if the next candle has not appeared yet.
                    entry_path_counts["next_candle_missing"] += 1
                    continue
""",
            "Next-candle gate",
        ),
        (
            """                if int(next_row["start_ms"]) != latest_bar.start_ms + FOUR_HOURS_MS:
                    blocked_count += 1
""",
            """                if int(next_row["start_ms"]) != latest_bar.start_ms + FOUR_HOURS_MS:
                    blocked_count += 1
                    record_entry_decision(symbol, side, latest_bar.start_ms, "candle_gap",
                                           {"next_bar_start_ms": int(next_row["start_ms"])})
""",
            "Candle-gap gate",
        ),
        (
            """                if (side == "Buy" and (fill <= stop or (cfg.exit_mode == "Fixed RR" and fill >= target))) or (
                    side == "Sell" and (fill >= stop or (cfg.exit_mode == "Fixed RR" and fill <= target))
                ):
                    blocked_count += 1
""",
            """                if (side == "Buy" and (fill <= stop or (cfg.exit_mode == "Fixed RR" and fill >= target))) or (
                    side == "Sell" and (fill >= stop or (cfg.exit_mode == "Fixed RR" and fill <= target))
                ):
                    blocked_count += 1
                    record_entry_decision(symbol, side, latest_bar.start_ms, "gap_invalidated",
                                           {"signal_close": signal["close"], "next_open": raw_open,
                                            "simulated_fill": fill, "stop": stop})
""",
            "Entry-gap gate",
        ),
        (
            """                if qty <= 0:
                    blocked_count += 1
""",
            """                if qty <= 0:
                    blocked_count += 1
                    if len(ledger["positions"]) >= int(settings["max_open_positions"]):
                        size_reason = "max_open_positions_reached"
                    elif float(sizing.get("risk_budget_usdt") or 0.0) <= 0:
                        size_reason = "portfolio_risk_budget_exhausted"
                    elif float(sizing.get("notional_budget_usdt") or 0.0) <= 0:
                        size_reason = "portfolio_notional_budget_exhausted"
                    elif float(sizing.get("actual_notional_usdt") or 0.0) < 5.0:
                        size_reason = "below_minimum_notional"
                    else:
                        size_reason = "minimum_qty"
                    record_entry_decision(symbol, side, latest_bar.start_ms, size_reason, sizing)
""",
            "Minimum-quantity gate",
        ),
        (
            """                entries_this_run += 1
                latest_prices[symbol] = raw_open
""",
            """                entries_this_run += 1
                record_entry_decision(symbol, side, latest_bar.start_ms, "opened",
                                       {"fill_bar_start_ms": int(next_row["start_ms"]),
                                        "entry_price": fill, "qty": qty, "notional": qty * fill})
                latest_prices[symbol] = raw_open
""",
            "Opened entry",
        ),
        (
            """                if entries_this_run >= int(settings["max_new_entries_per_run"]):
                    break
""",
            """                if entries_this_run >= int(settings["max_new_entries_per_run"]):
                    entry_limit_reached = True
                    break
""",
            "Per-run entry cap",
        ),
        (
            """        account = paper_account_snapshot(ledger, latest_prices, float(COMMISSION_PCT_PER_SIDE))
        diagnostics = {
""",
            """        if not monitor_only and int(settings["max_new_entries_per_run"]) == 0:
            entry_path_counts["max_new_entries_per_run_zero"] = len(signals)
        account = paper_account_snapshot(ledger, latest_prices, float(COMMISSION_PCT_PER_SIDE))
        diagnostics = {
""",
            "Zero per-run entry cap",
        ),
        (
            """            "open_positions": len(ledger["positions"]),
        }
""",
            """            "open_positions": len(ledger["positions"]),
            "entry_path_counts": entry_path_counts,
            "entry_decisions": entry_decisions,
            "max_new_entries_per_run": int(settings["max_new_entries_per_run"]),
            "entry_limit_reached": entry_limit_reached,
        }
""",
            "Persist entry-path diagnostics",
        ),
    ]
    for old_block, new_block, label in entry_gate_patches:
        source = replace_once(source, old_block, new_block, label)

    if 'read_bool_env("CALM_MARKET_FILTER_ENABLED", True)' not in source:
        raise RuntimeError("Calm Market must remain enabled by default")
    if '"entry_path_counts"' not in source or "def record_entry_decision(" not in source:
        raise RuntimeError("Entry-path diagnostics were not applied")
    if "elif not monitor_only and signals:" not in source:
        raise RuntimeError("Calm block notification not conditional on actual signals")
    if "def may_reenter_after_exit(" not in source:
        raise RuntimeError("Same-latest-bar re-entry helper missing")
    compile(source, "paper_runner.py", "exec")
    return source


def patch_tests(source: str) -> str:
    source = replace_once(
        source,
        '    initial_paper_ledger,\n    paper_account_snapshot,\n',
        '    initial_paper_ledger,\n    manage_paper_position,\n    may_reenter_after_exit,\n    paper_account_snapshot,\n',
        "Test imports",
    )
    anchor = '    def test_entry_and_exit_slippage_are_adverse(self):\n'
    tests = '''    def test_same_latest_bar_exit_allows_pine_reentry(self):
        self.assertTrue(may_reenter_after_exit(14_400_000, 14_400_000))

    def test_older_catchup_exit_does_not_invent_reentry(self):
        self.assertFalse(may_reenter_after_exit(14_400_000, 28_800_000))

    def test_position_manager_returns_exit_candle_for_same_bar_reentry(self):
        ledger = initial_paper_ledger({}, 10_000.0)
        ledger["positions"]["BTCUSDT"] = {
            "position_id": "PAPER-BTCUSDT-Buy-test", "symbol": "BTCUSDT", "side": "Buy",
            "qty": 1.0, "entry_price": 100.0, "entry_time_ms": 0,
            "sl_px": 95.0, "trail": 95.0, "tp_px": None, "tp_active": False,
            "ext": 100.0, "r_px": 5.0, "be_done": False,
            "last_management_bar_ms": 0, "entry_fee": 0.0,
        }
        candles = [
            Candle(0, 100.0, 101.0, 99.0, 100.0, 100.0),
            Candle(14_400_000, 100.0, 101.0, 94.0, 98.0, 100.0),
        ]
        closed_bar = manage_paper_position(
            "BTCUSDT", candles, ledger, StrategyConfig(), 0.0, 0.0, []
        )
        self.assertEqual(closed_bar, 14_400_000)
        self.assertNotIn("BTCUSDT", ledger["positions"])

'''
    risk_test = '''    def test_requested_6_5_percent_risk_produces_btc_and_sol_sized_positions(self):
        settings = {
            "max_open_positions": 7,
            "portfolio_risk_pct": 45.5,
            "portfolio_max_notional_x": 9.0,
        }
        btc = paper_position_size(10_000.0, {}, "Sell", 44_134.03, 46_502.52, settings)
        sol = paper_position_size(10_000.0, {}, "Sell", 55.89, 58.93, settings)
        self.assertGreater(btc["qty"], 0.0)
        self.assertGreater(sol["qty"], 0.0)
        self.assertAlmostEqual(btc["risk_budget_usdt"], 650.0)
        self.assertAlmostEqual(sol["risk_budget_usdt"], 650.0)
        self.assertGreaterEqual(btc["actual_notional_usdt"], 5.0)
        self.assertGreaterEqual(sol["actual_notional_usdt"], 5.0)

    def test_max_open_positions_exhausts_capacity_separately_from_min_qty(self):
        settings = {
            "max_open_positions": 1,
            "portfolio_risk_pct": 6.5,
            "portfolio_max_notional_x": 9.0,
        }
        existing = {"BTCUSDT": {
            "side": "Buy", "qty": 1.0, "entry_price": 100.0,
            "trail": 100.0,
        }}
        result = paper_position_size(10_000.0, existing, "Buy", 100.0, 95.0, settings)
        self.assertEqual(result["qty"], 0.0)
        self.assertEqual(result["risk_budget_usdt"], 0.0)
        self.assertEqual(result["notional_budget_usdt"], 0.0)

    def test_minimum_notional_rejection_keeps_positive_budgets(self):
        settings = {
            "max_open_positions": 7,
            "portfolio_risk_pct": 45.5,
            "portfolio_max_notional_x": 9.0,
        }
        result = paper_position_size(3.0, {}, "Buy", 100.0, 95.0, settings)
        self.assertEqual(result["qty"], 0.0)
        self.assertGreater(result["risk_budget_usdt"], 0.0)
        self.assertGreater(result["notional_budget_usdt"], 0.0)
        self.assertEqual(result["actual_notional_usdt"], 0.0)
'''
    source = replace_once(source, anchor, tests + risk_test + anchor, "Same-bar re-entry and 6.5% risk tests")
    compile(source, "test_paper_runner.py", "exec")
    return source


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--test-source", required=True, type=Path)
    args = parser.parse_args()
    engine = patch_engine(args.source.read_text(encoding="utf-8"))
    tests = patch_tests(args.test_source.read_text(encoding="utf-8"))
    args.source.write_text(engine, encoding="utf-8")
    args.test_source.write_text(tests, encoding="utf-8")
    print("[PASS] Protected engine keeps the Calm Market gate enabled by default.")
    print("[PASS] Calm block message only appears when at least one Pine signal exists.")
    print("[PASS] Same-latest-bar exit/re-entry now matches Pine; older catch-up exits remain conservative.")
    print("[PASS] Protected regression tests cover same-bar exits and 6.5% BTC/SOL position sizing.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
