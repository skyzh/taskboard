"""Exercise board-wide presence with synthetic documents only."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from taskboard_server import sender_presence as api
from taskboard_server.sender_schedule import SchedulerCounts
from taskboard_server.managed_ready import SampledIdleGate


class SenderChildrenTest(TestCase):
    def test_one_board_request_for_simultaneous_demand_and_fresh_final(self):
        counts = SchedulerCounts()
        now = 0
        board = api.BoardPresence("server", "sender", "fixture", counts, clock=lambda: now)
        entries = [{"name": f"Owner{i}", "status": "active", "activity": "online", "activityDetail": "Idle"}
                   for i in range(17)]
        response = {"runtimeContext": {"serverId": "server", "agentId": "sender"}, "agents": entries}
        with (patch.object(api, "_get", return_value=response) as get, patch.object(subprocess, "Popen") as child,
              ThreadPoolExecutor(max_workers=17) as pool):
            gate = SampledIdleGate(lambda **kw: board.read("Owner0", **kw), clock=lambda: now,
                                   include_boundary=True, board_presence=True)
            for now in (0, 10, 20, 30):
                self.assertEqual(list(pool.map(board.read, [f"owner{i}" for i in range(17)])), ["idle"] * 17)
                self.assertEqual(gate.eligible(), now == 30)
            self.assertEqual(get.call_count, 4)
            entries[0]["activityDetail"] = "Working"
            self.assertFalse(gate.eligible(final=True))
            self.assertEqual(get.call_count, 5)
            entries.append(entries[1])
            self.assertEqual(board.read("owner1", fresh=True), "unknown")
            response["runtimeContext"]["serverId"] = "other"
            self.assertEqual(board.read("owner2", fresh=True), "unknown")
            get.side_effect = TimeoutError
            self.assertEqual(board.read("owner2", fresh=True), "unknown")
            self.assertEqual(board.read("owner3"), "unknown")
            self.assertEqual(counts.snapshot()["events"], {"presence_reads": 8, "presence_failures": 2})
            child.assert_not_called()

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
