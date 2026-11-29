"""Check the production field consumer with fictional signed action responses."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from subprocess import CompletedProcess, TimeoutExpired
import unittest
from unittest.mock import call, patch

from tools.ops import check_expected_fields as checker


SINCE = "2026-11-29T18:27:14Z"
DONE_AT = "2026-11-29T18:27:15Z"
UNTIL = "2026-11-29T19:00:00Z"
FIELDS = {"agent_hours": "duration", "agent_cost": "money"}
COHORT = ["--since", SINCE, "--until", UNTIL]
TICKET = "T-17"
EVENT = 27
OWNER = "Fixture owner"


def field(key, *, value=None, method="unknown", coverage=None):
    return {"key": key, "kind": FIELDS[key], "value": value, "method": method, "coverage": coverage,
            "basis": "fictional private basis", "links": ["fixture source URL"], "currency": "ZZZ"}


def guidance(project="T", *enabled):
    return {"project": project, "fields": {},
            "ticket_fields": [{"key": key, "kind": FIELDS[key]} for key in enabled]}


def detail(*fields, **changes):
    task = {"key": TICKET, "id": 901, "record_kind": "work", "state": "done", "action": "done",
            "event_id": EVENT, "at": DONE_AT, "dri": "fixture-owner",
            "dri_profile": {"id": "fixture-owner", "kind": "agent", "name": OWNER}, **changes}
    return {"task": task, "ticket_fields": {"fields": list(fields)}, "brief": "fictional private brief"}


def activity(**changes):
    return {"items": [
        {"id": EVENT + 1, "action": "log", "note": "fictional private note"},
        {"id": EVENT, "task_id": 901, "task_key": TICKET, "state": "done", "action": "done",
         "at": "2026-11-29T18:27:15+00:00", "actor": "fixture-signer",
         "actor_profile": {"id": "fixture-signer", "kind": "agent"}, **changes},
    ]}


def request(action, *params):
    command = ["raft", "integration", "invoke", "--service", "tasks-board", "--action", action, "--json"]
    for param in params:
        command.extend(("--param", param))
    return call(command, capture_output=True, text=True, timeout=30, check=True)


def finding(key, status, *, reason=None, owner=OWNER):
    result = {"ticket": TICKET, "project": "T", "event_id": EVENT, "owner": owner, "field": key, "status": status}
    if reason is not None:
        result["reason"] = reason
    return result


class ExpectedFieldsCliTest(unittest.TestCase):
    def invoke(self, *payloads, candidates=(f"{TICKET}:{EVENT}",)):
        replies = [
            CompletedProcess([], 0, stdout=json.dumps({"ok": True, "data": {"result": value}}), stderr="")
            if isinstance(value, dict) else value
            for value in payloads
        ]
        stdout, stderr = StringIO(), StringIO()
        with (patch.object(checker.subprocess, "run", side_effect=replies) as command,
              redirect_stdout(stdout), redirect_stderr(stderr)):
            code = checker.main([*COHORT, *candidates])
        return (code, [json.loads(line) for line in stdout.getvalue().splitlines()],
                [json.loads(line) for line in stderr.getvalue().splitlines()], command.call_args_list)

    def test_known_partial_and_measured_zero_are_informational(self):
        hours = field("agent_hours", value=0, method="measured", coverage="complete")
        cost = field("agent_cost", value="0.07532467", method="estimated", coverage="partial")
        code, stdout, stderr, commands = self.invoke(guidance("T", *FIELDS), detail(hours, cost), activity())
        self.assertEqual(code, 0)
        self.assertEqual(stdout, [finding("agent_hours", "measured-zero"), finding("agent_cost", "known-partial")])
        self.assertEqual(stderr, [])
        self.assertEqual(commands, [request("field-guidance", "project=T"), request("task", f"id={TICKET}"),
                                    request("task-activity", f"id={TICKET}", "limit=100")])

    def test_missing_source_is_unknown_and_fails_even_with_known_partial(self):
        hours = field("agent_hours", value="19", method="measured", coverage="partial")
        code, stdout, stderr, _ = self.invoke(guidance("T", *FIELDS), detail(hours, field("agent_cost")), activity())
        self.assertEqual(code, 1)
        self.assertEqual(stdout, [finding("agent_hours", "known-partial"),
                                  finding("agent_cost", "unknown", reason="missing-source")])
        self.assertEqual(stderr, [])

    def test_enabled_scope_ignores_other_fields_and_disabled_projects(self):
        hours = field("agent_hours", value="122", method="measured", coverage="complete")
        code, stdout, stderr, commands = self.invoke(
            guidance("T", "agent_hours"), detail(hours, field("agent_cost")), activity(),
            {"project": "LIFE", "fields": {}}, candidates=(f"{TICKET}:{EVENT}", "LIFE-2:15"),
        )
        self.assertEqual((code, stdout, stderr), (0, [], []))
        self.assertEqual(commands, [request("field-guidance", "project=T"), request("task", f"id={TICKET}"),
                                    request("task-activity", f"id={TICKET}", "limit=100"),
                                    request("field-guidance", "project=LIFE")])

    def test_outside_prospective_window_or_closed_is_a_known_exclusion(self):
        for changes in (
            {"at": "2026-11-29T18:27:13Z", "dri_profile": None}, {"at": UNTIL},
            {"display_state": "closed", "action": "update", "dri_profile": None},
        ):
            with self.subTest(changes=changes):
                code, stdout, stderr, commands = self.invoke(
                    guidance("T", "agent_hours"), detail(field("agent_hours"), **changes),
                )
                self.assertEqual((code, stdout, stderr), (0, [], []))
                self.assertEqual(commands, [request("field-guidance", "project=T"), request("task", f"id={TICKET}")])

    def test_exact_done_at_inclusive_cutoff_is_checked(self):
        code, stdout, stderr, _ = self.invoke(guidance("T", "agent_hours"), detail(field("agent_hours"), at=SINCE),
                                              activity(at=SINCE))
        self.assertEqual((code, stdout, stderr), (1, [finding("agent_hours", "unknown", reason="missing-source")], []))

    def test_activity_changes_and_wrong_signed_actor_are_incomplete(self):
        for failed in ({"items": []}, {"items": [{"id": EVENT + 2, "action": "done"}, *activity()["items"]]},
                       activity(task_key="T-18"), activity(actor_profile=None)):
            with self.subTest(failed=failed):
                code, stdout, stderr, _ = self.invoke(guidance("T", "agent_hours"), detail(field("agent_hours")), failed)
                self.assertEqual((code, stdout), (1, []))
                self.assertEqual(stderr, [finding(None, "incomplete", reason="signed-read-or-receipt")])

    def test_wrong_task_or_unavailable_read_cannot_produce_a_missing_source(self):
        for failed in (detail(field("agent_hours"), key="T-19"), detail(field("agent_hours"), event_id=EVENT + 1),
                       TimeoutExpired("fictional private command", 30),
                       CompletedProcess([], 1, stdout="fictional private stdout", stderr="fictional private stderr"),
                       CompletedProcess([], 0, stdout='{"ok":false,"error":"fictional private body"}', stderr="")):
            with self.subTest(failed=failed):
                code, stdout, stderr, _ = self.invoke(guidance("T", "agent_hours"), failed)
                self.assertEqual((code, stdout), (1, []))
                self.assertEqual(stderr, [finding(None, "incomplete", reason="signed-read-or-receipt", owner=None)])

    def test_missing_or_invalid_field_evidence_is_incomplete_per_field(self):
        hours = field("agent_hours")
        for fields in ((hours,), (hours, field("agent_cost", value="0", method="unknown", coverage=None))):
            with self.subTest(fields=fields):
                code, stdout, stderr, _ = self.invoke(guidance("T", *FIELDS), detail(*fields), activity())
                self.assertEqual((code, stdout), (1, [finding("agent_hours", "unknown", reason="missing-source")]))
                self.assertEqual(stderr, [finding("agent_cost", "incomplete", reason="field-evidence")])

    def test_missing_cutoff_or_duplicate_ticket_is_rejected_without_reads(self):
        with patch.object(checker.subprocess, "run") as command, redirect_stderr(StringIO()):
            for args in ([f"{TICKET}:{EVENT}"], [*COHORT, f"{TICKET}:{EVENT}", f"{TICKET}:{EVENT + 1}"]):
                with self.assertRaises(SystemExit) as rejected:
                    checker.main(args)
                self.assertEqual(rejected.exception.code, 2)
        command.assert_not_called()


if __name__ == "__main__":
    unittest.main()
