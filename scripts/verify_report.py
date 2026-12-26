#!/usr/bin/env python3
"""Verify the final persisted report for the internal paper-only runtime."""
from __future__ import annotations

import argparse
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def parse_utc_timestamp(value: Any) -> datetime:
    text = str(value or "").strip()
    for pattern in (
        "%Y-%m-%d %H:%M:%S UTC",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%dT%H:%M:%S.%fZ",
    ):
        try:
            return datetime.strptime(text, pattern).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError("unsupported UTC timestamp format")


def report_freshness_issue(value: Any, now: datetime | None = None) -> str | None:
    try:
        finished_at = parse_utc_timestamp(value)
    except ValueError:
        return "run_finished_at has an unsupported timestamp format"
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    age = reference - finished_at
    if age < timedelta(minutes=-2):
        return "persisted snapshot finish time is unexpectedly in the future"
    if age > timedelta(minutes=20):
        return "persisted snapshot is stale; this workflow did not persist a fresh run report"
    return None


def market_signal_rejection_counts(market: dict[str, Any]) -> dict[str, int]:
    """Count independent reasons latest completed-bar signal conditions failed."""
    counts = {
        "analysis_error": 0,
        "signal_not_ready": 0,
        "volume_filter_failed": 0,
        "stop_distance_filter_failed": 0,
        "daily_adx_filter_failed": 0,
        "symbol_not_flat": 0,
        "no_donchian_breakout": 0,
    }
    for row in market.get("results") or []:
        if not isinstance(row, dict) or row.get("analysis_status") != "ready":
            counts["analysis_error"] += 1
            continue
        signal = row.get("signal")
        if not isinstance(signal, dict) or signal.get("ready") is not True:
            counts["signal_not_ready"] += 1
            continue
        if signal.get("volume_ok") is False:
            counts["volume_filter_failed"] += 1
        if signal.get("risk_ok") is False:
            counts["stop_distance_filter_failed"] += 1
        if signal.get("adx_ok") is False:
            counts["daily_adx_filter_failed"] += 1
        if signal.get("flat") is False:
            counts["symbol_not_flat"] += 1
        close = signal.get("close")
        upper = signal.get("upper_channel")
        lower = signal.get("lower_channel")
        if finite(close) and finite(upper) and finite(lower):
            if not (float(close) > float(upper) or float(close) < float(lower)):
                counts["no_donchian_breakout"] += 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument(
        "--expected-mode",
        choices=("four_hour_analysis_and_paper_execution", "position_monitor"),
        required=True,
    )
    args = parser.parse_args()

    runtime_root = Path(args.runtime_root).resolve()
    if not runtime_root.is_dir():
        print("[VERIFY][FAIL] Decrypted runtime directory is missing.")
        return 1
    sys.path.insert(0, str(runtime_root))
    try:
        from control_plane import ControlPlane
        state = ControlPlane().get_state()
    except Exception as exc:
        print("[VERIFY][FAIL] Could not read Apps Script state (" + type(exc).__name__ + ").")
        return 1

    snapshot = state.get("snapshot") if isinstance(state, dict) else None
    if not isinstance(snapshot, dict):
        print("[VERIFY][FAIL] Apps Script returned no structured snapshot.")
        return 1

    issues: list[str] = []
    status = str(snapshot.get("run_status") or "missing")
    mode = str(snapshot.get("run_mode") or "missing")
    finished = snapshot.get("run_finished_at")
    account = snapshot.get("paper_account")
    limits = snapshot.get("portfolio_limits")
    diagnostics = snapshot.get("entry_diagnostics")
    report = snapshot.get("report_delivery")

    print(f"[VERIFY] status={status}; mode={mode}; finished={finished or 'missing'}")
    print(
        "[PAPER] enabled=" + str(snapshot.get("paper_trading_enabled")).lower() +
        "; effective_enabled=" + str(snapshot.get("effective_paper_trading_enabled")).lower() +
        "; new_entries=" + str(snapshot.get("new_entries_this_run", 0))
    )

    if mode != args.expected_mode:
        issues.append("snapshot run_mode does not match the workflow")
    if snapshot.get("mode") != "PAPER_SIMULATION":
        issues.append("snapshot does not declare PAPER_SIMULATION mode")
    if snapshot.get("trading_enabled") is not False or snapshot.get("effective_trading_enabled") is not False:
        issues.append("exchange order-entry switches must both be false")
    calm_filter = snapshot.get("calm_market_filter")
    if not isinstance(calm_filter, dict):
        issues.append("calm_market_filter diagnostics are missing")
    else:
        print(
            "[CALM] enabled=" + str(calm_filter.get("enabled")).lower() +
            "; ready=" + str(calm_filter.get("ready")).lower() +
            "; allowed=" + str(calm_filter.get("allowed")).lower() +
            "; reason=" + str(calm_filter.get("reason") or "missing") +
            "; btc_adx=" + str(calm_filter.get("btc_daily_adx", "n/a")) +
            "; btc_30d_abs_return_pct=" + str(calm_filter.get("btc_abs_30d_return_pct", "n/a"))
        )
        calm_enabled = calm_filter.get("enabled")
        calm_ready = calm_filter.get("ready")
        calm_allowed = calm_filter.get("allowed")
        if not isinstance(calm_enabled, bool) or not isinstance(calm_ready, bool) or not isinstance(calm_allowed, bool):
            issues.append("calm_market_filter enabled/ready/allowed flags are invalid")
        if calm_enabled is True and calm_ready is False and calm_allowed is not False:
            issues.append("Calm Market must fail closed when BTC daily data is incomplete")
        if calm_allowed is False and as_int(snapshot.get("new_entries_this_run", 0)) > 0:
            issues.append("new paper entries were recorded while Calm Market gate was blocking")
        if calm_allowed is False and snapshot.get("new_entries_allowed") is True:
            issues.append("new_entries_allowed is true while Calm Market gate is blocking")
    if not finished:
        issues.append("run_finished_at is missing")
    else:
        freshness_issue = report_freshness_issue(finished)
        if freshness_issue:
            issues.append(freshness_issue)
    if status != "success":
        issues.append("paper runner did not report success")

    if not isinstance(limits, dict):
        issues.append("portfolio_limits is missing")
    else:
        for key, low, high in (
            ("max_open_positions", 1, 80),
            ("max_new_entries_per_run", 0, 80),
            ("risk_per_position_pct", 0.000001, 100),
            ("portfolio_max_notional_x", 0.000001, 500),
        ):
            value = limits.get(key)
            if not finite(value) or float(value) < low or float(value) > high:
                issues.append("portfolio limit " + key + " is missing or outside its allowed range")

    entries = as_int(snapshot.get("new_entries_this_run", 0))
    max_entries = as_int(limits.get("max_new_entries_per_run")) if isinstance(limits, dict) else -1
    if entries < 0 or (max_entries >= 0 and entries > max_entries):
        issues.append("new_entries_this_run exceeds the validated per-run limit")

    if not isinstance(account, dict):
        issues.append("paper_account snapshot is missing")
    else:
        for key in ("initial_capital", "cash_balance", "equity", "realized_pnl", "unrealized_pnl", "fees_paid"):
            if not finite(account.get(key)):
                issues.append("paper_account " + key + " is missing or non-finite")
        open_count = as_int(account.get("open_positions"))
        if open_count < 0:
            issues.append("paper_account open_positions is invalid")
        if isinstance(limits, dict) and open_count > as_int(limits.get("max_open_positions")):
            issues.append("paper position count exceeds MAX_OPEN_POSITIONS")
    if not isinstance(diagnostics, dict):
        issues.append("entry_diagnostics is missing")
    else:
        print(
            "[ENTRY] raw_signals=" + str(diagnostics.get("raw_signal_count", "n/a")) +
            "; eligible=" + str(diagnostics.get("paper_eligible_signal_count", "n/a")) +
            "; blocked=" + str(diagnostics.get("blocked_signals_count", "n/a")) +
            "; calm_blocked=" + str(diagnostics.get("calm_market_blocked_signals_count", "n/a")) +
            "; opened=" + str(diagnostics.get("new_entries_this_run", "n/a")) +
            "; new_entries_allowed=" + str(snapshot.get("new_entries_allowed")).lower() +
            "; paused=" + str(snapshot.get("paused")).lower()
        )
        for key in ("raw_signal_count", "paper_eligible_signal_count", "blocked_signals_count", "new_entries_this_run"):
            if as_int(diagnostics.get(key)) < 0:
                issues.append("entry_diagnostics " + key + " is missing or invalid")
        path_counts = diagnostics.get("entry_path_counts")
        if not isinstance(path_counts, dict):
            issues.append("entry_diagnostics.entry_path_counts is missing")
        else:
            ordered_keys = (
                "existing_position", "missing_candles", "older_exit_suppression",
                "already_processed_bar", "signal_not_ready", "no_signal",
                "calm_market_block", "paused_or_paper_disabled",
                "signal_not_yet_closed", "stale_signal", "next_candle_missing",
                "candle_gap", "gap_invalidated", "minimum_qty", "opened",
                "max_open_positions_reached", "portfolio_risk_budget_exhausted",
                "portfolio_notional_budget_exhausted", "below_minimum_notional",
                "max_new_entries_per_run_zero",
            )
            print("[ENTRY PATH] " + "; ".join(
                key + "=" + str(as_int(path_counts.get(key))) for key in ordered_keys
            ) + "; max_entry_limit_reached=" + str(diagnostics.get("entry_limit_reached")).lower())
            for key, value in path_counts.items():
                if as_int(value) < 0:
                    issues.append("entry_path_counts contains a negative counter: " + str(key))
            if as_int(diagnostics.get("raw_signal_count")) > 0 and as_int(diagnostics.get("new_entries_this_run")) == 0:
                reasons = (
                    "already_processed_bar", "calm_market_block", "paused_or_paper_disabled",
                    "signal_not_yet_closed", "stale_signal", "next_candle_missing",
                    "candle_gap", "gap_invalidated", "minimum_qty", "older_exit_suppression",
                    "max_open_positions_reached", "portfolio_risk_budget_exhausted",
                    "portfolio_notional_budget_exhausted", "below_minimum_notional",
                    "existing_position",
                )
                if not any(as_int(path_counts.get(key)) > 0 for key in reasons):
                    issues.append("raw signals existed but the entry path did not explain why no position opened")
        if as_int(diagnostics.get("new_entries_this_run")) != entries:
            issues.append("entry_diagnostics new-entry count differs from the final snapshot")

    strategy_state = state.get("strategy_state") if isinstance(state, dict) else None
    ledger = strategy_state.get("paper_simulation") if isinstance(strategy_state, dict) else None
    positions = ledger.get("positions") if isinstance(ledger, dict) else None
    if not isinstance(positions, dict):
        issues.append("persisted paper_simulation.positions ledger is missing")
    elif isinstance(account, dict) and len(positions) != as_int(account.get("open_positions")):
        issues.append("paper account open-position count differs from the persisted paper ledger")

    if args.expected_mode == "position_monitor":
        if snapshot.get("analysis_performed") is not False:
            issues.append("manual Position Monitor unexpectedly reports market analysis")
        if entries != 0:
            issues.append("Position Monitor reported a new paper entry")
        if snapshot.get("effective_paper_trading_enabled") is not False:
            issues.append("Position Monitor must not allow new entries")
    else:
        if not isinstance(snapshot.get("paper_trading_enabled"), bool):
            issues.append("paper_trading_enabled flag is missing")
        if not isinstance(snapshot.get("effective_paper_trading_enabled"), bool):
            issues.append("effective_paper_trading_enabled flag is missing")
        if snapshot.get("effective_paper_trading_enabled") is True and snapshot.get("paused") is True:
            issues.append("paper entries are enabled although the system is paused")
        market = snapshot.get("market_scan")
        if not isinstance(market, dict):
            issues.append("market_scan result is missing")
        else:
            requested = as_int(market.get("requested_count"))
            analyzed = as_int(market.get("analyzed_count"))
            errors = as_int(market.get("error_count"))
            print(
                f"[MARKET] requested={requested}; analyzed={analyzed}; errors={errors}; "
                f"complete={str(market.get('complete')).lower()}; signals={len(market.get('signals') or [])}"
            )
            rejection_counts = market_signal_rejection_counts(market)
            print("[SIGNAL CONDITIONS] " + "; ".join(f"{key}={value}" for key, value in rejection_counts.items()))
            raw_signal_rows = market.get("signals") or []
            if raw_signal_rows:
                examples = [
                    str(row.get("symbol")) + ":" + str(row.get("side") or (row.get("signal") or {}).get("signal"))
                    for row in raw_signal_rows[:12] if isinstance(row, dict)
                ]
                print("[RAW SIGNALS] " + ", ".join(examples))
            if isinstance(diagnostics, dict) and as_int(diagnostics.get("raw_signal_count")) != len(raw_signal_rows):
                issues.append("entry_diagnostics raw_signal_count differs from market_scan.signals")
            if min(requested, analyzed, errors) < 0 or analyzed > requested:
                issues.append("market_scan counters are invalid")
            if snapshot.get("analysis_performed") is not True:
                issues.append("Bot run did not confirm that market analysis was performed")
            if requested < 1:
                issues.append("market_scan selected no symbols for analysis")
            if analyzed != requested or errors != 0 or market.get("complete") is not True:
                issues.append("market scan is incomplete: every selected symbol must be analyzed without errors")

    if not isinstance(report, dict):
        issues.append("report_delivery telemetry is missing; the latest Code.gs deployment is required")
    else:
        received = as_int(report.get("events_received"))
        saved = as_int(report.get("events_saved"))
        run_end_received = as_int(report.get("run_end_events_received"))
        run_end_saved = as_int(report.get("run_end_events_saved"))
        attempts = as_int(report.get("notifications_attempted"))
        errors = as_int(report.get("notification_errors"))
        telegram_status = str(report.get("notification_status") or "missing")
        request_id = str(report.get("request_id") or "")
        idempotency_protocol = str(report.get("idempotency_protocol") or "")
        print(
            f"[REPORT] received={received}; saved={saved}; run_end={run_end_saved}/{run_end_received}; "
            f"request_id_ack={'yes' if request_id else 'no'}; protocol={idempotency_protocol or 'missing'}; "
            f"[TELEGRAM] status={telegram_status}; attempted={attempts}; errors={errors}"
        )
        if received < 0 or saved != received:
            issues.append("persisted event count does not match received event count")
        if run_end_received < 1 or run_end_saved < 1:
            issues.append("run_end event was not confirmed in the saved report")
        if attempts < 0 or errors < 0 or errors > 0:
            issues.append("Telegram delivery telemetry reports invalid counters or delivery errors")
        if not request_id or idempotency_protocol != "request_id-v1":
            issues.append("deployed Apps Script did not acknowledge the idempotent request_id protocol")
        if attempts > 0 and telegram_status != "sent":
            issues.append("Telegram notification was attempted but not confirmed sent")
        if attempts == 0 and telegram_status not in {"skipped", "sent"}:
            issues.append("Telegram notification was neither sent nor explicitly skipped")

    runner_exit = as_int(os.environ.get("RUNNER_EXIT_CODE", "999"))
    print("[VERIFY] runner_exit_code=" + str(runner_exit))
    if runner_exit != 0:
        issues.append("runner.py exited with code " + str(runner_exit))

    if issues:
        for issue in issues:
            print("[VERIFY][FAIL] " + issue)
        return 1
    print("[VERIFY][PASS] Paper-only mode, portfolio ledger, event persistence and Telegram telemetry are consistent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
