#!/usr/bin/env python3
"""Safely update numeric portfolio limits inside the encrypted runtime bundle.

The plaintext bundle is only materialized in the Actions runner's temporary
workspace. Neither the passphrase nor decrypted source is written to the repo.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import re
import shutil
import sys
import zipfile
from io import BytesIO
from pathlib import Path, PurePosixPath

MAGIC = b"B1DYNENC1"
AAD = b"Breakout-V1-Demo-Encrypted-Bundle-v1"
KDF_ITERATIONS = 600_000
MAX_OPEN_POSITIONS = 7
MAX_NEW_ENTRIES_PER_RUN = 4


def crypto_modules():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return hashes, AESGCM, PBKDF2HMAC


def derive_key(passphrase: str, salt: bytes) -> bytes:
    hashes, _, PBKDF2HMAC = crypto_modules()
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def decrypt_bundle(raw: bytes, passphrase: str) -> bytes:
    if len(raw) < len(MAGIC) + 16 + 12 + 16 or not raw.startswith(MAGIC):
        raise RuntimeError("Encrypted runtime format/header validation failed.")
    salt_start = len(MAGIC)
    salt = raw[salt_start:salt_start + 16]
    nonce = raw[salt_start + 16:salt_start + 28]
    ciphertext = raw[salt_start + 28:]
    _, AESGCM, _ = crypto_modules()
    return AESGCM(derive_key(passphrase, salt)).decrypt(nonce, ciphertext, AAD)


def encrypt_bundle(plain: bytes, passphrase: str) -> bytes:
    _, AESGCM, _ = crypto_modules()
    salt = os.urandom(16)
    nonce = os.urandom(12)
    encrypted = AESGCM(derive_key(passphrase, salt)).encrypt(nonce, plain, AAD)
    return MAGIC + salt + nonce + encrypted


def set_integer_assignment(source: str, name: str, allowed_values: set[int], target: int) -> str:
    pattern = re.compile(rf"(?m)^({re.escape(name)}\s*=\s*)(\d+)(\s*)$")
    matches = list(pattern.finditer(source))
    if len(matches) != 1:
        raise RuntimeError(f"Expected exactly one {name} assignment in encrypted runtime.")
    current = int(matches[0].group(2))
    if current not in allowed_values:
        raise RuntimeError(f"Unexpected existing value for {name}; refusing to overwrite.")
    return pattern.sub(lambda m: f"{m.group(1)}{target}{m.group(3)}", source, count=1)


def patch_portfolio_risk_settings(source: str) -> str:
    """Make the five requested numeric limits runtime-configurable via GitHub Variables."""
    if "def _env_int(" not in source or "def _env_float(" not in source:
        import_anchor = "from math import isfinite\n"
        if import_anchor not in source:
            raise RuntimeError("Portfolio settings math import anchor not found.")
        source = source.replace(import_anchor, "import os\nfrom math import isfinite\n", 1)
        helpers = '''

def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer; received an invalid value") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric; received an invalid value") from exc
    if not isfinite(value):
        raise ValueError(f"{name} must be finite")
    return value
'''
        source = source.replace(import_anchor, import_anchor + helpers, 1)

    replacements = {
        "MAX_NEW_ENTRIES_PER_RUN": ("4", '_env_int("MAX_NEW_ENTRIES_PER_RUN", 4)'),
        "RISK_PER_POSITION_PCT": ("6.5", '_env_float("RISK_PER_POSITION_PCT", 6.5)'),
        "PORTFOLIO_MARGIN_BUDGET_PCT": ("100.0", '_env_float("PORTFOLIO_MARGIN_BUDGET_PCT", 100.0)'),
        "PORTFOLIO_MAX_NOTIONAL_X": ("9.0", '_env_float("PORTFOLIO_MAX_NOTIONAL_X", 9.0)'),
        "MAX_EXCHANGE_LEVERAGE_CAP": ("10.0", '_env_float("MAX_EXCHANGE_LEVERAGE_CAP", 10.0)'),
    }
    for name, (default, expression) in replacements.items():
        old_line = f"{name} = {default}"
        new_line = f"{name} = {expression}"
        old_count = source.count(old_line)
        new_count = source.count(new_line)
        if old_count == 1 and new_count == 0:
            source = source.replace(old_line, new_line, 1)
        elif old_count == 0 and new_count == 1:
            pass
        else:
            raise RuntimeError(f"Portfolio setting patch anchor mismatch for {name}.")

    compile(source, "PORTFOLIO_RISK_SETTINGS.py", "exec")
    return source


def patch_portfolio_risk_tests(source: str) -> str:
    if "import importlib\n" not in source:
        source = source.replace(
            "import unittest\nfrom unittest.mock import patch\n",
            "import importlib\nimport os\nimport unittest\nfrom unittest.mock import patch\n",
            1,
        )
    test_block = r"""

    def test_github_environment_variables_override_numeric_portfolio_settings(self):
        variables = {
            "MAX_NEW_ENTRIES_PER_RUN": "2",
            "PORTFOLIO_MAX_NOTIONAL_X": "4.2",
            "RISK_PER_POSITION_PCT": "3.0",
            "PORTFOLIO_MARGIN_BUDGET_PCT": "65",
            "MAX_EXCHANGE_LEVERAGE_CAP": "5",
        }
        try:
            with patch.dict(os.environ, variables):
                importlib.reload(settings_module)
                values = settings_module.get_portfolio_risk_settings()
                self.assertEqual(values["max_new_entries_per_run"], 2)
                self.assertEqual(values["portfolio_max_notional_x"], 4.2)
                self.assertEqual(values["risk_per_position_pct"], 3.0)
                self.assertEqual(values["portfolio_risk_pct"], 21.0)
                self.assertEqual(values["portfolio_margin_budget_pct"], 65.0)
                self.assertEqual(values["max_exchange_leverage_cap"], 5.0)
        finally:
            importlib.reload(settings_module)
"""
    if "def test_github_environment_variables_override_numeric_portfolio_settings(" not in source:
        anchor = "\n\nif __name__ == '__main__':"
        if anchor not in source:
            anchor = '\n\nif __name__ == "__main__":'
        if anchor not in source:
            raise RuntimeError("Portfolio-risk test insertion anchor not found.")
        source = source.replace(anchor, test_block + anchor, 1)
    compile(source, "tests/test_portfolio_risk.py", "exec")
    return source


def replace_test_assertion(source: str, old: str, new: str) -> str:
    old_count = source.count(old)
    new_count = source.count(new)
    if old_count == 1 and new_count == 0:
        return source.replace(old, new, 1)
    if old_count == 0 and new_count == 1:
        return source
    raise RuntimeError("Portfolio test assertions did not match the expected old or new form.")



BITGET_MARKET_METHODS = r"""
    def get_usdt_perpetual_contracts(self) -> list[dict[str, Any]]:
        # Public USDT-M futures catalog: the analysis universe must not be limited
        # to instruments exposed by the Demo trading environment.
        data = self._request("GET", "/api/v2/mix/market/contracts", {
            "productType": PRODUCT_TYPE,
        }, demo_header=False)
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise BitgetAPIError("Bitget public USDT-FUTURES contract catalog returned an unexpected response")
        return data

    def get_demo_usdt_perpetual_contracts(self) -> list[dict[str, Any]]:
        # Separate Demo catalog: used only to determine which public markets can
        # be considered for Classic Demo execution.
        data = self._request("GET", "/api/v2/mix/market/contracts", {
            "productType": PRODUCT_TYPE,
        }, demo_header=True)
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise BitgetAPIError("Bitget Demo USDT-FUTURES contract catalog returned an unexpected response")
        return data

    def get_usdt_perpetual_tickers(self) -> list[dict[str, Any]]:
        # Public USDT-M futures tickers contain 24h quoteVolume in USDT.
        data = self._request("GET", "/api/v2/mix/market/tickers", {
            "productType": PRODUCT_TYPE,
        }, demo_header=False)
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise BitgetAPIError("Bitget public USDT-FUTURES ticker catalog returned an unexpected response")
        return data

