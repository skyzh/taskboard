"""Check rolling Ask policy across the signed Question and Decision entry points."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from threading import Barrier
from unittest.mock import patch

from tasks_browser_push import Configuration, Delivery
import tasks_core as ledger
import tasks_projects as projects
from tasks_storage import write
from tasks_workflow_settings import DEFAULTS, save
import test_tasks_service as service


START = "2026-12-01T12:00:00Z"
POLICY = {**DEFAULTS, "ask_warning_count": 2, "ask_warning_days": 1, "recipient_ask_limit": 2}
OVERRIDE = {"force": True, "force_reason": "The follow-up needs an independent decision before the deadline."}


def question(ticket, recipient, request_key):
    return {"id": ticket, "recipient": recipient, "request_key": request_key, "intent": "ask",
            "reason": "May we run the disposable sample?", "options": '["Run it", "Pause"]'}


def decision(ticket, recipient, request_key, *, redirect=False):
    if redirect:
        return {"id": ticket, "transition": "redirect-decision", "on": recipient,
                "request_key": request_key, "note": "Route to the other fixture reviewer."}
    return {"id": ticket, "transition": "assign-human", "on": recipient, "request_key": request_key,
            "note": "May we run the disposable sample?", "options": '["Run it", "Pause"]'}


def escalation_body(open_board, ticket, owner, recipient, request):
    # The upgrade path accepts links written by older boards.
    with closing(open_board()) as db, write(db):
        number = projects.resolve(db, ticket)
        previous = ledger.get_work_task(db, number)["event_id"]
        event = ledger.record(db, number, "wait", owner, "waiting", "Check the linked response.", "Needs me", [])
        ledger.link_attention_wait(db, Namespace(id=number, by=owner), event, request["id"], previous)
    return {"id": ticket, "request_id": request["id"], "wait_event": event, "recipient": recipient,
            "note": "May we run the sample?", "options": '["Run it", "Pause"]'}


def replay_ask_policy(test, board, app, open_board):
    action = board.action
    owner, _ = board.login(app, "Avery")
    peer, peer_key = board.login(app, "Blake")
    recipient, sam = board.login(app, "Sam")
    _, quinn = board.login(app, "Quinn")
    with closing(open_board()) as db, write(db):
        projects.register(db, "T", "Taskboard", peer_key)
        projects.register(db, "LAB", "Other fixtures", peer_key)
        for prefix in ("T", "LAB"):
            save(db, prefix, 0, POLICY)
    with patch("tasks_core.timestamp") as clock:
        clock.return_value = START
        tickets = [action(client, "create-task", {"project": project, "title": "Review the sample",
                                                "step": "Check the fixture."})["receipt"].split()[0]
                   for client, project in ((owner, "T"), (peer, "T"), (owner, "LAB"), (peer, "T"))]
        first_ticket, second_ticket, other_project, technical_ticket = tickets
        first = question(first_ticket, sam, "first-question")
        saved = action(owner, "raise-attention", first)
        test.assertEqual(saved["ask_policy"]["recipient"], {"limit": 2, "days": 7, "remaining": 1, "next_eligible_at": None})
        test.assertEqual(saved["ask_policy"]["ticket"], {"count": 1, "threshold": 2, "days": 1, "warning": None})
        test.assertEqual(action(owner, "raise-attention", first), saved)
        action(peer, "raise-attention", first, status=403)
        fyi = {"id": first_ticket, "intent": "fyi", "recipient": sam, "request_key": "fyi", "reason": "Read the fixture."}
        sent_fyi = action(owner, "raise-attention", fyi)
        test.assertNotIn("ask_policy", sent_fyi)
        action(owner, "edit-fyi", {"id": first_ticket, "request_id": sent_fyi["id"],
                                  "expected_revision": 0, "reason": "Read the second fixture."})
        board.call(recipient, f"/api/v1/notifications/requests/{saved['id']}/answer",
                   method="POST", json={"selected_choices": ["Run it"]})

        clock.return_value = "2026-12-01T12:01:00Z"
        action(peer, "advance-task", {"id": second_ticket, "transition": "start", "note": "Check the fixture."})
        blocking = decision(second_ticket, sam, "first-decision")
        initial = action(peer, "advance-task", blocking)
        test.assertEqual(initial["ask_policy"]["recipient"]["remaining"], 0)
        retry = action(peer, "advance-task", blocking)
        test.assertEqual(retry, initial)
        web_retry = board.call(peer, f"/api/v1/tasks/{second_ticket}/needs-you", method="POST", json={
            "kind": "decision", "on": sam, "note": blocking["note"],
            "options": ["Run it", "Pause"], "request_key": "first-decision",
        }).json
        test.assertEqual(web_retry, {key: value for key, value in initial.items() if key != "next_step"})
        with closing(open_board()) as db, write(db):
            save(db, "T", 1, {**POLICY, "writing_recommendation": 20})
        replayed = action(owner, "raise-attention", first)
        test.assertEqual(replayed["id"], saved["id"])
        test.assertEqual(replayed["ask_policy"]["recipient"]["remaining"], 0)
        test.assertEqual(action(peer, "advance-task", blocking), initial)
        action(peer, "advance-task", {**blocking, "note": "Different note with this saved request key."}, status=409)
        action(peer, "raise-attention", first, status=403)
        rejected = action(owner, "raise-attention", {**first, "request_key": "new-draft"}, status=400)
        test.assertEqual((rejected["code"], rejected["limit"]), ("TEXT_LENGTH_CONFIRMATION_REQUIRED", 20))
        with closing(open_board()) as db, write(db):
            save(db, "T", 2, POLICY)
        status, output, errors = board.shared_cli(
            peer, "assign-human", second_ticket, blocking["note"], "--on", sam,
            "--option", "Run it", "--option", "Pause", "--request-key", "first-decision",
        )
        test.assertEqual((status, errors), (0, ""))
        test.assertIn("Decision requested", output)
        action(peer, "advance-task", {**blocking, "note": "Different request with the same key."}, status=409)
        # Rolling counts remain visible, but reaching the limit no longer blocks a new Ask.
        extra = action(owner, "create-task", {"title": "Check the warning", "step": "Read the fixture."})["key"]
        at_cap = question(extra, sam, "at-cap")
        full = action(owner, "raise-attention", at_cap)
        test.assertEqual(full["ask_policy"]["recipient"]["remaining"], 0)
        test.assertEqual(full["ask_policy"]["recipient"]["next_eligible_at"], "2026-12-08T12:01:00Z")
        test.assertEqual(full["ask_policy"]["ticket"], saved["ask_policy"]["ticket"])
        duplicate_at_cap = question(second_ticket, sam, "pending-at-cap")
        assert_ask_advisory(test, action(peer, "raise-attention", duplicate_at_cap, status=409))
        web = board.call(owner, f"/api/v1/tasks/{extra}/needs-you", method="POST", json={
            "kind": "attention", "recipient": sam, "request_key": at_cap["request_key"],
            "options": json.loads(at_cap["options"]), "reason": at_cap["reason"],
        }).json
        test.assertEqual(web["id"], full["id"])
        test.assertEqual(web["capacity"], full["capacity"])
        test.assertEqual(action(owner, "raise-attention", first)["ask_policy"], full["ask_policy"])

        elsewhere = action(owner, "raise-attention", question(other_project, sam, "other-project"))
        test.assertEqual(elsewhere["ask_policy"]["recipient"]["remaining"], 1)
        new_recipient = decision(second_ticket, quinn, "first-redirect", redirect=True)
        redirected = action(peer, "advance-task", new_recipient)
        test.assertEqual(redirected["ask_policy"]["recipient"]["remaining"], 1)
        again = action(peer, "advance-task", decision(second_ticket, sam, "back-redirect", redirect=True))
        test.assertEqual(again["ask_policy"]["recipient"], full["ask_policy"]["recipient"])
        redirect_retry = action(peer, "advance-task", new_recipient)
        test.assertEqual(redirect_retry["ask_policy"], redirected["ask_policy"])
        test.assertNotIn("decision_delivery", redirect_retry)
        again_quinn = action(peer, "advance-task", decision(second_ticket, quinn, "repeat-redirect", redirect=True))
        test.assertEqual(again_quinn["ask_policy"], redirected["ask_policy"])
        test.assertEqual(action(peer, "my-sent-requests", query_string={"id": second_ticket})["ask_count"], 1)
        started = action(peer, "advance-task", {"id": technical_ticket, "transition": "start", "note": "Check the fixture."})
        test.assertIn("Started", started["receipt"])
        wait = action(peer, "advance-task", {"id": technical_ticket, "transition": "wait", "note": "Wait on the fixture.", "on": sam})
        test.assertNotIn("ask_policy", wait)
        test.assertEqual(action(peer, "my-sent-requests", query_string={"id": technical_ticket})["ask_count"], 0)

        # Moving the source ticket must not move the charge to another project.
        moved = action(peer, "move-task", {"id": first_ticket, "project": "LAB"})
        destination = moved["key"]
        test.assertTrue(destination.startswith("LAB-"))
        new_project_ask = action(owner, "raise-attention", {**first, "id": destination, "request_key": "new-in-lab"})
        test.assertEqual(new_project_ask["ask_policy"]["recipient"]["remaining"], 0)
        test.assertEqual(new_project_ask["ask_policy"]["ticket"]["count"], 2)
        test.assertIn("explicit standing approval", new_project_ask["ask_policy"]["ticket"]["warning"])

        clock.return_value = "2026-12-02T12:01:00Z"
        after_warning = action(owner, "my-sent-requests", query_string={"id": destination})
        test.assertEqual(after_warning["ask_count"], 2)
        test.assertEqual(after_warning["ask_policy"]["ticket"]["count"], 0)
        test.assertNotIn("ask_warning", after_warning)

        clock.return_value = "2026-12-08T11:59:59Z"
        request = question(technical_ticket, sam, "across-boundary")
        earlier = action(peer, "raise-attention", request)
        clock.return_value = "2026-12-08T12:00:00Z"
        next_request = action(peer, "raise-attention", request)
        test.assertEqual(next_request["id"], earlier["id"])
        test.assertEqual(next_request["ask_policy"]["recipient"]["remaining"], 0)
        test.assertEqual(next_request["ask_policy"]["recipient"]["next_eligible_at"], "2026-12-08T12:01:00Z")
        clock.return_value = "2026-12-08T12:01:00Z"
        expired = action(peer, "raise-attention", request)
        test.assertEqual(expired["ask_policy"]["recipient"]["remaining"], 1)
        test.assertEqual(expired["capacity"], earlier["capacity"])


def replay_ask_concurrency(test, board, app, open_board):
    owner, _ = board.login(app, "Avery")
    peer, _ = board.login(app, "Blake")
    _, recipient = board.login(app, "Sam")
    with closing(open_board()) as db, write(db):
        save(db, "T", 0, {**POLICY, "recipient_ask_limit": 1})
    for actor in (owner, peer):
        board.action(actor, "create-task", {"title": "Review the sample", "step": "Check the fixture."})
    board.action(peer, "advance-task", {"id": "T-2", "transition": "start", "note": "Check the fixture."})
    barrier = Barrier(2, timeout=10)

    def send(client, action, request):
        barrier.wait()
        return client.post(service.BASE + "/api/v1/raft/" + action, base_url=service.ORIGIN,
                           headers={service.PORTAL_HEADER: service.PORTAL_FIXTURE}, json=request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        sends = (pool.submit(send, owner, "raise-attention", question("T-1", recipient, "race-question")),
                 pool.submit(send, peer, "advance-task", decision("T-2", recipient, "race-decision")))
        responses = [send.result() for send in sends]
    test.assertEqual([result.status_code for result in responses], [200, 200])
    test.assertCountEqual([result.json["capacity"]["used"] for result in responses], [1, 2])
    for result in responses:
        test.assertEqual(result.json["ask_policy"]["recipient"]["remaining"], 0)


def replay_linked_ask_escalation(test, board, app, open_board):
    action = board.action
    owner, owner_key = board.login(app, "Avery")
    _, recipient = board.login(app, "Sam")
    with closing(open_board()) as db, write(db):
        save(db, "T", 0, {**POLICY, "recipient_ask_limit": 1})

    def linked_ask(intent):
        ticket = action(owner, "create-task", {"title": "Check the sample", "step": "Review the fixture."})["receipt"].split()[0]
        body = question(ticket, recipient, intent)
        if intent == "fyi":
            body.pop("options")
            body["intent"] = "fyi"
        else:
            body.update(priority="low", effort="L", needed_by="2026-12-03", time_zone="America/Los_Angeles")
        request = action(owner, "raise-attention", body)
        if intent == "ask":
            action(owner, "adjust-ask", {
                "id": ticket, "kind": "request", "request_id": request["id"], "expected_revision": 0,
                "priority": "high", "effort": "M",
            })
        return escalation_body(open_board, ticket, owner_key, recipient, request)

    with patch("tasks_core.timestamp") as clock:
        clock.return_value = START
        charged = linked_ask("ask")
        result = action(owner, "escalate-request-to-question", charged)
        test.assertEqual(result["ask_policy"]["recipient"]["remaining"], 0)
        test.assertEqual(result["ask_policy"]["ticket"]["count"], 1)
        test.assertEqual(action(owner, "escalate-request-to-question", charged), result)
        carried = action(owner, "ask-capacity", query_string={
            "id": charged["id"], "recipient": recipient, "effort": "S",
        })
        item, = carried["editable"]
        test.assertEqual((item["kind"], item["priority"], item["effort"], item["points"]),
                         ("decision", "high", "M", 2))
        test.assertEqual((item["needed_by"], item["time_zone"]), ("2026-12-03", "America/Los_Angeles"))
        test.assertEqual(carried["capacity"]["used"], 2)

        uncharged = linked_ask("fyi")
        converted = action(owner, "escalate-request-to-question", uncharged)
        test.assertEqual(converted["ask_policy"]["recipient"]["remaining"], 0)
        test.assertEqual(converted["ask_policy"]["recipient"]["next_eligible_at"], "2026-12-08T12:00:00Z")
        test.assertEqual(action(owner, "escalate-request-to-question", uncharged), converted)
        preview = action(owner, "ask-capacity", query_string={
            "id": uncharged["id"], "recipient": recipient, "effort": "S",
        })
        test.assertEqual(preview["capacity"]["used"], 3)


def assert_ask_advisory(test, response):
    test.assertEqual(response["code"], "ASK_ALREADY_PENDING")
    feedback, = response["feedback"]
    test.assertEqual((feedback["level"], feedback["code"], feedback["message"], feedback["override"],
                      feedback["reason_field"]),
                     ("advisory", response["code"], response["error"], "force", "force_reason"))
    test.assertTrue(feedback["retry_example"]["force"])
    test.assertTrue(feedback["retry_example"]["force_reason"])


def replay_ask_advisory(test, board, make_app, open_board):
    app = make_app(Configuration("fixture-public-key", lambda *_: test.fail("Unexpected external delivery")))
    action = board.action
    owner, owner_key = board.login(app, "Avery")
    peer, peer_key = board.login(app, "Blake")
    recipient, sam = board.login(app, "Sam")
    _, quinn = board.login(app, "Quinn")

    def new_ticket():
        return action(owner, "create-task", {"title": "Compare the records", "step": "Review the fixture."})["receipt"].split()[0]

    def task(ticket, client=owner):
        return action(client, "task", query_string={"id": ticket})["task"]

    def snapshot(ticket):
        with closing(open_board()) as db:
            number = projects.resolve(db, ticket)
            return (
                task(ticket)["event_id"],
                db.execute("SELECT COUNT(*) FROM events WHERE task_id = ?", (number,)).fetchone()[0],
                db.execute("SELECT COUNT(*) FROM attention_requests WHERE task_id = ?", (number,)).fetchone()[0],
                board.call(owner, "/api/v1/revision").json,
            )

    def start(ticket, client=owner):
        action(client, "advance-task", {"id": ticket, "transition": "start", "note": "Check the results."})

    def answer(request):
        board.call(recipient, f"/api/v1/notifications/requests/{request['id']}/answer",
                   method="POST", json={"selected_choices": ["Run it"]})

    with patch.object(Delivery, "submit") as push, patch("tasks_core.timestamp", return_value="2030-04-01T17:00:00Z"):
        ticket = new_ticket()
        first = question(ticket, sam, "original-question")
        first["reason"] = "Private first-request content belongs only in the saved Ask."
        action(owner, "raise-attention", {"id": ticket, "intent": "fyi", "recipient": sam, "reason": "Keep this for reference."})
        saved = action(owner, "raise-attention", first)
        board.call(recipient, f"/api/v1/notifications/requests/{saved['id']}/reminder",
                   method="PUT", json={"date": "2030-04-02"})
        start(ticket)
        proposed = question(ticket, sam, "second-question")
        blocking = decision(ticket, sam, "second-decision")
        before = snapshot(ticket)
        push.reset_mock()
        rejected = action(owner, "raise-attention", proposed, status=409)
        assert_ask_advisory(test, rejected)
        test.assertNotIn(first["reason"], json.dumps(rejected))
        test.assertEqual(set(rejected) - {"next_step", "hint"}, {"code", "error", "feedback"})
        assert_ask_advisory(test, action(owner, "advance-task", blocking, status=409))
        action(peer, "raise-attention", {**proposed, **OVERRIDE}, status=403)
        action(owner, "raise-attention", {**proposed, "force": True}, status=400)
        test.assertEqual(action(owner, "raise-attention", first), saved)
        test.assertEqual(snapshot(ticket), before)
        push.assert_not_called()

        # Another human on this ticket and the same human on another ticket are independent.
        action(owner, "raise-attention", question(ticket, quinn, "other-human"))
        action(owner, "raise-attention", question(new_ticket(), sam, "other-ticket"))
        retry = action(owner, "raise-attention", {**proposed, **OVERRIDE})
        test.assertEqual(action(owner, "raise-attention", proposed), retry)
        with closing(open_board()) as db:
            stored = db.execute("SELECT question FROM attention_requests WHERE id = ?", (retry["id"],)).fetchone()
            test.assertEqual(json.loads(stored["question"])["ask_override_reason"], OVERRIDE["force_reason"])

        answer(saved)
        action(owner, "cancel-attention", {"id": ticket, "request_id": retry["id"]})
        # Both settled Questions and the FYI are excluded from the blocking-send check.
        decision_receipt = action(owner, "advance-task", blocking)
        decision_event = task(ticket)["event_id"]
        board.call(recipient, f"/api/v1/notifications/decisions/{ticket}/{decision_event}/reminder",
                   method="PUT", json={"date": "2030-04-02"})
        before = snapshot(ticket)
        push.reset_mock()
        assert_ask_advisory(test, action(owner, "raise-attention", question(ticket, sam, "after-decision"), status=409))
        test.assertEqual(action(owner, "advance-task", blocking), decision_receipt)
        test.assertEqual(snapshot(ticket), before)
        push.assert_not_called()
        action(owner, "advance-task", {"id": ticket, "transition": "withdraw-decision", "note": "Check the current scope.",
                                       "reason": "The pending decision was superseded by new evidence."})
        action(owner, "raise-attention", question(ticket, sam, "after-withdraw"))

        # A transfer does not make the original sender's unanswered Question disappear.
        transferred = new_ticket()
        action(owner, "raise-attention", question(transferred, sam, "before-handoff"))
        action(owner, "handoff", {"id": transferred, "owner": peer_key, "note": "Review the new scope."})
        start(transferred, peer)
        draft = decision(transferred, sam, "after-handoff")
        assert_ask_advisory(test, action(peer, "advance-task", draft, status=409))
        confirmed = action(peer, "advance-task", {**draft, **OVERRIDE})
        test.assertEqual(task(transferred, peer)["context"]["ask_override_reason"], OVERRIDE["force_reason"])
        test.assertEqual(action(peer, "advance-task", draft), confirmed)

        # A redirect to Quinn sees Quinn's pending Question; the old Decision is superseded on success.
        redirect = decision(transferred, quinn, "redirect", redirect=True)
        action(peer, "raise-attention", question(transferred, quinn, "quinn-question"))
        before = snapshot(transferred)
        push.reset_mock()
        assert_ask_advisory(test, action(peer, "advance-task", redirect, status=409))
        test.assertEqual(snapshot(transferred), before)
        push.assert_not_called()
        action(peer, "advance-task", {**redirect, **OVERRIDE})
        test.assertEqual(task(transferred, peer)["waiting_on"], quinn)

        # A reassigned Decision stops counting as pending for the previous recipient.
        superseded = new_ticket()
        start(superseded)
        action(owner, "advance-task", decision(superseded, sam, "before-redirect"))
        action(owner, "advance-task", decision(superseded, quinn, "after-redirect", redirect=True))
        action(owner, "raise-attention", question(superseded, sam, "after-superseding"))

        # Escalating a linked Question excludes only that Question from the check.
        escalation_ticket = new_ticket()
        linked = action(owner, "raise-attention", question(escalation_ticket, sam, "linked-question"))
        unrelated = action(owner, "raise-attention", {**question(escalation_ticket, sam, "other-pending"), **OVERRIDE})
        escalation = escalation_body(open_board, escalation_ticket, owner_key, sam, linked)
        before = snapshot(escalation_ticket)
        push.reset_mock()
        assert_ask_advisory(test, action(owner, "escalate-request-to-question", escalation, status=409))
        test.assertEqual(snapshot(escalation_ticket), before)
        push.assert_not_called()
        with closing(open_board()) as db:
            request = db.execute("SELECT handled_at FROM attention_requests WHERE id = ?", (linked["id"],)).fetchone()
            test.assertIsNone(request["handled_at"])
        converted = action(owner, "escalate-request-to-question", {**escalation, **OVERRIDE})
        test.assertEqual(task(escalation_ticket)["context"]["ask_override_reason"], OVERRIDE["force_reason"])
        test.assertEqual(action(owner, "escalate-request-to-question", escalation), converted)
        with closing(open_board()) as db:
            still_open = db.execute("SELECT handled_at FROM attention_requests WHERE id = ?", (unrelated["id"],)).fetchone()
            test.assertIsNone(still_open["handled_at"])

        # The browser route uses the same confirmation, including draft and request-key reuse.
        web_ticket = new_ticket()
        action(owner, "raise-attention", question(web_ticket, sam, "web-original"))
        path = f"/api/v1/tasks/{web_ticket}/needs-you"
        web = {"kind": "attention", "recipient": sam, "reason": "Check an additional observation.",
               "options": ["Compare"], "request_key": "web-advisory"}
        assert_ask_advisory(test, board.call(owner, path, method="POST", json=web, status=409).json)
        approved = board.call(owner, path, method="POST", json={**web, **OVERRIDE}).json
        test.assertEqual(board.call(owner, path, method="POST", json=web).json, approved)
        start(web_ticket)
        web = {"kind": "decision", "on": sam, "note": "Approve the additional observation?",
               "options": ["Approve", "Wait"], "request_key": "web-decision-advisory"}
        assert_ask_advisory(test, board.call(owner, path, method="POST", json=web, status=409).json)
        approved = board.call(owner, path, method="POST", json={**web, **OVERRIDE}).json
        test.assertEqual(board.call(owner, path, method="POST", json=web).json, approved)


def replay_concurrent_ask_advisory(test, board, app, open_board):
    owner, _ = board.login(app, "Avery")
    _, recipient = board.login(app, "Sam")
    # A second client uses the same verified actor without sharing one Flask test client's context.
    board.provider.issued.discard("Avery")
    second, _ = board.login(app, "Avery")
    board.action(owner, "create-task", {"title": "Review the sample", "step": "Check the fixture."})
    board.action(owner, "advance-task", {"id": "T-1", "transition": "start", "note": "Check the fixture."})
    barrier = Barrier(2, timeout=10)

    def send(client, action, body):
        barrier.wait()
        return client.post(service.BASE + "/api/v1/raft/" + action, base_url=service.ORIGIN,
                           headers={service.PORTAL_HEADER: service.PORTAL_FIXTURE}, json=body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = (pool.submit(send, owner, "raise-attention", question("T-1", recipient, "same-ticket-question")),
                   pool.submit(send, second, "advance-task", decision("T-1", recipient, "same-ticket-decision")))
        responses = {result.status_code: result.json for result in (item.result() for item in pending)}
    test.assertEqual(set(responses), {200, 409}, responses)
    assert_ask_advisory(test, responses[409])
    with closing(open_board()) as db:
        number = projects.resolve(db, "T-1")
        requests = db.execute("SELECT COUNT(*) FROM attention_requests WHERE task_id = ?", (number,)).fetchone()[0]
        decisions = db.execute("SELECT COUNT(*) FROM events WHERE task_id = ? AND action = 'assign-human'", (number,)).fetchone()[0]
        test.assertEqual(requests + decisions, 1)


class AskPolicyTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(portal_reader=True)

    def test_rolling_warning_and_recipient_quota(self):
        replay_ask_policy(self, self.board, self.app, self.board.connect)

    def test_concurrent_decision_and_question_share_last_slot(self):
        replay_ask_concurrency(self, self.board, self.app, self.board.connect)

    def test_linked_escalation_consumes_at_most_one_slot(self):
        replay_linked_ask_escalation(self, self.board, self.app, self.board.connect)

    def test_pending_ask_advisory_is_identical_across_send_paths(self):
        replay_ask_advisory(self, self.board, lambda config: self.board.app(portal_reader=True, browser_push_config=config),
                            self.board.connect)

    def test_concurrent_same_ticket_asks_admit_only_one(self):
        replay_concurrent_ask_advisory(self, self.board, self.app, self.board.connect)
