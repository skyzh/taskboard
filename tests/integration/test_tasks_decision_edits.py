"""Storage contracts for decision answer edits before any route opts in."""

from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import tasks_core as ledger
import tasks_decision_edits as answers
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage as storage
import test_tasks_service as fixtures


AT = "2026-11-30T15:00:00Z"
LATER = "2026-11-30T15:01:00Z"


def replay_answer_edit(test, connect):
    with closing(connect()) as author, closing(connect()) as reader:
        def decision(*, tracked=True):
            with storage.write(author):
                task = storage.insert_id(author, """
                    INSERT INTO tasks (title, dri, brief) VALUES ('Export', 'Avery', '')
                    """, ())
                request = ledger.record(
                    author, task, "assign-human", "Avery", "human_review", "Choose format", "Sam", [],
                    {"choices": ["CSV", "JSON"]}, at=AT,
                )
                answer = ledger.record(
                    author, task, "decide", "Sam", "ready", "Original answer", None, [],
                    {"request_event_id": request, "choice": "CSV", "activity_details": "Original rationale"},
                    at=AT,
                )
                test.assertFalse(answers.track_new_answer(author, task, answer, request))
                if tracked:
                    test.assertTrue(answers.track_new_answer(author, task, request, answer))
            return task, request, answer

        def edit(key, generation=1, actor="Sam", **changes):
            task, request, answer = key
            content = {"note": "Corrected answer", "choice": "JSON", "other": False, "details": "New rationale"}
            return answers.edit_answer(
                author, task_id=task, request_id=request, answer_id=answer, generation=generation, actor=actor,
                at=LATER, **(content | changes),
            )

        def view(key):
            with storage.read(reader):
                return answers.current_answers(reader, (key[2],)).get(key[2])

        legacy = decision(tracked=False)
        test.assertIsNone(view(legacy))
        with test.assertRaises(LookupError):
            edit(legacy)

        read_wins = decision()
        first = view(read_wins)
        test.assertTrue(answers.authorize_disclosure(
            reader, {read_wins[2]: first["generation"]}, viewer="Avery", at=AT,
        ))
        with test.assertRaises(answers.EditConflict):
            edit(read_wins)
        test.assertEqual(view(read_wins)["lock_reason"], "disclosure")

        edit_wins = decision()
        stale = view(edit_wins)
        with test.assertRaises(LookupError):
            edit(edit_wins, actor="Avery")
        with test.assertRaises(LookupError):
            edit((edit_wins[0], read_wins[1], edit_wins[2]))
        test.assertTrue(answers.authorize_disclosure(
            reader, {edit_wins[2]: stale["generation"]}, viewer="Sam", at=AT,
        ))
        test.assertIsNone(view(edit_wins)["locked_at"])
        with test.assertRaises(ValueError):
            edit(edit_wins, choice="XML")
        second = edit(edit_wins)
        test.assertEqual(edit(edit_wins, generation=2), second)
        with test.assertRaises(answers.EditConflict):
            edit(edit_wins)
        test.assertEqual((second["generation"], second["answered_at"], second["corrected_at"]), (2, AT, LATER))
        test.assertEqual((second["note"], json.loads(second["context"])), (
            "Corrected answer", {"request_event_id": edit_wins[1], "choice": "JSON", "activity_details": "New rationale"},
        ))

        untouched = decision()
        test.assertFalse(answers.authorize_disclosure(
            reader, {untouched[2]: 1, edit_wins[2]: stale["generation"]}, viewer="Avery", at=LATER,
        ))
        test.assertIsNone(view(edit_wins)["locked_at"])
        test.assertIsNone(view(untouched)["locked_at"])
        test.assertTrue(answers.authorize_disclosure(
            reader, {edit_wins[2]: second["generation"]}, viewer="Avery", at=LATER,
        ))
        with test.assertRaises(answers.EditConflict):
            edit(edit_wins, generation=2)

        original = author.execute("SELECT note, context FROM events WHERE id = ?", (edit_wins[2],)).fetchone()
        test.assertEqual((original["note"], json.loads(original["context"])["choice"]), ("Original answer", "CSV"))
        test.assertEqual(ledger.get_task(author, edit_wins[0])["event_id"], edit_wins[2])
        test.assertEqual(author.execute("SELECT value FROM board_settings WHERE key = 'revision'").fetchone()[0], "1")
        correction = author.execute("""
            SELECT generation, actor, note FROM decision_answer_corrections WHERE answer_event_id = ?
            """, (edit_wins[2],)).fetchone()
        test.assertEqual((correction["generation"], correction["actor"], correction["note"]),
                         (2, "Sam", "Corrected answer"))

        with storage.write(author):
            answers.freeze_answers(author, (untouched[2],), reason="pickup", at=AT)
        test.assertEqual(view(untouched)["lock_reason"], "pickup")
        test.assertTrue(answers.authorize_disclosure(reader, {untouched[2]: 1}, viewer="Avery", at=LATER))
        with test.assertRaises(answers.EditConflict):
            edit(untouched)
        test.assertEqual(view(untouched)["locked_at"], AT)

        started = decision()
        with storage.write(author):
            ledger.record(author, started[0], "start", "Avery", "in_progress", "Use the answer", None, [], at=AT)
        with test.assertRaises(answers.EditConflict):
            edit(started)


