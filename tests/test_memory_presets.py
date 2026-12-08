"""Tests for system memory detection, optimization, adaptive recommendations, and GC presets."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mc_launcher.core.errors import LauncherError
from mc_launcher.core.memory import (
    AUTO_MAX_MEMORY_MB,
    AUTO_MIN_MEMORY_MB,
    MEMORY_ALIGN_MB,
    MemoryOptimizationResult,
    SystemMemoryInfo,
    available_reserve_mb,
    detect_system_memory,
    is_modded_loader,
    memory_warning_text,
    optimize_system_memory,
    recommend_memory_mb,
    resolve_auto_memory_mb,
)
from mc_launcher.core.profiles import (
    DEFAULT_LAUNCH_PRESET,
    LAUNCH_PRESETS,
    VALID_LAUNCH_PRESETS,
    GlobalLaunchSettings,
    VersionProfile,
    normalize_launch_preset,
    resolve_global_jvm_args,
    resolve_profile_launch_options,
)
from mc_launcher.core.settings import (
    auto_java_enabled,
    auto_memory_enabled,
    global_jvm_args,
    launch_preset,
    load_global_launch_settings,
    memory_optimize_on_launch_enabled,
    save_config,
    save_global_launch_settings,
    set_auto_java_enabled,
    set_auto_memory_enabled,
    set_global_jvm_args,
    set_launch_preset,
    set_memory_optimize_on_launch_enabled,
)


class MemoryDetectionAndRecommendTests(unittest.TestCase):
    def test_detect_system_memory_provider_and_windows_native(self) -> None:
        injected = detect_system_memory(
            provider=lambda: SystemMemoryInfo(total_mb=16384, available_mb=10240)
        )
        self.assertEqual(injected, SystemMemoryInfo(total_mb=16384, available_mb=10240))
        self.assertIn("16.0 GB", injected.summary_text())
        self.assertIn("10.0 GB", injected.summary_text())

        # Clamps available_mb <= total_mb and handles failure gracefully
        clamped = detect_system_memory(
            provider=lambda: SystemMemoryInfo(total_mb=8192, available_mb=99999)
        )
        self.assertEqual(clamped, SystemMemoryInfo(total_mb=8192, available_mb=8192))

        self.assertIsNone(detect_system_memory(provider=lambda: None))

        def _boom():
            raise RuntimeError("boom")

        self.assertIsNone(detect_system_memory(provider=_boom))

        if os.name == "nt":
            real = detect_system_memory()
            self.assertIsNotNone(real)
            assert real is not None
            self.assertGreater(real.total_mb, 0)
            self.assertGreaterEqual(real.total_mb, real.available_mb)

    def test_recommendations_across_ram_tiers_and_gc_presets(self) -> None:
        # 4 GB host (avail soft reserve 1536 -> 3584 - 1536 = 2048; total reserve 2048 -> 2048)
        ram_4g = SystemMemoryInfo(total_mb=4096, available_mb=3584)
        self.assertEqual(recommend_memory_mb(ram_4g, is_modded=False, preset="g1gc"), 1536)
        self.assertEqual(recommend_memory_mb(ram_4g, is_modded=False, preset="parallel"), 1024)
        self.assertEqual(recommend_memory_mb(ram_4g, is_modded=True, preset="g1gc"), 2048)

        # 8 GB host (avail soft reserve 1536 -> 5632 - 1536 = 4096)
        ram_8g = SystemMemoryInfo(total_mb=8192, available_mb=5632)
        v_8g = recommend_memory_mb(ram_8g, is_modded=False, preset="g1gc")
        m_8g = recommend_memory_mb(ram_8g, is_modded=True, preset="g1gc")
        l_8g = recommend_memory_mb(ram_8g, is_modded=True, preset="parallel")
        p_8g = recommend_memory_mb(ram_8g, is_modded=True, preset="g1gc_aikar")
        self.assertEqual(v_8g, 2048)
        self.assertEqual(m_8g, 3072)
        self.assertEqual(l_8g, 2048)
        self.assertEqual(p_8g, 4096)
        self.assertLessEqual(p_8g, ram_8g.available_mb - available_reserve_mb(8192))

        # Legacy preset aliases produce identical memory recommendations
        self.assertEqual(recommend_memory_mb(ram_8g, is_modded=True, preset="balanced"), m_8g)
        self.assertEqual(recommend_memory_mb(ram_8g, is_modded=True, preset="lightweight"), l_8g)
        self.assertEqual(recommend_memory_mb(ram_8g, is_modded=True, preset="modpack"), p_8g)

        # 16 GB host (total reserve 3072, avail soft reserve 2048)
        ram_16g = SystemMemoryInfo(total_mb=16384, available_mb=12288)
        v_16g = recommend_memory_mb(ram_16g, is_modded=False, preset="g1gc")
        m_16g = recommend_memory_mb(ram_16g, is_modded=True, preset="g1gc")
        l_16g = recommend_memory_mb(ram_16g, is_modded=True, preset="parallel")
        p_16g = recommend_memory_mb(ram_16g, is_modded=True, preset="g1gc_aikar")
        self.assertEqual(v_16g, 4096)
        self.assertEqual(m_16g, 6144)
        self.assertEqual(l_16g, 4096)
        self.assertEqual(p_16g, 8192)
        self.assertGreater(m_16g, v_16g)
        self.assertGreater(p_16g, m_16g)
        self.assertLess(l_16g, m_16g)

        # 32 GB host (total reserve 4096, avail soft reserve 2048)
        ram_32g = SystemMemoryInfo(total_mb=32768, available_mb=24576)
        self.assertEqual(recommend_memory_mb(ram_32g, is_modded=False, preset="g1gc"), 4096)
        self.assertEqual(recommend_memory_mb(ram_32g, is_modded=True, preset="g1gc"), 8192)
        self.assertEqual(recommend_memory_mb(ram_32g, is_modded=True, preset="g1gc_aikar"), 10240)

        # 64 GB host caps auto allocation at 12288 MB
        ram_64g = SystemMemoryInfo(total_mb=65536, available_mb=50000)
        capped = recommend_memory_mb(ram_64g, is_modded=True, preset="g1gc_aikar")
        self.assertEqual(capped, AUTO_MAX_MEMORY_MB)

        # All outputs strictly 512 MB aligned and within [1024, 12288]
        for val in (v_8g, m_8g, l_8g, p_8g, v_16g, m_16g, l_16g, p_16g, capped):
            self.assertEqual(val % MEMORY_ALIGN_MB, 0)
            self.assertGreaterEqual(val, AUTO_MIN_MEMORY_MB)
            self.assertLessEqual(val, AUTO_MAX_MEMORY_MB)

    def test_low_available_memory_soft_reserve_and_min_floor(self) -> None:
        # 16 GB host with browser open (4096 MB free -> soft reserve 2048 -> 2048 MB, not over-clamped to 1024)
        ram_browser = SystemMemoryInfo(total_mb=16384, available_mb=4096)
        self.assertEqual(
            recommend_memory_mb(ram_browser, is_modded=True, preset="g1gc"),
            2048,
        )

        # 16 GB host with 5120 MB free -> soft reserve 2048 -> 3072 MB
        ram_tight_16g = SystemMemoryInfo(total_mb=16384, available_mb=5120)
        self.assertEqual(
            recommend_memory_mb(ram_tight_16g, is_modded=True, preset="g1gc_aikar"),
            3072,
        )

        # 8 GB host with 3584 MB free -> soft reserve 1536 -> 2048 MB
        ram_tight_8g = SystemMemoryInfo(total_mb=8192, available_mb=3584)
        self.assertEqual(
            recommend_memory_mb(ram_tight_8g, is_modded=True, preset="g1gc"),
            2048,
        )

        # Extreme pressure still keeps safe minimum floor 1024 MB
        ram_critical = SystemMemoryInfo(total_mb=16384, available_mb=1500)
        self.assertEqual(
            recommend_memory_mb(ram_critical, is_modded=True, preset="g1gc_aikar"),
            AUTO_MIN_MEMORY_MB,
        )

        # Fallback when detection fails
        self.assertEqual(recommend_memory_mb(None, is_modded=False, preset="g1gc"), 2048)
        self.assertEqual(recommend_memory_mb(None, is_modded=True, preset="g1gc_aikar"), 4096)
        self.assertEqual(recommend_memory_mb(None, is_modded=False, preset="parallel"), 1536)

    def test_optimize_system_memory_mock_and_recomputation(self) -> None:
        readings = iter(
            [
                SystemMemoryInfo(total_mb=16384, available_mb=4096),
                SystemMemoryInfo(total_mb=16384, available_mb=7168),
            ]
        )
        slept: list[float] = []

        result = optimize_system_memory(
            settle_seconds=0.2,
            memory_provider=lambda: next(readings),
            trimmer=lambda: (18, 42),
            sleeper=slept.append,
        )
        self.assertIsInstance(result, MemoryOptimizationResult)
        self.assertTrue(result.supported)
        self.assertEqual(result.trimmed_processes, 18)
        self.assertEqual(result.skipped_processes, 42)
        self.assertEqual(result.reclaimed_mb, 3072)
        self.assertEqual(slept, [0.2])
        self.assertIn("4.0 GB → 7.0 GB", result.summary_text())
        self.assertIn("释放约 3.0 GB", result.summary_text())

        # Recomputing automatic memory after optimization yields a healthier heap
        before_rec = recommend_memory_mb(result.before, is_modded=True, preset="g1gc")
        after_rec = recommend_memory_mb(result.after, is_modded=True, preset="g1gc")
        self.assertEqual(before_rec, 2048)
        self.assertEqual(after_rec, 5120)
        self.assertGreater(after_rec, before_rec)

        # Zero reclaimed memory gives a gentle neutral summary
        same_readings = iter(
            [
                SystemMemoryInfo(total_mb=16384, available_mb=8192),
                SystemMemoryInfo(total_mb=16384, available_mb=8192),
            ]
        )
        noop = optimize_system_memory(
            settle_seconds=0.0,
            memory_provider=lambda: next(same_readings),
            trimmer=lambda: (5, 10),
        )
        self.assertEqual(noop.reclaimed_mb, 0)
        self.assertIn("保持 8.0 GB", noop.summary_text())

        # Trimmer failure degrades gracefully without raising
        def _fail_trim():
            raise OSError("access denied")

        failed = optimize_system_memory(
            memory_provider=lambda: SystemMemoryInfo(total_mb=16384, available_mb=6144),
            trimmer=_fail_trim,
        )
        self.assertFalse(failed.supported)
        self.assertEqual(failed.reclaimed_mb, 0)
        self.assertEqual(failed.before, failed.after)

        # Native non-elevated Windows smoke (quick settle, must never raise)
        if os.name == "nt":
            live = optimize_system_memory(settle_seconds=0.05)
            self.assertTrue(live.supported)
            self.assertIsNotNone(live.before)
            self.assertIsNotNone(live.after)

    def test_resolve_auto_memory_and_warnings(self) -> None:
        ram_16g = SystemMemoryInfo(total_mb=16384, available_mb=10240)
        # Auto enabled ignores manual_memory_mb
        self.assertEqual(
            resolve_auto_memory_mb(
                auto_memory=True,
                manual_memory_mb=16384,
                system_memory=ram_16g,
                is_modded=True,
                preset="g1gc",
            ),
            6144,
        )
        # Auto disabled allows manual > 12288 MB
        self.assertEqual(
            resolve_auto_memory_mb(
                auto_memory=False,
                manual_memory_mb=16384,
                system_memory=ram_16g,
                is_modded=True,
                preset="g1gc",
            ),
            16384,
        )
        self.assertIsNotNone(memory_warning_text(14336, SystemMemoryInfo(32768, 24576)))
        self.assertIn("12 GB", memory_warning_text(14336, SystemMemoryInfo(32768, 24576)) or "")
        self.assertIn("可用内存", memory_warning_text(12288, ram_16g) or "")
        self.assertIsNone(memory_warning_text(6144, ram_16g))

        self.assertFalse(is_modded_loader("原版"))
        self.assertFalse(is_modded_loader("vanilla"))
        self.assertFalse(is_modded_loader(""))
        self.assertTrue(is_modded_loader("Fabric"))
        self.assertTrue(is_modded_loader("NeoForge"))


class LaunchPresetsAndPrecedenceTests(unittest.TestCase):
    def test_five_gc_presets_and_legacy_alias_mapping(self) -> None:
        self.assertEqual(DEFAULT_LAUNCH_PRESET, "g1gc")
        self.assertEqual(
            VALID_LAUNCH_PRESETS,
            ("g1gc", "g1gc_aikar", "zgc", "parallel", "custom"),
        )
        self.assertEqual(LAUNCH_PRESETS["g1gc"].label, "G1GC（默认）")
        self.assertEqual(LAUNCH_PRESETS["g1gc_aikar"].label, "G1GC Aikar（大堆整合包）")
        self.assertEqual(LAUNCH_PRESETS["zgc"].label, "ZGC（Java 21+）")
        self.assertEqual(LAUNCH_PRESETS["parallel"].label, "ParallelGC（低开销吞吐）")
        self.assertEqual(LAUNCH_PRESETS["custom"].label, "自定义")

        # Seamless backward compatibility with 0.14.0 preset ids
        self.assertEqual(normalize_launch_preset("balanced"), "g1gc")
        self.assertEqual(normalize_launch_preset("modpack"), "g1gc_aikar")
        self.assertEqual(normalize_launch_preset("lightweight"), "parallel")
        self.assertEqual(normalize_launch_preset("zgc"), "zgc")
        self.assertEqual(normalize_launch_preset("custom"), "custom")
        self.assertEqual(normalize_launch_preset("unknown-xyz"), "g1gc")
        self.assertEqual(normalize_launch_preset(None), "g1gc")

        # ParallelGC preset resolves to -XX:+UseParallelGC
        par_args, par_warns = resolve_global_jvm_args(
            GlobalLaunchSettings(preset="parallel"), java_major=17
        )
        self.assertEqual(par_args, ("-XX:+UseParallelGC",))
        self.assertEqual(par_warns, [])

        # Legacy "lightweight" resolves cleanly to ParallelGC
        legacy_args, legacy_warns = resolve_global_jvm_args(
            GlobalLaunchSettings(preset="lightweight"), java_major=8
        )
        self.assertEqual(legacy_args, ("-XX:+UseParallelGC",))
        self.assertEqual(legacy_warns, [])

    def test_zgc_safe_fallback_on_java_below_21(self) -> None:
        zgc_settings = GlobalLaunchSettings(preset="zgc", auto_memory=True)

        # Java 17 falls back to G1GC with a gentle warning
        args_17, warns_17 = resolve_global_jvm_args(zgc_settings, java_major=17)
        self.assertIn("-XX:+UseG1GC", args_17)
        self.assertNotIn("-XX:+UseZGC", args_17)
        self.assertEqual(len(warns_17), 1)
        self.assertIn("Java 17", warns_17[0])
        self.assertIn("G1GC", warns_17[0])

        # Java 8 also falls back safely
        args_8, warns_8 = resolve_global_jvm_args(zgc_settings, java_major=8)
        self.assertIn("-XX:+UseG1GC", args_8)
        self.assertEqual(len(warns_8), 1)

        # Java 21 keeps ZGC with zero warnings
        args_21, warns_21 = resolve_global_jvm_args(zgc_settings, java_major=21)
        self.assertEqual(args_21, ("-XX:+UseZGC", "-XX:+ZGenerational"))
        self.assertEqual(warns_21, [])

        # Java 23 keeps ZGC
        args_23, warns_23 = resolve_global_jvm_args(zgc_settings, java_major=23)
        self.assertEqual(args_23, ("-XX:+UseZGC", "-XX:+ZGenerational"))
        self.assertEqual(warns_23, [])

    def test_custom_and_named_presets(self) -> None:
        custom = GlobalLaunchSettings(
            preset="custom",
            auto_memory=False,
            global_jvm_args='-XX:+UseG1GC -Dfoo="C:\\My Pack"',
        )
        args, warns = resolve_global_jvm_args(custom, java_major=17)
        self.assertEqual(args, ("-XX:+UseG1GC", r"-Dfoo=C:\My Pack"))
        self.assertEqual(warns, [])

        # Switching away from custom ignores stale malformed custom text safely
        non_custom = GlobalLaunchSettings(
            preset="g1gc",
            auto_memory=True,
            global_jvm_args='-Dbroken="unclosed',
        )
        args_b, warns_b = resolve_global_jvm_args(non_custom, java_major=17)
        self.assertIn("-XX:+UseG1GC", args_b)
        self.assertEqual(warns_b, [])

        with self.assertRaises(LauncherError):
            resolve_global_jvm_args(
                GlobalLaunchSettings(preset="custom", global_jvm_args='-Dbad="unclosed')
            )

    def test_precedence_version_profile_over_global_over_default(self) -> None:
        fake_java = Path("java.exe")
        ram_16g = SystemMemoryInfo(total_mb=16384, available_mb=12288)
        global_aikar = GlobalLaunchSettings(preset="g1gc_aikar", auto_memory=True)

        # 1. Global preset + auto memory applied when no per-version profile enabled
        warns: list[str] = []
        opts_global = resolve_profile_launch_options(
            username="Steve",
            default_java_path=fake_java,
            default_memory_mb=2048,
            isolated=True,
            profile=VersionProfile(enabled=False, memory_mb=3072, custom_jvm_args="-XX:+UseSerialGC"),
            global_settings=global_aikar,
            java_major=17,
            system_memory=ram_16g,
            is_modded=True,
            warnings_out=warns,
        )
        self.assertEqual(opts_global.memory_mb, 8192)
        self.assertIn("-XX:+AlwaysPreTouch", opts_global.custom_jvm_args)
        self.assertEqual(warns, [])

        # 2. Enabled per-version profile overrides memory and JVM args
        opts_profile = resolve_profile_launch_options(
            username="Steve",
            default_java_path=fake_java,
            default_memory_mb=2048,
            isolated=True,
            profile=VersionProfile(
                enabled=True,
                memory_mb=3072,
                custom_jvm_args="-XX:+UseSerialGC",
            ),
            global_settings=global_aikar,
            java_major=17,
            system_memory=ram_16g,
            is_modded=True,
        )
        self.assertEqual(opts_profile.memory_mb, 3072)
        self.assertEqual(opts_profile.custom_jvm_args, ("-XX:+UseSerialGC",))

        # 3. Enabled per-version profile with empty JVM / None memory inherits global
        opts_inherit = resolve_profile_launch_options(
            username="Steve",
            default_java_path=fake_java,
            default_memory_mb=2048,
            isolated=True,
            profile=VersionProfile(
                enabled=True,
                memory_mb=None,
                custom_jvm_args="",
                fullscreen=True,
            ),
            global_settings=GlobalLaunchSettings(preset="zgc", auto_memory=True),
            java_major=17,
            system_memory=ram_16g,
            is_modded=False,
            warnings_out=warns,
        )
        self.assertTrue(opts_inherit.fullscreen)
        self.assertEqual(opts_inherit.memory_mb, 5120)
        self.assertIn("-XX:+UseG1GC", opts_inherit.custom_jvm_args)
        self.assertEqual(len(warns), 1)

        # 4. Explicit CLI override beats per-version profile and global
        opts_override = resolve_profile_launch_options(
            username="Steve",
            default_java_path=fake_java,
            default_memory_mb=2048,
            isolated=True,
            profile=VersionProfile(enabled=True, memory_mb=3072, custom_jvm_args="-XX:+UseSerialGC"),
            global_settings=global_aikar,
            override_memory_mb=5120,
            override_jvm_args="-Dcli.flag=1",
        )
        self.assertEqual(opts_override.memory_mb, 5120)
        self.assertEqual(opts_override.custom_jvm_args, ("-Dcli.flag=1",))

    def test_settings_persistence_roundtrip_and_legacy_compat(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp_dir = Path(raw_tmp)
            with mock.patch("mc_launcher.core.settings.app_data_dir", return_value=tmp_dir):
                # Defaults
                self.assertEqual(launch_preset(), "g1gc")
                self.assertTrue(auto_memory_enabled())
                self.assertTrue(memory_optimize_on_launch_enabled())
                self.assertTrue(auto_java_enabled())
                self.assertEqual(global_jvm_args(), "")

                # Legacy config keys read cleanly
                save_config(
                    {
                        "launch_preset": "modpack",
                        "java_manual": True,
                    }
                )
                self.assertEqual(launch_preset(), "g1gc_aikar")
                self.assertFalse(auto_java_enabled())

                set_launch_preset("parallel")
                set_auto_memory_enabled(False)
                set_memory_optimize_on_launch_enabled(False)
                set_auto_java_enabled(True)
                set_global_jvm_args("-XX:+UseG1GC -Dtest=1")

                self.assertEqual(launch_preset(), "parallel")
                self.assertFalse(auto_memory_enabled())
                self.assertFalse(memory_optimize_on_launch_enabled())
                self.assertTrue(auto_java_enabled())
                self.assertEqual(global_jvm_args(), "-XX:+UseG1GC -Dtest=1")

                loaded = load_global_launch_settings()
                self.assertEqual(
                    loaded,
                    GlobalLaunchSettings(
                        preset="parallel",
                        auto_memory=False,
                        global_jvm_args="-XX:+UseG1GC -Dtest=1",
                        memory_optimize_on_launch=False,
                    ),
                )

                # Unknown preset falls back cleanly
                set_launch_preset("does-not-exist")
                self.assertEqual(launch_preset(), "g1gc")

                save_global_launch_settings(
                    GlobalLaunchSettings(
                        preset="zgc",
                        auto_memory=True,
                        global_jvm_args="",
                        memory_optimize_on_launch=True,
                    )
                )
                self.assertEqual(
                    load_global_launch_settings(),
                    GlobalLaunchSettings(
                        preset="zgc",
                        auto_memory=True,
                        global_jvm_args="",
                        memory_optimize_on_launch=True,
                    ),
                )


if __name__ == "__main__":
    unittest.main()
