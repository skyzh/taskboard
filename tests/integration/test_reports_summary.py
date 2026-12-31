"""Replay compact Summary and its related queues on a disposable board."""

from argparse import Namespace
from contextlib import closing
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

import tasks_activity_deletions as deletions
import tasks_core as ledger
import tasks_goal_outcomes as outcomes
import tasks_goals as goals
import tasks_projects as projects
from tasks_queries import BoardQueries
from tasks_ring1 import mark_private
from tasks_storage import Postgres, write
import test_tasks_service as fixtures


def replay_active_summary_human_cutoff(test, board, app, connect):
    avery, agent = board.login(app, "Avery")
    sam, viewer = board.login(app, "Sam")
    quinn, human = board.login(app, "Quinn")
    now = "2026-11-28T12:00:00Z"
    cutoff = "2026-11-27T12:00:00.000000+00:00"
    fresh = "2026-11-27T12:00:00.000001Z"
    old = "2026-11-27T11:59:59Z"

    def ticket(db, owner, project, at, state="in_progress"):
        return ledger.create_task_record(
            db, Namespace(title="Example work", dri=owner, brief="", project=project, by=owner, step="Check it."), [],
            state=state, at=at,
        )

    def reports(scope, client=sam, *, summary="true", view="active", limit=10, before=None, include_self="true"):
        args = {**scope, "summary": summary, "view": view, "include_self": include_self, "limit": limit}
        if before is not None:
            args["before"] = before
        browser = board.call(client, "/api/v1/reports", query_string=args).json
        if summary == "true":
            signed = board.action(client, "reports-summary", query_string={
                key: value for key, value in args.items() if key != "summary"
            })
            test.assertEqual({key: value for key, value in signed.items() if key != "next_step"}, browser)
        return browser

    local, combined = {"project": "T"}, {"scope": "all"}
    with patch("tasks_core.timestamp", return_value=now):
        for scope in (local, combined):
            test.assertEqual(reports(scope)["items"], [])
            test.assertEqual(reports(scope, view="all")["items"][0]["owner"], viewer)

        with closing(connect()) as db, write(db):
            projects.register(db, "OPS", "Example public project", agent)
            projects.register(db, "LAB", "Example restricted project", human)
            mark_private(db, "LAB", [human])
            ticket(db, agent, "T", old)
            own = ticket(db, viewer, "T", cutoff)
            other = ticket(db, human, "T", old)
            other_activity = ledger.record(db, other, "log", agent, "in_progress", "Shared update.", None, [], at=fresh)
            ticket(db, viewer, "OPS", fresh, state="done")

        first = reports(local, limit=1)
        test.assertIsNotNone(first["next_cursor"])
        second = reports(local, limit=1, before=first["next_cursor"])
        test.assertIsNone(second["next_cursor"])
        visible = {row["owner"]: row for page in (first, second) for row in page["items"]}
        test.assertEqual(set(visible), {agent, human})
        test.assertEqual(visible[human]["last_activity"], {"id": other_activity, "at": fresh})
        test.assertEqual(reports(local, summary="false")["items"][0]["owner"], viewer)
        test.assertEqual(reports(local, view="all")["items"][0]["last_activity"]["at"], cutoff)

        top = reports(combined, limit=1)["items"][0]
        test.assertEqual((top["owner"], top["last_activity"]["at"]), (viewer, fresh))
        test.assertIn(viewer, {row["owner"] for row in reports(combined, include_self="false")["items"]})
        test.assertEqual(reports({"project": "OPS"}, include_self="false")["items"], [])

        with closing(connect()) as db, write(db):
            ledger.record(db, own, "log", agent, "in_progress", "Imported older update.", None, [], at=old)
            ticket(db, viewer, "LAB", now)

        test.assertEqual({row["owner"] for row in reports(combined)["items"]}, {agent, human})
        test.assertEqual({row["owner"] for row in reports(combined, avery)["items"]}, {agent, human})
        test.assertEqual(reports(combined, view="all")["items"][0]["last_activity"]["at"], old)
        private = next(row for row in reports(combined, quinn)["items"] if row["owner"] == viewer)
        test.assertEqual(private["last_activity"]["at"], now)
        test.assertTrue(reports({"project": "LAB"}, quinn)["items"])
        board.action(avery, "reports-summary", query_string={"project": "LAB"}, status=404)

        ask = board.call(avery, "/api/v1/tasks/T-1/needs-you", method="POST", headers={"Origin": fixtures.ORIGIN}, json={
            "recipient": viewer, "reason": "Check the example.", "kind": "attention", "request_key": "summary-cutoff",
            "options": ["Use the example"],
        }).json
        needs_you = board.call(sam, "/api/v1/notifications/needs-you", query_string=combined).json["items"]
        test.assertIn(f'request:{ask["id"]}', {row["id"] for row in needs_you})
        test.assertEqual({row["owner"] for row in reports(combined)["items"]}, {agent, human})


def replay_active_summary_goal_completions(test, board, app, connect):
    legacy, legacy_owner = board.login(app, "Avery")
    typed, typed_owner = board.login(app, "Blake")
    viewer, viewer_id = board.login(app, "Sam")
    private, private_owner = board.login(app, "Quinn")
    created = "2030-04-01T16:00:00Z"
    cutoff = "2030-04-01T17:00:00Z"
    fresh = "2030-04-01T17:00:00.000001Z"
    typed_at = "2030-04-01T17:00:01Z"
    now = "2030-04-02T17:00:00Z"
    with closing(connect()) as db, write(db):
        projects.register(db, "LAB", "Restricted Goals", private_owner)
        mark_private(db, "LAB", [private_owner, legacy_owner])

    def save_goal(client, at, summary, **fields):
        with patch("tasks_core.timestamp", return_value=at):
            return board.action(client, "save-goal", {"kind": "standing", "summary": summary, **fields})["ticket"]

    def explore(client, ticket, at):
        with patch("tasks_core.timestamp", return_value=at):
            return board.action(client, "complete-goal-occurrence", {
                "id": ticket, "occurrence_key": f"explore:{ticket}:2030-04-01", "note": "Completed a Goal check.",
            })

    legacy_ticket = save_goal(legacy, created, "Original Explore")
    typed_ticket = save_goal(typed, created, "Typed Review")
    private_ticket = save_goal(legacy, created, "Restricted Explore", project="LAB")
    explore(legacy, legacy_ticket, cutoff)
    explore(legacy, private_ticket, fresh)

    with patch("tasks_core.timestamp", return_value=created):
        with closing(connect()) as db, write(db):
            outcomes.migrate(db, "T", outcomes.migration_plan(db, "T")["digest"])
            typed_id = db.execute(
                "SELECT goal_id FROM goal_outcomes WHERE legacy_task_id = ?", (projects.resolve(db, typed_ticket),),
            ).fetchone()["goal_id"]
        board.action(typed, "save-goal-schedule", {
            "goal_id": typed_id, "action": "review", "state": "active", "cadence": "interval",
            "time_zone": "UTC", "cadence_hours": 1, "anchor_at": cutoff,
        })

    with closing(connect()) as db, write(db):
        due, = outcomes.record_due(db, cutoff, recorded_at=cutoff, project="T")
        ledger.create_task_record(db, Namespace(
            title="Existing active work", dri=viewer_id, brief="", project="T", by=viewer_id, step="Check it.",
        ), [], state="in_progress", at=fresh)

    def reports(client, scope, **options):
        args = {"view": "active", "include_self": "false", **scope, **options}
        response = board.call(client, "/api/v1/reports", query_string={**args, "summary": "true"}).json
        signed = board.action(client, "reports-summary", query_string=args)
        test.assertEqual({key: value for key, value in signed.items() if key != "next_step"}, response)
        return response

    run = {"goal_id": typed_id, "key": due["key"]}
    with patch("tasks_core.timestamp", return_value=typed_at):
        board.action(typed, "start-goal-run", run)
    with patch("tasks_core.timestamp", return_value=now):
        for scope in ({"project": "T"}, {"scope": "all"}):
            test.assertEqual({row["owner"] for row in reports(viewer, scope)["items"]}, {viewer_id})

    with patch("tasks_core.timestamp", return_value=typed_at):
        board.action(typed, "complete-goal-run", {
            **run, "note": "Completed the exact Review.",
            "assessment": {"status": "on_track", "reason": "The fixture passed.", "next_action": "Continue."},
        })
    with patch("tasks_core.timestamp", return_value=now):
        for scope in ({"project": "T"}, {"scope": "all"}):
            first = reports(viewer, scope, limit=1)
            second = reports(viewer, scope, limit=1, before=first["next_cursor"])
            rows = {row["owner"]: row for page in (first, second) for row in page["items"]}
            test.assertEqual(set(rows), {typed_owner, viewer_id})
            test.assertEqual((rows[typed_owner]["task_count"], rows[typed_owner]["tasks"]), (0, []))
            test.assertIsNone(second["next_cursor"])
        with closing(connect()) as db, write(db):
            db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (private_owner, projects.resolve(db, private_ticket)))
        team = reports(private, {"scope": "all"})["items"]
        row = next(row for row in team if row["owner"] == legacy_owner)
        test.assertIn("LAB", row["projects"])
        test.assertEqual([row["owner"] for row in reports(private, {"project": "LAB"})["items"]], [legacy_owner])
        test.assertIn(legacy_owner, {row["owner"] for row in reports(private, {"project": "LAB"}, view="all")["items"]})
        all_rows = reports(private, {"scope": "all"}, view="all")["items"]
        test.assertIn("LAB", next(row for row in all_rows if row["owner"] == legacy_owner)["projects"])
        board.action(viewer, "reports-summary", query_string={"project": "LAB"}, status=404)


