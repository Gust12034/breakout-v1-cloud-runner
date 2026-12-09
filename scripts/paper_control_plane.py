"""Reliable Google Apps Script control-plane client for the encrypted paper runtime.

Reports use a stable idempotency key across retries. The Apps Script endpoint
must implement request_id deduplication before enabling report retries.
"""
from __future__ import annotations

import os
import time
import uuid
from typing import Any, Optional

import requests


class ControlPlaneError(RuntimeError):
    pass


RETRYABLE_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}


class ControlPlane:
    def __init__(self) -> None:
        self.base_url = os.environ.get("GOOGLE_APPS_SCRIPT_URL", "").strip()
        self.token = os.environ.get("CONTROL_PLANE_TOKEN", "")
        if not self.base_url or not self.token:
            raise ValueError("GOOGLE_APPS_SCRIPT_URL and CONTROL_PLANE_TOKEN are required")
        if not self.base_url.startswith("https://script.google.com/") or not self.base_url.endswith("/exec"):
            raise ValueError("GOOGLE_APPS_SCRIPT_URL must be the deployed Google Apps Script URL ending in /exec")
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json"})

    @staticmethod
    def _retry_delay(attempt: int) -> None:
        time.sleep(min(2 ** (attempt + 1), 8))

    def _post(
        self,
        payload: dict[str, Any],
        timeout: int = 25,
        retries: int = 0,
        retry_retryable_response: bool = False,
    ) -> dict[str, Any]:
        body = {**payload, "key": self.token}
        for attempt in range(retries + 1):
            try:
                response = self.session.post(self.base_url, json=body, timeout=(10, timeout))
                status = int(getattr(response, "status_code", 200))

                if status in RETRYABLE_HTTP_CODES:
                    if attempt < retries:
                        self._retry_delay(attempt)
                        continue
                    raise ControlPlaneError(f"Google Apps Script returned transient HTTP {status} after retries")
                response.raise_for_status()
                try:
                    data = response.json()
                except ValueError as exc:
                    if attempt < retries:
                        self._retry_delay(attempt)
                        continue
                    raise ControlPlaneError("Google Apps Script returned a non-JSON response") from exc

                if isinstance(data, dict) and data.get("retryable") is True and retry_retryable_response:
                    if attempt < retries:
                        self._retry_delay(attempt)
                        continue
                    raise ControlPlaneError("Google Apps Script report is still being processed after retries")
                if not isinstance(data, dict) or not data.get("ok"):
                    error = data.get("error", "invalid_response") if isinstance(data, dict) else "invalid_response"
                    raise ControlPlaneError(f"Google Apps Script rejected the request ({error})")
                return data

            except ControlPlaneError:
                raise
            except requests.RequestException as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                retryable = isinstance(exc, (requests.Timeout, requests.ConnectionError)) or status in RETRYABLE_HTTP_CODES
                if retryable and attempt < retries:
                    self._retry_delay(attempt)
                    continue
                if status in RETRYABLE_HTTP_CODES:
                    raise ControlPlaneError(f"Google Apps Script transport failed after retries (HTTP {status})") from exc
                raise ControlPlaneError(f"Google Apps Script transport failed: {type(exc).__name__}") from exc

        raise ControlPlaneError("Google Apps Script request exhausted its retry budget")

    def get_state(self) -> dict[str, Any]:
        data = self._post({"action": "state"})
        return {
            "paused": bool(data.get("paused", False)),
            "strategy_state": data.get("strategy_state") or {},
            "snapshot": data.get("snapshot") or {},
        }

    def report(
        self,
        *,
        events: list[dict[str, Any]],
        strategy_state: dict[str, Any],
        snapshot: dict[str, Any],
    ) -> dict[str, Any]:
        report_events = [dict(item) if isinstance(item, dict) else {} for item in (events or [])]
        report_snapshot = snapshot if isinstance(snapshot, dict) else {}

        # Defensive lifecycle invariant: every completed run must persist run_end,
        # even if an older runner payload omitted the event.
        if report_snapshot.get("run_finished_at") and not any(
            str(item.get("kind") or "") == "run_end" for item in report_events
        ):
            status = str(report_snapshot.get("run_status") or "unknown")
            report_events.append({
                "kind": "run_end",
                "message": "اجرای شبیه‌سازی داخلی پایان یافت؛ وضعیت: " + status,
                "payload": {
                    "status": status,
                    "mode": "PAPER_SIMULATION",
                    "new_entries_this_run": report_snapshot.get("new_entries_this_run", 0),
                    "recovered_by_control_plane": True,
                },
            })

        # One ID is generated per logical report, not per HTTP attempt. Apps Script
        # records it so a timed-out request can be retried without duplicate rows.
        request_id = uuid.uuid4().hex
        result = self._post(
            {
                "action": "report",
                "request_id": request_id,
                "events": report_events,
                "strategy_state": strategy_state,
                "snapshot": report_snapshot,
            },
            timeout=60,
            retries=3,
            retry_retryable_response=True,
        )
        # Require proof that the deployed Apps Script understands idempotency.
        # An older /exec deployment may accept request_id but silently ignore it.
        if result.get("request_id") != request_id or result.get("idempotency_protocol") != "request_id-v1":
            raise ControlPlaneError(
                "Apps Script deployment is outdated: report request_id acknowledgement is missing; "
                "deploy the current Code.gs before running the Bot"
            )
        return result


def event(kind: str, message: str, payload: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return {"kind": kind, "message": message, "payload": payload or {}}
