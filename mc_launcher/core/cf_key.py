"""Build-time obfuscated CurseForge API key loader and emitter (stdlib only).

The real CurseForge API key is never committed to the public repository.
During packaging (``build.ps1`` / GitHub Actions), ``--emit-builtin`` reads the
key from ``CURSEFORGE_API_KEY`` / ``MC_LAUNCHER_CF_API_KEY`` or a gitignored
``.env.local`` file and writes a temporary obfuscated module
``mc_launcher/core/_cf_builtin.py`` that PyInstaller bundles into the release
binary and ``build.ps1`` removes immediately afterward.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import os
import sys
from pathlib import Path
from typing import Sequence

ENV_CF_API_KEYS: tuple[str, ...] = ("MC_LAUNCHER_CF_API_KEY", "CURSEFORGE_API_KEY")
BUILTIN_MODULE_NAME = "mc_launcher.core._cf_builtin"
BUILTIN_FILE_NAME = "_cf_builtin.py"
LOCAL_ENV_FILE_NAME = ".env.local"


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def builtin_module_path() -> Path:
    return Path(__file__).resolve().with_name(BUILTIN_FILE_NAME)


def _derive_keystream(mask: bytes, pepper: bytes, length: int) -> bytes:
    """Derive a deterministic XOR keystream using SHA-256 in counter mode."""
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(mask + pepper + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _split_chunks(data: bytes, chunk_size: int = 8) -> tuple[tuple[int, ...], ...]:
    return tuple(
        tuple(data[i : i + chunk_size]) for i in range(0, len(data), chunk_size)
    )


def _join_chunks(chunks: Sequence[Sequence[int]]) -> bytes:
    out = bytearray()
    for part in chunks:
        out.extend(int(b) & 0xFF for b in part)
    return bytes(out)


def obfuscate_key(raw_key: str) -> tuple[
    tuple[tuple[int, ...], ...],
    tuple[tuple[int, ...], ...],
    tuple[tuple[int, ...], ...],
]:
    """Obfuscate ``raw_key`` with a fresh random mask and pepper."""
    secret = (raw_key or "").strip().encode("utf-8")
    if not secret:
        return (), (), ()
    mask = os.urandom(32)
    pepper = os.urandom(16)
    stream = _derive_keystream(mask, pepper, len(secret))
    cipher = bytes(a ^ b for a, b in zip(secret, stream))
    return _split_chunks(mask), _split_chunks(pepper), _split_chunks(cipher)


def deobfuscate_key(
    mask_chunks: Sequence[Sequence[int]],
    pepper_chunks: Sequence[Sequence[int]],
    cipher_chunks: Sequence[Sequence[int]],
) -> str:
    """Reconstruct the API key from obfuscated integer tuples."""
    if not mask_chunks or not pepper_chunks or not cipher_chunks:
        return ""
    mask = _join_chunks(mask_chunks)
    pepper = _join_chunks(pepper_chunks)
    cipher = _join_chunks(cipher_chunks)
    stream = _derive_keystream(mask, pepper, len(cipher))
    plain = bytes(a ^ b for a, b in zip(cipher, stream))
    try:
        return plain.decode("utf-8").strip()
    except UnicodeDecodeError:
        return ""


def read_key_from_env_file(path: Path) -> str:
    """Parse ``CURSEFORGE_API_KEY`` / ``MC_LAUNCHER_CF_API_KEY`` from a .env file."""
    try:
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    found: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if key not in ENV_CF_API_KEYS:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1].strip()
        if value:
            found[key] = value
    for name in ENV_CF_API_KEYS:
        if found.get(name):
            return found[name]
    return ""


def load_builtin_key() -> str:
    """Return the build-time embedded CurseForge API key, if bundled."""
    try:
        module = importlib.import_module(BUILTIN_MODULE_NAME)
    except Exception:  # noqa: BLE001
        return ""
    getter = getattr(module, "get_builtin_key", None)
    if callable(getter):
        try:
            value = getter()
            return value.strip() if isinstance(value, str) else ""
        except Exception:  # noqa: BLE001
            return ""
    return ""


def resolve_curseforge_api_key(
    explicit: str | None = None,
    *,
    env_file: Path | None = None,
    allow_builtin: bool = True,
) -> str:
    """Resolve the CurseForge API key with clear precedence:

    1. Explicit caller argument (used in tests / overrides);
    2. Environment variables ``MC_LAUNCHER_CF_API_KEY`` / ``CURSEFORGE_API_KEY``;
    3. Build-time obfuscated ``mc_launcher.core._cf_builtin`` module;
    4. Local gitignored ``.env.local`` (source runs only).
    """
    if explicit and explicit.strip():
        return explicit.strip()
    for name in ENV_CF_API_KEYS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    if allow_builtin:
        embedded = load_builtin_key()
        if embedded:
            return embedded
    if env_file is not None:
        return read_key_from_env_file(env_file)
    if not getattr(sys, "frozen", False):
        return read_key_from_env_file(_repo_root() / LOCAL_ENV_FILE_NAME)
    return ""


def render_builtin_module(raw_key: str) -> str:
    """Render Python source for the temporary obfuscated builtin key module."""
    mask_chunks, pepper_chunks, cipher_chunks = obfuscate_key(raw_key)
    return (
        '"""Auto-generated build-time obfuscated CurseForge key (gitignored)."""\n\n'
        "from __future__ import annotations\n\n"
        "from .cf_key import deobfuscate_key\n\n"
        f"_M = {mask_chunks!r}\n"
        f"_P = {pepper_chunks!r}\n"
        f"_C = {cipher_chunks!r}\n\n\n"
        "def get_builtin_key() -> str:\n"
        "    return deobfuscate_key(_M, _P, _C)\n"
    )


def emit_builtin_module(
    raw_key: str | None = None,
    *,
    output: Path | None = None,
    env_file: Path | None = None,
) -> Path | None:
    """Write ``_cf_builtin.py`` if a key is available; return path or None."""
    key = resolve_curseforge_api_key(
        explicit=raw_key,
        env_file=env_file if env_file is not None else (_repo_root() / LOCAL_ENV_FILE_NAME),
        allow_builtin=False,
    )
    target = output or builtin_module_path()
    if not key:
        clean_builtin_module(output=target)
        return None
    target.write_text(render_builtin_module(key), encoding="utf-8")
    return target


def clean_builtin_module(*, output: Path | None = None) -> None:
    """Delete the temporary generated ``_cf_builtin.py`` and its bytecode cache."""
    target = output or builtin_module_path()
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    pycache = target.parent / "__pycache__"
    if pycache.is_dir():
        stem = target.stem
        for pyc in pycache.glob(f"{stem}.*.pyc"):
            try:
                pyc.unlink(missing_ok=True)
            except OSError:
                pass


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage build-time CurseForge key bundle.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--emit-builtin",
        action="store_true",
        help="Generate gitignored mc_launcher/core/_cf_builtin.py from env or .env.local",
    )
    group.add_argument(
        "--clean-builtin",
        action="store_true",
        help="Remove generated mc_launcher/core/_cf_builtin.py",
    )
    args = parser.parse_args(argv)
    if args.clean_builtin:
        clean_builtin_module()
        print("Cleaned generated _cf_builtin.py.")
        return 0
    written = emit_builtin_module()
    if written is None:
        print("No CurseForge API key found in env or .env.local; skipped embedding.")
    else:
        print(f"Embedded obfuscated CurseForge API key into {written.name}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
