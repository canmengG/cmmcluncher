"""Tests for the download task queue and JSON persistence (0.6.0+)."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from mc_launcher.core.content import (
    ContentError,
    ContentFile,
    ContentProject,
    ContentVersion,
    ModpackIndex,
    build_content_plan,
)
from mc_launcher.core.modpack import ModpackDependencies, ModpackInstancePlan
from mc_launcher.core.net import CancelledError, DownloadError
from mc_launcher.core.taskqueue import (
    MAX_QUEUE_STATE_BYTES,
    QUEUE_STATE_SCHEMA,
    TaskQueue,
    content_task_spec,
    install_task_spec,
    modpack_archive_task_spec,
    modpack_online_task_spec,
    parse_modpack_archive_spec,
    parse_modpack_online_spec,
    rebuild_content_plan,
    validate_install_spec,
)


def _wait_until(predicate, timeout: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def _wait_finished(queue: TaskQueue, count: int, timeout: float = 6.0) -> bool:
    return _wait_until(
        lambda: sum(
            1 for item in queue.snapshots() if item.state in
            ("succeeded", "failed", "cancelled")
        )
        >= count,
        timeout,
    )


class TaskQueueTests(unittest.TestCase):
    def make_queue(self, max_concurrent: int = 1) -> TaskQueue:
        queue = TaskQueue(max_concurrent=max_concurrent)
        self.addCleanup(queue.stop, 3.0)
        return queue

    def test_runs_tasks_in_order_with_one_worker(self) -> None:
        queue = self.make_queue(1)
        events: list[str] = []
        lock = threading.Lock()

        def runner(name: str):
            def run(_context):
                with lock:
                    events.append(f"start-{name}")
                time.sleep(0.02)
                with lock:
                    events.append(f"end-{name}")
                return f"done-{name}"

            return run

        for name in ("a", "b", "c"):
            queue.add("test", name, "", runner(name))
        self.assertTrue(_wait_finished(queue, 3))
        self.assertEqual(
            events,
            ["start-a", "end-a", "start-b", "end-b", "start-c", "end-c"],
        )
        states = [item.state for item in queue.snapshots()]
        self.assertEqual(states, ["succeeded", "succeeded", "succeeded"])

    def test_concurrency_cap(self) -> None:
        queue = self.make_queue(2)
        first_gate = threading.Event()
        second_gate = threading.Event()
        started: list[str] = []
        lock = threading.Lock()

        def blocking(name: str, gate: threading.Event):
            def run(_context):
                with lock:
                    started.append(name)
                gate.wait(4.0)
                return ""

            return run

        queue.add("test", "one", "", blocking("one", first_gate))
        queue.add("test", "two", "", blocking("two", second_gate))
        queue.add("test", "three", "", blocking("three", threading.Event()))
        self.assertTrue(_wait_until(lambda: len(started) == 2))
        self.assertEqual(sorted(started), ["one", "two"])
        self.assertEqual(queue.snapshots()[2].state, "queued")
        first_gate.set()
        second_gate.set()
        self.assertTrue(_wait_finished(queue, 3))

    def test_pause_and_resume_running_task(self) -> None:
        queue = self.make_queue(1)
        observed: list[str] = []
        started = threading.Event()

        def runner(context):
            observed.append("start")
            started.set()
            while not context.pause.paused:
                time.sleep(0.005)
            context.pause.wait(cancel=context.cancel)
            observed.append("resumed")
            return "ok"

        task = queue.add("test", "pause", "", runner)
        self.assertTrue(started.wait(4.0))
        self.assertTrue(_wait_until(lambda: queue.get(task.id).state == "running"))
        self.assertTrue(queue.pause(task.id))
        time.sleep(0.05)
        self.assertEqual(queue.get(task.id).state, "paused")
        self.assertNotIn("resumed", observed)
        self.assertTrue(queue.resume(task.id))
        self.assertTrue(_wait_finished(queue, 1))
        self.assertEqual(queue.get(task.id).state, "succeeded")
        self.assertIn("resumed", observed)

    def test_cancel_running_task(self) -> None:
        queue = self.make_queue(1)

        def runner(context):
            while not context.cancel.is_set():
                time.sleep(0.01)
            raise CancelledError("cancelled by test")

        task = queue.add("test", "cancel", "", runner)
        self.assertTrue(_wait_until(lambda: queue.get(task.id).state == "running"))
        self.assertTrue(queue.cancel(task.id))
        self.assertTrue(_wait_finished(queue, 1))
        self.assertEqual(queue.get(task.id).state, "cancelled")

    def test_cancel_queued_task(self) -> None:
        queue = self.make_queue(1)
        gate = threading.Event()
        queue.add("test", "blocker", "", lambda _context: gate.wait(4.0))
        queued = queue.add("test", "queued", "", lambda _context: "")
        self.assertTrue(queue.cancel(queued.id))
        self.assertEqual(queue.get(queued.id).state, "cancelled")
        gate.set()
        self.assertTrue(_wait_finished(queue, 2))

    def test_failure_is_isolated(self) -> None:
        queue = self.make_queue(1)

        def boom(_context):
            raise RuntimeError("boom")

        first = queue.add("test", "boom", "", boom)
        second = queue.add("test", "ok", "", lambda _context: "fine")
        self.assertTrue(_wait_finished(queue, 2))
        self.assertEqual(queue.get(first.id).state, "failed")
        self.assertIn("boom", queue.get(first.id).error)
        self.assertEqual(queue.get(second.id).state, "succeeded")

    def test_progress_snapshot(self) -> None:
        queue = self.make_queue(1)
        started = threading.Event()
        release = threading.Event()

        def runner(context):
            context.update(
                done_bytes=50,
                total_bytes=200,
                files_done=1,
                files_total=4,
                message="half",
            )
            started.set()
            release.wait(4.0)
            return "done"

        task = queue.add("test", "progress", "detail", runner)
        self.assertTrue(started.wait(4.0))
        snapshot = queue.get(task.id)
        self.assertEqual(snapshot.done_bytes, 50)
        self.assertEqual(snapshot.total_bytes, 200)
        self.assertEqual(snapshot.files_done, 1)
        self.assertEqual(snapshot.files_total, 4)
        self.assertAlmostEqual(snapshot.progress, 0.25)
        release.set()
        self.assertTrue(_wait_finished(queue, 1))
        self.assertEqual(queue.get(task.id).message, "done")

    def test_progress_fallback_uses_files(self) -> None:
        queue = self.make_queue(1)
        started = threading.Event()
        release = threading.Event()

        def runner(context):
            context.update(files_done=2, files_total=8, message="files")
            started.set()
            release.wait(4.0)
            return ""

        task = queue.add("test", "files", "", runner)
        self.assertTrue(started.wait(4.0))
        self.assertAlmostEqual(queue.get(task.id).progress, 0.25)
        release.set()
        self.assertTrue(_wait_finished(queue, 1))

    def test_remove_and_clear_finished(self) -> None:
        queue = self.make_queue(1)
        task = queue.add("test", "one", "", lambda _context: "ok")
        self.assertTrue(_wait_finished(queue, 1))
        self.assertTrue(queue.remove(task.id))
        self.assertIsNone(queue.get(task.id))
        queue.add("test", "two", "", lambda _context: "ok")
        self.assertTrue(_wait_finished(queue, 1))
        self.assertEqual(queue.clear_finished(), 1)
        self.assertEqual(queue.snapshots(), [])

    def test_max_concurrent_is_clamped(self) -> None:
        queue = self.make_queue(0)
        self.assertEqual(queue.max_concurrent, 1)
        self.assertEqual(queue.set_max_concurrent(99), 8)

    def test_stop_cancels_running(self) -> None:
        queue = TaskQueue(max_concurrent=1)
        stopped = threading.Event()

        def runner(context):
            while not context.cancel.is_set():
                time.sleep(0.01)
            stopped.set()
            raise CancelledError("stop")

        queue.add("test", "stop", "", runner)
        self.assertTrue(_wait_until(lambda: queue.snapshots()[0].state == "running"))
        queue.stop(timeout=3.0)
        self.assertTrue(stopped.wait(3.0))


class TaskQueuePersistenceTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.state_path = self.root / "queue.json"

    def test_persists_unfinished_and_restores_paused_then_resumes(self) -> None:
        started = threading.Event()
        executed: list[str] = []

        def live_blocker(context):
            started.set()
            while not context.cancel.is_set():
                time.sleep(0.01)
            raise CancelledError("shutdown")

        q1 = TaskQueue(max_concurrent=1, state_path=self.state_path)
        q1.add("demo", "first", "d1", live_blocker, spec={"name": "first"})
        q1.add(
            "demo",
            "second",
            "d2",
            lambda _ctx: "second",
            spec={"name": "second"},
        )
        self.assertTrue(started.wait(4.0))
        q1.stop(timeout=3.0, preserve_pending=True)

        self.assertTrue(self.state_path.is_file())
        self.assertEqual(list(self.root.glob("queue.json*.tmp")), [])
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["schema"], QUEUE_STATE_SCHEMA)
        self.assertEqual([item["title"] for item in saved["tasks"]], ["first", "second"])
        self.assertEqual([item["state"] for item in saved["tasks"]], ["paused", "paused"])

        def factory(kind: str, spec: dict):
            self.assertEqual(kind, "demo")
            name = spec["name"]

            def run(_ctx):
                executed.append(name)
                return f"done-{name}"

            return run

        q2 = TaskQueue(
            max_concurrent=1,
            state_path=self.state_path,
            runner_factory=factory,
        )
        self.addCleanup(q2.stop, 3.0)
        self.assertEqual(q2.restored_count, 2)
        self.assertEqual(q2.load_warnings, [])
        snaps = q2.snapshots()
        self.assertEqual([item.state for item in snaps], ["paused", "paused"])
        time.sleep(0.05)
        self.assertEqual(executed, [])

        self.assertEqual(q2.resume_all(), 2)
        self.assertTrue(_wait_finished(q2, 2))
        self.assertEqual(executed, ["first", "second"])
        after = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(after["tasks"], [])

    def test_crash_recovery_restores_running_and_queued_only(self) -> None:
        payload = {
            "schema": QUEUE_STATE_SCHEMA,
            "tasks": [
                {
                    "kind": "demo",
                    "title": "was-running",
                    "detail": "",
                    "state": "running",
                    "spec": {"name": "r"},
                },
                {
                    "kind": "demo",
                    "title": "was-queued",
                    "detail": "",
                    "state": "queued",
                    "spec": {"name": "q"},
                },
                {
                    "kind": "demo",
                    "title": "was-done",
                    "detail": "",
                    "state": "succeeded",
                    "spec": {"name": "s"},
                },
                {
                    "kind": "demo",
                    "title": "was-cancelling",
                    "detail": "",
                    "state": "cancelling",
                    "spec": {"name": "c"},
                },
            ],
        }
        self.state_path.write_text(json.dumps(payload), encoding="utf-8")

        q = TaskQueue(
            max_concurrent=1,
            state_path=self.state_path,
            runner_factory=lambda _k, spec: (lambda _ctx: spec["name"]),
        )
        self.addCleanup(q.stop, 3.0)
        self.assertEqual(q.restored_count, 2)
        self.assertEqual(
            [(item.title, item.state) for item in q.snapshots()],
            [("was-running", "paused"), ("was-queued", "paused")],
        )

    def test_completed_cancelled_and_removed_tasks_leave_empty_state(self) -> None:
        q = TaskQueue(max_concurrent=1, state_path=self.state_path)
        self.addCleanup(q.stop, 3.0)

        t1 = q.add("demo", "ok", "", lambda _ctx: "ok", spec={"n": 1})
        self.assertTrue(_wait_finished(q, 1))
        self.assertEqual(
            json.loads(self.state_path.read_text(encoding="utf-8"))["tasks"], []
        )

        t2 = q.add(
            "demo",
            "paused-cancel",
            "",
            lambda _ctx: "ok",
            spec={"n": 2},
            initial_state="paused",
        )
        self.assertEqual(
            len(json.loads(self.state_path.read_text(encoding="utf-8"))["tasks"]), 1
        )
        self.assertTrue(q.cancel(t2.id))
        self.assertEqual(
            json.loads(self.state_path.read_text(encoding="utf-8"))["tasks"], []
        )

        t3 = q.add(
            "demo",
            "paused-remove",
            "",
            lambda _ctx: "ok",
            spec={"n": 3},
            initial_state="paused",
        )
        self.assertTrue(q.remove(t3.id))
        self.assertEqual(
            json.loads(self.state_path.read_text(encoding="utf-8"))["tasks"], []
        )
        self.assertEqual(q.get(t1.id).state, "succeeded")

    def test_corrupt_oversized_and_partial_invalid_state_fall_back(self) -> None:
        # 1. Corrupt JSON
        self.state_path.write_text("{not valid json", encoding="utf-8")
        q_bad = TaskQueue(
            state_path=self.state_path,
            runner_factory=lambda _k, _s: (lambda _ctx: ""),
        )
        self.addCleanup(q_bad.stop, 3.0)
        self.assertEqual(q_bad.snapshots(), [])
        self.assertTrue(q_bad.load_warnings)

        # 2. Unsupported schema
        self.state_path.write_text(
            json.dumps({"schema": 999, "tasks": []}), encoding="utf-8"
        )
        q_schema = TaskQueue(
            state_path=self.state_path,
            runner_factory=lambda _k, _s: (lambda _ctx: ""),
        )
        self.addCleanup(q_schema.stop, 3.0)
        self.assertEqual(q_schema.snapshots(), [])
        self.assertTrue(q_schema.load_warnings)

        # 3. Oversized file
        self.state_path.write_bytes(b" " * (MAX_QUEUE_STATE_BYTES + 16))
        q_big = TaskQueue(
            state_path=self.state_path,
            runner_factory=lambda _k, _s: (lambda _ctx: ""),
        )
        self.addCleanup(q_big.stop, 3.0)
        self.assertEqual(q_big.snapshots(), [])
        self.assertTrue(q_big.load_warnings)

        # 4. Mixed valid and invalid entries: valid task survives
        mixed = {
            "schema": QUEUE_STATE_SCHEMA,
            "tasks": [
                {
                    "kind": "good",
                    "title": "valid-task",
                    "detail": "",
                    "state": "paused",
                    "spec": {"ok": True},
                },
                {
                    "kind": "bad",
                    "title": "bad-task",
                    "detail": "",
                    "state": "paused",
                    "spec": {"ok": False},
                },
            ],
        }
        self.state_path.write_text(json.dumps(mixed), encoding="utf-8")

        def strict_factory(kind: str, _spec: dict):
            if kind != "good":
                raise ValueError("rejected")
            return lambda _ctx: "ok"

        q_mixed = TaskQueue(
            state_path=self.state_path,
            runner_factory=strict_factory,
        )
        self.addCleanup(q_mixed.stop, 3.0)
        self.assertEqual(q_mixed.restored_count, 1)
        self.assertEqual([item.title for item in q_mixed.snapshots()], ["valid-task"])
        self.assertEqual(len(q_mixed.load_warnings), 1)

    def test_install_spec_roundtrip_and_security_validation(self) -> None:
        spec = install_task_spec(
            game_root=self.root / "mc",
            source_id="bmclapi",
            version_id="1.20.1",
            loader="fabric",
            loader_version="0.16.9",
            loader_channel="stable",
            java_path=self.root / "java.exe",
            deep=True,
            workers=99,
            segments=99,
        )
        parsed = validate_install_spec(json.loads(json.dumps(spec)))
        self.assertEqual(parsed["version_id"], "1.20.1")
        self.assertEqual(parsed["loader"], "fabric")
        self.assertEqual(parsed["workers"], 12)
        self.assertEqual(parsed["segments"], 8)

        bad_version = dict(spec, version_id="../evil")
        with self.assertRaises(ValueError):
            validate_install_spec(bad_version)

        bad_source = dict(spec, source_id="untrusted")
        with self.assertRaises(ValueError):
            validate_install_spec(bad_source)

        bad_loader = dict(spec, loader="evil-loader")
        with self.assertRaises(ValueError):
            validate_install_spec(bad_loader)

    def test_content_spec_roundtrip_and_security_revalidation(self) -> None:
        game_dir = self.root / "game"
        game_dir.mkdir()
        sha1 = "a" * 40
        project = ContentProject(
            id="proj1",
            slug="jei",
            title="JEI",
            description="desc",
            author="mezz",
            project_type="mod",
            categories=("utility",),
            downloads=100,
            follows=10,
            date_modified=None,
            source="modrinth",
        )
        file = ContentFile(
            filename="jei-1.20.1.jar",
            url="https://cdn.modrinth.com/data/proj1/versions/v1/jei-1.20.1.jar",
            size=1024,
            sha1=sha1,
            primary=True,
        )
        version = ContentVersion(
            id="v1",
            project_id="proj1",
            version_number="15.0.0",
            name="JEI 15",
            game_versions=("1.20.1",),
            loaders=("fabric",),
            version_type="release",
            date_published=None,
            downloads=50,
            files=(file,),
            source="modrinth",
        )
        plan = build_content_plan(project, version, file, game_dir, "mod")
        spec = content_task_spec(plan, segments=4)
        encoded = json.dumps(spec)
        for forbidden in ("api_key", "access_token", "refresh_token"):
            self.assertNotIn(forbidden, encoded)

        rebuilt, segments = rebuild_content_plan(json.loads(encoded))
        self.assertEqual(rebuilt.dest, plan.dest)
        self.assertEqual(rebuilt.sha1, sha1)
        self.assertEqual(segments, 4)

        # Datapack roundtrip preserves world_dir validation
        world = game_dir / "saves" / "MyWorld"
        world.mkdir(parents=True)
        (world / "level.dat").write_bytes(b"level")
        dp_file = ContentFile(
            filename="terralith.zip",
            url="https://cdn.modrinth.com/data/proj1/versions/v1/terralith.zip",
            size=512,
            sha1=sha1,
            primary=True,
        )
        dp_plan = build_content_plan(
            project, version, dp_file, game_dir, "datapack", world_dir=world
        )
        dp_spec = content_task_spec(dp_plan, segments=2)
        dp_rebuilt, dp_segments = rebuild_content_plan(json.loads(json.dumps(dp_spec)))
        self.assertEqual(dp_rebuilt.dest, world / "datapacks" / "terralith.zip")
        self.assertEqual(dp_segments, 2)

        # Tampered non-HTTPS URL is rejected on restore
        tampered_url = json.loads(encoded)
        tampered_url["file"]["url"] = "http://cdn.modrinth.com/jei-1.20.1.jar"
        with self.assertRaises((ContentError, DownloadError)):
            rebuild_content_plan(tampered_url)

        # Tampered target directory outside game root is rejected
        tampered_dir = json.loads(encoded)
        tampered_dir["target_dir"] = str(self.root / "outside")
        with self.assertRaises(ContentError):
            rebuild_content_plan(tampered_dir)

        # Missing SHA-1 is rejected
        tampered_hash = json.loads(encoded)
        tampered_hash["file"]["sha1"] = ""
        with self.assertRaises(ContentError):
            rebuild_content_plan(tampered_hash)

    def test_modpack_online_and_archive_specs_roundtrip_and_validation(self) -> None:
        game_root = self.root / "game"
        sha1 = "b" * 40
        project = ContentProject(
            id="mp1",
            slug="fabulously-optimized",
            title="Fabulously Optimized",
            description="",
            author="robotkoer",
            project_type="modpack",
            categories=("optimization",),
            downloads=100,
            follows=10,
            date_modified=None,
            source="modrinth",
        )
        file = ContentFile(
            filename="fo.mrpack",
            url="https://cdn.modrinth.com/data/mp1/versions/v1/fo.mrpack",
            size=2048,
            sha1=sha1,
            primary=True,
        )
        version = ContentVersion(
            id="v1",
            project_id="mp1",
            version_number="5.2.8",
            name="5.2.8",
            game_versions=("1.20.1",),
            loaders=("fabric",),
            version_type="release",
            date_published=None,
            downloads=10,
            files=(file,),
            source="modrinth",
        )
        online_spec = modpack_online_task_spec(
            project,
            version,
            file,
            game_root,
            source_id="bmclapi",
            workers=4,
            segments=3,
        )
        parsed_online = parse_modpack_online_spec(json.loads(json.dumps(online_spec)))
        self.assertEqual(parsed_online["project"].slug, "fabulously-optimized")
        self.assertEqual(parsed_online["segments"], 3)

        bad_online = json.loads(json.dumps(online_spec))
        bad_online["file"]["url"] = "http://cdn.modrinth.com/fo.mrpack"
        with self.assertRaises((ContentError, DownloadError)):
            parse_modpack_online_spec(bad_online)

        archive_path = self.root / "pack.mrpack"
        index = ModpackIndex(
            archive=archive_path,
            format_version=1,
            name="Pack",
            version_id="1.0",
            dependencies={"minecraft": "1.20.1"},
            files=[],
        )
        instance_plan = ModpackInstancePlan(
            index=index,
            game_root=game_root,
            instance_id="pack-1.0",
            version_dir=game_root / "versions" / "pack-1.0",
            game_dir=game_root / "versions" / "pack-1.0",
            dependencies=ModpackDependencies(minecraft="1.20.1"),
            overwrite=True,
            launch=True,
        )
        archive_spec = modpack_archive_task_spec(
            instance_plan,
            source_id="mojang",
            workers=2,
            segments=4,
        )
        parsed_archive = parse_modpack_archive_spec(
            json.loads(json.dumps(archive_spec))
        )
        self.assertEqual(parsed_archive["archive_path"], archive_path)
        self.assertEqual(parsed_archive["instance_id"], "pack-1.0")
        self.assertTrue(parsed_archive["overwrite"])

        bad_archive = json.loads(json.dumps(archive_spec))
        bad_archive["instance_id"] = "../escape"
        with self.assertRaises(ContentError):
            parse_modpack_archive_spec(bad_archive)


if __name__ == "__main__":
    unittest.main()
