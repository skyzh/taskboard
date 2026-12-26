"""Replay Team requests with verified sessions on each shared storage engine."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock, call, patch

import test_tasks_service as service
from tasks_browser_push import Configuration
import tasks_projects as projects
from tasks_storage import write


TEAM_QUEUE = "/api/v1/notifications/team-asks"
INBOX = "/api/v1/notifications/inbox"
PERSONAL_REQUESTS = "/api/v1/notifications/requests"


class TeamAsksTest(service.BackendTestCase):
    def setUp(self):
        self.board = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.app = self.board.app(
            portal_reader=True, project_admin_subject=self.board.provider.people["Sam"]["sub"],
            browser_push_config=Configuration("fixture-public-key", Mock()),
        )
        self.owner, self.owner_id = self.board.login(self.app, "Avery")
        self.agent, self.agent_id = self.board.login(self.app, "Blake")
        self.human, self.human_id = self.board.login(self.app, "Sam")
        self.other, self.other_id = self.board.login(self.app, "Quinn")
        self.portal = self.app.test_client()
        self.call, self.action = self.board.call, self.board.action

    def ticket(self, title, project="T"):
        return self.action(self.owner, "create-task", {
            "project": project, "title": title, "step": "Check the sample.",
        })["receipt"].split()[0]

    def send(self, ticket, body, *, status=200):
        return self.call(self.owner, f"/api/v1/tasks/{ticket}/needs-you", method="POST", status=status,
                         json=body).json

    def queue(self, client, *, status=200, **filters):
        return self.call(client, TEAM_QUEUE, status=status, query_string={"count": "true", **filters}).json

    def inbox(self, client, **filters):
        return self.call(client, INBOX, query_string={
            "view": "unified", "type": "question", "project": "T", "count": "true", **filters,
        }).json

    def membership(self, principal, allowed):
        self.call(self.human, "/api/v1/projects/LAB/ring1", method="PUT",
                  json={"principal": principal, "allowed": allowed})

    def test_team_ask_sender_recheck_reuses_signed_inbox_and_preserves_team_pickup(self):
        now = "2030-04-01T18:00:00Z"

        def cue(client, action="my-next"):
            offer = self.action(client, action, query_string={"timed_ask_rechecks": "true"})
            return offer.get("ask_recheck", {}).get("cue_key")

        def send_request(ticket, key):
            draft = {"kind": "ask", "audience": "team", "reason": "What did triage find?", "request_key": key}
            receipt = self.send(ticket, draft)
            self.assertEqual(self.send(ticket, draft), receipt)
            return receipt["id"]

        with patch("tasks_core.timestamp", side_effect=lambda: now):
            ticket = self.ticket("Check the Team Ask follow-up")
            self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check the sample."})
            first = send_request(ticket, "first")
            answered = send_request(ticket, "answered")
            withdrawn = send_request(ticket, "withdrawn")
            self.action(self.owner, "advance-task", {"id": ticket, "transition": "done", "note": "Sample checked."})
            self.assertCountEqual([row["id"] for row in self.queue(self.human, project="T", state="open")["items"]],
                                  [first, answered, withdrawn])
            now = "2030-04-01T18:59:59Z"
            self.assertIsNone(cue(self.owner))
            reply = {"id": ticket, "request_id": answered, "answer": "Checked."}
            receipt = self.action(self.agent, "resolve-ticket-ask", reply)
            self.assertEqual(self.action(self.agent, "resolve-ticket-ask", reply), receipt)
            self.action(self.owner, "cancel-attention", {"id": ticket, "request_id": withdrawn})

            # An answer has its own immediate cue, independent of the pending one-hour reminder.
            activity = self.action(self.owner, "task-activity", query_string={"id": ticket})["items"]
            log, = [event for event in activity if event["action"] == "log"]
            key = f"team_answer:{log['id']}:{receipt['handled_at']}"
            self.assertEqual(cue(self.owner), key)
            self.assertEqual(cue(self.owner, "my-inbox-wake"), key)
            exact = {"cue_key": key}
            item, = self.action(self.owner, "my-requested-asks", query_string=exact)["items"]
            self.assertEqual((item["ticket"], item["question"]), (ticket, reply["answer"]))
            self.assertIn(f"#event-{log['id']}-log", item["source_url"])
            self.assertIsNone(cue(self.agent))
            self.assertEqual(self.action(self.agent, "my-requested-asks", query_string=exact)["items"], [])
            self.action(self.agent, "acknowledge-ask-recheck", exact, status=404)
            for _ in range(2):
                self.assertTrue(self.action(self.owner, "acknowledge-ask-recheck", exact)["acknowledged"])
            self.assertEqual(self.action(self.agent, "resolve-ticket-ask", reply), receipt)
            self.assertIsNone(cue(self.owner))

            now = "2030-04-01T19:00:00Z"
            expected = f"attention:{first}:{now}"
            self.assertEqual(cue(self.owner), expected)
            self.assertEqual(cue(self.owner, "my-inbox-wake"), expected)
            self.assertIsNone(cue(self.agent))
            self.action(self.agent, "acknowledge-ask-recheck", {"cue_key": expected}, status=404)
            result = self.action(self.owner, "defer-ask-recheck", {"cue_key": expected, "minutes": 5})
            self.assertIsNone(cue(self.owner))
            self.assertEqual([row["id"] for row in self.queue(self.human, project="T", state="open")["items"]], [first])

            now = result["deferred_until"]
            self.assertEqual(now, "2030-04-01T19:05:00Z")
            self.assertEqual(cue(self.owner), expected)
            for _ in range(2):
                self.assertTrue(self.action(self.owner, "acknowledge-ask-recheck", {"cue_key": expected})["acknowledged"])
            self.assertIsNone(cue(self.owner))
            self.assertEqual([row["id"] for row in self.queue(self.human, project="T", state="open")["items"]], [first])

    def test_team_answer_follows_original_sender_until_ticket_leaves_the_project(self):
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "T", "Taskboard", self.human_id)
        self.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Public lab", "dri": self.human_id,
        })
        ticket = self.ticket("Transfer before reply")
        request = self.action(self.owner, "raise-attention", {
            "id": ticket, "audience": "team", "reason": "Which format?", "options": '["CSV", "JSON"]',
            "request_key": "transfer-format", "selection_mode": "single",
        })
        self.action(self.owner, "change-ownership", {
            "id": ticket, "action": "reassign", "owner": self.agent_id, "reason": "Hand over the export.",
        })
        self.call(self.human, f"/api/v1/tasks/{ticket}/requests/{request['id']}/resolve",
                  method="POST", json={"choice": "CSV"})
        query = {"scope": "all", "timed_ask_rechecks": "true"}
        cue = self.action(self.owner, "my-next", query_string=query)["ask_recheck"]
        self.assertEqual((cue["kind"], cue["ticket"]), ("team_answer", ticket))
        self.assertIn("CSV", cue["question"])
        exact = {"cue_key": cue["cue_key"]}
        self.assertEqual(self.action(self.agent, "my-requested-asks", query_string=exact)["items"], [])
        self.call(self.human, f"/api/v1/tasks/{ticket}/project", method="POST", json={"project": "LAB"})
        self.assertNotIn("ask_recheck", self.action(self.owner, "my-next", query_string=query))
        self.assertEqual(self.action(self.owner, "my-requested-asks", query_string=exact)["items"], [])

    def test_compose_retry_queue_and_personal_inbox_stay_distinct(self):
        ticket = self.ticket("Choose the sample format")
        draft = {"kind": "attention", "audience": "team", "reason": "Which sample format?",
                 "options": ["CSV", "JSON"], "selection_mode": "single", "priority": "high",
                 "request_key": "sample-format"}
        with patch("tasks_browser_push.Delivery.submit") as push:
            question = self.send(ticket, draft)
            self.assertEqual(self.send(ticket, draft), question)
            self.send(ticket, {**draft, "reason": "Which archived format?"}, status=409)
            self.send(ticket, {**draft, "audience": "person", "recipient": self.human_id}, status=409)
            ask = self.send(ticket, {
                "kind": "ask", "audience": "team", "reason": "What did you check?", "request_key": "sample-checks",
            })
            task_id = question["task_id"]
            self.assertEqual(push.call_args_list, [
                call("attention", task_id, question["id"]), call("attention", task_id, ask["id"]),
            ])
            push.reset_mock()
            person = self.send(ticket, {
                "kind": "attention", "recipient": self.human_id, "reason": "Which personal sample?",
                "options": ["Small", "Large"], "selection_mode": "single", "request_key": "personal-sample",
            })
            push.assert_called_once()

        self.assertEqual([row["id"] for row in self.inbox(self.human)["items"]], [person["id"]])
        self.assertEqual(self.inbox(self.other)["items"], [])
        first = self.queue(self.human, project="T", state="open", limit=1)
        row, = first["items"]
        self.assertEqual(first["actionable_count"], 2)
        self.assertEqual((row["id"], row["kind"], row["type"], row["audience"]),
                         (question["id"], "request", "question", "team"))
        self.assertEqual((row["item"]["task_key"], row["item"]["reason"]), (ticket, draft["reason"]))
        signed = self.action(self.agent, "team-asks", query_string={
            "project": "T", "state": "open", "limit": 1, "count": "true",
        })
        signed.pop("next_step", None)
        self.assertEqual(signed, first)
        second = self.queue(self.human, project="T", state="open", limit=1, before=first["next_cursor"])
        self.assertEqual([row["id"] for row in second["items"]], [ask["id"]])
        self.assertIsNone(second["next_cursor"])
        combined = self.inbox(self.human, audience="all")
        self.assertEqual(combined["actionable_count"], 3)
        self.assertCountEqual([item["id"] for item in combined["items"]], [question["id"], ask["id"], person["id"]])
        self.assertEqual(next(item for item in combined["items"] if item["id"] == question["id"]), row)
        self.assertEqual([item["id"] for item in self.call(self.human, PERSONAL_REQUESTS).json["items"]], [person["id"]])

    def test_filter_and_order_across_team_and_unified_history_pages(self):
        ids = []
        for index, (author, priority) in enumerate(((self.owner, "high"), (self.agent, "normal"),
                                                    (self.owner, "low"), (self.agent, "high"))):
            with patch("tasks_core.timestamp", return_value=f"2030-04-01T18:0{index // 2}:00Z"):
                key = self.action(author, "create-task", {
                    "title": f"Format {index}", "step": "Check the sample.",
                })["receipt"].split()[0]
                ids.append(self.action(author, "raise-attention", {
                    "id": key, "audience": "team", "reason": "Which format?", "priority": priority,
                    "options": '["CSV", "JSON"]', "request_key": f"format-{index}", "selection_mode": "single",
                })["id"])

        def team(**args):
            return self.queue(self.portal, **args)

        def unified(**args):
            return self.inbox(self.human, audience="all", **args)

        signed = self.action(self.agent, "team-asks", query_string={
            "agent": self.agent_id, "sort": "oldest", "agent_options": "true", "limit": 1,
        })
        self.assertEqual(signed["items"][0]["id"], ids[1])
        self.assertEqual(len(signed["agent_options"]), 2)
        self.queue(self.portal, sort="unsupported", status=400)
        self.queue(self.portal, agent="", status=400)
        self.assertEqual(self.inbox(self.human, agent_options="true")["agent_options"], [])
        for state in ("open", "history"):
            for fetch in (team, unified):
                empty = fetch(state=state, agent=self.other_id, agent_options="true")
                self.assertEqual((empty["items"], empty["actionable_count"]), ([], 0))
                self.assertCountEqual([a["key"] for a in empty["agent_options"]], [self.owner_id, self.agent_id])
                self.assertEqual([row["id"] for row in fetch(
                    state=state, agent=self.owner_id, sort="oldest",
                )["items"]], [ids[0], ids[2]])
                for sort, order in (("oldest", [0, 1, 2, 3]), ("newest", [3, 2, 1, 0]), ("priority", [3, 0, 1, 2])):
                    args = dict(state=state, agent=[self.owner_id, self.agent_id], sort=sort, limit=1)
                    for remaining, index in enumerate(order):
                        result = fetch(**args)
                        row, = result["items"]
                        self.assertEqual(result["actionable_count"], 4 - remaining)
                        self.assertEqual(row["id"], ids[index])
                        self.assertEqual(row["asked_at"], f"2030-04-01T18:0{index // 2}:00Z")
                        if state == "history":
                            self.assertEqual(row["at"], row["receipt"]["at"])
                        args["before"] = result["next_cursor"]
                    self.assertIsNone(args["before"])
            if state == "open":
                for i in reversed(range(4)):
                    with patch("tasks_core.timestamp", return_value=f"2030-04-01T19:0{3-i}:00Z"):
                        self.call(self.human, f"/api/v1/tasks/T-{i + 1}/requests/{ids[i]}/resolve",
                                  method="POST", json={"choice": "CSV"})
        self.assertEqual([row["id"] for row in team(state="history")["items"]], ids)

    def test_signed_authoring_preserves_scope_and_retry_identity(self):
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "T", "Taskboard", self.human_id)
        ticket = self.ticket("Signed Team Question")
        draft = {"id": ticket, "audience": "team", "reason": "Which format?", "request_key": "signed-format",
                 "options": '["CSV", "JSON"]', "selection_mode": "single", "priority": "high"}
        self.action(self.portal, "raise-attention", draft, status=401)
        self.action(self.agent, "raise-attention", draft, status=403)
        for invalid in ({"recipient": self.human_id}, {"intent": "fyi"}, {"request_key": None}, {"unblocks": ticket}):
            self.action(self.owner, "raise-attention", {**draft, **invalid}, status=400)

        receipt = self.action(self.owner, "raise-attention", draft)
        self.assertEqual(receipt, self.action(self.owner, "raise-attention", draft))
        self.action(self.owner, "raise-attention", {**draft, "reason": "Which other format?"}, status=409)
        self.action(self.owner, "raise-attention", {**draft, "priority": "low"}, status=409)
        self.assertEqual((receipt["audience"], receipt["project"]), ("team", "T"))

        cli = ("raise-attention", ticket, "What did you find?", "--audience", "team", "--request-key", "cli-team-ask")
        status, output, errors = self.board.shared_cli(self.owner, *cli)
        self.assertEqual((status, errors), (0, ""))
        self.assertEqual(self.board.shared_cli(self.owner, *cli), (status, output, errors))
        rows = self.queue(self.human, project="T", state="open")["items"]
        retry = self.action(self.owner, "raise-attention", {**draft, "check_evidence": True})
        self.assertEqual(retry["id"], receipt["id"])
        self.assertIn("Add supporting links", retry["evidence_advisory"])
        self.assertNotIn("evidence_advisory", receipt)
        self.assertNotIn("evidence_advisory", str(self.queue(self.human, project="T", state="open")))
        ask, question = sorted(rows, key=lambda row: row["id"], reverse=True)
        self.assertIn(f"Attention request ID: {ask['id']}", output)
        self.assertFalse(ask["item"].get("choices"))
        self.assertEqual(question["id"], receipt["id"])
        self.assertEqual(question["item"]["choices"], ["CSV", "JSON"])

        self.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Public lab", "dri": self.human_id,
        })
        moved = self.call(self.human, f"/api/v1/tasks/{ticket}/project", method="POST", json={"project": "LAB"}).json["key"]
        self.action(self.owner, "raise-attention", {**draft, "id": moved}, status=409)
        moved_receipt = self.action(self.owner, "raise-attention", {
            **draft, "id": moved, "request_key": "lab-format",
        })
        self.assertEqual(moved_receipt["project"], "LAB")
        self.assertEqual(self.queue(self.portal, project="T", state="open")["items"], [])

    def test_confirmed_human_cli_credentials_can_author_and_cancel_a_team_ask(self):
        token = self.call(self.human, "/api/v1/personal-agents/connections", method="POST",
                          headers={"Origin": service.ORIGIN}, json={"session": "Fixture CLI"}).json["token"]
        headers = {"Authorization": f"Bearer {token}"}
        ticket = self.action(self.portal, "create-task", {
            "title": "Human triage", "step": "Check the sample.",
        }, headers=headers)["receipt"].split()[0]
        draft = {"id": ticket, "audience": "team", "reason": "What did you check?", "request_key": "human-cli-ask"}
        receipt = self.action(self.portal, "raise-attention", draft, headers=headers)
        self.assertEqual(self.action(self.portal, "raise-attention", draft, headers=headers), receipt)
        with closing(self.board.connect()) as db:
            recheck_on = db.execute(
                "SELECT json_extract(question, '$.sender_recheck_on') FROM attention_requests WHERE id = ?",
                (receipt["id"],),
            ).fetchone()[0]
        self.assertIsNone(recheck_on)
        self.action(self.portal, "raise-attention", {**draft, "id": self.ticket("Agent-owned sample")},
                    status=403, headers=headers)
        item, = self.queue(self.agent, project="T", state="open")["items"]
        self.assertEqual(item["item"]["sender"], self.human_id)

        cancel = {"id": ticket, "request_id": receipt["id"]}
        reply = {**cancel, "answer": "I checked the sample."}
        self.action(self.agent, "cancel-attention", cancel, status=404)
        self.action(self.portal, "resolve-ticket-ask", reply, status=403, headers=headers)
        withdrawn = self.action(self.portal, "cancel-attention", cancel, headers=headers)
        self.assertEqual((withdrawn["id"], withdrawn["status"]), (receipt["id"], "canceled"))
        self.assertTrue(withdrawn["canceled_at"])
        self.assertEqual(self.action(self.portal, "cancel-attention", cancel, headers=headers), withdrawn)
        self.assertEqual(self.queue(self.agent, project="T", state="open")["items"], [])
        self.action(self.agent, "resolve-ticket-ask", reply, status=409)

    def test_public_portal_and_restricted_membership_apply_to_reads_and_answers(self):
        self.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Restricted sample project", "visibility": "ring1",
        })
        for principal in (self.owner_id, self.other_id):
            self.membership(principal, True)
        public = self.ticket("Public sample")
        restricted = self.ticket("Restricted sample", "LAB")
        draft = {"kind": "attention", "audience": "team", "reason": "Which format?",
                 "options": ["CSV", "JSON"], "selection_mode": "single", "request_key": "sample-format"}
        self.assertEqual(self.queue(self.portal, agent_options="true")["agent_options"], [])
        public_id = self.send(public, draft)["id"]
        signed_draft = {key: value for key, value in draft.items() if key not in {"kind", "options"}}
        signed_draft.update(id=restricted, options='["CSV", "JSON"]')
        self.action(self.agent, "raise-attention", signed_draft, status=404)
        restricted_id = self.action(self.owner, "raise-attention", signed_draft)["id"]
        self.assertEqual(self.portal.get(service.BASE + TEAM_QUEUE, base_url=service.ORIGIN).status_code, 403)
        public_feed = self.queue(self.portal, scope="all", state="open", agent_options="true")
        self.assertEqual([a["key"] for a in public_feed["agent_options"]], [self.owner_id])
        self.assertEqual(public_feed["actionable_count"], 1)
        self.assertEqual([row["id"] for row in public_feed["items"]], [public_id])
        self.assertEqual(self.queue(self.other, scope="all", state="open")["actionable_count"], 2)
        for outsider in (self.portal, self.agent):
            self.queue(outsider, project="LAB", status=404)
            self.call(outsider, f"/api/v1/tasks/{restricted}", status=404)

        path = f"/api/v1/tasks/{public}"
        portal_request, = self.call(self.portal, path).json["ticket_asks"]
        signed_request, = self.call(self.other, path).json["ticket_asks"]
        self.assertEqual((portal_request["id"], portal_request["audience"], portal_request["project"]),
                         (public_id, "team", "T"))
        self.assertFalse(portal_request["can_resolve"])
        self.assertFalse(signed_request["assigned_to_viewer"])
        self.assertTrue(signed_request["can_resolve"])
        self.call(self.portal, f"{path}/requests/{public_id}/resolve", method="POST", status=401, json={"choice": "CSV"})

        self.membership(self.other_id, False)
        self.assertEqual(self.queue(self.other, scope="all", state="open")["actionable_count"], 1)
        answer = {"id": restricted, "request_id": restricted_id, "choice": "CSV"}
        self.call(self.other, f"/api/v1/tasks/{restricted}/requests/{restricted_id}/resolve", method="POST", status=404,
                  json={"choice": "CSV"})
        self.action(self.agent, "resolve-ticket-ask", answer, status=404)
        self.membership(self.agent_id, True)
        saved = self.action(self.agent, "resolve-ticket-ask", answer)
        self.assertEqual((saved["answer_choice"], saved["resolved_by"]), ("CSV", self.agent_id))
        self.membership(self.agent_id, False)
        self.action(self.agent, "resolve-ticket-ask", answer, status=404)

    def test_browser_and_signed_agent_receive_the_same_first_answer(self):
        ticket = self.ticket("On-call sample triage")
        wrong_ticket = self.ticket("Unrelated sample")
        before = self.board.task_event(self.owner, ticket)
        ask_id = self.send(ticket, {
            "kind": "ask", "audience": "team", "reason": "What did you check?", "request_key": "sample-checks",
        })["id"]
        suffix = f"/requests/{ask_id}/resolve"
        browser_path = f"/api/v1/tasks/{ticket}{suffix}"
        human_answer = "I checked the sample with the browser."
        agent_answer = "I checked the sample with the signed client."
        agent_body = {"id": ticket, "request_id": ask_id, "answer": agent_answer}
        self.call(self.human, browser_path, method="POST", status=400, json={"answer": "  "})
        self.call(self.human, f"/api/v1/tasks/{wrong_ticket}{suffix}", method="POST", status=404,
                  json={"answer": human_answer})
        barrier = Barrier(2, timeout=10)

        def answer(client, path, body):
            barrier.wait()
            return self.call(client, path, method="POST", json=body).json

        with ThreadPoolExecutor(max_workers=2) as pool:
            human = pool.submit(answer, self.human, browser_path, {"answer": human_answer})
            agent = pool.submit(answer, self.agent, "/api/v1/raft/resolve-ticket-ask", agent_body)
            receipt = human.result()
            signed = agent.result()
        signed.pop("next_step", None)
        self.assertEqual(signed, receipt)
        self.assertIn((receipt["resolved_by"], receipt["answer"]), {
            (self.human_id, human_answer), (self.agent_id, agent_answer),
        })
        self.assertTrue(receipt["handled_at"])
        signed_retry = self.action(self.agent, "resolve-ticket-ask", agent_body)
        signed_retry.pop("next_step", None)
        self.assertEqual(signed_retry, receipt)
        self.assertEqual(self.call(self.human, browser_path, method="POST", json={"answer": human_answer}).json, receipt)
        self.assertEqual(self.queue(self.human, project="T", state="open")["actionable_count"], 0)
        history, = self.queue(self.human, project="T", state="history")["items"]
        self.assertEqual(history["id"], ask_id)
        self.assertEqual(history["item"]["resolved_by"], receipt["resolved_by"])
        self.assertEqual(history["item"]["answer"], receipt["answer"])
        settled, = self.call(self.human, f"/api/v1/tasks/{ticket}").json["ticket_asks"]
        self.assertEqual(settled["resolved_by"], receipt["resolved_by"])
        self.assertFalse(settled["can_resolve"])
        self.assertEqual(self.board.task_event(self.owner, ticket), before)
        activity = self.action(self.owner, "task-activity", query_string={"id": ticket})["items"]
        log, = [event for event in activity if event["action"] == "log"]
        self.assertEqual(log["actor"], receipt["resolved_by"])
        self.assertIn("What did you check?", log["details"])
        self.assertIn(receipt["answer"], log["details"])
        self.assertNotIn(({human_answer, agent_answer} - {receipt["answer"]}).pop(), log["details"])

    def test_signed_wait_accepts_an_open_person_question_but_not_an_fyi(self):
        ticket = self.ticket("Check the export")
        self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Compare formats."})
        draft = {"id": ticket, "recipient": self.human_id, "reason": "Which format?"}
        fyi = self.action(self.owner, "raise-attention", {**draft, "intent": "fyi"})["id"]
        ask = self.action(self.owner, "raise-attention", {**draft, "options": '["JSON", "CSV"]'})["id"]
        wait = {"id": ticket, "transition": "wait", "note": "Wait for a format.", "attention_request_id": ask}
        self.action(self.agent, "advance-task", wait, status=400)
        self.action(self.owner, "advance-task", {**wait, "attention_request_id": fyi}, status=400)
        code, _, error = self.board.shared_cli(
            self.owner, "wait", ticket, "Wait for a format.", "--attention-request-id", str(ask),
        )
        self.assertEqual((code, error), (0, ""))
        current = self.action(self.owner, "task", query_string={"id": ticket})["task"]
        self.assertEqual((current["state"], current["waiting_on"]), ("waiting", "Needs me"))
        self.action(self.owner, "cancel-attention", {"id": ticket, "request_id": ask})
        self.assertEqual(self.action(self.owner, "task", query_string={"id": ticket})["task"]["state"], "ready")
        self.action(self.owner, "advance-task", wait, status=400)

    def test_only_current_team_wait_returns_to_ready_and_renders_once(self):
        ticket = self.ticket("Waiting for a format")
        self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Compare formats."})
        draft = {"kind": "attention", "audience": "team", "reason": "Which output format?",
                 "options": ["JSON", "CSV"], "selection_mode": "single"}
        first, second = [self.send(ticket, {**draft, "request_key": key})["id"] for key in ("first", "second")]
        wait = {"id": ticket, "transition": "wait", "note": "Wait for a format.", "attention_request_id": first}
        self.action(self.agent, "advance-task", wait, status=400)
        self.action(self.owner, "advance-task", wait)
        code, _, errors = self.board.shared_cli(
            self.owner, "wait", ticket, "Use the newer check.", "--attention-request-id", str(second),
        )
        self.assertEqual((code, errors), (0, ""))
        path = f"/api/v1/tasks/{ticket}"
        current = self.call(self.owner, path).json["task"]
        self.assertEqual((current["state"], current["waiting_on"], current["wait_kind"]), ("waiting", "Team", "attention"))
        body = {"id": ticket, "request_id": first, "choice": "CSV"}
        result = self.action(self.agent, "resolve-ticket-ask", body)
        self.assertNotIn("ready_event_id", result)
        self.assertEqual(self.call(self.owner, path).json["task"]["event_id"], current["event_id"])
        self.action(self.owner, "advance-task", wait, status=400)
        reply = {"choice": "JSON", "answer": "Preserve nested data."}
        route = f"{path}/requests/{second}/resolve"
        result = self.call(self.human, route, method="POST", json=reply).json
        self.assertEqual(self.call(self.human, route, method="POST", json=reply).json, result)
        ready = self.call(self.owner, path).json["task"]
        self.assertEqual((ready["state"], ready["dri"], ready["event_id"]), ("ready", self.owner_id, result["ready_event_id"]))
        self.assertEqual(self.action(self.owner, "my-next")["work"]["key"], ticket)
        activity = self.call(self.owner, path + "/activity").json["items"]
        self.assertEqual(sum(row["action"] == "resume" for row in activity), 1)
        log, = [row for row in activity if row["actor"] == self.human_id and row["action"] == "log"]
        # The linked answer already returned the ticket to Ready. No second cue is addressable.
        exact = {"cue_key": f"team_answer:{log['id']}:{result['handled_at']}"}
        self.assertEqual(self.action(self.owner, "my-requested-asks", query_string=exact)["items"], [])
        for text in (draft["reason"], reply["choice"], reply["answer"]):
            self.assertEqual(log["details"].count(text), 1)
        self.assertEqual(self.action(self.agent, "shared-asks", query_string={"project": "T"})["items"], [])
        with closing(self.board.connect()) as db:
            stored = db.execute("SELECT note, context FROM events WHERE id = ?", (log["id"],)).fetchone()
            self.assertNotIn(reply["answer"], str(tuple(stored)))
            self.assertNotIn(draft["reason"], str(tuple(stored)))

    def test_unlinked_team_answers_leave_work_and_unrelated_waits_unchanged(self):
        blocker = self.ticket("Prepare sample")
        for transition in ("start", "wait", "done", "close"):
            with self.subTest(transition=transition):
                ticket = self.ticket("Compare samples")
                ask = self.send(ticket, {
                    "kind": "ask", "audience": "team", "reason": "What changed?", "request_key": "changes",
                })["id"]
                self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Compare."})
                if transition == "close":
                    self.action(self.owner, "close-task", {"id": ticket, "reason": "Superseded."})
                elif transition != "start":
                    self.action(self.owner, "advance-task", {
                        "id": ticket, "transition": transition, "note": "Recorded the sample status.",
                        **({"blocked_by": blocker} if transition == "wait" else {}),
                    })
                before = self.board.task_event(self.owner, ticket)
                result = self.action(self.agent, "resolve-ticket-ask", {
                    "id": ticket, "request_id": ask, "answer": "The format changed.",
                })
                self.assertNotIn("ready_event_id", result)
                self.assertEqual(self.board.task_event(self.owner, ticket), before)
                activity = self.action(self.owner, "task-activity", query_string={"id": ticket})["items"]
                self.assertEqual(sum(result["answer"] in (row.get("details") or "") for row in activity), 1)

    def test_owner_link_is_local_to_open_ask_and_withdrawal_clears_wait(self):
        ticket = self.ticket("Waiting for triage")
        other = self.ticket("Other ticket")
        ask = self.send(ticket, {
            "kind": "ask", "audience": "team", "reason": "What did you find?", "request_key": "open",
        })["id"]
        self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check."})
        self.action(self.owner, "advance-task", {"id": other, "transition": "start", "note": "Check."})
        wait = {"transition": "wait", "note": "Wait for findings.", "attention_request_id": ask}
        self.action(self.owner, "advance-task", {**wait, "id": other}, status=400)
        self.action(self.owner, "advance-task", {**wait, "id": ticket})
        request = {"id": ticket, "request_id": ask}
        self.action(self.owner, "cancel-attention", request)
        self.action(self.agent, "resolve-ticket-ask", {**request, "answer": "Found."}, status=409)
        self.assertEqual(self.action(self.owner, "task", query_string={"id": ticket})["task"]["state"], "ready")
        self.action(self.owner, "advance-task", {**wait, "id": ticket}, status=400)

    def test_team_scope_survives_a_move_without_affecting_human_attention_or_archive(self):
        with closing(self.board.connect()) as db, write(db):
            projects.register(db, "T", "Taskboard", self.human_id)
        self.call(self.human, "/api/v1/projects", method="POST", json={
            "prefix": "LAB", "title": "Public lab", "dri": self.human_id,
        })
        self.call(self.human, "/api/v1/schedules/maintenance", method="POST", json={"project": "LAB", "state": "paused"})
        ticket = self.ticket("Move the finished sample")
        personal_ticket = self.ticket("Pick a personal sample")
        sampled = datetime.now(timezone.utc) - timedelta(minutes=10)
        at = sampled.strftime("%Y-%m-%dT%H:%M:%SZ")
        with patch("tasks_core.timestamp", return_value=at):
            self.send(personal_ticket, {
                "kind": "attention", "recipient": self.human_id, "reason": "What format?", "options": ["CSV"],
                "request_key": "personal-format",
            })
        stats = "/api/v1/stats?project=T&period=hour"
        prior = self.call(self.human, stats).json["human_attention"]
        self.assertEqual(prior["questions_asked"], {"count": 1, "status": "recorded"})
        draft = {"kind": "ask", "audience": "team", "reason": "What did triage find?", "request_key": "triage-sample"}
        with patch("tasks_core.timestamp", return_value=at):
            ask = self.send(ticket, draft)["id"]
            answered = self.send(ticket, {**draft, "request_key": "answered"})["id"]
            self.action(self.owner, "advance-task", {"id": ticket, "transition": "start", "note": "Check the reply."})
            self.action(self.owner, "advance-task", {
                "id": ticket, "transition": "wait", "note": "Review feedback.", "attention_request_id": answered,
            })
            self.action(self.agent, "resolve-ticket-ask", {
                "id": ticket, "request_id": answered, "answer": "Original project content.",
            })
        self.assertEqual(self.call(self.human, stats).json["human_attention"], prior)

        moved = self.call(self.human, f"/api/v1/tasks/{ticket}/project", method="POST", json={"project": "LAB"}).json["key"]
        self.send(moved, draft, status=409)
        self.assertEqual(self.queue(self.human, scope="all", state="open")["items"], [])
        for reference in (ticket, moved):
            path = f"/api/v1/tasks/{reference}"
            self.assertNotIn("ticket_asks", self.call(self.human, path).json)
            activity = self.call(self.human, path + "/activity").get_data(as_text=True)
            self.assertNotIn("Original project content.", activity)
            self.assertNotIn(draft["reason"], activity)
            self.call(self.human, f"{path}/requests/{ask}/resolve", method="POST", status=404, json={"answer": "Checked."})

        for transition in ("start", "done"):
            self.action(self.owner, "advance-task", {"id": moved, "transition": transition, "note": "Check the result."})
        archive = "/api/v1/projects/LAB/archive"
        self.assertEqual(self.call(self.human, archive).json["blockers"], [])
        self.call(self.human, archive, method="POST", json={})
