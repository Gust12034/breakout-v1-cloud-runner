#!/usr/bin/env python3
"""Apply Pine-parity safety edits to decrypted paper_runner.py in ephemeral CI storage."""
from __future__ import annotations

import argparse
from pathlib import Path

OLD_DEFAULT = 'calm_filter_enabled = read_bool_env("CALM_MARKET_FILTER_ENABLED", True)'
NEW_DEFAULT = 'calm_filter_enabled = read_bool_env("CALM_MARKET_FILTER_ENABLED", False)'

OLD_EVENT_BLOCK = '''        if not monitor_only:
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
'''

NEW_EVENT_BLOCK = '''        # Report Calm only after signal analysis. A closed optional gate is not
        # a blocked trade unless at least one Pine signal actually exists.
'''

INSERT_BEFORE = '        snapshot["analysis_performed"] = not monitor_only\n'
INSERT_BLOCK = '''        if not monitor_only and calm_filter.get("allowed") is True:
            events.append(event(
                "calm_market_filter_passed",
                "✅ فیلتر اختیاری Calm Market تأیید شد؛ ورودهای جدید طبق استراتژی مجازند.",
                calm_filter,
            ))
        elif not monitor_only and signals:
            events.append(event(
                "calm_market_filter_blocked",
                f"⛔ فیلتر اختیاری Calm Market تعداد {len(signals)} سیگنال واقعی را مسدود کرد؛ مدیریت پوزیشن‌های باز ادامه دارد.",
                {**calm_filter, "blocked_signal_count": len(signals)},
            ))
'''


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"{label}: expected exactly one match, found {count}")
    return source.replace(old, new, 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    source = args.source.read_text(encoding="utf-8")
    source = replace_once(source, OLD_DEFAULT, NEW_DEFAULT, "Calm default")
    source = replace_once(source, OLD_EVENT_BLOCK, NEW_EVENT_BLOCK, "Premature Calm notification")
    source = replace_once(source, INSERT_BEFORE, INSERT_BLOCK + INSERT_BEFORE, "Signal-aware Calm notification")
    if 'read_bool_env("CALM_MARKET_FILTER_ENABLED", False)' not in source:
        raise RuntimeError("Pine-parity default was not applied")
    if "elif not monitor_only and signals:" not in source:
        raise RuntimeError("Calm block notification is not conditional on actual signals")
    compile(source, str(args.source), "exec")
    args.source.write_text(source, encoding="utf-8")
    print("[PASS] Protected paper runner defaults the non-Pine Calm Market gate to OFF.")
    print("[PASS] Calm Market block notification is emitted only when actual Pine signals exist.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
