#!/usr/bin/env python3
"""Static guard: active runtime must be paper-only and orderless."""
from pathlib import Path
import os
import re

ROOT = Path(__file__).resolve().parents[1]
paper_source = Path(os.environ.get("PAPER_RUNNER_SOURCE", ROOT / "scripts/paper_runner.py"))
if not paper_source.is_file():
    raise SystemExit("[FAIL] Decrypted paper source is missing from the temporary build workspace.")
PAPER = paper_source.read_text(encoding="utf-8").lower()
BOT = (ROOT / ".github/workflows/bot.yml").read_text(encoding="utf-8")
MONITOR = (ROOT / ".github/workflows/position-monitor.yml").read_text(encoding="utf-8")
SCHEDULER = (ROOT / "google-apps-script/CloudScheduler.gs").read_text(encoding="utf-8")
PATCHER = (ROOT / "scripts/rebuild_paper_runtime.py").read_text(encoding="utf-8")

forbidden_paper = (
    "bitget_demo", "create_market_order", "close_position_market", "set_leverage(",
    "set_trading_stop(", "/api/v2/mix/order/", "get_market_execution_context",
    "get_position_leverage_tiers",
)
for token in forbidden_paper:
    if token in PAPER:
        raise SystemExit("[FAIL] Paper engine contains exchange execution dependency: " + token)
if "calm_market_filter_enabled" not in PAPER or '"25.0"' not in PAPER or '"10.0"' not in PAPER:
    raise SystemExit("[FAIL] Optional BTC Calm Market thresholds are missing.")
if 'read_bool_env("calm_market_filter_enabled", true)' not in PAPER:
    raise SystemExit("[FAIL] The protected engine default must keep the requested Calm Market gate enabled.")
if '"entry_path_counts"' not in PAPER or "def record_entry_decision(" not in PAPER:
    raise SystemExit("[FAIL] Detailed entry-path diagnostics are missing from the protected engine.")
for sizing_gate in ("max_open_positions_reached", "portfolio_risk_budget_exhausted",
                    "portfolio_notional_budget_exhausted", "below_minimum_notional"):
    if sizing_gate not in PAPER:
        raise SystemExit("[FAIL] Sizing-gate diagnostics missing: " + sizing_gate)
if "elif not monitor_only and signals:" not in PAPER:
    raise SystemExit("[FAIL] Calm Market block notifications are not conditional on actual Pine signals.")
if "def may_reenter_after_exit(" not in PAPER:
    raise SystemExit("[FAIL] Paper engine does not expose Pine-compatible same-latest-bar re-entry.")
if 'return int(exit_data["bar_start_ms"])' not in PAPER:
    raise SystemExit("[FAIL] Position manager does not expose the exact exit candle.")
if "if not may_reenter_after_exit(closed_bar, latest_bar.start_ms):" not in PAPER:
    raise SystemExit("[FAIL] Re-entry guard is not limited to older catch-up exits.")
if "calm_filter.get(\"allowed\") is not true" not in PAPER:
    raise SystemExit("[FAIL] Calm Market gate is not fail-closed for new entries.")
if PAPER.find("# Manage existing paper positions first") > PAPER.find('if calm_filter.get("allowed") is not true'):
    raise SystemExit("[FAIL] Calm Market gate is applied before existing-position management.")
print("[PASS] Paper engine has no exchange execution client or order API.")
if "CALM_MARKET_FILTER_ENABLED: 'true'" not in BOT:
    raise SystemExit("[FAIL] Active Bot must keep the requested BTC Calm Market gate enabled.")
if "RISK_PER_POSITION_PCT: '6.5'" not in BOT:
    raise SystemExit("[FAIL] Active Bot must use the requested 6.5% per-position risk.")
print("[PASS] BTC Calm Market gate is enabled and per-position risk is 6.5%.")

for label, workflow in (("Bot", BOT), ("Position Monitor", MONITOR)):
    for secret in ("BITGET_DEMO_API_KEY", "BITGET_DEMO_API_SECRET", "BITGET_DEMO_API_PASSPHRASE"):
        if secret in workflow:
            raise SystemExit(f"[FAIL] {label} workflow still injects {secret}.")
    if "SIGNAL_DATA_SOURCE: 'binance_spot'" not in workflow:
        raise SystemExit(f"[FAIL] {label} workflow is not pinned to public Binance Spot OHLCV.")
    if "PAPER_TRADING_ENABLED:" not in workflow:
        raise SystemExit(f"[FAIL] {label} workflow is missing the paper-mode switch.")
    if "LIVE_TRADING:" in workflow or re.search(r"^\s*TRADING_ENABLED:", workflow, re.M):
        raise SystemExit(f"[FAIL] {label} workflow retains exchange trading switches.")
print("[PASS] Bot and Monitor workflows use only public market data and paper-mode settings.")

if "replace_runner_entrypoint" not in PATCHER or "from paper_runner import main as paper_main" not in PATCHER:
    raise SystemExit("[FAIL] Encrypted runtime patcher does not hard-route runner.py to paper mode.")
print("[PASS] Encrypted runtime build replaces the active runner entrypoint.")

if re.search(r"b1d_dispatchWorkflow_\s*\(\s*cfg\s*,\s*cfg\.monitorWorkflow\s*\)", SCHEDULER):
    raise SystemExit("[FAIL] Cloud Scheduler still automatically dispatches the polling Position Monitor.")
print("[PASS] Cloud Scheduler does not auto-dispatch a polling Position Monitor.")
