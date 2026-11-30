"""Tests for local installed content inventory, toggle/remove, updates, and CLI."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mc_launcher import launcher
from mc_launcher.core.content import (
    SOURCE_CURSEFORGE,
    SOURCE_MODRINTH,
    ContentError,
    ContentFile,
    ContentProject,
    ContentVersion,
    CurseForgeSource,
    ModrinthSource,
    build_content_plan,
    install_content,
    read_content_sidecar,
    record_content_install,
)
from mc_launcher.core.installed import (
    check_installed_updates,
    remove_installed_item,
    scan_installed_items,
    toggle_installed_item,
)
from mc_launcher.core.paths import ensure_game_root
from mc_launcher.core.taskqueue import content_task_spec, rebuild_content_plan


class _FakeHttpClient:
    def __init__(self, *, get_map=None, post_map=None, download_bytes=None):
        self.get_map = get_map or {}
        self.post_map = post_map or {}
        self.download_bytes = download_bytes or {}
        self.calls = []

    def validate_initial(self, url: str) -> None:
        return None

    def read_bytes(self, url: str, **_kwargs) -> bytes:
        self.calls.append(("GET", url))
        for key, value in self.get_map.items():
            if key in url:
                return value
        raise AssertionError(f"Unexpected GET URL: {url}")

    def post_json(self, url: str, body: dict, **_kwargs) -> tuple[int, bytes]:
        self.calls.append(("POST", url, body))
        for key, value in self.post_map.items():
            if key in url:
                return 200, value
        raise AssertionError(f"Unexpected POST URL: {url}")

    def download_file(self, spec, **_kwargs) -> int:
        payload = self.download_bytes[spec.url]
        spec.dest.parent.mkdir(parents=True, exist_ok=True)
        spec.dest.write_bytes(payload)
        return len(payload)


def _sha1_bytes(payload: bytes) -> str:
    return hashlib.sha1(payload).hexdigest()


def _create_world(game_dir: Path, name: str = "MyWorld") -> Path:
    world = game_dir / "saves" / name
    world.mkdir(parents=True, exist_ok=True)
    (world / "level.dat").write_bytes(b"level")
    (world / "datapacks").mkdir(exist_ok=True)
    return world


class InstalledContentTests(unittest.TestCase):
    def test_scan_all_types_toggle_and_remove_with_sidecar_sync(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            root = ensure_game_root(tmp / ".minecraft")
            gdir = root.root
            mods = gdir / "mods"
            mods.mkdir(parents=True, exist_ok=True)
            (gdir / "resourcepacks").mkdir(parents=True, exist_ok=True)
            (gdir / "shaderpacks").mkdir(parents=True, exist_ok=True)
            world = _create_world(gdir)

            sodium_bytes = b"sodium-jar"
            sodium_sha = _sha1_bytes(sodium_bytes)
            sodium_path = mods / "sodium-0.5.8.jar"
            sodium_path.write_bytes(sodium_bytes)
            (mods / "manual-mod.jar.disabled").write_bytes(b"manual")
            (mods / "partial.jar.part").write_bytes(b"partial")
            (gdir / "resourcepacks" / "faithful.zip").write_bytes(b"rp")
            (gdir / "shaderpacks" / "bsl.zip.disabled").write_bytes(b"sh")
            (world / "datapacks" / "terralith.zip").write_bytes(b"dp")

            proj = ContentProject(
                id="AANobbMI",
                slug="sodium",
                title="Sodium",
                description="",
                author="jellysquid3",
                project_type="mod",
                categories=(),
                downloads=0,
                follows=0,
                date_modified=None,
                source=SOURCE_MODRINTH,
            )
            cf = ContentFile(
                url="https://cdn.modrinth.com/data/AANobbMI/versions/1/sodium-0.5.8.jar",
                filename="sodium-0.5.8.jar",
                size=len(sodium_bytes),
                sha1=sodium_sha,
            )
            cv = ContentVersion(
                id="ver1",
                project_id="AANobbMI",
                version_number="mc1.20.1-0.5.8",
                name="0.5.8",
                game_versions=("1.20.1",),
                loaders=("fabric",),
                version_type="release",
                date_published=None,
                downloads=0,
                files=(cf,),
            )
            plan = build_content_plan(proj, cv, cf, gdir, "mod")
            record_content_install(plan)

            mod_items = scan_installed_items(gdir, "mod")
            self.assertEqual([i.active_filename for i in mod_items], ["sodium-0.5.8.jar", "manual-mod.jar"])
            self.assertTrue(mod_items[0].tracked)
            self.assertEqual(mod_items[0].title, "Sodium")
            self.assertFalse(mod_items[1].tracked)
            self.assertFalse(mod_items[1].enabled)

            self.assertEqual(len(scan_installed_items(gdir, "resourcepack")), 1)
            sh_items = scan_installed_items(gdir, "shader")
            self.assertEqual(len(sh_items), 1)
            self.assertFalse(sh_items[0].enabled)
            self.assertEqual(len(scan_installed_items(gdir, "datapack", world_dir=world)), 1)

            # Toggle sodium -> disabled and back -> enabled, verifying sidecar sync
            disabled = toggle_installed_item(mod_items[0], game_dir=gdir)
            self.assertFalse(disabled.enabled)
            self.assertEqual(disabled.filename, "sodium-0.5.8.jar.disabled")
            self.assertTrue((mods / "sodium-0.5.8.jar.disabled").is_file())
            sidecar = read_content_sidecar(gdir)
            self.assertEqual(sidecar[0]["filename"], "sodium-0.5.8.jar.disabled")

            reenabled = toggle_installed_item(disabled, game_dir=gdir)
            self.assertTrue(reenabled.enabled)
            self.assertTrue(sodium_path.is_file())

            # Collision refuses overwrite on toggle
            (mods / "manual-mod.jar").write_bytes(b"dup")
            manual_disabled = next(i for i in scan_installed_items(gdir, "mod") if not i.enabled)
            with self.assertRaises(ContentError):
                toggle_installed_item(manual_disabled, game_dir=gdir)

            # Remove sodium and confirm sidecar cleaned
            remove_installed_item(reenabled, game_dir=gdir)
            self.assertFalse(sodium_path.exists())
            self.assertEqual(read_content_sidecar(gdir), [])

    def test_symlink_and_path_traversal_refused(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            root = ensure_game_root(tmp / ".minecraft")
            mods = root.root / "mods"
            mods.mkdir(parents=True, exist_ok=True)
            outside = tmp / "outside.jar"
            outside.write_bytes(b"secret")

            fake = scan_installed_items(root.root, "mod")
            self.assertEqual(fake, [])

            # Manually craft an InstalledItem pointing outside mods/
            from mc_launcher.core.installed import InstalledItem

            bad_item = InstalledItem(
                path=outside,
                filename="outside.jar",
                active_filename="outside.jar",
                content_type="mod",
                enabled=True,
                size_bytes=6,
                modified=None,
            )
            with self.assertRaises(ContentError):
                toggle_installed_item(bad_item, game_dir=root.root)
            with self.assertRaises(ContentError):
                remove_installed_item(bad_item, game_dir=root.root)

    def test_check_updates_modrinth_sha1_tracked_and_curseforge_warning(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            root = ensure_game_root(tmp / ".minecraft")
            gdir = root.root
            mods = gdir / "mods"
            mods.mkdir(parents=True, exist_ok=True)

            # Untracked jar matched via Modrinth SHA-1
            old_manual_bytes = b"old-iris-jar"
            old_manual_sha = _sha1_bytes(old_manual_bytes)
            (mods / "iris-1.7.0.jar").write_bytes(old_manual_bytes)

            # Tracked Modrinth jar
            old_tracked_bytes = b"old-lithium-jar"
            old_tracked_sha = _sha1_bytes(old_tracked_bytes)
            (mods / "lithium-0.11.jar").write_bytes(old_tracked_bytes)
            tracked_proj = ContentProject(
                id="gvQqBUqZ",
                slug="lithium",
                title="Lithium",
                description="",
                author="jellysquid3",
                project_type="mod",
                categories=(),
                downloads=0,
                follows=0,
                date_modified=None,
                source=SOURCE_MODRINTH,
            )
            tracked_cf = ContentFile(
                url="https://cdn.modrinth.com/data/gvQqBUqZ/versions/1/lithium-0.11.jar",
                filename="lithium-0.11.jar",
                size=len(old_tracked_bytes),
                sha1=old_tracked_sha,
            )
            tracked_cv = ContentVersion(
                id="v_old",
                project_id="gvQqBUqZ",
                version_number="0.11.0",
                name="0.11",
                game_versions=("1.20.1",),
                loaders=("fabric",),
                version_type="release",
                date_published=None,
                downloads=0,
                files=(tracked_cf,),
            )
            record_content_install(build_content_plan(tracked_proj, tracked_cv, tracked_cf, gdir, "mod"))

            # Tracked CurseForge jar without API key configured
            (mods / "cf-mod-1.0.jar").write_bytes(b"cf-old")
            cf_proj = ContentProject(
                id="238222",
                slug="jei",
                title="JEI",
                description="",
                author="mezz",
                project_type="mod",
                categories=(),
                downloads=0,
                follows=0,
                date_modified=None,
                source=SOURCE_CURSEFORGE,
            )
            cf_file = ContentFile(
                url="https://edge.forgecdn.net/files/1/1/cf-mod-1.0.jar",
                filename="cf-mod-1.0.jar",
                size=6,
                sha1=_sha1_bytes(b"cf-old"),
            )
            cf_ver = ContentVersion(
                id="cf1",
                project_id="238222",
                version_number="1.0.0",
                name="1.0",
                game_versions=("1.20.1",),
                loaders=("fabric",),
                version_type="release",
                date_published=None,
                downloads=0,
                files=(cf_file,),
            )
            record_content_install(build_content_plan(cf_proj, cf_ver, cf_file, gdir, "mod"))

            new_iris_bytes = b"new-iris-jar-v1.7.5"
            new_iris_sha = _sha1_bytes(new_iris_bytes)
            new_lith_bytes = b"new-lithium-jar-v0.12"
            new_lith_sha = _sha1_bytes(new_lith_bytes)

            hash_update_payload = json.dumps(
                {
                    old_manual_sha: {
                        "id": "v_iris_new",
                        "project_id": "YL57xq9U",
                        "name": "Iris 1.7.5",
                        "version_number": "1.7.5",
                        "version_type": "release",
                        "game_versions": ["1.20.1"],
                        "loaders": ["fabric"],
                        "files": [
                            {
                                "url": "https://cdn.modrinth.com/data/YL57xq9U/versions/2/iris-1.7.5.jar",
                                "filename": "iris-1.7.5.jar",
                                "size": len(new_iris_bytes),
                                "primary": True,
                                "hashes": {"sha1": new_iris_sha},
                            }
                        ],
                    }
                }
            ).encode("utf-8")
            projects_payload = json.dumps(
                [
                    {
                        "id": "YL57xq9U",
                        "slug": "iris",
                        "title": "Iris Shaders",
                        "description": "",
                        "project_type": "mod",
                    }
                ]
            ).encode("utf-8")
            lith_versions_payload = json.dumps(
                [
                    {
                        "id": "v_lith_new",
                        "project_id": "gvQqBUqZ",
                        "name": "Lithium 0.12.0",
                        "version_number": "0.12.0",
                        "version_type": "release",
                        "game_versions": ["1.20.1"],
                        "loaders": ["fabric"],
                        "files": [
                            {
                                "url": "https://cdn.modrinth.com/data/gvQqBUqZ/versions/2/lithium-0.12.0.jar",
                                "filename": "lithium-0.12.0.jar",
                                "size": len(new_lith_bytes),
                                "primary": True,
                                "hashes": {"sha1": new_lith_sha},
                            }
                        ],
                    }
                ]
            ).encode("utf-8")

            fake_http = _FakeHttpClient(
                get_map={
                    "/projects": projects_payload,
                    "/project/gvQqBUqZ/version": lith_versions_payload,
                },
                post_map={"/version_files/update": hash_update_payload},
                download_bytes={
                    "https://cdn.modrinth.com/data/YL57xq9U/versions/2/iris-1.7.5.jar": new_iris_bytes,
                },
            )
            modrinth = ModrinthSource(client=fake_http, cache_root=tmp / "cache")

            items = scan_installed_items(gdir, "mod")
            candidates, warnings = check_installed_updates(
                items,
                game_dir=gdir,
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
                modrinth_source=modrinth,
            )
            self.assertEqual(len(candidates), 2)
            self.assertTrue(any("CurseForge" in w for w in warnings))

            # Verify TaskQueue roundtrip preserves replace_path and rejects forged replace_path
            iris_cand = next(c for c in candidates if c.project.id == "YL57xq9U")
            spec = content_task_spec(iris_cand.plan)
            rebuilt, _segs = rebuild_content_plan(spec)
            self.assertEqual(rebuilt.replace_path, (mods / "iris-1.7.0.jar").resolve())

            forged = dict(spec)
            forged["replace_path"] = str(tmp / "evil.txt")
            with self.assertRaises(ContentError):
                rebuild_content_plan(forged)

            # Atomic install_content writes new file and removes replaced old jar
            outcome = install_content(rebuilt, client=fake_http, confirmed=True)
            self.assertTrue(outcome.plan.dest.is_file())
            self.assertFalse((mods / "iris-1.7.0.jar").exists())

    def test_cli_installed_commands(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp = Path(raw_tmp)
            root = ensure_game_root(tmp / ".minecraft")
            mods = root.root / "mods"
            mods.mkdir(parents=True, exist_ok=True)
            mod_file = mods / "demo-mod-1.0.jar"
            mod_file.write_bytes(b"demo")

            out = []
            with mock.patch("sys.argv", ["mc", "--game-dir", str(root.root), "--installed-list"]):
                with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(str(x) for x in a))):
                    rc = launcher.main()
            self.assertEqual(rc, 0)
            self.assertIn("demo-mod-1.0.jar", "\n".join(out))

            with mock.patch("sys.argv", ["mc", "--game-dir", str(root.root), "--installed-toggle", "demo-mod-1.0.jar"]):
                with mock.patch("builtins.print"):
                    rc2 = launcher.main()
            self.assertEqual(rc2, 0)
            self.assertFalse(mod_file.exists())
            self.assertTrue((mods / "demo-mod-1.0.jar.disabled").is_file())

            # Non-interactive remove without --yes returns 130
            with mock.patch("sys.argv", ["mc", "--game-dir", str(root.root), "--installed-remove", "demo-mod-1.0.jar"]):
                rc3 = launcher.main()
            self.assertEqual(rc3, 130)
            self.assertTrue((mods / "demo-mod-1.0.jar.disabled").is_file())

            with mock.patch("sys.argv", ["mc", "--game-dir", str(root.root), "--installed-remove", "demo-mod-1.0.jar", "--yes"]):
                with mock.patch("builtins.print"):
                    rc4 = launcher.main()
            self.assertEqual(rc4, 0)
            self.assertFalse((mods / "demo-mod-1.0.jar.disabled").exists())


if __name__ == "__main__":
    unittest.main()