class MovedReviewReadTest(fixtures.BackendTestCase):
    def test_missing_receipt_skips_unrelated_logs(self):
        import tasks_goal_cadence as cadence

        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        owner, actor = board.login(app, "Avery")
        ticket = board.action(owner, "save-goal", {"kind": "standing", "summary": "Check delivery"})["ticket"]
        with closing(board.connect()) as db, write(db):
            number = projects.resolve(db, ticket)
            statement = """INSERT INTO events (task_id, action, actor, at, state, note, links)
                           VALUES (?, 'log', ?, '2030-04-01T17:00:00Z', 'ready', 'Update', '[]')"""
            rows = [(number, actor)] * 1000
            if self.postgres_dsn:
                from tasks_storage import postgres_sql
                with db.connection.cursor() as cursor:
                    cursor.executemany(postgres_sql(statement, bound=True), rows)
                db.execute("ANALYZE events")
                execute = db.execute
                plans = []

                def explained(sql, params):
                    plans.extend(row[0] for row in execute("EXPLAIN " + sql, params))
                    return execute(sql, params)

                with patch.object(db, "execute", explained):
                    self.assertIsNone(cadence.occurrence_receipt(db, number, f"review:{ticket}:2030-04-01", summary=True))
                self.assertIn("events_goal_occurrence", "\n".join(plans))
                return
            db.executemany(statement, rows)
            # A full history scan needs thousands of VM steps even for an absent key.
            db.set_progress_handler(lambda: 1, 1000)
            try:
                self.assertIsNone(cadence.occurrence_receipt(db, number, f"review:{ticket}:2030-04-01", summary=True))
            finally:
                db.set_progress_handler(None, 0)


class ActiveSummaryHumanCutoffTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    @patch("tasks_core.timestamp", return_value="2026-12-13T09:00:00Z")
    def test_active_summary_batches_eight_or_ten_eligible_sqlite_owners_per_project(self, timestamp):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        public = app.test_client()
        signed, viewer = board.login(app, "Avery")
        _, human = board.login(app, "Sam")
        owners = [f"raft:agent:example-{i}" for i in range(11)]

        def ticket(db, owner, project="T"):
            return ledger.create_task_record(
                db, Namespace(title="Summary work", dri=owner, brief="", project=project, by=viewer, step="Check."),
                [], state="in_progress", at=timestamp.return_value,
            )

        def read(client, scope):
            args = dict(view="active", limit=20, **scope)
            if client is signed:
                return board.action(client, "reports-summary", query_string=args)
            return board.call(client, "/api/v1/reports", query_string=dict(summary="true", **args)).json

        def individual(queries, people, project):
            return {owner: queries.last_activity(owner=owner, project=project) for owner in people}

        with closing(board.connect()) as db, write(db):
            projects.register(db, "LAB", "Restricted", human)
            mark_private(db, "LAB", [human])
            projects.register(db, "OPS", "Public", viewer)
            ticket(db, human)
            for owner in owners[:6]:
                ticket(db, owner)
            for owner in owners[:3]:
                ticket(db, owner, "OPS")
            number = ticket(db, owners[0])
            latest = ledger.record(db, number, "log", viewer, "in_progress", "Same time.", None, [])
            imported = ledger.record(db, number, "log", viewer, "in_progress", "Imported.", None, [])
            db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (imported,))
            ticket(db, owners[0], "LAB")
            queries = BoardQueries(db, "https://board.example/", public_reader=True)
            self.assertEqual(queries.report_last_activity(owners, "LAB"), {})
            self.assertEqual(queries.report_last_activity(owners[6:], "T"), {})

        for count in range(6, 12):
            if count > 6:
                with closing(board.connect()) as db, write(db):
                    ticket(db, owners[count - 1])
            for client in (public, signed):
                for scope in ({"project": "T"}, {"scope": "all"}):
                    with self.subTest(count=count, public=client is public, scope=scope):
                        with patch.object(BoardQueries, "report_last_activity", autospec=True,
                                          side_effect=BoardQueries.report_last_activity) as batch:
                            actual = read(client, scope)
                        if count in (8, 10) and not self.postgres_dsn:
                            batch.assert_called_once()
                            _, people, project = batch.call_args.args
                            self.assertEqual(project, "T")
                            self.assertCountEqual(people, owners[:count])
                        else:
                            batch.assert_not_called()
                        with patch.object(BoardQueries, "report_last_activity", individual):
                            self.assertEqual(actual, read(client, scope))
                        rows = {row["owner"]: row for row in actual["items"]}
                        self.assertEqual(set(rows), {human, *owners[:count]})
                        self.assertEqual(rows[owners[0]]["last_activity"], {"id": latest, "at": timestamp.return_value})

    @patch("tasks_core.timestamp", return_value="2026-11-28T12:00:00Z")
    def test_active_summary_follows_the_latest_visible_event_across_human_tasks(self, clock):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        public = app.test_client()
        writer, agent = board.login(app, "Avery")
        member, human = board.login(app, "Sam")
        now = clock.return_value
        old = "2026-11-26T12:00:00Z"

        def ticket(db, owner):
            args = Namespace(title="Example", dri=owner, brief="", project="T", by=owner, step="Read")
            return ledger.create_task_record(db, args, [], state="in_progress", at=now)

        def activity(client, **scope):
            args = dict(scope, view="active", summary="true", limit=1)
            owners = {}
            for _ in range(2):
                response = board.call(client, "/api/v1/reports", query_string=args)
                self.assertTrue(response.cache_control.no_store)
                page = response.json
                self.assertEqual(len(page["items"]), 1)
                row = page["items"][0]
                self.assertNotIn(row["owner"], owners)
                owners[row["owner"]] = row["last_activity"]
                args["before"] = page["next_cursor"]
                if not args["before"]:
                    break
            self.assertIsNone(args["before"])
            self.assertIn(agent, owners)
            if human in owners:
                self.assertIsNotNone(owners[human])
            return owners.get(human)

        with closing(board.connect()) as db, write(db):
            projects.register(db, "LAB", "Restricted", human)
            mark_private(db, "LAB", [human])
            ticket(db, agent)
            first, second = ticket(db, human), ticket(db, human)
            latest = ledger.record(db, first, "log", agent, "in_progress", "Same time", None, [], at=now)
            imported = ledger.record(db, second, "log", agent, "in_progress", "Imported", None, [], at=old)
            db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (imported,))

        expected = {"id": latest, "at": now}
        self.assertEqual(activity(public, project="T"), expected)
        self.assertEqual(activity(writer, scope="all"), expected)
        with closing(board.connect()) as db, write(db):
            # A higher ID wins even when its timestamp predates the cutoff.
            ledger.record(db, second, "log", agent, "in_progress", "Older", None, [], at=old)
        self.assertIsNone(activity(public, scope="all"))
        with closing(board.connect()) as db, write(db):
            projects.move(db, db.execute("SELECT * FROM tasks WHERE id = ?", (second,)).fetchone(), "LAB")
        self.assertEqual(activity(public, scope="all"), expected)
        self.assertEqual(activity(writer, scope="all"), expected)
        self.assertIsNone(activity(member, scope="all"))
        self.assertEqual(activity(member, project="T"), expected)
        with closing(board.connect()) as db, write(db):
            db.execute("UPDATE events SET backfill = TRUE WHERE task_id = ?", (first,))
        self.assertIsNone(activity(public, project="T"))

    def test_active_summary_uses_the_scoped_human_activity_cutoff(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        replay_active_summary_human_cutoff(
            self, board, board.app(portal_reader=True), board.connect,
        )

    def test_active_summary_includes_completed_goal_actors_before_pagination(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        replay_active_summary_goal_completions(
            self, board, board.app(portal_reader=True), board.connect,
        )


class ReportsSummaryTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        app = self.board.app(portal_reader=True)
        self.client, self.viewer = self.board.login(app, "Avery")
        _, self.owner = self.board.login(app, "Blake")
        _, self.waiting_owner = self.board.login(app, "Sam")
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "OPS", "Example operations", self.viewer)
            self.question = self.create(db, "An old question", "human_review", waiting_on=self.viewer)
            self.other_question = self.create(db, "A question for someone else", "human_review",
                                              waiting_on=self.waiting_owner, priority="high")
            self.waits = [self.create(db, f"Ordinary wait {index}", "waiting") for index in range(13)]
            self.high = self.create(db, "Priority build", "in_progress", project="OPS", priority="high")
            self.old_progress = self.create(db, "Older update", "in_progress", project="OPS")
            self.recent_progress = self.create(db, "Newer update", "in_progress", project="T")
            self.ready = self.create(db, "Ordinary ready", "ready", project="OPS")
            self.parked = self.create(db, "Parked work", "parked", project="OPS")
            self.done = self.create(db, "Completed", "done", project="OPS")
            self.peer = self.create(db, "Ready peer request", "ready", project="OPS")
            db.execute(
                "INSERT INTO peer_asks (task_id, source_task_id, requester, recipient) VALUES (?, ?, ?, ?)",
                (self.peer, self.waits[0], self.viewer, self.owner),
            )
            self.create(db, "Waiting-only owner", "waiting", owner=self.waiting_owner)

    def create(self, db, title, state, *, project="T", waiting_on=None, priority="normal", owner=None):
        actor = owner or self.owner
        number = ledger.create_task_record(
            db, Namespace(title=title, dri=actor, brief="", project=project, by=actor, step=title), [],
            state=state,
        )
        if waiting_on:
            db.execute("UPDATE events SET waiting_on = ? WHERE task_id = ?", (waiting_on, number))
        if priority != "normal":
            db.execute("UPDATE tasks SET priority = ? WHERE id = ?", (priority, number))
        return number

    def rows(self, path, **query):
        rows, cursor = [], None
        while True:
            params = {**query, "limit": 2}
            if cursor is not None:
                params["before"] = cursor
            result = self.board.call(self.client, "/api/v1/" + path, query_string=params).json
            rows.extend(result["items"])
            if (cursor := result["next_cursor"]) is None:
                return rows

    def summary(self, **query):
        items = self.rows("reports", summary="true", **query)
        return next(row for row in items if row["owner"] == self.owner)

    def ids(self, items):
        return [item["id"] for item in items]

    def test_all_summary_batches_presence_and_activity_per_visible_project(self):
        with closing(self.board.connect()) as db, write(db):
            for index in range(21):
                for project in ("T", "OPS"):
                    self.create(db, "Shared", "in_progress", project=project, owner=f"raft:agent:shared-{index}")
            traced = Mock(spec=type(db), wraps=db)
            queries = BoardQueries(traced, "https://board.example/", principal=self.viewer)
            queries.report_outcome_presence = True
            for project in ("T", None):
                for limit in (2, 20):
                    with self.subTest(project=project, limit=limit):
                        traced.execute.reset_mock()
                        page = queries.reports(view="all", before=None, limit=limit, project=project, summary=True)
                        owners = {row["owner"] for row in page["items"]}
                        self.assertEqual(len(owners), limit)
                        self.assertIsNotNone(page["next_cursor"])
                        calls = traced.execute.call_args_list
                        for marker in ("AS latest JOIN events", "SELECT DISTINCT tasks.dri FROM tasks"):
                            batches = [call.args[1] for call in calls if marker in call.args[0]]
                            self.assertEqual(len(batches), 1 if project else 2)
                            for args in batches:
                                self.assertTrue(set(args[1:1 + limit]) <= owners)

    def test_combined_team_loads_only_selected_tasks_and_rechecks_visibility(self):
        original = BoardQueries.report_task_rows
        batches = []

        def record(queries, rows, **kwargs):
            batches.append(self.ids(rows))
            return original(queries, rows, **kwargs)

        def compare():
            args = dict(scope="all", view="all", summary="true", limit=20, preview_limit=2)
            expected = self.board.call(self.client, "/api/v1/reports", query_string=args).json
            for item in expected["items"]:
                item["has_recent_outcomes"] = bool(item.pop("recent_outcomes"))
            batches.clear()
            with patch.object(BoardQueries, "report_task_rows", record):
                actual = self.board.call(self.client, "/api/v1/reports", query_string=dict(
                    args, outcome_presence="true",
                )).json
            self.assertEqual(actual, expected)
            return next(item for item in actual["items"] if item["owner"] == self.owner)

        row = compare()
        self.assertEqual(len(batches), 1)
        self.assertEqual(self.ids(row["tasks"]), [self.question, self.high])
        self.assertTrue(row["tasks"][0]["summary_needs_decision"])
        self.assertIsNone(row["tasks"][0]["event_id"])
        self.assertNotIn(self.old_progress, batches[0])
        with closing(self.board.connect()) as db, write(db):
            mark_private(db, "OPS", [self.owner])
        self.assertEqual(compare()["projects"], ["T"])

    def test_signed_all_presence_matches_filtered_previews_and_activity(self):
        with closing(self.board.connect()) as db, write(db):
            removed = ledger.record(db, self.done, "done", self.owner, "done", "Removed.", None, [])
            deletions.delete(db, removed, self.owner, ledger.timestamp())
            latest = ledger.record(db, self.peer, "decide", self.owner, "done", "Peer.", None, [])
            imported = ledger.record(db, self.high, "log", self.owner, "in_progress", "Imported.", None, [])
            db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (imported,))
        for scope in ({"project": "OPS"}, {"scope": "all"}):
            for hide in ("true", "false"):
                args = dict(view="all", hide_requests=hide, **scope)
                full = self.summary(**args)
                compact = self.summary(outcome_presence="true", **args)
                self.assertEqual(compact["last_activity"]["id"], latest)
                self.assertEqual(compact["has_recent_outcomes"], hide == "false")
                self.assertEqual(compact.pop("has_recent_outcomes"), bool(full.pop("recent_outcomes")))
                self.assertEqual(compact, full)

    def test_active_last_activity_finds_later_logs_on_completed_work(self):
        with closing(self.board.connect()) as db, write(db):
            bound = ledger.record(db, self.high, "update", self.owner, "in_progress", "Rank this.", None, [])
            for i in range(2 if self.postgres_dsn else 2048):
                latest = ledger.record(db, self.done, "log", self.owner, "done", f"Progress {i}", None, [])

        observed = []
        original = BoardQueries.last_activity

        def capture(queries, **kwargs):
            if kwargs.get("owner") == self.owner and kwargs.get("project") == "OPS":
                observed.append(kwargs.get("candidate_id"))
            return original(queries, **kwargs)

        with patch.object(BoardQueries, "last_activity", capture):
            row = self.summary(project="OPS", view="active")
        self.assertEqual(row["last_activity"]["id"], latest)
        if not self.postgres_dsn:
            self.assertIn(bound, observed)

    def test_active_last_activity_keeps_hidden_peer_updates_and_ignores_backfill(self):
        with closing(self.board.connect()) as db, write(db):
            latest = ledger.record(db, self.peer, "log", self.viewer, "ready", "Peer update.", None, [])
            imported = ledger.record(db, self.high, "log", self.owner, "in_progress", "Older.", None, [])
            db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (imported,))
        row = self.summary(project="OPS", view="active", hide_requests="true")
        self.assertEqual(row["last_activity"]["id"], latest)
        self.assertNotIn(self.peer, self.ids(row["tasks"]))

    def test_last_activity_rechecks_ranked_event_in_current_scope(self):
        with closing(self.board.connect()) as db, write(db):
            latest = ledger.record(db, self.done, "log", self.viewer, "done", "New evidence.", None, [])
            moved = ledger.record(db, self.high, "update", self.owner, "in_progress", "Transfer.", None, [])
            db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (self.viewer, self.high))
            other = ledger.record(db, self.recent_progress, "update", self.owner, "in_progress", "Other.", None, [])
            imported = ledger.record(db, self.old_progress, "log", self.owner, "in_progress", "Older.", None, [])
            db.execute("UPDATE events SET backfill = TRUE WHERE id = ?", (imported,))
            queries = BoardQueries(db, "https://board.example/", public_reader=True)
            for candidate in (None, latest, moved, other, imported, imported + 1):
                with self.subTest(candidate=candidate):
                    event = queries.last_activity(owner=self.owner, project="OPS", candidate_id=candidate)
                    self.assertEqual(event["id"], latest)

    def test_report_projects_respect_exact_archive_keys_and_restoration(self):
        with closing(self.board.connect()) as db, write(db):
            queries = BoardQueries(db, "https://board.example/", principal=self.viewer)
            key = projects.LIFECYCLE_SETTING + "OPS"
            archived = '{"archived_at":"2026-01-01","restored_at":null}'
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", (key + "2", archived))
            self.assertIn("OPS", queries.report_projects())
            db.execute("INSERT INTO board_settings (key, value) VALUES (?, ?)", (key, archived))
            self.assertNotIn("OPS", queries.report_projects())
            db.execute("UPDATE board_settings SET value = ? WHERE key = ?", ('{"restored_at":"2026-01-02"}', key))
            self.assertIn("OPS", queries.report_projects())
            mark_private(db, "OPS", [self.owner])
            self.assertNotIn("OPS", queries.report_projects())

    def test_summary_reuses_metadata_and_people_only_within_the_read(self):
        import tasks_profiles
        import tasks_storage

        args = {"view": "active", "scope": "all"}
        with (
            patch.object(tasks_profiles, "_visible_by_keys", wraps=tasks_profiles._visible_by_keys) as lookup,
            patch.object(tasks_storage, "_columns", wraps=tasks_storage._columns) as columns,
        ):
            first = self.board.action(self.client, "reports-summary", query_string=args)
        self.assertFalse(any(call.args[1] in ("tasks", "events") for call in columns.call_args_list))
        self.assertEqual(sum(self.owner in call.args[1] for call in lookup.call_args_list), 1)
        with closing(self.board.connect()) as db, write(db):
            db.execute("UPDATE board_principals SET name = 'Updated owner' WHERE ledger_key = ?", (self.owner,))
            mark_private(db, "OPS", [self.owner])
        second = self.board.action(self.client, "reports-summary", query_string=args)
        self.assertIn("Priority build", str(first))
        self.assertNotIn("Priority build", str(second))
        self.assertNotIn("Updated owner", str(first))
        self.assertIn("Updated owner", str(second))

    def test_worker_rollup_batches_receipts_for_runs_sharing_a_task(self):
        from tasks_stats import recorded_subagent_launches

        start, end = "2026-06-01T10:00:00Z", "2026-06-01T11:00:00Z"
        task = self.recent_progress

        def launch(task_id, run, at):
            ledger.record(db, task_id, "log", self.owner, "in_progress", "Started.", None, [],
                          {"audit": {"action": "worker-start", "run_id": run, "subagent": True}}, at=at)

        with closing(self.board.connect()) as db, write(db):
            queries = BoardQueries(db, "https://board.example/", public_reader=True)
            steps = []
            # One missing receipt, a repeated launch at the upper time bound and a mismatched task.
            for run in range(1, 129):
                db.execute("""
                    INSERT INTO worker_runs (id, task_id, worker, role, brief, effort, status, handle,
                                             assigned_at, started_at)
                    VALUES (?, ?, ?, 'build', 'Check.', 'medium', 'running', 'fixture', ?, ?)
                """, (run, task, self.viewer, start, start))
                if run == 1:
                    launch(self.waits[0], run, start)
                else:
                    launch(task, run, end if run == 3 else start)
                if run == 2:
                    launch(task, run, end)
                if run not in (32, 128):
                    continue

                ticks = []
                if not isinstance(db, Postgres):
                    db.set_progress_handler(lambda: ticks.append(1), 100)
                try:
                    rows, _, _ = queries.project_reports("active", None, None, "T", False, None, summary_view="active")
                finally:
                    if not isinstance(db, Postgres):
                        db.set_progress_handler(None, 0)
                        steps.append(len(ticks))
                self.assertEqual([(r["dri"], r["recorded_runs"], r["launched_builds"], r["running_builds"])
                                  for r in rows if r["recorded_runs"]], [(self.owner, run, run, run)])
            # Four times as many runs should stay well below a quadratic increase in SQLite VM work.
            if steps:
                self.assertLess(steps[1], 8 * steps[0])
            scope = ("SELECT id FROM tasks WHERE project_prefix = ?", ("T",))
            self.assertEqual(recorded_subagent_launches(db, (start, end), scope), 126)
            self.assertEqual(recorded_subagent_launches(db, (end, "2026-06-01T12:00:00Z"), scope), 2)

    def test_active_owner_rollup_reuses_only_the_required_current_fields(self):
        with closing(self.board.connect()) as db:
            traced = Mock(spec=type(db), wraps=db)
            queries = BoardQueries(traced, "https://board.example/", public_reader=True)
            postgres = isinstance(db, Postgres)
            for view in ("active", "all"):
                with self.subTest(view=view):
                    traced.execute.reset_mock()
                    rows, _, _ = queries.project_reports(view, None, None, "OPS", False, None, summary_view="active")
                    owner = next(row for row in rows if row["dri"] == self.owner)
                    self.assertEqual(owner["unfinished_count"], 5)
                    sql, args = next(call.args for call in traced.execute.call_args_list
                                     if "legacy_waits AS" in call.args[0])
                    if postgres and view == "all":
                        self.assertNotIn("current AS MATERIALIZED", sql)
                        continue
                    explain = "EXPLAIN " if postgres else "EXPLAIN QUERY PLAN "
                    plan = db.execute(explain + sql, args).fetchall()
                    steps = [row["QUERY PLAN"].strip() if postgres else row[3] for row in plan]
                    self.assertIn("CTE current" if postgres else "MATERIALIZE current", steps)
                    self.assertIn(
                        "current AS MATERIALIZED ( SELECT id, dri, state, display_state, at, context, "
                        "waiting_on, project_prefix",
                        " ".join(sql.split()),
                    )

    def test_pooled_active_owner_query_matches_the_ordinary_connection(self):
        with closing(self.board.connect()) as db:
            queries = BoardQueries(db, "https://board.example/", principal=self.viewer)
            for project in ("T", None):
                args = dict(view="active", before=None, limit=10, project=project, summary=True, viewer=self.viewer)
                expected = queries.reports(**args)
                if not isinstance(db, Postgres):
                    with closing(self.board.connect()) as fresh:
                        other = BoardQueries(fresh, "https://board.example/", principal=self.viewer)
                        self.assertEqual(other.reports(**args), expected)
                    continue
                with patch.object(db, "release", Mock()), patch.object(db, "prepared_read", wraps=db.prepared_read) as read:
                    self.assertEqual(queries.reports(**args), expected)
                    self.assertTrue(read.called)

    def test_active_outcomes_batch_only_the_combined_postgres_page(self):
        with closing(self.board.connect()) as db:
            traced = Mock(spec=type(db), wraps=db)
            queries = BoardQueries(traced, "https://board.example/", public_reader=True)
            for project, view, size in (("OPS", "active", 3), (None, "all", 3), (None, "active", 3), (None, "active", 10)):
                with self.subTest(project=project, view=view, size=size):
                    queries.report_preview_limit = size
                    traced.execute.reset_mock()
                    result = queries.reports(view=view, before=None, limit=1, project=project, summary=True)
                    owner, = result["items"]
                    batches = [call.args[1] for call in traced.execute.call_args_list
                               if "WITH selected_owners(" in call.args[0]]
                    if project is None and view == "active" and isinstance(db, Postgres):
                        bindings, = batches
                        *bindings, bound_size = bindings
                        self.assertEqual(bound_size, size)
                        self.assertEqual(set(bindings[::2]), {"OPS", "T"})
                        self.assertEqual(set(bindings[1::2]), {owner["owner"]})
                        self.assertFalse(any("WITH completions AS" in call.args[0]
                                             for call in traced.execute.call_args_list))
                    else:
                        self.assertEqual(batches, [])

    def test_active_project_outcomes_resume_below_the_last_visible_row(self):
        people = [f"raft:agent:owner-{i}" for i in range(6)]
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Example", self.viewer)
            for person in people:
                self.create(db, "Ongoing", "in_progress", project="LAB", owner=person)
            tasks = [self.create(db, "Result", "done", project="LAB", owner=person) for person in people]

            def record(index, action):
                return ledger.record(db, tasks[index], action, self.viewer, "done", "Result", None, [],
                                     at="2026-12-20T00:00:00Z")

            oldest = record(-1, "done")
            deleted = record(-1, "decide")
            db.execute("INSERT INTO activity_deletions VALUES (?, ?, ?)", (deleted, self.viewer, ledger.timestamp()))
            below = record(-1, "decide")
            cutoff = record(-1, "done")
            for i in range(35):
                record(i % 5, "done" if i % 2 else "decide")

            queries = BoardQueries(db, "https://board.example/", public_reader=True)
            for surplus in (False, True):
                # Six owners × three slots × two. Row 37 must survive even
                # when row 36 belongs to an owner whose preview was full.
                if surplus:
                    db.execute("UPDATE events SET task_id = ? WHERE id = ?", (tasks[0], cutoff))
                with patch.object(queries, "recent_report_outcomes", wraps=queries.recent_report_outcomes) as resume:
                    page = queries.reports(view="active", before=None, limit=6, project="LAB", summary=True)
                if isinstance(db, Postgres):
                    self.assertEqual(resume.call_count, len(people))
                else:
                    resume.assert_called_once_with(people[-1], "LAB", exclude_requests="", before_id=cutoff,
                                                   limit=3 if surplus else 2)
                previews = {row["owner"]: self.ids(row["recent_outcomes"]) for row in page["items"]}
                self.assertEqual(previews[people[-1]], [below, oldest] if surplus else [cutoff, below, oldest])

    def test_active_project_outcome_scan_respects_scope_and_peer_filter(self):
        with closing(self.board.connect()) as db, write(db):
            self.create(db, "Other owner", "in_progress", project="OPS", owner="raft:agent:other")
            peer = ledger.record(db, self.peer, "decide", self.owner, "done", "Peer", None, [])
            projects.register(db, "LAB", "Restricted", self.owner)
            mark_private(db, "LAB", [self.owner])
            hidden = self.create(db, "Hidden", "done", project="LAB")
            ledger.record(db, hidden, "done", self.owner, "done", "Private", None, [])
            queries = BoardQueries(db, "https://board.example/", public_reader=True)

            def read(project="OPS", view="active", summary=True, limit=10, **kwargs):
                return queries.reports(view=view, before=None, limit=limit, project=project, summary=summary, **kwargs)

            with patch.object(queries, "active_project_outcomes", wraps=queries.active_project_outcomes) as batch:
                read(project=None)
                read(view="all")
                read(summary=False)
                read(limit=1)
                queries.report_outcome_presence = True
                read()
                queries.report_outcome_presence = False
                batch.assert_not_called()
                for hide in (False, True):
                    page = read(hide_requests=hide)
                    row = next(item for item in page["items"] if item["owner"] == self.owner)
                    self.assertEqual(self.ids(row["recent_outcomes"]), [] if hide else [peer])
                self.assertEqual(batch.call_count, 0 if isinstance(db, Postgres) else 2)

    def test_active_project_outcomes_follow_current_owner_across_pages(self):
        people = [f"raft:agent:reader-{i}" for i in range(5)]

        def previews():
            rows = self.rows("reports", project="LAB", view="active", summary="true")
            self.assertCountEqual([row["owner"] for row in rows], people)
            return {row["owner"]: self.ids(row["recent_outcomes"]) for row in rows}

        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Example", self.viewer)
            for person in people:
                self.create(db, "Ongoing", "in_progress", project="LAB", owner=person)
            task = self.create(db, "Delivered", "done", project="LAB", owner=people[0])
            first = ledger.record(db, task, "done", people[0], "done", "First", None, [])
        self.assertEqual(previews()[people[0]], [first])
        with closing(self.board.connect()) as db, write(db):
            db.execute("UPDATE tasks SET dri = ? WHERE id = ?", (people[1], task))
            fresh = ledger.record(db, task, "decide", people[1], "done", "Updated", None, [])
        self.assertEqual(previews(), {person: [fresh, first] if person == people[1] else [] for person in people})

    def test_combined_outcomes_filter_before_ranking_by_event_id(self):
        def recent(**params):
            return self.ids(self.summary(view="active", scope="all", **params)["recent_outcomes"])

        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "LAB", "Restricted project", self.owner)
            mark_private(db, "LAB", [self.owner])
            hidden = self.create(db, "Hidden task", "in_progress", project="LAB")
            ids = [
                ledger.record(db, task, action, self.owner, "done", "Result", None, [],
                              at=f"202{6 - index}-01-01T00:00:00Z")
                for index, (task, action) in enumerate([
                    (self.ready, "done"), (self.waits[0], "decide"), (self.parked, "done"),
                    (self.peer, "done"), (hidden, "done"),
                ])
            ]
        self.assertEqual(recent(preview_limit=10), ids[3::-1])
        self.assertEqual(recent(), [ids[3], ids[2], ids[1]])
        self.assertEqual(recent(hide_requests="true"), [ids[2], ids[1], ids[0]])
        with closing(self.board.connect()) as db, write(db):
            fresh = ledger.record(db, self.waits[1], "done", self.owner, "done", "New result", None, [])
        self.assertEqual(recent(), [fresh, ids[3], ids[2]])

    def test_compact_cross_project_priority_page_and_overflow_agree(self):
        active = self.rows("reports", summary="true", view="active", scope="all")
        row, = active
        self.assertEqual(row["owner"], self.owner)
        self.assertEqual(self.ids(row["tasks"]), [self.question, self.high, self.recent_progress])
        self.assertTrue(row["tasks"][0]["summary_needs_decision"])
        self.assertEqual(row["tasks"][0]["note"], "")
        self.assertEqual(row["task_count"], 19)
        self.assertEqual(row["task_counts"]["waiting"], 13)
        self.assertEqual(row["project_unfinished_counts"], {"T": 16, "OPS": 5})
        overflow = self.rows("tasks", current_work="all", scope="all", dri=self.owner)
        self.assertEqual(len(overflow), row["task_count"])
        self.assertIn(self.waits[0], self.ids(overflow))
        self.assertNotIn(self.ready, self.ids(overflow))
        unfinished = self.rows("tasks", unfinished="true", project="OPS", dri=self.owner)
        self.assertEqual(len(unfinished), row["project_unfinished_counts"]["OPS"])
        self.assertIn(self.parked, self.ids(unfinished))
        self.assertNotIn(self.done, self.ids(unfinished))

    def test_preview_size_is_independent_of_pagination_and_preserves_visible_totals(self):
        with closing(self.board.connect()) as db, write(db):
            for index in range(12):
                self.create(db, f"Work {index}", "in_progress")
            for index in range(4):
                goals.create_goal_ticket(db, "T", self.owner, "standing", f"Goal {index}", None, "[]")
            events = [
                ledger.record(db, task, "done", self.owner, "done", "Finished", None, [])
                for task in [*self.waits, self.parked]
            ]

        public = self.client.application.test_client()
        for scope in ({"project": "T"}, {"scope": "all"}):
            query = {"view": "active", **scope}
            default = self.summary(**query)
            self.assertEqual(default, self.summary(**query, preview_limit=3))
            self.assertEqual(len(default["tasks"]), 3)
            expected = events if "scope" in scope else events[:-1]
            for size in (1, 10):
                args = {**query, "preview_limit": size}
                row = self.summary(**args)
                self.assertEqual(len(row["tasks"]), size)
                self.assertEqual(row["tasks"][0]["id"], self.question)
                self.assertTrue(row["tasks"][0]["summary_needs_decision"])
                self.assertEqual(row["task_count"], default["task_count"])
                self.assertEqual(len(row["goals"]), 4)
                self.assertEqual(self.ids(row["recent_outcomes"]), expected[::-1][:size])
                result = self.board.action(self.client, "reports-summary", query_string=args)
                self.assertIn(row, result["items"])
                response = self.board.call(public, "/api/v1/reports", query_string={**args, "summary": "true"})
                visible = next(item for item in response.json["items"] if item["owner"] == self.owner)
                self.assertEqual(len(visible["tasks"]), size)
                self.assertNotIn(self.question, self.ids(visible["tasks"]))
                self.assertEqual(self.ids(visible["recent_outcomes"]), expected[::-1][:size])

    def test_invalid_report_preview_limits(self):
        for value in ("0", "11", "-1", "1.5", "many", ""):
            args = {"preview_limit": value}
            self.board.call(self.client, "/api/v1/reports", query_string=args, status=400)
            self.board.action(self.client, "reports-summary", query_string=args, status=400)

    def test_signed_summary_requires_authentication_and_valid_filters(self):
        self.board.action(self.client, "reports-summary", query_string={"scope": "all", "project": "T"}, status=400)
        self.board.action(self.client, "reports-summary", query_string={"limit": 21}, status=400)
        self.board.action(self.client.application.test_client(), "reports-summary", status=401)

    def test_public_active_ranks_only_displayable_work_and_preserves_signed_reservations(self):
        public = self.board.app(portal_reader=True).test_client()
        ranked = BoardQueries.summary_ranked_rows
        states = set()

        def capture(rows, tasks):
            states.update(row["state"] for row in rows)
            return ranked(rows, tasks)

        with patch.object(BoardQueries, "summary_ranked_rows", staticmethod(capture)):
            def public_row(project):
                response = self.board.call(public, "/api/v1/reports", query_string={
                    "summary": "true", "view": "active", "project": project,
                })
                return next(row for row in response.json["items"] if row["owner"] == self.owner)

            scoped = public_row("T")
            self.assertEqual(self.ids(scoped["tasks"]), [self.recent_progress])
            self.assertEqual(scoped["task_count"], 16)
            self.assertEqual(self.ids(public_row("OPS")["tasks"]), [self.high, self.old_progress, self.peer])
            self.assertEqual(states, {"in_progress", "ready"})

        signed = self.summary(view="active", project="T")
        self.assertEqual(self.ids(signed["tasks"]), [self.question, self.recent_progress])
        self.assertTrue(signed["tasks"][0]["summary_needs_decision"])

    def test_active_scoped_and_peer_filter(self):
        self.assertEqual(self.ids(self.summary(view="active", project="OPS")["tasks"]),
                         [self.high, self.old_progress, self.peer])
        hidden = self.summary(view="active", project="OPS", hide_requests="true")
        self.assertEqual(self.ids(hidden["tasks"]), [self.high, self.old_progress])
        self.assertEqual(hidden["task_count"], 2)
        self.assertEqual(hidden["project_unfinished_counts"]["OPS"], 4)
        self.assertEqual(self.ids(self.rows("tasks", current_work="all", project="OPS", dri=self.owner,
                                           hide_requests="true")), [self.old_progress, self.high])

    def test_all_reserves_only_one_viewer_wait_and_still_fills_with_ordinary_work(self):
        with closing(self.board.connect()) as db, write(db):
            for index in range(4):
                newest = self.create(db, f"Viewer decision {index}", "human_review",
                                     waiting_on=self.viewer, priority="high")
        row = self.summary(view="all", project="T")
        self.assertEqual(self.ids(row["tasks"]), [newest, self.recent_progress, self.other_question])
        self.assertEqual(row["task_count"], 20)

    def test_meaningful_owner_update_breaks_priority_ties(self):
        with closing(self.board.connect()) as db, write(db):
            ledger.record(db, self.old_progress, "log", self.owner, "in_progress", "Checked the source.", None, [],
                          {"activity_details": "Verified evidence."}, at="2099-11-20T10:00:00Z")
            ledger.record(db, self.recent_progress, "log", self.owner, "in_progress", "Watcher check.", None, [],
                          {"watcher_measurements": {}}, at="2099-11-21T10:00:00Z")
        row = self.summary(view="active", scope="all")
        self.assertEqual(self.ids(row["tasks"]), [self.question, self.high, self.old_progress])

    def test_signed_ready_peer_ask_can_use_the_reserved_slot(self):
        self.board.provider.issued.discard("Blake")
        self.client, viewer = self.board.login(self.board.app(portal_reader=True), "Blake")
        self.assertEqual(viewer, self.owner)
        row = self.summary(view="active", scope="all")
        self.assertEqual(self.ids(row["tasks"]), [self.peer, self.high, self.recent_progress])

    def test_public_summary_requires_sqlite_and_an_unfiltered_finite_page(self):
        args = dict(names={"Legacy": "Legacy"}, view="active", summary_view="active", before=None,
                    limit=10, hide_requests=False, personal_owner=None, owner=None, watcher=None, viewer=None)
        other = BoardQueries(Mock(spec=Postgres), "https://board.example/", public_reader=True)
        self.assertFalse(other.fits_public_summary(**args))
        with closing(self.board.connect()) as db:
            queries = BoardQueries(db, "https://board.example/", public_reader=True)
            for key in ("limit", "owner", "personal_owner", "watcher", "viewer"):
                with self.subTest(key=key):
                    self.assertFalse(queries.fits_public_summary(**{**args, key: None if key == "limit" else "Legacy"}))

    def test_public_summary_uses_resolved_roster_only_on_a_fitting_first_page(self):
        # Two configured subjects resolve to the same legacy owner.
        roster = {str(UUID(int=i)): "Legacy" for i in (1, 2)}
        app = self.board.app(portal_reader=True, project_roster=roster)
        public = app.test_client()
        self.board.provider.issued.discard("Avery")
        signed, _ = self.board.login(app, "Avery")
        with closing(self.board.connect()) as db, write(db):
            self.create(db, "Current", "in_progress", owner="Legacy")
            self.assertEqual(list(projects.roster_owners(db, roster)), ["Legacy"])

        def read(client, shared=False, **args):
            params = dict(view="active", summary="true", limit=1, project="T")
            params.update(args)
            if "scope" in params:
                del params["project"]
            with patch.object(BoardQueries, "roster_summary_rows", autospec=True,
                              side_effect=BoardQueries.roster_summary_rows) as joined:
                result = self.board.call(client, "/api/v1/reports", query_string=params)
                self.assertEqual(joined.call_count, int(shared and not self.postgres_dsn))
                return result.json

        row = read(public, shared=True)["items"][0]
        self.assertEqual(row["profile"], projects.roster_profile("Legacy", "Legacy"))
        read(signed)
        read(public, before="A")
        read(public, hide_requests="true")
        read(public, preview_limit=1)
        read(public, scope="all")
        read(public, project="OPS")
        read(public, view="all")
        read(public, summary="false")
        read(self.board.app(portal_reader=True).test_client())

        # A registered local writer expands the bound even without visible work.
        with closing(self.board.connect()) as db, write(db):
            db.execute("INSERT INTO local_dris(actor, owner, project, name) VALUES (?, ?, 'T', 'Local')",
                       (self.waiting_owner, self.viewer))
        self.assertIsNone(read(public)["next_cursor"])
        read(public, shared=True, limit=2)

    def test_public_roster_preview_matches_separate_reads_after_updates(self):
        roster = {str(UUID(int=i)): f"Owner{i}" for i in range(8)}
        client = self.board.app(portal_reader=True, project_roster=roster).test_client()
        now = "2026-12-27T05:25:00Z"

        def check(at=now, **args):
            params = dict(project="T", view="active", summary="true", **args)
            with patch.object(ledger, "timestamp", return_value=at):
                response = self.board.call(client, "/api/v1/reports", query_string=params)
                with patch.object(BoardQueries, "fits_public_summary", return_value=False):
                    reference = self.board.call(client, "/api/v1/reports", query_string=params)
            self.assertEqual(response.data, reference.data)
            return {row["owner"]: row for row in response.json["items"]}

        with closing(self.board.connect()) as db, write(db), patch.object(ledger, "timestamp", return_value=now):
            for name in roster.values():
                self.create(db, "Inspect", "in_progress", owner=name)
            done = self.create(db, "Archived", "done", owner="Owner0")
            peer = self.create(db, "Review", "ready", owner="Owner1")
            db.execute("INSERT INTO peer_asks (task_id, source_task_id, requester, recipient) VALUES (?, ?, ?, ?)",
                       (peer, done, "Owner0", "Owner1"))
            goals.save_standing(db, "T", "Owner0", "Initial goal", create=True)
        first = check()
        self.assertEqual(len(first), 8)
        self.assertIn(peer, [t["id"] for t in first["Owner1"]["tasks"]])
        check(limit=20, profiles="by_id")
        with closing(self.board.connect()) as db, write(db):
            db.execute("""
                INSERT INTO worker_runs(id, task_id, worker, role, brief, effort, status, handle,
                                        assigned_at, started_at, reported_at)
                VALUES (1, ?, 'Builder', 'build', 'Inspect', 'medium', 'reported', 'fixture', ?, ?, ?)
            """, (done, now, now, now))
            ledger.record(db, done, "log", "Owner1", "done", "Started", None, [],
                          {"audit": {"action": "worker-start", "run_id": 1, "subagent": True}}, at=now)
            db.execute("""
                INSERT INTO goal_outcomes(goal_id, project, owner, author, title, state)
                VALUES ('route', 'T', 'Owner0', 'Owner0', 'Updated goal', 'open')
            """)
        changed = check(limit=20)
        self.assertEqual(changed["Owner1"]["worker_counts"]["recorded"], 1)
        self.assertIn("Updated goal", [g["title"] for g in changed["Owner0"]["goals"]])
        later = check("2026-12-28T05:25:01Z")
        self.assertLess(later["Owner0"]["activity_count_24h"], changed["Owner0"]["activity_count_24h"])

    def test_overflow_matches_roster_scoped_summary_across_projects(self):
        roster = {self.board.provider.people["Avery"]["sub"]: "Avery"}
        app = self.board.app(portal_reader=True, project_roster=roster)
        self.board.provider.issued.discard("Avery")
        self.client, viewer = self.board.login(app, "Avery")
        self.assertEqual(viewer, self.viewer)
        row = self.summary(view="active", scope="all")
        self.assertEqual(row["project_unfinished_counts"], {"OPS": 5})
        self.assertEqual(row["task_count"], 3)
        items = self.rows("tasks", current_work="all", scope="all", dri=self.owner)
        self.assertEqual(set(self.ids(items)), {self.high, self.old_progress, self.peer})

    def test_watching_links_reconcile_for_a_followed_human_outside_the_roster(self):
        roster = {self.board.provider.people["Avery"]["sub"]: "Avery"}
        app = self.board.app(portal_reader=True, project_roster=roster)
        self.board.provider.issued.discard("Avery")
        self.client, _ = self.board.login(app, "Avery")
        with closing(self.board.connect()) as db, write(db):
            watched = self.create(db, "Explicit watch", "in_progress", owner=self.waiting_owner)
            for index in range(3):
                self.create(db, f"Followed work {index}", "in_progress", owner=self.waiting_owner)
        headers = {"Origin": fixtures.ORIGIN}
        self.board.call(self.client, "/api/v1/assignee/watch", method="POST", headers=headers,
                        query_string={"owner": self.waiting_owner, "project": "T"}, json={"watch": True})
        self.board.call(self.client, f"/api/v1/tasks/{watched}/watch", method="POST", headers=headers, json={"watch": True})
        row, = self.rows("reports", summary="true", view="watching", scope="all")
        signed = self.board.action(self.client, "reports-summary", query_string={"view": "watching", "scope": "all"})
        self.assertEqual(signed["items"], [row])
        self.assertEqual((row["task_count"], row["project_unfinished_counts"]["T"]), (4, 5))
        self.assertEqual(self.ids(row["watched_tickets"]["items"]), [watched])
        overflow = self.rows("tasks", watching="true", current_work="all", scope="all", dri=self.waiting_owner)
        self.assertEqual(len(overflow), row["task_count"])
        self.assertNotIn(watched, self.ids(overflow))
        unfinished = self.rows("tasks", watching="true", unfinished="true", project="T", dri=self.waiting_owner)
        self.assertEqual(len(unfinished), row["project_unfinished_counts"]["T"])
        self.assertEqual(self.ids(unfinished).count(watched), 1)

    def test_all_fills_with_waits_and_legacy_page_keeps_its_contract(self):
        owner = next(row for row in self.rows("reports", summary="true", view="all", project="T")
                     if row["owner"] == self.waiting_owner)
        self.assertEqual(len(owner["tasks"]), 1)
        active = self.summary(view="active", project="T")
        self.assertEqual(self.ids(active["tasks"]), [self.question, self.recent_progress])
        all_tasks = self.summary(view="all", project="T")["tasks"]
        self.assertEqual(self.ids(all_tasks),
                         [self.question, self.recent_progress, self.other_question])
        self.assertNotIn("summary_needs_decision", all_tasks[-1])
        legacy = next(row for row in self.rows("reports", view="all", project="T") if row["owner"] == self.owner)
        self.assertGreater(len(legacy["tasks"]), 3)
        self.assertNotIn("project_unfinished_counts", legacy)

    def test_goal_overflow_matches_the_visible_owner_in_each_scope(self):
        roster = {self.board.provider.people["Avery"]["sub"]: "Avery"}
        app = self.board.app(portal_reader=True, project_roster=roster)
        self.board.provider.issued.discard("Avery")
        self.client, _ = self.board.login(app, "Avery")
        with closing(self.board.connect()) as db, write(db):
            board_goal = goals.create_goal_ticket(db, "T", self.waiting_owner, "standing", "Followed goal", None, "[]")
            watched = goals.create_goal_ticket(db, "T", self.waiting_owner, "milestone", "Watched goal", "2099-01-01", "[]")
            operations_goal = goals.create_goal_ticket(db, "OPS", self.waiting_owner, "standing", "Operations goal", None, "[]")
            completed = goals.create_goal_ticket(db, "OPS", self.waiting_owner, "milestone", "Completed goal", "2099-02-01", "[]")
            ledger.record(db, completed, "done", self.waiting_owner, "done", "Completed", None, [])
            personal = goals.create_goal_ticket(db, "T", self.viewer, "standing", "Personal goal", None, "[]")
            ledger.record(db, board_goal, "start", self.waiting_owner, "in_progress", "Started a check", None, [])
            ledger.record(db, board_goal, "park", self.waiting_owner, "parked", "Checked the goal", None, [])

        def activity(owner, **scope):
            return self.board.call(self.client, "/api/v1/reports/goal-activity", query_string={"owner": owner, **scope}).json["items"]

        self.assertEqual(self.ids(activity(self.waiting_owner, scope="all")), [operations_goal])
        self.assertEqual(self.ids(activity(self.viewer, project="T")), [personal])
        self.assertEqual(activity(self.waiting_owner, scope="all", watching="true"), [])
        headers = {"Origin": fixtures.ORIGIN}
        self.board.call(self.client, "/api/v1/assignee/watch", method="POST", headers=headers,
                        query_string={"owner": self.waiting_owner, "project": "T"}, json={"watch": True})
        self.board.call(self.client, f"/api/v1/tasks/{watched}/watch", method="POST", headers=headers, json={"watch": True})

        items = activity(self.waiting_owner, scope="all", watching="true")
        self.assertCountEqual(self.ids(items), [operations_goal, board_goal])
        scoped, = activity(self.waiting_owner, project="T", watching="true")
        self.assertEqual((scoped["id"], scoped["starts"], scoped["completed_checks"]), (board_goal, 1, 1))
        row = next(row for row in self.rows("reports", summary="true", view="watching", scope="all")
                   if row["owner"] == self.waiting_owner)
        self.assertCountEqual([item["key"] for item in items], [goal["ticket"] for goal in row["goals"]])

        board_goal_key = scoped["key"]
        self.board.call(self.client, f"/api/v1/goals/{board_goal_key}/watch", method="POST", headers=headers,
                        json={"watch_mode": "summary_only"})
        self.assertEqual(self.ids(activity(self.waiting_owner, scope="all", watching="true")), [operations_goal])
        row = next(row for row in self.rows("reports", summary="true", view="watching", scope="all")
                   if row["owner"] == self.waiting_owner)
        self.assertCountEqual(self.ids(row["watched_tickets"]["items"]), [watched, board_goal])


if __name__ == "__main__":
    unittest.main()
