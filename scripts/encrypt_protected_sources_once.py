#!/usr/bin/env python3
"""One-time conversion of plaintext paper engine sources into AES-GCM ciphertext.

This script runs only in GitHub Actions. Plaintext is read from the checkout,
encrypted with BOT_BUNDLE_PASSPHRASE, round-trip verified in temporary storage,
and removed from the working tree before the workflow commits the ciphertext.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from decrypt_protected_source import decrypt_file, encrypt_file

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (
    ("scripts/paper_runner.py", "scripts/secure_source/paper_runner.py.enc", "paper_runner.py"),
    ("scripts/test_paper_runner.py", "scripts/secure_source/test_paper_runner.py.enc", "test_paper_runner.py"),
)


def main() -> int:
    passphrase = os.environ.get("BOT_BUNDLE_PASSPHRASE", "")
    if len(passphrase) < 32:
        raise SystemExit("BOT_BUNDLE_PASSPHRASE is missing or too short.")

    for source_rel, encrypted_rel, label in SOURCES:
        source = ROOT / source_rel
        encrypted = ROOT / encrypted_rel
        if not source.is_file():
            raise SystemExit("Expected plaintext source is missing: " + source_rel)
        if encrypted.exists():
            raise SystemExit("Encrypted source already exists; refusing to overwrite: " + encrypted_rel)

        original = source.read_bytes()
        with tempfile.TemporaryDirectory(prefix="b1d-source-verify-") as temp_dir:
            temp_plain = Path(temp_dir) / label
            encrypt_file(source, encrypted, passphrase, label)
            decrypt_file(encrypted, temp_plain, passphrase, label)
            recovered = temp_plain.read_bytes()
            if hashlib.sha256(original).digest() != hashlib.sha256(recovered).digest():
                raise SystemExit("AES-GCM round-trip checksum mismatch for " + label)
            if recovered != original:
                raise SystemExit("AES-GCM round-trip byte comparison failed for " + label)
        source.unlink()
        print("[PASS] Encrypted and byte-verified protected source: " + label)

    print("[PASS] Plaintext strategy wrapper and test files removed from the current worktree.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        # Never disclose secret material or full source text.
        message = " ".join(str(exc).split())[:180]
        print("[FAIL] Source protection failed (" + type(exc).__name__ + "): " + message)
        raise SystemExit(1)
