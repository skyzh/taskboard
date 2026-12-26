"""Storage contracts for decision answer edits before any route opts in."""

from contextlib import closing, nullcontext
import json
from unittest.mock import patch
from uuid import UUID

from taskboard_server.migrations.settings import CREATE_SETTINGS
import tasks_core as ledger
import tasks_decision_edits as answers
import tasks_goal_outcomes as goal_outcomes
import tasks_projects as projects
from tasks_queries import BoardQueries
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


class DecisionBackendTest(fixtures.BackendTestCase):
    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()

    def decision_fixture(self, **options):
        app = self.board.app(portal_reader=True, **options)
        return DecisionHttpFixture(self.board, app, self.board.connect)


class DecisionEditsTest(DecisionBackendTest):
    def test_only_replies_to_decisions_load_corrections(self):
        fixture = self.decision_fixture()
        key = fixture.decision()
        fixture.edit(key, 1)
        with closing(fixture.connect()) as db, patch.object(answers, "current_answers", wraps=answers.current_answers) as load:
            rows = list(ledger.activity(db, key[1]))
            unrelated = [
                {"id": 100 + i, "action": "decide", "context": context}
                for i, context in enumerate((
                    "{", "[]", "{}", '{"other":1}', '{"request_event_id":null}', '{"request_event_id":[]}',
                    '{"request_event_id":true}', '{"request_event_id":0}', '{"request_event_id":999}',
                ))
            ]
            unrelated.append({"id": 200, "action": "log", "context": json.dumps({"request_event_id": key[2]})})
            projection = answers.AnswerProjection(db)
            self.assertEqual(projection.events(unrelated), unrelated)
            load.assert_not_called()
            answer = projection.events(rows + unrelated)[0]
            self.assertEqual((answer["note"], json.loads(answer["context"])["choice"]), ("Corrected HTTP answer.", "JSON"))
            self.assertEqual(projection.task(ledger.get_task(db, key[1]))["note"], answer["note"])
            load.assert_called_once_with(db, {key[3]})
            self.assertEqual(projection.generations, {key[3]: 2})

    def test_exact_orderings(self):
        if self.postgres_dsn:
            # Native writer transactions require the service's writer bootstrap.
            self.board.app(portal_reader=True)
        else:
            self.board.database.touch()
            with closing(self.board.connect()) as db, storage.write(db):
                ledger.ensure_schema(db)
                db.execute(CREATE_SETTINGS)
                for statement in answers.SCHEMA:
                    db.execute(statement)
        replay_answer_edit(self, self.board.connect)


class DecisionHttpFixture:
    def __init__(self, board, app, connect):
        self.board = board
        self.app = app
        self.connect = connect
        self.owner, self.owner_id = board.login(app, "Avery")
        self.responder, self.responder_id = board.login(app, "Sam")

    def decision(self, *, tracked=True, watcher=None, tag=None, milestone=False, remind_on=None,
                 project="T", unassign=False):
        board, owner, responder = self.board, self.owner, self.responder
        reference = board.action(owner, "create-task", {
            "title": "Pick a format", "step": "Review the export.", "project": project,
        })["receipt"].split()[0]
        board.action(owner, "advance-task", {
            "id": reference, "transition": "start", "note": "Review the export.",
        })
        board.action(owner, "advance-task", {
            "id": reference, "transition": "assign-human", "note": "Which format?",
            "on": self.responder_id, "options": '["CSV", "JSON"]', "selection_mode": "single",
        })
        path = f"/api/v1/tasks/{reference}"
        question = board.call(responder, path).json["task"]["decision_request_id"]
        if watcher is not None:
            board.call(watcher, f"{path}/watch", method="POST", json={"watch": True})
        if tag is not None:
            board.action(owner, "task-tag", {"id": reference, "tag": tag, "action": "add"})
        if remind_on is not None:
            board.call(responder, f"/api/v1/notifications/decisions/{reference}/{question}/reminder",
                       method="PUT", json={"date": remind_on})
        if unassign:
            board.action(owner, "change-ownership", {
                "id": reference, "action": "unassign", "reason": "Leave the answered work for another owner.",
            })
        board.call(responder, f"{path}/decision", method="POST", json={
            "request_id": question, "choice": "CSV", "note": "Original HTTP answer.",
            "details": "Original HTTP rationale.",
        })
        with closing(self.connect()) as db, storage.write(db):
            task_id = projects.resolve(db, reference)
            answer = ledger.get_task(db, task_id)["event_id"]
            if tracked and not answers.track_new_answer(db, task_id, question, answer):
                raise AssertionError("Could not track the fixture's exact decision answer.")
            if milestone:
                db.execute("INSERT INTO milestones VALUES (?, 'Export', '[]')", (task_id,))
        return reference, task_id, question, answer

    def path(self, key, route):
        reference, _, _, answer = key
        if route == "ongoing":
            return "/api/v1/reports/ongoing?project=T"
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
    for route in ("ongoing", "ticket", "activity", "history"):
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
            if route in ("ticket", "ongoing"):
                task = item["task"] if route == "ticket" else item["tasks"]["items"][0]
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


def personal_agents_bearer(fixture, browser):
    origin = {"Origin": fixtures.ORIGIN}
    signed = fixture.board.call(browser, "/api/v1/personal-agents/connections", method="POST",
                                headers=origin, json={"session": "Synthetic delegated connection"})
    return {**origin, "Authorization": "Bearer " + signed.json["token"]}


def replay_delegated_answer_disclosure(test, fixture):
    board = fixture.board
    delegated = fixture.app.test_client()
    bearer = personal_agents_bearer(fixture, fixture.responder)
    outsider, _ = board.login(fixture.app, "Quinn")
    denied = personal_agents_bearer(fixture, outsider)

    for carrier in ("receipt", "activity"):
        with test.subTest(carrier=carrier):
            key = fixture.decision()
            ticket, _, request_id, event_id = key
            fixture.edit(key, 1)
            receipt_path = f"/api/v1/tasks/{ticket}/decision/{request_id}"
            own = board.call(fixture.responder, receipt_path).json["answer"]
            test.assertEqual((own["event_id"], own["generation"], own["can_edit"]), (event_id, 2, False))
            test.assertEqual(own["note"], "Corrected HTTP answer.")
            board.call(delegated, receipt_path, headers=denied, status=404)
            path = receipt_path if carrier == "receipt" else fixture.path(key, carrier)
            head = board.call(delegated, path, method="HEAD", headers=bearer)
            test.assertEqual(head.data, b"")
            test.assertIsNone(fixture.saved(key)["locked_at"])

            payload = board.call(delegated, path, headers=bearer).json
            item = payload["answer"] if carrier == "receipt" else payload
            test.assertEqual(item["note"], "Corrected HTTP answer.")
            if carrier == "receipt":
                test.assertEqual((item["event_id"], item["generation"], item["can_edit"]), (event_id, 2, False))
            else:
                test.assertEqual((item["id"], item["context"]["choice"]), (event_id, "JSON"))
            test.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")
            with test.assertRaises(answers.EditConflict):
                fixture.edit(key, 2)


