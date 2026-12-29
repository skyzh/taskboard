"""Check the ordered direct Inbox snapshot with disposable signed work."""

from contextlib import closing
import re
from unittest.mock import patch

from taskboard_server.inbox_batch import select_batch_members
from taskboard_server.inbox_wake import GUIDANCE, InboxWakeItem, inbox_event_summary, inbox_wake_items
from tasks_queries import BoardQueries
from tasks_storage import read
from test_tasks_idle_offer import SignedBoard
import test_tasks_service as service


BOARD = service.ORIGIN + service.BASE
NOW = "2030-04-01T19:00:00Z"


class InboxWakeTest(service.BackendTestCase):
    def setUp(self):
        self.fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        admin = self.fixture.provider.people["Sam"]["sub"]
        app = self.fixture.app(portal_reader=True, project_admin_subject=admin)
        avery, self.avery_id = self.fixture.login(app, "Avery")
        blake, _ = self.fixture.login(app, "Blake")
        self.sam, self.sam_id = self.fixture.login(app, "Sam")
        self.avery = SignedBoard(self.fixture, avery)
        self.blake = SignedBoard(self.fixture, blake)
        self.enterContext(patch("tasks_core.timestamp", return_value=NOW))

    def add(self, board, project="T"):
        return board.invoke("create-task", {
            "project": project, "title": "Private fictional handoff", "step": "Read the sample.",
        }, write=True)["receipt"].split()[0]

    def advance(self, board, ticket, transition, **fields):
        board.invoke("advance-task", {
            "id": ticket, "transition": transition, "note": "Check the sample.", **fields,
        }, write=True)

    def snapshot(self, project=None):
        with closing(self.fixture.connect(write_existing=False)) as db, read(db):
            board = BoardQueries(db, BOARD, principal=self.avery_id)
            return inbox_wake_items(board, self.avery_id, project=project, wake_at=NOW)

    def signed_head(self):
        return self.avery.invoke("my-inbox-wake", {"scope": "all", "include_occurrences": "true"})

    def test_app_delivery_prompt_validation_and_project_inheritance(self):
        self.fixture.cli("register-project", "T", "Taskboard", "--dri", self.sam_id)
        self.fixture.cli("register-project", "OPS", "Fixture operations", "--dri", self.sam_id)
        path = "/api/v1/projects/T/field-guidance"
        payload = {"prompt": "app-delivery", "guidance": "Verify the signed sample.\nCheck Inbox."}
        self.fixture.call(self.avery.client, path, method="PUT", json=payload, status=403)
        for bad in ("See https://example.test", "Open [the fixture](/fixtures).", "😀" * 601):
            self.fixture.call(self.sam, path, method="PUT", json={**payload, "guidance": bad}, status=400)
        saved = self.fixture.call(self.sam, path, method="PUT", json=payload).json["prompts"]["app-delivery"]
        self.assertEqual(saved, {"source": "project", "prompt": payload["guidance"], "max_length": 1200})
        custom = {
            "app-delivery": payload["guidance"],
            "stalled-follow-up": "Recheck the local prerequisite before resuming.",
            "worker-handoff": "Read the local worker's exact verification report.",
        }
        for name, guidance in custom.items():
            self.fixture.call(self.sam, path, method="PUT", json={"prompt": name, "guidance": guidance})
        project_prompts = self.avery.invoke("field-guidance", {"project": "T"})["prompts"]
        inherited = self.avery.invoke("field-guidance", {"project": "OPS"})["prompts"]
        for name, guidance in custom.items():
            self.assertEqual((project_prompts[name]["prompt"], project_prompts[name]["source"]), (guidance, "project"))
            self.assertEqual(inherited[name]["source"], "default")
        self.assertEqual(inherited["app-delivery"]["prompt"], GUIDANCE)
        self.assertIn("acknowledge the exact cue", inherited["stalled-follow-up"]["prompt"])
        self.assertIn("read the saved run before retrying", inherited["worker-handoff"]["prompt"])
        self.assertIn("The child ticket owner records the outcome", inherited["worker-handoff"]["prompt"])
        reset = self.fixture.call(self.sam, path, method="PUT", json={**payload, "guidance": None}).json
        self.assertEqual(reset["prompts"]["app-delivery"]["prompt"], GUIDANCE)
        samples = (InboxWakeItem("ready", "T-1", "ready:1"),)
        summary = inbox_event_summary(samples)
        self.assertIn("priority, urgency and age", summary)
        self.assertIn("launch independent parts in parallel with subagents", summary)
        self.assertIn("explicit plan-only request", summary)
        self.assertIn("approved plan through implementation and verification", summary)
        self.assertIn("relevant private instructions", summary)
        self.assertIn("Record signed Worker Start and Report or attribute the runtime child's report", summary)
        self.assertIn("Record why substantial work stays direct", summary)
        self.assertIn("against the existing entry with exact source Activity", summary)
        self.assertIn("The child ticket owner records the result and closes it", summary)
        self.assertTrue(summary.endswith("Recheck signed Inbox after each outcome until actionable work is clear."))
        self.assertLessEqual(len(summary.encode("utf-16-le")) // 2, 2000)
        self.assertEqual(inbox_event_summary(samples, guidance="😀" * 601), inbox_event_summary(samples))

    def test_resolved_wait_rebinds_after_blocker_reopens_and_rejects_old_confirmation(self):
        blocker = self.add(self.blake)
        self.advance(self.blake, blocker, "start")
        self.advance(self.blake, blocker, "done")
        waiting = self.add(self.avery)
        self.advance(self.avery, waiting, "start")
        self.advance(self.avery, waiting, "wait", blocked_by=blocker)
        wait = self.fixture.task_event(self.avery.client, waiting)["event"]
        first_done = self.fixture.task_event(self.blake.client, blocker)["event"]

        def cue():
            item, = self.snapshot()
            self.assertEqual((item.kind, item.ticket, item.source_event, item.wait_event, item.blocker_ticket),
                             ("resolved-wait", waiting, wait, wait, blocker))
            result = self.signed_head()["work"]
            self.assertEqual((result["kind"], result["wait_event"], result["blocker_event"], result["blocker_ticket"]),
                             ("resolved-wait", wait, item.blocker_event, blocker))
            summary = inbox_event_summary((item,), project="T")
            self.assertIn(f"{blocker} finished. Confirm the blocker and resume in signed Inbox.", summary)
            self.assertNotIn("://", summary)
            return item

        old = cue()
        self.assertEqual(old.key, f"resolved-wait:{wait}:{first_done}")
        self.blake.invoke("change-ownership", {"id": blocker, "action": "reopen", "reason": "Recheck the fixture."},
                          write=True)
        self.assertEqual(self.snapshot(), ())
        proof = {"id": waiting, "wait_event": wait, "blocker_event": first_done, "note": "Verified completion."}
        self.fixture.action(self.avery.client, "confirm-blocker", proof, status=409)
        self.advance(self.blake, blocker, "start")
        # Preserve a still-Waiting legacy record for the signed confirmation path.
        with patch("tasks_core.live_board_url", return_value=None):
            self.advance(self.blake, blocker, "done")
        second_done = self.fixture.task_event(self.blake.client, blocker)["event"]
        new = cue()
        self.assertEqual(new.key, f"resolved-wait:{wait}:{second_done}")
        self.assertNotEqual(new.key, old.key)
        self.fixture.action(self.avery.client, "confirm-blocker", proof, status=409)
        signed = self.avery.invoke("my-next", {"scope": "all", "for_wake": "true"})
        self.assertIn(f"--blocker-event {second_done}", signed["next_step"])
        code, output, errors = self.fixture.shared_cli(
            self.avery.client, "confirm-blocker", waiting, str(wait), "Verified the new completion.",
            "--blocker-event", str(second_done),
        )
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("Blocker confirmed", output)
        ready = self.avery.invoke("task", {"id": waiting})["task"]
        self.assertEqual(ready["state"], "ready")
        self.assertTrue(ready["links"][0]["url"].endswith(f"/#event-{second_done}-log"))
        self.advance(self.avery, waiting, "start")
        self.assertEqual(self.avery.invoke("task", {"id": waiting})["task"]["state"], "in_progress")

    def test_mixed_order_preserves_signed_head_visibility_and_worker_pauses(self):
        first = self.add(self.avery)
        self.fixture.cli("register-project", "OPS", "Fixture operations", "--dri", self.avery_id)
        high = self.add(self.avery, "OPS")
        for ticket in (high, running := self.add(self.avery)):
            self.avery.invoke("set-priority", {"id": ticket, "priority": "high"}, write=True)
        run = self.avery.invoke("delegate", {
            "id": running, "worker": self.avery_id, "role": "build", "brief": "Check the sample.",
        }, write=True)["receipt"].split()[0]
        self.avery.invoke("worker-handoff", {"run": run, "transition": "start", "handle": "fixture-worker",
                                           "subagent": True}, write=True)

        review = self.add(self.blake)
        review_run = self.blake.invoke("delegate", {
            "id": review, "worker": self.avery_id, "role": "review", "brief": "Review the sample.",
        }, write=True)["receipt"].split()[0]
        paused = self.add(self.avery)
        self.advance(self.avery, paused, "start")
        self.avery.invoke("set-cue-pause", {
            "id": paused, "kind": "stalled", "reason": "The fixture worker is checking it.",
            "minutes": "10",
        }, write=True)
        self.fixture.call(self.sam, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted fixture", "visibility": "ring1",
        })
        self.fixture.call(self.sam, "/api/v1/projects/LAB/ring1", method="PUT", json={
            "principal": self.avery_id, "allowed": True,
        })
        restricted = self.add(self.avery, "LAB")
        self.assertEqual([item.ticket for item in self.snapshot("LAB")], [restricted])
        self.fixture.call(self.sam, "/api/v1/projects/LAB/ring1", method="PUT", json={
            "principal": self.avery_id, "allowed": False,
        })

        items = self.snapshot()
        self.assertEqual([(item.kind, item.ticket) for item in items],
                         [("ready", high), ("ready", first), ("review", review)])
        lead = self.signed_head()["work"]
        self.assertEqual((items[0].ticket, items[0].source_event), (lead["key"], lead["source_event"]))
        self.assertEqual(items[-1].key, "review:" + review_run.removeprefix("W-"))
        self.assertIsNone(items[-1].source_event)
        self.assertEqual([item.ticket for item in self.snapshot("T")], [first, review])
        summary = inbox_event_summary(items)
        self.assertTrue(summary.startswith("Taskboard notification · 3 items."))
        self.assertLess(summary.index(high), summary.index(first))
        self.assertNotIn("Private fictional handoff", summary)
        self.assertIn(GUIDANCE, summary)
        self.assertTrue(summary.endswith(GUIDANCE))
        self.advance(self.avery, high, "start")
        changed = self.snapshot()
        self.assertEqual([(item.kind, item.ticket) for item in changed],
                         [("ready", first), ("review", review), ("in_progress", high)])
        self.assertNotEqual(changed[-1].source_event, items[0].source_event)

    def test_report_checkpoint_requiring_the_same_collection_counts_once(self):
        ticket = self.add(self.avery)
        self.advance(self.avery, ticket, "start")
        run = self.avery.invoke("delegate", {
            "id": ticket, "worker": self.avery_id, "role": "build", "brief": "Check the sample.",
        }, write=True)["receipt"].split()[0]
        self.avery.invoke("worker-handoff", {
            "run": run, "transition": "start", "handle": "fixture-worker", "subagent": True,
        }, write=True)
        self.avery.invoke("worker-check", {"run": run, "mode": "report"}, write=True)
        self.avery.invoke("worker-handoff", {
            "run": run, "transition": "report", "result": "completed", "note": "The sample is ready.",
        }, write=True)

        self.assertEqual(self.signed_head()["work"]["kind"], "report")
        items = self.snapshot("T")
        reports = [item for item in items if item.kind in ("report", "worker_checkpoint")]
        self.assertEqual([(item.kind, item.ticket) for item in reports], [("report", ticket)])
        summary = inbox_event_summary(items, project="T")
        self.assertTrue(summary.startswith(f"Taskboard notification · T · {len(items)} items."))
        with self.assertRaisesRegex(ValueError, "enrolled project"):
            inbox_event_summary(items, project="OPS")

    def test_due_asks_preserve_head_and_goals_follow_the_same_signed_order(self):
        self.avery.invoke("save-goal", {"kind": "dated", "summary": "Private goal", "deadline": "2030-04-10"},
                          write=True)
        self.avery.invoke("set-goal-review-time", {"id": "T-1", "time": "09:00"}, write=True)
        self.advance(self.avery, "T-1", "start")
        ask_keys = []
        for _ in range(2):
            ticket = self.add(self.avery)
            self.advance(self.avery, ticket, "park", review_after="2030-04-02")
            ask = self.avery.invoke("raise-attention", {"intent": "fyi", "id": ticket, "recipient": self.sam_id,
                                                       "reason": "Private question."}, write=True)["id"]
            self.fixture.call(self.sam, f"/api/v1/notifications/requests/{ask}/reminder", method="PUT",
                              json={"date": "2030-04-01"})
            ask_keys.append(f"attention:{ask}:2030-04-01")
        work = self.signed_head()["work"]
        self.assertEqual((work["kind"], work["key"]), ("in_progress", "T-1"))
        goals = [("goal_review", "review:T-1:2030-04-01"), ("goal_explore", "explore:T-1:2030-04-01")]
        self.assertEqual([(item.kind, item.key) for item in self.snapshot()],
                         [("in_progress", f"in_progress:{work['source_event']}"), *goals])
        self.avery.invoke("acknowledge-stalled-cue", {"id": "T-1", "event": str(work["source_event"])},
                          write=True)
        self.assertEqual(self.signed_head()["ask_recheck"]["cue_key"], ask_keys[0])
        self.assertEqual([(item.kind, item.key) for item in self.snapshot()],
                         [("ask_recheck", key) for key in ask_keys] + goals)
        for key in ask_keys:
            self.avery.invoke("acknowledge-ask-recheck", {"cue_key": key}, write=True)
        items = self.snapshot()
        self.assertEqual([item.kind for item in items], ["goal_review", "goal_explore"])
        self.assertEqual([item.key for item in items], [row["key"] for row in self.signed_head()["goal_candidates"]])
        self.assertIn("T-1 (Review), T-1 (Explore)", inbox_event_summary(items))

    def test_unanswered_question_review_is_private_and_survives_a_ready_ticket(self):
        ticket = self.add(self.avery)
        first = "2030-04-01T20:00:00Z"
        following = "2030-04-01T22:00:00Z"
        send = {"id": ticket, "recipient": self.sam_id, "intent": "ask", "options": '["CSV","JSON"]',
                "reason": "Private format question", "request_key": "choose-format", "review_at": first}
        number = self.avery.invoke("raise-attention", send, write=True)["id"]
        cue = f"question_review:{number}:{first}"
        params = {"cue_key": cue, "evidence": "The export is still pending.", "at": following}
        filters = {"timed_ask_rechecks": "true", "feedback_rechecks": "true"}

        def batch(observed=()):
            with closing(self.fixture.connect(write_existing=False)) as db, read(db):
                members, *_ = select_batch_members(
                    db, BOARD, self.avery_id, "T", first, observed=lambda kind, key: key in observed,
                    allows_ready=lambda _: False, lane="quiet",
                )
                return [member.key for member in members]

        self.assertFalse(any(item.key == cue for item in self.snapshot()))
        with patch("tasks_core.timestamp", return_value=first):
            self.assertEqual(self.avery.invoke("raise-attention", send, write=True)["id"], number)
            for _ in range(2):
                ranked = self.avery.invoke("my-next", filters)["ranked_items"]
                self.assertEqual([item["recheck"]["cue_key"] for item in ranked if "recheck" in item], [cue])
                self.assertTrue(any(item["kind"] == "ready" for item in ranked))
                self.assertEqual(batch(), [cue])
                self.assertEqual(batch([cue]), [])
            self.assertEqual(self.blake.invoke("my-requested-asks", {"cue_key": cue})["items"], [])
            self.fixture.action(self.blake.client, "review-request", params, status=404)
            self.fixture.action(self.avery.client, "review-request", {**params, "at": first}, status=400)
            self.avery.invoke("review-request", params, write=True)
            self.fixture.action(self.avery.client, "review-request", params, status=404)
            self.assertEqual(batch(), [])
            request, = self.avery.invoke("my-requested-asks")["items"]
            self.assertEqual(request["review_at"], following)
            self.assertEqual(self.avery.invoke("task", {"id": ticket})["task"]["state"], "ready")
        with patch("tasks_core.timestamp", return_value=following):
            self.avery.invoke("cancel-attention", {"id": ticket, "request_id": number,
                                                  "review_evidence": "The export was canceled."}, write=True)
            self.assertEqual(self.avery.invoke("my-requested-asks")["items"], [])
            self.assertEqual(self.avery.invoke("task", {"id": ticket})["task"]["state"], "ready")

    def test_batch_sends_due_ask_after_ready_start_when_no_ordinary_member_can_be_sent(self):
        source = self.add(self.avery)
        self.advance(self.avery, source, "park", review_after="2030-04-02")
        request = self.avery.invoke("raise-attention", {
            "id": source, "intent": "ask", "recipient": self.sam_id, "reason": "Which format?",
            "options": '["CSV","JSON"]',
        }, write=True)["id"]
        self.fixture.call(self.sam, f"/api/v1/notifications/requests/{request}/reminder", method="PUT",
                          json={"at": NOW})
        ready = self.add(self.avery)
        cue_key = f"attention:{request}:{NOW}"
        first_tick = "2030-04-01T19:00:30Z"

        def batch(at, *, observed=(), lane=None):
            with closing(self.fixture.connect(write_existing=False)) as db, read(db):
                members, *_ = select_batch_members(
                    db, BOARD, self.avery_id, "T", at, observed=lambda kind, key: (kind, key) in observed,
                    allows_ready=lambda _: True, lane=lane,
                )
            return [(member.kind, member.key) for member in members]

        with patch("tasks_core.timestamp", return_value=first_tick):
            for lane in (None, "quiet"):
                selected = batch(first_tick, lane=lane)
                self.assertEqual([kind for kind, _ in selected], ["ready"])
                self.assertEqual(batch(first_tick, observed=selected, lane=lane), [("ask_recheck", cue_key)])
            self.advance(self.avery, ready, "start")
            self.assertEqual(self.signed_head()["work"]["kind"], "in_progress")
            for lane in (None, "quiet"):
                selected = batch(first_tick, lane=lane)
                self.assertEqual(selected, [("ask_recheck", cue_key)])
                self.assertEqual(batch(first_tick, observed=selected, lane=lane), [])

    def test_batch_distinguishes_a_reminder_and_explore_for_the_same_goal(self):
        self.avery.invoke("save-goal", {
            "kind": "standing", "summary": "Check the signed fixture", "keep_exploring": True,
        }, write=True)
        self.avery.invoke("set-goal-review-time", {"id": "T-1", "time": "17:00"}, write=True)
        due = "2030-04-01T18:59:00Z"
        with patch("tasks_core.timestamp", return_value="2030-04-01T18:58:00Z"):
            self.advance(self.avery, "T-1", "remind", defer_until=due)

        with closing(self.fixture.connect(write_existing=False)) as db, read(db):
            members, items, *_ = select_batch_members(
                db, BOARD, self.avery_id, None, NOW, observed=lambda *_: False, allows_ready=lambda _: True,
            )
        expected = [("goal_timed", f"timed:T-1:{due}"), ("goal_explore", "explore:T-1:2030-04-01")]
        self.assertEqual([(member.kind, member.key) for member in members], expected)
        self.assertEqual([row["key"] for row in self.signed_head()["goal_candidates"]], [key for _, key in expected])
        summary = inbox_event_summary(items)
        self.assertTrue(summary.startswith("Taskboard notification · 2 items. "))
        self.assertIn("T-1 — Check the signed fixture (Reminder), T-1 — Check the signed fixture (Explore)", summary)
        with patch("taskboard_server.inbox_wake._MAX_SUMMARY", len(summary.encode("utf-16-le")) // 2 - 1):
            self.assertIn("T-1 (Reminder), T-1 (Explore)", inbox_event_summary(items))

    def test_ready_preview_falls_back_when_full_guidance_and_exact_refs_exceed_limit(self):
        tickets = tuple(f"PROJECT8-{2**63 - 1 - index}" for index in range(10))
        items = tuple(
            InboxWakeItem(
                "ready", tickets[index], f"ready:{index + 101}:{index + 201}:{index + 301}",
                source_event=index + 101, title="🚀" * 72, wait_event=index + 201,
                blocker_event=index + 301, blocker_ticket=tickets[index + 3], checklist_blocker=True,
            )
            for index in range(3)
        )
        refs = tuple(
            (item.ticket, f"taskboard-inbox-{'a' * 64}:{index:06d}")
            for index, item in enumerate(items)
        )

        stalled_context = {"tickets": list(tickets[7:]), "more": True}
        summary = inbox_event_summary(items[:2], project="PROJECT8", ready_refs=refs[:2],
                                      stalled_context=stalled_context, board_url=BOARD)
        self.assertLessEqual(len(summary.encode("utf-16-le")) // 2, 2000)
        self.assertIn(GUIDANCE, summary)
        self.assertIn("Stalled In progress:", summary)
        self.assertEqual(summary.count("met the checklist prerequisite"), 2)
        for ticket, reference in refs[:2]:
            self.assertIn(f"{ticket} `{reference}`", summary)

        for context in (None, stalled_context):
            with self.subTest(stalled=bool(context)):
                short = inbox_event_summary(items, project="PROJECT8", ready_refs=refs,
                                            stalled_context=context, board_url=BOARD)
                self.assertEqual(short, f"Taskboard notification · PROJECT8 · 3 items. "
                                        f"Open the full queue in signed Taskboard Inbox. {BOARD.rstrip('/')}/inbox")

    def test_ready_pages_and_utf16_limit_keep_exact_count_and_ordered_prefix(self):
        tickets = [self.add(self.avery) for _ in range(105)]
        expected_order = list(reversed(tickets))
        items = self.snapshot()
        self.assertEqual([item.ticket for item in items], expected_order)
        self.assertTrue(all(item.key == f"ready:{item.source_event}" for item in items))
        summary = inbox_event_summary(items)
        self.assertLessEqual(len(summary.encode("utf-16-le")) // 2, 2000)
        self.assertTrue(summary.startswith("Taskboard notification · 105 items."))
        shown = re.findall(r"\bT-\d+\b", summary)
        self.assertEqual(len(shown), 3)
        self.assertEqual(shown, expected_order[:3])
        self.assertIn(", and more.", summary)
        self.assertNotIn(", and more.", inbox_event_summary(items[:3]))
        self.assertNotIn("://", summary)

    def test_large_wake_keeps_configured_guidance_and_exact_ready_references(self):
        tickets = tuple(f"PROJECT8-{9223372036854775807 - offset}" for offset in range(3))
        items = tuple(InboxWakeItem("ready", ticket, f"ready:{index}", title="🚀" * 72)
                      for index, ticket in enumerate(tickets, 1))
        refs = tuple((ticket, f"taskboard-inbox-{'a' * 64}:{index:06d}") for index, ticket in enumerate(tickets))
        guidance = "x" * 1200
        summary = inbox_event_summary(items, project="PROJECT8", guidance=guidance, ready_refs=refs,
                                      stalled_context={"tickets": list(tickets), "more": True})
        self.assertLessEqual(len(summary.encode("utf-16-le")) // 2, 2000)
        self.assertIn(guidance, summary)
        self.assertIn("Full queue in signed Inbox.", summary)
        self.assertTrue(all(reference in summary for _, reference in refs))
        self.assertIn("Stalled In progress:", summary)

    def test_summary_normalizes_and_shortens_titles_without_url_tokens(self):
        item = InboxWakeItem(
            "ready", "T-1", "ready:1", 1,
            "  Verify\tresults\n https://example.test/a [link](ftp://example.test/b) www.example.test c.example.test " + "🚀" * 100,
        )
        summary = inbox_event_summary((item,))
        self.assertIn("T-1 — Verify results " + "🚀" * 56 + "…", summary)
        self.assertNotIn("example.test", summary)
        self.assertNotIn("://", summary)
        self.assertNotIn("ready:1", summary)
        with self.assertRaises(ValueError):
            inbox_event_summary((InboxWakeItem("ready", "T-1", "ready: private text"),))
        with self.assertRaises(ValueError):
            inbox_event_summary(())

    def test_ready_feedback_preview_links_only_the_feedback_event(self):
        reason = "Wait for the export."
        works = [
            {"kind": "ready", "key": "T-1", "source_event": 18, "feedback_event": 17, "note": "Private feedback text",
             "feedback_previous_park_reason": f"{reason}\nhttps://sample.test/park " + "x" * 140},
            {"kind": "ready", "key": "T-2", "source_event": 19},
        ]
        with patch.object(BoardQueries, "mixed_inbox_work", return_value=(works, [])):
            items = self.snapshot()
        self.assertEqual([(item.key, item.source_event) for item in items], [("ready:18", 18), ("ready:19", 19)])
        summary = inbox_event_summary(items, project="T", board_url=BOARD + "/")
        link = f"[Feedback received]({BOARD}/activity/events/17)"
        bounded_reason = f"{reason} " + "x" * (118 - len(reason)) + "…"
        self.assertIn(f"T-1 ({link}) (Previously Parked: {bounded_reason}), T-2.", summary)
        self.assertNotIn("/activity/events/18", summary)
        self.assertNotIn("Private feedback text", summary)
        self.assertNotIn("sample.test", summary)
        self.assertNotIn("Feedback received", inbox_event_summary(items, project="T"))
        compact = summary.replace(f" (Previously Parked: {bounded_reason})", "")
        with patch("taskboard_server.inbox_wake._MAX_SUMMARY", len(compact.encode("utf-16-le")) // 2):
            self.assertEqual(inbox_event_summary(items, project="T", board_url=BOARD), compact)

    def test_feedback_recheck_preview_links_without_exposing_the_response(self):
        works = [
            {"kind": "ask_recheck", "key": "T-1", "wake_key": "feedback:21", "source_event": None,
             "feedback_recheck_event": 21, "due_at": NOW, "note": "Private response"},
            {"kind": "ask_recheck", "key": "T-2", "wake_key": "ask:22", "source_event": None},
        ]
        with patch.object(BoardQueries, "mixed_inbox_work", return_value=(works, [])):
            items = self.snapshot()
        self.assertEqual([(item.key, item.source_event, item.due_at) for item in items],
                         [("feedback:21", None, NOW), ("ask:22", None, None)])
        summary = inbox_event_summary(items, project="T", board_url=BOARD)
        self.assertIn(f"T-1 ([Feedback recheck due]({BOARD}/activity/events/21)), T-2.", summary)
        self.assertNotIn("Private response", summary)
        self.assertNotIn("Feedback received", summary)
        self.assertNotIn("Feedback recheck due", inbox_event_summary(items, project="T"))

    def test_summary_budget_counts_utf16_units_at_transport_boundary(self):
        items = tuple(InboxWakeItem("ready", f"T-{index}", f"ready:{index}",
                                    title="🚀" * 72, blocker_ticket=f"T-{index + 3}", checklist_blocker=True)
                      for index in range(1, 4))
        refs = tuple((item.ticket, f"taskboard-inbox-{'a' * 64}:{position:06d}")
                     for position, item in enumerate(items))
        prefix = inbox_event_summary(items, ready_refs=refs, guidance="x").removesuffix("x")
        room = 2000 - len(prefix.encode("utf-16-le")) // 2
        prompt = "雲" * (room - 2) + "🚀"
        expected = prefix + prompt
        self.assertEqual(len(expected.encode("utf-16-le")) // 2, 2000)
        self.assertEqual(inbox_event_summary(items, ready_refs=refs, guidance=prompt), expected)

        shortened = inbox_event_summary(items, ready_refs=refs, guidance=prompt + "x")
        self.assertLessEqual(len(shortened.encode("utf-16-le")) // 2, 2000)
        self.assertTrue(shortened.endswith(prompt + "x"))
        self.assertNotIn("🚀" * 72, shortened)
        self.assertTrue(all(reference in shortened for _, reference in refs))
