"""Exercise the hourly work CLI using fictional signed inventory responses."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from subprocess import CompletedProcess, TimeoutExpired
import unittest
from unittest.mock import call, patch

from tools.ops import check_hourly_work as checker


DUE = "2026-11-28T18:00:00Z"


def item(number, event, state, kind, status, **evidence):
    return {
        "ticket": f"T-{number}", "event_id": event, "state": state, "owner": "fixture owner",
        "condition": {"kind": kind, "status": status, **evidence},
    }


def page(scope, *items, cursor=None, project="T"):
    payload = {"project": project, "scope": scope, "items": list(items), "next_cursor": cursor}
    return CompletedProcess([], 0, stdout=json.dumps({"ok": True, "data": {"result": payload}}), stderr="")


def request(scope, selector=None):
    command = [
        "raft", "integration", "invoke", "--service", "tasks-board", "--action", "hourly-alert-inventory",
        "--param", "project=T", "--param", f"scope={scope}", "--param", "limit=100",
    ]
    if selector is not None:
        command.extend(("--param", selector))
    return call([*command, "--json"], capture_output=True, text=True, timeout=45)


class HourlyWorkCliTest(unittest.TestCase):
    def invoke(self, *replies, options=()):
        output = StringIO()
        with patch.object(checker.subprocess, "run", side_effect=replies) as command, redirect_stdout(output):
            code = checker.main(["--project", "T", *options])
        return code, [json.loads(line) for line in output.getvalue().splitlines()], command.call_args_list

    def test_healthy_checks_both_scopes_without_a_fallback(self):
        status, rows, commands = self.invoke(
            page("parked", item(1, 11, "parked", "goal", "pending"),
                 item(2, 12, "parked", "recurring", "pending")),
            page("waiting", item(3, 13, "human_review", "question", "pending"),
                 item(4, 14, "waiting", "external", "pending")),
        )
        self.assertEqual((status, rows), (0, []))
        self.assertEqual(commands, [request("parked"), request("waiting")])

    def test_confirmed_due_and_exact_wait_follow_pages_and_deduplicate(self):
        due = item(1, 41, "parked", "parked", "met", due_at=DUE)
        exact = item(2, 13, "waiting", "checklist", "met", proof_event=39)
        status, rows, commands = self.invoke(
            page("parked", due, cursor=40), page("parked", due), page("parked"),
            page("waiting", exact, exact), page("waiting", exact),
        )
        self.assertEqual(status, 1)
        self.assertEqual(rows, [
            {"project": "T", "scope": "parked", "status": "confirmed", "ticket": "T-1", "event_id": 41,
             "condition": "parked"},
            {"project": "T", "scope": "waiting", "status": "confirmed", "ticket": "T-2", "event_id": 13,
             "condition": "checklist", "proof_event": 39},
        ])
        self.assertEqual(commands, [request("parked"), request("parked", "ticket=T-1"), request("parked", "before=40"),
                                    request("waiting"), request("waiting", "ticket=T-2")])

    def test_legacy_review_is_a_manual_follow_up_and_exits_zero(self):
        legacy = item(81, 27, "waiting", "legacy", "review")
        status, rows, commands = self.invoke(page("parked"), page("waiting", legacy, legacy))
        self.assertEqual(status, 0)
        self.assertEqual(rows, [{"project": "T", "scope": "waiting", "status": "review", "ticket": "T-81",
                                 "event_id": 27, "condition": "legacy"}])
        self.assertEqual(commands, [request("parked"), request("waiting")])

    def test_changed_or_missing_exact_proof_reports_incomplete(self):
        ready = item(1, 12, "waiting", "ticket", "met", proof_event=11)
        for current in (
            (), (item(1, 13, "waiting", "ticket", "met", proof_event=11),),
            (item(1, 12, "waiting", "ticket", "met", proof_event=15),),
            (item(1, 12, "waiting", "ticket", "pending"),),
            (item(2, 12, "waiting", "ticket", "met", proof_event=11),),
        ):
            with self.subTest(current=current):
                status, rows, commands = self.invoke(page("parked"), page("waiting", ready), page("waiting", *current))
                self.assertEqual(status, 1)
                self.assertEqual(rows, [{"project": "T", "scope": "waiting", "status": "incomplete", "ticket": "T-1",
                                         "event_id": 12, "condition": "ticket", "proof_event": 11,
                                         "reason": "changed-evidence"}])
                self.assertEqual(commands, [request("parked"), request("waiting"), request("waiting", "ticket=T-1")])

    def test_explicit_due_time_is_part_of_the_exact_condition(self):
        due = item(3, 17, "parked", "parked", "met", due_at=DUE)
        equivalent = item(3, 17, "parked", "parked", "met", due_at="2026-11-28T18:00:00+00:00")
        changed = item(3, 17, "parked", "parked", "met", due_at="2026-11-28T17:00:00Z")
        self.assertEqual(self.invoke(page("parked", due), page("parked", equivalent), page("waiting"))[1][0]["status"],
                         "confirmed")
        self.assertEqual(self.invoke(page("parked", due), page("parked", changed), page("waiting"))[1][0]["status"],
                         "incomplete")

    def test_read_failure_is_sanitized_and_other_scopes_are_checked(self):
        for failed in (
            TimeoutExpired("private command", 45),
            CompletedProcess([], 1, stdout="private stdout", stderr="private stderr"),
            CompletedProcess([], 0, stdout='{"ok":false,"error":"private error"}', stderr=""),
            page("parked", project="SRE"),
        ):
            with self.subTest(failed=failed):
                status, rows, commands = self.invoke(failed, page("waiting"))
                self.assertEqual(status, 1)
                self.assertEqual(rows, [{"project": "T", "scope": "parked", "status": "incomplete", "reason": "inventory"}])
                self.assertEqual(commands, [request("parked"), request("waiting")])

    def test_exact_reread_rejects_wrong_scope_multirow_or_continuation(self):
        due = item(1, 61, "parked", "parked", "met", due_at=DUE)
        for failed in (page("waiting", due), page("parked", due, due), page("parked", due, cursor=61)):
            with self.subTest(failed=failed):
                status, rows, commands = self.invoke(page("parked", due), failed, page("waiting"))
                self.assertEqual(status, 1)
                self.assertEqual(rows, [{"project": "T", "scope": "parked", "status": "incomplete", "ticket": "T-1",
                                         "event_id": 61, "condition": "parked", "reason": "exact-read"}])
                self.assertEqual(commands, [request("parked"), request("parked", "ticket=T-1"), request("waiting")])

    def test_nonadvancing_cursor_and_unproven_met_fail_without_extra_requests(self):
        status, rows, commands = self.invoke(
            page("parked", cursor=10), page("parked", cursor=10),
            page("waiting", item(1, 12, "waiting", "ticket", "met")),
        )
        self.assertEqual(status, 1)
        self.assertEqual(rows, [{"project": "T", "scope": scope, "status": "incomplete", "reason": "inventory"}
                                for scope in ("parked", "waiting")])
        self.assertEqual(commands, [request("parked"), request("parked", "before=10"), request("waiting")])

    def test_project_must_be_explicit_and_currently_approved(self):
        with patch.object(checker.subprocess, "run") as command, redirect_stderr(StringIO()):
            for arguments in ([], ["--project", "SRE"]):
                with self.assertRaises(SystemExit) as rejected:
                    checker.main(arguments)
                self.assertEqual(rejected.exception.code, 2)
        command.assert_not_called()

    def test_ready_notice_uses_stable_occurrence_and_suppresses_started_work(self):
        overdue = item(4, 64, "ready", "ready", "met", ready_event=61,
                       ready_at="2026-11-28T17:40:00Z", due_at=DUE,
                       pickup_evidence="no-recorded-app-attempt")
        options = ("--include-ready",)
        status, rows, commands = self.invoke(
            page("parked"), page("waiting"), page("ready", overdue, overdue), page("ready", overdue),
            options=options,
        )
        self.assertEqual(status, 1)
        notice, = rows
        self.assertEqual(notice["notice_key"], "ready:T:61")
        self.assertEqual(notice["pickup_evidence"], "no-recorded-app-attempt")
        self.assertEqual(notice["owner"], "fixture owner")
        self.assertEqual(notice["status"], "confirmed")
        self.assertEqual(commands[-1], request("ready", "ticket=T-4"))
        status, rows, _ = self.invoke(
            page("parked"), page("waiting"), page("ready", overdue), page("ready"), options=options,
        )
        self.assertEqual((status, rows), (0, []))
        status, rows, commands = self.invoke(
            page("parked"), page("waiting"), page("ready", overdue), options=(*options, "--seen-ready", "61"),
        )
        self.assertEqual((status, rows, commands), (0, [], [request("parked"), request("waiting"), request("ready")]))


if __name__ == "__main__":
    unittest.main()
