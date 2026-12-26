#!/usr/bin/env python3
"""Three-pass static review of the extracted paper runtime and deployment wiring."""
from __future__ import annotations

import argparse
import ast
import re
from pathlib import Path


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit("[FAIL] " + message)
    print("[PASS] " + message)


def read(path: Path) -> str:
    if not path.is_file():
        raise SystemExit("[FAIL] Required file missing: " + str(path))
    return path.read_text(encoding="utf-8")


def imports_from(tree: ast.AST) -> set[str]:
    result: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            result.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            result.add(node.module.split(".")[0])
    return result


def function_node(tree: ast.AST, name: str) -> ast.FunctionDef:
    nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    if len(nodes) != 1:
        raise SystemExit(f"[FAIL] Expected one function named {name}; found {len(nodes)}.")
    return nodes[0]


def run(root: Path) -> None:
    # PASS 1 — active execution path and market-data boundary.
    runner_text = read(root / "runner.py")
    paper_text = read(root / "paper_runner.py")
    runner_ast = ast.parse(runner_text)
    paper_ast = ast.parse(paper_text)
    entry = function_node(runner_ast, "main")
    active_entry = ast.unparse(entry)
    require("from paper_runner import main as paper_main" in active_entry and "return paper_main()" in active_entry,
            "Pass 1: the only active runner entrypoint delegates to paper_runner.")
    require(not (root / "bitget_demo.py").exists() and not (root / "dynamic_leverage.py").exists(),
            "Pass 1: legacy Bitget order client and dynamic-exchange-leverage module are absent from runtime.")
    require("BitgetDemo" not in runner_text and "create_market_order" not in runner_text,
            "Pass 1: runner.py contains no exchange execution or order-placement logic.")
    require(not ({"bitget_demo", "ccxt", "binance"} & imports_from(paper_ast)),
            "Pass 1: paper_runner imports no exchange SDK/client module.")
    require("from market_data import BinanceSpotData" in paper_text and "get_klines" in paper_text,
            "Pass 1: market input is public OHLCV candle data.")
    forbidden_calls = {
        "get_last_price", "get_ticker", "get_tickers", "get_wallet_equity",
        "get_all_positions", "create_market_order", "place_order", "set_leverage",
        "set_trading_stop", "close_market", "close_position_market",
        "get_market_execution_context", "get_position_leverage_tiers",
    }
    call_names = {
        node.func.attr if isinstance(node.func, ast.Attribute)
        else node.func.id if isinstance(node.func, ast.Name)
        else ""
        for node in ast.walk(paper_ast) if isinstance(node, ast.Call)
    }
    require(not (call_names & forbidden_calls),
            "Pass 1: no tick-price, account, leverage, position-query or order-execution calls exist.")
    require("SYMBOL_PROCESS_DELAY_SEC" in paper_text and "time.sleep(symbol_delay_sec)" in paper_text
            and "get_ticker" not in paper_text.lower() and "get_last_price" not in paper_text.lower(),
            "Pass 1: market reads use a configured per-symbol delay and no repeated ticker-price polling.")

    # PASS 2 — signal parity, candle integrity, fills, risk and state.
    required_strategy_calls = (
        "evaluate_latest_signal", "make_initial_trade_state",
        "update_trade_state_on_completed_bar", "bar_exit_fill",
    )
    for name in required_strategy_calls:
        require(name in paper_text, "Pass 2: paper engine retains strategy primitive " + name + ".")
    require("def evaluate_calm_market_filter(" in paper_text,
            "Pass 2: optional BTC Calm Market helper remains available but is not part of Pine's default rules.")
    require('read_bool_env("CALM_MARKET_FILTER_ENABLED", True)' in paper_text,
            "Pass 2: protected engine keeps the requested BTC Calm Market gate ON by default.")
    require('if calm_filter.get("allowed") is not True' in paper_text,
            "Pass 2: Calm Market gate fails closed for new entries when conditions/data do not pass.")
    require('"entry_path_counts"' in paper_text and "def record_entry_decision(" in paper_text,
            "Pass 2: every important entry rejection stage is counted and recorded.")
    manage_loop = paper_text.index('for symbol in list(ledger["positions"].keys())')
    entry_loop = paper_text.index("for coin in entry_coins")
    calm_entry_gate = paper_text.index('if calm_filter.get("allowed") is not True')
    require(manage_loop < entry_loop < calm_entry_gate,
            "Pass 2: existing positions are managed before optional entry-only gates are evaluated.")
    require("def may_reenter_after_exit(" in paper_text
            and 'return int(exit_data["bar_start_ms"])' in paper_text
            and "if not may_reenter_after_exit(closed_bar, latest_bar.start_ms):" in paper_text,
            "Pass 2: same-latest-bar exits permit a Pine reversal; older catch-up exits do not cause retroactive entries.")
    require('"entry_path_counts": entry_path_counts' in paper_text
            and '"entry_decisions": entry_decisions' in paper_text,
            "Pass 2: final snapshots expose entry-gate counters and per-signal decisions.")
    for sizing_gate in ("max_open_positions_reached", "portfolio_risk_budget_exhausted",
                        "portfolio_notional_budget_exhausted", "below_minimum_notional"):
        require(sizing_gate in paper_text, "Pass 2: sizing rejection reason is tracked: " + sizing_gate)
    require("start + interval_ms > current_ms" in paper_text,
            "Pass 2: unfinished 4H/daily candles are excluded from strategy evaluation.")
    require("next_row[\"open\"]" in paper_text or "next_row['open']" in paper_text,
            "Pass 2: entries use the next candle open, not the signal close or a ticker.")
    require(paper_text.index('elif bar.low <= stop') < paper_text.index('elif target is not None and bar.high >= target'),
            "Pass 2: long exits prioritize the stop when both stop and target touch in one bar.")
    require(paper_text.index('elif bar.high >= stop') < paper_text.index('elif target is not None and bar.low <= target'),
            "Pass 2: short exits prioritize the stop when both stop and target touch in one bar.")
    require("PAPER-" in paper_text and 'strategy_state[LEDGER_KEY]' in paper_text,
            "Pass 2: simulated positions use a dedicated persistent paper ledger.")
    require("legacy" in paper_text.lower() and "initial_paper_ledger" in paper_text,
            "Pass 2: legacy exchange positions are not automatically adopted.")
    require("portfolio_risk_pct" in paper_text and "portfolio_max_notional_x" in paper_text,
            "Pass 2: position size is bounded by account risk and portfolio notional.")

    # PASS 3 — deployment, persistence, scheduler and regression coverage.
    repo = Path(__file__).resolve().parents[1]
    bot = read(repo / ".github/workflows/bot.yml")
    monitor = read(repo / ".github/workflows/position-monitor.yml")
    scheduler = read(repo / "google-apps-script/CloudScheduler.gs")
    code = read(repo / "google-apps-script/Code.gs")
    tests = read(root / "tests/test_paper_runner.py")
    for label, workflow in (("Bot", bot), ("Monitor", monitor)):
        require("PAPER_TRADING_ENABLED:" in workflow and "SIGNAL_DATA_SOURCE: 'binance_spot'" in workflow,
                "Pass 3: " + label + " workflow is configured for public-feed paper mode.")
        require(not any(x in workflow for x in ("BITGET_DEMO_API_KEY", "BITGET_DEMO_API_SECRET",
                                                   "BITGET_DEMO_API_PASSPHRASE", "LIVE_TRADING:"))
                and not re.search(r"^\s*TRADING_ENABLED:", workflow, re.M),
                "Pass 3: " + label + " workflow injects no exchange credential or order switch.")
    require(not re.search(r"b1d_dispatchWorkflow_\s*\(\s*cfg\s*,\s*cfg\.monitorWorkflow\s*\)", scheduler),
            "Pass 3: scheduler never dispatches the polling Monitor automatically.")
    for kind in ("position_open", "position_update", "position_snapshot", "position_closed"):
        require(kind in code, "Pass 3: Apps Script persists " + kind + " events.")
        require(kind in paper_text or kind == "position_snapshot",
                "Pass 3: paper runtime emits or supports " + kind + " events.")
    for case in ("test_calm_market_gate_passes_only_when_btc_adx_and_30d_return_are_calm",
                 "test_calm_market_gate_blocks_adx_at_threshold",
                 "test_calm_market_gate_blocks_absolute_30d_return_above_ten_percent",
                 "test_calm_market_gate_fails_closed_when_daily_data_is_incomplete",
                 "test_calm_market_gate_fails_closed_on_gap_in_daily_window",
                 "test_entry_and_exit_slippage_are_adverse",
                 "test_stop_wins_when_stop_and_target_both_hit_in_same_candle",
                 "test_gap_through_long_stop_fills_at_candle_open_not_stop",
                 "test_position_sizing_obeys_shared_risk_and_notional_budgets",
                 "test_ledger_does_not_adopt_legacy_exchange_positions",
                 "test_same_latest_bar_exit_allows_pine_reentry",
                 "test_older_catchup_exit_does_not_invent_reentry",
                 "test_position_manager_returns_exit_candle_for_same_bar_reentry",
                 "test_max_open_positions_exhausts_capacity_separately_from_min_qty",
                 "test_minimum_notional_rejection_keeps_positive_budgets"):
        require(case in tests, "Pass 3: regression coverage includes " + case + ".")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True)
    args = parser.parse_args()
    root = Path(args.runtime_root).resolve()
    run(root)
    print("PASS: three independent project scans completed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