class DecisionEditsHttpTest(DecisionBackendTest):
    def setUp(self):
        super().setUp()
        self.fixture = self.decision_fixture()

    def test_edit_wins_and_stale_http_payload_is_rebuilt(self):
        replay_http_answer_edit(self, self.fixture)

    def test_delegated_reads_freeze_the_returned_correction_with_edits_disabled(self):
        replay_delegated_answer_disclosure(self, self.fixture)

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
        self.assertEqual(fixture.saved(normal)["lock_reason"], "disclosure")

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
        for path in ("/api/v1/tasks", "/api/v1/activity", "/api/v1/outcomes"):
            page = fixture.board.call(fixture.app.test_client(), path, query_string={"scope": "all"}).json
            self.assertEqual(page["items"], [])
        self.assertIsNone(fixture.saved(gated)["locked_at"])
        fixture.board.call(fixture.owner, fixture.path(gated, "ticket"))
        self.assertEqual(fixture.saved(gated)["lock_reason"], "disclosure")
        with self.assertRaises(answers.EditConflict):
            fixture.edit(gated, 1)


def replay_http_answer_feeds(test, fixture):
    fixture.enable()
    fetches = (
        ("/api/v1/tasks", {"q": "Pick a format", "limit": 1}, "event_id", "JSON · "),
        ("/api/v1/activity", {"action": "decide", "limit": 1}, "id", ""),
        ("/api/v1/outcomes", {"order": "newest", "limit": 1}, "id", ""),
        ("/api/v1/raft/my-queue", {"limit": 1}, "event_id", "JSON · "),
        ("/api/v1/raft/board-tasks", {"state": "ready", "limit": 1}, "event_id", "JSON · "),
    )
    for path, query, id_field, prefix in fetches:
        with test.subTest(path=path):
            omitted = fixture.decision()
            selected = fixture.decision()
            fixture.edit(selected, 1)
            if "/raft/" not in path:
                fixture.board.call(fixture.owner, path, method="HEAD", query_string=query)
                test.assertIsNone(fixture.saved(selected)["locked_at"])
            page = fixture.board.call(fixture.owner, path, query_string=query).json
            item, = page["items"]
            test.assertEqual((item[id_field], item["note"]), (selected[3], f"{prefix}Corrected HTTP answer."))
            test.assertEqual(item["context"]["choice"], "JSON")
            test.assertIsNotNone(page["next_cursor"])
            test.assertIsNone(fixture.saved(omitted)["locked_at"])
            test.assertEqual(fixture.saved(selected)["lock_reason"], "disclosure")


def replay_unassigned_answer_feed(test, fixture):
    outsider, _ = fixture.board.login(fixture.app, "Blake")
    with closing(fixture.connect()) as db, storage.write(db):
        projects.register(db, "T", "Decision fixture", fixture.owner_id)
        ring1.mark_private(db, "T", (fixture.owner_id, fixture.responder_id))
    omitted = fixture.decision(unassign=True)
    selected = fixture.decision(unassign=True)
    fixture.edit(selected, 1)

    excluded = fixture.board.action(outsider, "unassigned-tasks", query_string={"scope": "all"})
    test.assertEqual(excluded["items"], [])
    test.assertIsNone(fixture.saved(selected)["locked_at"])

    data = fixture.board.action(fixture.owner, "unassigned-tasks", query_string={"project": "T", "limit": 1})
    item, = data["items"]
    test.assertEqual((item["event_id"], item["dri"], item["note"], item["context"]["choice"]),
                     (selected[3], "", "JSON · Corrected HTTP answer.", "JSON"))
    test.assertIsNotNone(data["next_cursor"])
    test.assertEqual(fixture.saved(selected)["lock_reason"], "disclosure")
    test.assertIsNone(fixture.saved(omitted)["locked_at"])


def replay_http_answer_search(test, fixture):
    fixture.enable()
    key = fixture.decision()
    authorize = answers.authorize_disclosure
    candidates = []

    def race(db, generations, **options):
        if not candidates:
            fixture.edit(key, 1)
        allowed = authorize(db, generations, **options)
        candidates.append((generations, allowed))
        return allowed

    with patch.object(answers, "authorize_disclosure", side_effect=race):
        page = fixture.board.call(fixture.owner, "/api/v1/tasks", query_string={"q": "Original HTTP answer"}).json
    test.assertEqual(candidates, [({key[3]: 1}, False), ({}, True)])
    test.assertEqual(page["items"], [])
    test.assertIsNone(fixture.saved(key)["locked_at"])
    for route in ("search-tasks", "search-with-decisions"):
        with test.subTest(title_search=route):
            result = fixture.board.action(fixture.owner, route, query_string={"q": "Corrected HTTP answer", **(
                {"project": "T"} if route == "search-tasks" else {}
            )})
            item, = result["items"]
            test.assertEqual((item["key"], item["title"]), (key[0], "Pick a format"))
            test.assertNotIn("note", item)
    preview, = fixture.board.call(
        fixture.owner, "/api/v1/tasks/suggestions", query_string={"q": "Pick a format"},
    ).json["items"]
    test.assertEqual(preview["key"], key[0])
    test.assertIsNone(fixture.saved(key)["locked_at"])
    old = fixture.board.action(fixture.owner, "search-activity", query_string={"q": "Original HTTP", "project": "T"})
    test.assertEqual(old["items"], [])
    result = fixture.board.action(fixture.owner, "search-activity", query_string={
        "q": "Corrected HTTP rationale", "project": "T",
    })
    item, = result["items"]
    test.assertEqual((item["id"], item["excerpt"]), (key[3], "Corrected HTTP rationale."))
    test.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")