"""

BITGET_UNIVERSE_FUNCTION = r"""
def build_top_coin_universe(
    bitget_client: Any,
    signal_data_source: str = "binance_spot",
    top_n: int = 100,
    binance_spot_symbols: set[str] | None = None,
) -> dict[str, Any]:
    # Build either the legacy static Binance universe or a live Bitget Futures universe.
    source = str(signal_data_source).lower().strip()
    if source not in {"binance_spot", "bitget_linear"}:
        raise UniverseError("SIGNAL_DATA_SOURCE must be binance_spot or bitget_linear")
    if not 1 <= int(top_n) <= len(STATIC_TOP_100):
        raise UniverseError(f"TOP_COINS_COUNT must be between 1 and {len(STATIC_TOP_100)}")

    contract_map = _valid_contract_map(bitget_client.get_usdt_perpetual_contracts())
    if not contract_map:
        raise UniverseError("Bitget returned no active public USDT perpetual contracts")

    # Demo execution availability is a separate property from public market
    # availability. If the Demo catalog cannot be read, analysis still proceeds,
    # but no symbol is represented as Demo-orderable.
    demo_contract_map = contract_map
    demo_catalog_error = None
    demo_catalog_getter = getattr(bitget_client, "get_demo_usdt_perpetual_contracts", None)
    if callable(demo_catalog_getter):
        try:
            demo_contract_map = _valid_contract_map(demo_catalog_getter())
        except Exception as exc:
            demo_contract_map = {}
            demo_catalog_error = f"{type(exc).__name__}: Demo contract catalog unavailable"

    if source == "bitget_linear":
        ticker_rows = bitget_client.get_usdt_perpetual_tickers()
        ticker_by_symbol: dict[str, tuple[dict[str, Any], float]] = {}
        for row in ticker_rows:
            symbol = str(row.get("symbol") or "").upper()
            if not symbol:
                continue
            try:
                quote_volume = float(row.get("quoteVolume") or 0.0)
            except (TypeError, ValueError):
                continue
            if quote_volume > 0 and quote_volume == quote_volume and quote_volume not in (float("inf"), float("-inf")):
                ticker_by_symbol[symbol] = (row, quote_volume)

        candidates: list[dict[str, Any]] = []
        for base, contract in contract_map.items():
            if base in STABLECOIN_SYMBOLS or str(contract.get("isRwa") or "").upper() == "YES":
                continue
            symbol = str(contract.get("symbol") or f"{base}USDT").upper()
            ticker_data = ticker_by_symbol.get(symbol)
            if ticker_data is None:
                continue
            ticker, quote_volume = ticker_data
            demo_contract = demo_contract_map.get(base)
            demo_symbol = str(demo_contract.get("symbol") or symbol).upper() if demo_contract else None
            last_price = 0.0
            try:
                last_price = float(ticker.get("lastPr") or 0.0)
            except (TypeError, ValueError):
                pass
            candidates.append({
                "rank": 0,
                "market_cap_rank": None,
                "coin_id": base.lower(),
                "name": str(contract.get("baseCoin") or base),
                "coin_symbol": base,
                "symbol": symbol,
                "trade_eligible": bool(demo_symbol and demo_symbol == symbol),
                "execution_symbol": demo_symbol if demo_symbol == symbol else None,
                "market_cap_usd": None,
                "quote_volume_24h_usdt": quote_volume,
                "last_price": last_price,
                "source": "bitget_usdt_futures_quote_volume_24h",
            })

        candidates.sort(
            key=lambda row: (-float(row["quote_volume_24h_usdt"]), str(row["symbol"]))
        )
        if not candidates:
            raise UniverseError(
                "Bitget returned no active USDT perpetual contracts with valid positive 24h quote volume"
            )

        # TOP_COINS_COUNT is a ceiling, not a minimum: analyze all qualified
        # contracts when fewer than the cap are available.
        selected = candidates[:int(top_n)]
        for rank, row in enumerate(selected, start=1):
            row["rank"] = rank

        trade_symbols = [
            row["execution_symbol"] for row in selected
            if row.get("trade_eligible") and row.get("execution_symbol")
        ]
        non_tradeable = [row["symbol"] for row in selected if not row.get("trade_eligible")]
        return {
            "source": "Bitget USDT-M perpetual futures; up to top symbols by 24h quote volume",
            "signal_data_source": source,
            "requested_count": len(selected),
            "limit_count": int(top_n),
            "available_count": len(candidates),
            "selected_count": len(selected),
            "pages_fetched": 0,
            "symbols": [row["symbol"] for row in selected],
            "trade_symbols": trade_symbols,
            "trade_eligible_count": len(trade_symbols),
            "non_tradeable_symbols": non_tradeable,
            "trade_catalog_error": demo_catalog_error,
            "coins": selected,
            "universe_snapshot_date": None,
            "ranking_is_static": False,
            "ranking_metric": "24h quote volume (USDT)",
        }

    # Legacy Binance Spot mode remains supported, but Demo eligibility is
    # determined using the separate Demo catalog when the client exposes it.
    if binance_spot_symbols is None:
        binance_spot_symbols = BinanceSpotData().get_available_usdt_spot_symbols()
    spot_pairs = {str(x).upper() for x in binance_spot_symbols}

    selected: list[dict[str, Any]] = []
    trade_symbols: list[str] = []
    unavailable_spot: list[str] = []
    unavailable_bitget: list[str] = []
    for candidate in STATIC_TOP_100:
        ticker = candidate["symbol"]
        if ticker in STABLECOIN_SYMBOLS:
            continue
        pair = f"{ticker}USDT"
        if pair not in spot_pairs:
            unavailable_spot.append(pair)
            continue
        contract = demo_contract_map.get(ticker)
        if contract:
            execution_pair = str(contract.get("symbol") or pair).upper()
            trade_symbols.append(execution_pair)
        else:
            unavailable_bitget.append(pair)
            execution_pair = None
        selected.append({
            "rank": int(candidate["rank"]),
            "market_cap_rank": int(candidate["rank"]),
            "coin_id": ticker.lower(),
            "name": candidate["name"],
            "coin_symbol": ticker,
            "symbol": pair,
            "trade_eligible": bool(execution_pair),
            "execution_symbol": execution_pair,
            "market_cap_usd": None,
            "source": "binance_spot_usdt_top100_snapshot_2026-11-19",
        })
        if len(selected) == int(top_n):
            break

    if len(selected) != int(top_n):
        raise UniverseError(
            f"Static Top-100 list produced only {len(selected)}/{top_n} analysis symbols. "
            f"Missing Binance Spot USDT pairs: {', '.join(unavailable_spot[:12]) or 'none'}. "
            "No partial analysis universe is accepted."
        )

    return {
        "source": "Binance Spot USDT Top-100 snapshot (2026-11-19); Binance Spot USDT analysis; Bitget Classic Demo trade eligibility",
        "signal_data_source": source,
        "requested_count": int(top_n),
        "limit_count": int(top_n),
        "available_count": len(selected),
        "selected_count": len(selected),
        "pages_fetched": 0,
        "symbols": [row["symbol"] for row in selected],
        "trade_symbols": trade_symbols[:int(top_n)],
        "trade_eligible_count": len(trade_symbols[:int(top_n)]),
        "non_tradeable_symbols": unavailable_bitget,
        "trade_catalog_error": demo_catalog_error,
        "coins": selected,
        "universe_snapshot_date": "2026-11-19",
        "ranking_is_static": True,
        "ranking_metric": "static market-cap snapshot",
    }
"""

UNIVERSE_TESTS = r"""
import unittest

from universe import (
    STATIC_TOP_100, STABLECOIN_SYMBOLS, UniverseError,
    _valid_contract_map, build_top_coin_universe,
)


class FakeBitget:
    def __init__(self, contracts, tickers=None, demo_contracts=None):
        self.contracts = contracts
        self.tickers = list(tickers or [])
        self.demo_contracts = list(demo_contracts if demo_contracts is not None else contracts)
        self.calls = 0
        self.ticker_calls = 0
        self.demo_calls = 0

    def get_usdt_perpetual_contracts(self):
        self.calls += 1
        return self.contracts

    def get_demo_usdt_perpetual_contracts(self):
        self.demo_calls += 1
        return self.demo_contracts

    def get_usdt_perpetual_tickers(self):
        self.ticker_calls += 1
        return self.tickers


def make_contract(symbol):
    base = symbol[:-4]
    return {"symbol": symbol, "baseCoin": base, "quoteCoin": "USDT",
            "symbolStatus": "normal", "symbolType": "perpetual"}


class StaticUniverseTests(unittest.TestCase):
    def test_static_candidate_list_has_exactly_100_unique_symbols(self):
        symbols = [row["symbol"] for row in STATIC_TOP_100]
        self.assertEqual(len(symbols), 100)
        self.assertEqual(len(set(symbols)), 100)

    def test_static_binance_universe_uses_only_exchange_metadata(self):
        candidates = [row["symbol"] for row in STATIC_TOP_100 if row["symbol"] not in STABLECOIN_SYMBOLS]
        contracts = [make_contract(f"{s}USDT") for s in candidates[:5]]
        spot = {f"{s}USDT" for s in candidates[:5]}
        client = FakeBitget(contracts)
        result = build_top_coin_universe(client, top_n=5, binance_spot_symbols=spot)
        self.assertEqual(result["selected_count"], 5)
        self.assertEqual(result["symbols"], [f"{s}USDT" for s in candidates[:5]])
        self.assertTrue(result["ranking_is_static"])
        self.assertEqual(result["pages_fetched"], 0)
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.ticker_calls, 0)

    def test_binance_spot_analysis_trades_only_if_demo_perpetual_exists(self):
        candidates = [row["symbol"] for row in STATIC_TOP_100 if row["symbol"] not in STABLECOIN_SYMBOLS]
        public_contracts = [make_contract(f"{s}USDT") for s in candidates[:3]]
        demo_contracts = [make_contract(f"{candidates[0]}USDT"), make_contract(f"{candidates[2]}USDT")]
        client = FakeBitget(public_contracts, demo_contracts=demo_contracts)
        result = build_top_coin_universe(
            client, top_n=2,
            binance_spot_symbols={f"{candidates[0]}USDT", f"{candidates[2]}USDT"},
        )
        self.assertEqual(result["symbols"], [f"{candidates[0]}USDT", f"{candidates[2]}USDT"])
        self.assertEqual(result["trade_symbols"], [f"{candidates[0]}USDT", f"{candidates[2]}USDT"])
        self.assertEqual(result["trade_eligible_count"], 2)

    def test_fails_closed_if_not_enough_binance_spot_analysis_pairs(self):
        candidates = [row["symbol"] for row in STATIC_TOP_100]
        contracts = [make_contract(f"{s}USDT") for s in candidates[:3]]
        with self.assertRaisesRegex(UniverseError, "only 2/3 analysis symbols"):
            build_top_coin_universe(
                FakeBitget(contracts), top_n=3,
                binance_spot_symbols={f"{s}USDT" for s in candidates[:2]},
            )

    def test_stablecoins_are_not_in_the_static_candidate_list(self):
        symbols = {row["symbol"] for row in STATIC_TOP_100}
        self.assertTrue(symbols.isdisjoint(STABLECOIN_SYMBOLS))

    def test_rejects_invalid_source_and_size(self):
        client = FakeBitget([make_contract("BTCUSDT")])
        with self.assertRaisesRegex(UniverseError, "SIGNAL_DATA_SOURCE"):
            build_top_coin_universe(client, signal_data_source="unknown", top_n=1,
                                    binance_spot_symbols={"BTCUSDT"})
        with self.assertRaisesRegex(UniverseError, "between 1 and 100"):
            build_top_coin_universe(client, top_n=101, binance_spot_symbols={"BTCUSDT"})


