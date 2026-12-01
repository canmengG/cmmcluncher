"""Tests for launchable modpack instances (0.5.x, no network access)."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from mc_launcher.core.content import (
    CURSEFORGE_MANUAL_LIST_NAME,
    ContentError,
    CurseForgeSource,
    MODPACK_FORMAT_CURSEFORGE,
    ModpackIndex,
    read_curseforge_manifest,
    read_modpack_archive,
    read_mrpack,
)
from mc_launcher.core.modpack import (
    LoaderInstallResult,
    build_instance_plan,
    download_and_install_launchable_modpack,
    format_instance_plan,
    install_instance,
    install_modpack_archive,
    resolve_modpack_dependencies,
)
from mc_launcher.core.models import GameRoot
from mc_launcher.core.paths import has_isolated_game_data, version_game_dir
from mc_launcher.core.version import list_versions
from mc_launcher.core.version_admin import detect_loader

MOD_URL = "https://cdn.modrinth.com/data/u6dRKJwZ/versions/qrP02aGf/jei.jar"
MOD_BYTES = b"fake mod jar bytes"


class FakeClient:
    def __init__(self, downloads=None) -> None:
        self.downloads = downloads or {}
        self.calls = []

    def download_file(self, spec, *, progress=None, cancel=None, pause=None, segments=None):
        data = self.downloads.get(spec.url)
        if data is None:
            raise RuntimeError(f"download missing: {spec.url}")
        actual = hashlib.sha1(data).hexdigest()
        if spec.sha1 and actual != spec.sha1:
            raise RuntimeError("sha1 mismatch")
        spec.dest.parent.mkdir(parents=True, exist_ok=True)
        if progress is not None:
            progress(0)
        spec.dest.write_bytes(data)
        if progress is not None:
            progress(len(data))
        self.calls.append(spec.url)
        return len(data)

    def validate_initial(self, url: str) -> str:
        return url


def _write_zip(path: Path, entries: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)


def _make_mrpack(
    path: Path,
    *,
    dependencies: dict | None = None,
    name: str = "Test Pack",
    version_id: str = "1.2.3",
) -> ModpackIndex:
    sha1 = hashlib.sha1(MOD_BYTES).hexdigest()
    payload = {
        "formatVersion": 1,
        "name": name,
        "versionId": version_id,
        "dependencies": dependencies
        or {"minecraft": "1.20.1", "fabric-loader": "0.16.9"},
        "files": [
            {
                "path": "mods/a.jar",
                "hashes": {"sha1": sha1},
                "downloads": [MOD_URL],
                "fileSize": len(MOD_BYTES),
                "env": {"client": "required", "server": "required"},
            }
        ],
    }
    _write_zip(
        path,
        {
            "modrinth.index.json": json.dumps(payload).encode("utf-8"),
            "overrides/config/test.toml": b"enabled = true\n",
            "client-overrides/options.txt": b"fov:0\n",
        },
    )
    return read_mrpack(path)


def _fake_loader_installer(version_id: str = "fabric-loader-0.16.9-1.20.1"):
    def installer(
        *,
        root,
        source,
        game_version,
        loader,
        loader_version,
        java_path,
        progress,
        cancel,
        logger,
        deep,
        workers,
        pause=None,
    ):
        folder = root.versions_dir / version_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{version_id}.json").write_text(
            json.dumps(
                {
                    "id": version_id,
                    "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
                    "inheritsFrom": game_version,
                    "libraries": [],
                }
            ),
            encoding="utf-8",
        )
        return LoaderInstallResult(version_id=version_id)

    return installer


class DependencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.archive = Path(self.temp.name) / "pack.mrpack"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_fabric_dependency(self) -> None:
        index = _make_mrpack(self.archive)
        deps = resolve_modpack_dependencies(index)
        self.assertEqual(deps.minecraft, "1.20.1")
        self.assertEqual(deps.loader, "fabric")
        self.assertEqual(deps.loader_version, "0.16.9")
        self.assertTrue(deps.launchable)
        self.assertIn("Fabric", deps.loader_label)

    def test_forge_dependency(self) -> None:
        index = _make_mrpack(
            self.archive,
            dependencies={"minecraft": "1.20.1", "forge": "47.4.0"},
        )
        deps = resolve_modpack_dependencies(index)
        self.assertEqual(deps.loader, "forge")
        self.assertTrue(deps.launchable)

    def test_vanilla_pack(self) -> None:
        index = _make_mrpack(
            self.archive, dependencies={"minecraft": "1.20.1"}
        )
        deps = resolve_modpack_dependencies(index)
        self.assertEqual(deps.loader, "vanilla")
        self.assertTrue(deps.launchable)

    def test_neoforge_is_launchable(self) -> None:
        index = _make_mrpack(
            self.archive,
            dependencies={"minecraft": "1.20.1", "neoforge": "21.1.80"},
        )
        deps = resolve_modpack_dependencies(index)
        self.assertTrue(deps.launchable)
        self.assertEqual(deps.loader, "neoforge")
        self.assertEqual(deps.loader_label, "NeoForge 21.1.80")

    def test_quilt_is_launchable(self) -> None:
        index = _make_mrpack(
            self.archive,
            dependencies={"minecraft": "1.20.1", "quilt-loader": "0.26.0"},
        )
        deps = resolve_modpack_dependencies(index)
        self.assertTrue(deps.launchable)
        self.assertEqual(deps.loader, "quilt")
        self.assertIn("Quilt", deps.loader_label)

    def test_missing_minecraft_version(self) -> None:
        index = _make_mrpack(
            self.archive, dependencies={"fabric-loader": "0.16.9"}
        )
        with self.assertRaises(ContentError):
            resolve_modpack_dependencies(index)

    def test_multiple_loaders_rejected(self) -> None:
        index = _make_mrpack(
            self.archive,
            dependencies={
                "minecraft": "1.20.1",
                "fabric-loader": "0.16.9",
                "forge": "47.4.0",
            },
        )
        with self.assertRaises(ContentError):
            resolve_modpack_dependencies(index)


class InstancePlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = (Path(self.temp.name) / "game").resolve()
        self.root.mkdir()
        self.archive = Path(self.temp.name) / "pack.mrpack"
        self.index = _make_mrpack(self.archive)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_isolated_paths(self) -> None:
        plan = build_instance_plan(self.index, self.root, slug="test-pack")
        self.assertEqual(plan.instance_id, "test-pack-1.2.3")
        self.assertEqual(
            plan.version_dir, self.root / "versions" / "test-pack-1.2.3"
        )
        self.assertEqual(plan.game_dir, plan.version_dir)
        self.assertFalse((plan.version_dir / ".minecraft").exists())
        self.assertTrue(plan.launchable)

    def test_legacy_nested_minecraft_is_reused(self) -> None:
        version_dir = self.root / "versions" / "test-pack-1.2.3"
        legacy = version_dir / ".minecraft"
        legacy.mkdir(parents=True)
        (legacy / ".mc-launcher-modpack.json").write_text(
            json.dumps(
                {"name": self.index.name, "version_id": self.index.version_id}
            ),
            encoding="utf-8",
        )
        plan = build_instance_plan(self.index, self.root, slug="test-pack")
        self.assertEqual(plan.instance_id, "test-pack-1.2.3")
        self.assertEqual(plan.game_dir, legacy)

    def test_collision_gets_suffix(self) -> None:
        foreign = self.root / "versions" / "test-pack-1.2.3"
        foreign.mkdir(parents=True)
        (foreign / "user.txt").write_text("keep", encoding="utf-8")
        plan = build_instance_plan(self.index, self.root, slug="test-pack")
        self.assertEqual(plan.instance_id, "test-pack-1.2.3-2")
        self.assertEqual(plan.version_dir.name, "test-pack-1.2.3-2")

    def test_reuses_own_instance(self) -> None:
        plan = build_instance_plan(self.index, self.root, slug="test-pack")
        plan.game_dir.mkdir(parents=True)
        (plan.game_dir / ".mc-launcher-modpack.json").write_text(
            json.dumps({"name": self.index.name, "version_id": self.index.version_id}),
            encoding="utf-8",
        )
        again = build_instance_plan(self.index, self.root, slug="test-pack")
        self.assertEqual(again.instance_id, plan.instance_id)


class LaunchableInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = (Path(self.temp.name) / "game").resolve()
        self.root.mkdir()
        self.archive = Path(self.temp.name) / "pack.mrpack"
        self.index = _make_mrpack(self.archive)
        self.client = FakeClient({MOD_URL: MOD_BYTES})

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_launchable_instance_layout(self) -> None:
        plan = build_instance_plan(self.index, self.root, slug="test-pack")
        outcome = install_instance(
            plan,
            confirmed=True,
            source=object(),
            client=self.client,
            loader_installer=_fake_loader_installer(),
        )
        self.assertTrue(outcome.complete)
        self.assertTrue(outcome.launchable)
        self.assertEqual(outcome.version_id, "test-pack-1.2.3")
        self.assertEqual(plan.game_dir, plan.version_dir)
        self.assertFalse((plan.version_dir / ".minecraft").exists())
        self.assertTrue(
            (plan.game_dir / "mods" / "a.jar").is_file()
        )
        marker = json.loads(
            (plan.game_dir / ".mc-launcher-modpack.json").read_text(encoding="utf-8")
        )
        self.assertTrue(marker["launchable"])
        self.assertEqual(marker["instance_version_id"], "test-pack-1.2.3")
        version_json = json.loads(
            plan.version_json_path.read_text(encoding="utf-8")
        )
        self.assertEqual(version_json["id"], "test-pack-1.2.3")
        self.assertEqual(version_json["inheritsFrom"], "fabric-loader-0.16.9-1.20.1")
        self.assertEqual(version_json["mcLauncher"]["gameVersion"], "1.20.1")

        root = GameRoot(
            root=self.root,
            versions_dir=self.root / "versions",
            libraries_dir=self.root / "libraries",
            assets_dir=self.root / "assets",
        )
        summaries = list_versions(root)
        summary = next(
            item for item in summaries if item.version_id == "test-pack-1.2.3"
        )
        self.assertEqual(version_game_dir(summary), plan.game_dir)
        self.assertTrue(has_isolated_game_data(summary))
        self.assertIn("Fabric", detect_loader(summary))

    def test_repair_skips_downloads(self) -> None:
        plan = build_instance_plan(self.index, self.root, slug="test-pack")
        first = install_instance(
            plan,
            confirmed=True,
            source=object(),
            client=self.client,
            loader_installer=_fake_loader_installer(),
        )
        self.assertTrue(first.complete)
        calls = len(self.client.calls)
        again = build_instance_plan(self.index, self.root, slug="test-pack")
        second = install_instance(
            again,
            confirmed=True,
            source=object(),
            client=self.client,
            loader_installer=_fake_loader_installer(),
        )
        self.assertTrue(second.complete)
        self.assertGreaterEqual(second.skipped_files, 1)
        self.assertEqual(len(self.client.calls), calls)

    def test_legacy_nested_layout_repair(self) -> None:
        version_dir = self.root / "versions" / "test-pack-1.2.3"
        legacy = version_dir / ".minecraft"
        legacy.mkdir(parents=True)
        (legacy / ".mc-launcher-modpack.json").write_text(
            json.dumps(
                {"name": self.index.name, "version_id": self.index.version_id}
            ),
            encoding="utf-8",
        )
        plan = build_instance_plan(self.index, self.root, slug="test-pack")
        self.assertEqual(plan.game_dir, legacy)
        outcome = install_instance(
            plan,
            confirmed=True,
            source=object(),
            client=self.client,
            loader_installer=_fake_loader_installer(),
        )
        self.assertTrue(outcome.complete)
        self.assertTrue((legacy / "mods" / "a.jar").is_file())
        self.assertFalse((version_dir / "mods").exists())
        self.assertTrue(plan.version_json_path.is_file())

    def test_neoforge_registers_launchable_version(self) -> None:
        index = _make_mrpack(
            self.archive,
            dependencies={"minecraft": "1.20.1", "neoforge": "21.1.80"},
        )
        plan = build_instance_plan(index, self.root, slug="neo-pack")
        outcome = install_instance(
            plan,
            confirmed=True,
            client=self.client,
            loader_installer=_fake_loader_installer("neoforge-21.1.80"),
        )
        self.assertTrue(outcome.complete)
        self.assertTrue(outcome.launchable)
        self.assertTrue(plan.version_json_path.is_file())
        self.assertTrue((plan.game_dir / "mods" / "a.jar").is_file())
        version_json = json.loads(plan.version_json_path.read_text(encoding="utf-8"))
        self.assertEqual(version_json["inheritsFrom"], "neoforge-21.1.80")
        marker = json.loads(
            (plan.game_dir / ".mc-launcher-modpack.json").read_text(encoding="utf-8")
        )
        self.assertTrue(marker["launchable"])

    def test_archive_install(self) -> None:
        outcome = install_modpack_archive(
            self.archive,
            self.root,
            slug="archive-pack",
            confirmed=True,
            source=object(),
            client=self.client,
            loader_installer=_fake_loader_installer(),
        )
        self.assertTrue(outcome.launchable)
        self.assertTrue(
            (
                self.root
                / "versions"
                / "archive-pack-1.2.3"
                / "mods"
                / "a.jar"
            ).is_file()
        )

    def test_download_and_install_launchable(self) -> None:
        archive_bytes = self.archive.read_bytes()
        file = type(
            "File",
            (),
            {
                "filename": "pack.mrpack",
                "url": "https://cdn.modrinth.com/data/x/versions/y/pack.mrpack",
                "size": len(archive_bytes),
                "sha1": hashlib.sha1(archive_bytes).hexdigest(),
                "primary": True,
            },
        )()
        version = type(
            "Version",
            (),
            {
                "primary_file": file,
            },
        )()
        project = type("Project", (), {"slug": "download-pack", "title": "Download Pack"})()
        client = FakeClient(
            {
                file.url: archive_bytes,
                MOD_URL: MOD_BYTES,
            }
        )
        outcome = download_and_install_launchable_modpack(
            project,
            version,
            file,
            self.root,
            confirmed=True,
            source=object(),
            client=client,
            cache_root=Path(self.temp.name) / "cache",
            loader_installer=_fake_loader_installer(),
        )
        self.assertTrue(outcome.launchable)
        self.assertTrue(
            (
                self.root
                / "versions"
                / "download-pack-1.2.3"
                / "mods"
                / "a.jar"
            ).is_file()
        )


class _FakeCurseForgeClient(FakeClient):
    def __init__(self, post_responses: dict[str, bytes], downloads=None) -> None:
        super().__init__(downloads=downloads)
        self.post_responses = post_responses
        self.post_calls: list[tuple[str, dict]] = []

    def post_json(self, url: str, payload: dict, *, headers=None):
        self.post_calls.append((url, payload))
        if not headers or not headers.get("x-api-key"):
            return 403, b"{}"
        body = self.post_responses.get(url)
        if body is None:
            return 404, b"{}"
        return 200, body


class CurseForgeModpackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "game"
        self.fixture_manifest = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "content"
            / "curseforge_manifest.json"
        )

    def _make_cf_zip(
        self,
        name: str = "cf-pack.zip",
        *,
        manifest: dict | None = None,
        extra_entries: dict[str, bytes] | None = None,
    ) -> Path:
        path = self.base / name
        data = (
            manifest
            if manifest is not None
            else json.loads(self.fixture_manifest.read_text(encoding="utf-8"))
        )
        entries: dict[str, bytes] = {
            "manifest.json": json.dumps(data).encode("utf-8"),
            "overrides/config/cf.toml": b"cf = true\n",
        }
        if extra_entries:
            entries.update(extra_entries)
        _write_zip(path, entries)
        return path

    def test_parse_curseforge_manifest_loaders_and_custom_overrides(self) -> None:
        archive = self._make_cf_zip()
        index = read_modpack_archive(archive)
        self.assertEqual(index.format, MODPACK_FORMAT_CURSEFORGE)
        self.assertEqual(index.name, "Sample CurseForge Pack")
        self.assertEqual(index.version_id, "1.0.0")
        self.assertEqual(index.dependencies.get("minecraft"), "1.20.1")
        self.assertEqual(index.dependencies.get("forge"), "47.4.0")
        self.assertEqual(len(index.curseforge_files), 2)
        self.assertTrue(index.has_overrides)
        self.assertEqual(read_mrpack(archive).name, index.name)
        self.assertEqual(read_curseforge_manifest(archive).name, index.name)

        cases = (
            ("fabric-0.16.9", "fabric", "0.16.9", True),
            ("neoforge-21.1.77", "neoforge", "21.1.77", True),
            ("quilt-0.27.0", "quilt", "0.27.0", True),
            ("liteloader-1.12.2", "unknown", "liteloader-1.12.2", False),
        )
        for idx, (loader_id, expected_loader, expected_ver, launchable) in enumerate(cases):
            manifest = {
                "minecraft": {
                    "version": "1.20.1",
                    "modLoaders": [{"id": loader_id, "primary": True}],
                },
                "manifestType": "minecraftModpack",
                "manifestVersion": 1,
                "name": f"Pack-{idx}",
                "version": "1.0",
                "files": [],
                "overrides": "custom-overrides",
            }
            zip_path = self._make_cf_zip(
                f"cf-{idx}.zip",
                manifest=manifest,
                extra_entries={"custom-overrides/config/a.txt": b"hi"},
            )
            parsed = read_curseforge_manifest(zip_path)
            self.assertEqual(parsed.overrides_dir, "custom-overrides")
            self.assertTrue(parsed.has_overrides)
            deps = resolve_modpack_dependencies(parsed)
            self.assertEqual(deps.loader, expected_loader)
            self.assertEqual(deps.loader_version, expected_ver)
            self.assertEqual(deps.launchable, launchable)

    def test_curseforge_manifest_security_rejections(self) -> None:
        base_manifest = json.loads(self.fixture_manifest.read_text(encoding="utf-8"))

        bad_overrides = dict(base_manifest, overrides="../escape")
        with self.assertRaises(ContentError):
            read_curseforge_manifest(self._make_cf_zip("bad1.zip", manifest=bad_overrides))

        bad_type = dict(base_manifest, manifestType="otherType")
        with self.assertRaises(ContentError):
            read_curseforge_manifest(self._make_cf_zip("bad2.zip", manifest=bad_type))

        bad_ver = dict(base_manifest, manifestVersion=2)
        with self.assertRaises(ContentError):
            read_curseforge_manifest(self._make_cf_zip("bad3.zip", manifest=bad_ver))

        bad_files = dict(base_manifest, files=[{"projectID": -1, "fileID": 10}])
        with self.assertRaises(ContentError):
            read_curseforge_manifest(self._make_cf_zip("bad4.zip", manifest=bad_files))

        zip_slip = self._make_cf_zip(
            "bad5.zip",
            extra_entries={"overrides/../../evil.txt": b"pwn"},
        )
        with self.assertRaises(ContentError):
            read_curseforge_manifest(zip_slip)

    def test_install_curseforge_pack_without_api_key_writes_manual_list(self) -> None:
        archive = self._make_cf_zip()
        outcome = install_modpack_archive(
            archive,
            self.root,
            confirmed=True,
            source=object(),
            client=FakeClient(),
            loader_installer=_fake_loader_installer("1.20.1-forge-47.4.0"),
        )
        self.assertTrue(outcome.launchable)
        self.assertTrue(outcome.complete)
        instance_dir = self.root / "versions" / outcome.version_id
        self.assertTrue((instance_dir / "config" / "cf.toml").is_file())
        self.assertTrue((instance_dir / f"{outcome.version_id}.json").is_file())
        manual_file = instance_dir / CURSEFORGE_MANUAL_LIST_NAME
        self.assertTrue(manual_file.is_file())
        text = manual_file.read_text(encoding="utf-8")
        self.assertIn("238222", text)
        self.assertIn("5846880", text)
        self.assertIn("https://www.curseforge.com/projects/238222/files/5846880", text)
        self.assertEqual(len(outcome.manual_files), 2)
        marker = json.loads(
            (instance_dir / ".mc-launcher-modpack.json").read_text(encoding="utf-8")
        )
        self.assertEqual(marker["format"], MODPACK_FORMAT_CURSEFORGE)
        self.assertEqual(marker["manual_files"], 2)

    def test_install_curseforge_pack_with_api_key_resolves_and_filters_unsafe(
        self,
    ) -> None:
        jar_bytes = b"valid-jei-jar"
        jar_sha1 = hashlib.sha1(jar_bytes).hexdigest()
        rp_bytes = b"valid-resourcepack-zip"
        rp_sha1 = hashlib.sha1(rp_bytes).hexdigest()
        jar_url = "https://edge.forgecdn.net/files/5846/880/jei-1.20.1.jar"
        rp_url = "https://mediafilez.forgecdn.net/files/5550/001/textures.zip"

        manifest = {
            "minecraft": {
                "version": "1.20.1",
                "modLoaders": [{"id": "forge-47.4.0", "primary": True}],
            },
            "manifestType": "minecraftModpack",
            "manifestVersion": 1,
            "name": "CF Key Pack",
            "version": "2.0.0",
            "files": [
                {"projectID": 100, "fileID": 1001, "required": True},
                {"projectID": 200, "fileID": 2001, "required": True},
                {"projectID": 300, "fileID": 3001, "required": True},
                {"projectID": 400, "fileID": 4001, "required": True},
                {"projectID": 500, "fileID": 5001, "required": True},
                {"projectID": 600, "fileID": 6001, "required": True},
                {"projectID": 700, "fileID": 7001, "required": True},
            ],
            "overrides": "overrides",
        }
        archive = self._make_cf_zip("cf-key.zip", manifest=manifest)
        api_payload = {
            "data": [
                {
                    "id": 1001,
                    "modId": 100,
                    "fileName": "jei-1.20.1.jar",
                    "fileLength": len(jar_bytes),
                    "downloadUrl": jar_url,
                    "hashes": [{"value": jar_sha1, "algo": 1}],
                },
                {
                    "id": 2001,
                    "modId": 200,
                    "fileName": "textures.zip",
                    "fileLength": len(rp_bytes),
                    "downloadUrl": rp_url,
                    "hashes": [{"value": rp_sha1, "algo": 1}],
                },
                {
                    "id": 3001,
                    "modId": 300,
                    "fileName": "opted-out.jar",
                    "fileLength": 10,
                    "downloadUrl": None,
                    "hashes": [{"value": "a" * 40, "algo": 1}],
                },
                {
                    "id": 4001,
                    "modId": 400,
                    "fileName": "evil-host.jar",
                    "fileLength": 10,
                    "downloadUrl": "https://evil.example/evil-host.jar",
                    "hashes": [{"value": "b" * 40, "algo": 1}],
                },
                {
                    "id": 5001,
                    "modId": 500,
                    "fileName": "payload.exe",
                    "fileLength": 10,
                    "downloadUrl": "https://edge.forgecdn.net/files/5/1/payload.exe",
                    "hashes": [{"value": "c" * 40, "algo": 1}],
                },
                {
                    "id": 6001,
                    "modId": 999999,
                    "fileName": "wrong-mod.jar",
                    "fileLength": 10,
                    "downloadUrl": "https://edge.forgecdn.net/files/6/1/wrong-mod.jar",
                    "hashes": [{"value": "d" * 40, "algo": 1}],
                },
                {
                    "id": 7001,
                    "modId": 700,
                    "fileName": "no-hash.jar",
                    "fileLength": 10,
                    "downloadUrl": "https://edge.forgecdn.net/files/7/1/no-hash.jar",
                    "hashes": [],
                },
            ]
        }
        client = _FakeCurseForgeClient(
            post_responses={
                "https://api.curseforge.com/v1/mods/files": json.dumps(
                    api_payload
                ).encode("utf-8")
            },
            downloads={jar_url: jar_bytes, rp_url: rp_bytes},
        )
        cf_source = CurseForgeSource(api_key="test-fake-key", client=client)
        outcome = install_modpack_archive(
            archive,
            self.root,
            confirmed=True,
            source=object(),
            client=client,
            curseforge_source=cf_source,
            loader_installer=_fake_loader_installer("1.20.1-forge-47.4.0"),
        )
        self.assertTrue(outcome.launchable)
        self.assertEqual(outcome.downloaded_files, 2)
        instance_dir = self.root / "versions" / outcome.version_id
        self.assertEqual((instance_dir / "mods" / "jei-1.20.1.jar").read_bytes(), jar_bytes)
        self.assertEqual(
            (instance_dir / "resourcepacks" / "textures.zip").read_bytes(), rp_bytes
        )
        self.assertFalse((instance_dir / "mods" / "payload.exe").exists())
        self.assertEqual(len(outcome.manual_files), 5)
        manual_text = (instance_dir / CURSEFORGE_MANUAL_LIST_NAME).read_text(
            encoding="utf-8"
        )
        self.assertIn("opted-out.jar", manual_text)
        self.assertIn("evil-host.jar", manual_text)
        self.assertIn("payload.exe", manual_text)
        self.assertIn("projectID=600 fileID=6001", manual_text)
        self.assertIn("999999", manual_text)
        self.assertIn("no-hash.jar", manual_text)

        # Repairing a clean 1-mod pack removes any stale manual list
        clean_manifest = dict(
            manifest,
            files=[{"projectID": 100, "fileID": 1001, "required": True}],
        )
        clean_archive = self._make_cf_zip("cf-clean.zip", manifest=clean_manifest)
        outcome2 = install_modpack_archive(
            clean_archive,
            self.root,
            overwrite=True,
            confirmed=True,
            source=object(),
            client=client,
            curseforge_source=cf_source,
            loader_installer=_fake_loader_installer("1.20.1-forge-47.4.0"),
        )
        self.assertEqual(outcome2.manual_files, [])
        self.assertFalse((instance_dir / CURSEFORGE_MANUAL_LIST_NAME).exists())

    def test_format_instance_plan_and_cli_dry_run_for_curseforge_zip(self) -> None:
        import contextlib
        import io
        from mc_launcher import launcher as cli

        archive = self._make_cf_zip()
        index = read_modpack_archive(archive)
        plan = build_instance_plan(index, self.root)
        formatted = format_instance_plan(plan)
        self.assertIn("CurseForge manifest.json", formatted)
        self.assertIn("2 个", formatted)

        args = cli._build_parser().parse_args(
            [
                "--game-dir",
                str(self.root),
                "--modpack-archive",
                str(archive),
                "--dry-run",
            ]
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli._install_modpack_archive(args)
        self.assertEqual(code, 0)
        self.assertIn("CurseForge manifest.json", buf.getvalue())
        self.assertFalse(self.root.exists())


if __name__ == "__main__":
    unittest.main()
