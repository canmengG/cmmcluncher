"""Unit tests for SpeedTracker, speed/ETA formatters, and TaskQueue metrics."""

from __future__ import annotations

import threading
import time
import unittest

from mc_launcher.core.install import Progress
from mc_launcher.core.java_runtime import RuntimeProgress
from mc_launcher.core.net import SpeedTracker, format_eta, format_speed
from mc_launcher.core.taskqueue import TaskQueue, TaskResult


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> float:
        self.now += seconds
        return self.now


class SpeedTrackerTests(unittest.TestCase):
    def test_format_speed_and_eta_ranges(self) -> None:
        self.assertEqual(format_speed(None), "—")
        self.assertEqual(format_speed(0.0), "—")
        self.assertEqual(format_speed(-5.0), "—")
        self.assertEqual(format_speed(float("nan")), "—")
        self.assertEqual(format_speed(1024.0 * 1024.0 * 2.5), "2.5 MB/s")
        self.assertEqual(format_speed(512.0), "512 B/s")

        self.assertEqual(format_eta(None), "—")
        self.assertEqual(format_eta(-1.0), "—")
        self.assertEqual(format_eta(float("inf")), "—")
        self.assertEqual(format_eta(0.4), "<1秒")
        self.assertEqual(format_eta(12.2), "13秒")
        self.assertEqual(format_eta(65.0), "1分05秒")
        self.assertEqual(format_eta(3665.0), "1小时01分")
        self.assertEqual(format_eta(120 * 3600.0), ">99小时")

    def test_sliding_window_speed_and_eta(self) -> None:
        clock = _FakeClock(10.0)
        tracker = SpeedTracker(window_seconds=4.0, min_span=0.25, stall_timeout=3.0, clock=clock)

        m0 = tracker.update(0, 10_000)
        self.assertEqual(m0.bytes_per_sec, 0.0)
        self.assertIsNone(m0.eta_seconds)

        clock.advance(1.0)
        m1 = tracker.update(2_000, 10_000)
        self.assertAlmostEqual(m1.bytes_per_sec, 2000.0, places=3)
        self.assertAlmostEqual(m1.eta_seconds or 0.0, 4.0, places=3)

        # Advance 5s so initial (10.0, 0) slides out once newer samples exist
        clock.advance(2.0)
        tracker.update(4_000, 10_000)
        clock.advance(3.0)
        m3 = tracker.update(10_000, 10_000)
        self.assertGreater(m3.bytes_per_sec, 1000.0)
        self.assertIsNone(m3.eta_seconds)  # completed: done == total

    def test_pause_reset_prevents_skewed_rate(self) -> None:
        clock = _FakeClock(0.0)
        tracker = SpeedTracker(window_seconds=5.0, min_span=0.25, stall_timeout=3.0, clock=clock)
        tracker.update(0, 10_000)
        clock.advance(1.0)
        tracker.update(1_000, 10_000)

        tracker.pause()
        clock.advance(60.0)
        # First sample after resume should establish new baseline, not divide by 61s
        m_resume = tracker.update(1_000, 10_000)
        self.assertEqual(m_resume.bytes_per_sec, 0.0)
        self.assertIsNone(m_resume.eta_seconds)

        clock.advance(1.0)
        m_after = tracker.update(3_000, 10_000)
        self.assertAlmostEqual(m_after.bytes_per_sec, 2000.0, places=3)
        self.assertAlmostEqual(m_after.eta_seconds or 0.0, 3.5, places=3)

    def test_rollback_and_stall_timeout(self) -> None:
        clock = _FakeClock(0.0)
        tracker = SpeedTracker(window_seconds=5.0, min_span=0.25, stall_timeout=2.0, clock=clock)
        tracker.update(0, 10_000)
        clock.advance(1.0)
        tracker.update(4_000, 10_000)

        # Stall past timeout causes sample() to decay to zero
        clock.advance(2.5)
        stalled = tracker.sample(total_bytes=10_000)
        self.assertEqual(stalled.bytes_per_sec, 0.0)
        self.assertIsNone(stalled.eta_seconds)

        # Byte rollback (e.g., retry or modpack phase change) resets cleanly
        clock.advance(1.0)
        tracker.update(500, 5_000)
        clock.advance(1.0)
        recovered = tracker.update(2_500, 5_000)
        self.assertAlmostEqual(recovered.bytes_per_sec, 2000.0, places=3)
        self.assertAlmostEqual(recovered.eta_seconds or 0.0, 1.25, places=3)

    def test_progress_dataclasses_carry_speed_and_eta_defaults(self) -> None:
        p = Progress(phase="download")
        rp = RuntimeProgress(phase="install")
        self.assertEqual(p.speed_bps, 0.0)
        self.assertIsNone(p.eta_seconds)
        self.assertEqual(rp.speed_bps, 0.0)
        self.assertIsNone(rp.eta_seconds)


class TaskQueueSpeedTests(unittest.TestCase):
    def test_running_task_reports_speed_and_clears_on_pause_and_finish(self) -> None:
        started = threading.Event()
        release = threading.Event()
        paused_seen = threading.Event()

        def runner(ctx) -> TaskResult:
            started.set()
            ctx.update(done_bytes=0, total_bytes=10_000_000, message="开始")
            time.sleep(0.3)
            ctx.update(done_bytes=2_000_000, total_bytes=10_000_000, message="进行中")
            release.wait(timeout=5.0)
            ctx.pause.wait(ctx.cancel)
            paused_seen.set()
            return TaskResult(message="完成")

        queue = TaskQueue(max_concurrent=1)
        try:
            snap = queue.add("content", "测试速度", "detail", runner)
            self.assertTrue(started.wait(timeout=3.0))
            # Poll until running snapshot captures positive speed and ETA
            deadline = time.monotonic() + 3.0
            running_snap = None
            while time.monotonic() < deadline:
                cur = queue.get(snap.id)
                if cur is not None and cur.state == "running" and cur.speed_bps > 0:
                    running_snap = cur
                    break
                time.sleep(0.05)
            self.assertIsNotNone(running_snap)
            assert running_snap is not None
            self.assertGreater(running_snap.speed_bps, 0.0)
            self.assertIsNotNone(running_snap.eta_seconds)
            self.assertGreater(running_snap.eta_seconds or 0.0, 0.0)

            self.assertTrue(queue.pause(snap.id))
            paused_snap = queue.get(snap.id)
            self.assertIsNotNone(paused_snap)
            assert paused_snap is not None
            self.assertEqual(paused_snap.speed_bps, 0.0)
            self.assertIsNone(paused_snap.eta_seconds)

            self.assertTrue(queue.resume(snap.id))
            release.set()
            self.assertTrue(paused_seen.wait(timeout=3.0))
            deadline = time.monotonic() + 3.0
            done_snap = None
            while time.monotonic() < deadline:
                cur = queue.get(snap.id)
                if cur is not None and cur.state == "succeeded":
                    done_snap = cur
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done_snap)
            assert done_snap is not None
            self.assertEqual(done_snap.speed_bps, 0.0)
            self.assertIsNone(done_snap.eta_seconds)
        finally:
            release.set()
            queue.stop(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