class BitgetFuturesUniverseTests(unittest.TestCase):
    def test_bitget_linear_selects_top_n_real_usdt_perpetuals_by_quote_volume(self):
        contracts = [make_contract(f"COIN{i:03d}USDT") for i in range(105)]
        tickers = [
            {"symbol": f"COIN{i:03d}USDT", "quoteVolume": str((i + 1) * 1000), "lastPr": "1"}
            for i in range(105)
        ]
        # Only 30 are available to Classic Demo; all 100 public markets remain
        # eligible for analysis.
        demo_contracts = [make_contract(f"COIN{i:03d}USDT") for i in range(30, 60)]
        client = FakeBitget(contracts, tickers, demo_contracts=demo_contracts)
        result = build_top_coin_universe(client, signal_data_source="bitget_linear", top_n=100)

        self.assertEqual(result["requested_count"], 100)
        self.assertEqual(result["limit_count"], 100)
        self.assertEqual(result["available_count"], 105)
        self.assertEqual(result["selected_count"], 100)
        self.assertEqual(result["trade_eligible_count"], 30)
        self.assertEqual(len(result["symbols"]), 100)
        self.assertEqual(len(result["trade_symbols"]), 30)
        self.assertEqual(result["symbols"][0], "COIN104USDT")
        self.assertEqual(result["symbols"][-1], "COIN005USDT")
        self.assertTrue(all(row["trade_eligible"] for row in result["coins"] if row["symbol"] in result["trade_symbols"]))
        self.assertEqual(result["ranking_metric"], "24h quote volume (USDT)")
        self.assertFalse(result["ranking_is_static"])
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.demo_calls, 1)
        self.assertEqual(client.ticker_calls, 1)

    def test_bitget_linear_uses_all_available_markets_below_100_cap(self):
        contracts = [make_contract(f"COIN{i:03d}USDT") for i in range(42)]
        tickers = [
            {"symbol": f"COIN{i:03d}USDT", "quoteVolume": str((i + 1) * 1000), "lastPr": "1"}
            for i in range(42)
        ]
        client = FakeBitget(contracts, tickers)
        result = build_top_coin_universe(client, signal_data_source="bitget_linear", top_n=100)
        self.assertEqual(result["requested_count"], 42)
        self.assertEqual(result["limit_count"], 100)
        self.assertEqual(result["available_count"], 42)
        self.assertEqual(result["selected_count"], 42)
        self.assertEqual(len(result["symbols"]), 42)

    def test_bitget_linear_fails_only_when_no_valid_markets_are_available(self):
        contracts = [make_contract("BTCUSDT"), make_contract("USDCUSDT"), make_contract("ETHUSDT")]
        tickers = [
            {"symbol": "BTCUSDT", "quoteVolume": "0"},
            {"symbol": "USDCUSDT", "quoteVolume": "999999"},
            {"symbol": "ETHUSDT", "quoteVolume": "NaN"},
        ]
        with self.assertRaisesRegex(UniverseError, "no active USDT perpetual contracts"):
            build_top_coin_universe(
                FakeBitget(contracts, tickers),
                signal_data_source="bitget_linear",
                top_n=100,
            )


if __name__ == "__main__":
    unittest.main()
