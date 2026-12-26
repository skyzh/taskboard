"""Exercise optional service counters without invoking Raft."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch
import subprocess
import sys

from taskboard_server.managed_ready_operator import _service_raft
from taskboard_server.sender_schedule import SchedulerCounts


class SenderChildrenTest(TestCase):
    def test_overlapping_calls_share_one_cpu_read_and_mark_partial_edges(self):
        counts = SchedulerCounts()
        started = Barrier(3, timeout=5)
        resume = Barrier(3, timeout=5)
        spawn = subprocess.Popen

        def launch(argv, **kwargs):
            child = spawn([sys.executable, "-IS", "-c", "print('ok')"], **kwargs)
            communicate = child.communicate

            def overlap(timeout):
                started.wait()
                resume.wait()
                return communicate(timeout=timeout)

            child.communicate = overlap
            return child

        with (patch.object(subprocess, "Popen", side_effect=launch),
              patch("taskboard_server.sender_schedule._children_cpu_ns", side_effect=[100, 130]) as read,
              ThreadPoolExecutor(2) as pool):
            jobs = [pool.submit(_service_raft, counts, "presence", "user", "info") for _ in range(2)]
            started.wait()
            partial = counts.snapshot()
            resume.wait()
            self.assertEqual([job.result() for job in jobs], ["ok\n", "ok\n"])
            settled = counts.snapshot()
            self.assertEqual(read.call_count, 2)
        self.assertEqual(partial["events"], {"presence_starts": 2, "launches_in_flight": 2})
        self.assertEqual(settled["events"], {"presence_starts": 2, "launches_in_flight": 0})
        self.assertEqual(settled["children_cpu_ns"] - partial["children_cpu_ns"], 30)

    def test_spawn_failure_timeout_and_nonzero_exit_are_distinct(self):
        counts = SchedulerCounts()
        with patch.object(subprocess, "Popen", side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                _service_raft(counts, "startup", "auth", "whoami")
        spawn = subprocess.Popen
        child = spawn([sys.executable, "-IS", "-c", "import time; time.sleep(30)"])
        with (patch.object(subprocess, "Popen", return_value=child),
              patch.object(child, "communicate", side_effect=subprocess.TimeoutExpired("fixture", 5)) as call):
            with self.assertRaises(subprocess.TimeoutExpired):
                _service_raft(counts, "startup", "auth", "whoami")
            call.assert_called_once_with(timeout=5)
            self.assertLess(child.returncode, 0)
        failed = spawn([sys.executable, "-IS", "-c", "raise SystemExit(3)"])
        with patch.object(subprocess, "Popen", return_value=failed):
            with self.assertRaises(subprocess.CalledProcessError) as error:
                _service_raft(counts, "presence", "user", "info")
            self.assertEqual(error.exception.returncode, 3)
        self.assertEqual(counts.snapshot()["events"], {
            "startup_failures": 1, "startup_starts": 1, "presence_starts": 1, "launches_in_flight": 0,
        })

    def test_unsupported_cpu_and_disabled_service(self):
        with patch.dict(sys.modules, {"resource": None}):
            snapshot = SchedulerCounts().snapshot()
            self.assertIsNone(snapshot["children_cpu_ns"])
            self.assertEqual(snapshot["events"], {})
        with patch.object(subprocess, "run") as run:
            _service_raft(None, "startup", "auth", "whoami")
            run.assert_called_once_with(["raft", "auth", "whoami"], check=True, capture_output=True,
                                        text=True, timeout=5)
