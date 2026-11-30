"""Unit, security-redaction, bundle-export, and CLI tests for core diagnostics."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mc_launcher.core.diagnostics import (
    ZERO_UUID,
    diagnose_crash,
    discover_crash_artifacts,
    export_diagnostic_bundle,
    format_crash_report,
    redact_text,
)
from mc_launcher.core.errors import LauncherError
from mc_launcher.core.paths import ensure_game_root
from mc_launcher.launcher import main as cli_main


class DiagnosticsCoreTests(unittest.TestCase):
    def test_redaction_strips_secrets_and_preserves_versions(self) -> None:
        fake_jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        sample_guid = "12345678-9abc-4def-8123-456789abcdef"
        raw = "\n".join(
            [
                "Minecraft 1.20.1 on Java 17.0.9.1",
                f"--username TestPlayer99 --uuid {sample_guid} --accessToken super_secret_tok_999 --clientId=my_client_secret --xuid 987654321",
                f"--quickPlayMultiplayer play.private.example.com:25565",
                f"Authorization: Bearer {fake_jwt}",
                f'{{"curseforge_api_key": "$2a$10$abcdefSecretKey", "ms_client_id": "{sample_guid}", "zero": "{ZERO_UUID}"}}',
                r"Path: C:\Users\AliceWin\AppData\Roaming\.minecraft\logs\latest.log and D:/Users/AliceWin/test",
                "Setting user: TestPlayer99",
                "(Session ID is token:secret123:uuid456)",
                "Connecting to 203.0.113.42, 25565 [/198.51.100.7:25565] server=192.0.2.88",
                "Player TestPlayer99 triggered customSecretValueABC",
            ]
        )
        redacted = redact_text(
            raw,
            extra_secrets=["customSecretValueABC", "$2a$10$abcdefSecretKey"],
            username="TestPlayer99",
        )
        self.assertIn("Minecraft 1.20.1 on Java 17.0.9.1", redacted)
        self.assertIn(ZERO_UUID, redacted)
        self.assertIn(r"C:\Users\<user>\AppData", redacted)
        self.assertIn("D:/Users/<user>/test", redacted)
        for sensitive in (
            "super_secret_tok_999",
            "my_client_secret",
            "987654321",
            fake_jwt,
            sample_guid,
            "AliceWin",
            "TestPlayer99",
            "play.private.example.com:25565",
            "203.0.113.42",
            "198.51.100.7",
            "192.0.2.88",
            "token:secret123:uuid456",
            "customSecretValueABC",
            "$2a$10$abcdefSecretKey",
        ):
            self.assertNotIn(sensitive, redacted)

    def test_diagnostic_rules_and_suspected_mods(self) -> None:
        cases = [
            (
                "java_class_version",
                ["java.lang.UnsupportedClassVersionError: net/example/Mod has been compiled by a more recent version of the Java Runtime (class file version 65.0), this version of the Java Runtime only recognizes class file versions up to 61.0"],
                1,
                "Java 21",
            ),
            (
                "java_version_too_new",
                ["java.lang.ClassCastException: class jdk.internal.loader.ClassLoaders$AppClassLoader cannot be cast to class java.net.URLClassLoader"],
                1,
                "过高",
            ),
            (
                "out_of_memory",
                ["java.lang.OutOfMemoryError: Java heap space"],
                -1,
                "OutOfMemoryError",
            ),
            (
                "fabric_quilt_mod_resolution",
                [
                    "Incompatible mods found!",
                    "Could not find required mod 'fabric-api' needed by mod 'examplemod'",
                ],
                1,
                "Fabric / Quilt",
            ),
            (
                "forge_neoforge_mod_loading",
                [
                    "net.minecraftforge.fml.ModLoadingException: Example Mod (example_forge_mod) encountered an error",
                    "Mod File: mods/example_forge_mod-1.0.jar",
                ],
                1,
                "Forge / NeoForge",
            ),
            (
                "mixin_conflict",
                ["org.spongepowered.asm.mixin.transformer.throwables.MixinApplyError: Mixin [mods/bad-mixin.jar:mixins.json] failed"],
                1,
                "Mixin",
            ),
            (
                "opengl_graphics_driver",
                ["GLFW error 65542: WGL: The driver does not appear to support OpenGL (nvoglv64.dll)"],
                -1,
                "OpenGL",
            ),
            (
                "native_jvm_crash",
                ["# A fatal error has been detected by the Java Runtime Environment:", "# EXCEPTION_ACCESS_VIOLATION (0xc0000005)"],
                -1073741819,
                "原生层崩溃",
            ),
            (
                "jvm_args_error",
                ["Unrecognized VM option 'BogusFlagName'", "Error: Could not create the Java Virtual Machine."],
                1,
                "JVM 启动参数",
            ),
            (
                "file_permission_or_lock",
                ["java.nio.file.AccessDeniedException: C:\\Program Files\\mc\\logs\\latest.log"],
                1,
                "权限不足",
            ),
            (
                "missing_or_corrupt_files",
                ["java.util.zip.ZipException: invalid CEN header (bad signature) for mods/broken-mod.jar"],
                1,
                "缺失或损坏",
            ),
        ]
        for expected_rule, lines, code, keyword in cases:
            with self.subTest(rule=expected_rule):
                report = diagnose_crash(
                    exit_code=code,
                    version_id="1.20.1",
                    log_lines=lines,
                )
                self.assertTrue(report.findings)
                self.assertEqual(report.findings[0].rule_id, expected_rule)
                self.assertIn(keyword, format_crash_report(report))

        fabric_report = diagnose_crash(
            exit_code=1,
            log_lines=[
                "Incompatible mods found!",
                "Suspected Mods: Sodium (sodium), Iris (iris)",
                "Mod 'fabric-api' required",
            ],
        )
        self.assertIn("Sodium", fabric_report.suspected_mods)
        self.assertIn("Iris", fabric_report.suspected_mods)

    def test_unknown_crash_and_healthy_fallback(self) -> None:
        unknown = diagnose_crash(exit_code=42, log_lines=["Something weird stopped"])
        self.assertEqual(unknown.findings[0].rule_id, "unknown_crash")

        healthy = diagnose_crash(exit_code=0, log_lines=["[INFO] Stopped cleanly"])
        self.assertEqual(healthy.findings[0].rule_id, "no_crash_detected")

    def test_artifact_discovery_since_epoch_truncation_and_symlink_safety(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            game_dir = Path(raw_tmp) / "instance"
            (game_dir / "crash-reports").mkdir(parents=True)
            (game_dir / "logs").mkdir(parents=True)

            old_crash = game_dir / "crash-reports" / "crash-old.txt"
            old_crash.write_text("Old crash", encoding="utf-8")
            old_time = time.time() - 3600
            os.utime(old_crash, (old_time, old_time))

            launch_started = time.time()
            artifacts_filtered = discover_crash_artifacts(
                game_dir, since_epoch=launch_started
            )
            self.assertIsNone(artifacts_filtered.crash_report)

            fresh_crash = game_dir / "crash-reports" / "crash-fresh.txt"
            # >256 KB so head+tail truncation is exercised
            fresh_crash.write_text(
                "HEADER-START\n" + ("A" * 300_000) + "\njava.lang.OutOfMemoryError: Java heap space\nTAIL-END\n",
                encoding="utf-8",
            )
            latest_log = game_dir / "logs" / "latest.log"
            latest_log.write_text("Recent latest log line\n", encoding="utf-8")

            hs_err = game_dir / "hs_err_pid1234.log"
            hs_err.write_text("# Problematic frame:\n", encoding="utf-8")

            report = diagnose_crash(
                game_dir=game_dir,
                exit_code=1,
                version_id="1.20.1-fabric",
                since_epoch=launch_started,
            )
            self.assertEqual(report.artifacts.crash_report, fresh_crash)
            self.assertEqual(report.artifacts.hs_err_log, hs_err)
            self.assertEqual(report.findings[0].rule_id, "out_of_memory")

            # Explicit symlink refusal
            target = game_dir / "real.log"
            target.write_text("hello", encoding="utf-8")
            link = game_dir / "link.log"
            try:
                os.symlink(target, link)
            except OSError:
                pass
            else:
                with self.assertRaises(LauncherError):
                    discover_crash_artifacts(None, explicit_log=link)

    def test_export_bundle_redacts_every_zip_entry(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            game_dir = tmp / ".minecraft"
            (game_dir / "crash-reports").mkdir(parents=True)
            (game_dir / "logs").mkdir(parents=True)
            (game_dir / "mods").mkdir(parents=True)
            (game_dir / "mods" / "sodium-1.0.jar").write_bytes(b"jar")
            (game_dir / "mods" / "oldmod.jar.disabled").write_bytes(b"jar")

            secret_guid = "98765432-1234-4abc-9def-0123456789ab"
            secret_token = "ms_refresh_token_super_secret_xyz"
            cf_key = "cf_live_api_key_998877"
            win_user = "RealOwnerAccount"
            player = "SecretPlayerName"

            crash_file = game_dir / "crash-reports" / "crash-2026.txt"
            crash_file.write_text(
                f"java.lang.OutOfMemoryError: Java heap space\n"
                f"Setting user: {player}\n"
                f"Path: C:\\Users\\{win_user}\\AppData\\Roaming\\.minecraft\n",
                encoding="utf-8",
            )
            (game_dir / "logs" / "latest.log").write_text(
                f"Connecting to 203.0.113.99, 25565\n--accessToken {secret_token}\n",
                encoding="utf-8",
            )

            report = diagnose_crash(
                game_dir=game_dir,
                exit_code=-1,
                version_id="1.20.1",
                java_path=f"C:\\Users\\{win_user}\\java\\bin\\java.exe",
                required_java_major=17,
                detected_java_major=17,
                extra_secrets=[secret_token, cf_key, secret_guid, win_user],
                username=player,
            )

            out_zip = tmp / "exports" / "bundle"
            written = export_diagnostic_bundle(
                report,
                out_zip,
                launcher_log_lines=[
                    f"启动命令：java --accessToken {secret_token} --username {player} --uuid {secret_guid}"
                ],
                config_snapshot={
                    "game_dir": f"C:\\Users\\{win_user}\\AppData\\Roaming\\.minecraft",
                    "memory_mb": "4096",
                    "username": player,
                    "ms_client_id": secret_guid,
                    "curseforge_api_key": cf_key,
                    "appearance_mode": "dark",
                },
                profile_snapshot={
                    "enabled": True,
                    "memory_mb": 4096,
                    "quick_play_server": "secret.server.local:25565",
                    "java_path": f"C:\\Users\\{win_user}\\jdk21\\bin\\java.exe",
                },
                extra_secrets=[secret_token, cf_key, secret_guid, win_user],
                username=player,
            )
            self.assertTrue(written.is_file())
            self.assertEqual(written.suffix, ".zip")

            with zipfile.ZipFile(written) as zf:
                names = set(zf.namelist())
                self.assertTrue(
                    {
                        "diagnosis.txt",
                        "diagnosis.json",
                        "environment.json",
                        "config-redacted.json",
                        "profile-redacted.json",
                        "launcher-log.txt",
                        "crash-report.txt",
                        "latest.log",
                    }.issubset(names)
                )
                self.assertNotIn("account.dat", names)
                cfg = json.loads(zf.read("config-redacted.json").decode("utf-8"))
                self.assertNotIn("ms_client_id", cfg)
                self.assertNotIn("curseforge_api_key", cfg)
                self.assertNotIn("username", cfg)
                env_json = json.loads(zf.read("environment.json").decode("utf-8"))
                self.assertEqual(len(env_json["installed_mods"]), 2)

                for name in names:
                    body = zf.read(name).decode("utf-8", errors="replace")
                    for forbidden in (
                        secret_token,
                        cf_key,
                        secret_guid,
                        win_user,
                        player,
                        "203.0.113.99",
                    ):
                        self.assertNotIn(forbidden, body, f"Leaked {forbidden} in {name}")

    def test_cli_diagnose_crash_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            root = ensure_game_root(tmp / ".minecraft")
            vdir = root.versions_dir / "1.20.1"
            vdir.mkdir(parents=True)
            (vdir / "1.20.1.json").write_text(
                json.dumps(
                    {
                        "id": "1.20.1",
                        "type": "release",
                        "mainClass": "net.minecraft.client.main.Main",
                        "javaVersion": {"majorVersion": 17},
                    }
                ),
                encoding="utf-8",
            )
            (vdir / "crash-reports").mkdir(parents=True)
            crash_path = vdir / "crash-reports" / "crash-latest.txt"
            crash_path.write_text(
                "java.lang.UnsupportedClassVersionError: compiled by a more recent version of the Java Runtime (class file version 65.0)\n"
                "--accessToken my_cli_secret_token_88\n",
                encoding="utf-8",
            )
            export_path = tmp / "cli-diag.zip"

            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.dict(
                os.environ, {"APPDATA": str(tmp / "appdata")}
            ), mock.patch.object(
                sys,
                "argv",
                [
                    "MinecraftLauncher",
                    "--game-dir",
                    str(root.root),
                    "--game-version",
                    "1.20.1",
                    "--isolated",
                    "--diagnose-crash",
                    "--crash-log",
                    str(crash_path),
                    "--export-diagnostics",
                    str(export_path),
                ],
            ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = cli_main()

            self.assertEqual(code, 0, stderr.getvalue())
            out_text = stdout.getvalue()
            self.assertIn("Java 21", out_text)
            self.assertNotIn("my_cli_secret_token_88", out_text)
            self.assertTrue(export_path.is_file())
            with zipfile.ZipFile(export_path) as zf:
                self.assertIn("diagnosis.txt", zf.namelist())
                self.assertNotIn(
                    "my_cli_secret_token_88",
                    zf.read("explicit-log.txt").decode("utf-8"),
                )


if __name__ == "__main__":
    unittest.main()
