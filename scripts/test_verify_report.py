from __future__ import annotations

import unittest
from datetime import datetime, timezone

from scripts.verify_report import market_signal_rejection_counts, parse_utc_timestamp, report_freshness_issue


class ReportFreshnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 9, 15, 0, 0, tzinfo=timezone.utc)

    def test_accepts_runtime_utc_timestamp(self) -> None:
        parsed = parse_utc_timestamp("2026-12-09 14:59:30 UTC")
        self.assertEqual(parsed, datetime(2026, 12, 9, 14, 59, 30, tzinfo=timezone.utc))

    def test_accepts_iso_utc_timestamp(self) -> None:
        parsed = parse_utc_timestamp("2026-12-09T14:59:30Z")
        self.assertEqual(parsed, datetime(2026, 12, 9, 14, 59, 30, tzinfo=timezone.utc))

    def test_fresh_report_is_accepted(self) -> None:
        self.assertIsNone(report_freshness_issue("2026-12-09 14:59:30 UTC", self.now))

    def test_stale_report_is_rejected(self) -> None:
        issue = report_freshness_issue("2026-12-09 14:30:00 UTC", self.now)
        self.assertIn("stale", issue or "")

    def test_future_report_is_rejected(self) -> None:
        issue = report_freshness_issue("2026-12-09 15:05:00 UTC", self.now)
        self.assertIn("future", issue or "")

    def test_invalid_timestamp_is_rejected(self) -> None:
        issue = report_freshness_issue("not-a-timestamp", self.now)
        self.assertIn("unsupported", issue or "")

    def test_market_signal_rejection_counts_show_why_signals_are_absent(self) -> None:
        market = {
            "results": [
                {"analysis_status": "ready", "signal": {
                    "ready": True, "volume_ok": False, "risk_ok": True,
                    "adx_ok": True, "flat": True, "close": 100, "upper_channel": 105, "lower_channel": 95,
                }},
                {"analysis_status": "ready", "signal": {
                    "ready": True, "volume_ok": True, "risk_ok": False,
                    "adx_ok": False, "flat": False, "close": 110, "upper_channel": 105, "lower_channel": 95,
                }},
                {"analysis_status": "error", "error": "market data unavailable"},
            ]
        }
        result = market_signal_rejection_counts(market)
        self.assertEqual(result["analysis_error"], 1)
        self.assertEqual(result["volume_filter_failed"], 1)
        self.assertEqual(result["stop_distance_filter_failed"], 1)
        self.assertEqual(result["daily_adx_filter_failed"], 1)
        self.assertEqual(result["symbol_not_flat"], 1)
        self.assertEqual(result["no_donchian_breakout"], 1)


if __name__ == "__main__":
    unittest.main()