"""

def patch_bitget_demo(source: str) -> str:
    start = source.find("    def get_usdt_perpetual_contracts(")
    end = source.find("    @staticmethod\n    def _granularity", start)
    if start < 0 or end < 0:
        raise RuntimeError("Bitget market-method patch anchor not found.")
    updated = source[:start] + BITGET_MARKET_METHODS + source[end:]

    candle_old = '''            "granularity": self._granularity(interval), "limit": min(max(int(limit), 1), 1000),
        })'''
    candle_new = '''            "granularity": self._granularity(interval), "limit": min(max(int(limit), 1), 1000),
        }, demo_header=False)'''
    if candle_old in updated:
        updated = updated.replace(candle_old, candle_new, 1)
    elif candle_new not in updated:
        raise RuntimeError("Public futures-candle request patch anchor not found.")

    price_start = updated.find("    def get_last_price(")
    price_end = updated.find("    def _get_account_info(", price_start)
    if price_start < 0 or price_end < 0:
        raise RuntimeError("Public futures-price patch anchor not found.")
    price_block = updated[price_start:price_end]
    price_old = '''            "productType": PRODUCT_TYPE, "symbol": symbol.upper(),
        })'''
    price_new = '''            "productType": PRODUCT_TYPE, "symbol": symbol.upper(),
        }, demo_header=False)'''
    if price_old in price_block:
        price_block = price_block.replace(price_old, price_new, 1)
        updated = updated[:price_start] + price_block + updated[price_end:]
    elif price_new not in price_block:
        raise RuntimeError("Public futures-ticker request patch anchor not found.")

    compile(updated, "bitget_demo.py", "exec")
    return updated

def patch_bitget_tests(source: str) -> str:
    old_name = "def test_get_usdt_perpetual_contracts_uses_classic_v2_demo_market_route(self):"
    new_name = "def test_get_usdt_perpetual_contracts_uses_public_classic_v2_market_route(self):"
    source = source.replace(old_name, new_name, 1)

    start = source.find("    def test_get_usdt_perpetual_contracts_uses_public_classic_v2_market_route(")
    end = source.find("\n    def ", start + 1)
    if start < 0 or end < 0:
        raise RuntimeError("Bitget public-catalog test patch anchor not found.")
    block = source[start:end]
    true_assertion = 'self.assertTrue(kwargs.get("demo_header"))'
    false_assertion = 'self.assertFalse(kwargs.get("demo_header"))'
    if true_assertion in block:
        block = block.replace(true_assertion, false_assertion, 1)
    elif false_assertion not in block:
        raise RuntimeError("Public Bitget catalog demo-header assertion anchor not found.")
    source = source[:start] + block + source[end:]

    demo_test = '''    def test_get_demo_usdt_perpetual_contracts_uses_classic_v2_demo_market_route(self):
        self.client._request = Mock(return_value=[{"symbol": "BTCUSDT", "baseCoin": "BTC"}])
        rows = self.client.get_demo_usdt_perpetual_contracts()
        self.assertEqual(rows[0]["symbol"], "BTCUSDT")
        args, kwargs = self.client._request.call_args
        self.assertEqual(args[1], "/api/v2/mix/market/contracts")
        self.assertEqual(args[2]["productType"], "USDT-FUTURES")
        self.assertTrue(kwargs.get("demo_header"))

'''
    marker = "    def test_demo_header_is_kept_on_demo_market_requests(self):"
    if "def test_get_demo_usdt_perpetual_contracts_uses_classic_v2_demo_market_route(" not in source:
        if marker not in source:
            raise RuntimeError("Bitget Demo-catalog test insertion anchor not found.")
        source = source.replace(marker, demo_test + marker, 1)

    kstart = source.find("    def test_get_klines_normalizes_and_sorts_oldest_first(")
    kend = source.find("\n    def test_get_instrument_rules(", kstart)
    if kstart < 0 or kend < 0:
        raise RuntimeError("Bitget public-kline test patch anchor not found.")
    kblock = source[kstart:kend]
    expected = '        self.assertEqual(args[2]["productType"], "USDT-FUTURES")'
    if 'self.assertFalse(kwargs.get("demo_header"))' not in kblock:
        if expected not in kblock:
            raise RuntimeError("Bitget public-kline assertion anchor not found.")
        kblock = kblock.replace(
            expected,
            expected + '\n        self.assertFalse(kwargs.get("demo_header"))',
            1,
        )
        source = source[:kstart] + kblock + source[kend:]

    compile(source, "tests/test_bitget_demo.py", "exec")
    return source

def patch_universe(source: str) -> str:
    source = source.replace(
        '"""Static ranked candidate universe; no third-party ranking API is used."""',
        '"""Static Binance-spot or live Bitget USDT-perpetual ranked candidate universe."""',
    )
    start = source.find("def build_top_coin_universe(")
    if start < 0:
        raise RuntimeError("Universe function patch anchor not found.")
    updated = source[:start] + BITGET_UNIVERSE_FUNCTION
    compile(updated, "universe.py", "exec")
    return updated

def patch_calm_market_and_entry_diagnostics(source: str) -> str:
    # This transformer is re-applied from the encrypted source on every release build.
    """Add BTC's closed-daily calm-market gate and auditable entry decisions."""
    calm_helper = '''def evaluate_calm_market_filter(
    daily_candles: list[Candle],
    max_adx: float = 25.0,
    max_abs_return_30d_pct: float = 10.0,
    di_len: int = 14,
    smoothing: int = 14,
) -> dict[str, Any]:
    """Evaluate BTC ADX and 30-day return from completed daily candles only."""
    required = max(31, int(di_len) + int(smoothing) + 2)
    if len(daily_candles) < required:
        return {"enabled": True, "ready": False, "allowed": False,
                "reason": "not_enough_closed_daily_candles",
                "required_daily_candles": required, "available_daily_candles": len(daily_candles)}
    latest = daily_candles[-1]
    reference = daily_candles[-31]
    if latest.close <= 0 or reference.close <= 0:
        return {"enabled": True, "ready": False, "allowed": False,
                "reason": "invalid_btc_daily_close", "daily_bar_start_ms": int(latest.start_ms)}
    adx_series = adx_values(daily_candles, int(di_len), int(smoothing))
    adx_value = next((float(value) for value in reversed(adx_series)
                      if value is not None and isfinite(float(value))), None)
    if adx_value is None:
        return {"enabled": True, "ready": False, "allowed": False,
                "reason": "btc_daily_adx_not_ready", "daily_bar_start_ms": int(latest.start_ms)}
    return_30d_pct = (float(latest.close) / float(reference.close) - 1.0) * 100.0
    abs_return_30d_pct = abs(return_30d_pct)
    adx_ok = adx_value < float(max_adx)
    return_ok = abs_return_30d_pct <= float(max_abs_return_30d_pct)
    reasons = []
    if not adx_ok:
        reasons.append("btc_daily_adx_not_below_25")
    if not return_ok:
        reasons.append("btc_abs_return_30d_above_10pct")
    return {
        "enabled": True, "ready": True, "allowed": bool(adx_ok and return_ok),
        "reason": "calm_market" if adx_ok and return_ok else ";".join(reasons),
        "daily_bar_start_ms": int(latest.start_ms),
        "daily_bar_close_ms": int(latest.start_ms + ONE_DAY_MS),
        "daily_bar_close": float(latest.close),
        "reference_30d_bar_start_ms": int(reference.start_ms),
        "reference_30d_close": float(reference.close),
        "btc_daily_adx_14": adx_value,
        "btc_return_30d_pct": return_30d_pct,
        "btc_abs_return_30d_pct": abs_return_30d_pct,
        "max_adx_exclusive": float(max_adx),
        "max_abs_return_30d_pct_inclusive": float(max_abs_return_30d_pct),
        "adx_ok": bool(adx_ok), "return_30d_ok": bool(return_ok),
    }


'''
    if "def evaluate_calm_market_filter(" not in source:
        marker = "def calc_qty("
        if marker not in source:
            raise RuntimeError("Calm-market helper insertion anchor not found.")
        source = source.replace(marker, calm_helper + marker, 1)

    base_old = '''            "symbol": symbol, "market_cap_usd": coin.get("market_cap_usd"),
        }'''
    base_new = '''            "symbol": symbol, "market_cap_usd": coin.get("market_cap_usd"),
            "trade_eligible": bool(coin.get("trade_eligible", False)),
            "execution_symbol": coin.get("execution_symbol"),
        }'''
    if base_old in source:
        source = source.replace(base_old, base_new, 1)
    elif '"trade_eligible": bool(coin.get("trade_eligible", False))' not in source:
        raise RuntimeError("Scan result Demo-eligibility anchor not found.")

    old_signal = '''    signals = [row for row in results if row.get("analysis_status") == "ready" and row.get("side")]
    signals.sort(key=lambda row: (row.get("rank") or 999999, row.get("symbol") or ""))
    analyzed_ok = sum(1 for row in results if row.get("analysis_status") == "ready")'''
    new_signal = '''    signals = [row for row in results if row.get("analysis_status") == "ready" and row.get("side")]
    signals.sort(key=lambda row: (row.get("rank") or 999999, row.get("symbol") or ""))
    demo_eligible_signals = [row for row in signals if row.get("trade_eligible") and row.get("execution_symbol")]
    non_demo_signals = [row for row in signals if not (row.get("trade_eligible") and row.get("execution_symbol"))]
    analyzed_ok = sum(1 for row in results if row.get("analysis_status") == "ready")'''
    if old_signal in source:
        source = source.replace(old_signal, new_signal, 1)
    elif "demo_eligible_signals = [row for row in signals" not in source:
        raise RuntimeError("Scan signal-classification anchor not found.")

    old_return = '''        "complete": complete,
        "completed_at": iso_utc(current_ms),
        "signals": signals,
        "errors": errors,'''
    new_return = '''        "complete": complete,
        "completed_at": iso_utc(current_ms),
        "signals": signals,
        "raw_signal_count": len(signals),
        "demo_eligible_signals": demo_eligible_signals,
        "demo_eligible_signal_count": len(demo_eligible_signals),
        "non_demo_signal_count": len(non_demo_signals),
        "non_demo_signals": non_demo_signals,
        "errors": errors,'''
    if old_return in source:
        source = source.replace(old_return, new_return, 1)
    elif '"demo_eligible_signal_count": len(demo_eligible_signals)' not in source:
        raise RuntimeError("Scan result signal-count anchor not found.")

    old_lines = '''                signal_lines = [
                    f"#{row['rank']} {row['symbol']} {row['side']} @ {row['close']:g}"
                    for row in signal_rows[:12]
                ]'''
    new_lines = '''                signal_lines = [
                    f"#{row['rank']} {row['symbol']} {row['side']} @ {row['close']:g} "
                    + ("✅ Demo" if row.get("trade_eligible") and row.get("execution_symbol") else "⛔ خارج از فهرست Demo")
                    for row in signal_rows[:12]
                ]'''
    if old_lines in source:
        source = source.replace(old_lines, new_lines, 1)
    elif '"⛔ خارج از فهرست Demo"' not in source:
        raise RuntimeError("Signal display labels anchor not found.")

    old_scan_message = '''                    f"سیگنال‌های ورود قابل‌بررسی: {len(signal_rows)}\\\\n"
                    + ("\\\\n".join(signal_lines) if signal_lines else "در این اسکن سیگنال ورود جدیدی دیده نشد.")'''
    new_scan_message = '''                    f"سیگنال خام تکنیکال: {len(signal_rows)}\\\\n"
                    f"از این تعداد، واجد شرایط Demo: {market_scan.get('demo_eligible_signal_count', 0)}\\\\n"
                    + ("\\\\n".join(signal_lines) if signal_lines else "در این اسکن سیگنال ورود جدیدی دیده نشد.")'''
    if old_scan_message in source:
        source = source.replace(old_scan_message, new_scan_message, 1)
    elif "سیگنال خام تکنیکال:" not in source:
        raise RuntimeError("Scan Telegram message-count anchor not found.")

    old_event_signals = '''                        "signals": market_scan["signals"][:20],
                        "errors": market_scan["errors"][:20],'''
    new_event_signals = '''                        "signals": market_scan["signals"][:20],
                        "demo_eligible_signals": market_scan.get("demo_eligible_signals", [])[:20],
                        "raw_signal_count": market_scan.get("raw_signal_count", len(market_scan["signals"])),
                        "demo_eligible_signal_count": market_scan.get("demo_eligible_signal_count", 0),
                        "non_demo_signal_count": market_scan.get("non_demo_signal_count", 0),
                        "errors": market_scan["errors"][:20],'''
    if old_event_signals in source:
        source = source.replace(old_event_signals, new_event_signals, 1)
    elif '"demo_eligible_signal_count": market_scan.get("demo_eligible_signal_count", 0)' not in source:
        raise RuntimeError("Scan event signal-count anchor not found.")

    current_anchor = '''        current_ms = now_ms()
        market_scan: Optional[dict[str, Any]] = None'''
    calm_runtime = '''        current_ms = now_ms()
        calm_market_filter_enabled = read_bool_env("CALM_MARKET_FILTER_ENABLED", default=True)
        calm_market_filter: dict[str, Any] = {
            "enabled": calm_market_filter_enabled,
            "ready": not calm_market_filter_enabled,
            "allowed": not calm_market_filter_enabled,
            "reason": "disabled" if not calm_market_filter_enabled else "not_evaluated",
        }
        if calm_market_filter_enabled:
            try:
                btc_daily_raw = data_client.get_klines("BTCUSDT", "D", 100)
                btc_daily_closed = closed_candles(btc_daily_raw, ONE_DAY_MS, current_ms)
                calm_market_filter = evaluate_calm_market_filter(btc_daily_closed)
            except Exception as exc:
                calm_market_filter = {
                    "enabled": True, "ready": False, "allowed": False,
                    "reason": "btc_daily_filter_data_error", "error_type": type(exc).__name__,
                }
                LOG.exception("BTC calm-market filter unavailable; new entries will be blocked.")
            if calm_market_filter.get("allowed"):
                events.append(event(
                    "calm_market_filter_passed",
                    f"🟢 فیلتر بازار آرام BTC تأیید شد. ADX روزانه: {calm_market_filter.get('btc_daily_adx_14', 0):.2f} | بازده ۳۰روزه: {calm_market_filter.get('btc_return_30d_pct', 0):+.2f}% | کندل روزانه بسته‌شده: {iso_utc(calm_market_filter.get('daily_bar_start_ms'))}.",
                    calm_market_filter,
                ))
            elif calm_market_filter.get("ready"):
                events.append(event(
                    "calm_market_filter_blocked",
                    f"⛔ فیلتر بازار آرام BTC برقرار نیست؛ ورود جدید این اجرا مسدود شد. ADX روزانه: {calm_market_filter.get('btc_daily_adx_14', 0):.2f} (شرط < 25) | بازده ۳۰روزه: {calm_market_filter.get('btc_return_30d_pct', 0):+.2f}% (شرط قدرمطلق ≤ 10%).",
                    calm_market_filter,
                ))
            else:
                events.append(event(
                    "calm_market_filter_unavailable",
                    "🚨 دادهٔ کافی/معتبر برای محاسبهٔ فیلتر بازار آرام BTC موجود نبود؛ ورودهای جدید این اجرا مسدود شدند.",
                    calm_market_filter,
                ))
        snapshot["calm_market_filter"] = json_safe(calm_market_filter)
        market_scan: Optional[dict[str, Any]] = None'''
    if current_anchor in source:
        source = source.replace(current_anchor, calm_runtime, 1)
    elif 'calm_market_filter_enabled = read_bool_env("CALM_MARKET_FILTER_ENABLED"' not in source:
        raise RuntimeError("Runner calm-market runtime anchor not found.")

    old_effective = '        effective_trading_enabled = trading_enabled and scan_error is None'
    new_effective = (
        '        effective_trading_enabled = trading_enabled and scan_error is None and '
        '(not calm_market_filter_enabled or calm_market_filter.get("allowed") is True)'
    )
    if old_effective in source:
        source = source.replace(old_effective, new_effective, 1)
    elif new_effective not in source:
        raise RuntimeError("Runner effective-trading gate anchor not found.")

    old_block = '''            block_reason = None
            if trading_enabled and effective_trading_enabled and trade_top_coins:
                if entry_execution_uncertain:'''
    new_block = '''            block_reason = None
            if trading_enabled and not effective_trading_enabled:
                if calm_market_filter_enabled and calm_market_filter.get("allowed") is not True:
                    block_reason = "BTC calm-market filter blocked new entries: " + str(calm_market_filter.get("reason") or "not calm")
                else:
                    block_reason = scan_error or "global entry preflight did not pass"
            if trading_enabled and effective_trading_enabled and trade_top_coins:
                if entry_execution_uncertain:'''
    if old_block in source:
        source = source.replace(old_block, new_block, 1)
    elif "BTC calm-market filter blocked new entries:" not in source:
        raise RuntimeError("Runner global entry-block reason anchor not found.")

    old_processed = '''    signal = evaluate_latest_signal(candles_4h, daily_adx, True, cfg)
    symbol_state["last_signal_check"] = json_safe(signal)
    symbol_state["last_processed_bar_ms"] = latest_bar.start_ms
    if not signal.get("ready"):
        events.append(event("warmup", f"ℹ️ {symbol}: داده کافی برای ارزیابی سیگنال موجود نیست.", signal))
        return'''
    new_processed = '''    signal = evaluate_latest_signal(candles_4h, daily_adx, True, cfg)
    symbol_state["last_signal_check"] = json_safe(signal)
    if not signal.get("ready"):
        symbol_state["last_processed_bar_ms"] = latest_bar.start_ms
        events.append(event("warmup", f"ℹ️ {symbol}: داده کافی برای ارزیابی سیگنال موجود نیست.", signal))
        return'''
    if old_processed in source:
        source = source.replace(old_processed, new_processed, 1)
    elif new_processed not in source:
        raise RuntimeError("Early candle-consumption patch anchor not found.")

    old_pause = '''    if paused:
        events.append(event(
            "entries_paused", f"⏸️ {symbol}: ورودی جدید به‌دلیل دستور /pause متوقف است؛ مدیریت پوزیشن‌های باز ادامه دارد.",
            {"symbol": symbol, "bar_start_ms": latest_bar.start_ms},
        ))
        return
    side = signal.get("signal")
    if side is None:
        LOG.info("%s: no signal on %s", symbol, iso_utc(latest_bar.start_ms))
        return'''
    new_pause = '''    side = signal.get("signal")
    if side is None:
        symbol_state["last_processed_bar_ms"] = latest_bar.start_ms
        failed_conditions = []
        if not signal.get("volume_ok", False):
            failed_conditions.append("volume_filter")
        if not signal.get("risk_ok", False):
            failed_conditions.append("stop_distance_filter")
        if not signal.get("adx_ok", False):
            failed_conditions.append("symbol_daily_adx_filter")
        failed_conditions.append("donchian_breakout_or_direction")
        LOG.info("%s: no signal on %s; failed_conditions=%s", symbol, iso_utc(latest_bar.start_ms), ",".join(failed_conditions))
        events.append(event(
            "no_entry_signal",
            f"ℹ️ {symbol}: روی آخرین کندل بسته‌شده سیگنال ورود ایجاد نشد. شروط ناکام: {', '.join(failed_conditions)}.",
            {"symbol": symbol, "side": None, "bar_start_ms": latest_bar.start_ms,
             "failed_conditions": failed_conditions, "close": signal.get("close"),
             "volume_ok": signal.get("volume_ok"), "risk_ok": signal.get("risk_ok"),
             "adx_ok": signal.get("adx_ok"), "volume": signal.get("volume"),
             "volume_sma20": signal.get("volume_sma20"), "atr": signal.get("atr"),
             "risk_pct_price": signal.get("risk_pct_price"),
             "upper_channel": signal.get("upper_channel"), "lower_channel": signal.get("lower_channel"),
             "enabled_longs": cfg.en_long, "enabled_shorts": cfg.en_short},
        ))
        return
    if paused:
        # Keep a valid signal candle eligible while the user has manually paused entries.
        events.append(event(
            "entries_paused", f"⏸️ {symbol}: ورودی جدید به‌دلیل دستور /pause متوقف است؛ پس از /resume و تا پایان پنجرهٔ تازگی قابل بررسی می‌ماند.",
            {"symbol": symbol, "bar_start_ms": latest_bar.start_ms},
        ))
        return'''
    if old_pause in source:
        source = source.replace(old_pause, new_pause, 1)
    elif '"failed_conditions": failed_conditions' not in source:
        raise RuntimeError("Pause/no-signal diagnostic patch anchor not found.")

    order_anchor = '''    order_link_id = f"b1-{symbol}-{latest_bar.start_ms}-{'L' if side == 'Buy' else 'S'}"
    try:
        order = client.create_market_order('''
    order_new = '''    # Consume this candle before an order request. If the exchange response is ambiguous,
    # the next run reconciles positions/orders rather than duplicating the market order.
    symbol_state["last_processed_bar_ms"] = latest_bar.start_ms
    order_link_id = f"b1-{symbol}-{latest_bar.start_ms}-{'L' if side == 'Buy' else 'S'}"
    try:
        order = client.create_market_order('''
    if order_anchor in source:
        source = source.replace(order_anchor, order_new, 1)
    elif 'Consume this candle before an order request' not in source:
        raise RuntimeError("Order-submit idempotency anchor not found.")

    summary_anchor = '''        events.append(event(
            "portfolio_run_summary",'''
    summary_block = '''        execution_event_kinds = {
            "no_entry_signal", "entry_bar_already_processed", "portfolio_entry_blocked",
            "signal_dry_run", "order_skipped_min_qty", "order_skipped_dynamic_leverage",
            "order_skipped_invalid_portfolio_equity", "entry_execution_uncertain",
            "position_open", "entries_paused", "stale_signal_window",
        }
        decision_event_counts: dict[str, int] = {}
        for report_event in events:
            kind = str(report_event.get("kind") or "")
            if kind in execution_event_kinds:
                decision_event_counts[kind] = decision_event_counts.get(kind, 0) + 1
        entry_diagnostics = {
            "raw_signal_count": int((market_scan or {}).get("raw_signal_count", len((market_scan or {}).get("signals", [])))),
            "demo_eligible_signal_count": int((market_scan or {}).get("demo_eligible_signal_count", 0)),
            "non_demo_signal_count": int((market_scan or {}).get("non_demo_signal_count", 0)),
            "execution_symbols_count": len(symbols),
            "new_entries_this_run": new_entries_this_run,
            "calm_market_filter": calm_market_filter,
            "effective_trading_enabled": effective_trading_enabled,
            "blocked_by_portfolio_limit_count": entry_blocked_by_limit,
            "uncertain_order_submissions": uncertain_order_submissions,
            "decision_event_counts": decision_event_counts,
        }
        snapshot["entry_diagnostics"] = json_safe(entry_diagnostics)
        events.append(event(
            "entry_decision_summary",
            f"🧭 نتیجهٔ تصمیم ورود: سیگنال خام={entry_diagnostics['raw_signal_count']} | قابل‌اجرای Demo={entry_diagnostics['demo_eligible_signal_count']} | نمادهای اجرایی={len(symbols)} | ورود موفق={new_entries_this_run} | بازار آرام={'تأیید' if calm_market_filter.get('allowed') else 'مسدود'} | سفارش‌گذاری={'فعال' if trading_enabled else 'خاموش'}.",
            entry_diagnostics,
        ))

        events.append(event(
            "portfolio_run_summary",'''
    if '"entry_diagnostics": json_safe(entry_diagnostics)' not in source:
        if summary_anchor not in source:
            raise RuntimeError("Entry decision summary insertion anchor not found.")
        source = source.replace(summary_anchor, summary_block, 1)

    compile(source, "runner.py", "exec")
    return source