class DecisionEditsFeedTest(DecisionBackendTest):
    def setUp(self):
        super().setUp()
        self.fixture = self.decision_fixture()
        self.fixture.enable()

    def test_sent_history_discloses_current_answer_and_excludes_deleted_events(self):
        fixture = self.fixture
        key = fixture.decision()
        reference, _, request, answer = key
        fixture.edit(key, 1)
        query = {"id": reference, "include_answered": "true"}
        for signed in (True, False):
            if signed:
                row, = fixture.board.action(fixture.owner, "my-sent-requests", query_string=query)["items"]
            else:
                row, = fixture.board.call(fixture.owner, f"/api/v1/tasks/{reference}/sent-requests",
                                          query_string=query).json["items"]
            self.assertEqual((row["id"], row["answer_event_id"], row["answer"], row["answer_choice"]),
                             (request, answer, "Corrected HTTP answer.", "JSON"))
            self.assertEqual(row["answer_details"], "Corrected HTTP rationale.")
            self.assertTrue(row["answer_url"].endswith(f"/#event-{answer}-log"))
            self.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")
        history, = fixture.board.call(fixture.responder, "/api/v1/notifications/ask-history").json["items"]
        self.assertEqual(history["answer_url"], row["answer_url"])
        fixture.board.action(fixture.owner, "delete-activity", {"id": reference, "event": answer})
        history, = fixture.board.call(fixture.responder, "/api/v1/notifications/ask-history").json["items"]
        self.assertNotIn("answer_url", history)
        self.assertEqual(fixture.board.action(fixture.owner, "my-sent-requests", query_string=query)["items"], [])
        fixture.board.action(fixture.owner, "acknowledge-sent-response", {
            "id": reference, "response_ref": f"decision:{answer}",
        }, status=404)

    def test_page_lookahead_does_not_lock_omitted_answers(self):
        replay_http_answer_feeds(self, self.fixture)

    def test_unassigned_feed_discloses_only_visible_returned_answers(self):
        self.fixture.app.testing = False
        replay_unassigned_answer_feed(self, self.fixture)

    def test_search_validates_matching_generation_and_title_only_does_not_lock(self):
        replay_http_answer_search(self, self.fixture)

    def test_typed_search_discloses_matching_answer_snippets_only(self):
        fixture = self.fixture
        fixture.enable()
        key = fixture.decision()

        def search(q):
            return fixture.board.action(fixture.owner, "search-results", query_string={
                "q": q, "project": "T", "type": "ticket",
            })["items"]

        title, = search("Pick a format")
        self.assertEqual(title["snippet"], [{"text": "Pick a format", "match": True}])
        exact_key, = search(key[0])
        self.assertEqual(exact_key["ref"], title["ref"])
        self.assertIsNone(fixture.saved(key)["locked_at"])

        fixture.edit(key, 1)
        self.assertEqual(search("Original HTTP answer"), [])
        hit, = search("Corrected HTTP answer")
        self.assertEqual(hit["ref"], title["ref"])
        self.assertEqual([segment["text"] for segment in hit["snippet"] if segment["match"]], ["Corrected HTTP answer"])
        self.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")

    def test_deleted_decision_receipts_hide_question_and_all_answer_versions(self):
        fixture = self.fixture
        board, owner, responder = fixture.board, fixture.owner, fixture.responder
        reminder = "2027-01-15"
        key = fixture.decision(remind_on=reminder)
        reference, _, request, answer = key
        fixture.edit(key, 1)
        receipt = f"/api/v1/tasks/{reference}/decision/{request}"
        cue = f"decision:{request}:{reminder}"

        def read_receipt():
            return board.call(responder, receipt, query_string={"history": "true"}).json

        before = read_receipt()
        self.assertEqual(before["history"]["question"]["note"], "Which format?")
        self.assertEqual([item["note"] for item in before["history"]["versions"]["items"]],
                         ["Corrected HTTP answer.", "Original HTTP answer."])

        board.action(owner, "delete-activity", {"id": reference, "event": request})
        without_question = read_receipt()
        self.assertEqual(without_question["history"]["question"], {
            "event_id": request, "at": before["history"]["question"]["at"], "note": "", "details": None,
            "choices": [],
        })
        self.assertEqual(without_question["answer"]["note"], "Corrected HTTP answer.")
        self.assertFalse(without_question["answer"]["can_edit"])

        board.action(owner, "delete-activity", {"id": reference, "event": answer})
        after = read_receipt()
        self.assertEqual(after["status"], "answered")
        self.assertEqual((after["answer"]["event_id"], after["answer"]["generation"], after["answer"]["note"],
                          after["answer"]["choice"], after["answer"]["details"]), (answer, 2, "", None, None))
        self.assertFalse(after["answer"]["can_edit"])
        self.assertEqual([(row["generation"], row["note"], row["choice"], row["details"])
                          for row in after["history"]["versions"]["items"]], [(2, "", None, None), (1, "", None, None)])
        self.assertIsNone(fixture.saved(key)["locked_at"])

        history, = board.call(responder, "/api/v1/notifications/ask-history").json["items"]
        self.assertEqual((history["request_id"], history["question"], history["outcome"], history["choice"]),
                         (request, "", "", None))
        requested, = board.action(owner, "my-requested-asks", query_string={"cue_key": cue})["items"]
        self.assertEqual((requested["request_id"], requested["state"], requested["question"], requested["outcome"]),
                         (request, "answered", "", ""))
        with self.assertRaises(answers.EditConflict):
            fixture.edit(key, 2)

    def test_deleted_active_decision_keeps_response_routing_and_choices(self):
        fixture = self.fixture
        board, owner, responder = fixture.board, fixture.owner, fixture.responder
        reference = board.action(owner, "create-task", {"title": "Pick an export", "step": "Choose a format."})[
            "receipt"
        ].split()[0]
        board.action(owner, "advance-task", {"id": reference, "transition": "start", "note": "Check the export."})
        board.action(owner, "advance-task", {
            "id": reference, "transition": "assign-human", "note": "Private format question.",
            "on": fixture.responder_id, "options": '["CSV", "JSON"]', "selection_mode": "multiple",
        })
        path = f"/api/v1/tasks/{reference}"
        request = board.call(responder, path).json["task"]["decision_request_id"]
        board.action(owner, "delete-activity", {"id": reference, "event": request})

        pending, = board.action(owner, "my-requested-asks")["items"]
        self.assertEqual((pending["request_id"], pending["state"], pending["question"]), (request, "open", ""))
        property_view = board.call(responder, path).json["task"]
        self.assertEqual((property_view["note"], property_view["waiting_on"], property_view["decision_request_id"]),
                         ("", fixture.responder_id, request))
        self.assertEqual(property_view["context"]["choices"], ["CSV", "JSON"])
        self.assertEqual(property_view["context"]["selection_mode"], "multiple")
        board.call(responder, f"{path}/decision", method="POST", json={
            "request_id": request, "selected_choices": ["JSON", "CSV"], "note": "Use both formats.",
        })
        answered = board.call(responder, f"{path}/decision/{request}").json
        self.assertEqual(answered["status"], "answered")
        self.assertEqual(answered["answer"]["selected_choices"], ["CSV", "JSON"])

    def test_other_emitted_activity_and_work_rows(self):
        fixture = self.fixture
        witness, _ = fixture.board.login(fixture.app, "Blake")
        views = (
            ("ticket-activity", lambda key: f"/api/v1/tasks/{key[0]}/activity", None, {}),
            ("my-activity", lambda key: "/api/v1/my-activity", None, {}),
            ("signed-task", lambda key: "/api/v1/raft/task", None, None),
            ("signed-task-activity", lambda key: "/api/v1/raft/task-activity", None, None),
            ("signed-my-activity", lambda key: "/api/v1/raft/my-activity", None, {}),
            ("signed-watches", lambda key: "/api/v1/raft/my-watches", witness, {}),
            ("watched-notifications", lambda key: "/api/v1/notifications/watched", witness, {}),
            ("watched-tickets", lambda key: "/api/v1/reports/watched-tickets", witness, {"owner": fixture.owner_id}),
            ("milestones", lambda key: "/api/v1/milestones", None, {}),
            ("tagged-tasks", lambda key: "/api/v1/raft/tagged-tasks", None, {"tag": "answer", "project": "T"}),
        )
        for name, endpoint, watcher, params in views:
            with self.subTest(view=name):
                key = fixture.decision(watcher=watcher, tag="answer" if name == "tagged-tasks" else None,
                                       milestone=name == "milestones")
                fixture.edit(key, 1)
                payload = fixture.board.call(
                    watcher or fixture.owner, endpoint(key), query_string={"id": key[0]} if params is None else params,
                ).json
                item = payload["task"] if name == "signed-task" else payload["items"][0]
                if name == "milestones":
                    item = item["task"]
                self.assertEqual(item.get("event_id", item.get("id")), key[3])
                self.assertIn("Corrected HTTP answer.", item["note"])
                self.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")

    def test_responders_answered_queue_shows_edits_and_preserves_eligibility(self):
        fixture = self.fixture
        key = fixture.decision()
        fixture.edit(key, 1)
        item, = fixture.board.call(
            fixture.responder, "/api/v1/notifications/decisions", query_string={"state": "answered"},
        ).json["items"]
        self.assertEqual((item["event_id"], item["note"]), (key[3], "JSON · Corrected HTTP answer."))
        self.assertIsNone(fixture.saved(key)["locked_at"])

    def test_exact_requester_recheck_discloses_outcome(self):
        fixture = self.fixture
        date = "2030-01-02"
        key = fixture.decision(remind_on=date)
        fixture.edit(key, 1)
        cue = {"cue_key": f"decision:{key[2]}:{date}"}
        unrelated, _ = fixture.board.login(fixture.app, "Blake")
        self.assertEqual(fixture.board.action(unrelated, "my-requested-asks", query_string=cue)["items"], [])
        self.assertIsNone(fixture.saved(key)["locked_at"])
        item, = fixture.board.action(fixture.owner, "my-requested-asks", query_string=cue)["items"]
        self.assertEqual((item["request_id"], item["state"], item["outcome"]),
                         (key[2], "answered", "Corrected HTTP answer."))
        self.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")


