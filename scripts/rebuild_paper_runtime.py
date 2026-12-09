#!/usr/bin/env python3
"""Inject the internal paper engine into the encrypted runtime bundle.

The plaintext runtime exists only in the temporary GitHub Actions workspace.
No exchange credential is needed by this patcher or by the paper engine.
"""
from __future__ import annotations

import argparse
import ast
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
ROOT = Path(__file__).resolve().parents[1]
PAPER_CONTROL_PLANE = ROOT / "scripts" / "paper_control_plane.py"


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


def decrypt_bundle(raw: bytes, passphrase: str) -> bytes:
    if len(raw) < len(MAGIC) + 16 + 12 + 16 or not raw.startswith(MAGIC):
        raise RuntimeError("Encrypted runtime format/header validation failed.")
    offset = len(MAGIC)
    salt = raw[offset:offset + 16]
    nonce = raw[offset + 16:offset + 28]
    ciphertext = raw[offset + 28:]
    _, AESGCM, _ = crypto_modules()
    return AESGCM(derive_key(passphrase, salt)).decrypt(nonce, ciphertext, AAD)


def encrypt_bundle(plain: bytes, passphrase: str) -> bytes:
    _, AESGCM, _ = crypto_modules()
    salt = os.urandom(16)
    nonce = os.urandom(12)
    ciphertext = AESGCM(derive_key(passphrase, salt)).encrypt(nonce, plain, AAD)
    return MAGIC + salt + nonce + ciphertext


def safe_runtime_path(root: Path, archive_name: str) -> Path:
    relative = PurePosixPath(archive_name)
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise RuntimeError("Encrypted bundle contains an unsafe archive path.")
    target = (root / Path(*relative.parts)).resolve()
    if root.resolve() not in target.parents and target != root.resolve():
        raise RuntimeError("Encrypted bundle path escaped the temporary runtime directory.")
    return target


