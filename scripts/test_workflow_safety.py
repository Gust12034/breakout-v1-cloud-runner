#!/usr/bin/env python3
"""Verify the scheduled workflows are paper-only and contain no exchange secrets."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
BOT = (ROOT / ".github/workflows/bot.yml").read_text(encoding="utf-8")
MONITOR = (ROOT / ".github/workflows/position-monitor.yml").read_text(encoding="utf-8")
SCHEDULER = (ROOT / "google-apps-script/CloudScheduler.gs").read_text(encoding="utf-8")

def require(condition: bool, description: str) -> None:
    if not condition:
        raise SystemExit("[FAIL] " + description)
    print("[PASS] " + description)

for name, source in (("Bot", BOT), ("Position Monitor", MONITOR)):
    require("PAPER_TRADING_ENABLED:" in source, name + " exposes the internal paper-mode switch")
    if name == "Bot":
        require("CALM_MARKET_FILTER_ENABLED: 'false'" in source,
                "Bot disables the non-Pine global Calm Market gate for signal parity")
    else:
        require("CALM_MARKET_FILTER_ENABLED: ${{ vars.CALM_MARKET_FILTER_ENABLED || 'true' }}" in source,
                "manual Position Monitor retains its configurable Calm Market setting")
    require("CALM_MARKET_ADX_MAX: ${{ vars.CALM_MARKET_ADX_MAX || '25.0' }}" in source,
            name + " uses the BTC daily ADX <25 threshold by default")
    require("CALM_MARKET_MAX_ABS_30D_RETURN_PCT: ${{ vars.CALM_MARKET_MAX_ABS_30D_RETURN_PCT || '10.0' }}" in source,
            name + " uses the BTC absolute 30-day return <=10% threshold by default")
    require("SIGNAL_DATA_SOURCE: 'binance_spot'" in source, name + " uses public Binance Spot OHLCV")
    require("BITGET_DEMO_API_KEY" not in source, name + " does not receive a Bitget API key")
    require("BITGET_DEMO_API_SECRET" not in source, name + " does not receive a Bitget API secret")
    require("BITGET_DEMO_API_PASSPHRASE" not in source, name + " does not receive a Bitget passphrase")
    require("LIVE_TRADING:" not in source, name + " has no live-trading switch")
    require(not re.search(r"^\s*TRADING_ENABLED:", source, re.M), name + " has no exchange-order switch")

require("schedule:" in BOT and "cron: '20 0,4,8,12,16,20 * * *'" in BOT,
        "Bot has a 4H GitHub schedule fallback")
require("actions: read" in BOT and "Guard scheduled fallback against duplicate 4H-slot dispatch" in BOT,
        "scheduled fallback reads Actions history and avoids same-slot duplicate runs")
require("RISK_PER_POSITION_PCT: '1.0'" in BOT,
        "Bot matches the Pine default 1% per-trade risk")
require("node --check < google-apps-script/CloudScheduler.gs" in BOT,
        "Bot validates Apps Script scheduler syntax")
require("node --check < google-apps-script/CloudScheduler.gs" in (ROOT / ".github/workflows/rebuild-paper-runtime.yml").read_text(encoding="utf-8"),
        "encrypted runtime build validates Apps Script scheduler syntax")
require("--expected-mode four_hour_analysis_and_paper_execution" in BOT,
        "Bot verifies the internal paper execution report mode")
require("python scripts/verify_report.py" in BOT and "python scripts/verify_report.py" in MONITOR,
        "Bot and optional Monitor verify persisted reports")
require("python scripts/test_paper_safety.py" in (ROOT / ".github/workflows/rebuild-paper-runtime.yml").read_text(encoding="utf-8"),
        "Encrypted runtime build executes the paper-only safety scan")
require("python -m unittest discover -s tests -v" in (ROOT / ".github/workflows/rebuild-paper-runtime.yml").read_text(encoding="utf-8"),
        "Encrypted runtime build runs the offline unit test suite")
require(not re.search(r"b1d_dispatchWorkflow_\s*\(\s*cfg\s*,\s*cfg\.monitorWorkflow\s*\)", SCHEDULER),
        "Cloud Scheduler never auto-dispatches a frequent polling Monitor")
require("waiting for next 4H paper analysis" in SCHEDULER,
        "Cloud Scheduler waits between 4H analysis slots without polling market prices")
require("already_dispatched_this_slot" in SCHEDULER,
        "Apps Script scheduler recognizes a completed Bot run in the current 4H slot")

print("PASS: workflow safety checks completed.")