def replay_report_answer_outcomes(test, fixture):
    fixture.enable()
    with closing(fixture.connect()) as db, storage.write(db):
        projects.register(db, "OPS", "Operations fixture", fixture.owner_id)
    older = fixture.decision()
    latest = [fixture.decision(project=project) for project in ("OPS", "T", "OPS")]
    for key in latest:
        fixture.edit(key, 1)

    def report(**query):
        response = fixture.board.call(fixture.owner, "/api/v1/reports", query_string={"view": "all", **query})
        return next(row for row in response.json["items"] if row["owner"] == fixture.owner_id)

    row = report(scope="all", summary="true")
    test.assertEqual([event["id"] for event in row["recent_outcomes"]], [key[3] for key in reversed(latest)])
    for event, key in zip(row["recent_outcomes"], reversed(latest), strict=True):
        test.assertEqual((event["note"], event["details"], event["context"]["choice"]),
                         ("Corrected HTTP answer.", "Corrected HTTP rationale.", "JSON"))
        test.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")
    test.assertIsNone(fixture.saved(older)["locked_at"])
    fixture.edit(older, 1)
    row = report(project="T")
    test.assertEqual([event["id"] for event in row["recent_outcomes"]], [latest[1][3], older[3]])
    test.assertEqual(fixture.saved(older)["lock_reason"], "disclosure")


