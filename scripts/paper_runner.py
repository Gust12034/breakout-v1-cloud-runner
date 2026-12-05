"""Internal 4H paper-trading engine.

The engine reads public Binance Spot candles only. It never imports an exchange
execution client, requests live tickers, or places/cancels/modifies orders.
Signal rules and completed-bar trailing logic are imported from strategy.py.
"""
from __future__ import annotations

import json
import logging
import math
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Optional

from control_plane import ControlPlane, event
from market_data import BinanceSpotData
from universe import STATIC_TOP_100
from PORTFOLIO_RISK_SETTINGS import (
    COMMISSION_PCT_PER_SIDE,
    INITIAL_CAPITAL,
    MAX_RISK_PCT,
    MIN_RISK_PCT,
    PORTFOLIO_MAX_NOTIONAL_X,
    RISK_PER_POSITION_PCT,
    get_portfolio_risk_settings,
)
from strategy import (
    Candle,
    StrategyConfig,
    adx_values,
    evaluate_latest_signal,
    make_initial_trade_state,
    update_trade_state_on_completed_bar,
)

FOUR_HOURS_MS = 4 * 60 * 60 * 1000
ONE_DAY_MS = 24 * 60 * 60 * 1000
MAX_ENTRY_DELAY_MS = 90 * 60 * 1000
LEDGER_KEY = "paper_simulation"
LOG = logging.getLogger("breakout_paper")


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_utc(value: Optional[int] = None) -> str:
    return datetime.fromtimestamp((value if value is not None else now_ms()) / 1000, timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def finite_number(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def read_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"true", "1", "yes", "on"}:
        return True
    if value in {"false", "0", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true/false")


def to_candles(raw: list[dict[str, Any]], interval_ms: int, current_ms: int) -> list[Candle]:
    """Normalize/deduplicate OHLCV rows and retain completed candles only."""
    by_start: dict[int, Candle] = {}
    for row in raw:
        start = int(row["start_ms"])
        if start + interval_ms > current_ms:
            continue
        candle = Candle(
            start_ms=start,
            open=finite_number(row["open"], "open"),
            high=finite_number(row["high"], "high"),
            low=finite_number(row["low"], "low"),
            close=finite_number(row["close"], "close"),
            volume=finite_number(row["volume"], "volume"),
        )
        if candle.low <= 0 or candle.open <= 0 or candle.high <= 0 or candle.close <= 0 or candle.volume < 0:
            raise ValueError(f"Invalid OHLCV values at candle {start}")
        if candle.low > min(candle.open, candle.close) or candle.high < max(candle.open, candle.close) or candle.low > candle.high:
            raise ValueError(f"Inconsistent OHLC range at candle {start}")
        by_start[start] = candle
    return [by_start[key] for key in sorted(by_start)]


def latest_daily_adx(candles: list[Candle], cfg: StrategyConfig) -> Optional[float]:
    values = adx_values(candles, cfg.adx_di_len, cfg.adx_smoothing)
    for value in reversed(values):
        if value is not None and math.isfinite(float(value)):
            return float(value)
    return None


def evaluate_calm_market_filter(
    daily_candles: list[Candle],
    cfg: StrategyConfig,
    *,
    enabled: bool = True,
    adx_max: float = 25.0,
    max_abs_30d_return_pct: float = 10.0,
    current_ms: Optional[int] = None,
) -> dict[str, Any]:
    """Apply the global BTC calm-market entry gate on completed daily candles only.

    The gate is intentionally separate from Pine signal generation. When enabled,
    new entries are allowed only if BTC daily ADX is strictly below adx_max and
    the absolute 30-day return is no greater than max_abs_30d_return_pct.
    Any missing/invalid input fails closed for new entries; position management
    remains independent of this decision.
    """
    adx_max = finite_number(adx_max, "CALM_MARKET_ADX_MAX")
    max_abs_30d_return_pct = finite_number(
        max_abs_30d_return_pct, "CALM_MARKET_MAX_ABS_30D_RETURN_PCT"
    )
    if adx_max <= 0 or max_abs_30d_return_pct < 0:
        raise ValueError("Calm Market thresholds must be positive (return threshold may be zero)")

    result: dict[str, Any] = {
        "enabled": bool(enabled),
        "ready": not enabled,
        "allowed": not enabled,
        "reason": "disabled" if not enabled else "not_evaluated",
        "symbol": "BTCUSDT",
        "timeframe": "1D",
        "adx_max_exclusive": adx_max,
        "max_abs_30d_return_pct": max_abs_30d_return_pct,
        "source": "last_fully_closed_BTC_daily_candles",
    }
    if not enabled:
        return result

    # 31 completed daily closes are needed for a true 30-calendar-day close-to-close return.
    minimum = max(31, cfg.adx_di_len + cfg.adx_smoothing + 2)
    if len(daily_candles) < minimum:
        result.update({
            "ready": False,
            "allowed": False,
            "reason": "insufficient_completed_BTC_daily_candles",
            "required_daily_candles": minimum,
            "available_daily_candles": len(daily_candles),
        })
        return result
    last_31 = daily_candles[-31:]
    if any(
        last_31[i].start_ms - last_31[i - 1].start_ms != ONE_DAY_MS
        for i in range(1, len(last_31))
    ):
        result.update({
            "ready": False,
            "allowed": False,
            "reason": "BTC_daily_candle_gap_in_30d_window",
        })
        return result
    if current_ms is not None:
        latest_completed_close_ms = daily_candles[-1].start_ms + ONE_DAY_MS
        if current_ms - latest_completed_close_ms > 2 * ONE_DAY_MS:
            result.update({
                "ready": False,
                "allowed": False,
                "reason": "BTC_daily_data_stale",
                "last_completed_daily_close_ms": latest_completed_close_ms,
            })
            return result

    adx = latest_daily_adx(daily_candles, cfg)
    last_close = finite_number(daily_candles[-1].close, "BTC latest daily close")
    reference_close = finite_number(daily_candles[-31].close, "BTC 30-day reference close")
    if adx is None or not math.isfinite(float(adx)) or last_close <= 0 or reference_close <= 0:
        result.update({
            "ready": False,
            "allowed": False,
            "reason": "invalid_BTC_daily_ADX_or_30d_return_input",
        })
        return result

    return_pct = (last_close / reference_close - 1.0) * 100.0
    if not math.isfinite(return_pct):
        result.update({
            "ready": False,
            "allowed": False,
            "reason": "non_finite_BTC_30d_return",
        })
        return result

    adx_ok = float(adx) < adx_max
    return_ok = abs(return_pct) <= max_abs_30d_return_pct
    allowed = adx_ok and return_ok
    result.update({
        "ready": True,
        "allowed": allowed,
        "reason": "passed" if allowed else (
            "BTC_daily_ADX_at_or_above_threshold" if not adx_ok else "BTC_abs_30d_return_above_threshold"
        ),
        "btc_daily_adx": float(adx),
        "btc_30d_return_pct": return_pct,
        "btc_abs_30d_return_pct": abs(return_pct),
        "adx_ok": adx_ok,
        "return_ok": return_ok,
        "last_completed_daily_bar_start_ms": daily_candles[-1].start_ms,
    })
    return result


def adverse_price(price: float, side: str, slippage_bps: float, *, opening: bool) -> float:
    """Apply adverse execution slippage; side is the position direction."""
    rate = slippage_bps / 10_000.0
    if side == "Buy":
        return price * (1.0 + rate if opening else 1.0 - rate)
    if side == "Sell":
        return price * (1.0 - rate if opening else 1.0 + rate)
    raise ValueError("side must be Buy or Sell")


def bar_exit_fill(
    trade: dict[str, Any], bar: Candle, slippage_bps: float
) -> Optional[dict[str, Any]]:
    """Conservative OHLC exit model; stop wins when both stop and target hit."""
    side = str(trade["side"])
    stop = finite_number(trade.get("trail", trade.get("sl_px")), "trade stop")
    target_raw = trade.get("tp_px") if trade.get("tp_active") else None
    target = finite_number(target_raw, "trade target") if target_raw not in (None, 0, "") else None
    raw_fill: Optional[float] = None
    reason: Optional[str] = None

    if side == "Buy":
        if bar.open <= stop:
            raw_fill, reason = bar.open, "stop_gap"
        elif bar.low <= stop:
            raw_fill, reason = stop, "stop_loss"
        elif target is not None and bar.high >= target:
            raw_fill, reason = target, "take_profit"
    elif side == "Sell":
        if bar.open >= stop:
            raw_fill, reason = bar.open, "stop_gap"
        elif bar.high >= stop:
            raw_fill, reason = stop, "stop_loss"
        elif target is not None and bar.low <= target:
            raw_fill, reason = target, "take_profit"
    else:
        raise ValueError(f"Unsupported position side: {side}")

    if raw_fill is None or reason is None:
        return None
    return {
        "raw_price": raw_fill,
        "fill_price": adverse_price(raw_fill, side, slippage_bps, opening=False),
        "reason": reason,
        "bar_start_ms": bar.start_ms,
    }


def remaining_stop_risk(trade: dict[str, Any]) -> float:
    """Return only the loss still exposed between entry and current protective stop."""
    side = str(trade.get("side") or "")
    qty = finite_number(trade.get("qty", 0.0), "position qty")
    entry = finite_number(trade.get("entry_price", 0.0), "position entry")
    stop = finite_number(trade.get("trail", trade.get("sl_px", 0.0)), "position stop")
    if qty < 0 or entry <= 0 or stop <= 0:
        raise ValueError("Saved paper position has invalid quantity, entry or stop")
    if side == "Buy":
        distance = max(0.0, entry - stop)
    elif side == "Sell":
        distance = max(0.0, stop - entry)
    else:
        raise ValueError("Saved paper position side must be Buy or Sell")
    return qty * distance


def paper_position_size(
    equity: float,
    open_positions: dict[str, dict[str, Any]],
    side: str,
    entry_price: float,
    stop_price: float,
    settings: dict[str, Any],
    min_notional: float = 5.0,
) -> dict[str, float]:
    """Size a paper position within remaining account risk and notional budgets."""
    equity = finite_number(equity, "equity")
    entry_price = finite_number(entry_price, "entry_price")
    stop_price = finite_number(stop_price, "stop_price")
    if equity <= 0 or entry_price <= 0 or stop_price <= 0 or entry_price == stop_price:
        raise ValueError("Equity, entry and stop must be positive with non-zero risk distance")

    max_positions = int(settings["max_open_positions"])
    open_count = len(open_positions)
    remaining_slots = max_positions - open_count
    if remaining_slots <= 0:
        return {"qty": 0.0, "risk_budget_usdt": 0.0, "notional_budget_usdt": 0.0}

    total_risk = equity * float(settings["portfolio_risk_pct"]) / 100.0
    used_risk = sum(remaining_stop_risk(p) for p in open_positions.values())
    total_notional = equity * float(settings["portfolio_max_notional_x"])
    used_notional = sum(float(p.get("qty", 0.0)) * float(p.get("entry_price", 0.0)) for p in open_positions.values())
    risk_budget = min(total_risk / max_positions, max(0.0, total_risk - used_risk) / remaining_slots)
    notional_budget = min(total_notional / max_positions, max(0.0, total_notional - used_notional) / remaining_slots)
    risk_distance = abs(entry_price - stop_price)
    qty = min(risk_budget / risk_distance, notional_budget / entry_price)
    qty = math.floor(max(0.0, qty) * 100_000_000) / 100_000_000
    notional = qty * entry_price
    if notional < min_notional:
        qty = 0.0
        notional = 0.0
    return {
        "qty": qty,
        "risk_budget_usdt": risk_budget,
        "notional_budget_usdt": notional_budget,
        "actual_notional_usdt": notional,
        "estimated_stop_risk_usdt": qty * risk_distance,
    }


def initial_paper_ledger(strategy_state: dict[str, Any], initial_capital: float) -> dict[str, Any]:
    """Initialize a dedicated paper ledger without adopting any legacy Demo trade."""
    ledger = strategy_state.get(LEDGER_KEY)
    if not isinstance(ledger, dict):
        ledger = {
            "schema_version": 1,
            "initial_capital": initial_capital,
            "cash_balance": initial_capital,
            "realized_pnl": 0.0,
            "gross_realized_pnl": 0.0,
            "fees_paid": 0.0,
            "wins": 0,
            "losses": 0,
            "closed_trades": [],
            "positions": {},
            "symbols": {},
            "created_at": iso_utc(),
        }
        strategy_state[LEDGER_KEY] = ledger
    ledger.setdefault("schema_version", 1)
    ledger.setdefault("initial_capital", initial_capital)
    ledger.setdefault("cash_balance", float(ledger["initial_capital"]))
    ledger.setdefault("realized_pnl", 0.0)
    ledger.setdefault("gross_realized_pnl", 0.0)
    ledger.setdefault("fees_paid", 0.0)
    ledger.setdefault("wins", 0)
    ledger.setdefault("losses", 0)
    ledger.setdefault("closed_trades", [])
    ledger.setdefault("closed_trade_count", len(ledger["closed_trades"]))
    ledger.setdefault("positions", {})
    ledger.setdefault("symbols", {})
    if not isinstance(ledger["positions"], dict) or not isinstance(ledger["symbols"], dict):
        raise ValueError("Saved paper ledger positions/symbols are malformed; refusing to overwrite the ledger")
    if not isinstance(ledger["closed_trades"], list):
        raise ValueError("Saved paper ledger closed_trades is malformed")
    try:
        ledger["closed_trade_count"] = int(ledger["closed_trade_count"])
    except (TypeError, ValueError) as exc:
        raise ValueError("Saved paper ledger closed_trade_count is malformed") from exc
    if ledger["closed_trade_count"] < len(ledger["closed_trades"]):
        raise ValueError("Saved paper ledger closed_trade_count is below retained history")
    return ledger


def paper_account_snapshot(
    ledger: dict[str, Any], latest_prices: dict[str, float], commission_pct: float
) -> dict[str, Any]:
    unrealized = 0.0
    for symbol, trade in ledger["positions"].items():
        mark = float(latest_prices.get(symbol, trade.get("last_mark_price") or trade["entry_price"]))
        sign = 1.0 if trade["side"] == "Buy" else -1.0
        unrealized += (mark - float(trade["entry_price"])) * float(trade["qty"]) * sign
    cash = float(ledger["cash_balance"])
    return {
        "initial_capital": float(ledger["initial_capital"]),
        "cash_balance": cash,
        "realized_pnl": float(ledger["realized_pnl"]),
        "gross_realized_pnl": float(ledger["gross_realized_pnl"]),
        "unrealized_pnl": unrealized,
        "estimated_exit_fee_on_open_positions": sum(
            float(t["qty"]) * float(t.get("last_mark_price") or t["entry_price"]) * commission_pct / 100.0
            for t in ledger["positions"].values()
        ),
        "equity": cash + unrealized,
        "fees_paid": float(ledger["fees_paid"]),
        "open_positions": len(ledger["positions"]),
        "closed_trades": int(ledger["closed_trade_count"]),
        "wins": int(ledger["wins"]),
        "losses": int(ledger["losses"]),
        "win_rate_pct": (100.0 * int(ledger["wins"]) / int(ledger["closed_trade_count"])) if ledger["closed_trade_count"] else 0.0,
    }


def get_active_universe(data_client: BinanceSpotData, analyze: bool, top_n: int, configured: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not analyze:
        coins = [{"rank": i + 1, "name": symbol.removesuffix("USDT"), "symbol": symbol} for i, symbol in enumerate(configured)]
        return coins, {"source": "configured Binance Spot USDT pairs", "ranking_is_static": False}
    available = data_client.get_available_usdt_spot_symbols()
    selected = []
    for item in STATIC_TOP_100:
        base = str(item["symbol"]).upper()
        pair = base + "USDT"
        if pair not in available:
            continue
        selected.append({
            "rank": int(item["rank"]),
            "name": str(item["name"]),
            "coin_symbol": base,
            "symbol": pair,
            "source": "active Binance Spot USDT market",
        })
        if len(selected) >= top_n:
            break
    if not selected:
        raise RuntimeError("The configured ranked universe has no active Binance Spot USDT symbols")
    return selected, {
        "source": "active Binance Spot USDT pairs filtered from the configured ranked universe",
        "ranking_is_static": True,
        "snapshot_date": "2026-11-19",
        "available_count": len(available),
    }


def close_paper_position(
    ledger: dict[str, Any], symbol: str, trade: dict[str, Any], exit_data: dict[str, Any],
    commission_pct: float, events: list[dict[str, Any]],
) -> None:
    qty = float(trade["qty"])
    entry = float(trade["entry_price"])
    exit_price = float(exit_data["fill_price"])
    sign = 1.0 if trade["side"] == "Buy" else -1.0
    gross = (exit_price - entry) * qty * sign
    exit_fee = abs(exit_price * qty) * commission_pct / 100.0
    entry_fee = float(trade.get("entry_fee", 0.0))
    net = gross - entry_fee - exit_fee
    ledger["cash_balance"] = float(ledger["cash_balance"]) + gross - exit_fee
    ledger["realized_pnl"] = float(ledger["realized_pnl"]) + net
    ledger["gross_realized_pnl"] = float(ledger["gross_realized_pnl"]) + gross
    ledger["fees_paid"] = float(ledger["fees_paid"]) + exit_fee
    if net >= 0:
        ledger["wins"] = int(ledger["wins"]) + 1
    else:
        ledger["losses"] = int(ledger["losses"]) + 1
    closed = {
        "position_id": trade["position_id"],
        "symbol": symbol,
        "side": trade["side"],
        "qty": qty,
        "entry_price": entry,
        "exit_price": exit_price,
        "gross_pnl_model": gross,
        "entry_fee": entry_fee,
        "exit_fee": exit_fee,
        "fees_paid": entry_fee + exit_fee,
        "net_pnl_model": net,
        "opened_at_ms": int(trade["entry_time_ms"]),
        "closed_at_ms": int(exit_data["bar_start_ms"] + FOUR_HOURS_MS),
        "exit_reason": exit_data["reason"],
        "paper": True,
    }
    ledger["closed_trade_count"] = int(ledger["closed_trade_count"]) + 1
    ledger["closed_trades"].append(closed)
    if len(ledger["closed_trades"]) > 500:
        del ledger["closed_trades"][:-500]
    del ledger["positions"][symbol]
    events.append(event(
        "position_closed",
        f"📕 شبیه‌سازی بستن {symbol} {trade['side']} | خروج: {exit_price:.8g} | سود/زیان خالص: {net:+.4f} USDT | علت: {exit_data['reason']}",
        {
            **closed,
            "current_stop": float(trade.get("trail", trade.get("sl_px", 0.0))),
            "target": trade.get("tp_px") if trade.get("tp_active") else None,
            "last_stop": float(trade.get("trail", trade.get("sl_px", 0.0))),
        },
    ))


def manage_paper_position(
    symbol: str, candles: list[Candle], ledger: dict[str, Any], cfg: StrategyConfig,
    slippage_bps: float, commission_pct: float, events: list[dict[str, Any]],
) -> bool:
    """Process each newly completed 4H candle; return True if a trade closed."""
    trade = ledger["positions"].get(symbol)
    if not isinstance(trade, dict) or not candles:
        return False
    trade_cfg_data = trade.get("config_at_entry")
    try:
        allowed = StrategyConfig.__dataclass_fields__.keys()
        trade_cfg = StrategyConfig(**{k: v for k, v in (trade_cfg_data or {}).items() if k in allowed}) if isinstance(trade_cfg_data, dict) else cfg
    except (TypeError, ValueError):
        trade_cfg = cfg
    last_bar = int(trade.get("last_management_bar_ms") or trade.get("signal_bar_start_ms") or 0)
    for idx, bar in enumerate(candles):
        if bar.start_ms <= last_bar:
            continue
        exit_data = bar_exit_fill(trade, bar, slippage_bps)
        if exit_data is not None:
            close_paper_position(ledger, symbol, trade, exit_data, commission_pct, events)
            return True
        old_stop = float(trade.get("trail", trade.get("sl_px", 0.0)))
        updated = update_trade_state_on_completed_bar(candles, idx, trade, trade_cfg)
        new_stop = float(updated.get("trail", old_stop))
        updated["last_management_bar_ms"] = bar.start_ms
        updated["last_mark_price"] = float(bar.close)
        ledger["positions"][symbol] = updated
        if abs(new_stop - old_stop) > max(1e-12, abs(old_stop) * 1e-12):
            events.append(event(
                "position_update",
                f"🛡️ حد متحرک شبیه‌سازی {symbol} تغییر کرد: {old_stop:.8g} → {new_stop:.8g}",
                {
                    "position_id": updated["position_id"], "symbol": symbol, "side": updated["side"],
                    "qty": updated["qty"], "entry_price": updated["entry_price"],
                    "initial_stop": updated["sl_px"], "current_stop": new_stop,
                    "target": updated.get("tp_px") if updated.get("tp_active") else None,
                    "tp_active": bool(updated.get("tp_active")), "paper": True,
                },
            ))
        last_bar = bar.start_ms
    return False


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    monitor_only = "--monitor-only" in sys.argv[1:]
    if any(arg != "--monitor-only" for arg in sys.argv[1:]):
        raise ValueError("Only --monitor-only is supported")

    settings = get_portfolio_risk_settings()
    paper_enabled = read_bool_env("PAPER_TRADING_ENABLED", True)
    analyze_enabled = read_bool_env("ANALYZE_TOP_COINS", True) and not monitor_only
    trade_top = read_bool_env("TRADE_TOP_COINS", True)
    if trade_top and not analyze_enabled and not monitor_only:
        raise ValueError("TRADE_TOP_COINS=true requires ANALYZE_TOP_COINS=true")
    top_n = int(os.getenv("TOP_COINS_COUNT", "100"))
    if not 1 <= top_n <= len(STATIC_TOP_100):
        raise ValueError(f"TOP_COINS_COUNT must be between 1 and {len(STATIC_TOP_100)}")

    symbol_raw = os.getenv("TRADE_SYMBOLS", os.getenv("SYMBOLS", "BTCUSDT"))
    configured_symbols = list(dict.fromkeys(x.strip().upper() for x in symbol_raw.split(",") if x.strip()))
    if not configured_symbols:
        raise ValueError("TRADE_SYMBOLS/SYMBOLS must contain at least one USDT pair")

    cfg = StrategyConfig(
        len_n=int(os.getenv("LEN_N", "48")),
        vol_mult=float(os.getenv("VOL_MULT", "1.5")),
        adx_max=float(os.getenv("ADX_MAX", "0.0")),
        en_long=read_bool_env("ENABLE_LONGS", True),
        en_short=read_bool_env("ENABLE_SHORTS", True),
        atr_k=float(os.getenv("ATR_K", "2.5")),
        exit_mode=os.getenv("EXIT_MODE", "Chandelier + BE"),
        be_at=float(os.getenv("BE_AT", "1.0")),
        trail_m=float(os.getenv("TRAIL_M", "4.0")),
        don_m=int(os.getenv("DON_M", "20")),
        rr=float(os.getenv("RR", "2.0")),
        min_risk_pct=float(MIN_RISK_PCT),
        max_risk_pct=float(MAX_RISK_PCT),
        risk_pct=float(RISK_PER_POSITION_PCT),
        max_lev=float(settings["strategy_max_notional_x"]),
        initial_capital=float(INITIAL_CAPITAL),
        commission_pct_per_side=float(COMMISSION_PCT_PER_SIDE),
    )
    slippage_bps = finite_number(os.getenv("PAPER_SLIPPAGE_BPS", "10"), "PAPER_SLIPPAGE_BPS")
    if not 0 <= slippage_bps <= 500:
        raise ValueError("PAPER_SLIPPAGE_BPS must be between 0 and 500 bps")
    symbol_delay_sec = finite_number(os.getenv("SYMBOL_PROCESS_DELAY_SEC", "0.12"), "SYMBOL_PROCESS_DELAY_SEC")
    if not 0 <= symbol_delay_sec <= 2:
        raise ValueError("SYMBOL_PROCESS_DELAY_SEC must be between 0 and 2 seconds")
    calm_filter_enabled = read_bool_env("CALM_MARKET_FILTER_ENABLED", True)
    calm_adx_max = finite_number(os.getenv("CALM_MARKET_ADX_MAX", "25.0"), "CALM_MARKET_ADX_MAX")
    calm_return_max = finite_number(
        os.getenv("CALM_MARKET_MAX_ABS_30D_RETURN_PCT", "10.0"),
        "CALM_MARKET_MAX_ABS_30D_RETURN_PCT",
    )
    if calm_adx_max <= 0 or calm_return_max < 0:
        raise ValueError("Calm Market thresholds are invalid")
    initial_capital = finite_number(os.getenv("PAPER_INITIAL_CAPITAL", str(INITIAL_CAPITAL)), "PAPER_INITIAL_CAPITAL")
    if initial_capital <= 0:
        raise ValueError("PAPER_INITIAL_CAPITAL must be positive")

    control = ControlPlane()
    saved = control.get_state()
    paused = bool(saved["paused"])
    strategy_state = saved["strategy_state"] if isinstance(saved["strategy_state"], dict) else {}
    ledger = initial_paper_ledger(strategy_state, initial_capital)
    if initial_capital != float(ledger["initial_capital"]):
        LOG.warning("PAPER_INITIAL_CAPITAL changed but an existing paper ledger is retained; reset it only by an explicit ledger-reset procedure.")

    started = now_ms()
    mode = "position_monitor" if monitor_only else "four_hour_analysis_and_paper_execution"
    snapshot: dict[str, Any] = {
        "run_status": "starting",
        "run_started_at": iso_utc(started),
        "run_mode": mode,
        "mode": "PAPER_SIMULATION",
        "paper_trading_enabled": paper_enabled,
        "effective_paper_trading_enabled": bool(paper_enabled and not paused and not monitor_only),
        "trading_enabled": False,
        "effective_trading_enabled": False,
        "bot_trading_enabled_configured": False,
        "paused": paused,
        "analysis_performed": False,
        "new_entries_allowed": False,
        "new_entries_this_run": 0,
        "portfolio_limits": settings,
        "strategy": cfg.to_dict(),
        "signal_data_source": "binance_spot_public_ohlcv",
        "monitor_only": monitor_only,
        "paper_slippage_bps": slippage_bps,
        "legacy_exchange_trades_ignored": sum(
            1 for v in (strategy_state.get("symbols") or {}).values()
            if isinstance(v, dict) and isinstance(v.get("trade"), dict)
        ) if isinstance(strategy_state.get("symbols"), dict) else 0,
        "calm_market_filter": {
            "enabled": calm_filter_enabled,
            "ready": not calm_filter_enabled or monitor_only,
            "allowed": not calm_filter_enabled or monitor_only,
            "reason": "monitor_only_no_new_entries" if monitor_only else ("disabled" if not calm_filter_enabled else "not_evaluated_yet"),
            "adx_max_exclusive": calm_adx_max,
            "max_abs_30d_return_pct": calm_return_max,
        },
    }
    events: list[dict[str, Any]] = [
        event("runner_booting", "🚀 موتور شبیه‌سازی داخلی شروع شد؛ هیچ اتصال حساب معاملاتی یا ارسال سفارش صرافی انجام نمی‌شود.",
              {"mode": "PAPER_SIMULATION", "market_data": "public Binance Spot OHLCV"}),
        event("run_start", "▶️ تحلیل/مدیریت Breakout V1 Dynamic در حالت شبیه‌سازی داخلی شروع شد.",
              {"mode": "PAPER_SIMULATION", "monitor_only": monitor_only, "paper_trading_enabled": paper_enabled}),
    ]
    try:
        control.report(events=events, strategy_state=strategy_state, snapshot=snapshot)
    except Exception:
        LOG.exception("Initial paper-run report could not be persisted; stopping before market analysis.")
        return 2

    run_error: Optional[str] = None
    market_scan: dict[str, Any] = {"requested_count": 0, "analyzed_count": 0, "error_count": 0, "complete": True, "signals": [], "results": [], "errors": []}
    latest_prices: dict[str, float] = {}
    try:
        data_client = BinanceSpotData()
        coins, universe_meta = get_active_universe(data_client, analyze_enabled, top_n, configured_symbols)
        if monitor_only:
            coins = []
        entry_coins = coins if trade_top else [
            {"rank": i + 1, "name": symbol.removesuffix("USDT"), "symbol": symbol}
            for i, symbol in enumerate(configured_symbols)
        ]
        analysis_symbols = [str(x["symbol"]).upper() for x in coins]
        entry_symbols = [str(x["symbol"]).upper() for x in entry_coins]
        managed_symbols = sorted(str(s).upper() for s in ledger["positions"].keys())
        process_symbols = list(dict.fromkeys(analysis_symbols + entry_symbols + managed_symbols))
        if not process_symbols and not monitor_only:
            raise RuntimeError("No market symbols were selected for this run")

        current = now_ms()
        raw_map: dict[str, list[dict[str, Any]]] = {}
        candle_map: dict[str, list[Candle]] = {}
        daily_candle_cache: dict[str, list[Candle]] = {}
        if monitor_only:
            calm_filter = {
                "enabled": calm_filter_enabled, "ready": True, "allowed": True,
                "reason": "monitor_only_no_new_entries", "adx_max_exclusive": calm_adx_max,
                "max_abs_30d_return_pct": calm_return_max,
            }
        elif not calm_filter_enabled:
            calm_filter = evaluate_calm_market_filter(
                [], cfg, enabled=False, adx_max=calm_adx_max,
                max_abs_30d_return_pct=calm_return_max,
            )
        else:
            try:
                btc_daily_raw = data_client.get_klines("BTCUSDT", "D", 120)
                btc_daily = to_candles(btc_daily_raw, ONE_DAY_MS, current)
                daily_candle_cache["BTCUSDT"] = btc_daily
                calm_filter = evaluate_calm_market_filter(
                    btc_daily, cfg, enabled=True, adx_max=calm_adx_max,
                    max_abs_30d_return_pct=calm_return_max,
                    current_ms=current,
                )
            except Exception as exc:
                calm_filter = {
                    "enabled": True, "ready": False, "allowed": False,
                    "reason": "BTC_daily_market_data_unavailable",
                    "error": f"{type(exc).__name__}: {exc}",
                    "adx_max_exclusive": calm_adx_max,
                    "max_abs_30d_return_pct": calm_return_max,
                }
        snapshot["calm_market_filter"] = calm_filter
        snapshot["new_entries_allowed"] = bool(
            paper_enabled and not paused and not monitor_only and calm_filter.get("allowed") is True
        )
        if not monitor_only:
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
        results: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        signals: list[dict[str, Any]] = []
        for coin in coins:
            symbol = str(coin["symbol"]).upper()
            try:
                raw_4h = data_client.get_klines(symbol, "240", 500)
                candles = to_candles(raw_4h, FOUR_HOURS_MS, current)
                minimum = max(cfg.len_n + 1, cfg.atr_len * 3, cfg.volume_sma_len if cfg.vol_mult else 1)
                if len(candles) < minimum:
                    raise RuntimeError(f"insufficient completed 4H candles ({len(candles)}/{minimum})")
                daily_adx = None
                if cfg.adx_max != 0:
                    daily = daily_candle_cache.get(symbol)
                    if daily is None:
                        raw_daily = data_client.get_klines(symbol, "D", 120)
                        daily = to_candles(raw_daily, ONE_DAY_MS, current)
                        daily_candle_cache[symbol] = daily
                    daily_adx = latest_daily_adx(daily, cfg)
                    if daily_adx is None:
                        raise RuntimeError("daily ADX is not ready")
                signal = evaluate_latest_signal(candles, daily_adx, symbol not in ledger["positions"], cfg)
                latest = candles[-1]
                row = {
                    "rank": coin.get("rank"), "name": coin.get("name"), "symbol": symbol,
                    "analysis_status": "ready", "side": signal.get("signal"),
                    "close": latest.close, "bar_start_ms": latest.start_ms,
                    "bar_close_ms": latest.start_ms + FOUR_HOURS_MS,
                    "daily_adx": daily_adx, "signal": signal,
                }
                results.append(row)
                raw_map[symbol] = raw_4h
                candle_map[symbol] = candles
                latest_prices[symbol] = latest.close
                if signal.get("signal"):
                    signals.append(row)
            except Exception as exc:
                errors.append({"symbol": symbol, "error": f"{type(exc).__name__}: {exc}"})
                results.append({"rank": coin.get("rank"), "symbol": symbol, "analysis_status": "error", "error": str(exc)})
            if symbol_delay_sec:
                time.sleep(symbol_delay_sec)

        rows_by_symbol = {str(r.get("symbol") or "").upper(): r for r in results}
        market_scan = {
            **universe_meta,
            "requested_count": len(coins),
            "selected_count": len(coins),
            "analyzed_count": sum(1 for r in results if r.get("analysis_status") == "ready"),
            "error_count": len(errors),
            "complete": len(errors) == 0 and len(results) == len(coins),
            "completed_at": iso_utc(current),
            "signals": signals,
            "results": results,
            "errors": errors,
        }
        snapshot["analysis_performed"] = not monitor_only
        snapshot["market_scan"] = market_scan
        if errors:
            events.append(event("top_coins_market_scan", f"📊 اسکن دادهٔ بازار کامل نبود: {market_scan['analyzed_count']}/{market_scan['requested_count']} نماد تحلیل شد.",
                                {"requested_count": len(coins), "analyzed_count": market_scan["analyzed_count"], "errors": errors[:20]}))
        else:
            events.append(event("top_coins_market_scan", f"📊 اسکن OHLCV چهار‌ساعته کامل شد: {market_scan['analyzed_count']} نماد.",
                                {"requested_count": len(coins), "analyzed_count": market_scan["analyzed_count"], "raw_signal_count": len(signals)}))

        # Reuse the OHLCV response already fetched for analysis. Fetch only
        # additional symbols that have an existing paper position outside this run's universe.
        for symbol in process_symbols:
            if symbol not in candle_map:
                raw = data_client.get_klines(symbol, "240", 500)
                raw_map[symbol] = raw
                candle_map[symbol] = to_candles(raw, FOUR_HOURS_MS, current)

        # Manage existing paper positions first; one close prevents same-run re-entry.
        closed_this_run: set[str] = set()
        for symbol in list(ledger["positions"].keys()):
            if symbol not in candle_map:
                raw = data_client.get_klines(symbol, "240", 500)
                raw_map[symbol] = raw
                candle_map[symbol] = to_candles(raw, FOUR_HOURS_MS, current)
            if not candle_map[symbol]:
                raise RuntimeError(f"No completed candles available to manage paper position {symbol}")
            latest_prices[symbol] = candle_map[symbol][-1].close
            if manage_paper_position(symbol, candle_map[symbol], ledger, cfg, slippage_bps, float(COMMISSION_PCT_PER_SIDE), events):
                closed_this_run.add(symbol)
            if symbol in ledger["positions"]:
                trade = ledger["positions"][symbol]
                trade["last_mark_price"] = latest_prices[symbol]
                events.append(event(
                    "position_snapshot",
                    f"📍 پوزیشن شبیه‌سازی باز {symbol} {trade['side']} | ورود {float(trade['entry_price']):.8g} | حد {float(trade['trail']):.8g} | قیمت مبنا {latest_prices[symbol]:.8g}",
                    {
                        "position_id": trade["position_id"], "symbol": symbol, "side": trade["side"],
                        "qty": trade["qty"], "entry_price": trade["entry_price"], "initial_stop": trade["sl_px"],
                        "current_stop": trade["trail"], "target": trade.get("tp_px") if trade.get("tp_active") else None,
                        "tp_active": trade.get("tp_active", False), "opened_at_ms": trade["entry_time_ms"],
                        "last_mark_price": latest_prices[symbol], "paper": True,
                    },
                ))

        entries_this_run = 0
        blocked_count = 0
        eligible_count = 0
        calm_blocked_signals = 0
        if not monitor_only and calm_filter.get("allowed") is not True:
            calm_blocked_signals = sum(
                1 for row in signals
                if row.get("symbol") in entry_symbols and row.get("analysis_status") == "ready"
            )
        if not monitor_only and int(settings["max_new_entries_per_run"]) > 0:
            for coin in entry_coins:
                symbol = str(coin["symbol"]).upper()
                if symbol in closed_this_run or symbol in ledger["positions"]:
                    continue
                candles = candle_map.get(symbol, [])
                raw_rows = raw_map.get(symbol, [])
                if not candles:
                    continue
                latest_bar = candles[-1]
                sym_state = ledger["symbols"].setdefault(symbol, {})
                last_processed = int(sym_state.get("last_processed_bar_ms") or 0)
                if latest_bar.start_ms <= last_processed:
                    continue
                daily_adx = rows_by_symbol.get(symbol, {}).get("daily_adx")
                if cfg.adx_max != 0 and daily_adx is None:
                    daily_candles = daily_candle_cache.get(symbol)
                    if daily_candles is None:
                        daily_rows = data_client.get_klines(symbol, "D", 120)
                        daily_candles = to_candles(daily_rows, ONE_DAY_MS, current)
                        daily_candle_cache[symbol] = daily_candles
                    daily_adx = latest_daily_adx(daily_candles, cfg)
                signal = evaluate_latest_signal(candles, daily_adx, True, cfg)
                sym_state["last_signal_check"] = signal
                if not signal.get("ready"):
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    continue
                side = signal.get("signal")
                if not side:
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    events.append(event("no_entry_signal", f"ℹ️ {symbol}: در آخرین کندل چهارساعته سیگنال ورود وجود نداشت.",
                                        {"symbol": symbol, "bar_start_ms": latest_bar.start_ms}))
                    continue
                eligible_count += 1
                if calm_filter.get("allowed") is not True:
                    blocked_count += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    events.append(event(
                        "entry_blocked_calm_market",
                        f"⛔ سیگنال {symbol} {side} ثبت شد، اما فیلتر Calm Market اجازهٔ ورود جدید نداد.",
                        {"symbol": symbol, "side": side, "bar_start_ms": latest_bar.start_ms, "calm_market_filter": calm_filter},
                    ))
                    continue
                if paused or not paper_enabled:
                    blocked_count += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    events.append(event("signal_dry_run", f"🧪 سیگنال {side} برای {symbol} ثبت شد اما شبیه‌سازی ورود به‌دلیل توقف سیستم غیرفعال است.",
                                        {"symbol": symbol, "side": side, "paper_trading_enabled": paper_enabled, "paused": paused, "paper": True}))
                    continue
                now = current
                age = now - (latest_bar.start_ms + FOUR_HOURS_MS)
                if age < 0:
                    continue
                if age > MAX_ENTRY_DELAY_MS:
                    blocked_count += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    events.append(event("stale_signal_window", f"⏱️ {symbol}: سیگنال قدیمی بود و برای جلوگیری از ورود دیرهنگام رد شد.",
                                        {"symbol": symbol, "bar_start_ms": latest_bar.start_ms, "age_ms": age}))
                    continue
                # A position is opened at the first available next-candle OPEN, never at a later polled ticker.
                next_rows = [r for r in raw_rows if int(r["start_ms"]) > latest_bar.start_ms]
                if not next_rows:
                    # Do not consume the signal if the next candle has not appeared yet.
                    continue
                next_row = min(next_rows, key=lambda x: int(x["start_ms"]))
                if int(next_row["start_ms"]) != latest_bar.start_ms + FOUR_HOURS_MS:
                    blocked_count += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    events.append(event("market_data_gap", f"⚠️ {symbol}: بین کندل سیگنال و کندل بعدی شکاف داده وجود دارد؛ ورود شبیه‌سازی نشد.",
                                        {"symbol": symbol, "signal_bar_ms": latest_bar.start_ms, "next_bar_ms": int(next_row["start_ms"])}))
                    continue
                raw_open = finite_number(next_row["open"], "next candle open")
                fill = adverse_price(raw_open, side, slippage_bps, opening=True)
                distance = float(signal["risk_distance"])
                stop = float(signal["close"]) - distance if side == "Buy" else float(signal["close"]) + distance
                target = float(signal["close"]) + cfg.rr * distance if side == "Buy" else float(signal["close"]) - cfg.rr * distance
                if (side == "Buy" and (fill <= stop or (cfg.exit_mode == "Fixed RR" and fill >= target))) or (
                    side == "Sell" and (fill >= stop or (cfg.exit_mode == "Fixed RR" and fill <= target))
                ):
                    blocked_count += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    events.append(event("entry_gap_invalidated", f"⚠️ گپ قیمت {symbol} باعث شد ورود روی کندل بعدی دیگر معتبر نباشد؛ پوزیشن شبیه‌سازی نشد.",
                                        {"symbol": symbol, "side": side, "signal_close": signal["close"], "next_open": raw_open, "simulated_fill": fill, "stop": stop, "target": target}))
                    continue
                account = paper_account_snapshot(ledger, latest_prices, float(COMMISSION_PCT_PER_SIDE))
                sizing = paper_position_size(account["equity"], ledger["positions"], side, fill, stop, settings)
                qty = float(sizing["qty"])
                if qty <= 0:
                    blocked_count += 1
                    sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                    events.append(event("order_skipped_min_qty", f"⚠️ سیگنال {symbol} رد شد: بودجهٔ ریسک/ارزش اسمی باقی‌مانده برای حداقل حجم شبیه‌سازی کافی نیست.",
                                        {"symbol": symbol, "side": side, "sizing": sizing, "paper": True}))
                    continue
                entry_fee = fill * qty * float(COMMISSION_PCT_PER_SIDE) / 100.0
                trade = make_initial_trade_state(symbol, side, signal, qty, fill, int(next_row["start_ms"]))
                trade.update({
                    "position_id": f"PAPER-{symbol}-{side}-{int(next_row['start_ms'])}",
                    "tp_px": target if cfg.exit_mode == "Fixed RR" else None,
                    "tp_active": cfg.exit_mode == "Fixed RR",
                    "entry_fee": entry_fee,
                    "last_mark_price": raw_open,
                    "config_at_entry": cfg.to_dict(),
                    "paper": True,
                    "last_management_bar_ms": latest_bar.start_ms,
                    "signal_bar_start_ms": latest_bar.start_ms,
                    "fill_bar_start_ms": int(next_row["start_ms"]),
                    "slippage_bps": slippage_bps,
                })
                ledger["positions"][symbol] = trade
                ledger["cash_balance"] = float(ledger["cash_balance"]) - entry_fee
                ledger["fees_paid"] = float(ledger["fees_paid"]) + entry_fee
                sym_state["last_processed_bar_ms"] = latest_bar.start_ms
                entries_this_run += 1
                latest_prices[symbol] = raw_open
                events.append(event(
                    "position_open",
                    f"📗 پوزیشن شبیه‌سازی باز شد | {symbol} {side} | ورود: {fill:.8g} | حدضرر: {stop:.8g} | حجم: {qty:.8g}",
                    {
                        "position_id": trade["position_id"], "symbol": symbol, "side": side,
                        "qty": qty, "entry_price": fill, "initial_stop": stop, "current_stop": stop,
                        "target": target if trade["tp_active"] else None, "tp_active": trade["tp_active"],
                        "entry_time_ms": trade["entry_time_ms"], "opened_at_ms": trade["entry_time_ms"],
                        "signal_bar_start_ms": latest_bar.start_ms, "signal_close": signal["close"],
                        "entry_fee": entry_fee, "last_mark_price": raw_open,
                        "paper": True, "exit_mode": cfg.exit_mode,
                    },
                ))
                if entries_this_run >= int(settings["max_new_entries_per_run"]):
                    break

        account = paper_account_snapshot(ledger, latest_prices, float(COMMISSION_PCT_PER_SIDE))
        diagnostics = {
            "raw_signal_count": len(signals),
            "paper_eligible_signal_count": eligible_count,
            "blocked_signals_count": blocked_count,
            "calm_market_blocked_signals_count": calm_blocked_signals,
            "calm_market_filter_allowed": bool(calm_filter.get("allowed") is True),
            "new_entries_this_run": entries_this_run,
            "open_positions": len(ledger["positions"]),
        }
        snapshot.update({
            "run_status": "success",
            "analysis_performed": not monitor_only,
            "new_entries_allowed": bool(paper_enabled and not paused and not monitor_only and calm_filter.get("allowed") is True),
            "calm_market_filter": calm_filter,
            "new_entries_this_run": entries_this_run,
            "market_scan": market_scan,
            "entry_diagnostics": diagnostics,
            "paper_account": account,
            "paper_positions": list(ledger["positions"].keys()),
            "last_closed_4h_bar_ms": max((c[-1].start_ms for c in candle_map.values() if c), default=None),
            "run_finished_at": iso_utc(),
            "run_status_detail": "paper_simulation",
        })
        ledger["updated_at"] = iso_utc()
        events.append(event(
            "paper_portfolio_summary",
            f"📈 خلاصه حساب شبیه‌سازی: Equity {account['equity']:.2f} USDT | سود/زیان تحقق‌یافته {account['realized_pnl']:+.2f} | شناور {account['unrealized_pnl']:+.2f} | پوزیشن باز {account['open_positions']}",
            {"paper_account": account, "entry_diagnostics": diagnostics},
        ))
    except Exception as exc:
        run_error = f"{type(exc).__name__}: {exc}"
        LOG.exception("Paper simulation run failed")
        snapshot.update({"run_status": "failed", "error": run_error, "run_finished_at": iso_utc()})
        events.append(event("fatal_error", f"🚨 اجرای شبیه‌سازی با خطا متوقف شد: {run_error}", {"error": run_error}))

    events.append(event(
        "run_end",
        f"{'✅' if run_error is None else '❌'} اجرای شبیه‌سازی داخلی پایان یافت. وضعیت: {'موفق' if run_error is None else 'ناموفق'}",
        {"status": snapshot.get("run_status"), "mode": "PAPER_SIMULATION", "new_entries_this_run": snapshot.get("new_entries_this_run", 0)},
    ))
    try:
        control.report(events=events, strategy_state=strategy_state, snapshot=snapshot)
    except Exception:
        LOG.exception("Final paper state/report could not be persisted")
        return 3
    return 1 if run_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
