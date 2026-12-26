"""Optional feedback uses the signed workflow and the existing ledger."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import patch
from uuid import UUID

import tasks_feedback
import test_tasks_service as service


class FeedbackTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(self.app, "Avery")
        self.reader, self.reader_id = self.board.login(self.app, "Sam")
        self.portal = self.app.test_client()
        self.action = self.board.action
        self.ticket = self.action(self.owner, "create-task", {
            "project": "T", "title": "Review the fixture", "step": "Read the sample.",
        })["receipt"].split()[0]

    def advance(self, transition, **fields):
        return self.action(self.owner, "advance-task", {
            "id": self.ticket, "transition": transition, "note": "Check the sample.", **fields,
        })

    def configure(self, client, *, enabled=True, status=200):
        return self.action(client, "set-ticket-feedback", {
            "id": self.ticket, "enabled": enabled, **({"question": "Was this review helpful?"} if enabled else {}),
        }, status=status)

    def feedback(self, client, *, key="repeat", answer="Use the simpler sample.", status=200):
        return self.board.call(
            client, f"/api/v1/tasks/{self.ticket}/feedback", method="POST", status=status,
            json={"request_key": key, "answer": answer},
        ).json

    def detail(self, client):
        return self.board.call(client, f"/api/v1/tasks/{self.ticket}").json

    def test_feedback_queue_filters_before_paging_and_uses_latest_setting(self):
        path = "/api/v1/tasks?project=T&open_for_feedback=true"

        def queue(client, suffix=""):
            return self.board.call(client, path + suffix).json

        self.configure(self.owner)
        self.advance("start")
        self.advance("done")
        self.action(self.owner, "save-goal", {"kind": "standing", "summary": "Collect feedback."})
        self.action(self.owner, "set-ticket-feedback", {"id": "T-2", "enabled": True})
        self.action(self.owner, "create-task", {"project": "T", "title": "No feedback.", "step": "Skip."})
        for client in (self.reader, self.portal):
            first = queue(client, "&limit=1")
            goal, = first["items"]
            self.assertEqual((goal["key"], goal["goal_kind"]), ("T-2", "standing"))
            last = queue(client, f"&limit=1&before={first['next_cursor']}")
            self.assertEqual([item["key"] for item in last["items"]], [self.ticket])
            self.assertIsNone(last["next_cursor"])
            self.assertEqual(queue(client, "&state=done")["items"], last["items"])
        self.configure(self.owner, enabled=False)
        self.assertEqual(queue(self.reader, "&state=done")["items"], [])
        self.configure(self.owner)
        self.assertEqual(len(queue(self.reader, "&state=done")["items"]), 1)
        self.assertEqual(len(self.board.call(self.reader, "/api/v1/tasks?project=T").json["items"]), 3)

    def test_feedback_queue_selects_latest_prompts_together_before_paging(self):
        from tasks_feedback import OPEN_FOR_FEEDBACK

        def create(title):
            return self.action(self.owner, "create-task", {"title": title, "step": "Review."})["key"]

        middle = create("Disabled after the first prompt")
        newest = create("Still open")
        for ticket in (self.ticket, middle, newest):
            self.action(self.owner, "set-ticket-feedback", {"id": ticket, "enabled": True})
        self.action(self.owner, "set-ticket-feedback", {"id": middle, "enabled": False})
        self.configure(self.owner, enabled=False)
        self.configure(self.owner)

        # Prompt edits must neither reorder tickets nor leave an older enabled prompt on page two.
        path = "/api/v1/tasks?project=T&open_for_feedback=true&limit=1"
        first = self.board.call(self.reader, path).json
        second = self.board.call(self.reader, f"{path}&before={first['next_cursor']}").json
        self.assertEqual([row["key"] for row in first["items"] + second["items"]], [newest, self.ticket])
        self.assertIsNone(second["next_cursor"])

        if not self.postgres_dsn:
            # Isolate the prompt predicate from unrelated current-state lookups in the queue.
            with closing(self.board.connect()) as db:
                plan = db.execute(f"EXPLAIN QUERY PLAN SELECT tasks.id FROM tasks WHERE {OPEN_FOR_FEEDBACK}")
                self.assertNotIn("CORRELATED", "\n".join(row[3] for row in plan))

    def test_feedback_queue_scopes_private_projects_and_hides_reply_handoffs(self):
        from tasks_projects import register
        from tasks_ring1 import mark_private
        from tasks_storage import write

        with closing(self.board.connect()) as db, write(db):
            register(db, "LAB", "Lab", self.owner_id)
            mark_private(db, "LAB", [self.owner_id])
        private = self.action(self.owner, "create-task", {
            "project": "LAB", "title": "Private sample", "step": "Review.",
        })["receipt"].split()[0]
        self.action(self.owner, "set-ticket-feedback", {"id": private, "enabled": True})
        self.action(self.owner, "set-ticket-feedback", {
            "id": self.ticket, "enabled": True, "options": '["Private choice"]',
        })
        self.advance("start")
        self.advance("done")
        self.action(self.reader, "submit-ticket-feedback", {
            "id": self.ticket, "request_key": "again", "choice": "Private choice", "answer": "Private answer",
        })
        path = "/api/v1/tasks?scope=all&open_for_feedback=true"
        for client in (self.reader, self.portal, self.owner):
            page = self.board.call(client, path).json
            self.assertEqual({item["key"] for item in page["items"]},
                             {self.ticket, private} if client is self.owner else {self.ticket})
            ready = self.board.call(client, path + "&state=ready&dri=" + self.owner_id).json
            self.assertIn(self.ticket, [item["key"] for item in ready["items"]])
            for result in (page, ready):
                for text in ("ticket_feedback", "Private answer", "Private choice", "request_digest"):
                    self.assertNotIn(text, json.dumps(result))

    def test_choices_and_other_keep_history_and_retry_identity_on_tickets_and_goals(self):
        self.action(self.owner, "save-goal", {"kind": "standing", "summary": "Follow up on feedback."})
        for reference in (self.ticket, "T-2"):
            prompt = {"id": reference, "enabled": True, "question": "How was this?",
                      "options": json.dumps(["Helpful", "Needs work"])}
            self.action(self.reader, "set-ticket-feedback", prompt, status=403)
            saved = self.action(self.owner, "set-ticket-feedback", prompt)
            self.assertEqual(saved["options"], ["Helpful", "Needs work"])
            path = f"/api/v1/tasks/{reference}/feedback"
            reply = {"choice": "Helpful", "request_key": "choice"}
            result = self.board.call(self.reader, path, method="POST", json=reply).json
            self.assertEqual(result["feedback"]["answer"], "Helpful")
            self.assertEqual(result["feedback"]["selected_choices"], ["Helpful"])
            signed = {"id": reference, "choice": "Needs work", "answer": "Clarify.", "request_key": "note"}
            note = self.action(self.reader, "submit-ticket-feedback", signed)["feedback"]
            self.assertEqual((note["selected_choices"], note["answer"]), (["Needs work"], "Clarify."))
            self.action(self.reader, "submit-ticket-feedback", {**signed, "choice": "Helpful"}, status=409)
            other = self.board.call(self.reader, path, method="POST", json={
                "other": True, "answer": "Something else.", "request_key": "other",
            }).json["feedback"]
            self.assertTrue(other["other"])
            self.assertEqual(other["selected_choices"], [])
            self.action(self.owner, "set-ticket-feedback", {"id": reference, "enabled": True})
            self.assertEqual(self.board.call(self.reader, path, method="POST", json=reply).json, result)
            self.board.call(self.reader, path, method="POST", json={**reply, "request_key": "stale"}, status=409)
            written = self.board.call(self.reader, path, method="POST", json={
                "answer": "Text reply", "request_key": "written",
            }).json["feedback"]
            detail = self.action(self.owner, "task", query_string={"id": reference})["feedback"]
            self.assertNotIn("options", detail)
            self.assertEqual(detail["responses"], [written, other, note, result["feedback"]])
            self.assertEqual(note["options"], saved["options"])
            self.assertEqual(note["question"], prompt["question"])

    def test_choice_note_reaches_owner_recheck_and_preserves_blocking_decision(self):
        self.action(self.owner, "set-ticket-feedback", {
            "id": self.ticket, "enabled": True, "options": '["Revise", "Keep"]',
        })
        self.advance("start")
        self.advance("assign-human", on=self.reader_id, options='["Continue"]', selection_mode="single")
        before = self.detail(self.reader)
        saved = self.action(self.reader, "submit-ticket-feedback", {
            "id": self.ticket, "choice": "Revise", "answer": "Add an example.", "request_key": "revise",
        })
        self.assertIsNone(saved["ready_event_id"])
        self.assertEqual(self.detail(self.reader)["ticket_question"], before["ticket_question"])
        self.assertEqual(self.detail(self.reader)["feedback"]["responses"][0]["answer"], "Add an example.")
        inbox = self.action(self.owner, "my-next", query_string={
            "project": "T", "timed_ask_rechecks": "true", "feedback_rechecks": "true",
        })
        rechecks = [item["recheck"] for item in inbox["ranked_items"] if "recheck" in item]
        self.assertIn("Revise\n\nAdd an example.", [item["question"] for item in rechecks])
        self.board.call(self.reader, f"/api/v1/tasks/{self.ticket}/decision/resolve", method="POST", json={
            "request_id": before["ticket_question"]["request_id"], "choice": "Continue",
        })
        self.assertEqual(self.detail(self.reader)["task"]["state"], "ready")

    def test_invalid_options_and_conflicting_answers_are_rejected(self):
        settings = {"id": self.ticket, "enabled": True}
        for options in ([" "], ["Other"], ["A", " A "], ["x" * 121], list("abcdefghijk")):
            self.action(self.owner, "set-ticket-feedback", {
                **settings, "options": json.dumps(options),
            }, status=400)
        self.action(self.owner, "set-ticket-feedback", {**settings, "options": '["A","B"]'})
        for reply, status in (({"choice": "C"}, 409), ({"answer": "A"}, 409),
                              ({"other": True}, 400), ({"choice": "A", "other": True}, 400)):
            self.action(self.reader, "submit-ticket-feedback", {
                "id": self.ticket, "request_key": "invalid", **reply,
            }, status=status)
        self.assertEqual(self.detail(self.owner)["feedback"]["responses"], [])

    def test_wait_for_feedback_returns_ready_once_for_the_first_new_response(self):
        self.advance("start")
        prompt_id = self.configure(self.owner)["prompt_id"]
        self.assertEqual(self.detail(self.owner)["feedback"]["prompt_id"], prompt_id)
        prior = self.feedback(self.reader)
        self.assertIsNone(prior["ready_event_id"])
        ask = self.board.call(self.owner, f"/api/v1/tasks/{self.ticket}/needs-you", method="POST", json={
            "kind": "ask", "audience": "team", "reason": "Which sample?", "request_key": "sample",
        }).json
        code, _, error = self.board.shared_cli(
            self.owner, "wait", self.ticket, "Review the next response.", "--feedback-prompt-id", str(prompt_id),
        )
        self.assertEqual((code, error), (0, ""))
        waiting = self.detail(self.owner)["task"]
        self.assertEqual((waiting["state"], waiting["wait_kind"]), ("waiting", "feedback"))
        self.board.call(self.reader, f"/api/v1/tasks/{self.ticket}/requests/{ask['id']}/resolve",
                        method="POST", json={"answer": "Use the short sample."})
        self.assertEqual(self.feedback(self.reader), prior)
        self.feedback(self.reader, answer="Changed retry", status=409)
        self.assertEqual(self.detail(self.owner)["task"]["event_id"], waiting["event_id"])

        # Identical answer text with a fresh key is a distinct submission.
        first = self.feedback(self.reader, key="first")
        event = first["feedback"]["id"]
        self.assertEqual(first["ready_event_id"], event)
        self.assertEqual(self.feedback(self.reader, key="first"), first)
        second = self.feedback(self.reader, key="second")
        self.assertIsNone(second["ready_event_id"])
        after = self.detail(self.owner)
        ready = after["task"]
        self.assertEqual((ready["state"], ready["dri"], ready["event_id"]), ("ready", self.owner_id, event))
        self.assertEqual(ready["context"]["ticket_feedback"]["previous_event_id"], waiting["event_id"])
        self.assertEqual(after["feedback"]["responses"], [r["feedback"] for r in (second, first, prior)])
        activity = self.board.call(self.owner, f"/api/v1/tasks/{self.ticket}/activity").json["items"]
        self.assertEqual([row["id"] for row in activity if row["action"] == "resume"], [event])
        inbox = self.action(self.owner, "my-next", query_string={"project": "T"})
        self.assertEqual((inbox["work"]["key"], inbox["work"]["feedback_event"]), (self.ticket, event))

    def test_concurrent_feedback_submissions_both_survive_one_wait(self):
        self.advance("start")
        self.advance("wait", feedback_prompt_id=self.configure(self.owner)["prompt_id"])
        other, _ = self.board.login(self.app, "Blake")
        barrier = Barrier(2, timeout=10)

        def submit(client, answer):
            barrier.wait()
            return self.feedback(client, answer=answer)

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(submit, [self.reader, other], ["Keep the sample.", "Revise it."]))
        responses = self.detail(self.owner)["feedback"]["responses"]
        self.assertCountEqual(responses, [r["feedback"] for r in replies])
        self.assertCountEqual([r["ready_event_id"] for r in replies], [responses[-1]["id"], None])

    def test_feedback_wait_requires_the_owner_and_one_current_prompt(self):
        agent, _ = self.board.login(self.app, "Blake")
        self.advance("start")
        prompt_id = self.configure(self.owner)["prompt_id"]
        wait = {"id": self.ticket, "transition": "wait", "note": "Check replies.", "feedback_prompt_id": prompt_id}
        self.action(agent, "advance-task", wait, status=403)
        self.action(self.owner, "advance-task", {**wait, "attention_request_id": 1}, status=400)
        self.configure(self.owner, enabled=False)
        self.action(self.owner, "advance-task", wait, status=409)
        # Reopening with the same question must not reactivate an old selection.
        self.assertNotEqual(self.configure(self.owner)["prompt_id"], prompt_id)
        self.action(self.owner, "advance-task", wait, status=409)
        self.assertEqual(self.detail(self.owner)["task"]["state"], "in_progress")

    def test_prompt_changes_clear_only_the_current_feedback_wait(self):
        self.advance("start")
        prompt_id = self.configure(self.owner)["prompt_id"]
        self.advance("wait", feedback_prompt_id=prompt_id)
        self.assertEqual(self.configure(self.owner)["prompt_id"], prompt_id)
        self.assertEqual(self.detail(self.owner)["task"]["state"], "waiting")
        updated = self.action(self.owner, "set-ticket-feedback", {
            "id": self.ticket, "enabled": True, "question": "What should we change?",
        })
        self.assertNotEqual(updated["prompt_id"], prompt_id)
        self.assertEqual(self.detail(self.owner)["task"]["state"], "ready")
        self.advance("start")
        self.advance("wait", feedback_prompt_id=updated["prompt_id"])
        self.configure(self.owner, enabled=False)
        self.assertEqual(self.detail(self.owner)["task"]["state"], "ready")
        self.assertEqual(self.detail(self.owner)["feedback"]["responses"], [])

        self.advance("start")
        self.advance("wait", feedback_prompt_id=self.configure(self.owner)["prompt_id"])
        blocker = self.action(self.owner, "create-task", {"title": "Prepare sample", "step": "Read."})["key"]
        self.advance("wait", blocked_by=blocker)
        blocked = self.detail(self.owner)["task"]["event_id"]
        self.assertIsNone(self.feedback(self.reader)["ready_event_id"])
        self.configure(self.owner, enabled=False)
        self.assertEqual(self.detail(self.owner)["task"]["event_id"], blocked)

    def test_feedback_wait_preserves_goal_schedules(self):
        self.ticket = self.action(self.owner, "save-goal", {
            "kind": "standing", "summary": "Review the sample.",
        })["ticket"]
        self.action(self.owner, "set-goal-review-time", {"id": self.ticket, "time": "09:00"})

        def schedules():
            return self.action(self.owner, "goal-outcome", query_string={"ticket": self.ticket})["schedules"]

        before = schedules()
        self.assertTrue(before)
        self.advance("start")
        self.advance("wait", feedback_prompt_id=self.configure(self.owner)["prompt_id"])
        saved = self.feedback(self.reader)
        self.assertEqual(saved["ready_event_id"], saved["feedback"]["id"])
        self.assertEqual(schedules(), before)

    def test_completed_ticket_reopens_once_and_keeps_independent_feedback(self):
        self.assertFalse(self.detail(self.portal)["feedback"]["enabled"])
        self.configure(self.reader, status=403)
        self.feedback(self.reader, status=409)
        self.configure(self.owner)
        self.feedback(self.portal, status=401)
        self.advance("start")
        self.advance("done")
        first = self.feedback(self.reader)
        self.assertEqual(first["feedback"]["author"], self.reader_id)
        self.assertEqual(first["feedback"]["author_profile"]["name"], "Sam")
        self.assertEqual(first["feedback"]["question"], "Was this review helpful?")
        self.assertEqual(first["ready_event_id"], first["feedback"]["id"])
        self.assertEqual(self.feedback(self.reader), first)
        self.feedback(self.reader, answer="Changed retry", status=409)
        second = self.feedback(self.owner)
        self.assertIsNone(second["ready_event_id"])
        self.assertNotEqual(first["feedback"]["id"], second["feedback"]["id"])
        readback = self.detail(self.portal)
        self.assertEqual(readback["task"]["state"], "ready")
        self.assertEqual(readback["feedback"]["responses"], [second["feedback"], first["feedback"]])
        self.assertFalse(readback["feedback"]["can_submit"])
        self.configure(self.owner, enabled=False)
        self.assertEqual(self.feedback(self.reader), first)
        self.feedback(self.reader, key="after-disable", status=409)

    def test_blocking_decision_survives_feedback(self):
        self.configure(self.owner)
        self.advance("start")
        self.advance("assign-human", on=self.reader_id, options='["Continue"]', selection_mode="single")
        before = self.detail(self.reader)
        result = self.feedback(self.reader)
        self.assertIsNone(result["ready_event_id"])
        after = self.detail(self.reader)
        self.assertEqual(after["task"]["state"], "human_review")
        self.assertEqual(after["ticket_question"], before["ticket_question"])
        self.board.call(
            self.reader, f"/api/v1/tasks/{self.ticket}/decision/resolve", method="POST",
            json={"request_id": before["ticket_question"]["request_id"], "choice": "Continue"},
        )
        self.assertEqual(self.detail(self.reader)["task"]["state"], "ready")


    def test_reviewed_external_wait_keeps_its_confirmation(self):
        reviewer, reviewer_id = self.board.login(self.app, "Blake")
        self.configure(self.owner)
        self.advance("start")
        note = "Await the signed recovery evidence."
        proposal = self.action(self.owner, "propose-wait", {
            "id": self.ticket, "attempt_key": str(UUID(int=1)), "reviewer": reviewer_id,
            "wait": {"external_actor": "Operator", "note": note, "trigger": {
                "event": "Read the restored ticket", "actor": "Operator",
                "evidence": "Signed access receipt", "work_now": "Check the other case.",
            }}, "url": "https://example.test/proposal",
        })
        self.action(reviewer, "record-wait-verdict", {
            "id": self.ticket, "attempt_id": proposal["attempt_id"], "verdict": "pass",
            "note": "Verified the exact evidence requirement.", "url": "https://example.test/review",
        })
        wait = self.action(self.owner, "advance-task", {
            "id": self.ticket, "transition": "wait", "note": note, "wait_attempt_id": proposal["attempt_id"],
        })
        self.assertIsNone(self.feedback(self.reader)["ready_event_id"])
        self.assertEqual(self.detail(self.owner)["task"]["event_id"], wait["wait_event_id"])
        self.action(self.owner, "confirm-external-wait", {
            "id": self.ticket, "wait_event_id": wait["wait_event_id"], "note": "Verified signed access.",
            "url": "https://example.test/confirmed",
        })
        after = self.detail(self.owner)
        self.assertEqual(after["task"]["state"], "in_progress")
        self.assertEqual(len(after["feedback"]["responses"]), 1)

    def test_feedback_on_acknowledged_pull_review_is_ordinary_owner_work(self):
        reviewer, reviewer_id = self.board.login(self.app, "Blake")
        source = self.ticket
        pull = "https://github.com/example/board/pull/40"
        pin = {"review_pr": pull, "review_head": "a" * 40, "review_base": "b" * 40}
        self.advance("start")
        self.action(self.owner, "link-reference", {"id": source, "label": "PR", "url": pull})
        self.ticket = self.action(self.owner, "peer-ask", {
            "id": source, "transition": "manual-create", "recipient": reviewer_id, "note": "Review.", **pin,
        })["receipt"].split()[0]
        self.configure(reviewer)
        self.assertIsNone(self.feedback(self.reader, key="open")["ready_event_id"])
        self.action(reviewer, "advance-task", {"id": self.ticket, "transition": "start", "note": "Check."})
        result = {"id": self.ticket, "transition": "manual-result", "note": "Approved.",
                  "url": pull + "#pullrequestreview-1", **pin}
        self.action(reviewer, "peer-ask", result)
        self.assertIsNone(self.feedback(self.reader, key="pending")["ready_event_id"])
        ack = {"id": self.ticket, "transition": "acknowledge", "note": "Accepted."}
        self.action(self.owner, "peer-ask", ack)

        def history():
            return self.board.call(self.owner, "/api/v1/reports/request-log?project=T").json["items"][0]

        original = history()
        parent = self.board.call(self.owner, f"/api/v1/tasks/{source}").json["task"]
        before = self.detail(self.owner)["task"]
        saved = self.feedback(self.reader)
        self.assertEqual(saved["ready_event_id"], saved["feedback"]["id"])
        after = self.detail(self.owner)["task"]
        self.assertEqual((after["state"], after["dri"]), ("ready", before["dri"]))
        self.assertEqual(after["peer_request"], before["peer_request"])
        self.assertEqual(history(), original)
        self.assertNotIn("peer_request_next", self.detail(self.owner))
        inbox = self.action(self.owner, "my-next", query_string={"project": "T"})
        cues = [item for item in inbox["ranked_items"] if item["key"] == self.ticket]
        self.assertEqual([(item["kind"], item["feedback_event"]) for item in cues],
                         [("ready", saved["ready_event_id"])])
        code, output, error = self.board.shared_cli(self.owner, "next", "--project", "T")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("Feedback received", output)
        self.assertIn(f"#event-{saved['ready_event_id']}-log", output)
        self.assertEqual(after["context"]["ticket_feedback"]["previous_event_id"], before["event_id"])
        self.action(self.owner, "peer-ask", ack)
        self.assertEqual(self.detail(self.owner)["task"]["event_id"], saved["ready_event_id"])
        self.advance("start")
        self.assertEqual(self.feedback(self.reader), saved)
        self.advance("done")
        self.assertEqual(self.feedback(self.reader), saved)
        self.assertEqual(self.detail(self.owner)["task"]["state"], "done")
        self.assertEqual(history(), original)
        self.assertEqual(self.board.call(self.owner, f"/api/v1/tasks/{source}").json["task"]["event_id"],
                         parent["event_id"])
        self.feedback(self.reader, key="again")
        fresh = self.action(self.owner, "peer-ask", {
            "id": source, "transition": "manual-create", "recipient": reviewer_id, "note": "Review again.",
            **pin, "review_head": "c" * 40,
        })["receipt"].split()[0]
        self.assertNotEqual(fresh, self.ticket)
        self.assertEqual(self.detail(self.owner)["task"]["peer_request"], before["peer_request"])

    def test_linked_peer_wait_keeps_its_handback(self):
        reviewer, reviewer_id = self.board.login(self.app, "Blake")
        self.configure(self.owner)
        self.advance("start")
        peer = self.action(self.owner, "peer-ask", {
            "id": self.ticket, "transition": "create", "recipient": reviewer_id,
            "note": "Verify the fixture.", "force_delivery": True,
            "force_delivery_reason": "Deliver the fixture request.",
        })["receipt"].split()[0]
        before = self.detail(self.owner)["task"]["event_id"]
        self.assertIsNone(self.feedback(self.reader)["ready_event_id"])
        self.assertEqual(self.detail(self.owner)["task"]["event_id"], before)
        self.action(reviewer, "advance-task", {"id": peer, "transition": "start", "note": "Check the sample."})
        self.action(reviewer, "peer-ask", {"id": peer, "transition": "result", "note": "The fixture passed."})
        self.action(self.owner, "peer-ask", {"id": peer, "transition": "acknowledge", "note": "Accepted."})
        after = self.detail(self.owner)
        self.assertEqual(after["task"]["state"], "ready")
        self.assertEqual(len(after["feedback"]["responses"]), 1)
        self.ticket = peer
        self.configure(self.owner)
        self.assertIsNone(self.feedback(self.reader)["ready_event_id"])

    def test_ticket_dependency_clears_through_original_completion(self):
        self.configure(self.owner)
        self.advance("start")
        prerequisite = self.action(self.owner, "create-task", {
            "title": "Prepare the prerequisite", "step": "Check the sample.",
        })["receipt"].split()[0]
        self.advance("wait", blocked_by=prerequisite)
        before = self.detail(self.owner)["task"]["event_id"]
        self.assertIsNone(self.feedback(self.reader)["ready_event_id"])
        self.assertEqual(self.detail(self.owner)["task"]["event_id"], before)
        for transition in ("start", "done"):
            self.action(self.owner, "advance-task", {
                "id": prerequisite, "transition": transition, "note": "Check the sample.",
            })
        after = self.detail(self.owner)
        self.assertEqual(after["task"]["state"], "ready")
        self.assertEqual(len(after["feedback"]["responses"]), 1)


    def test_feedback_keeps_active_state_and_start_event(self):
        self.configure(self.owner)
        self.advance("start")
        before = self.detail(self.owner)["task"]
        saved = self.feedback(self.reader)
        self.assertIsNone(saved["ready_event_id"])
        after = self.detail(self.owner)["task"]
        self.assertEqual(after["state"], "in_progress")
        self.assertEqual(after["event_id"], before["event_id"])
        self.assertEqual(after["note"], before["note"])
        self.assertEqual(self.detail(self.owner)["feedback"]["responses"], [saved["feedback"]])
        inbox = self.action(self.owner, "my-next", query_string={"project": "T"})
        self.assertNotIn("feedback_event", inbox["work"])

    def test_only_feedback_resumes_check_ready_receipt_visibility(self):
        self.configure(self.owner)
        self.advance("start")
        self.advance("done")
        saved = self.feedback(self.reader)
        task = self.detail(self.owner)["task"]
        feedback = task["context"]["ticket_feedback"]
        deletions = tasks_feedback.activity_deletions
        with closing(self.board.connect()) as db, patch.object(deletions, "contains", wraps=deletions.contains) as check:
            for action in ("log", "add", "decide", "update"):
                self.assertEqual(tasks_feedback.ready_cue(db, {**task, "action": action}, feedback), {})
            for malformed in (
                None, "bad", [1], {}, {"other": True}, {"question": []},
                {"question": None, "previous_state": "parked", "previous_event_id": []},
            ):
                self.assertEqual(tasks_feedback.ready_cue(db, task, malformed), {})
            check.assert_not_called()
            self.assertEqual(tasks_feedback.ready_cue(db, task, feedback), {"feedback_event": saved["ready_event_id"]})
            check.assert_called_once_with(db, saved["ready_event_id"])
            check.return_value = True
            self.assertEqual(tasks_feedback.ready_cue(db, task, feedback), {})

    def test_feedback_ready_inbox_points_to_receipt_and_prior_park(self):
        self.configure(self.owner)
        until = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(timespec="seconds")
        self.advance("park", defer_until=until)
        before = self.detail(self.owner)["task"]
        saved = self.feedback(self.reader)
        after = self.detail(self.owner)["task"]
        self.assertEqual(after["state"], "ready")
        self.assertIn(before["note"], after["note"])
        self.assertEqual(after["context"]["ticket_feedback"]["previous_event_id"], before["event_id"])
        self.assertEqual(saved["feedback"]["answer"], "Use the simpler sample.")
        self.assertEqual(self.feedback(self.reader), saved)
        inbox = self.action(self.owner, "my-next", query_string={"project": "T"})
        self.assertEqual(inbox["work"]["feedback_event"], saved["ready_event_id"])
        self.assertEqual(inbox["work"]["key"], self.ticket)
        self.assertEqual(inbox["work"]["feedback_previous_park_reason"], before["note"])
        prompt = self.action(self.owner, "field-guidance")["prompts"]["end-task"]["prompt"]
        closeout = " ".join(prompt.split())
        self.assertIn("Send the author an FYI on the original record", closeout)
        self.assertIn("Edit only your own pending FYI to the same author", closeout)
        self.assertIn("recheck after acknowledgment", closeout)
        self.assertIn("Verify the saved recipient, message and link", closeout)
        self.assertEqual(self.action(self.owner, "my-sent-requests", query_string={"id": self.ticket})["items"], [])

    def test_human_feedback_rechecks_each_receipt_without_changing_active_work(self):
        options = {"project": "T", "timed_ask_rechecks": "true", "feedback_rechecks": "true"}
        now = "2030-04-01T18:00:00Z"

        def due():
            inbox = self.action(self.owner, "my-next", query_string=options)
            self.assertEqual(inbox["work"]["kind"], "in_progress")
            return [item["recheck"] for item in inbox["ranked_items"] if "recheck" in item]

        with patch("tasks_core.timestamp", side_effect=lambda: now):
            self.configure(self.owner)
            self.advance("start")
            first = self.feedback(self.reader)
            second = self.feedback(self.reader, key="another", answer="Keep the source link.")
            reviewer, _ = self.board.login(self.app, "Blake")
            self.feedback(reviewer, key="agent")
            self.assertEqual(self.feedback(self.reader), first)
            self.assertNotIn("recheck", str(self.action(self.owner, "my-next", query_string={
                "project": "T", "timed_ask_rechecks": "true",
            })["ranked_items"]))
            items = due()
            ids = [first["feedback"]["id"], second["feedback"]["id"]]
            self.assertEqual([item["request_id"] for item in items], ids)
            self.assertEqual([item["remind_on"] for item in items], [now, now])
            for item, identifier in zip(items, ids, strict=True):
                self.assertEqual(item["kind"], "feedback")
                self.assertTrue(item["source_url"].endswith(f"/#event-{identifier}-log"))
            self.assertEqual(items[0]["question"], first["feedback"]["answer"])
            first_key, second_key = [item["cue_key"] for item in items]
            self.action(reviewer, "acknowledge-ask-recheck", {"cue_key": first_key}, status=404)
            postponed = self.action(self.owner, "defer-ask-recheck", {"cue_key": first_key, "minutes": 5})
            self.assertEqual([item["cue_key"] for item in due()], [second_key])
            for _ in range(2):
                self.action(self.owner, "acknowledge-ask-recheck", {"cue_key": second_key})
            self.assertEqual(due(), [])
            now = postponed["deferred_until"]
            self.assertEqual([item["cue_key"] for item in due()], [first_key])
            self.action(self.owner, "acknowledge-ask-recheck", {"cue_key": first_key})
            self.assertEqual(self.feedback(self.reader), first)
            self.assertEqual(due(), [])
