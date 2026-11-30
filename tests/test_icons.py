"""Tests for safe icon fetching, magic-byte validation, LRU cache, and UI fallback."""

from __future__ import annotations

import os
import shutil
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

from mc_launcher.core.icons import (
    ICON_CACHE_TTL_SECONDS,
    MAX_ICON_BYTES,
    detect_image_format,
    fetch_icon,
    get_cached_icon,
    icon_cache_key,
    prune_icon_cache,
    validate_icon_url,
)
from mc_launcher.core.net import DownloadError, ICON_HOSTS
from mc_launcher.ui import icon_loader


def _make_png_bytes(width: int = 4, height: int = 4) -> bytes:
    """Build a valid minimal RGBA PNG using Python standard library only."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    row = b"\x00" + (b"\x2e\xa0\x43\xff" * width)
    raw = zlib.compress(row * height)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", raw)
        + chunk(b"IEND", b"")
    )


_PNG_1X1 = _make_png_bytes(4, 4)


class _StubClient:
    def __init__(self, payload: bytes, error: Exception | None = None) -> None:
        self.payload = payload
        self.error = error
        self.calls = 0

    def read_bytes(self, url: str, *, max_size: int = MAX_ICON_BYTES) -> bytes:
        self.calls += 1
        if self.error is not None:
            raise self.error
        if len(self.payload) > max_size:
            raise DownloadError("图标超过大小限制")
        return self.payload


class IconSecurityAndCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="mc-launcher-icons-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def test_validate_icon_url_allowlist_and_blocks(self) -> None:
        self.assertIn("cdn.modrinth.com", ICON_HOSTS)
        self.assertIn("media.forgecdn.net", ICON_HOSTS)

        ok_url = "https://cdn.modrinth.com/data/AANobbMI/icon.png"
        self.assertEqual(validate_icon_url(ok_url, check_dns=False), ok_url)

        for bad in (
            "",
            "http://cdn.modrinth.com/data/a/icon.png",
            "https://evil.example.com/icon.png",
            "https://127.0.0.1/icon.png",
            "https://user:pass@cdn.modrinth.com/icon.png",
            "https://cdn.modrinth.com:8443/icon.png",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(DownloadError):
                    validate_icon_url(bad, check_dns=False)

    def test_detect_image_format_magic_bytes(self) -> None:
        self.assertEqual(detect_image_format(_PNG_1X1), "png")
        self.assertEqual(detect_image_format(b"\xff\xd8\xff\xe0" + b"\x00" * 16), "jpg")
        self.assertEqual(detect_image_format(b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 8), "webp")
        self.assertEqual(detect_image_format(b"GIF89a" + b"\x00" * 10), "gif")
        self.assertIsNone(detect_image_format(b"<html><body>not image</body></html>"))
        self.assertIsNone(detect_image_format(b"<svg xmlns='http://www.w3.org/2000/svg'/>"))
        self.assertIsNone(detect_image_format(b"MZ" + b"\x00" * 20))

    def test_fetch_icon_caches_and_rejects_non_image_and_oversize(self) -> None:
        url = "https://cdn.modrinth.com/data/test/icon.png"
        client = _StubClient(_PNG_1X1)
        path = fetch_icon(url, client=client, cache_root=self.work, check_dns=False)
        self.assertIsNotNone(path)
        assert path is not None
        self.assertTrue(path.is_file())
        self.assertEqual(path.suffix, ".png")
        self.assertEqual(client.calls, 1)

        # Second call hits disk cache without hitting network
        path2 = fetch_icon(url, client=client, cache_root=self.work, check_dns=False)
        self.assertEqual(path2, path)
        self.assertEqual(client.calls, 1)

        # Non-image HTML payload is rejected and never cached
        bad_url = "https://cdn.modrinth.com/data/test/html.png"
        html_client = _StubClient(b"<!doctype html><html>oops</html>")
        self.assertIsNone(
            fetch_icon(bad_url, client=html_client, cache_root=self.work, check_dns=False)
        )
        self.assertIsNone(get_cached_icon(bad_url, cache_root=self.work))

        # Oversize payload raises DownloadError from read_bytes
        big_url = "https://cdn.modrinth.com/data/test/big.png"
        big_client = _StubClient(b"\x89PNG\r\n\x1a\n" + b"0" * (MAX_ICON_BYTES + 10))
        with self.assertRaises(DownloadError):
            fetch_icon(big_url, client=big_client, cache_root=self.work, check_dns=False)

    def test_ttl_and_lru_eviction(self) -> None:
        now = 2_000_000_000.0
        old_url = "https://cdn.modrinth.com/data/old/icon.png"
        old_file = self.work / f"{icon_cache_key(old_url)}.png"
        old_file.write_bytes(_PNG_1X1)
        expired_mtime = now - ICON_CACHE_TTL_SECONDS - 10
        os.utime(old_file, (expired_mtime, expired_mtime))

        self.assertIsNone(get_cached_icon(old_url, cache_root=self.work, now=now))
        self.assertFalse(old_file.exists())

        # Create 4 files of 100 bytes each; enforce max_bytes=250 and max_files=2
        files: list[Path] = []
        for idx in range(4):
            f = self.work / f"{'a' * 31}{idx}.png"
            f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 92)
            mtime = now - (40 - idx * 10)  # idx=0 oldest, idx=3 newest
            os.utime(f, (mtime, mtime))
            files.append(f)

        removed = prune_icon_cache(
            self.work,
            max_bytes=250,
            max_files=2,
            ttl_seconds=ICON_CACHE_TTL_SECONDS,
            now=now,
        )
        self.assertEqual(removed, 2)
        self.assertFalse(files[0].exists())
        self.assertFalse(files[1].exists())
        self.assertTrue(files[2].exists())
        self.assertTrue(files[3].exists())


class IconLoaderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="mc-launcher-iconloader-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def test_decode_rejects_pixel_bomb_and_handles_missing_pillow(self) -> None:
        sample = self.work / "icon.png"
        sample.write_bytes(_PNG_1X1)

        if icon_loader.HAS_PIL:
            decoded = icon_loader.decode_icon_variants(sample)
            self.assertIsNotNone(decoded)
            assert decoded is not None
            self.assertEqual(decoded[0].size, (24, 24))
            self.assertEqual(decoded[1].size, (56, 56))

            # Fake an oversized image header (> MAX_IMAGE_DIMENSION / MAX_IMAGE_PIXELS)
            from PIL import Image

            huge_file = self.work / "huge.png"
            Image.new("RGBA", (2200, 2200), (255, 0, 0, 255)).save(huge_file)
            self.assertIsNone(icon_loader.decode_icon_variants(huge_file))

        with mock.patch.object(icon_loader, "HAS_PIL", False):
            self.assertIsNone(icon_loader.decode_icon_variants(sample))
            loader = icon_loader.AsyncIconLoader()
            try:
                self.assertIsNone(loader.placeholder_detail_image("mod"))
                # request() returns cleanly without spawning failed work when Pillow absent
                called = []
                loader.request("https://cdn.modrinth.com/data/a/icon.png", lambda *a: called.append(a))
                self.assertEqual(called, [])
            finally:
                loader.shutdown()


if __name__ == "__main__":
    unittest.main()