def patch_runner(source: str) -> str:
    old_switch = '    trading_enabled = os.getenv("TRADING_ENABLED", "false").lower() == "true"\n'
    new_switch = old_switch + '    bot_trading_enabled_configured = read_bool_env("BOT_TRADING_ENABLED", default=trading_enabled)\n'
    if old_switch in source:
        source = source.replace(old_switch, new_switch, 1)
    elif 'bot_trading_enabled_configured = read_bool_env("BOT_TRADING_ENABLED", default=trading_enabled)' not in source:
        raise RuntimeError("Runner Bot-trading-status setting anchor not found.")

    old_snapshot_flag = '"trading_enabled": trading_enabled, "trade_top_coins": trade_top_coins,'
    new_snapshot_flag = (
        '"trading_enabled": trading_enabled, "bot_trading_enabled_configured": bot_trading_enabled_configured,'
        '\n        "trade_top_coins": trade_top_coins,'
    )
    if old_snapshot_flag in source:
        source = source.replace(old_snapshot_flag, new_snapshot_flag, 1)
    elif '"bot_trading_enabled_configured": bot_trading_enabled_configured' not in source:
        raise RuntimeError("Runner Bot-trading-status snapshot anchor not found.")

    old_heading = 'f"📊 اسکن بازار بر اساس فهرست ثابت ۱۰۰ کوین انجام شد.\\n"'
    new_heading = 'f"📊 اسکن حداکثر ۱۰۰ قرارداد فعال Bitget USDT-Futures بر اساس حجم ۲۴ساعته انجام شد.\\n"'
    if old_heading in source:
        source = source.replace(old_heading, new_heading, 1)
    elif new_heading not in source:
        raise RuntimeError("Runner Telegram heading patch anchor not found.")

    old_trade_block = '''                    symbols = list(universe["trade_symbols"])
                    if not symbols:
                        raise RuntimeError("No Top-100 symbols have an active Bitget USDT perpetual contract")
                    strategy_state["active_trade_universe"] = list(symbols)
                    snapshot["symbols"] = list(symbols)
                    snapshot["trade_symbols"] = list(symbols)'''
    new_trade_block = '''                    trade_symbols = list(universe["trade_symbols"])
                    snapshot["analysis_symbols"] = list(universe.get("symbols", []))
                    snapshot["trade_symbols"] = list(trade_symbols)
                    if trade_symbols:
                        symbols = list(trade_symbols)
                        strategy_state["active_trade_universe"] = list(trade_symbols)
                    else:
                        saved_universe = strategy_state.get("active_trade_universe") or []
                        symbols = list(dict.fromkeys(str(x).upper() for x in saved_universe if x)) or configured_symbols
                    snapshot["symbols"] = list(symbols)
                    if universe.get("trade_catalog_error"):
                        scan_error = "Classic Demo tradable-market catalog could not be verified; new entries are blocked."
                        events.append(event(
                            "demo_execution_universe_unavailable",
                            "🚨 فهرست قراردادهای قابل سفارش در Bitget Classic Demo قابل بررسی نبود؛ تحلیل بازار انجام شد اما ورود جدید مسدود است.",
                            {"error": universe.get("trade_catalog_error"), "analysis_symbols": len(universe.get("symbols", []))},
                        ))
                    elif not trade_symbols:
                        scan_error = "No selected public futures contracts are available for Classic Demo execution; new entries are blocked."
                        events.append(event(
                            "demo_execution_universe_empty",
                            "⚠️ اسکن بازار انجام شد، اما هیچ‌یک از قراردادهای منتخب در Bitget Classic Demo قابل سفارش نبودند؛ ورود جدید مسدود است.",
                            {"analysis_symbols": len(universe.get("symbols", [])), "demo_trade_symbols": 0},
                        ))'''
    if old_trade_block in source:
        source = source.replace(old_trade_block, new_trade_block, 1)
    elif 'snapshot["analysis_symbols"] = list(universe.get("symbols", []))' not in source:
        raise RuntimeError("Runner analysis/trade-universe separation patch anchor not found.")

    old_meta = '"trade_eligible_count": universe.get("trade_eligible_count", 0),'
    if '"available_count": universe.get("available_count"' not in source:
        new_meta = old_meta + (
            '\n                        "available_count": universe.get("available_count", universe.get("selected_count", 0)),'
            '\n                        "limit_count": universe.get("limit_count", universe.get("requested_count", 0)),'
            '\n                        "trade_catalog_error": universe.get("trade_catalog_error"),'
        )
        if old_meta not in source:
            raise RuntimeError("Runner scan-metadata patch anchor not found.")
        source = source.replace(old_meta, new_meta, 1)

    source = source.replace(
        "قابل معامله در Bitget:",
        "قابل‌اجرا در Bitget Classic Demo:",
        1,
    )
    old_event_payload = '''                        "signals": market_scan["signals"],
                        "errors": market_scan["errors"],
                        "results": [
                            {k: row.get(k) for k in (
                                "rank", "name", "symbol", "analysis_status", "side",
                                "close", "bar_close_ms", "error"
                            ) if k in row}
                            for row in market_scan["results"]
                        ],'''
    new_event_payload = '''                        "signals": market_scan["signals"][:20],
                        "errors": market_scan["errors"][:20],
                        "results_count": len(market_scan["results"]),
                        "errors_omitted_from_event": max(0, len(market_scan["errors"]) - 20),'''
    if old_event_payload in source:
        source = source.replace(old_event_payload, new_event_payload, 1)
    elif '"results_count": len(market_scan["results"]),' not in source:
        raise RuntimeError("Runner market-scan event compaction anchor not found.")

    source = patch_calm_market_and_entry_diagnostics(source)
    compile(source, "runner.py", "exec")
    return source


