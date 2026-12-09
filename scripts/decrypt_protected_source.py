#!/usr/bin/env python3
"""AES-256-GCM encrypt/decrypt utility for proprietary source modules.

The key is never read from a file or command-line argument; it is supplied only
through BOT_BUNDLE_PASSPHRASE. Plaintext is written only to a caller-selected
temporary path during the build or export workflow.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

MAGIC = b"B1SRCENC1"
AAD_PREFIX = b"Breakout-V1-Protected-Source-v1:"
KDF_ITERATIONS = 600_000


def crypto_modules():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    return hashes, AESGCM, PBKDF2HMAC


def derive_key(passphrase: str, salt: bytes) -> bytes:
    hashes, _, PBKDF2HMAC = crypto_modules()
    return PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=KDF_ITERATIONS,
    ).derive(passphrase.encode("utf-8"))


def associated_data(label: str) -> bytes:
    if not label or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in label):
        raise ValueError("A safe, non-empty source label is required.")
    return AAD_PREFIX + label.encode("ascii")


def encrypt_file(source: Path, destination: Path, passphrase: str, label: str) -> None:
    _, AESGCM, _ = crypto_modules()
    plain = source.read_bytes()
    salt = os.urandom(16)
    nonce = os.urandom(12)
    cipher = AESGCM(derive_key(passphrase, salt)).encrypt(nonce, plain, associated_data(label))
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(MAGIC + salt + nonce + cipher)


def decrypt_file(source: Path, destination: Path, passphrase: str, label: str) -> None:
    _, AESGCM, _ = crypto_modules()
    raw = source.read_bytes()
    if len(raw) < len(MAGIC) + 16 + 12 + 16 or not raw.startswith(MAGIC):
        raise RuntimeError("Protected source file has an invalid encrypted header.")
    offset = len(MAGIC)
    salt = raw[offset:offset + 16]
    nonce = raw[offset + 16:offset + 28]
    cipher = raw[offset + 28:]
    try:
        plain = AESGCM(derive_key(passphrase, salt)).decrypt(nonce, cipher, associated_data(label))
    except Exception as exc:
        raise RuntimeError("Protected source decryption failed; check the configured bundle secret.") from exc
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(plain)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("encrypt", "decrypt"))
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    passphrase = os.environ.get("BOT_BUNDLE_PASSPHRASE", "")
    if len(passphrase) < 32:
        raise SystemExit("BOT_BUNDLE_PASSPHRASE is missing or too short.")
    source = Path(args.input)
    destination = Path(args.output)
    if not source.is_file():
        raise SystemExit("Protected source input file is missing.")
    if args.mode == "encrypt":
        encrypt_file(source, destination, passphrase, args.label)
        print("Protected source encrypted successfully: " + args.label)
    else:
        decrypt_file(source, destination, passphrase, args.label)
        print("Protected source decrypted successfully: " + args.label)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except Exception as exc:
        # Never print secret values or arbitrary crypto exception details.
        message = " ".join(str(exc).split())[:200]
        print("[FAIL] Protected source operation failed (" + type(exc).__name__ + "): " + message)
        raise SystemExit(1)
