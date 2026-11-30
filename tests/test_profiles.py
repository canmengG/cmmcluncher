"""Tests for per-version profiles, launch option merging, stop_game, and CLI flags."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mc_launcher import launcher
from mc_launcher.core.errors import LauncherError
from mc_launcher.core.launch import build_launch_plan, cleanup_plan, stop_game
from mc_launcher.core.models import LaunchOptions
from mc_launcher.core.paths import ensure_game_root
from mc_launcher.core.profiles import (
    MAX_PROFILE_BYTES,
    VersionProfile,
    delete_version_profile,
    load_version_profile,
    parse_jvm_args,
    profile_path,
    resolve_profile_launch_options,
    save_version_profile,
    supports_quick_play,
    validate_server_address,
)
from mc_launcher.core.version import list_versions


def _make_version_root(base: Path, version_id: str = "1.20.1", *, legacy: bool = False):
    root = ensure_game_root(base / ".minecraft")
    vdir = root.versions_dir / version_id
    vdir.mkdir(parents=True, exist_ok=True)
    payload: dict = {
        "id": version_id,
        "type": "release",
        "mainClass": "net.minecraft.client.main.Main",
        "libraries": [],
    }
    if legacy:
        payload["minecraftArguments"] = (
            "--username ${auth_player_name} --version ${version_name} "
            "--gameDir ${game_directory} --assetsDir ${assets_root} "
            "--assetIndex ${assets_index_name} --uuid ${auth_uuid} "
            "--accessToken ${auth_access_token} --userType ${user_type} "
            "--versionType ${version_type}"
        )
    else:
        payload["arguments"] = {
            "jvm": ["-cp", "${classpath}"],
            "game": ["--username", "${auth_player_name}", "--version", "${version_name}"],
        }
    (vdir / f"{version_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    (vdir / f"{version_id}.jar").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    versions = list_versions(root)
    summary = next(item for item in versions if item.version_id == version_id)
    return root, summary


class VersionProfilesTests(unittest.TestCase):
    def test_save_load_delete_roundtrip_and_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            _root, summary = _make_version_root(tmp, "1.20.1")

            initial, warn = load_version_profile(summary)
            self.assertEqual(initial, VersionProfile())
            self.assertIsNone(warn)

            profile = VersionProfile(
                enabled=True,
                memory_mb=4096,
                java_path=r"C:\Java\jdk-17\bin\java.exe",
                custom_jvm_args=r'-XX:+UseG1GC -Dmc.dir="C:\My Games\mc"',
                custom_resolution=True,
                window_width=1280,
                window_height=720,
                fullscreen=True,
                quick_play_server="play.example.com:25565",
            )
            saved_path = save_version_profile(summary, profile)
            self.assertTrue(saved_path.is_file())
            loaded, warn = load_version_profile(summary)
            self.assertIsNone(warn)
            self.assertEqual(loaded, profile)
            self.assertIn("4096 MB", loaded.summary_text())
            self.assertIn("1280×720", loaded.summary_text())

            # Corrupt JSON falls back safely with a warning
            saved_path.write_text("{bad json", encoding="utf-8")
            fallback, warn = load_version_profile(summary)
            self.assertEqual(fallback, VersionProfile())
            self.assertIsNotNone(warn)

            # Oversized profile falls back safely
            saved_path.write_bytes(b"{" + b" " * (MAX_PROFILE_BYTES + 10) + b"}")
            fallback2, warn2 = load_version_profile(summary)
            self.assertEqual(fallback2, VersionProfile())
            self.assertIsNotNone(warn2)

            self.assertTrue(delete_version_profile(summary))
            self.assertFalse(saved_path.exists())
            self.assertFalse(delete_version_profile(summary))

    def test_parse_jvm_args_preserves_windows_backslashes_and_rejects_bad(self) -> None:
        parsed = parse_jvm_args(r'-XX:+UseG1GC -Dgame.dir="C:\Users\Steve\My Pack" -Xmx4G')
        self.assertEqual(
            parsed,
            ("-XX:+UseG1GC", r"-Dgame.dir=C:\Users\Steve\My Pack", "-Xmx4G"),
        )
        self.assertEqual(parse_jvm_args("   "), ())

        for bad in (
            '-Dfoo="unclosed',
            "-XX:+UseG1GC\necho pwned",
            "-Dbad\x00=1",
        ):
            with self.assertRaises(LauncherError):
                parse_jvm_args(bad)

    def test_validate_server_address_and_quick_play_detection(self) -> None:
        self.assertEqual(validate_server_address(""), ("", None))
        self.assertEqual(
            validate_server_address("play.example.com:25565"),
            ("play.example.com", 25565),
        )
        self.assertEqual(
            validate_server_address("[2001:db8::1]:25575"),
            ("2001:db8::1", 25575),
        )
        for bad in (
            "--flag",
            "host name",
            "bad;cmd",
            "host:0",
            "host:99999",
            "host:abc",
            "1:2:3",
        ):
            with self.assertRaises(LauncherError):
                validate_server_address(bad)

        self.assertTrue(supports_quick_play("1.20"))
        self.assertTrue(supports_quick_play("1.20.1"))
        self.assertTrue(supports_quick_play("26.2"))
        self.assertTrue(supports_quick_play("23w14a"))
        self.assertFalse(supports_quick_play("1.19.4"))
        self.assertFalse(supports_quick_play("1.12.2"))
        self.assertFalse(supports_quick_play("22w11a"))

    def test_build_launch_plan_applies_jvm_resolution_fullscreen_and_server(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            root_modern, summary_modern = _make_version_root(tmp / "m", "1.20.1")
            root_legacy, summary_legacy = _make_version_root(tmp / "l", "1.19.4", legacy=True)
            fake_java = tmp / "java.exe"
            fake_java.write_bytes(b"")

            profile_modern = VersionProfile(
                enabled=True,
                memory_mb=3072,
                custom_jvm_args='-XX:+UseG1GC -Dtest.path="C:\\Pack Dir"',
                custom_resolution=True,
                window_width=1280,
                window_height=720,
                fullscreen=True,
                quick_play_server="mc.example.org:25565",
            )
            opts_modern = resolve_profile_launch_options(
                username="Steve",
                default_java_path=fake_java,
                default_memory_mb=2048,
                isolated=True,
                profile=profile_modern,
                natives_dir=tmp / "natives_m",
                check_writable=False,
            )
            plan_modern = build_launch_plan(root_modern, summary_modern, opts_modern)
            try:
                cmd = plan_modern.command
                self.assertIn("-Xmx3072M", cmd)
                self.assertIn("-XX:+UseG1GC", cmd)
                self.assertIn(r"-Dtest.path=C:\Pack Dir", cmd)
                self.assertLess(cmd.index("-XX:+UseG1GC"), cmd.index("net.minecraft.client.main.Main"))
                self.assertIn("--width", cmd)
                self.assertEqual(cmd[cmd.index("--width") + 1], "1280")
                self.assertEqual(cmd[cmd.index("--height") + 1], "720")
                self.assertIn("--fullscreen", cmd)
                self.assertIn("--quickPlayMultiplayer", cmd)
                self.assertEqual(
                    cmd[cmd.index("--quickPlayMultiplayer") + 1],
                    "mc.example.org:25565",
                )
                self.assertNotIn("--server", cmd)
            finally:
                cleanup_plan(plan_modern)

            # 1.19.4 uses --server and --port instead of --quickPlayMultiplayer
            opts_legacy = LaunchOptions(
                username="Steve",
                java_path=fake_java,
                memory_mb=2048,
                isolated=False,
                natives_dir=tmp / "natives_l",
                custom_resolution=True,
                window_width=1024,
                window_height=768,
                quick_play_server="legacy.example.org:25570",
                check_writable=False,
            )
            plan_legacy = build_launch_plan(root_legacy, summary_legacy, opts_legacy)
            try:
                cmd_l = plan_legacy.command
                self.assertNotIn("--quickPlayMultiplayer", cmd_l)
                self.assertEqual(cmd_l[cmd_l.index("--server") + 1], "legacy.example.org")
                self.assertEqual(cmd_l[cmd_l.index("--port") + 1], "25570")
            finally:
                cleanup_plan(plan_legacy)

    def test_stop_game_terminates_child_process(self) -> None:
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            self.assertIsNone(proc.poll())
            exited_gently = stop_game(proc, timeout=2.0)
            self.assertTrue(exited_gently)
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

    def test_cli_profile_show_and_dry_run_merge(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            root, summary = _make_version_root(tmp, "1.20.1")
            fake_java = tmp / "bin" / "java.exe"
            fake_java.parent.mkdir(parents=True, exist_ok=True)
            fake_java.write_bytes(b"")

            save_version_profile(
                summary,
                VersionProfile(
                    enabled=True,
                    memory_mb=4096,
                    java_path=str(fake_java),
                    custom_jvm_args="-XX:+UseG1GC",
                    custom_resolution=True,
                    window_width=1600,
                    window_height=900,
                    quick_play_server="srv.example.net:25566",
                ),
            )

            stdout_show = []
            with mock.patch("sys.argv", ["mc", "--game-dir", str(root.root), "--game-version", "1.20.1", "--profile-show"]):
                with mock.patch("builtins.print", side_effect=lambda *a, **k: stdout_show.append(" ".join(str(x) for x in a))):
                    rc = launcher.main()
            self.assertEqual(rc, 0)
            shown = json.loads("\n".join(stdout_show))
            self.assertTrue(shown["exists"])
            self.assertEqual(shown["profile"]["memory_mb"], 4096)

            stdout_dry = []
            with mock.patch(
                "sys.argv",
                [
                    "mc",
                    "--game-dir",
                    str(root.root),
                    "--game-version",
                    "1.20.1",
                    "--offline",
                    "--dry-run",
                    "--fullscreen",
                    "--natives-dir",
                    str(tmp / "nat"),
                ],
            ):
                with mock.patch("builtins.print", side_effect=lambda *a, **k: stdout_dry.append(" ".join(str(x) for x in a))):
                    rc2 = launcher.main()
            self.assertEqual(rc2, 0)
            dry_payload = json.loads("\n".join(stdout_dry))
            self.assertTrue(dry_payload["profile_enabled"])
            self.assertEqual(dry_payload["memory_mb"], 4096)
            self.assertEqual(dry_payload["resolution"], "1600x900")
            self.assertTrue(dry_payload["fullscreen"])
            self.assertIn("-XX:+UseG1GC", dry_payload["command"])
            self.assertIn("--quickPlayMultiplayer", dry_payload["command"])


if __name__ == "__main__":
    unittest.main()
