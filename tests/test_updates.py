"""Offline unit tests for read-only GitHub Releases update checking."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mc_launcher import launcher as cli
from mc_launcher.core import settings, updates
from mc_launcher.core.net import (
    CONTENT_HOSTS,
    ICON_HOSTS,
    PROVIDER_HOSTS,
    UPDATE_HOSTS,
    DownloadError,
)


class _FakeHttpClient:
    def __init__(self, status: int, body: bytes | dict, *, exc: Exception | None = None) -> None:
        self.status = status
        self.body = (
            json.dumps(body).encode("utf-8") if isinstance(body, dict) else body
        )
        self.exc = exc
        self.calls: list[tuple[str, str, int]] = []

    def request_bytes(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        data: bytes | None = None,
        max_size: int = 0,
    ) -> tuple[int, bytes]:
        self.calls.append((url, method, max_size))
        if self.exc is not None:
            raise self.exc
        return self.status, self.body


class UpdateCheckerTests(unittest.TestCase):
    def test_update_hosts_strictly_isolated(self) -> None:
        self.assertEqual(UPDATE_HOSTS, frozenset({"api.github.com"}))
        self.assertTrue(UPDATE_HOSTS.isdisjoint(PROVIDER_HOSTS))
        self.assertTrue(UPDATE_HOSTS.isdisjoint(CONTENT_HOSTS))
        self.assertTrue(UPDATE_HOSTS.isdisjoint(ICON_HOSTS))

    def test_semver_parsing_and_comparison(self) -> None:
        self.assertEqual(updates.parse_semver("0.12.0"), (0, 12, 0))
        self.assertEqual(updates.parse_semver(" v1.2.3 "), (1, 2, 3))
        self.assertIsNone(updates.parse_semver("0.12.0-rc1"))
        self.assertIsNone(updates.parse_semver("latest"))
        self.assertIsNone(updates.parse_semver(None))

        self.assertTrue(updates.is_newer_version("0.11.0", "v0.12.0"))
        self.assertTrue(updates.is_newer_version("0.12.0", "1.0.0"))
        self.assertFalse(updates.is_newer_version("0.12.0", "v0.12.0"))
        self.assertFalse(updates.is_newer_version("0.12.0", "0.11.9"))
        self.assertFalse(updates.is_newer_version("0.12.0", "0.13.0-beta.1"))

    def test_validate_release_url_blocks_foreign_and_unsafe(self) -> None:
        valid = "https://github.com/canmengG/cmmcluncher/releases/tag/v0.12.0"
        self.assertEqual(updates.validate_release_url(valid), valid)
        self.assertEqual(
            updates.validate_release_url(updates.RELEASES_PAGE_URL),
            updates.RELEASES_PAGE_URL,
        )
        for bad in (
            "",
            "http://github.com/canmengG/cmmcluncher/releases/tag/v0.12.0",
            "https://evil.example.com/canmengG/cmmcluncher/releases/tag/v0.12.0",
            "https://github.com/canmengG/cmmcluncher/releases/tag/v0.12.0\n",
            "javascript:alert(1)",
        ):
            self.assertEqual(updates.validate_release_url(bad), updates.RELEASES_PAGE_URL)

    def test_cache_hit_expiry_force_and_corrupt_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            cache_file = tmp / "update_check.json"
            payload = {
                "tag_name": "v0.12.0",
                "name": "Minecraft Launcher v0.12.0",
                "html_url": "https://github.com/canmengG/cmmcluncher/releases/tag/v0.12.0",
                "published_at": "2026-12-01T08:00:00Z",
                "body": "新增只读更新提醒\r\n修复若干问题",
                "prerelease": False,
                "draft": False,
            }
            client = _FakeHttpClient(200, payload)

            res1 = updates.check_for_updates(
                "0.11.0", client=client, now=1000.0, cache_path=cache_file
            )
            self.assertTrue(res1.has_update)
            self.assertFalse(res1.from_cache)
            self.assertEqual(len(client.calls), 1)
            self.assertEqual(res1.latest.version, "0.12.0")

            # Warm cache hit within 24h without another network request
            res2 = updates.check_for_updates(
                "0.11.0", client=client, now=2000.0, cache_path=cache_file
            )
            self.assertTrue(res2.has_update)
            self.assertTrue(res2.from_cache)
            self.assertEqual(len(client.calls), 1)

            # Ignore version evaluated dynamically even on cache hit
            res_ignored = updates.check_for_updates(
                "0.11.0",
                client=client,
                ignore_version="0.12.0",
                now=2000.0,
                cache_path=cache_file,
            )
            self.assertFalse(res_ignored.has_update)
            self.assertTrue(res_ignored.ignored)
            self.assertEqual(len(client.calls), 1)

            # Force bypasses cache
            res_force = updates.check_for_updates(
                "0.11.0", force=True, client=client, now=2500.0, cache_path=cache_file
            )
            self.assertFalse(res_force.from_cache)
            self.assertEqual(len(client.calls), 2)

            # Expiry (> 24h) refreshes cache
            res_expired = updates.check_for_updates(
                "0.11.0",
                client=client,
                now=2500.0 + updates.UPDATE_CACHE_TTL_SECONDS + 1,
                cache_path=cache_file,
            )
            self.assertFalse(res_expired.from_cache)
            self.assertEqual(len(client.calls), 3)

            # Corrupt cache falls back cleanly
            cache_file.write_text("{broken json", encoding="utf-8")
            res_corrupt = updates.check_for_updates(
                "0.11.0", client=client, now=3000.0, cache_path=cache_file
            )
            self.assertFalse(res_corrupt.from_cache)
            self.assertTrue(res_corrupt.has_update)

    def test_draft_prerelease_and_http_errors_handled_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            cache_file = Path(raw_tmp) / "update_check.json"

            for flag in ("draft", "prerelease"):
                client = _FakeHttpClient(
                    200,
                    {"tag_name": "v0.99.0", flag: True},
                )
                res = updates.check_for_updates(
                    "0.11.0", force=True, client=client, cache_path=cache_file
                )
                self.assertFalse(res.has_update)
                self.assertIsNone(res.latest)
                self.assertEqual(res.error, "")

            res_404 = updates.check_for_updates(
                "0.11.0",
                force=True,
                client=_FakeHttpClient(404, {}),
                cache_path=cache_file,
            )
            self.assertFalse(res_404.has_update)
            self.assertIn("暂未发布", res_404.error)

            res_403 = updates.check_for_updates(
                "0.11.0",
                force=True,
                client=_FakeHttpClient(403, {}),
                cache_path=cache_file,
            )
            self.assertIn("受限", res_403.error)

            res_net = updates.check_for_updates(
                "0.11.0",
                force=True,
                client=_FakeHttpClient(0, b"", exc=DownloadError("timeout")),
                cache_path=cache_file,
            )
            self.assertIn("timeout", res_net.error)

    def test_settings_persistence_and_cli_check_update(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            appdata = Path(raw_tmp) / "appdata"
            with mock.patch.dict(os.environ, {"APPDATA": str(appdata)}):
                self.assertTrue(settings.auto_check_updates_enabled())
                self.assertEqual(settings.ignored_update_version(), "")

                settings.set_auto_check_updates(False)
                settings.set_ignored_update_version("0.12.0")
                self.assertFalse(settings.auto_check_updates_enabled())
                self.assertEqual(settings.ignored_update_version(), "0.12.0")

                sample_release = updates.ReleaseInfo(
                    tag_name="v0.99.0",
                    version="0.99.0",
                    name="v0.99.0",
                    html_url="https://github.com/canmengG/cmmcluncher/releases/tag/v0.99.0",
                )
                ok_result = updates.UpdateCheckResult(
                    current_version="0.11.0",
                    latest=sample_release,
                    has_update=True,
                )
                with (
                    mock.patch.object(cli, "check_for_updates", return_value=ok_result),
                    mock.patch.object(sys, "argv", ["MinecraftLauncher", "--check-update"]),
                ):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        rc = cli.main()
                    self.assertEqual(rc, 0)
                    self.assertIn("0.99.0", out.getvalue())

                err_result = updates.UpdateCheckResult(
                    current_version="0.11.0",
                    error="GitHub API 请求频率受限，请稍后再试。",
                )
                with (
                    mock.patch.object(cli, "check_for_updates", return_value=err_result),
                    mock.patch.object(sys, "argv", ["MinecraftLauncher", "--check-update"]),
                ):
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        rc = cli.main()
                    self.assertEqual(rc, 1)
                    self.assertIn("受限", out.getvalue())


if __name__ == "__main__":
    unittest.main()
