#!/usr/bin/env python3
"""Replay BTC/SOL 4H Pine entries on Binance Spot candles and report Calm-gate impact.

Runs inside the GitHub build after the encrypted runtime has been decrypted.
No orders or state writes are performed.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests


def ms(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp() * 1000)


def iso(value: int) -> str:
    return datetime.fromtimestamp(value / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def fetch_klines(symbol: str, interval: str, start_ms: int, end_ms: int) -> list[list[Any]]:
    url = "https://data-api.binance.vision/api/v3/klines"
    response = requests.get(
        url,
        params={
            "symbol": symbol,
            "interval": interval,
            "startTime": start_ms,
            "endTime": end_ms,
            "limit": 1000,
        },
        timeout=30,
        headers={"User-Agent": "BreakoutV1-historical-audit/1.0"},
    )
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"Binance returned no {interval} candles for {symbol}")
    return rows


def as_candles(rows: list[list[Any]], interval_ms: int, until_ms: int):
    from strategy import Candle

    out = []
    for row in rows:
        start = int(row[0])
        if start + interval_ms > until_ms:
            continue
        out.append(Candle(
            start_ms=start,
            open=float(row[1]),
            high=float(row[2]),
            low=float(row[3]),
            close=float(row[4]),
            volume=float(row[5]),
        ))
    out.sort(key=lambda x: x.start_ms)
    dedup = {x.start_ms: x for x in out}
    return [dedup[k] for k in sorted(dedup)]


def calm_at(signal_close_ms: int, daily, cfg):
    from paper_runner import evaluate_calm_market_filter

    completed = [c for c in daily if c.start_ms + 86_400_000 <= signal_close_ms]
    return evaluate_calm_market_filter(
        completed, cfg, enabled=True, adx_max=25.0,
        max_abs_30d_return_pct=10.0, current_ms=signal_close_ms,
    )


def replay(symbol: str, candles, daily, cfg):
    from paper_runner import bar_exit_fill
    from strategy import evaluate_latest_signal, make_initial_trade_state, update_trade_state_on_completed_bar

    trades: list[dict[str, Any]] = []
    raw_candidates: list[dict[str, Any]] = []
    position = None
    pending = None

    for i, bar in enumerate(candles):
        # Pine's process_orders_on_close=false fills the prior signal at this bar's open.
        if pending is not None:
            signal = pending["signal"]
            side = str(signal["signal"])
            trade = make_initial_trade_state(
                symbol, side, signal, 1.0, float(bar.open), int(bar.start_ms)
            )
            trade.update({
                "tp_px": None,
                "tp_active": False,
                "last_management_bar_ms": int(pending["signal_bar_start_ms"]),
            })
            position = trade
            calm = pending["calm"]
            trades.append({
                "symbol": symbol,
                "side": side,
                "signal_bar_close_utc": iso(int(pending["signal_bar_start_ms"]) + 14_400_000),
                "entry_bar_open_utc": iso(int(bar.start_ms)),
                "entry_price": float(bar.open),
                "calm_allowed_at_signal": bool(calm.get("allowed")),
                "calm_reason": calm.get("reason"),
                "btc_daily_adx": calm.get("btc_daily_adx"),
                "btc_30d_return_pct": calm.get("btc_30d_return_pct"),
                "exit_bar_close_utc": None,
                "exit_reason": None,
            })
            pending = None

        if position is not None:
            exit_data = bar_exit_fill(position, bar, 0.0)
            if exit_data is not None:
                trades[-1]["exit_bar_close_utc"] = iso(int(bar.start_ms) + 14_400_000)
                trades[-1]["exit_reason"] = exit_data["reason"]
                position = None
            else:
                position = update_trade_state_on_completed_bar(candles, i, position, cfg)

        # Evaluate the signal at the close, and only submit a next-open entry if flat.
        if position is None:
            signal = evaluate_latest_signal(candles[: i + 1], None, True, cfg)
            if signal.get("ready") and signal.get("signal"):
                signal_close_ms = int(bar.start_ms) + 14_400_000
                calm = calm_at(signal_close_ms, daily, cfg)
                candidate = {
                    "symbol": symbol,
                    "side": signal["signal"],
                    "signal_bar_close_utc": iso(signal_close_ms),
                    "signal_close": signal.get("close"),
                    "volume": signal.get("volume"),
                    "volume_sma20": signal.get("volume_sma20"),
                    "upper_channel": signal.get("upper_channel"),
                    "lower_channel": signal.get("lower_channel"),
                    "atr": signal.get("atr"),
                    "risk_pct_price": signal.get("risk_pct_price"),
                    "calm_allowed": calm.get("allowed"),
                    "calm_reason": calm.get("reason"),
                    "btc_daily_adx": calm.get("btc_daily_adx"),
                    "btc_30d_return_pct": calm.get("btc_30d_return_pct"),
                }
                raw_candidates.append(candidate)
                if i + 1 < len(candles):
                    pending = {
                        "signal": signal,
                        "signal_bar_start_ms": int(bar.start_ms),
                        "calm": calm,
                    }

    return trades, raw_candidates


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True, type=Path)
    parser.add_argument("--start", default="2026-11-01T00:00:00Z")
    parser.add_argument("--end", default="2026-12-27T00:00:00Z")
    parser.add_argument("--targets", default="2026-12-15,2026-12-19,2026-12-22")
    args = parser.parse_args()
    sys.path.insert(0, str(args.runtime_root))

    from strategy import StrategyConfig

    cfg = StrategyConfig()
    start_ms = ms(args.start)
    end_ms = ms(args.end)
    daily_start_ms = start_ms - 60 * 86_400_000
    targets = set(args.targets.split(","))
    summary: dict[str, Any] = {
        "source": "Binance Spot public OHLCV",
        "timeframe": "4h",
        "pine_defaults": cfg.to_dict(),
        "target_entry_dates_utc": sorted(targets),
        "symbols": {},
    }

    daily_rows = fetch_klines("BTCUSDT", "1d", daily_start_ms, end_ms)
    daily = as_candles(daily_rows, 86_400_000, end_ms)
    for symbol in ("BTCUSDT", "SOLUSDT"):
        rows_4h = fetch_klines(symbol, "4h", start_ms, end_ms)
        candles = as_candles(rows_4h, 14_400_000, end_ms)
        trades, candidates = replay(symbol, candles, daily, cfg)
        targeted_trades = [
            t for t in trades
            if str(t["entry_bar_open_utc"])[:10] in targets
        ]
        targeted_candidates = [
            c for c in candidates
            if str(c["signal_bar_close_utc"])[:10] in targets
            or str(c["signal_bar_close_utc"])[:10] in {
                "2026-12-14", "2026-12-18", "2026-12-21"
            }
        ]
        summary["symbols"][symbol] = {
            "completed_4h_candles": len(candles),
            "completed_btc_daily_candles": len(daily),
            "pine_replay_entries_on_target_dates": targeted_trades,
            "raw_pine_candidates_near_target_dates": targeted_candidates,
            "total_replayed_entries": len(trades),
        }
        print(f"[HISTORICAL AUDIT] {symbol}: {len(candles)} completed 4H candles; {len(daily)} BTC daily candles.")
        for trade in targeted_trades:
            print("[PINE ENTRY] " + json.dumps(trade, sort_keys=True, ensure_ascii=False))
        for candidate in targeted_candidates:
            print("[PINE CANDIDATE] " + json.dumps(candidate, sort_keys=True, ensure_ascii=False))
        if not targeted_trades and not targeted_candidates:
            print(f"[PINE AUDIT] {symbol}: no Pine-default signal/entry found on or adjacent to requested dates.")

    print("[HISTORICAL AUDIT JSON] " + json.dumps(summary, sort_keys=True, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
