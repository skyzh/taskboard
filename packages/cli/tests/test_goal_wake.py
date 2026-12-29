"""Replay goal wakes using a disposable file or hosted watcher state and a simulated carrier."""

from contextlib import closing
from functools import cached_property
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from taskboard_cli.goal_wake import GoalWake, GoalWakeState, WakeScheduleStopped, reminder_title
from taskboard_cli.ready_checkpoint import RaftCommandError, offer_stalled_work, raft_ask_recheck, wake_with_title, watch_ready_count


BOARD = "https://tasks.example.test/tasks/"
OWNER = "Avery"
DAY = "2026-11-23"
STANDING = {"ticket": "T-15", "summary": "Improve the task queue.", "completed_checks": 0}


def snapshot(*, standing=STANDING, cues=(), busy=False, ordinary_busy=False, drain_event=0, day=DAY):
    return {"busy": busy, "ordinary_busy": ordinary_busy, "day": day, "standing": standing,
            "cues": list(cues), "drain_event": drain_event}


def occurrence(ticket, kind, previous=None):
    key = f"{kind}:{ticket}:{DAY}"
    if previous is not None:
        key += f":{previous}"
    return {"kind": kind, "ticket": ticket, "key": key, "day": DAY}


def cue(ticket, kind, date=DAY, *, day=DAY, completed_checks=0):
    recurrence = "deadline" if kind == "deadline" else "daily"
    return {"ticket": ticket, "summary": "Review the sample.", "kind": kind, "day": day,
            "key": f"{recurrence}:{ticket}:{date}", "completed_checks": completed_checks}


class SignedFixture:
    def __init__(self, state=None):
        self.current = snapshot() if state is None else state
        self.offers = []
        self.reads = []
        self.ready = []
        self.after_offer = lambda: None

    def invoke(self, action, data=None, *, write=False):
        if action == "context":
            if data is not None or write:
                raise AssertionError((action, data, write))
            actor = {"kind": "agent", "id": OWNER, "username": OWNER}
            return {"actor": actor, "board": BOARD}
        if action == "my-goal-cues" and data == {"project": "T"} and not write:
            self.reads.append(self.current)
            return self.current
        if action == "idle-goal-offer" and write and data.get("project") == "T":
            self.offers.append(data["handoff_id"])
            self.after_offer()
            return {"offer": {"project": "T", "task": STANDING["ticket"]}}
        raise AssertionError((action, data, write))

    def pages(self, action, filters):
        if action != "my-queue" or filters["state"] != "ready":
            raise AssertionError((action, filters))
        yield from self.ready


class OccurrenceFixture(SignedFixture):
    def invoke(self, action, data=None, *, write=False):
        if action == "context":
            return {**super().invoke(action, data, write=write), "goal_occurrence_cues": True}
        if action == "my-goal-cues" and data == {"project": "T", "include_occurrences": "true"} and not write:
            self.reads.append(self.current)
            return self.current
        return super().invoke(action, data, write=write)


