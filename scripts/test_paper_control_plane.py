"""Offline tests for reliable and idempotent Apps Script report delivery."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import requests

from scripts import paper_control_plane as client


class FakeResponse:
    def __init__(self, data=None, status_code=200):
        self.data = data or {"ok": True}
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            error = requests.HTTPError(f"HTTP {self.status_code}")
            error.response = self
            raise error

    def json(self):
        return self.data


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.headers = {}
        self.calls = []

    def post(self, url, json, timeout):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if isinstance(outcome, FakeResponse):
            outcome.data["request_id"] = json.get("request_id")
            outcome.data["idempotency_protocol"] = "request_id-v1"
        return outcome


class ControlPlaneTests(unittest.TestCase):
    def make_client(self, outcomes):
        with patch.dict(os.environ, {
            "GOOGLE_APPS_SCRIPT_URL": "https://script.google.com/macros/s/test/exec",
            "CONTROL_PLANE_TOKEN": "test-control-plane-token"
        }):
            instance = client.ControlPlane()
        instance.session = FakeSession(outcomes)
        return instance

    def test_completed_run_always_has_run_end(self):
        instance = self.make_client([FakeResponse({"ok": True})])
        instance.report(events=[{"kind": "run_start", "message": "start"}],
                        strategy_state={}, snapshot={"run_finished_at": "2026-12-09T12:00:00Z",
                                                      "run_status": "success"})
        sent = instance.session.calls[0]["json"]
        self.assertEqual(len([e for e in sent["events"] if e["kind"] == "run_end"]), 1)
        self.assertTrue(sent["events"][-1]["payload"]["recovered_by_control_plane"])

    def test_startup_report_does_not_invent_run_end(self):
        instance = self.make_client([FakeResponse({"ok": True})])
        instance.report(events=[{"kind": "run_start"}], strategy_state={},
                        snapshot={"run_started_at": "2026-12-09T12:00:00Z"})
        sent = instance.session.calls[0]["json"]
        self.assertFalse(any(e.get("kind") == "run_end" for e in sent["events"]))

    def test_timeout_retry_reuses_same_idempotency_key(self):
        instance = self.make_client([requests.Timeout("simulated"), FakeResponse({"ok": True})])
        with patch.object(client.time, "sleep", return_value=None):
            instance.report(events=[], strategy_state={}, snapshot={"run_finished_at": "done"})
        self.assertEqual(len(instance.session.calls), 2)
        first = instance.session.calls[0]["json"]["request_id"]
        second = instance.session.calls[1]["json"]["request_id"]
        self.assertEqual(first, second)
        self.assertEqual(instance.session.calls[0]["timeout"], (10, 60))

    def test_in_progress_response_is_retried(self):
        instance = self.make_client([
            FakeResponse({"ok": False, "retryable": True, "error": "report_in_progress"}),
            FakeResponse({"ok": True, "duplicate": True})
        ])
        with patch.object(client.time, "sleep", return_value=None):
            result = instance.report(events=[], strategy_state={}, snapshot={})
        self.assertTrue(result["duplicate"])
        self.assertEqual(len(instance.session.calls), 2)
        self.assertEqual(
            instance.session.calls[0]["json"]["request_id"],
            instance.session.calls[1]["json"]["request_id"]
        )

    def test_non_retryable_auth_error_fails_without_retries(self):
        instance = self.make_client([FakeResponse({"ok": False, "error": "unauthorized"})])
        with self.assertRaises(client.ControlPlaneError):
            instance.report(events=[], strategy_state={}, snapshot={})
        self.assertEqual(len(instance.session.calls), 1)

    def test_old_apps_script_without_idempotency_ack_is_rejected(self):
        instance = self.make_client([FakeResponse({"ok": True})])
        # Simulate a stale deployment that accepts reports but ignores request_id.
        def stale_post(url, json, timeout):
            instance.session.calls.append({"url": url, "json": json, "timeout": timeout})
            return FakeResponse({"ok": True, "events_saved": len(json.get("events", []))})
        instance.session.post = stale_post
        with self.assertRaisesRegex(client.ControlPlaneError, "deployment is outdated"):
            instance.report(events=[], strategy_state={}, snapshot={})


if __name__ == "__main__":
    unittest.main()
