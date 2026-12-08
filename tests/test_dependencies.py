"""Offline stub tests for dual-source recursive content dependency resolution."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from mc_launcher.core.content import (
    SOURCE_CURSEFORGE,
    SOURCE_MODRINTH,
    ContentError,
    ContentFile,
    ContentProject,
    ContentSource,
    ContentVersion,
    DependencyPolicy,
    build_content_plan,
    record_content_install,
    resolve_content_dependencies,
)
from mc_launcher.core.content.models import ContentDependency
from mc_launcher.core.settings import (
    auto_select_best_version_enabled,
    dep_max_depth,
    dep_optional_mode,
    dep_required_mode,
    load_dependency_policy,
    set_auto_select_best_version_enabled,
    set_dep_max_depth,
    set_dep_optional_mode,
    set_dep_required_mode,
)

_SHA1_A = "a" * 40
_SHA1_B = "b" * 40
_SHA1_C = "c" * 40
_SHA1_D = "d" * 40
_SHA1_E = "e" * 40


def _make_project(
    pid: str,
    title: str,
    *,
    source: str = SOURCE_MODRINTH,
    project_type: str = "mod",
) -> ContentProject:
    return ContentProject(
        id=pid,
        slug=pid.lower(),
        title=title,
        description="",
        author="tester",
        project_type=project_type,
        categories=(),
        downloads=1000,
        follows=10,
        date_modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
        page_url=f"https://example.com/{pid}",
        source=source,
    )


def _make_version(
    vid: str,
    pid: str,
    ver_num: str,
    filename: str,
    *,
    sha1: str = _SHA1_A,
    url: str = "",
    game_versions: tuple[str, ...] = ("1.20.1",),
    loaders: tuple[str, ...] = ("fabric",),
    version_type: str = "release",
    dependencies: tuple[ContentDependency, ...] = (),
    source: str = SOURCE_MODRINTH,
    day: int = 10,
) -> ContentVersion:
    file_url = url if url != "" else f"https://cdn.modrinth.com/data/{pid}/{filename}"
    return ContentVersion(
        id=vid,
        project_id=pid,
        version_number=ver_num,
        name=ver_num,
        game_versions=game_versions,
        loaders=loaders,
        version_type=version_type,
        date_published=datetime(2026, 1, day, tzinfo=timezone.utc),
        downloads=500,
        files=(
            ContentFile(
                filename=filename,
                url=file_url,
                size=1024,
                sha1=sha1,
                primary=True,
            ),
        ),
        dependencies=dependencies,
        source=source,
    )


class _StubSource(ContentSource):
    def __init__(
        self,
        source_id: str,
        projects: dict[str, ContentProject],
        versions_by_project: dict[str, list[ContentVersion]],
        versions_by_id: dict[str, ContentVersion] | None = None,
        failing_projects: set[str] | None = None,
    ) -> None:
        self.id = source_id
        self.name = "Modrinth" if source_id == SOURCE_MODRINTH else "CurseForge"
        self._projects = dict(projects)
        self._versions = dict(versions_by_project)
        self._versions_by_id = dict(versions_by_id or {})
        self._failing = set(failing_projects or set())
        self.calls: list[tuple[str, str]] = []

    def project(self, project_id: str) -> ContentProject:
        self.calls.append(("project", project_id))
        if project_id in self._failing or project_id not in self._projects:
            raise ContentError(f"项目不存在：{project_id}")
        return self._projects[project_id]

    def versions(
        self,
        project_id: str,
        *,
        game_version: str = "",
        loader: str = "",
    ) -> list[ContentVersion]:
        self.calls.append(("versions", project_id))
        if project_id in self._failing:
            raise ContentError(f"查询失败：{project_id}")
        pool = list(self._versions.get(project_id, []))
        if game_version:
            pool = [v for v in pool if game_version in v.game_versions]
        if loader:
            ld = loader.lower()
            pool = [v for v in pool if ld in {x.lower() for x in v.loaders}]
        return pool

    def version(self, version_id: str) -> ContentVersion | None:
        self.calls.append(("version", version_id))
        return self._versions_by_id.get(version_id)


class DependencyResolverTests(unittest.TestCase):
    def test_modrinth_required_optional_policy_combinations_and_pinned_version(self) -> None:
        root_p = _make_project("root", "Sodium")
        req_p = _make_project("fabric-api", "Fabric API")
        opt_p = _make_project("modmenu", "Mod Menu")

        pinned_req_v = _make_version(
            "v-fapi-pinned", "fabric-api", "0.92.0", "fabric-api-0.92.0.jar", sha1=_SHA1_B, day=5
        )
        newer_req_v = _make_version(
            "v-fapi-new", "fabric-api", "0.92.2", "fabric-api-0.92.2.jar", sha1=_SHA1_C, day=20
        )
        opt_v = _make_version(
            "v-mm-1", "modmenu", "7.2.2", "modmenu-7.2.2.jar", sha1=_SHA1_D, day=12
        )
        root_v = _make_version(
            "v-root",
            "root",
            "0.5.8",
            "sodium-0.5.8.jar",
            sha1=_SHA1_A,
            dependencies=(
                ContentDependency(
                    project_id="fabric-api",
                    dependency_type="required",
                    version_id="v-fapi-pinned",
                ),
                ContentDependency(
                    project_id="modmenu",
                    dependency_type="optional",
                ),
                ContentDependency(
                    project_id="bundled-lib",
                    dependency_type="embedded",
                ),
            ),
        )

        source = _StubSource(
            SOURCE_MODRINTH,
            {"root": root_p, "fabric-api": req_p, "modmenu": opt_p},
            {
                "fabric-api": [newer_req_v],  # pinned not in list -> fetched via source.version()
                "modmenu": [opt_v],
            },
            versions_by_id={"v-fapi-pinned": pinned_req_v},
        )

        with tempfile.TemporaryDirectory() as raw_tmp:
            game_dir = Path(raw_tmp)

            # 1. Default policy: required=auto, optional=skip
            res_default = resolve_content_dependencies(
                source,
                root_p,
                root_v,
                game_dir=game_dir,
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
                policy=DependencyPolicy(required_mode="auto", optional_mode="skip"),
            )
            self.assertEqual(len(res_default.dependencies), 1)
            self.assertEqual(res_default.dependencies[0].project_id, "fabric-api")
            self.assertEqual(res_default.dependencies[0].selected_version.id, "v-fapi-pinned")
            self.assertTrue(res_default.dependencies[0].selected)
            self.assertEqual(res_default.embedded_skipped, ["bundled-lib"])
            self.assertEqual(len(res_default.auto_install_plans()), 2)
            # Optional was never queried
            self.assertNotIn(("versions", "modmenu"), source.calls)

            # 2. required=skip, optional=auto
            res_opt = resolve_content_dependencies(
                source,
                root_p,
                root_v,
                game_dir=game_dir,
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
                policy=DependencyPolicy(required_mode="skip", optional_mode="auto"),
            )
            self.assertEqual([d.project_id for d in res_opt.dependencies], ["modmenu"])
            self.assertTrue(res_opt.dependencies[0].selected)

            # 3. required=auto, optional=ask
            res_ask = resolve_content_dependencies(
                source,
                root_p,
                root_v,
                game_dir=game_dir,
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
                policy=DependencyPolicy(required_mode="auto", optional_mode="ask"),
            )
            self.assertEqual(len(res_ask.dependencies), 2)
            self.assertTrue(res_ask.has_askable_optional)
            by_id = {d.project_id: d for d in res_ask.dependencies}
            self.assertTrue(by_id["fabric-api"].selected)
            self.assertFalse(by_id["modmenu"].selected)

    def test_curseforge_resolution_and_missing_url_or_sha1_degrades_gracefully(self) -> None:
        root_p = _make_project("100", "Create", source=SOURCE_CURSEFORGE)
        dep_ok = _make_project("200", "Flywheel", source=SOURCE_CURSEFORGE)
        dep_optout = _make_project("300", "OptOutLib", source=SOURCE_CURSEFORGE)
        dep_nosha = _make_project("400", "NoHashLib", source=SOURCE_CURSEFORGE)
        dep_nocompat = _make_project("500", "OldLib", source=SOURCE_CURSEFORGE)

        root_v = _make_version(
            "1001",
            "100",
            "0.5.1",
            "create-0.5.1.jar",
            sha1=_SHA1_A,
            url="https://edge.forgecdn.net/files/1/create-0.5.1.jar",
            loaders=("forge",),
            source=SOURCE_CURSEFORGE,
            dependencies=(
                ContentDependency(project_id="200", dependency_type="required"),
                ContentDependency(project_id="300", dependency_type="required"),
                ContentDependency(project_id="400", dependency_type="required"),
                ContentDependency(project_id="500", dependency_type="required"),
            ),
        )
        v_ok = _make_version(
            "2001",
            "200",
            "0.6.10",
            "flywheel-0.6.10.jar",
            sha1=_SHA1_B,
            url="https://edge.forgecdn.net/files/2/flywheel-0.6.10.jar",
            loaders=("forge",),
            source=SOURCE_CURSEFORGE,
        )
        # downloadUrl = "" (CurseForge third-party opt-out)
        v_optout = ContentVersion(
            id="3001",
            project_id="300",
            version_number="1.0",
            name="1.0",
            game_versions=("1.20.1",),
            loaders=("forge",),
            version_type="release",
            date_published=datetime(2026, 1, 10, tzinfo=timezone.utc),
            downloads=10,
            files=(ContentFile(filename="optout.jar", url="", size=100, sha1=_SHA1_C, primary=True),),
            source=SOURCE_CURSEFORGE,
        )
        v_nosha = _make_version(
            "4001",
            "400",
            "1.0",
            "nohash.jar",
            sha1="",
            url="https://edge.forgecdn.net/files/4/nohash.jar",
            loaders=("forge",),
            source=SOURCE_CURSEFORGE,
        )
        v_old = _make_version(
            "5001",
            "500",
            "1.0",
            "oldlib.jar",
            sha1=_SHA1_D,
            url="https://edge.forgecdn.net/files/5/oldlib.jar",
            game_versions=("1.18.2",),
            loaders=("forge",),
            source=SOURCE_CURSEFORGE,
        )

        source = _StubSource(
            SOURCE_CURSEFORGE,
            {"100": root_p, "200": dep_ok, "300": dep_optout, "400": dep_nosha, "500": dep_nocompat},
            {"200": [v_ok], "300": [v_optout], "400": [v_nosha], "500": [v_old]},
        )

        with tempfile.TemporaryDirectory() as raw_tmp:
            res = resolve_content_dependencies(
                source,
                root_p,
                root_v,
                game_dir=Path(raw_tmp),
                content_type="mod",
                game_version="1.20.1",
                loader="forge",
            )
            by_id = {d.project_id: d for d in res.dependencies}
            self.assertTrue(by_id["200"].installable)
            self.assertFalse(by_id["300"].installable)
            self.assertIn("下载地址", by_id["300"].error)
            self.assertFalse(by_id["400"].installable)
            self.assertIn("SHA-1", by_id["400"].error)
            self.assertFalse(by_id["500"].installable)
            self.assertIn("兼容版本", by_id["500"].error)
            # Root + Flywheel are still cleanly installable
            self.assertEqual(len(res.auto_install_plans()), 2)
            self.assertGreaterEqual(len(res.warnings), 3)

    def test_three_level_recursion_truncation_and_cycle_prevention(self) -> None:
        # Chain: root -> d1 (depth 1) -> d2 (depth 2) -> d3 (depth 3) -> d4 (depth 4, truncated)
        # Plus cycle: d2 -> d1 and d3 -> root
        projects = {
            pid: _make_project(pid, f"Mod {pid.upper()}")
            for pid in ("root", "d1", "d2", "d3", "d4")
        }
        root_v = _make_version(
            "vr",
            "root",
            "1.0",
            "root.jar",
            dependencies=(ContentDependency(project_id="d1", dependency_type="required"),),
        )
        v_d1 = _make_version(
            "v1",
            "d1",
            "1.0",
            "d1.jar",
            sha1=_SHA1_B,
            dependencies=(ContentDependency(project_id="d2", dependency_type="required"),),
        )
        v_d2 = _make_version(
            "v2",
            "d2",
            "1.0",
            "d2.jar",
            sha1=_SHA1_C,
            dependencies=(
                ContentDependency(project_id="d1", dependency_type="required"),  # cycle
                ContentDependency(project_id="d3", dependency_type="required"),
            ),
        )
        v_d3 = _make_version(
            "v3",
            "d3",
            "1.0",
            "d3.jar",
            sha1=_SHA1_D,
            dependencies=(
                ContentDependency(project_id="root", dependency_type="required"),  # cycle to root
                ContentDependency(project_id="d4", dependency_type="required"),  # depth 4
            ),
        )
        v_d4 = _make_version("v4", "d4", "1.0", "d4.jar", sha1=_SHA1_E)

        source = _StubSource(
            SOURCE_MODRINTH,
            projects,
            {"d1": [v_d1], "d2": [v_d2], "d3": [v_d3], "d4": [v_d4]},
        )

        with tempfile.TemporaryDirectory() as raw_tmp:
            res = resolve_content_dependencies(
                source,
                projects["root"],
                root_v,
                game_dir=Path(raw_tmp),
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
                policy=DependencyPolicy(max_depth=3),
            )
            self.assertEqual([d.project_id for d in res.dependencies], ["d1", "d2", "d3"])
            self.assertEqual([d.depth for d in res.dependencies], [1, 2, 3])
            self.assertTrue(res.truncated)
            self.assertTrue(any("层级超过上限" in w for w in res.warnings))

    def test_already_installed_skipped_and_incompatible_warned(self) -> None:
        root_p = _make_project("root", "Iris")
        installed_p = _make_project("sodium", "Sodium")
        conflict_p = _make_project("optifabric", "OptiFabric")

        installed_v = _make_version("v-sod", "sodium", "0.5.8", "sodium-0.5.8.jar", sha1=_SHA1_B)
        conflict_v = _make_version("v-opt", "optifabric", "1.13", "optifabric-1.13.jar", sha1=_SHA1_C)
        root_v = _make_version(
            "v-iris",
            "root",
            "1.7.0",
            "iris-1.7.0.jar",
            sha1=_SHA1_A,
            dependencies=(
                ContentDependency(project_id="sodium", dependency_type="required"),
                ContentDependency(project_id="optifabric", dependency_type="incompatible"),
            ),
        )
        source = _StubSource(
            SOURCE_MODRINTH,
            {"root": root_p, "sodium": installed_p, "optifabric": conflict_p},
            {"sodium": [installed_v], "optifabric": [conflict_v]},
        )

        with tempfile.TemporaryDirectory() as raw_tmp:
            game_dir = Path(raw_tmp)
            mods_dir = game_dir / "mods"
            mods_dir.mkdir(parents=True, exist_ok=True)

            # Record sodium & optifabric as installed and create actual files
            sod_plan = build_content_plan(installed_p, installed_v, installed_v.primary_file, game_dir, "mod")
            sod_plan.dest.write_bytes(b"jar-bytes")
            record_content_install(sod_plan)

            opt_plan = build_content_plan(conflict_p, conflict_v, conflict_v.primary_file, game_dir, "mod")
            opt_plan.dest.write_bytes(b"jar-bytes")
            record_content_install(opt_plan)

            res = resolve_content_dependencies(
                source,
                root_p,
                root_v,
                game_dir=game_dir,
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
            )
            self.assertEqual(len(res.dependencies), 1)
            self.assertTrue(res.dependencies[0].already_installed)
            self.assertFalse(res.dependencies[0].selected)
            self.assertEqual(len(res.auto_install_plans()), 1)  # root only
            self.assertEqual(len(res.incompatible), 1)
            self.assertTrue(res.incompatible[0].installed_locally)
            self.assertTrue(any("本地已安装" in w for w in res.warnings))

            # If sodium jar was manually deleted, resolver should download it again
            sod_plan.dest.unlink()
            res2 = resolve_content_dependencies(
                source,
                root_p,
                root_v,
                game_dir=game_dir,
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
            )
            self.assertFalse(res2.dependencies[0].already_installed)
            self.assertTrue(res2.dependencies[0].selected)
            self.assertEqual(len(res2.auto_install_plans()), 2)

    def test_optional_upgraded_to_required_and_node_cap(self) -> None:
        # Root -> optional shared, Root -> required mid -> required shared
        projects = {
            "root": _make_project("root", "Root"),
            "shared": _make_project("shared", "SharedLib"),
            "mid": _make_project("mid", "MidMod"),
        }
        root_v = _make_version(
            "vr",
            "root",
            "1.0",
            "root.jar",
            dependencies=(
                ContentDependency(project_id="shared", dependency_type="optional"),
                ContentDependency(project_id="mid", dependency_type="required"),
            ),
        )
        v_mid = _make_version(
            "vm",
            "mid",
            "1.0",
            "mid.jar",
            sha1=_SHA1_B,
            dependencies=(ContentDependency(project_id="shared", dependency_type="required"),),
        )
        v_shared = _make_version("vs", "shared", "1.0", "shared.jar", sha1=_SHA1_C)
        source = _StubSource(
            SOURCE_MODRINTH,
            projects,
            {"mid": [v_mid], "shared": [v_shared]},
        )
        with tempfile.TemporaryDirectory() as raw_tmp:
            res = resolve_content_dependencies(
                source,
                projects["root"],
                root_v,
                game_dir=Path(raw_tmp),
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
                policy=DependencyPolicy(required_mode="auto", optional_mode="ask"),
            )
            by_id = {d.project_id: d for d in res.dependencies}
            self.assertEqual(by_id["shared"].dependency_type, "required")
            self.assertTrue(by_id["shared"].selected)

            # Max nodes cap = 1 truncates the second dependency cleanly
            res_cap = resolve_content_dependencies(
                source,
                projects["root"],
                root_v,
                game_dir=Path(raw_tmp),
                content_type="mod",
                game_version="1.20.1",
                loader="fabric",
                policy=DependencyPolicy(required_mode="auto", optional_mode="ask", max_nodes=1),
            )
            self.assertEqual(len(res_cap.dependencies), 1)
            self.assertTrue(res_cap.truncated)
            self.assertTrue(any("单次上限" in w for w in res_cap.warnings))

    def test_dependency_settings_persistence_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as raw_tmp:
            tmp_dir = Path(raw_tmp)
            with mock.patch("mc_launcher.core.settings.app_data_dir", return_value=tmp_dir):
                self.assertEqual(dep_required_mode(), "auto")
                self.assertEqual(dep_optional_mode(), "skip")
                self.assertTrue(auto_select_best_version_enabled())
                self.assertEqual(dep_max_depth(), 3)

                set_dep_required_mode("skip")
                set_dep_optional_mode("ask")
                set_auto_select_best_version_enabled(False)
                set_dep_max_depth(5)

                self.assertEqual(dep_required_mode(), "skip")
                self.assertEqual(dep_optional_mode(), "ask")
                self.assertFalse(auto_select_best_version_enabled())
                self.assertEqual(dep_max_depth(), 5)

                policy = load_dependency_policy()
                self.assertEqual(
                    policy,
                    DependencyPolicy(required_mode="skip", optional_mode="ask", max_depth=5),
                )

                # Invalid/out-of-range values clamp/normalize safely
                set_dep_required_mode("bogus")
                set_dep_optional_mode("bogus")
                set_dep_max_depth(99)
                self.assertEqual(dep_required_mode(), "auto")
                self.assertEqual(dep_optional_mode(), "skip")
                self.assertEqual(dep_max_depth(), 5)


if __name__ == "__main__":
    unittest.main()