def replay_goal_answer_outcomes(test, fixture):
    fixture.enable()
    fixture.board.action(fixture.owner, "save-goal", {"kind": "standing", "summary": "Fixture Goal"})
    with closing(fixture.connect()) as db, storage.write(db):
        goal_outcomes.migrate(db, "T", goal_outcomes.migration_plan(db, "T")["digest"])
    signed = fixture.decision()
    browser = fixture.decision()
    for key in (signed, browser):
        fixture.board.action(fixture.owner, "change-goal-work", {"goal_id": "G-1", "ticket": key[0], "change": "link"})
    fixture.edit(signed, 1)

    # The portal still sees titles and state without answer evidence.
    path = "/api/v1/goals/G-1"
    portal = fixture.board.call(fixture.app.test_client(), path).json
    test.assertEqual({row["ticket"] for row in portal["linked_work"]}, {signed[0], browser[0]})
    test.assertTrue(all("outcome" not in row for row in portal["linked_work"]))
    for key in (signed, browser):
        test.assertIsNone(fixture.saved(key)["locked_at"])

    authorize = answers.authorize_disclosure
    snapshots = []

    def race(db, generations, **options):
        if not snapshots:
            fixture.edit(browser, 1)
        allowed = authorize(db, generations, **options)
        snapshots.append((generations, allowed))
        return allowed

    with patch.object(answers, "authorize_disclosure", side_effect=race):
        result = fixture.board.action(fixture.owner, "goal-outcome", query_string={"goal_id": "G-1"})
    test.assertEqual(snapshots, [({signed[3]: 2, browser[3]: 1}, False), ({signed[3]: 2, browser[3]: 2}, True)])
    for payload in (result, fixture.board.call(fixture.owner, path).json):
        outcome = {row["ticket"]: row["outcome"] for row in payload["linked_work"]}
        for key in (signed, browser):
            item = outcome[key[0]]
            test.assertEqual((item["event_id"], item["note"], item["details"]),
                             (key[3], "Corrected HTTP answer.", "Corrected HTTP rationale."))
            test.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")


def replay_original_responder_receipts(test, fixture):
    fixture.enable()
    key = fixture.decision()
    path = f"/api/v1/tasks/{key[0]}/decision/{key[2]}"
    unrelated, _ = fixture.board.login(fixture.app, "Quinn")
    test.assertEqual(fixture.board.call(unrelated, "/api/v1/notifications/ask-history").json["items"], [])
    test.assertIsNone(fixture.saved(key)["locked_at"])

    authorize = answers.authorize_disclosure
    snapshots = []

    def race(db, generations, **options):
        if not snapshots:
            fixture.edit(key, 1)
        allowed = authorize(db, generations, **options)
        snapshots.append((generations, options["viewer"], allowed))
        return allowed

    with patch.object(answers, "authorize_disclosure", side_effect=race):
        row, = fixture.board.call(fixture.responder, "/api/v1/notifications/ask-history").json["items"]
    test.assertEqual(snapshots, [({key[3]: 1}, fixture.responder_id, False), ({key[3]: 2}, fixture.responder_id, True)])
    receipt = fixture.board.call(fixture.responder, path).json
    test.assertEqual(receipt, {"status": "answered", "answer": {
        "event_id": key[3], "at": fixture.saved(key)["answered_at"], "note": "Corrected HTTP answer.", "choice": "JSON",
        "details": "Corrected HTTP rationale.", "other": False, "generation": 2, "can_edit": True,
    }})
    test.assertEqual((row["request_id"], row["outcome"], row["choice"], row["at"]),
                     (key[2], "Corrected HTTP answer.", "JSON", receipt["answer"]["at"]))
    test.assertIsNone(fixture.saved(key)["locked_at"])
    shared = fixture.board.call(unrelated, path, query_string={"history": "true"}).json
    test.assertEqual(shared, {"status": "answered", "answer": {
        field: value for field, value in receipt["answer"].items() if field not in {"generation", "can_edit"}
    }})
    test.assertEqual(fixture.saved(key)["lock_reason"], "disclosure")