class DecisionEditsTest(unittest.TestCase):
    def test_exact_orderings(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.sqlite3"
            path.touch()

            def connect():
                return storage.open_sqlite(path)

            with closing(connect()) as db, storage.write(db):
                ledger.ensure_schema(db)
                db.execute(ledger.BOARD_SETTINGS_SCHEMA)
                for statement in answers.SCHEMA:
                    db.execute(statement)
            replay_answer_edit(self, connect)


class DecisionHttpFixture:
    def __init__(self, board, app, connect):
        self.board = board
        self.app = app
        self.connect = connect
        self.owner, self.owner_id = board.login(app, "Avery")
        self.responder, self.responder_id = board.login(app, "Sam")
        with closing(connect()) as db, storage.write(db):
            for statement in answers.SCHEMA:
                db.execute(statement)

    def decision(self, *, tracked=True):
        board, owner, responder = self.board, self.owner, self.responder
        reference = board.action(owner, "create-task", {
            "title": "Pick a format", "step": "Review the export.",
        })["receipt"].split()[0]
        board.action(owner, "advance-task", {
            "id": reference, "transition": "start", "note": "Review the export.",
        })
        board.action(owner, "advance-task", {
            "id": reference, "transition": "assign-human", "note": "Which format?",
            "on": self.responder_id, "options": '["CSV", "JSON"]',
        })
        path = f"/api/v1/tasks/{reference}"
        question = board.call(responder, path).json["task"]["decision_request_id"]
        board.call(responder, f"{path}/decision", method="POST", json={
            "request_id": question, "choice": "CSV", "note": "Original HTTP answer.",
            "details": "Original HTTP rationale.",
        })
        with closing(self.connect()) as db, storage.write(db):
            task_id = projects.resolve(db, reference)
            answer = ledger.get_task(db, task_id)["event_id"]
            if tracked and not answers.track_new_answer(db, task_id, question, answer):
                raise AssertionError("Could not track the fixture's exact decision answer.")
        return reference, task_id, question, answer

    def path(self, key, route):
        reference, _, _, answer = key
        if route == "ticket":
            return f"/api/v1/tasks/{reference}"
        if route == "activity":
            return f"/api/v1/activity/{answer}"
        return f"/api/v1/tasks/{reference}/history/{answer}"

    def edit(self, key, generation):
        _, task_id, question, answer = key
        with closing(self.connect()) as db:
            return answers.edit_answer(
                db, task_id=task_id, request_id=question, answer_id=answer, generation=generation,
                actor=self.responder_id, at=LATER, note="Corrected HTTP answer.",
                choice="JSON", other=False, details="Corrected HTTP rationale.",
            )

    def saved(self, key):
        with closing(self.connect()) as db:
            return answers.current_answers(db, (key[3],))[key[3]]

    def enable(self):
        self.app.testing = True
        self.app.extensions["decision_answer_replay"] = True


def replay_http_answer_edit(test, fixture):
    fixture.enable()
    authorize = answers.authorize_disclosure
    for route in ("ticket", "activity", "history"):
        with test.subTest(route=route):
            key = fixture.decision()
            answer_id = key[3]
            observations = []
            viewer = fixture.app.test_client() if route == "activity" else fixture.owner

            def race(db, generations, **options):
                if not observations:
                    fixture.edit(key, 1)
                allowed = authorize(db, generations, **options)
                observations.append((generations, options["viewer"], allowed))
                return allowed

            with patch.object(answers, "authorize_disclosure", side_effect=race):
                response = fixture.board.call(viewer, fixture.path(key, route))
            principal = None if route == "activity" else fixture.owner_id
            test.assertEqual(observations, [({answer_id: 1}, principal, False), ({answer_id: 2}, principal, True)])
            test.assertNotIn("Original HTTP", response.get_data(as_text=True))
            item = response.json
            if route == "ticket":
                task = item["task"]
                test.assertEqual((task["event_id"], task["state"], task["note"], task["context"]["choice"]),
                                 (answer_id, "ready", "JSON · Corrected HTTP answer.", "JSON"))
            elif route == "activity":
                test.assertEqual((item["id"], item["note"], item["details"], item["context"]["choice"]),
                                 (answer_id, "Corrected HTTP answer.", "Corrected HTTP rationale.", "JSON"))
            else:
                test.assertEqual((item["event"]["id"], item["state"], item["note"]),
                                 (answer_id, "ready", "Corrected HTTP answer."))
            test.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")
            with test.assertRaises(answers.EditConflict):
                fixture.edit(key, 2)


class DecisionEditsHttpTest(unittest.TestCase):
    def setUp(self):
        board = fixtures.TasksServiceTest()
        board.setUp()
        self.addCleanup(board.doCleanups)
        self.fixture = DecisionHttpFixture(board, board.app(portal_reader=True), lambda: storage.open_sqlite(board.database))

    def test_edit_wins_and_stale_http_payload_is_rebuilt(self):
        replay_http_answer_edit(self, self.fixture)

    def test_default_legacy_and_visibility_boundaries(self):
        fixture = self.fixture
        normal = fixture.decision()
        legacy = fixture.decision(tracked=False)
        routes = ("ticket", "activity", "history")
        fixture.app.extensions["decision_answer_replay"] = True
        prior = {}
        for route in routes:
            fixture.board.call(fixture.owner, fixture.path(normal, route))
            prior[route] = fixture.board.call(fixture.owner, fixture.path(legacy, route)).json
        self.assertIsNone(fixture.saved(normal)["locked_at"])

        gated = fixture.decision()
        fixture.enable()
        for route in routes:
            self.assertEqual(fixture.board.call(fixture.owner, fixture.path(legacy, route)).json, prior[route])
            fixture.board.call(fixture.owner, fixture.path(gated, route), method="HEAD")
        self.assertIsNone(fixture.saved(gated)["locked_at"])
        with closing(fixture.connect()) as db, storage.write(db):
            ring1.mark_private(db, "T", (fixture.owner_id, fixture.responder_id))
        for route in routes:
            fixture.board.call(fixture.app.test_client(), fixture.path(gated, route), status=404)
            fixture.board.call(fixture.responder, fixture.path(gated, route))
        self.assertIsNone(fixture.saved(gated)["locked_at"])
        fixture.board.call(fixture.owner, fixture.path(gated, "ticket"))
        self.assertEqual(fixture.saved(gated)["lock_reason"], "disclosure")
        with self.assertRaises(answers.EditConflict):
            fixture.edit(gated, 1)
