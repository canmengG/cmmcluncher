"""Tests for build-time obfuscated CurseForge API key resolution and emission."""

from __future__ import annotations

import importlib.util
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mc_launcher.core.cf_key import (
    clean_builtin_module,
    deobfuscate_key,
    emit_builtin_module,
    obfuscate_key,
    read_key_from_env_file,
    render_builtin_module,
    resolve_curseforge_api_key,
)
from mc_launcher.core.content import CurseForgeSource
from mc_launcher.core.net import CURSEFORGE_API_HOSTS


class CurseForgeKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp(prefix="mc-launcher-cfkey-"))
        self.addCleanup(shutil.rmtree, self.work, True)

    def test_obfuscate_roundtrip_is_randomized_and_hides_plaintext(self) -> None:
        sample = "cf_fake_sample_key_0123456789_abcdef"
        m1, p1, c1 = obfuscate_key(sample)
        m2, p2, c2 = obfuscate_key(sample)
        self.assertEqual(deobfuscate_key(m1, p1, c1), sample)
        self.assertEqual(deobfuscate_key(m2, p2, c2), sample)
        self.assertNotEqual(c1, c2)

        rendered = render_builtin_module(sample)
        self.assertNotIn(sample, rendered)
        self.assertNotIn("cf_fake_sample", rendered)

    def test_read_key_from_env_file_parses_quotes_comments_and_priority(self) -> None:
        env_path = self.work / ".env.local"
        env_path.write_text(
            "# comment line\n"
            "OTHER_VAR=ignored\n"
            'CURSEFORGE_API_KEY="from_curseforge_var"\n',
            encoding="utf-8",
        )
        self.assertEqual(read_key_from_env_file(env_path), "from_curseforge_var")

        env_path.write_text(
            "CURSEFORGE_API_KEY=secondary\n"
            "export MC_LAUNCHER_CF_API_KEY='primary_key'\n",
            encoding="utf-8",
        )
        self.assertEqual(read_key_from_env_file(env_path), "primary_key")

    def test_resolve_precedence(self) -> None:
        env_path = self.work / ".env.local"
        env_path.write_text("CURSEFORGE_API_KEY=from_file\n", encoding="utf-8")

        with mock.patch.dict(os.environ, {}, clear=True):
            # 4. Falls back to .env.local
            with mock.patch(
                "mc_launcher.core.cf_key.load_builtin_key", return_value=""
            ):
                self.assertEqual(
                    resolve_curseforge_api_key(env_file=env_path), "from_file"
                )
            # 3. Builtin beats .env.local
            with mock.patch(
                "mc_launcher.core.cf_key.load_builtin_key", return_value="from_builtin"
            ):
                self.assertEqual(
                    resolve_curseforge_api_key(env_file=env_path), "from_builtin"
                )
            # 2. Environment beats builtin
            with (
                mock.patch.dict(
                    os.environ, {"CURSEFORGE_API_KEY": "from_env"}, clear=False
                ),
                mock.patch(
                    "mc_launcher.core.cf_key.load_builtin_key", return_value="from_builtin"
                ),
            ):
                self.assertEqual(
                    resolve_curseforge_api_key(env_file=env_path), "from_env"
                )
                # 1. Explicit beats everything
                self.assertEqual(
                    resolve_curseforge_api_key(
                        explicit="from_explicit", env_file=env_path
                    ),
                    "from_explicit",
                )

    def test_emit_and_clean_builtin_module_roundtrip(self) -> None:
        out = self.work / "_cf_builtin.py"
        sample = "cf_build_injected_test_token_xyz"
        written = emit_builtin_module(sample, output=out)
        self.assertEqual(written, out)
        self.assertTrue(out.is_file())
        source_text = out.read_text(encoding="utf-8")
        self.assertNotIn(sample, source_text)

        # Dynamically execute emitted module by rewriting relative import to absolute
        runnable = source_text.replace(
            "from .cf_key import deobfuscate_key",
            "from mc_launcher.core.cf_key import deobfuscate_key",
        )
        runnable_path = self.work / "_cf_builtin_exec.py"
        runnable_path.write_text(runnable, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("_cf_builtin_exec", runnable_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual(module.get_builtin_key(), sample)

        clean_builtin_module(output=out)
        self.assertFalse(out.exists())

        # Empty key removes/skips generation cleanly
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(
                emit_builtin_module(
                    raw_key="",
                    output=out,
                    env_file=self.work / "missing.env",
                )
            )
            self.assertFalse(out.exists())

    def test_curseforge_source_pins_api_host_only(self) -> None:
        src = CurseForgeSource(api_key="test-fake-key")
        self.assertEqual(src.client.allowed_hosts, CURSEFORGE_API_HOSTS)


if __name__ == "__main__":
    unittest.main()
