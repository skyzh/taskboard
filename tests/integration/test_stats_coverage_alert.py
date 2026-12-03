from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime
from io import StringIO
import json
from subprocess import CompletedProcess, TimeoutExpired
import unittest
from unittest.mock import patch

from tools.ops import check_stats_coverage as checker


NOW = datetime.fromisoformat("2026-11-30T00:01:35Z")
START = "2026-11-29T23:58:00Z"
SECOND = "2026-11-29T23:59:00Z"
END = "2026-11-30T00:00:00Z"
ACCEPTED = ["2026-11-29T23:58:07Z", "2026-11-29T23:59:19Z"]


def signed_result():
    agents = [
        {
            "name": name, "id": f"fixture-reporter-{index}",
            "intervals": [{
                "start_at": START, "end_at": END, "state": "unknown", "readings": ACCEPTED.copy(),
                "raft_activity": "working", "raft_status": "active; working",
            }],
        }
        for index, name in enumerate(("Beacon", "Caliper", "Gauge", "Herald", "Lens", "Loom", "Meter", "Prism"))
    ]
    agents.append({
        "name": "Archivist", "id": "fixture-stopped-reporter",
        "intervals": [{"start_at": START, "end_at": END, "state": "unknown", "readings": []}],
    })
    return {
        "project": {"project": "T", "from": START, "to": END, "agents": agents},
        "all": {
            "scope": "all", "from": START, "to": END, "projects": [{"project": "T", "coverage": "readings"}],
            "agents": deepcopy(agents),
        },
    }


def reporter(data, scope, name):
    return next(agent for agent in data[scope]["agents"] if agent["name"] == name)


class CheckStatsCoverageTest(unittest.TestCase):
    def invoke(self, payload=None, *, failure=None):
        reply = CompletedProcess([], 0, stdout=json.dumps({"ok": True, "data": {"result": payload}}), stderr="")
        with patch.object(checker.subprocess, "run",
                          return_value=reply if failure is None else failure,
                          side_effect=failure if isinstance(failure, Exception) else None) as command:
            output = StringIO()
            with redirect_stdout(output):
                code = checker.main([], now=NOW)
        return code, output.getvalue(), command

    def test_healthy_uses_only_two_settled_minutes_and_casefolds_names(self):
        data = signed_result()
        reporter(data, "all", "Lens")["name"] = "LENS"
        code, output, command = self.invoke(data)
        self.assertEqual(code, 0)
        self.assertIn("All 8 reporters", output)
        self.assertIn("Outside expected coverage: Archivist (stopped in the configured roster).", output)
        self.assertNotIn("accepted Unknown", output)
        command.assert_called_once_with([
            "raft", "integration", "invoke", "--service", "tasks-board", "--action", "stats-runtime-coverage",
            "--param", "project=T", "--param", f"from={START}", "--param", f"to={END}", "--json",
        ], capture_output=True, text=True, timeout=45)

    def test_late_reporter_has_a_gap_with_its_last_accepted_reading(self):
        data = signed_result()
        for scope in ("project", "all"):
            intervals = reporter(data, scope, "Lens")["intervals"]
            intervals[0].update(end_at=SECOND, readings=ACCEPTED[:1])
            intervals.append({"start_at": SECOND, "end_at": END, "state": "unknown", "readings": []})
        code, output, _ = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertIn(f"Lens has a gap in Project T at {SECOND}", output)
        self.assertIn(f"Lens has a gap in All projects at {SECOND}", output)
        self.assertIn(f"Last accepted reading was {ACCEPTED[0]}", output)
        self.assertNotIn("accepted Unknown", output)

    def test_absent_reporter_names_the_scope(self):
        data = signed_result()
        data["all"]["agents"].remove(reporter(data, "all", "Lens"))
        code, output, _ = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertIn("Lens is missing in All projects", output)

    def test_accepted_unknown_fails_without_reporting_a_gap(self):
        data = signed_result()
        for scope in ("project", "all"):
            interval = reporter(data, scope, "Caliper")["intervals"][0]
            del interval["raft_activity"], interval["raft_status"]
        code, output, _ = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertIn(f"Caliper has an accepted Unknown reading in Project T for {START}", output)
        self.assertIn(f"Caliper has an accepted Unknown reading in All projects for {SECOND}", output)
        self.assertIn(f"observed at {ACCEPTED[1]}", output)
        self.assertNotIn("gap", output)

    def test_unknown_in_one_scope_is_reported_alongside_the_mismatch(self):
        data = signed_result()
        interval = reporter(data, "all", "Caliper")["intervals"][0]
        del interval["raft_status"]
        code, output, _ = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertIn(f"Caliper has an accepted Unknown reading in All projects for {SECOND}", output)
        self.assertIn(f"Caliper has a reading mismatch at {SECOND}", output)
        self.assertNotIn("accepted Unknown reading in Project T", output)
        self.assertNotIn("gap", output)

    def test_state_activity_status_and_accepted_time_are_compared(self):
        for field, value in (
            ("state", "working"), ("raft_activity", "thinking"), ("raft_status", "inactive; working"),
            ("readings", [ACCEPTED[0], "2026-11-29T23:59:21Z"]),
        ):
            with self.subTest(field=field):
                data = signed_result()
                reporter(data, "all", "Gauge")["intervals"][0][field] = value
                code, output, _ = self.invoke(data)
                self.assertEqual(code, 1)
                self.assertIn(f"Gauge has a reading mismatch at {SECOND}", output)

    def test_display_name_alone_does_not_establish_stable_identity(self):
        data = signed_result()
        reporter(data, "all", "Herald")["id"] = "different-fixture-reporter"
        code, output, _ = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertIn("Herald has a stable ID mismatch", output)

    def test_valid_empty_result_is_not_an_api_failure(self):
        data = signed_result()
        for scope in ("project", "all"):
            data[scope]["agents"] = []
        data["all"]["projects"] = []
        code, output, _ = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertIn(
            "signed result contains no accepted readings for Beacon, Caliper, Gauge, Herald, Lens, Loom, Meter, Prism",
            output,
        )
        self.assertNotIn("unavailable", output)

    def test_unavailable_carrier_or_api_does_not_echo_payload(self):
        for failure in (
            FileNotFoundError("private wrapper details"), TimeoutExpired("raft", 45),
            CompletedProcess([], 1, stdout="", stderr="private carrier message"),
            CompletedProcess([], 0, stdout='{"ok":false,"error":"private API message"}', stderr=""),
            CompletedProcess([], 0, stdout="private non-JSON reply", stderr=""),
        ):
            with self.subTest(failure=type(failure)):
                code, output, _ = self.invoke(failure=failure)
                self.assertEqual(code, 1)
                self.assertIn("Signed Stats coverage unavailable", output)
                self.assertNotIn("private", output)
                self.assertNotIn("no accepted readings", output)

    def test_wrong_range_is_unavailable_in_either_projection(self):
        for scope in ("project", "all"):
            with self.subTest(scope=scope):
                data = signed_result()
                data[scope]["from"] = "2026-11-29T23:57:00Z"
                code, output, _ = self.invoke(data)
                self.assertEqual(code, 1)
                self.assertIn("Signed Stats coverage unavailable", output)

    def test_malformed_lens_reading_is_unavailable(self):
        data = signed_result()
        reporter(data, "all", "Lens")["intervals"][0]["readings"] = ["malformed"]
        code, output, _ = self.invoke(data)
        self.assertEqual(code, 1)
        self.assertIn("Signed Stats coverage unavailable", output)


if __name__ == "__main__":
    unittest.main()