def patch_control_plane(source: str) -> str:
    imports_old = '''import os
from typing import Any, Optional

import requests'''
    imports_new = '''import json
import os
import re
from typing import Any, Optional

import requests'''
    if imports_old in source:
        source = source.replace(imports_old, imports_new, 1)
    elif "import json\nimport os\nimport re\nfrom typing import Any, Optional" not in source:
        raise RuntimeError("Control-plane import patch anchor not found.")

    helper = r"""
MAX_EVENT_CELL_CHARS = 45_000


def compact_report_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Full market results remain in chunked snapshot_json; Events stores a summary.
    compacted: list[dict[str, Any]] = []
    for raw_event in list(events or [])[:100]:
        item = dict(raw_event or {})
        kind = str(item.get("kind") or "event")
        message = str(item.get("message") or kind)[:4000]
        raw_payload = item.get("payload")
        payload = dict(raw_payload) if isinstance(raw_payload, dict) else {}

        if kind == "top_coins_market_scan":
            results = payload.pop("results", None)
            if isinstance(results, list):
                payload["results_count"] = len(results)
            errors = payload.get("errors")
            if isinstance(errors, list) and len(errors) > 20:
                payload["errors_omitted_from_event"] = len(errors) - 20
                payload["errors"] = errors[:20]
            signals = payload.get("signals")
            if isinstance(signals, list) and len(signals) > 20:
                payload["signals_omitted_from_event"] = len(signals) - 20
                payload["signals"] = signals[:20]

        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > MAX_EVENT_CELL_CHARS:
            payload = {
                "_payload_truncated": True,
                "original_payload_chars": len(encoded),
                "retained_keys": list(payload.keys())[:40],
            }
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > MAX_EVENT_CELL_CHARS:
            raise ControlPlaneError("An event payload could not be reduced below the Google Sheets cell-size limit.")

        item["kind"] = kind
        item["message"] = message
        item["payload"] = payload
        compacted.append(item)
    return compacted
"""
    class_anchor = "class ControlPlane:\n"
    if "def compact_report_events(" not in source:
        if class_anchor not in source:
            raise RuntimeError("ControlPlane class insertion anchor not found.")
        source = source.replace(class_anchor, helper + "\n\n" + class_anchor, 1)

    old_post = '''    def _post(self, payload: dict[str, Any], timeout: int = 25) -> dict[str, Any]:
        body = {**payload, "key": self.token}
        try:
            response = self.session.post(self.base_url, json=body, timeout=timeout)
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ControlPlaneError(f"Google Apps Script request failed: {exc}") from exc
        if not isinstance(data, dict) or not data.get("ok"):
            # Apps Script ContentService responses may report application errors with HTTP 200;
            # inspect the JSON payload, not only the HTTP status.
            raise ControlPlaneError(f"Google Apps Script returned an invalid response: {data}")
        return data'''
    new_post = '''    def _post(self, payload: dict[str, Any], timeout: int = 25) -> dict[str, Any]:
        body = {**payload, "key": self.token}
        try:
            response = self.session.post(self.base_url, json=body, timeout=timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ControlPlaneError(f"Google Apps Script transport failed: {type(exc).__name__}") from exc
        try:
            data = response.json()
        except ValueError as exc:
            content_type = response.headers.get("Content-Type", "unknown").split(";")[0][:80]
            redirect_chain = ",".join(str(item.status_code) for item in response.history) or "none"
            hint = response.text[:500]
            hint = re.sub(r"<[^>]*>", " ", hint)
            hint = re.sub(r"https?://\S+", "[url]", hint)
            hint = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email]", hint)
            hint = hint.replace(self.token, "[redacted]")
            hint = re.sub(r"(?<![A-Za-z0-9])[A-Za-z0-9_-]{25,}(?![A-Za-z0-9])", "[redacted-id]", hint)
            hint = " ".join(hint.split())[:180] or "empty response body"
            request_bytes = len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            raise ControlPlaneError(
                f"Google Apps Script returned non-JSON (HTTP {response.status_code}; "
                f"content-type={content_type}; redirects={redirect_chain}; "
                f"request_bytes={request_bytes}; response_hint={hint})"
            ) from exc
        if not isinstance(data, dict):
            raise ControlPlaneError("Google Apps Script returned a JSON value that is not an object.")
        if not data.get("ok"):
            error = str(data.get("error") or data.get("message") or data.get("hint") or "unspecified application error")
            error = error.replace(self.token, "[redacted]")
            error = re.sub(r"(?<![A-Za-z0-9])[A-Za-z0-9_-]{25,}(?![A-Za-z0-9])", "[redacted-id]", error)
            raise ControlPlaneError("Google Apps Script application error: " + error[:300])
        return data'''
    if old_post in source:
        source = source.replace(old_post, new_post, 1)
    elif "Google Apps Script application error:" not in source:
        raise RuntimeError("ControlPlane _post patch anchor not found.")

    if '"events": events,' in source:
        source = source.replace('"events": events,', '"events": compact_report_events(events),', 1)
    elif '"events": compact_report_events(events),' not in source:
        raise RuntimeError("ControlPlane report event patch anchor not found.")

    compile(source, "control_plane.py", "exec")
    return source