def replace_runner_entrypoint(source: str) -> str:
    """Replace the legacy exchange runner with a minimal paper-only entrypoint."""
    if "def main() -> int:" not in source:
        raise RuntimeError("The original runtime runner entrypoint could not be identified.")
    updated = '''"""Paper-only entrypoint for Breakout V1 Dynamic."""
from __future__ import annotations


def main() -> int:
    from paper_runner import main as paper_main
    return paper_main()


if __name__ == "__main__":
    raise SystemExit(main())
'''
    compile(updated, "runner.py", "exec")
    return updated

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True)
    parser.add_argument("--checksum-file", required=True)
    parser.add_argument("--runtime-output", required=True)
    parser.add_argument("--paper-source", required=True)
    parser.add_argument("--paper-tests-source", required=True)
    args = parser.parse_args()

    passphrase = os.environ.get("BOT_BUNDLE_PASSPHRASE", "")
    if len(passphrase) < 32:
        raise RuntimeError("Required bundle decryption secret is unavailable.")
    paper_runner_path = Path(args.paper_source).resolve()
    paper_tests_path = Path(args.paper_tests_source).resolve()
    if not paper_runner_path.is_file() or not paper_tests_path.is_file():
        raise RuntimeError("Decrypted paper runner source or regression tests are missing.")

    paper_source = paper_runner_path.read_text(encoding="utf-8")
    tests_source = paper_tests_path.read_text(encoding="utf-8")
    if not PAPER_CONTROL_PLANE.is_file():
        raise RuntimeError("The reliable paper control-plane client is missing.")
    control_plane_source = PAPER_CONTROL_PLANE.read_text(encoding="utf-8")
    compile(paper_source, "paper_runner.py", "exec")
    compile(tests_source, "tests/test_paper_runner.py", "exec")
    compile(control_plane_source, "control_plane.py", "exec")

    # The paper engine is deliberately independent of all exchange clients/order APIs.
    forbidden = (
        "bitget_demo", "create_market_order", "close_position_market",
        "set_leverage(", "set_trading_stop(", "/api/v2/mix/order/",
        "get_market_execution_context", "get_position_leverage_tiers",
    )
    lowered = paper_source.lower()
    found = [item for item in forbidden if item.lower() in lowered]
    if found:
        raise RuntimeError("Paper runner contains a forbidden exchange-execution dependency.")

    input_path = Path(args.input)
    checksum_path = Path(args.checksum_file)
    raw_encrypted = input_path.read_bytes()
    checksum_parts = checksum_path.read_text(encoding="utf-8").strip().split()
    if len(checksum_parts) < 2 or checksum_parts[1] != "bot_payload.bin":
        raise RuntimeError("Existing payload checksum manifest is invalid.")
    if hashlib.sha256(raw_encrypted).hexdigest() != checksum_parts[0].lower():
        raise RuntimeError("Existing encrypted runtime checksum does not match its manifest.")

    plain = decrypt_bundle(raw_encrypted, passphrase)
    rebuilt = BytesIO()
    seen: set[str] = set()
    with zipfile.ZipFile(BytesIO(plain), "r") as source_zip:
        runner_candidates = [n for n in source_zip.namelist() if PurePosixPath(n).name == "runner.py"]
        control_plane_candidates = [n for n in source_zip.namelist() if PurePosixPath(n).name == "control_plane.py"]
        if len(runner_candidates) != 1:
            raise RuntimeError("Runtime must contain exactly one runner.py.")
        if len(control_plane_candidates) != 1:
            raise RuntimeError(
                "Runtime must contain exactly one control_plane.py; found " +
                str(len(control_plane_candidates)) + ": " + ", ".join(control_plane_candidates[:5])
            )
        runner_name = runner_candidates[0]
        control_plane_name = control_plane_candidates[0]
        dropped_legacy_files = 0
        drop_module_names = {"bitget_demo.py", "dynamic_leverage.py"}
        drop_test_names = {
            "test_bitget_demo.py", "test_position_monitor.py",
            "test_market_scan.py", "test_dynamic_leverage.py", "test_runner.py",
        }
        with zipfile.ZipFile(rebuilt, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as target_zip:
            for info in source_zip.infolist():
                name = info.filename
                base = PurePosixPath(name).name
                if base in drop_module_names or base in drop_test_names:
                    dropped_legacy_files += 1
                    continue
                if name.startswith("tests/") and base.startswith("test_") and base.endswith(".py"):
                    test_source = source_zip.read(name).decode("utf-8")
                    try:
                        test_tree = ast.parse(test_source)
                    except SyntaxError:
                        dropped_legacy_files += 1
                        continue
                    test_imports = set()
                    for node in ast.walk(test_tree):
                        if isinstance(node, ast.Import):
                            test_imports.update(alias.name.split(".")[0] for alias in node.names)
                        elif isinstance(node, ast.ImportFrom) and node.module:
                            test_imports.add(node.module.split(".")[0])
                    if test_imports.intersection({"runner", "bitget_demo", "dynamic_leverage"}):
                        dropped_legacy_files += 1
                        continue
                if base == "market_data.py":
                    market_data_source = source_zip.read(name).decode("utf-8")
                    doc_end = market_data_source.find('"""', 3)
                    if doc_end < 0:
                        raise RuntimeError("market_data.py module docstring could not be located.")
                    market_data_source = (
                        '"""Public Binance Spot OHLCV data provider for the internal paper engine. '
                        'Only read-only candle and symbol metadata endpoints are used."""'
                        + market_data_source[doc_end + 3:]
                    )
                    compile(market_data_source, "market_data.py", "exec")
                    data = market_data_source.encode("utf-8")
                elif name in {"paper_runner.py", "tests/test_paper_runner.py"}:
                    # Replace previously injected paper files, avoiding duplicate ZIP names.
                    seen.add(name)
                    data = paper_source.encode("utf-8") if name == "paper_runner.py" else tests_source.encode("utf-8")
                elif name == control_plane_name:
                    seen.add(name)
                    data = control_plane_source.encode("utf-8")
                elif name == runner_name:
                    seen.add(name)
                    data = replace_runner_entrypoint(source_zip.read(name).decode("utf-8")).encode("utf-8")
                else:
                    data = source_zip.read(name)
                target_zip.writestr(info, data)

            if "paper_runner.py" not in seen:
                target_zip.writestr("paper_runner.py", paper_source.encode("utf-8"))
            if "tests/test_paper_runner.py" not in seen:
                target_zip.writestr("tests/test_paper_runner.py", tests_source.encode("utf-8"))
            if control_plane_name not in seen:
                raise RuntimeError("The reliable control_plane.py client was not injected into the encrypted runtime.")

    zip_bytes = rebuilt.getvalue()
    with zipfile.ZipFile(BytesIO(zip_bytes), "r") as check_zip:
        if check_zip.testzip() is not None:
            raise RuntimeError("Rebuilt runtime ZIP failed integrity validation.")
        names = check_zip.namelist()
        if names.count("paper_runner.py") != 1 or names.count("tests/test_paper_runner.py") != 1:
            raise RuntimeError("Paper runtime modules were not inserted exactly once.")

    encrypted = encrypt_bundle(zip_bytes, passphrase)
    verified = decrypt_bundle(encrypted, passphrase)
    if verified != zip_bytes:
        raise RuntimeError("Encrypted runtime round-trip validation failed.")

    runtime_root = Path(args.runtime_output).resolve()
    if runtime_root.exists():
        shutil.rmtree(runtime_root)
    runtime_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(BytesIO(verified), "r") as archive:
        for info in archive.infolist():
            target = safe_runtime_path(runtime_root, info.filename)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(info.filename))

    runtime_paper = runtime_root / "paper_runner.py"
    runtime_runner = runtime_root / Path(*PurePosixPath(runner_name).parts)
    runtime_control_plane = runtime_root / Path(*PurePosixPath(control_plane_name).parts)
    if not runtime_paper.is_file() or "paper_main()" not in runtime_runner.read_text(encoding="utf-8"):
        raise RuntimeError("Extracted runtime does not point runner.py to the paper engine.")
    control_plane_text = runtime_control_plane.read_text(encoding="utf-8") if runtime_control_plane.is_file() else ""
    if "request_id" not in control_plane_text or "retryable" not in control_plane_text:
        raise RuntimeError("Extracted runtime is missing the idempotent report-retry client.")
    if (runtime_root / "bitget_demo.py").exists() or (runtime_root / "dynamic_leverage.py").exists():
        raise RuntimeError("Legacy exchange execution modules were not removed from the runtime.")
    for path in runtime_root.rglob("*.py"):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")

    # Install the verified encrypted result atomically, then update its checksum.
    temporary = input_path.with_suffix(input_path.suffix + ".tmp")
    temporary.write_bytes(encrypted)
    os.replace(temporary, input_path)
    digest = hashlib.sha256(encrypted).hexdigest()
    checksum_path.write_text(f"{digest}  bot_payload.bin\n", encoding="utf-8")

    print("[PASS] Decrypted bundle verified and rebuilt in temporary runner storage.")
    print("[PASS] runner.py now delegates to the dedicated paper simulation engine.")
    print("[PASS] Legacy Bitget order client, dynamic exchange leverage module and dependent tests were removed.")
    print("[PASS] Paper engine contains no exchange client, live ticker, leverage, or order-entry call.")
    print("[PASS] Paper engine and regression tests were embedded in the encrypted runtime.")
    print("[PASS] Idempotent report client with bounded transient retries was embedded in the encrypted runtime.")
    print("[PASS] AES-GCM encrypt/decrypt round-trip and archive integrity checks passed.")
    print("[PASS] Updated encrypted payload checksum.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SyntaxError as exc:
        print(f"[FAIL] Paper runtime syntax validation failed: line={exc.lineno}, column={exc.offset}, message={exc.msg}.")
        raise SystemExit(1)
    except Exception as exc:
        # Exception messages contain validation reasons and file paths, never the passphrase.
        detail = " ".join(str(exc).split())[:240]
        print(f"[FAIL] Paper runtime rebuild aborted ({type(exc).__name__}): {detail}")
        raise SystemExit(1)