class DecisionEditsAdditionalReadTest(DecisionBackendTest):
    def setUp(self):
        super().setUp()
        self.fixture = self.decision_fixture()

    def test_reports_disclose_only_outcomes_selected_across_projects(self):
        replay_report_answer_outcomes(self, self.fixture)

    def test_signed_goal_linked_work_rebuilds_stale_answer_evidence(self):
        replay_goal_answer_outcomes(self, self.fixture)

    def test_original_responder_receipt_and_history_keep_the_answer_editable(self):
        replay_original_responder_receipts(self, self.fixture)

    def test_multiple_selection_answer_revisions_preserve_history(self):
        fixture = self.fixture
        fixture.enable()
        board, owner, responder = fixture.board, fixture.owner, fixture.responder
        labels = ["Phone layout", "Desktop layout", "Keyboard navigation"]
        board.action(owner, "create-task", {"title": "Check the fixtures", "step": "Agree on the checks."})
        board.action(owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Agree on the checks."})
        board.action(owner, "advance-task", {
            "id": "T-1", "transition": "assign-human", "note": "Which checks should we run?",
            "on": fixture.responder_id, "options": json.dumps(labels), "selection_mode": "multiple",
        })
        path = "/api/v1/tasks/T-1/decision"
        task = board.call(responder, "/api/v1/tasks/T-1").json["task"]
        request_id = task["decision_request_id"]
        original = board.call(responder, path, method="POST", json={
            "request_id": request_id, "selected_choices": [labels[2], labels[0]],
        }).json
        self.assertEqual(board.call(responder, path, method="POST", json={
            "request_id": request_id, "selected_choices": [labels[0], labels[2]],
        }).json, original)
        unrelated, _ = board.login(fixture.app, "Quinn")
        board.call(unrelated, path, method="POST", status=409, json={
            "request_id": request_id, "selected_choices": [labels[0], labels[2]],
        })
        with closing(fixture.connect()) as db, storage.write(db):
            task_id = projects.resolve(db, "T-1")
            answer_id = ledger.get_task(db, task_id)["event_id"]
            self.assertTrue(answers.track_new_answer(db, task_id, request_id, answer_id))
        receipt = f"{path}/{request_id}"
        change = {"answer_event_id": answer_id, "generation": 1, "selected_choices": [labels[2], labels[1]]}
        edited = board.call(responder, receipt, method="PATCH", json=change).json["answer"]
        self.assertEqual((edited["generation"], edited["selected_choices"], edited["note"]),
                         (2, labels[1:], ", ".join(labels[1:])))
        self.assertEqual(board.call(responder, receipt, method="PATCH", json={
            **change, "generation": 2, "selected_choices": labels[1:],
        }).json["answer"], edited)
        other = board.call(responder, receipt, method="PATCH", json={
            "answer_event_id": answer_id, "generation": 2, "other": True, "note": "Run another check.",
        }).json["answer"]
        self.assertEqual((other["generation"], other["choice"]), (3, "Other"))
        self.assertNotIn("selected_choices", other)
        history = board.call(responder, receipt, query_string={"history": "true"}).json["history"]
        self.assertEqual(history["question"]["selection_mode"], "multiple")
        versions = history["versions"]["items"]
        self.assertEqual([version.get("selected_choices") for version in versions],
                         [None, labels[1:], [labels[0], labels[2]]])

    def test_composite_inbox_omits_ordinary_answer(self):
        fixture = self.fixture
        fixture.enable()
        watcher, _ = fixture.board.login(fixture.app, "Blake")
        key = fixture.decision(watcher=watcher)
        fixture.edit(key, 1)
        for viewer in (watcher, fixture.responder):
            results = fixture.board.call(viewer, "/api/v1/notifications/inbox").json
            self.assertNotIn(key[3], {item["id"] for item in results["items"]})
            self.assertNotIn("Corrected HTTP answer.", json.dumps(results))
        self.assertIsNone(fixture.saved(key)["locked_at"])


def replay_signed_answer_edit(test, fixture):
    fixture.enable()
    key = fixture.decision()
    wrong, _ = fixture.board.login(fixture.app, "Quinn")
    path = f"/api/v1/tasks/{key[0]}/decision/{key[2]}"
    payload = {
        "answer_event_id": key[3], "generation": 1, "note": "Corrected via signed receipt.",
        "choice": "JSON", "details": "Updated rationale.",
    }

    def receipt():
        response = fixture.board.call(fixture.responder, path)
        test.assertEqual(response.headers["Cache-Control"], "no-store")
        return response.json["answer"]

    def edit(data=payload, *, status=200, viewer=fixture.responder, route=path, **options):
        return fixture.board.call(viewer, route, method="PATCH", json=data, status=status, **options)

    original = receipt()
    test.assertEqual((original["event_id"], original["generation"], original["can_edit"]),
                     (key[3], 1, True))
    test.assertEqual((original["note"], original["choice"], original["details"], original["other"]),
                     ("Original HTTP answer.", "CSV", "Original HTTP rationale.", False))
    edit({"answer_event_id": key[3], "note": "Missing generation"}, status=400)
    edit({**payload, "generation": True}, status=400)
    edit({**payload, "other": "false"}, status=400)
    edit({**payload, "details": []}, status=400)
    edit({**payload, "choice": "XML"}, status=409)
    edit({**payload, "choice": "JSON", "other": True}, status=409)
    edit({**payload, "choice": None, "other": True, "note": ""}, status=400)
    edit({**payload, "answer_event_id": key[2]}, status=404)
    edit(route=f"/api/v1/tasks/{key[0]}/decision/{key[3]}", status=404)
    edit(viewer=wrong, status=404)
    edit(viewer=fixture.owner, status=403)
    edit(viewer=fixture.app.test_client(), status=401)
    edit(status=403, headers={"Origin": "https://outside.example.test"})
    test.assertEqual(receipt(), original)

    updated = edit(headers={"Origin": fixtures.ORIGIN}).json["answer"]
    test.assertEqual(updated, {
        **original, "note": payload["note"], "choice": payload["choice"], "details": payload["details"], "generation": 2,
    })
    test.assertEqual(receipt(), updated)
    revision = fixture.board.call(fixture.owner, "/api/v1/revision").json
    edit(status=409)
    test.assertEqual(edit({**payload, "generation": 2}).json["answer"], updated)
    test.assertEqual(fixture.board.call(fixture.owner, "/api/v1/revision").json, revision)

    third = edit({
        **payload, "generation": 2, "note": "Use a different format.", "other": True, "choice": None, "details": "Why.",
    }).json["answer"]
    test.assertEqual((third["choice"], third["other"], third["generation"], third["can_edit"]),
                     ("Other", True, 3, True))
    with closing(fixture.connect()) as db:
        task = ledger.get_task(db, key[1])
        test.assertEqual((task["event_id"], task["state"], task["note"]), (key[3], "ready", original["note"]))
        history = db.execute("""
            SELECT generation, actor, note FROM decision_answer_corrections
            WHERE answer_event_id = ? ORDER BY generation
            """, (key[3],)).fetchall()
        test.assertEqual(
            [(row["generation"], row["actor"], row["note"]) for row in history],
            [(2, fixture.responder_id, updated["note"]), (3, fixture.responder_id, third["note"])],
        )

    fixture.board.call(fixture.owner, fixture.path(key, "activity"))
    test.assertEqual(receipt(), {**third, "can_edit": False})
    edit({**payload, "generation": 3}, status=409)


class DecisionEditEndpointTest(DecisionBackendTest):
    def setUp(self):
        super().setUp()
        self.fixture = self.decision_fixture()

    def test_signed_exact_edit_validates_responders_generations_and_retries(self):
        replay_signed_answer_edit(self, self.fixture)

    def test_default_disabled_legacy_and_consumed_receipts(self):
        fixture = self.fixture
        for testing, enabled, tracked in ((False, True, True), (True, False, True), (True, True, False)):
            with self.subTest(testing=testing, enabled=enabled, tracked=tracked):
                fixture.app.testing = testing
                fixture.app.extensions["decision_answer_replay"] = enabled
                key = fixture.decision(tracked=tracked)
                path = f"/api/v1/tasks/{key[0]}/decision/{key[2]}"
                receipt = fixture.board.call(fixture.responder, path).json["answer"]
                if tracked:
                    self.assertEqual((receipt["generation"], receipt["can_edit"]), (1, False))
                else:
                    self.assertEqual(set(receipt), {"event_id", "at", "note", "choice"})
                fixture.board.call(fixture.responder, path, method="PATCH", status=404, json={
                    "answer_event_id": key[3], "generation": 1, "note": "Unavailable edit.", "choice": "CSV",
                })
                if tracked:
                    self.assertEqual(fixture.saved(key)["generation"], 1)

        fixture.enable()
        key = fixture.decision()
        fixture.board.action(fixture.owner, "advance-task", {
            "id": key[0], "transition": "start", "note": "Use the selected format.",
        })
        path = f"/api/v1/tasks/{key[0]}/decision/{key[2]}"
        receipt = fixture.board.call(fixture.responder, path).json["answer"]
        self.assertEqual((receipt["event_id"], receipt["generation"], receipt["can_edit"]), (key[3], 1, False))
        self.assertEqual(fixture.saved(key)["lock_reason"], "pickup")
        fixture.board.call(fixture.responder, path, method="PATCH", status=409, json={
            "answer_event_id": key[3], "generation": 1, "note": "Late correction.", "choice": "JSON",
        })


def replay_exact_answer_history(test, fixture):
    fixture.enable()
    with patch("tasks_core.timestamp", return_value=AT):
        key = fixture.decision()
    path = f"/api/v1/tasks/{key[0]}/decision/{key[2]}"
    wrong, _ = fixture.board.login(fixture.app, "Quinn")
    first = {
        "event_id": key[3], "generation": 1, "at": AT, "note": "Original HTTP answer.",
        "choice": "CSV", "details": "Original HTTP rationale.", "other": False,
    }
    original_question = {
        "event_id": key[2], "at": AT, "note": "Which format?", "choices": ["CSV", "JSON"], "details": None,
    }

    def receipt(**query):
        return fixture.board.call(fixture.responder, path, query_string=query).json

    def update(*, timestamp, status=200, **data):
        with patch("tasks_core.timestamp", return_value=timestamp):
            return fixture.board.call(fixture.responder, path, method="PATCH", status=status, json={
                "answer_event_id": key[3], **data,
            })

    test.assertNotIn("history", receipt())
    test.assertEqual(receipt(history="true")["history"], {
        "question": original_question,
        "versions": {"items": [first], "next_cursor": None},
    })
    change = {"note": "Corrected answer.", "choice": "JSON", "details": "Changed rationale."}
    updated = update(timestamp=LATER, generation=1, **change).json
    test.assertTrue(updated["answer"]["can_edit"])
    test.assertNotIn("history", updated)
    second = {**first, **change, "at": LATER, "generation": 2}

    third_time = "2026-11-30T15:02:00Z"
    update(timestamp=third_time, generation=1, status=409, **change)
    update(timestamp=third_time, generation=2, **change)
    test.assertEqual(receipt(history="true")["history"]["versions"]["items"], [second, first])
    update(timestamp=third_time, generation=2, note="Other correction.", details="A new explanation.", other=True)
    third = {
        **first, "generation": 3, "at": third_time, "note": "Other correction.",
        "choice": "Other", "details": "A new explanation.", "other": True,
    }
    top = receipt(history="true", limit=2)
    test.assertEqual(top["history"], {
        "question": original_question,
        "versions": {"items": [third, second], "next_cursor": 2},
    })
    bottom = receipt(history="true", limit=2, before_generation=top["history"]["versions"]["next_cursor"])
    test.assertEqual(bottom["history"], {
        "question": original_question,
        "versions": {"items": [first], "next_cursor": None},
    })
    test.assertTrue(top["answer"]["can_edit"])
    test.assertIsNone(fixture.saved(key)["locked_at"])
    for reader in (wrong, fixture.owner, fixture.app.test_client()):
        public = fixture.board.call(reader, path, query_string={"history": "true"}).json
        test.assertEqual(public, {"status": "answered", "answer": {
            field: value for field, value in top["answer"].items() if field not in {"generation", "can_edit"}
        }})

    fixture.board.action(fixture.owner, "advance-task", {
        "id": key[0], "transition": "start", "note": "Use the format.",
    })
    fixture.board.action(fixture.owner, "advance-task", {
        "id": key[0], "transition": "assign-human", "note": "Which delimiter?", "on": fixture.responder_id,
        "options": '["Comma", "Tab"]', "selection_mode": "single",
    })
    after = receipt(history="true", limit=2)
    test.assertEqual(after["history"], top["history"])
    test.assertFalse(after["answer"]["can_edit"])
    task_path = f"/api/v1/tasks/{key[0]}"
    subsequent = fixture.board.call(fixture.responder, task_path).json["task"]["decision_request_id"]
    test.assertNotEqual(subsequent, key[2])
    test.assertEqual(fixture.board.call(
        fixture.responder, f"{task_path}/decision/{subsequent}", query_string={"history": "true"},
    ).json, {"status": "open", "answer": None})


class DecisionAnswerHistoryTest(DecisionBackendTest):
    def setUp(self):
        super().setUp()
        self.fixture = self.decision_fixture()

    def test_exact_responder_history_preserves_question_and_versions(self):
        replay_exact_answer_history(self, self.fixture)

    def test_legacy_omits_history_and_disabled_edits_keep_existing_history(self):
        fixture = self.fixture
        for testing, enabled, tracked in ((False, True, True), (True, False, True), (True, True, False)):
            with self.subTest(testing=testing, enabled=enabled, tracked=tracked):
                fixture.app.testing = testing
                fixture.app.extensions["decision_answer_replay"] = enabled
                key = fixture.decision(tracked=tracked)
                path = f"/api/v1/tasks/{key[0]}/decision/{key[2]}"
                receipt = fixture.board.call(fixture.responder, path).json
                history = fixture.board.call(fixture.responder, path, query_string={"history": "true"}).json
                if tracked:
                    self.assertFalse(receipt["answer"]["can_edit"])
                    self.assertEqual(history["answer"], receipt["answer"])
                    item, = history["history"]["versions"]["items"]
                    self.assertEqual((item["event_id"], item["generation"]), (key[3], 1))
                else:
                    self.assertEqual(history, receipt)
                    self.assertNotIn("history", history)


def check_copied_answer(test, fixture, key, expected_state):
    ticket, _, request_id, event_id = key
    board = fixture.board
    receipt_path = f"/api/v1/tasks/{ticket}/decision/{request_id}"
    test.assertIsNone(fixture.saved(key)["locked_at"])
    task = board.action(fixture.owner, "task", query_string={"id": ticket})["task"]
    test.assertEqual((task["state"], task["note"]), (expected_state, "Corrected HTTP answer."))
    test.assertNotEqual(task["event_id"], event_id)
    receipt = board.call(fixture.responder, receipt_path, query_string={"history": "true"}).json
    test.assertEqual((receipt["answer"]["event_id"], receipt["answer"]["generation"], receipt["answer"]["can_edit"]),
                     (event_id, 2, False))
    test.assertEqual([(item["generation"], item["note"]) for item in receipt["history"]["versions"]["items"]],
                     [(2, "Corrected HTTP answer."), (1, "Original HTTP answer.")])
    with test.assertRaises(answers.EditConflict):
        fixture.edit(key, 2)
    return task


def replay_decision_schedule_copies(test, fixture):
    board = fixture.board
    due_at = "2099-11-30T15:00:00Z"
    key = fixture.decision()
    board.allow_long_parks("T")
    fixture.edit(key, 1)
    board.action(fixture.owner, "advance-task", {
        "id": key[0], "transition": "remind", "defer_until": due_at, "note": "Set the reminder.",
    })
    parked = check_copied_answer(test, fixture, key, "parked")
    test.assertEqual(parked["context"]["defer_until"], due_at)

    key = fixture.decision()
    fixture.edit(key, 1)
    enabled = board.action(fixture.owner, "ticket-recurrence", {
        "id": key[0], "change": "enable", "cadence_hours": 4, "next_at": due_at,
    })
    parked = check_copied_answer(test, fixture, key, "parked")
    definition = enabled["receipt"].split()[-1]
    test.assertEqual(parked["context"]["recurring"], definition)
    shown = board.action(fixture.owner, "recurring-show", query_string={"id": definition})
    test.assertEqual((shown["step"], shown["next_at"]), ("Corrected HTTP answer.", due_at))


def replay_decision_resource_copies(test, fixture):
    board = fixture.board
    with closing(fixture.connect()) as db, storage.write(db):
        projects.register(db, "LAB", "Synthetic resource project", fixture.owner_id)
    other, _ = board.login(fixture.app, "Blake")

    def claim(ticket, request_number):
        return {"ticket": ticket, "request_key": str(UUID(int=request_number)), "minutes": 2,
                "checked_conditions": True}

    for index, operation in enumerate(("grant", "cancel"), 1):
        with test.subTest(operation=operation):
            key = fixture.decision(project="LAB")
            fixture.edit(key, 1)
            scope = {"project": "LAB", "key": operation}
            board.action(fixture.owner, "define-resource", {
                **scope, "title": "Shared resource", "conditions": "Verify its availability.", "max_minutes": 5,
            })
            if operation == "cancel":
                blocker = board.action(other, "create-task", {
                    "project": "LAB", "title": "Resource user", "step": "Verify the result.",
                })["receipt"].split()[0]
                board.action(other, "claim-resource", {**scope, **claim(blocker, 3)})
            queued = board.action(fixture.owner, "enqueue-resource", {**scope, **claim(key[0], index)})["queue"]
            if operation == "cancel":
                test.assertEqual(queued["state"], "waiting")
                canceled = board.action(fixture.owner, "cancel-resource-queue", {**scope, "queue_id": queued["id"]})
                test.assertEqual(canceled["queue"]["state"], "canceled")
            else:
                test.assertEqual(queued["state"], "granted")
            restored = check_copied_answer(test, fixture, key, "ready")
            if operation == "cancel":
                test.assertEqual(restored["context"]["choice"], "JSON")
            else:
                test.assertEqual(restored["context"]["resource_claim"]["queue_id"], queued["id"])


class DecisionAnswerCompatibilityTest(DecisionBackendTest):
    def second_application(self):
        # The two app instances share a ledger and verify the same fixture principals independently.
        self.board.provider = fixtures.FixtureRaft()
        return self.decision_fixture()

    def test_copying_a_decision_into_a_schedule_preserves_its_correction(self):
        replay_decision_schedule_copies(self, self.second_application())

    def test_restoring_a_decision_from_the_resource_queue_preserves_its_correction(self):
        replay_decision_resource_copies(self, self.second_application())

    def test_additive_startup_and_two_read_compatible_apps(self):
        primary = self.second_application()
        legacy = primary.decision(tracked=False)
        with closing(primary.connect()) as db:
            self.assertTrue(storage.has_table(db, "decision_answer_tracking"))
            self.assertTrue(storage.has_table(db, "decision_answer_corrections"))
            self.assertFalse(answers.has_tracked_answers(db))
        # SQLite retains its optimized matcher while PostgreSQL uses query-backed search.
        matcher = nullcontext() if self.postgres_dsn else patch.object(
            BoardQueries, "search_rows", side_effect=AssertionError("Use the existing SQLite matcher."),
        )
        with matcher:
            match, = self.board.call(primary.owner, "/api/v1/tasks", query_string={"q": "Original HTTP answer"}).json["items"]
            self.assertEqual(match["event_id"], legacy[3])

        primary.enable()
        key = primary.decision()
        receipt_path = f"/api/v1/tasks/{key[0]}/decision/{key[2]}"
        body = {"answer_event_id": key[3], "generation": 1, "choice": "JSON", "note": "Corrected in the candidate."}
        edited = self.board.call(primary.responder, receipt_path, method="PATCH", json=body).json["answer"]
        self.assertEqual((edited["event_id"], edited["generation"], edited["can_edit"]), (key[3], 2, True))

        standby = self.second_application()
        owner_receipt = self.board.call(
            standby.responder, receipt_path, query_string={"history": "true"},
        ).json
        self.assertEqual(owner_receipt["answer"], {**edited, "can_edit": False})
        self.assertEqual([row["generation"] for row in owner_receipt["history"]["versions"]["items"]], [2, 1])
        self.assertIsNone(standby.saved(key)["locked_at"])
        self.board.call(standby.responder, receipt_path, method="PATCH", json={**body, "generation": 2}, status=404)

        path = standby.path(key, "activity")
        result = self.board.call(standby.app.test_client(), path).json
        self.assertEqual((result["id"], result["note"], result["context"]["choice"]), (key[3], body["note"], "JSON"))
        self.assertEqual(primary.saved(key)["lock_reason"], "disclosure")
        self.board.call(primary.responder, receipt_path, method="PATCH", json={**body, "generation": 2}, status=409)

        with patch.object(storage, "write", side_effect=AssertionError("A frozen version should not take the writer lock.")):
            self.assertEqual(self.board.call(standby.app.test_client(), path).json, result)
            self.assertEqual(self.board.call(
                standby.responder, receipt_path, query_string={"history": "true"},
            ).json, owner_receipt)
            prior = self.board.call(
                standby.responder, f"/api/v1/tasks/{legacy[0]}/decision/{legacy[2]}",
            ).json
            self.assertEqual(set(prior["answer"]), {"event_id", "at", "note", "choice"})

        new_ordinary = standby.decision(tracked=False)
        with closing(standby.connect()) as db:
            self.assertEqual(answers.current_answers(db, (new_ordinary[3],)), {})