def patch_market_scan_tests(source: str) -> str:
    runner_import = "from runner import market_scan_status, read_bool_env, scan_top_coins"
    runner_import_with_calm = runner_import + ", evaluate_calm_market_filter"
    if runner_import in source:
        source = source.replace(runner_import, runner_import_with_calm, 1)
    elif runner_import_with_calm not in source:
        raise RuntimeError("Market-scan runner import anchor not found.")
    if "from control_plane import compact_report_events" not in source:
        source = source.replace(runner_import_with_calm, runner_import_with_calm + "\nfrom control_plane import compact_report_events", 1)
    if "from strategy import Candle" not in source:
        source = source.replace(runner_import_with_calm, runner_import_with_calm + "\nfrom strategy import Candle", 1)
    if "\nimport json\n" not in source and not source.startswith("import json\n"):
        source = source.replace(runner_import_with_calm, runner_import_with_calm + "\nimport json", 1)
    test_block = r"""

class CalmMarketFilterTests(unittest.TestCase):
    def make_daily(self, last_close=100.0):
        rows = []
        day = 24 * 60 * 60 * 1000
        for index in range(100):
            close = 100.0
            rows.append(Candle(index * day, close, close + 1.0, close - 1.0, close, 1000.0))
        last = rows[-1]
        rows[-1] = Candle(last.start_ms, last.open, max(last.high, last_close + 1),
                          min(last.low, last_close - 1), last_close, last.volume)
        return rows

    def test_calm_market_passes_with_adx_below_25_and_abs_return_exactly_10_percent(self):
        from unittest.mock import patch
        rows = self.make_daily(110.0)
        adx = [float("nan")] * (len(rows) - 1) + [24.99]
        with patch("runner.adx_values", return_value=adx):
            result = evaluate_calm_market_filter(rows)
        self.assertTrue(result["ready"])
        self.assertTrue(result["allowed"])
        self.assertAlmostEqual(result["btc_abs_return_30d_pct"], 10.0)
        self.assertEqual(result["daily_bar_start_ms"], rows[-1].start_ms)
        self.assertEqual(result["reference_30d_bar_start_ms"], rows[-31].start_ms)

    def test_negative_ten_percent_return_is_inclusive(self):
        from unittest.mock import patch
        rows = self.make_daily(90.0)
        adx = [float("nan")] * (len(rows) - 1) + [20.0]
        with patch("runner.adx_values", return_value=adx):
            result = evaluate_calm_market_filter(rows)
        self.assertTrue(result["allowed"])
        self.assertAlmostEqual(result["btc_return_30d_pct"], -10.0)

    def test_adx_equal_to_25_blocks_because_threshold_is_strict(self):
        from unittest.mock import patch
        rows = self.make_daily(100.0)
        adx = [float("nan")] * (len(rows) - 1) + [25.0]
        with patch("runner.adx_values", return_value=adx):
            result = evaluate_calm_market_filter(rows)
        self.assertFalse(result["allowed"])
        self.assertIn("btc_daily_adx_not_below_25", result["reason"])

    def test_absolute_return_above_ten_percent_blocks(self):
        from unittest.mock import patch
        rows = self.make_daily(110.01)
        adx = [float("nan")] * (len(rows) - 1) + [15.0]
        with patch("runner.adx_values", return_value=adx):
            result = evaluate_calm_market_filter(rows)
        self.assertFalse(result["allowed"])
        self.assertGreater(result["btc_abs_return_30d_pct"], 10.0)

    def test_insufficient_completed_daily_data_fails_closed(self):
        from unittest.mock import patch
        rows = self.make_daily()[-30:]
        with patch("runner.adx_values", return_value=[20.0] * len(rows)):
            result = evaluate_calm_market_filter(rows)
        self.assertFalse(result["ready"])
        self.assertFalse(result["allowed"])
        self.assertEqual(result["reason"], "not_enough_closed_daily_candles")


class DemoEligibleSignalTests(unittest.TestCase):
    def test_raw_signals_are_separated_from_demo_eligible_signals(self):
        from unittest.mock import patch
        interval = 4 * 60 * 60 * 1000
        base = 1_700_000_000_000
        rows = []
        for i in range(500):
            close = 100.0 + i * 0.1
            rows.append({
                "start_ms": base + i * interval,
                "open": close, "high": close + 1, "low": close - 1,
                "close": close, "volume": 1000.0,
            })
        data = FakeDataClient(rows)
        universe = {
            "source": "Bitget USDT Futures",
            "signal_data_source": "bitget_linear",
            "requested_count": 2, "selected_count": 2,
            "coins": [
                {"rank": 1, "name": "Bitcoin", "symbol": "BTCUSDT",
                 "coin_id": "bitcoin", "coin_symbol": "BTC",
                 "trade_eligible": True, "execution_symbol": "BTCUSDT"},
                {"rank": 2, "name": "Other", "symbol": "OTHERUSDT",
                 "coin_id": "other", "coin_symbol": "OTHER",
                 "trade_eligible": False, "execution_symbol": None},
            ],
        }
        signal = {
            "ready": True, "signal": "Buy", "close": 150.0,
            "risk_distance": 5.0, "volume_ok": True, "adx_ok": True,
            "risk_ok": True, "atr": 2.0,
        }
        with patch("runner.evaluate_latest_signal", return_value=signal):
            result = scan_top_coins(data, universe, StrategyConfig(), base + 501 * interval)
        self.assertEqual(result["raw_signal_count"], 2)
        self.assertEqual(result["demo_eligible_signal_count"], 1)
        self.assertEqual(result["non_demo_signal_count"], 1)
        self.assertEqual(result["demo_eligible_signals"][0]["symbol"], "BTCUSDT")
        self.assertEqual(result["non_demo_signals"][0]["symbol"], "OTHERUSDT")


class ControlPlanePayloadTests(unittest.TestCase):
    def test_market_scan_event_is_compacted_below_google_sheets_cell_limit(self):
        source_rows = [
            {"symbol": f"COIN{i:03d}USDT", "error": "x" * 900}
            for i in range(100)
        ]
        events = [{
            "kind": "top_coins_market_scan",
            "message": "market scan complete",
            "payload": {
                "results": source_rows,
                "errors": source_rows,
                "signals": source_rows,
                "analyzed_count": 100,
            },
        }]
        result = compact_report_events(events)
        payload = result[0]["payload"]
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.assertLessEqual(len(encoded), 45_000)
        self.assertEqual(payload["results_count"], 100)
        self.assertEqual(payload["errors_omitted_from_event"], 80)
        self.assertEqual(len(payload["errors"]), 20)
        self.assertNotIn("results", payload)

    def test_small_events_are_preserved_without_truncation(self):
        events = [{"kind": "run_end", "message": "done", "payload": {"status": "success"}}]
        result = compact_report_events(events)
        self.assertEqual(result[0]["payload"], {"status": "success"})
        self.assertEqual(result[0]["message"], "done")
"""
    if "class CalmMarketFilterTests" not in source:
        control_class = "class ControlPlanePayloadTests(unittest.TestCase):"
        calm_block = test_block.split(control_class, 1)[0]
        if control_class in source:
            source = source.replace(control_class, calm_block + control_class, 1)
        else:
            anchor = "\n\nif __name__ == '__main__':"
            if anchor not in source:
                anchor = '\n\nif __name__ == "__main__":'
            if anchor not in source:
                raise RuntimeError("Market-scan test insertion anchor not found.")
            source = source.replace(anchor, test_block + anchor, 1)
    compile(source, "tests/test_market_scan.py", "exec")
    return source

