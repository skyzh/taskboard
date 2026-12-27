"""Exercise board-wide presence with synthetic documents only."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from taskboard_server import sender_presence as api
from taskboard_server.sender_schedule import SchedulerCounts
from taskboard_server.managed_ready import SampledIdleGate


class SenderChildrenTest(TestCase):
    def test_population_and_identity_coverage_are_independent_of_idle(self):
        counts = SchedulerCounts()
        board = api.BoardPresence("server", "sender", "fixture", counts)
        board.track("Former", "one")
        board.track("Owner", "one").reset()
        board.track("OWNER", "one")
        board.track("Peer", "two")
        self.assertEqual(counts.snapshot()["events"], {"wake_trackers": 2})
        row = {"name": "Owner", "id": "one", "status": "active", "activity": "online",
               "activityDetail": "Busy"}
        other = dict(row, name="Peer")
        del other["id"]
        response = {"runtimeContext": {"serverId": "server", "agentId": "sender"}, "agents": [row, other]}
        with patch.object(api, "_get", return_value=response) as get:
            board.read("Owner", "one", fresh=True)
            self.assertEqual(counts.events["wake_id_matches"], 1)
            self.assertEqual(counts.events["wake_id_missing"], 1)
            row["activityDetail"] = "Idle"
            other["id"] = "wrong"
            self.assertEqual(board.read("Owner", "one", fresh=True), "idle")
            response["agents"] = [row, dict(row, name="OWNER")]
            self.assertEqual(board.read("Owner", "one", fresh=True), "unknown")
            get.side_effect = TimeoutError
            board.read("Owner", "one", fresh=True)
            self.assertEqual(get.call_count, 4)
        self.assertEqual(counts.snapshot()["events"], {
            "wake_trackers": 2, "presence_reads": 4, "presence_failures": 1,
            "wake_id_matches": 2, "wake_id_missing": 1, "wake_observations": 1,
            "wake_unusable": 7, "wake_invalidations": 1,
        })

    def test_coverage_counts_only_actual_snapshots_and_one_outcome_per_episode(self):
        counts = SchedulerCounts()
        now = 0
        board = api.BoardPresence("server", "sender", "fixture", counts, clock=lambda: now)
        tracker = board.track("Owner", "expected")
        row = {"name": "Owner", "status": "active", "activity": "online", "activityDetail": "Idle"}
        response = {"runtimeContext": {"serverId": "server", "agentId": "sender"}, "agents": [row]}
        with patch.object(api, "_get", return_value=response) as get:
            # A different scope fetches the board. Never probe profiles to fill missing IDs.
            for now, subject in ((0, None), (10, "other"), (20, "expected"), (40, "expected")):
                row["id"] = subject
                board.read("peer", "peer")
            now = 44
            board.read("peer", "peer")
            self.assertEqual(get.call_count, 4)
            tracker.begin()
            tracker.begin()
            tracker.finish(True)
            tracker.finish(True)
            self.assertEqual(counts.events["wake_potential_seconds"], 0)
            now = 45
            tracker.begin()  # Expired cached observation.
            tracker.finish(True)
            now = 50
            board.read("peer", "peer")
            tracker.begin()
            row["activityDetail"] = "Busy"
            self.assertEqual(board.read("Owner", "expected", fresh=True), "unknown")
            tracker.finish(False)
            self.assertEqual(get.call_count, 6)
        self.assertEqual(counts.snapshot()["events"], {
            "wake_trackers": 1, "wake_id_matches": 4, "wake_id_missing": 1,
            "presence_reads": 6, "wake_observations": 3, "wake_unusable": 3,
            "wake_invalidations": 2, "wake_cold": 3, "wake_eligible": 1,
            "wake_potential_seconds": 0, "wake_veto": 1, "wake_unknown": 1,
        })

    def test_coverage_reset_during_fetch_discards_inflight_observation(self):
        counts = SchedulerCounts()
        now = 0
        board = api.BoardPresence("server", "sender", "fixture", counts, clock=lambda: now)
        tracker = board.track("Owner", "expected")
        started, release = Event(), Event()

        def fetch(*args):
            started.set()
            self.assertTrue(release.wait(5))
            return {"owner": ("idle", "expected")}

        tracker.begin()
        with patch.object(board, "_snapshot", side_effect=fetch), ThreadPoolExecutor(1) as pool:
            result = pool.submit(board.read, "Owner", "expected")
            self.assertTrue(started.wait(5))
            now = 1
            tracker.reset()
            release.set()
            self.assertEqual(result.result(), "idle")
        tracker.begin()
        tracker.finish(True)
        self.assertEqual(counts.snapshot()["events"], {"wake_trackers": 1, "wake_cold": 2, "wake_unknown": 2})

    def test_one_board_request_for_simultaneous_demand_and_fresh_final(self):
        counts = SchedulerCounts()
        now = 0
        board = api.BoardPresence("server", "sender", "fixture", counts, clock=lambda: now)
        entries = [{"name": f"Owner{i}", "id": str(i), "status": "active", "activity": "online", "activityDetail": "Idle"}
                   for i in range(17)]
        response = {"runtimeContext": {"serverId": "server", "agentId": "sender"}, "agents": entries}
        with (patch.object(api, "_get", return_value=response) as get, patch.object(subprocess, "Popen") as child,
              ThreadPoolExecutor(max_workers=17) as pool):
            gate = SampledIdleGate(lambda **kw: board.read("Owner0", "0", **kw), clock=lambda: now,
                                   include_boundary=True, board_presence=True)
            for now in (0, 10, 20, 30):
                self.assertEqual(list(pool.map(lambda i: board.read(f"owner{i}", str(i)), range(17))), ["idle"] * 17)
                self.assertEqual(gate.eligible(), now == 30)
            self.assertEqual(get.call_count, 4)
            entries[0]["activityDetail"] = "Working"
            self.assertFalse(gate.eligible(final=True))
            self.assertEqual(get.call_count, 5)
            entries.append(entries[1])
            self.assertEqual(board.read("owner1", "1", fresh=True), "unknown")
            response["runtimeContext"]["serverId"] = "other"
            self.assertEqual(board.read("owner2", "2", fresh=True), "unknown")
            get.side_effect = TimeoutError
            self.assertEqual(board.read("owner2", "2", fresh=True), "unknown")
            self.assertEqual(board.read("owner3", "3"), "unknown")
            self.assertEqual(counts.snapshot()["events"], {"presence_reads": 8, "presence_failures": 2})
            child.assert_not_called()

    def test_reused_handle_never_borrows_idle_credit(self):
        for include_id in (True, False):
            now = 0
            counts = SchedulerCounts()
            board = api.BoardPresence("server", "sender", "fixture", counts, clock=lambda: now)
            gate = SampledIdleGate(lambda **kw: board.read("alex", "expected", **kw),
                                   clock=lambda: now, include_boundary=True, board_presence=True)

            def response(route, key):
                subject = "other" if now == 10 else "expected"
                if route == "server":
                    row = {"name": "Alex", "status": "active", "activity": "online", "activityDetail": "Idle"}
                    if include_id:
                        row["id"] = subject
                    return {"runtimeContext": {"serverId": "server", "agentId": "sender"}, "agents": [row]}
                self.assertEqual(route, "profile?target=%40alex")
                return {"name": "Alex", "kind": "agent", "id": subject, "status": "active"}

            with patch.object(api, "_get", side_effect=response):
                for now in (0, 10, 20, 30, 40):
                    self.assertFalse(gate.eligible())
                self.assertFalse(gate.eligible(final=True))
                now = 50
                self.assertTrue(gate.eligible())
                self.assertTrue(gate.eligible(final=True))
            self.assertEqual(counts.snapshot()["events"].get("profile_reads", 0), 0 if include_id else 8)

    def test_startup_binding_and_no_redirect(self):
        with (TemporaryDirectory() as tmp, patch.object(api, "HTTPSConnection") as connect,
              patch.dict(api.os.environ, TASKBOARD_RAFT_AGENT_CREDENTIAL_FILE=tmp + "/fixture")):
            path = Path(tmp) / "fixture"
            profile = {"schemaVersion": 1, "serverUrl": "https://api.raft.build", "serverId": "server",
                       "agentId": "sender", "scopes": ["read"], "apiKey": "sk_agent_fixture"}
            path.write_text(json.dumps(profile))
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                api.BoardPresence.open("server", "slug")
            path.chmod(0o600)
            with self.assertRaises(ValueError):
                api.BoardPresence.open("other", "slug")
            connect.assert_not_called()
            response = connect.return_value.getresponse.return_value
            response.status = 302
            with self.assertRaises(ValueError):
                api.BoardPresence.open("server", "slug")
            self.assertEqual(connect.call_count, 1)
            response.status = 200
            response.read.return_value = b'{"server":{"id":"server","slug":"slug"},"agent":{"id":"sender"}}'
            with self.assertRaises(ValueError):
                api.BoardPresence.open("server", "other")
            api.BoardPresence.open("server", "slug")
            self.assertEqual(connect.return_value.request.call_args.args, ("GET", "/internal/agent-api/context"))

    def test_unsupported_cpu(self):
        with patch.dict(sys.modules, {"resource": None}):
            snapshot = SchedulerCounts().snapshot()
            self.assertIsNone(snapshot["children_cpu_ns"])
            self.assertEqual(snapshot["events"], {})
