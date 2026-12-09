from __future__ import annotations

import unittest
from datetime import datetime, timezone

from scripts.verify_report import parse_utc_timestamp, report_freshness_issue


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


if __name__ == "__main__":
    unittest.main()
