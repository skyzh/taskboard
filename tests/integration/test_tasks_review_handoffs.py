"""Exercise source disposition through the signed manual-review workflow."""

from contextlib import closing
import unittest
from unittest.mock import patch

from tasks_core import release_due_deferrals
from tasks_storage import open_sqlite, write
import test_tasks_service as fixtures


def replay_review_handoffs(test, fixture, app, open_board):
    owner, _ = fixture.login(app, "Avery")
    reviewer, reviewer_id = fixture.login(app, "Blake")
    pull = "https://github.com/example/board/pull/40"
    evidence = f"{pull}#pullrequestreview-1"
    at = "2030-04-01T18:00:00Z"
    recheck_at = "2030-04-01T18:30:00Z"
    base = "a" * 40

    def create():
        ticket = fixture.action(owner, "create-task", {"title": "Review the sample", "step": "Check the sample."})[
            "receipt"
        ].split()[0]
        fixture.action(owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check the sample."})
        fixture.action(owner, "link-reference", {"id": ticket, "label": "PR", "url": pull})
        return ticket

    def task(ticket):
        return fixture.call(owner, f"/api/v1/tasks/{ticket}").json["task"]

    def review(ticket, head, result):
        fields = {"review_pr": pull, "review_head": head, "review_base": base}
        request = fixture.action(owner, "peer-ask", {
            "id": ticket, "transition": "manual-create", "recipient": reviewer_id, "note": "Review the sample.", **fields,
        })["receipt"].split()[0]
        test.assertEqual(task(ticket)["state"], "waiting")
        test.assertEqual(task(ticket)["context"]["peer_ask_ticket"], request)
        fixture.action(reviewer, "advance-task", {"id": request, "transition": "start", "note": "Read the patch."})
        fixture.action(reviewer, "peer-ask", {
            "id": request, "transition": "manual-result", "note": result, "url": evidence, **fields,
        })
        return request

    def acknowledge(request, note, *flags):
        code, output, error = fixture.shared_cli(owner, "peer-ask", "acknowledge", request, note, *flags)
        test.assertEqual((code, error), (0, ""))
        test.assertIn("Peer result acknowledged", output)

    def inbox():
        return fixture.action(owner, "my-inbox-wake", query_string={"project": "T"})

    with patch("tasks_core.timestamp", return_value=at):
        source = create()
        first = review(source, "b" * 40, "Changes requested. Fix the sample test.")
        acknowledge(first, "The test needs a fix.")
        test.assertEqual(task(source)["state"], "ready")
        test.assertEqual(inbox()["work"]["key"], source)

        second = review(source, "c" * 40, "Approved the corrected revision.")
        fixture.action(owner, "peer-ask", {
            "id": second, "transition": "acknowledge", "note": "Wait for CI.", "park_source_until": at,
        }, status=409)
        test.assertEqual(task(source)["state"], "waiting")
        acknowledge(second, "The exact approved merge is registered. Recheck CI.", "--park-source-until", recheck_at)
        parked = task(source)
        test.assertEqual(parked["state"], "parked")
        test.assertEqual(parked["context"]["defer_until"], recheck_at)
        test.assertEqual(parked["context"]["acknowledged_review"]["head"], "c" * 40)
        test.assertNotIn("work", inbox())
        test.assertNotIn("stalled_context", inbox())
        fixture.action(owner, "peer-ask", {
            "id": second, "transition": "acknowledge", "note": "Repeat the acknowledgment.",
            "park_source_until": "2030-04-01T18:45:00Z",
        })
        test.assertEqual(task(source)["context"]["defer_until"], recheck_at)

        finished = create()
        approved = review(finished, "d" * 40, "Approved. The required checks passed.")
        acknowledge(approved, "Verified the merged result.", "--resume-source")
        test.assertEqual(task(finished)["state"], "in_progress")
        fixture.action(owner, "advance-task", {"id": finished, "transition": "done", "note": "Verified the fix."})
        history = fixture.call(owner, f"/api/v1/tasks/{finished}/activity").json["items"]
        test.assertEqual(sum(event["action"] == "start" for event in history), 1)

        moved = create()
        response = review(moved, "e" * 40, "The fix needs another test.")
        fixture.action(owner, "advance-task", {"id": moved, "transition": "resume", "note": "Add the missing test."})
        fixture.action(owner, "peer-ask", {
            "id": response, "transition": "acknowledge", "note": "Recheck CI.", "park_source_until": recheck_at,
        }, status=409)
        test.assertEqual(task(moved)["state"], "in_progress")
        acknowledge(response, "I recorded the next step on the source.")
        fixture.action(owner, "advance-task", {"id": moved, "transition": "done", "note": "Verified the missing test."})

    with patch("tasks_core.timestamp", return_value="2030-04-01T18:02:00Z"):
        test.assertNotIn("work", inbox())
        test.assertNotIn("stalled_context", inbox())
    with patch("tasks_core.timestamp", return_value=recheck_at):
        with closing(open_board()) as db, write(db):
            test.assertEqual(release_due_deferrals(db, recheck_at), [source])
        test.assertEqual(inbox()["work"]["key"], source)


class ReviewHandoffTest(unittest.TestCase):
    def test_signed_manual_review_handoffs(self):
        fixture = fixtures.TasksServiceTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        replay_review_handoffs(self, fixture, fixture.app(portal_reader=True), lambda: open_sqlite(fixture.database))