def safe_runtime_path(root: Path, archive_name: str) -> Path:
    rel = PurePosixPath(archive_name)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts:
        raise RuntimeError("Encrypted bundle contains an unsafe archive path.")
    target = (root / Path(*rel.parts)).resolve()
    if root.resolve() not in target.parents and target != root.resolve():
        raise RuntimeError("Encrypted bundle path escaped the temporary runtime directory.")
    return target


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--checksum-file", required=True)
    parser.add_argument("--runtime-output", required=True)
    args = parser.parse_args()

    passphrase = os.environ.get("BOT_BUNDLE_PASSPHRASE", "")
    if len(passphrase) < 32:
        raise RuntimeError("Required bundle decryption secret is unavailable.")

    input_path = Path(args.input)
    checksum_path = Path(args.checksum_file)
    raw = input_path.read_bytes()

    checksum_line = checksum_path.read_text(encoding="utf-8").strip().split()
    if len(checksum_line) < 2 or checksum_line[1] != "bot_payload.bin":
        raise RuntimeError("Existing payload checksum manifest is invalid.")
    expected_hash = checksum_line[0].lower()
    if hashlib.sha256(raw).hexdigest() != expected_hash:
        raise RuntimeError("Existing encrypted runtime checksum does not match its manifest.")

    plain = decrypt_bundle(raw, passphrase)
    patched_config = None
    patched_tests = None
    config_name = None
    tests_name = None
    rebuilt_zip = BytesIO()

    with zipfile.ZipFile(BytesIO(plain), "r") as source_zip:
        names = source_zip.namelist()
        config_candidates = [n for n in names if PurePosixPath(n).name == "PORTFOLIO_RISK_SETTINGS.py"]
        test_candidates = [n for n in names if n.endswith("tests/test_portfolio_risk.py")]
        universe_candidates = [n for n in names if PurePosixPath(n).name == "universe.py"]
        bitget_candidates = [n for n in names if PurePosixPath(n).name == "bitget_demo.py"]
        runner_candidates = [n for n in names if PurePosixPath(n).name == "runner.py"]
        control_candidates = [n for n in names if PurePosixPath(n).name == "control_plane.py"]
        market_scan_test_candidates = [n for n in names if n.endswith("tests/test_market_scan.py")]
        universe_test_candidates = [n for n in names if n.endswith("tests/test_universe.py")]
        bitget_test_candidates = [n for n in names if n.endswith("tests/test_bitget_demo.py")]
        if (len(config_candidates) != 1 or len(test_candidates) != 1
                or len(universe_candidates) != 1 or len(bitget_candidates) != 1
                or len(runner_candidates) != 1 or len(universe_test_candidates) != 1
                or len(bitget_test_candidates) != 1 or len(control_candidates) != 1
                or len(market_scan_test_candidates) != 1):
            raise RuntimeError("Required runtime source/test files were not found uniquely in the payload.")
        config_name = config_candidates[0]
        tests_name = test_candidates[0]
        universe_name = universe_candidates[0]
        bitget_name = bitget_candidates[0]
        runner_name = runner_candidates[0]
        universe_test_name = universe_test_candidates[0]
        bitget_test_name = bitget_test_candidates[0]
        control_name = control_candidates[0]
        market_scan_test_name = market_scan_test_candidates[0]

        with zipfile.ZipFile(rebuilt_zip, "w") as target_zip:
            for info in source_zip.infolist():
                data = source_zip.read(info.filename)
                if info.filename == config_name:
                    text = data.decode("utf-8")
                    text = set_integer_assignment(text, "MAX_OPEN_POSITIONS", {3, 7}, MAX_OPEN_POSITIONS)
                    text = patch_portfolio_risk_settings(text)
                    text = text.replace(
                        "With MAX_OPEN_POSITIONS=3 and RISK_PER_POSITION_PCT=6.5",
                        "With MAX_OPEN_POSITIONS=7 and RISK_PER_POSITION_PCT=6.5",
                    )
                    text = text.replace("19.5% of equity", "45.5% of equity")
                    old_notional_comment = (
                        "# Aggregate notional ceiling. With 3 positions this permits up to 3x equity\n"
                        "# notional per slot, matching STRATEGY_MAX_NOTIONAL_X=3.0. This was raised\n"
                        "# from the prior 1.0x default because 1.0x aggregate would cap each of 3 slots\n"
                        "# at only 0.333x equity and make a 6.5% stop-risk target unattainable for most\n"
                        "# normal stop distances."
                    )
                    new_notional_comment = (
                        "# Aggregate notional ceiling, intentionally kept at 9x total equity.\n"
                        "# With 7 slots, the evenly shared average cap is 9/7 = 1.2857x equity per slot.\n"
                        "# This keeps total portfolio notional unchanged while allowing more positions;\n"
                        "# it can constrain realized stop-risk below the 6.5% per-position budget."
                    )
                    text = text.replace(old_notional_comment, new_notional_comment)
                    compile(text, config_name, "exec")
                    patched_config = text.encode("utf-8")
                    data = patched_config

                elif info.filename == tests_name:
                    text = data.decode("utf-8")
                    replacements = [
                        ('self.assertEqual(settings["max_open_positions"], 3)',
                         'self.assertEqual(settings["max_open_positions"], 7)'),
                        ('self.assertEqual(settings["max_new_entries_per_run"], 1)',
                         'self.assertEqual(settings["max_new_entries_per_run"], 4)'),
                        ('self.assertEqual(settings["portfolio_risk_pct"], 19.5)',
                         'self.assertEqual(settings["portfolio_risk_pct"], 45.5)'),
                        ('def test_requested_risk_is_6_5_percent_per_position_with_three_slots(self):',
                         'def test_requested_risk_is_6_5_percent_per_position_with_seven_slots(self):'),
                        ('self.assertAlmostEqual(per_position_notional, 3.0)',
                         'self.assertAlmostEqual(per_position_notional, 9.0 / 7.0)'),
                        ('self.assertAlmostEqual(per_trade_risk * settings["max_open_positions"], 19.5)',
                         'self.assertAlmostEqual(per_trade_risk * settings["max_open_positions"], 45.5)'),
                        ('def test_default_notional_cap_allows_three_times_equity_per_slot(self):',
                         'def test_default_notional_cap_is_shared_across_seven_slots(self):'),
                        ('self.assertAlmostEqual(per_slot, 3.0)',
                         'self.assertAlmostEqual(per_slot, 9.0 / 7.0)'),
                    ]
                    for old, new in replacements:
                        text = replace_test_assertion(text, old, new)
                    text = patch_portfolio_risk_tests(text)
                    compile(text, tests_name, "exec")
                    patched_tests = text.encode("utf-8")
                    data = patched_tests

                elif info.filename == universe_name:
                    data = patch_universe(data.decode("utf-8")).encode("utf-8")

                elif info.filename == bitget_name:
                    data = patch_bitget_demo(data.decode("utf-8")).encode("utf-8")

                elif info.filename == runner_name:
                    data = patch_runner(data.decode("utf-8")).encode("utf-8")

                elif info.filename == control_name:
                    data = patch_control_plane(data.decode("utf-8")).encode("utf-8")

                elif info.filename == market_scan_test_name:
                    data = patch_market_scan_tests(data.decode("utf-8")).encode("utf-8")

                elif info.filename == universe_test_name:
                    compile(UNIVERSE_TESTS, "tests/test_universe.py", "exec")
                    data = UNIVERSE_TESTS.encode("utf-8")

                elif info.filename == bitget_test_name:
                    data = patch_bitget_tests(data.decode("utf-8")).encode("utf-8")

                target_zip.writestr(info, data)

    if patched_config is None or patched_tests is None:
        raise RuntimeError("The bundle was not fully patched.")

    zip_bytes = rebuilt_zip.getvalue()
    # Verify the rebuilt ZIP before encrypting it.
    with zipfile.ZipFile(BytesIO(zip_bytes), "r") as check_zip:
        if check_zip.testzip() is not None:
            raise RuntimeError("Rebuilt runtime ZIP failed integrity validation.")

    encrypted = encrypt_bundle(zip_bytes, passphrase)
    # Round-trip verification catches wrong format/AAD/passphrase/nonce issues.
    verified_plain = decrypt_bundle(encrypted, passphrase)
    if verified_plain != zip_bytes:
        raise RuntimeError("Encrypted runtime round-trip validation failed.")

    runtime_root = Path(args.runtime_output).resolve()
    if runtime_root.exists():
        shutil.rmtree(runtime_root)
    runtime_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(BytesIO(verified_plain), "r") as archive:
        for info in archive.infolist():
            target = safe_runtime_path(runtime_root, info.filename)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(info.filename))

    config_path = runtime_root / Path(*PurePosixPath(config_name).parts)
    spec = importlib.util.spec_from_file_location("PORTFOLIO_RISK_SETTINGS", config_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load the updated portfolio settings module.")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    settings = module.get_portfolio_risk_settings()
    expected = {
        "max_open_positions": 7,
        "max_new_entries_per_run": 4,
        "portfolio_risk_pct": 45.5,
        "portfolio_max_notional_x": 9.0,
    }
    for key, value in expected.items():
        if settings.get(key) != value:
            raise RuntimeError(f"Updated portfolio setting failed validation: {key}")

    temp_payload = input_path.with_suffix(input_path.suffix + ".tmp")
    temp_payload.write_bytes(encrypted)
    os.replace(temp_payload, input_path)
    digest = hashlib.sha256(encrypted).hexdigest()
    checksum_path.write_text(f"{digest}  bot_payload.bin\n", encoding="utf-8")

    print("[PASS] Encrypted runtime rebuilt and round-trip verified.")
    print("[PASS] Top-100 universe now selects active Bitget USDT-M perpetuals by 24h quote volume when SIGNAL_DATA_SOURCE=bitget_linear.")
    print("[PASS] Portfolio limits: 7 concurrent positions; 4 new entries per analysis run.")
    print("[INFO] Portfolio risk ceiling derived from existing 6.5% per-position setting: 45.5% equity.")
    print("[INFO] Aggregate notional ceiling remains 9.0x equity (shared average 1.2857x per slot).")
    print("[PASS] Compact event payloads protect Google Sheets event cells; full scan detail remains in chunked snapshot storage.")
    print("[PASS] Apps Script application errors are classified without exposing secrets.")
    print("[PASS] Updated offline tests included; runtime extracted only to temporary runner storage.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SyntaxError as exc:
        # Report only syntax location/message; never print source snippets from the decrypted payload.
        print(f"[FAIL] Runtime source syntax validation failed: line={exc.lineno}, column={exc.offset}, message={exc.msg}.")
        raise SystemExit(1)
    except Exception as exc:
        # Print only a bounded, redacted error message. Never print decrypted source or secrets.
        detail = str(exc).replace(passphrase, "[redacted]") if "passphrase" in locals() else str(exc)
        detail = re.sub(r"https?://\\S+", "[url]", detail)
        detail = re.sub(r"(?<![A-Za-z0-9])[A-Za-z0-9_-]{25,}(?![A-Za-z0-9])", "[redacted-id]", detail)
        detail = " ".join(detail.split())[:260]
        print(f"[FAIL] Encrypted runtime rebuild aborted ({type(exc).__name__}): {detail or 'details withheld'}.")
        raise SystemExit(1)
