"""Replay server-ranked ticket cues with signed disposable identities."""

from argparse import Namespace
from contextlib import closing
from datetime import datetime, timedelta
import json
from unittest.mock import patch

from taskboard_server.inbox_batch import select_batch_members
from taskboard_server.inbox_wake import inbox_event_summary, inbox_wake_items
from tasks_core import change_task
from tasks_projects import resolve
from tasks_queries import BoardQueries
from tasks_storage import write
import test_tasks_service as fixtures


class VirtualTicketCueTest(fixtures.BackendTestCase):
    def test_idle_wait_review_tracks_the_exact_parked_prerequisite(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app()
        avery, avery_id = board.login(app, "Avery")
        blake, _ = board.login(app, "Blake")

        def create(client, title):
            result = board.action(client, "create-task", {"title": title, "step": "Read the fixture."})
            return result["receipt"].split()[0]

        def advance(client, ticket, transition, **fields):
            return board.action(client, "advance-task", {
                "id": ticket, "transition": transition, "note": "Review the fixture.", **fields,
            })

        at = "2026-11-29T03:00:00Z"

        def wake_items():
            with closing(board.connect()) as connection:
                queries = BoardQueries(connection, "https://example.test/tasks", principal=avery_id)
                return inbox_wake_items(queries, avery_id, project=None, wake_at=at)

        with patch("tasks_core.timestamp", return_value=at):
            blocker = create(blake, "Sample blocker")
            advance(blake, blocker, "park", defer_until="2026-11-29T05:00:00Z")
            waiting = create(avery, "Prepare the sample")
            advance(avery, waiting, "start")
            advance(avery, waiting, "wait", blocked_by=blocker)
            self.assertEqual(wake_items(), ())
            self.assertNotIn("wait_review", board.action(avery, "my-next"))
            # A later park is a change even within the same clock second.
            advance(blake, blocker, "park", defer_until="2026-11-29T05:30:00Z")
            with patch.object(BoardQueries, "mixed_inbox_work", autospec=True,
                              side_effect=BoardQueries.mixed_inbox_work) as rank:
                inbox = board.action(avery, "my-next")
                self.assertEqual(rank.call_count, 1)
            self.assertEqual(inbox["work"]["key"], waiting)
            self.assertEqual([row["key"] for row in inbox["ranked_items"]], [waiting])
            delivery = board.action(avery, "my-next", query_string={"for_wake": "true"})
            self.assertEqual(delivery["work"], inbox["work"])
            self.assertNotIn("ranked_items", delivery)
            candidate, = inbox["wait_review"]
            item, = wake_items()
            self.assertEqual((item.kind, item.ticket, item.key), ("wait-review", waiting, candidate["cue_key"]))
            self.assertFalse(candidate["may_resume"])
            self.assertNotIn(" --review-wait ", inbox["next_step"])
            self.assertIn(item.key, inbox["next_step"])
            self.assertIn("Review what can proceed now", inbox_event_summary((item,)))

            ordinary = create(avery, "Independent work")
            self.assertEqual(board.action(avery, "my-next")["ranked_items"][0]["key"], ordinary)
            self.assertEqual([(row.kind, row.ticket) for row in wake_items()], [("ready", ordinary)])
            advance(avery, ordinary, "start")
            advance(avery, ordinary, "done")

            disposition = {"id": waiting, "wait_review_key": item.key, "note": "The sample result is still needed."}
            board.action(blake, "record-checkpoint", disposition, status=403)
            code, output, errors = board.shared_cli(avery, "log", waiting, disposition["note"], "--checkpoint",
                                                   "--wait-review-key", item.key)
            self.assertEqual((code, errors), (0, ""))
            self.assertIn("Checkpoint", output)
            retry = board.action(avery, "record-checkpoint", disposition)
            self.assertIn("already recorded", retry["receipt"])
            self.assertEqual(board.action(avery, "task", query_string={"id": waiting})["task"]["state"], "waiting")
            self.assertEqual(wake_items(), ())

            advance(blake, blocker, "park", defer_until="2026-11-29T06:00:00Z")
            changed, = wake_items()
            self.assertNotEqual(changed.key, item.key)
            self.assertEqual(changed.source_event, item.source_event)
            board.action(avery, "record-checkpoint", disposition, status=409)

            advance(blake, blocker, "unpark")
            advance(blake, blocker, "start")
            advance(blake, blocker, "done")
            released, = wake_items()
            self.assertEqual((released.kind, released.ticket), ("ready", waiting))

    def test_unbound_wait_keeps_early_review_then_repeats_on_its_own_schedule(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app()
        avery, owner = board.login(app, "Avery")
        blake, blake_id = board.login(app, "Blake")

        def create(client, title):
            result = board.action(client, "create-task", {"title": title, "step": "Read the fixture."})
            return result["receipt"].split()[0]

        def advance(client, ticket, transition, **fields):
            return board.action(client, "advance-task", {
                "id": ticket, "transition": transition, "note": "Review the fixture.", **fields,
            })

        def wakes(at, observed=()):
            with closing(board.connect()) as db:
                _, items, _, _, _ = select_batch_members(
                    db, "https://example.test/tasks", owner, "T", at,
                    observed=lambda kind, key: (kind, key) in observed, allows_ready=lambda event: True,
                )
                return items

        def review(ticket, key, *, status=200):
            return board.action(avery, "record-checkpoint", {
                "id": ticket, "wait_review_key": key, "note": "The blocker is still open.",
            }, status=status)

        start = "2026-11-29T00:00:00Z"
        with patch("tasks_core.timestamp", return_value=start):
            waiting = create(avery, "Wait for an unspecified result")
            board.seed_legacy_wait(waiting, owner, "Some input", "Review the result when it arrives.")
            blocker = create(blake, "Bound prerequisite")
            advance(blake, blocker, "start")
            linked = create(avery, "Wait for the exact prerequisite")
            advance(avery, linked, "start")
            advance(avery, linked, "wait", blocked_by=blocker)
            timed = create(avery, "Wait for the scheduled recheck")
            advance(avery, timed, "start")
            advance(avery, timed, "wait", on="An external result", force=True,
                    force_reason="The result has a scheduled confirmation.",
                    recheck_at="2026-11-29T01:00:00Z")

            with closing(board.connect()) as db, write(db):
                db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", (
                    "project:T:advanced_settings",
                    json.dumps({"revision": 1, "settings": {"waiting_review_hours": 3}}),
                ))

            early, = board.action(avery, "my-next")["wait_review"]
            self.assertEqual(early["key"], waiting)
            self.assertNotIn("due_at", early)
            self.assertEqual(wakes(start), ())
            self.assertIn("Checkpoint", review(waiting, early["cue_key"])["receipt"])
            self.assertNotIn("wait_review", board.action(avery, "my-next"))
            self.assertEqual(wakes("2026-11-29T02:59:59Z"), ())

        first_due = "2026-11-29T03:00:00Z"
        with patch("tasks_core.timestamp", return_value=first_due):
            first, = wakes(first_due)
            self.assertEqual((first.kind, first.ticket, first.due_at), ("wait-review", waiting, first_due))
            self.assertEqual(first.source_event, early["wait_event"])
            self.assertNotEqual(first.key, early["cue_key"])
            review(waiting, early["cue_key"], status=409)

            ordinary = create(avery, "Independent work")
            ordinary_cue, same_occurrence = wakes(first_due)
            self.assertEqual((ordinary_cue.kind, ordinary_cue.ticket), ("ready", ordinary))
            self.assertEqual(first, same_occurrence)
            self.assertIn("Review what still blocks the Waiting ticket", inbox_event_summary((ordinary_cue, first)))
            self.assertEqual(board.action(avery, "my-next")["work"]["key"], ordinary)
            advance(avery, ordinary, "start")
            advance(avery, ordinary, "done")

            inbox = board.action(avery, "my-next")
            current, = inbox["wait_review"]
            self.assertEqual((current["cue_key"], current["due_at"]), (first.key, first_due))
            self.assertEqual(inbox["work"]["due_at"], first_due)
            self.assertIn("review what still blocks it", inbox["next_step"])
            code, output, errors = board.shared_cli(avery, "next")
            self.assertEqual((code, errors), (0, ""))
            self.assertIn(first_due, output)
            self.assertIn(first.key, output)
            self.assertEqual(wakes(first_due, observed={(first.kind, first.key)}), ())
            self.assertIn("Checkpoint", review(waiting, first.key)["receipt"])
            self.assertIn("already recorded", review(waiting, first.key)["receipt"])
            self.assertEqual(board.action(avery, "task", query_string={"id": waiting})["task"]["state"], "waiting")
            self.assertNotIn("wait_review", board.action(avery, "my-next"))
            self.assertEqual(wakes("2026-11-29T05:59:59Z"), ())

        second_due = "2026-11-29T06:00:00Z"
        with patch("tasks_core.timestamp", return_value=second_due):
            second, = wakes(second_due, observed={(first.kind, first.key)})
            self.assertEqual((second.kind, second.ticket, second.due_at), ("wait-review", waiting, second_due))
            self.assertNotEqual(second.key, first.key)
            self.assertEqual(second.source_event, first.source_event)
            self.assertIn("Checkpoint", review(waiting, second.key)["receipt"])
            advance(avery, waiting, "resume", review_wait=second.source_event)
            review(waiting, second.key, status=409)
            advance(avery, waiting, "done")
            self.assertEqual(wakes("2026-11-29T09:00:00Z"), ())

            advance(blake, blocker, "done")
            linked_release, = wakes(second_due)
            self.assertEqual((linked_release.kind, linked_release.ticket), ("ready", linked))
            due = json.loads(board.cli("recurring-tick", "--as-of", "2026-11-29T01:00:00Z"))
            self.assertTrue(due)
            self.assertEqual(board.action(avery, "task", query_string={"id": timed})["task"]["state"], "ready")

            board.cli("register-project", "OPS", "Other fixture project", "--dri", blake_id)
            other_blocker = board.seed_ticket("Other project result", dri=blake_id, step="Prepare it.", project="OPS")
            legacy = create(avery, "Legacy wait named an OPS prerequisite")
            advance(avery, legacy, "start")
            with closing(board.connect()) as db, write(db):
                change_task(db, Namespace(command="wait", id=resolve(db, legacy), by=owner,
                                          note="Wait for the OPS result.", on=other_blocker, automation=False), [])
            with patch("tasks_core.timestamp", return_value="2026-11-29T09:00:00Z"):
                legacy_review, = board.action(avery, "my-next")["wait_review"]
                self.assertEqual(legacy_review["key"], legacy)
                self.assertNotIn("due_at", legacy_review)
                self.assertNotIn("wait-review", {item.kind for item in wakes("2026-11-29T09:00:00Z")})

    def test_signed_preview_ranks_actionable_work_and_uses_no_delivery_rows(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app()
        avery, avery_id = board.login(app, "Avery")
        blake, blake_id = board.login(app, "Blake")

        def create(client, title):
            row = board.action(client, "create-task", {"title": title, "step": "Review the fixture."})
            return row["receipt"].split()[0]

        def advance(client, ticket, transition, **fields):
            return board.action(client, "advance-task", {
                "id": ticket, "transition": transition, "note": "Review the fixture.", **fields,
            })

        def historical_wait(ticket, dependency, *, automation=False):
            # Seed old wait records without a modern signed blocker binding.
            with closing(board.connect()) as db, write(db):
                change_task(db, Namespace(command="wait", id=resolve(db, ticket), by=avery_id,
                                          note="Review the fixture.", on=dependency, automation=automation), [])

        at = "2026-11-27T21:06:00.000Z"
        with patch("tasks_core.timestamp", return_value=at):
            ready = create(avery, "Ordinary ready")
            recovery = create(avery, "Runnable recovery")
            advance(avery, recovery, "start")
            worker_ticket = create(avery, "Worker is active")
            advance(avery, worker_ticket, "start")
            run = board.action(avery, "delegate", {
                "id": worker_ticket, "worker": blake_id, "role": "build", "brief": "Check the fixture.",
            })["receipt"].split()[0]
            board.action(avery, "worker-handoff", {
                "run": run, "transition": "start", "handle": "synthetic-worker",
            })

            blocker = create(blake, "External dependency")
            advance(blake, blocker, "start")
            waiting = create(avery, "Bound waiting")
            advance(avery, waiting, "start")
            advance(avery, waiting, "wait", blocked_by=blocker)
            open_blocker = create(blake, "Unresolved blocker")
            unresolved = create(avery, "Unresolved waiting")
            advance(avery, unresolved, "start")
            advance(avery, unresolved, "wait", blocked_by=open_blocker)
            legacy_waits = []
            for number in range(5):
                legacy = create(avery, f"Historical dependency {number + 1}")
                advance(avery, legacy, "start")
                historical_wait(legacy, open_blocker)
                legacy_waits.append(legacy)
            manual = create(avery, "Unbound review")
            advance(avery, manual, "start")
            historical_wait(manual, "Blake")
            automation = create(avery, "Automation dependency")
            advance(avery, automation, "start")
            historical_wait(automation, "Build", automation=True)

            source = create(avery, "Peer work")
            advance(avery, source, "start")
            request = board.action(avery, "peer-ask", {
                "id": source, "transition": "create", "recipient": blake_id, "note": "Check the sample.",
                "force_delivery": True, "force_delivery_reason": "Deliver this fixture request.",
            })["receipt"].split()[0]
            advance(blake, request, "start")
            board.action(blake, "peer-ask", {
                "id": request, "transition": "result", "note": "The sample passed.",
            })

            def cues(client=avery, **filters):
                rows = board.action(client, "my-ticket-cues", query_string=filters)["items"]
                return [(row["kind"], row["ticket"]) for row in rows]

            self.assertEqual(cues(), [
                ("recovery", recovery), ("peer-result", request), ("ready", ready), ("wait-review", manual),
            ])
            advance(blake, blocker, "done")
            expected = [
                ("recovery", recovery), ("peer-result", request), ("released-wait", waiting),
                ("ready", ready), ("wait-review", manual),
            ]
            self.assertEqual(cues(), expected)
            self.assertEqual(cues(limit=2), expected[:2])
            self.assertEqual(cues(blake), [("ready", open_blocker)])
            inbox = board.action(avery, "my-next")
            self.assertEqual(inbox["work"]["key"], ready)
            self.assertEqual([row["key"] for row in inbox["wait_review"]], legacy_waits)
            board.action(avery, "set-cue-pause", {
                "id": recovery, "kind": "stalled", "minutes": "1", "reason": "Checking fixture locally.",
            })
            self.assertEqual(cues(), expected[1:])
            with closing(board.connect()) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM wake_log").fetchone()[0], 0)

        later = (datetime.fromisoformat(at) + timedelta(minutes=2)).isoformat().replace("+00:00", "Z")
        with patch("tasks_core.timestamp", return_value=later):
            self.assertEqual(cues(), expected)
            first = board.action(avery, "my-ticket-cues")["items"][0]
            board.action(avery, "acknowledge-stalled-cue", {"id": recovery, "event": str(first["event_id"])})
            self.assertEqual(cues(), expected[1:])