class GoalWakeTest(unittest.TestCase):
    postgres_dsn = None

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "goal-cues.sqlite3"
        self.factories = {}

    def storage(self, path=None):
        path = path or self.path
        if not self.postgres_dsn:
            return {"goal_state": path}

        # Each legacy state file represents an independent watcher installation.
        # Reopening the same fixture must use the same board, even across restarts.
        if path not in self.factories:
            from taskboard_server.goal_wake_state import goal_wake_state_factory
            from test_tasks_service import TasksServiceTest

            board = TasksServiceTest(postgres_dsn=self.postgres_dsn)
            self.addCleanup(board.doCleanups)
            board.setUp()
            board.app()
            runtime = SimpleNamespace(connection=lambda: closing(board.connect()))
            self.factories[path] = goal_wake_state_factory(runtime)
        return {"goal_state_factory": self.factories[path]}

    @cached_property
    def state(self):
        return self.open_state()

    def open_state(self):
        if self.postgres_dsn:
            return self.storage()["goal_state_factory"](BOARD, OWNER, "T")
        return GoalWakeState(self.path, BOARD, OWNER)

    def test_standing_episodes_survive_restart_and_require_an_ordinary_drain(self):
        first = self.state.select(snapshot())
        self.assertEqual((first["goal_kind"], first["goal_key"]), ("standing-drain", "drain:T-15:1"))
        self.assertTrue(self.state.reserve(first))
        self.assertFalse(self.open_state().reserve(first))
        self.assertIsNone(self.open_state().select(snapshot()))

        state = self.open_state()
        reviewed = {**STANDING, "completed_checks": 1}
        self.assertIsNone(state.select(snapshot(busy=True)))
        self.assertIsNone(state.select(snapshot(standing=reviewed)))
        self.assertIsNone(state.select(snapshot(busy=True, ordinary_busy=True)))
        second = self.open_state().select(snapshot(standing=reviewed))
        self.assertEqual(second["goal_key"], "drain:T-15:2")
        self.assertTrue(self.state.reserve(second))
        self.assertIsNone(state.select(snapshot(standing=reviewed)))

        reviewed_twice = {**reviewed, "completed_checks": 2}
        # A signed ordinary disposition is enough even when work finished between polls.
        third = self.open_state().select(snapshot(standing=reviewed_twice, drain_event=846))
        self.assertEqual(third["goal_key"], "drain:T-15:3")
        self.assertEqual(state.select(snapshot(standing=reviewed_twice, drain_event=846)), third)
        self.assertEqual(state.select(snapshot(standing=reviewed_twice, drain_event=840)), third)

    def test_deadline_and_daily_coalesce_on_the_same_readback_day(self):
        deadline = cue("T-4", "deadline", "2026-11-22")
        daily = cue("T-4", "daily")
        offer = self.state.select(snapshot(standing=None, cues=[deadline, daily]))
        self.assertEqual(offer["goal_key"], "deadline:T-4:2026-11-22")
        self.assertTrue(self.state.reserve(offer))
        self.assertIsNone(self.open_state().select(snapshot(standing=None, cues=[deadline, daily])))

        tomorrow = "2026-11-24"
        deadline = cue("T-4", "deadline", "2026-11-22", day=tomorrow)
        daily = cue("T-4", "daily", tomorrow, day=tomorrow)
        later = self.open_state().select(snapshot(standing=None, cues=[deadline, daily], day=tomorrow))
        self.assertEqual(later["goal_key"], "daily:T-4:2026-11-24")

    def test_exploration_resumes_a_new_interrupted_turn_without_repeating_unchanged_work(self):
        exploring = {**STANDING, "keep_exploring": True}
        first = self.state.select(snapshot(standing=exploring))
        self.assertTrue(self.state.reserve(first))
        interrupted = {**exploring, "continuation_event": 381}
        current = snapshot(standing=interrupted, busy=True)
        self.assertIsNone(self.state.select(current))
        self.state.observe_working()
        continuation = self.state.select(current)
        self.assertEqual(continuation["goal_key"], "continue:T-15:381")
        self.assertTrue(self.state.reserve(continuation))
        self.assertIsNone(self.state.select(current))
        restarted = self.open_state()
        restarted.observe_working()
        self.assertIsNone(restarted.select(current))
        reviewed = {**exploring, "completed_checks": 1}
        restarted.observe_working()
        next_pass = restarted.select(snapshot(standing=reviewed))
        self.assertEqual(next_pass["goal_kind"], "standing-drain")
        self.assertTrue(restarted.reserve(next_pass))
        self.assertIsNone(restarted.select(snapshot(standing=reviewed)))

    def test_stalled_recovery_leaves_supported_exploration_to_the_goal_watcher(self):
        standing, ordinary = [
            {"key": f"T-{number}", "id": number, "dri": OWNER, "state": "in_progress", "event_id": number + 30}
            for number in (15, 16)
        ]
        standing["goal_kind"] = "standing"
        board = Mock()
        board.pages.side_effect = lambda *args: iter((standing, ordinary))
        board.invoke.side_effect = lambda name, data: {
            "task": standing if data["id"] == "T-15" else ordinary,
            "goal": {"kind": "standing", "keep_exploring": True} if data["id"] == "T-15" else None,
            "workers": [],
        }
        self.assertEqual(offer_stalled_work(board, OWNER)["task"], "T-15")
        self.assertEqual(offer_stalled_work(board, OWNER, goal_project="T")["task"], "T-16")
        self.assertEqual(offer_stalled_work(board, OWNER, occurrence_project="T")["task"], "T-16")

    def test_standing_daily_does_not_repeat_that_days_drain(self):
        first = self.state.select(snapshot())
        self.assertTrue(self.state.reserve(first))
        daily = cue("T-15", "standing-daily")
        self.assertIsNone(self.open_state().select(snapshot(cues=[daily])))
        self.assertIsNone(self.open_state().select(snapshot(cues=[daily], drain_event=900)))

        reviewed = {**STANDING, "completed_checks": 1}
        second = self.open_state().select(snapshot(standing=reviewed, drain_event=901))
        self.assertEqual(second["goal_kind"], "standing-drain")
        self.assertNotEqual(first["goal_key"], second["goal_key"])

    def test_standing_daily_covers_the_current_drain_episode_after_completion(self):
        daily = cue("T-15", "standing-daily")
        first = self.state.select(snapshot(cues=[daily], drain_event=100))
        self.assertEqual(first["goal_key"], f"daily:T-15:{DAY}")
        self.assertTrue(self.state.reserve(first))

        reviewed = {**STANDING, "completed_checks": 1}
        state = self.open_state()
        self.assertIsNone(state.select(snapshot(standing=reviewed, drain_event=100)))
        self.assertEqual(state.select(snapshot(standing=reviewed, drain_event=101))["goal_key"], "drain:T-15:2")

    def test_ambiguous_carrier_submission_cannot_send_again_after_restart(self):
        board = SignedFixture()
        watch = GoalWake(board, self.state)
        first = {**watch.lookup(), "board": BOARD}
        carrier_calls = []

        def interrupted(offer, before_send, record):
            if before_send():
                carrier_calls.append(reminder_title(offer))
                raise RuntimeError("Synthetic lost reply after scheduling.")
            self.fail("The eligible cue was not reserved.")

        self.assertEqual(watch.notify(first, lambda: True, interrupted), "goal-wake-unknown")
        self.assertIsNone(GoalWake(board, self.open_state()).lookup())
        self.assertEqual(len(carrier_calls), 1)
        self.assertEqual(len(board.offers), 1)
        with self.state.transaction() as db:
            if self.postgres_dsn:
                rows = db.execute("SELECT outcome, reminder FROM goal_wake_cue WHERE scope = ?", (self.state.scope,))
            else:
                rows = db.execute("SELECT outcome, reminder FROM cue")
            self.assertEqual([tuple(row) for row in rows], [("unknown", None)])

    def test_continuation_retries_failed_spawn_and_reopens_only_unstarted_reservation(self):
        board = SignedFixture(snapshot(
            standing={**STANDING, "keep_exploring": True, "continuation_event": 381},
            busy=True,
        ))
        failure = RaftCommandError("reminder schedule", "carrier-not-started")
        receipt = "Reminder scheduled: #00aa00bb "
        timeout = RaftCommandError("reminder schedule", "carrier-timeout")

        def send(offer, before_send, record):
            return wake_with_title(reminder_title(offer), "#fixture", "fixture", before_send,
                                   record_wake=record, cue="goal")

        cases = (
            ([failure, failure], "carrier-not-started", True),
            ([failure, receipt], "goal-wake-requested", False),
            ([failure, timeout, ""], "carrier-timeout", False),
        )
        for index, (replies, result, available_after_restart) in enumerate(cases):
            with self.subTest(result=result):
                self.path = self.path.with_name(f"goal-cues-{index}.sqlite3")
                watch = GoalWake(board, self.open_state())
                offer = watch.lookup()
                with patch("taskboard_cli.ready_checkpoint.raft_cli", side_effect=["", *replies]) as carrier:
                    if result == "goal-wake-requested":
                        self.assertEqual(watch.notify({**offer, "board": BOARD}, lambda: True, send), result)
                    else:
                        with self.assertRaises(WakeScheduleStopped) as failure_result:
                            watch.notify({**offer, "board": BOARD}, lambda: True, send)
                        self.assertEqual(failure_result.exception.reason, result)
                self.assertEqual(carrier.call_args_list[1], carrier.call_args_list[2])
                reopened = GoalWake(board, self.open_state())
                self.assertEqual(reopened.lookup(), offer if available_after_restart else None)
                if available_after_restart:
                    with patch("taskboard_cli.ready_checkpoint.raft_cli", side_effect=["", receipt]):
                        self.assertEqual(reopened.notify({**offer, "board": BOARD}, lambda: True, send),
                                         "goal-wake-requested")
                    self.assertIsNone(GoalWake(board, self.open_state()).lookup())

    def test_final_checks_revalidate_exact_goal_and_do_not_consume_a_failed_preflight(self):
        board = SignedFixture()
        watch = GoalWake(board, self.state)
        initial = {**watch.lookup(), "board": BOARD}
        carrier_calls = []

        def send(offer, before_send, record):
            if before_send():
                carrier_calls.append(reminder_title(offer))
                record("#00aa00bb")
                return "wake-requested"
            return None

        self.assertIsNone(watch.notify(initial, lambda: False, send))
        self.assertEqual(board.offers, [])

        board.after_offer = lambda: setattr(board, "current", snapshot(standing=None))
        self.assertIsNone(watch.notify(initial, lambda: True, send))
        self.assertEqual(carrier_calls, [])
        self.assertEqual(len(board.offers), 1)

        board.after_offer = lambda: None
        board.current = snapshot()
        self.assertEqual(watch.notify(initial, lambda: True, send), "goal-wake-requested")
        self.assertEqual(board.offers, [board.offers[0]] * 2)
        self.assertEqual(carrier_calls, [reminder_title(initial)])
        self.assertIn("https://tasks.example.test/tasks/#task-15", carrier_calls[0])
        self.assertIsNone(self.open_state().select(snapshot()))

    def test_already_queued_exact_title_reconciles_locally_without_another_offer(self):
        board = SignedFixture()
        watch = GoalWake(board, self.state)
        initial = {**watch.lookup(), "board": BOARD}
        carrier = Mock(return_value="already-queued")
        self.assertEqual(watch.notify(initial, lambda: True, carrier), "goal-wake-already-queued")
        self.assertEqual(board.offers, [])
        self.assertIsNone(self.open_state().select(snapshot()))

    def test_ready_work_keeps_priority_in_the_existing_repeat_watcher(self):
        board = SignedFixture()
        board.ready = [{"dri": OWNER, "state": "ready", "event_id": 322}]
        log = []
        ready_wakes = []
        goal_wakes = []
        clock = 0

        def sleep_for(seconds):
            nonlocal clock
            clock += seconds
            self.assertLess(clock, 100)

        def notify_ready(notice, can_wake):
            self.assertTrue(can_wake())
            ready_wakes.append((clock, notice["ready_count"]))
            return "wake-requested"

        def notify_goal(offer, can_wake, record):
            self.assertTrue(can_wake())
            goal_wakes.append((clock, offer["task"]))
            record("#00110022")
            return "wake-requested"

        def observe(event):
            log.append(event["outcome"])
            if event["outcome"] == "wake-requested":
                self.assertEqual(board.reads, [])
                board.ready = []
                board.current = snapshot(drain_event=350)
            else:
                self.assertEqual((event["owner"], event["reminder"]), (OWNER, "#00110022"))
                raise KeyboardInterrupt

        with (
            patch("taskboard_cli.ready_checkpoint.monotonic", side_effect=lambda: clock),
            patch("taskboard_cli.ready_checkpoint.sleep", side_effect=sleep_for),
            self.assertRaises(KeyboardInterrupt),
        ):
            watch_ready_count(board, OWNER, lambda _: True, notify_ready, observe, interval=10, idle_delay=0,
                              **self.storage(), notify_goal=notify_goal, goal_occurrences=True)
        self.assertEqual(ready_wakes, [(40, 1)])
        self.assertEqual(goal_wakes, [(80, "T-15")])
        self.assertEqual(log, ["wake-requested", "goal-wake-requested"])
        self.assertIsNone(self.open_state().select(board.current))

    def test_state_file_stays_private_and_is_tied_to_the_signed_board_and_owner(self):
        GoalWakeState(self.path, BOARD, OWNER)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ValueError, "different board or agent"):
            GoalWakeState(self.path, BOARD, "A second fixture agent")
        ledger = self.path.with_name("board.sqlite3")
        with closing(sqlite3.connect(ledger)) as db:
            db.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY)")
        ledger.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "separate"):
            GoalWakeState(ledger, BOARD, OWNER)
        with closing(sqlite3.connect(ledger)) as db:
            self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [("tasks",)])

    def test_due_ask_wake_precedes_goal_and_survives_watcher_restart(self):
        class AskFixture(SignedFixture):
            def invoke(self, action, data=None, *, write=False):
                if action == "context":
                    return {**super().invoke(action, data, write=write), "ask_recheck_cues": True}
                if action == "my-next" and data == {"scope": "all"} and not write:
                    return {"ask_recheck": {"kind": "decision", "request_id": 44, "ticket": "T-12",
                                            "remind_on": DAY, "cue_key": f"decision:44:{DAY}",
                                            "question": "Private question stays out of the wake."}}
                return super().invoke(action, data, write=write)

        board = AskFixture()
        ready = Mock(side_effect=AssertionError("No Ready work"))
        goal = Mock(side_effect=AssertionError("The ask takes priority over exploration"))

        def notify(offer, eligible, record_wake):
            self.assertTrue(eligible())
            self.assertNotIn("question", offer)
            record_wake("#00110022")
            return "wake-requested"

        sent = Mock(side_effect=notify)
        seen = []

        def observe(event):
            seen.append(event)
            if event.get("outcome") == "wake-requested":
                raise KeyboardInterrupt

        clock = 0

        def sleep_for(seconds):
            nonlocal clock
            clock += seconds
            if clock > 50:
                raise KeyboardInterrupt

        with (
            patch("taskboard_cli.ready_checkpoint.monotonic", side_effect=lambda: clock),
            patch("taskboard_cli.ready_checkpoint.sleep", side_effect=sleep_for),
        ):
            with self.assertRaises(KeyboardInterrupt):
                watch_ready_count(board, OWNER, lambda _: True, ready, observe,
                                  interval=10, idle_delay=0, **self.storage(), notify_goal=goal, notify_ask=sent)
            self.assertEqual(clock, 40)
            clock = 0
            with self.assertRaises(KeyboardInterrupt):
                watch_ready_count(board, OWNER, lambda _: True, ready, Mock(),
                                  interval=10, idle_delay=0, **self.storage(), notify_goal=goal, notify_ask=sent)
        self.assertGreater(clock, 40)
        sent.assert_called_once()
        goal.assert_not_called()
        self.assertEqual(seen[0]["reminder"], "#00110022")

    def test_feedback_recheck_uses_both_signed_selectors_and_links_the_event(self):
        self.check_event_wake("feedback", "Feedback recheck due", "feedback")

    def test_team_answer_wakes_watcher_with_activity_link(self):
        self.check_event_wake("team_answer", "Team Ask answered", "ask")

    def test_request_reviews_recheck_both_selectors_without_exposing_private_content(self):
        for kind in ("question_review", "decision_review"):
            with self.subTest(kind=kind):
                self.check_event_wake(kind, "Unanswered request review due", "ask", link=False)

    def check_event_wake(self, kind, label, marker, *, link=True):
        due = DAY + "T18:30:00Z"
        key = f"{kind}:44:{due}"
        feedback = {"kind": kind, "request_id": 44, "ticket": "T-12", "remind_on": due, "cue_key": key,
                    "question": "Private response stays out of the wake.", "source_url": f"{BOARD}#event-44-log"}
        expected = {"scope": "all", "timed_ask_rechecks": "true", "feedback_rechecks": "true"}
        calls = []

        class FeedbackFixture(SignedFixture):
            def invoke(self, action, data=None, *, write=False):
                if action == "context":
                    return {**super().invoke(action, data, write=write), "ask_recheck_cues": True,
                            "inbox_wake_cues": True, "timed_ask_rechecks": True, "feedback_rechecks": True}
                if action in ("my-next", "my-inbox-wake"):
                    calls.append((action, data, write))
                    return {"ask_recheck": feedback}
                return super().invoke(action, data, write=write)

        clock = 0

        def sleep_for(seconds):
            nonlocal clock
            clock += seconds
            self.assertLess(clock, 60)

        def notify(offer, eligible, record_wake):
            self.assertNotIn("question", offer)
            self.assertNotIn("source_url", offer)
            self.assertTrue(eligible())
            with patch("taskboard_cli.ready_checkpoint.wake_with_title", return_value="wake-requested") as wake:
                outcome = raft_ask_recheck(offer, "#test", "message", eligible, record_wake=record_wake)
            title = wake.call_args.args[0]
            self.assertIn(f"{label} for T-12.", title)
            if link:
                self.assertIn(feedback["source_url"], title)
            else:
                self.assertNotIn(feedback["source_url"], title)
            self.assertTrue(title.endswith(f"[Taskboard {marker} {key}]"))
            self.assertNotIn(feedback["question"], title)
            self.assertEqual(wake.call_args.kwargs["cue_identity"], key)
            record_wake("#00110022")
            return outcome

        def observe(event):
            if event.get("kind") == "ask-recheck-wake-requested":
                self.assertEqual(event["cue_key"], key)
                raise KeyboardInterrupt

        with (
            patch("taskboard_cli.ready_checkpoint.monotonic", side_effect=lambda: clock),
            patch("taskboard_cli.ready_checkpoint.sleep", side_effect=sleep_for),
            self.assertRaises(KeyboardInterrupt),
        ):
            watch_ready_count(FeedbackFixture(), OWNER, lambda _: True, self.fail, observe,
                              **self.storage(), notify_goal=self.fail, notify_ask=notify, notify_inbox=self.fail)
        self.assertEqual(calls, [
            ("my-inbox-wake", expected, False), ("my-next", expected, False),
            ("my-next", expected, False), ("my-inbox-wake", expected, False),
        ])


    def test_separate_occurrences_survive_restart_and_allow_a_new_explore_pass(self):
        first = occurrence("T-4", "explore")
        review = occurrence("T-4", "review")
        second = occurrence("T-4", "explore", previous=412)
        board = OccurrenceFixture({**snapshot(cues=[cue("T-4", "daily")]), "occurrences": [first, review]})
        sent = []

        def deliver(watcher, item, *, lose_reply=False):
            candidate = {**watcher.lookup(), "board": BOARD}
            self.assertEqual(candidate["goal_key"], item["key"])

            def send(offer, claim, record):
                self.assertTrue(claim())
                sent.append(reminder_title(offer))
                if lose_reply:
                    raise RuntimeError("Synthetic lost reply after scheduling.")
                record("#00aa00bb")
                return "wake-requested"

            return watcher.notify(candidate, lambda: True, send)

        watch = GoalWake(board, self.state, include_occurrences=True)
        self.assertEqual(deliver(watch, review), "goal-wake-requested")
        watch = GoalWake(board, self.open_state(), include_occurrences=True)
        self.assertEqual(deliver(watch, first, lose_reply=True), "goal-wake-unknown")
        self.assertIsNone(GoalWake(board, self.open_state(), include_occurrences=True).lookup())
        self.assertEqual(board.offers, [])

        board.current["occurrences"] = [second]
        watch = GoalWake(board, self.open_state(), include_occurrences=True)
        self.assertEqual(deliver(watch, second), "goal-wake-requested")
        self.assertEqual(len(set(sent)), 3)
        for item, title in zip((review, first, second), sent):
            self.assertIn(f"goal-complete T-4 {item['key']}", title)
        self.assertIsNone(GoalWake(board, self.open_state(), include_occurrences=True).lookup())

    def test_opted_in_repeat_watcher_uses_signed_occurrence(self):
        exact = occurrence("T-4", "explore")
        board = OccurrenceFixture({**snapshot(), "occurrences": [exact]})
        clock = 0

        def sleep_for(seconds):
            nonlocal clock
            clock += seconds
            self.assertLess(clock, 60)

        def deliver(offer, can_wake, record):
            self.assertEqual(offer["goal_key"], exact["key"])
            self.assertGreater(clock, 30)
            self.assertTrue(can_wake())
            record("#00aa00bb")
            return "wake-requested"

        def observe(result):
            self.assertEqual(result["outcome"], "goal-wake-requested")
            self.assertEqual(result["reminder"], "#00aa00bb")
            raise KeyboardInterrupt

        with (
            patch("taskboard_cli.ready_checkpoint.monotonic", side_effect=lambda: clock),
            patch("taskboard_cli.ready_checkpoint.sleep", side_effect=sleep_for),
            self.assertRaises(KeyboardInterrupt),
        ):
            watch_ready_count(board, OWNER, lambda _: True, self.fail, observe,
                              **self.storage(), notify_goal=deliver, goal_occurrences=True)
        self.assertIsNone(GoalWake(board, self.open_state(), include_occurrences=True).lookup())

    def test_signed_stalled_retry_tracks_the_source_event_across_pending_and_delivery(self):
        clock = 0
        attempts = []
        receipts = []

        class StalledFixture(SignedFixture):
            def invoke(self, action, data=None, *, write=False):
                if action == "context":
                    return {**super().invoke(action, data, write=write), "inbox_wake_cues": True}
                if action == "my-inbox-wake":
                    event = 11 if 40 <= clock < 60 else 10
                    return {"work": {"id": 1, "kind": "in_progress", "key": "T-1", "source_event": event}}
                return super().invoke(action, data, write=write)

        def sleep_for(seconds):
            nonlocal clock
            clock += seconds

        def deliver(offer, can_wake):
            self.assertTrue(can_wake())
            attempts.append((clock, offer["event_id"]))
            return "pending-stalled-wake" if len(attempts) == 1 else "wake-requested"

        with (
            patch("taskboard_cli.ready_checkpoint.monotonic", side_effect=lambda: clock),
            patch("taskboard_cli.ready_checkpoint.sleep", side_effect=sleep_for),
        ):
            watch_ready_count(StalledFixture(), OWNER, lambda _: True, self.fail, receipts.append,
                              notify_inbox=self.fail, notify_stalled=deliver, stop_requested=lambda: clock >= 270)
        self.assertEqual(attempts, [(30, 10), (40, 11), (150, 10)])
        self.assertEqual([item["event_id"] for item in receipts], [11, 10])

    def test_shared_goal_preflight_rejects_a_different_occurrence_on_the_same_ticket(self):
        clock = 0
        review = occurrence("T-15", "review")
        explore = occurrence("T-15", "explore")
        selections = iter([review, explore])
        checks = []

        class ChangedFixture(OccurrenceFixture):
            def invoke(self, action, data=None, *, write=False):
                if action == "context":
                    return {**super().invoke(action, data, write=write), "inbox_wake_cues": True}
                if action == "my-inbox-wake":
                    return {"goal_candidates": [next(selections)]}
                if action == "my-goal-cues":
                    return {**snapshot(), "occurrences": [review, explore]}
                return super().invoke(action, data, write=write)

        def sleep_for(seconds):
            nonlocal clock
            clock += seconds

        def deliver(offer, can_wake, record):
            self.assertEqual(offer["goal_key"], review["key"])
            checks.append(can_wake())

        with (
            patch("taskboard_cli.ready_checkpoint.monotonic", side_effect=lambda: clock),
            patch("taskboard_cli.ready_checkpoint.sleep", side_effect=sleep_for),
        ):
            watch_ready_count(ChangedFixture(), OWNER, lambda _: True, self.fail, self.fail,
                              **self.storage(), notify_goal=deliver, notify_inbox=self.fail,
                              goal_occurrences=True, stop_requested=lambda: clock >= 40)
        self.assertEqual(checks, [False])

    def test_shared_idle_uses_occurrences_only_with_flag_and_capability(self):
        exact = occurrence("T-4", "explore")

        for flag, capability in ((True, True), (True, False), (False, True)):
            with self.subTest(flag=flag, capability=capability):
                enabled = flag and capability
                clock = 0
                calls = []

                class SharedIdleFixture(SignedFixture):
                    def invoke(self, action, data=None, *, write=False):
                        if action == "context":
                            return {**super().invoke(action, data, write=write), "inbox_wake_cues": True,
                                    "goal_occurrence_cues": capability}
                        calls.append((action, dict(data), write, clock))
                        if action == "my-inbox-wake":
                            if enabled:
                                return {"goal_candidates": [{"ticket": exact["ticket"], "key": exact["key"]}]}
                            return {"goal_project": "T", "goal_ticket": STANDING["ticket"]}
                        if action == "my-goal-cues":
                            if enabled:
                                return {**snapshot(), "occurrences": [exact]}
                            return snapshot()
                        return super().invoke(action, data, write=write)

                def sleep_for(seconds):
                    nonlocal clock
                    clock += seconds
                    self.assertLess(clock, 60)

                def deliver(offer, can_wake, record):
                    self.assertEqual(offer["goal_key"], exact["key"] if enabled else "drain:T-15:1")
                    self.assertEqual(clock, 30)
                    self.assertTrue(can_wake())
                    record("#00aa00bb")
                    return "wake-requested"

                def observe(result):
                    self.assertEqual(result["outcome"], "goal-wake-requested")
                    raise KeyboardInterrupt

                with (
                    patch("taskboard_cli.ready_checkpoint.monotonic", side_effect=lambda: clock),
                    patch("taskboard_cli.ready_checkpoint.sleep", side_effect=sleep_for),
                    self.assertRaises(KeyboardInterrupt),
                ):
                    watch_ready_count(SharedIdleFixture(), OWNER, lambda _: True, self.fail, observe,
                                      **self.storage(self.path.with_name(f"{flag}-{capability}.sqlite3")),
                                      notify_goal=deliver, notify_inbox=self.fail, goal_occurrences=flag)

                inbox_filters = {"scope": "all"}
                goal_filters = {"project": "T", "for_wake": "true"}
                if enabled:
                    inbox_filters["include_occurrences"] = goal_filters["include_occurrences"] = "true"
                self.assertEqual(calls[:4], [
                    ("my-inbox-wake", inbox_filters, False, 30),
                    ("my-goal-cues", goal_filters, False, 30),
                    ("my-inbox-wake", inbox_filters, False, 30),
                    ("my-goal-cues", goal_filters, False, 30),
                ])
                handoffs = [filters for action, filters, _, _ in calls if action == "idle-goal-offer"]
                if enabled:
                    self.assertEqual(handoffs, [])
                else:
                    handoff, = handoffs
                    self.assertEqual(handoff["for_wake"], "true")

    def test_occurrence_needs_current_signed_offer_and_keeps_exact_time_fallback(self):
        exact = occurrence("T-4", "explore")
        timed = {**cue("T-4", "timed"), "key": "timed:T-4:2026-11-23T18:00:00Z"}
        board = OccurrenceFixture({**snapshot(cues=[timed]), "occurrences": [exact]})
        watch = GoalWake(board, self.state, include_occurrences=True)
        fallback = watch.lookup()
        self.assertEqual(fallback["goal_kind"], "timed")
        self.assertTrue(self.state.reserve(fallback))
        offer = {**watch.lookup(), "board": BOARD}
        self.assertEqual(offer["goal_key"], exact["key"])

        board.current = {**snapshot(busy=True, ordinary_busy=True), "occurrences": []}
        result = watch.notify(offer, lambda: True, lambda _offer, claim, _record: self.assertFalse(claim()))
        self.assertIsNone(result)
        board.current = {**snapshot(), "occurrences": [occurrence("OTHER-4", "explore")]}
        with self.assertRaisesRegex(RuntimeError, "invalid goal occurrence"):
            watch.lookup()

if __name__ == "__main__":
    unittest.main()
