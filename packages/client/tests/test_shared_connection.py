"""Check how the shared client reports Raft transport failures."""

from http.client import IncompleteRead
import json
import subprocess
import unittest
from unittest.mock import patch

from taskboard_client.connection import SharedBoard, SharedFeedbackError, SharedReadError, confirms_write
from taskboard_client.direct import ACTION_MANIFEST_PATH, DirectBoard


class SharedConnectionTest(unittest.TestCase):
    def test_pending_ask_advisory_preserves_generated_retry_key_and_draft(self):
        board = SharedBoard("fixture-board")
        feedback = [{"level": "advisory", "code": "ASK_ALREADY_PENDING", "message": "An Ask is already pending.",
                     "override": "force"}]
        advisory = SharedFeedbackError(feedback[0]["message"], status=409, feedback=feedback)
        receipt = {"id": 2, "receipt": "Question sent"}
        draft = {"recipient": "Sam", "options": ["CSV"], "selection_mode": "single"}
        with patch.object(board, "invoke", side_effect=[advisory, receipt]) as invoke:
            with self.assertRaises(SharedFeedbackError) as rejected:
                board.raise_attention("T-7", "Which format?", **draft)
            original = invoke.call_args.args[1]
            key = original["request_key"]
            self.assertEqual(rejected.exception.status, 409)
            self.assertEqual(rejected.exception.feedback, feedback)
            self.assertIn(key, str(rejected.exception))
            self.assertEqual(board.raise_attention(
                "T-7", "Which format?", **draft, request_key=key, force=True, force_reason="The format has changed.",
            ), receipt)
            invoke.assert_called_with("raise-attention", {
                **original, "force": True, "force_reason": "The format has changed.",
            }, write=True)

    def test_action_manifest_is_bound_to_the_signed_board(self):
        url = "https://board.example/tasks" + ACTION_MANIFEST_PATH
        actions = [{"name": "my-queue"}]
        data = {"manifestUrl": url, "actions": actions}
        result = subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "data": data}), "")
        with patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke:
            board = SharedBoard("fixture-board")
            self.assertEqual(board.action_manifest(url), actions)
            self.assertIn("--list-actions", invoke.call_args.args[0])
            with self.assertRaisesRegex(RuntimeError, "differs from the signed board"):
                board.action_manifest("https://other.example" + ACTION_MANIFEST_PATH)

        board = DirectBoard("https://board.example/tasks")
        with patch.object(board, "request", return_value=(200, {"actions": actions})) as request:
            self.assertEqual(board.action_manifest(url), actions)
            with self.assertRaisesRegex(RuntimeError, "signed context did not name"):
                board.action_manifest("https://other.example" + ACTION_MANIFEST_PATH)
            request.assert_called_once_with(ACTION_MANIFEST_PATH, authenticate=False)

    def test_shared_and_direct_clients_carry_optional_work_ticket_context(self):
        envelope = {"ok": True, "data": {"result": {"receipt": "Saved"}}}
        result = subprocess.CompletedProcess([], 0, json.dumps(envelope), "")
        with patch.dict("os.environ", {"TASKBOARD_WORK_TICKETS": "T-7, OPS-2"}):
            with patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke:
                shared = SharedBoard("fixture")
                shared.invoke("task", {"id": "T-5"})
                self.assertIn("work_ticket=T-7, OPS-2", invoke.call_args.args[0])
                shared.invoke("record-activity", {"id": "T-5", "note": "Saved"}, write=True)
                self.assertEqual(json.loads(invoke.call_args.kwargs["input"]), {
                    "id": "T-5", "note": "Saved", "work_ticket": "T-7, OPS-2",
                })
            direct = DirectBoard("https://board.example/tasks")
            with patch.object(direct.opener, "open") as send:
                send.return_value.__enter__.return_value.read.return_value = b"{}"
                direct.request("/api/v1/tasks/T-5", token="fixture-only")
                self.assertEqual(send.call_args.args[0].get_header("X-taskboard-work-ticket"), "T-7, OPS-2")

    def test_create_timeout_keeps_key_out_of_retry_hint(self):
        data = {"title": "Review", "step": "Read.", "request_key": "private-key"}
        with patch("taskboard_client.connection.subprocess.run", side_effect=subprocess.TimeoutExpired([], 1)):
            with self.assertRaisesRegex(RuntimeError, "original request key") as caught:
                SharedBoard("fixture").invoke("create-task", data, write=True)
        self.assertNotIn(data["request_key"], str(caught.exception))

    def test_decision_timeout_advises_same_request_without_resending(self):
        data = {"id": "T-7", "transition": "assign-human", "request_key": "sample-key", "effort": "M"}
        with patch("taskboard_client.connection.subprocess.run", side_effect=subprocess.TimeoutExpired([], 1)) as invoke:
            with self.assertRaisesRegex(RuntimeError, "original request key") as caught:
                SharedBoard("fixture").invoke("advance-task", data, write=True)
            self.assertNotIn(data["request_key"], str(caught.exception))
            invoke.assert_called_once()

    def test_goal_work_writes_validate_the_native_acknowledgment(self):
        shared = SharedBoard("fixture")
        direct = DirectBoard("https://board.example/tasks")
        action = "change-goal-work"
        params = {"goal_id": "G-1", "ticket": "T-2", "change": "link"}
        acknowledgment = {"goal_id": "G-1", "ticket": "T-2", "linked": True, "changed": False, "linked_work": []}
        for response, confirmed in (
            (acknowledgment, True),
            ({**acknowledgment, "changed": True}, True),
            ({**acknowledgment, "goal_id": "G-2"}, False),
            ({**acknowledgment, "linked": False}, False),
            ({**acknowledgment, "changed": None}, False),
            ({"receipt": "generic receipt"}, False),
        ):
            envelope = {"ok": True, "data": {"result": response}}
            result = subprocess.CompletedProcess([], 0, json.dumps(envelope), "")
            with (
                self.subTest(response=response),
                patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke,
                patch.object(direct, "request", return_value=(200, response)) as request,
            ):
                for board in (shared, direct):
                    if confirmed:
                        self.assertEqual(board.invoke(action, params, write=True), response)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "Shared write outcome unknown"):
                            board.invoke(action, params, write=True)
                self.assertEqual(json.loads(invoke.call_args.kwargs["input"]), params)
                request.assert_called_once_with("/api/v1/raft/change-goal-work", "POST", params)

    def test_goal_run_writes_require_the_exact_native_event(self):
        shared = SharedBoard("fixture")
        direct = DirectBoard("https://board.example/tasks")
        params = {"goal_id": "G-1", "key": "advance:G-1:5:2030-01-01T00:00:00Z"}
        for action, field, other_field in (
            ("start-goal-run", "started_at", "completed_at"),
            ("complete-goal-run", "completed_at", "started_at"),
        ):
            identity = {**params, "event_id": 12}
            recorded_at = "2030-01-01T00:05:00Z"
            success = {**identity, field: recorded_at}
            for response, confirmed in (
                (success, True),
                ({**success, "goal_id": "G-2"}, False),
                ({**success, "key": "another-run"}, False),
                ({**success, "event_id": True}, False),
                ({**identity, other_field: recorded_at}, False),
                ({"receipt": "generic receipt"}, False),
            ):
                envelope = {"ok": True, "data": {"result": response}}
                reply = subprocess.CompletedProcess([], 0, json.dumps(envelope), "")
                with (
                    self.subTest(action=action, response=response),
                    patch("taskboard_client.connection.subprocess.run", return_value=reply),
                    patch.object(direct, "request", return_value=(200, response)),
                ):
                    for board in (shared, direct):
                        if confirmed:
                            self.assertEqual(board.invoke(action, params, write=True), success)
                        else:
                            with self.assertRaisesRegex(RuntimeError, "Shared write outcome unknown"):
                                board.invoke(action, params, write=True)

    def test_manual_relationship_confirmation_checks_the_outgoing_row(self):
        board = SharedBoard("fixture-board")
        fields = {"id": "T-1", "target_id": "T-2", "kind": "originated_from"}
        row = {"id": 8, "target": {"id": 42, "key": "T-2"}, "direction": "outgoing", "kind": "originated_from"}
        result = {"relationship": row, "changed": True}
        for target in ("T-2", 42, "42"):
            self.assertTrue(confirms_write(board, "save-relationship", {**fields, "target_id": target}, result))
        edit = {"id": "T-1", "kind": "originated_from", "relationship_id": 8}
        self.assertTrue(confirms_write(board, "save-relationship", edit, {**result, "changed": False}))
        for change in ({"id": 9}, {"kind": "part_of"}, {"direction": "incoming"}):
            self.assertFalse(confirms_write(board, "save-relationship", edit, {
                **result, "relationship": {**row, **change},
            }))
        self.assertFalse(confirms_write(board, "save-relationship", fields, {"receipt": "Done"}))
        for removed in (8, 9, None):
            self.assertEqual(confirms_write(board, "remove-relationship", {"relationship_id": 8}, {
                "receipt": "Removed", "relationship_id": removed,
            }), removed == 8)

    def test_goal_schedule_writes_confirm_the_saved_identity(self):
        shared = SharedBoard("fixture")
        direct = DirectBoard("https://board.example/tasks")
        action = "save-goal-schedule"
        schedule_id = "S-" + "1" * 32
        config = {"action": "review", "state": "paused", "cadence": "daily", "time_zone": "UTC"}
        create = {"goal_id": "G-1", **config}
        replace = {**create, "schedule_id": schedule_id}
        schedule = {"schedule_id": schedule_id, **config}
        saved = {"goal_id": "G-1", "schedule_id": schedule_id, "schedule": schedule, "changed": True}
        for params, response, confirmed in (
            (create, saved, True),
            (replace, {**saved, "changed": False}, True),
            (create, {**saved, "changed": False}, False),
            (create, {**saved, "changed": False, "reused": True}, True),
            (create, {**saved, "changed": False, "reused": "yes"}, False),
            (create, {**saved, "goal_id": "G-2"}, False),
            (create, {**saved, "schedule": {**schedule, "schedule_id": "S-wrong"}}, False),
            (replace, {**saved, "schedule": {**schedule, "state": "active"}}, False),
            (create, {**saved, "schedule": {"schedule_id": schedule_id}}, False),
            (create, {**saved, "changed": 1}, False),
            ({**replace, "schedule_id": "S-wrong"}, saved, False),
            (create, {"receipt": "A generic success"}, False),
        ):
            reply = subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "data": {"result": response}}), "")
            with (
                self.subTest(params=params, response=response),
                patch("taskboard_client.connection.subprocess.run", return_value=reply),
                patch.object(direct, "request", return_value=(200, response)),
            ):
                for board in (shared, direct):
                    if confirmed:
                        self.assertEqual(board.invoke(action, params, write=True), response)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "Read the schedules in goal-outcome before retrying"):
                            board.invoke(action, params, write=True)

    def test_review_receipt_confirms_the_exact_key_and_next_deadline(self):
        key = "decision_review:42:2030-04-01T10:00:00Z"
        at = "2030-04-01T11:00:00Z"
        args = {"cue_key": key, "at": at, "evidence": "Waiting for a reply."}
        result = {"cue_key": key, "review_at": at, "receipt": "Recorded"}
        self.assertTrue(confirms_write(None, "review-request", args, result))
        for field in result:
            self.assertFalse(confirms_write(None, "review-request", args, {**result, field: ""}))

    def test_idle_goal_setup_requires_a_matching_explicit_criterion_receipt(self):
        board = SharedBoard("fixture")
        idle = {"review": {"local_time": "09:30", "time_zone": "UTC"}, "advance_owner": "agent",
                "advance_mode": "idle", "advance_schedule": None}
        for request, saved, expected in (
            ({}, {}, True),
            ({"stopping_criterion": None}, {}, False),
            ({"stopping_criterion": None}, {"stopping_criterion": None}, True),
            ({"stopping_criterion": "  Check two examples. "}, {"stopping_criterion": "Check two examples."}, True),
            ({"stopping_criterion": "Check two examples."}, {"stopping_criterion": "Check one example."}, False),
        ):
            with self.subTest(request=request, saved=saved):
                result = {"changed": True, "goal": {"goal_id": "G-1", "work_setup": {**idle, **saved}}}
                self.assertEqual(confirms_write(board, "save-goal-work-setup",
                                                {"goal_id": "G-1", **idle, **request}, result), expected)

    def test_goal_work_setup_confirms_the_saved_goal_and_timing(self):
        shared = SharedBoard("fixture")
        direct = DirectBoard("https://board.example/tasks")
        review = {"local_time": "09:30", "time_zone": "UTC"}
        timing = {"cadence_hours": 4, "anchor_at": "2030-04-01T18:00:00+00:00"}
        setup = {"review": review, "advance_owner": "agent", "advance_mode": "interval", "advance_schedule": timing}
        saved = {**setup, "advance_schedule": {**timing, "anchor_at": "2030-04-01T18:00:00Z"}, "advisory": None}
        goal = {"goal_id": "G-1", "legacy_ticket": "T-1", "work_setup": saved}
        receipt = {"goal": goal, "changed": False}

        for reference, response, confirmed in (
            ({"goal_id": "G-1"}, receipt, True),
            ({"ticket": "T-1"}, receipt, True),
            ({"goal_id": "G-2"}, receipt, False),
            ({"goal_id": "G-1"}, {**receipt, "changed": 1}, False),
            ({"goal_id": "G-1"}, {"goal": {**goal, "work_setup": {**saved, "review": None}}, "changed": True}, False),
        ):
            reply = subprocess.CompletedProcess([], 0, json.dumps({"ok": True, "data": {"result": response}}), "")
            with (
                self.subTest(reference=reference, response=response),
                patch("taskboard_client.connection.subprocess.run", return_value=reply),
                patch.object(direct, "request", return_value=(200, response)),
            ):
                for board in (shared, direct):
                    params = {**reference, **setup}
                    if confirmed:
                        self.assertEqual(board.invoke("save-goal-work-setup", params, write=True), response)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "Read the work setup in goal-outcome before retrying"):
                            board.invoke("save-goal-work-setup", params, write=True)

    def test_goal_work_writes_confirm_exact_ticket_or_signed_alias(self):
        shared = SharedBoard("fixture")
        direct = DirectBoard("https://board.example/tasks")
        response = {"goal_id": "G-1", "ticket": "T-3", "linked": True, "changed": True, "linked_work": []}

        def reply(result):
            envelope = {"ok": True, "data": {"result": result}}
            return subprocess.CompletedProcess([], 0, json.dumps(envelope), "")

        for requested, resolution, confirmed in (
            ("t-003", None, True),
            ("T-2", "T-2", False),
            ("OPS-2", "T-3", True),
            ("OPS-2", "T-4", False),
            ("OPS-2", "", False),
        ):
            params = {"goal_id": "G-1", "ticket": requested, "change": "link"}
            raft_replies = [reply(response)]
            direct_replies = [(200, response)]
            if resolution:
                result = {"task": {"key": resolution}}
                raft_replies.append(reply(result))
                direct_replies.append((200, result))
            elif resolution is not None:
                failure = {"ok": False, "error": {
                    "code": "INTEGRATION_INVOKE_FAILED", "message": "service action failed (HTTP 404)",
                }}
                raft_replies.append(subprocess.CompletedProcess([], 1, json.dumps(failure), ""))
                direct_replies.append((404, {"error": "Ticket not found."}))
            with (
                self.subTest(requested=requested, resolution=resolution),
                patch("taskboard_client.connection.subprocess.run", side_effect=raft_replies) as invoke,
                patch.object(direct, "request", side_effect=direct_replies) as request,
            ):
                for board in (shared, direct):
                    if confirmed:
                        self.assertEqual(board.invoke("change-goal-work", params, write=True), response)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "Shared write outcome unknown"):
                            board.invoke("change-goal-work", params, write=True)
                self.assertEqual(invoke.call_count, len(raft_replies))
                self.assertEqual(request.call_count, len(direct_replies))
                self.assertEqual(json.loads(invoke.call_args_list[0].kwargs["input"]), params)
                self.assertEqual(request.call_args_list[0].args, ("/api/v1/raft/change-goal-work", "POST", params))
                if resolution is not None:
                    self.assertIsNone(invoke.call_args_list[1].kwargs["input"])
                    self.assertIn("task", invoke.call_args_list[1].args[0])
                    self.assertIn(f"id={requested}", invoke.call_args_list[1].args[0])
                    self.assertEqual(request.call_args_list[1].args, (f"/api/v1/raft/task?id={requested}", "GET", None))

    def test_error_stream_preserves_confirmed_rejections_and_uncertain_writes(self):
        reason = "Cannot wait on a Ready ticket."
        cases = (
            (f'service action failed (HTTP 409); response body: {json.dumps({"error": reason})}',
             f"Shared write rejected. {reason}"),
            ('service action failed (HTTP 401); response body: {"error":"Sign in first."}',
             "Shared write rejected. The Tasks app did not accept the current Raft session."),
            ('service action failed (HTTP 502); response body: {"error":"Unavailable."}',
             "Shared write outcome unknown."),
            ('service action timed out; response body: {"error":"Saw HTTP 409 upstream."}',
             "Shared write outcome unknown."),
        )
        board = SharedBoard("fixture-board")
        for message, expected in cases:
            with self.subTest(message=message):
                error = {"code": "INTEGRATION_INVOKE_FAILED", "message": message}
                result = subprocess.CompletedProcess([], 1, "", json.dumps({"ok": False, "error": error}))
                with patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke:
                    with self.assertRaises(RuntimeError) as failure:
                        board.invoke("advance-task", {"id": "T-1", "transition": "wait"}, write=True)
                self.assertTrue(str(failure.exception).startswith(expected), str(failure.exception))
                if "HTTP 401" in message:
                    self.assertIn("raft integration login --service fixture-board", str(failure.exception))
                self.assertEqual(invoke.call_count, 1)

    def test_rendered_raft_advisory_preserves_checkpoint_retry_fields(self):
        reason = "T-1 is owned by Avery."
        code = "PEER_CONTENT_CONFIRMATION_REQUIRED"
        feedback = [{
            "level": "advisory", "code": code, "message": reason, "override": "force",
            "reason_field": "force_reason", "retry_example": {"force": True, "force_reason": "Explain the retry."},
        }]
        message = (f"service action answered HTTP 409 {code}:\n  │ {reason}\n"
                   f"other fields: {json.dumps({'feedback': feedback})}")
        board = SharedBoard("fixture-board")
        params = {"id": "T-1", "note": "Fictional checkpoint."}
        error = {"message": message, "fault_domain": None}
        for domain in (None, "integration_action_transport"):
            with self.subTest(domain=domain):
                reply = {"ok": False, "error": {**error, "fault_domain": domain}}
                result = subprocess.CompletedProcess([], 1, json.dumps(reply), "")
                with patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke:
                    if domain is None:
                        with self.assertRaises(SharedFeedbackError) as rejection:
                            board.invoke("record-checkpoint", params, write=True)
                        self.assertEqual(rejection.exception.status, 409)
                        self.assertEqual(rejection.exception.feedback, feedback)
                        self.assertIn(reason, str(rejection.exception))
                    else:
                        with self.assertRaisesRegex(RuntimeError, "Shared write outcome unknown"):
                            board.invoke("record-checkpoint", params, write=True)
                invoke.assert_called_once()

    def test_merge_verification_rejection_is_distinct_from_a_gateway_failure(self):
        shared = SharedBoard("fixture-board")
        direct = DirectBoard("https://board.example/tasks")
        params = {"id": "T-1", "merge_url": "https://github.com/example/board/pull/17", "merge_commit": "a" * 40}
        reason = "GitHub could not confirm the merge."
        for status, expected in ((424, reason), (503, "Shared write outcome unknown")):
            response = {"error": reason}
            reply = {"ok": False, "error": {
                "code": "INTEGRATION_INVOKE_FAILED",
                "message": f"service action failed (HTTP {status})",
                "details": {"response_body": response},
            }}
            result = subprocess.CompletedProcess([], 1, json.dumps(reply), "")
            with (
                self.subTest(status=status),
                patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke,
                patch.object(direct, "request", return_value=(status, response)) as request,
            ):
                for board in (shared, direct):
                    with self.assertRaises(RuntimeError) as failure:
                        board.invoke("fetch-github", params, write=True)
                    self.assertIn(expected, str(failure.exception))
                self.assertEqual(invoke.call_count, 1)
                request.assert_called_once_with("/api/v1/raft/fetch-github", "POST", params)

    def test_ordinary_checkpoint_reconciles_signed_activity_without_replay(self):
        shared = SharedBoard("fixture-board")
        direct = DirectBoard("https://board.example/tasks")
        params = {"id": "OPS-7", "note": "private fixture", "details": "private details"}
        body = {"code": "POSTGRES_WRITE_OUTCOME_UNKNOWN"}
        failure = {"ok": False, "error": {
            "code": "INTEGRATION_INVOKE_FAILED", "message": "service action failed (HTTP 503)",
            "details": {"response_body": body},
        }}
        for carrier, response in (
            (subprocess.TimeoutExpired(["raft"], 45), RuntimeError("Lost response")),
            (subprocess.CompletedProcess([], 0, "", ""), ConnectionResetError()),
            (subprocess.CompletedProcess([], 0, '{"ok":', ""), IncompleteRead(b"private")),
            (subprocess.CompletedProcess([], 0, '{"ok":true,"data":{"result":{}}}', ""), (200, {})),
            (subprocess.CompletedProcess([], 1, json.dumps(failure), ""), (503, body)),
        ):
            with (
                self.subTest(carrier=carrier),
                patch("taskboard_client.connection.subprocess.run", side_effect=[carrier]) as invoke,
                patch.object(direct, "request", side_effect=[response]) as request,
            ):
                for board in (shared, direct):
                    with self.assertRaises(RuntimeError) as caught:
                        board.invoke("record-checkpoint", params, write=True)
                    message = str(caught.exception)
                    for part in ("signed Activity", "original signed command prefix", "`show OPS-7`",
                                 "task-activity?id=OPS-7", "&before=N", "next_cursor",
                                 "actor, time, exact note, details and links", "event ID",
                                 "unique match", "ambiguous or inaccessible", "Do not resend"):
                        self.assertIn(part, message)
                    self.assertNotIn("private", message)
                    self.assertNotIn("--shared", message)
                    if response == (503, body):
                        self.assertIn("PostgreSQL", message)
                        self.assertIn("HTTP 503", message)
                invoke.assert_called_once()
                request.assert_called_once_with("/api/v1/raft/record-checkpoint", "POST", params)

    def test_checkpoint_guidance_preserves_known_failures_and_keyed_wait_reviews(self):
        params = {"id": "T-7", "note": "Fixture"}
        direct = DirectBoard("https://board.example/tasks")
        for status, body, expected in (
            (409, {"error": "Already resolved."}, "Already resolved"),
            (503, {"code": "POSTGRES_UNAVAILABLE"}, "database is temporarily unavailable"),
            (503, {"code": "POSTGRES_WRITE_OUTCOME_UNKNOWN"}, "Check the saved ticket or receipt"),
        ):
            keyed = body.get("code") == "POSTGRES_WRITE_OUTCOME_UNKNOWN"
            data = {**params, "wait_review_key": "fixture"} if keyed else params
            reply = {"ok": False, "error": {
                "code": "INTEGRATION_INVOKE_FAILED", "message": f"service action failed (HTTP {status})",
                "details": {"response_body": body},
            }}
            result = subprocess.CompletedProcess([], 1, json.dumps(reply), "")
            with (
                self.subTest(status=status, keyed=keyed),
                patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke,
                patch.object(direct, "request", return_value=(status, body)) as request,
            ):
                for board in (SharedBoard("fixture-board"), direct):
                    with self.assertRaisesRegex(RuntimeError, expected) as caught:
                        board.invoke("record-checkpoint", data, write=True)
                    self.assertNotIn("signed Activity", str(caught.exception))
                invoke.assert_called_once()
                request.assert_called_once()

    def test_confirmed_postgres_write_outages_preserve_outcome_and_do_not_replay(self):
        shared = SharedBoard("fixture-board")
        direct = DirectBoard("https://board.example/tasks")
        params = {"id": "T-1", "note": "Fictional checkpoint"}
        for code, text in (
            ("POSTGRES_UNAVAILABLE", "database is temporarily unavailable"),
            ("POSTGRES_WRITE_OUTCOME_UNKNOWN", "Check the saved ticket or receipt"),
        ):
            body = {"code": code}
            reply = {"ok": False, "error": {
                "code": "INTEGRATION_INVOKE_FAILED",
                "message": "service action failed (HTTP 503)",
                "details": {"response_body": body},
            }}
            result = subprocess.CompletedProcess([], 1, json.dumps(reply), "")
            with (
                self.subTest(code=code),
                patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke,
                patch.object(direct, "request", return_value=(503, body)) as request,
            ):
                for board in (shared, direct):
                    with self.assertRaisesRegex(RuntimeError, text):
                        board.invoke("record-activity", params, write=True)
                self.assertEqual(invoke.call_count, 1)
                request.assert_called_once_with("/api/v1/raft/record-activity", "POST", params)

    def test_read_classification_uses_the_carrier_status_and_preserves_single_invocation(self):
        cases = (
            (subprocess.TimeoutExpired(["raft"], 45), "timeout", True),
            (FileNotFoundError(), "raft-unavailable", False),
            (KeyboardInterrupt(), "interrupted", False),
            (subprocess.CompletedProcess([], 1, "", "Error: service action failed (HTTP 504)\n"
                                         "Code: INTEGRATION_INVOKE_FAILED\n"), "http-504", True),
            (subprocess.CompletedProcess([], 1, "", json.dumps({
                "ok": False, "error": {"code": "INTEGRATION_INVOKE_FAILED",
                                       "message": 'failed; response body: {"error":"HTTP 503"}'},
            })), "raft-invocation-failed", False),
            (subprocess.CompletedProcess([], 1, "", json.dumps({
                "ok": False, "error": {"code": "INTEGRATION_INVOKE_FAILED",
                                       "message": "Unknown carrier failure mentioning HTTP 503"},
            })), "raft-invocation-failed", False),
        )
        for result, reason, retryable in cases:
            with self.subTest(reason=reason), patch("taskboard_client.connection.subprocess.run", side_effect=[result]) as call:
                with self.assertRaises(SharedReadError) as failure:
                    SharedBoard("fixture-board").invoke("my-queue")
                self.assertEqual((failure.exception.reason, failure.exception.retryable), (reason, retryable))
                self.assertEqual(call.call_count, 1)

    def test_untyped_error_envelope_requires_an_exact_action_response(self):
        reference = "38f7d50d-c2cd-41b5-a416-da555bb92d23"
        header = "service action failed (HTTP 409)"
        body = json.dumps({"error": "Unpark\n the ticket first."})
        board = SharedBoard("fixture-board")
        for overrides, expected in (
            ({}, f"Shared write rejected. Unpark the ticket first. (HTTP 409, reference {reference})"),
            ({"correlation_id": "https://private.example"}, "Shared write rejected. Unpark the ticket first. (HTTP 409)"),
            ({"message": "transport error mentioning HTTP 409"}, "Shared write outcome unknown."),
            ({"message": 'failed; response body: {"error":"HTTP 409"}'}, "Shared write outcome unknown."),
            ({"fault_domain": "integration_action_transport"}, "Shared write outcome unknown."),
            ({"code": "UNRECOGNIZED_FIXTURE_ERROR"}, "Shared write outcome unknown."),
        ):
            error = {
                "message": f"{header}; response body: {body}",
                "correlation_id": reference,
                "effect": None,
                "fault_domain": None,
                "layer": None,
                "retryable": None,
                **overrides,
            }
            result = subprocess.CompletedProcess([], 1, "", json.dumps({"ok": False, "error": error}))
            with self.subTest(overrides=overrides), patch("taskboard_client.connection.subprocess.run", return_value=result) as call:
                with self.assertRaises(RuntimeError) as failure:
                    board.invoke("advance-task", write=True)
                self.assertTrue(str(failure.exception).startswith(expected), str(failure.exception))
                self.assertEqual(call.call_count, 1)

    def test_typed_manager_denial_from_the_installed_raft_carrier(self):
        explanation = "Only this project's manager can access its Raft channel setting."
        error = {
            "message": f"service action answered HTTP 403 MANAGER_ONLY:\n{explanation}",
            "fault_domain": None,
            "layer": None,
            "retryable": None,
            "effect": None,
            "correlation_id": None,
        }
        board = SharedBoard("fixture-board")
        for action, domain, status in (
            ("raft-channel-show", None, "http-403"),
            ("raft-channel-show", "integration_action_transport", "raft-action-transport"),
            ("my-queue", None, "raft-invocation-failed"),
        ):
            envelope = json.dumps({"ok": False, "error": {**error, "fault_domain": domain}})
            result = subprocess.CompletedProcess([], 1, envelope, "")
            with self.subTest(action=action, domain=domain), patch(
                "taskboard_client.connection.subprocess.run", return_value=result,
            ) as invoke:
                with self.assertRaises(SharedReadError) as failure:
                    board.invoke(action, {"project": "T"})
                self.assertEqual(failure.exception.reason, status)
                self.assertFalse(failure.exception.retryable)
                self.assertNotIn("integration login", str(failure.exception))
                self.assertEqual(explanation in str(failure.exception), status == "http-403")
                invoke.assert_called_once()

    def test_activity_write_denial_requires_exact_action_and_body(self):
        board = SharedBoard("fixture-board")
        reason = "You need project write access to add Activity to this record."
        body = {"error": reason, "feedback": [{"code": "FORBIDDEN", "level": "error", "message": reason}]}
        prefix = "service session was rejected or expired (HTTP 403)"
        for action, domain, payload, denied in (
            ("record-activity", "integration_action", body, True),
            ("record-activity", None, {"error": reason}, True),
            ("record-activity", "integration_action_transport", body, False),
            ("record-activity", "integration_session_transport", body, False),
            ("record-activity", None, None, False),
            ("record-activity", None, {"error": "private text"}, False),
            ("record-activity", None, {**body, "code": "OTHER"}, False),
            ("advance-task", None, body, False),
        ):
            message = prefix + ("; response body: " + json.dumps(payload) if payload else "")
            failure = {"message": message, "fault_domain": domain, "code": "INTEGRATION_INVOKE_FAILED"}
            result = subprocess.CompletedProcess([], 1, "", json.dumps({"ok": False, "error": failure}))
            with self.subTest(action=action, domain=domain, payload=payload), patch(
                "taskboard_client.connection.subprocess.run", return_value=result,
            ) as invoke:
                with self.assertRaises(RuntimeError) as caught:
                    board.invoke(action, {"id": "T-1", "note": "private text"}, write=True)
                text = str(caught.exception)
                self.assertNotIn("private text", text)
                self.assertEqual("Shared write outcome unknown" in text, not denied)
                self.assertEqual(reason in text, denied)
                self.assertEqual("HTTP 403" in text, denied)
                invoke.assert_called_once()

    def test_attention_owner_denial_requires_verified_action_response(self):
        board = SharedBoard("fixture-board")
        explanation = "Only the task owner can raise an attention request."
        feedback = [{"code": "FORBIDDEN", "level": "error", "message": explanation}]
        prefix = "service session was rejected or expired (HTTP 403); response body: "
        body = {"error": explanation, "feedback": feedback}
        for domain, payload, denied in (
            ("integration_action", json.dumps(body), True),
            (None, json.dumps({"error": explanation}), True),
            ("integration_action_transport", json.dumps(body), False),
            ("integration_session_transport", json.dumps(body), False),
            (None, json.dumps({"error": "private text"}), False),
            (None, json.dumps(body)[:-1], False),
            (None, json.dumps({**body, "code": "OTHER"}), False),
        ):
            error = {"message": prefix + payload, "fault_domain": domain}
            result = subprocess.CompletedProcess([], 1, "", json.dumps({"ok": False, "error": error}))
            with self.subTest(domain=domain, payload=payload), patch(
                "taskboard_client.connection.subprocess.run", return_value=result,
            ) as invoke:
                with self.assertRaises(RuntimeError) as caught:
                    board.raise_attention("T-7", "private text", intent="fyi", request_key="fixture-key")
                message = str(caught.exception)
                self.assertNotIn("private text", message)
                self.assertEqual("Ask the task owner" in message, denied)
                self.assertEqual("HTTP 403" in message, denied)
                self.assertEqual("Retry the same request with key fixture-key" in message, not denied)
                invoke.assert_called_once()
        with patch("taskboard_client.connection.subprocess.run", side_effect=subprocess.TimeoutExpired([], 45)) as invoke:
            with self.assertRaisesRegex(RuntimeError, "outcome unknown.*key fixture-key"):
                board.raise_attention("T-7", "private text", intent="fyi", request_key="fixture-key")
            invoke.assert_called_once()

    def test_extension_health_manager_denial_from_the_installed_raft_carrier(self):
        explanation = "Only this project's manager can read its extension health."
        prefix = "service session was rejected or expired (HTTP 403); response body: "
        board = SharedBoard("fixture-board")
        for action, domain, body, expected in (
            ("project-extension-health", None, {"error": explanation}, True),
            ("project-extension-health", None, {"error": "Sign in again."}, False),
            ("project-extension-health", "integration_action_transport", {"error": explanation}, False),
            ("project-extension-health", "integration_session_transport", {"error": explanation}, False),
            ("my-queue", None, {"error": explanation}, False),
        ):
            error = {"message": prefix + json.dumps(body), "fault_domain": domain}
            failure = json.dumps({"ok": False, "error": error})
            result = subprocess.CompletedProcess([], 1, "", failure)
            with self.subTest(action=action, domain=domain, body=body), patch(
                "taskboard_client.connection.subprocess.run", return_value=result,
            ) as invoke:
                with self.assertRaises(SharedReadError) as denied:
                    board.invoke(action, {"project": "T"})
                self.assertEqual(denied.exception.reason == "http-403", expected)
                self.assertEqual(explanation in str(denied.exception), expected)
                self.assertFalse(denied.exception.retryable)
                invoke.assert_called_once()

    def test_terminal_read_diagnostics_distinguish_safe_carrier_categories(self):
        for code, domain, expected in (
            ("INTEGRATION_NOT_FOUND", None, "raft-integration-missing"),
            ("INVALID_ARG", None, "raft-before-dispatch"),
            ("INTEGRATION_INVOKE_FAILED", "integration_action_transport", "raft-action-transport"),
            ("UNRECOGNIZED_FIXTURE_ERROR", "private-fixture-domain", "unclassified"),
            (None, None, "carrier-no-reply"),
        ):
            response = {"ok": False, "error": {
                "code": code, "fault_domain": domain, "message": "private-fixture-output",
            }}
            result = subprocess.CompletedProcess([], 1, "", json.dumps(response) if code else "private-fixture-output")
            with self.subTest(expected=expected), patch("taskboard_client.connection.subprocess.run", return_value=result) as call:
                with self.assertRaises(SharedReadError) as failure:
                    SharedBoard("fixture-board").invoke("my-queue")
                self.assertEqual(failure.exception.reason, expected)
                self.assertFalse(failure.exception.retryable)
                self.assertNotIn("private-fixture", str(failure.exception))
                diagnostic = {"exit_code": 1, "output": "error-envelope" if code else "unstructured"}
                if code:
                    diagnostic["error_code"] = "other" if expected == "unclassified" else code
                if expected == "raft-action-transport":
                    diagnostic["fault_domain"] = domain
                self.assertEqual(failure.exception.carrier, diagnostic)
                self.assertEqual(call.call_count, 1)

    def test_only_typed_carrier_timeouts_are_retryable_reads(self):
        error = {
            "code": "INTEGRATION_INVOKE_FAILED",
            "fault_domain": "integration_action_transport",
            "retryable": True,
            "message": "service action transport failed before a response (timeout at a private URL)",
            "details": {"cause_class": "timeout", "cause_code": "ETIMEDOUT"},
        }
        for overrides, expected in (
            ({}, True),
            ({"retryable": False}, False),
            ({"fault_domain": "integration_action"}, False),
            ({"details": {"cause_class": "connection_reset"}}, False),
        ):
            with self.subTest(overrides=overrides):
                result = subprocess.CompletedProcess([], 1, "", json.dumps({"ok": False, "error": {**error, **overrides}}))
                with patch("taskboard_client.connection.subprocess.run", return_value=result) as call:
                    with self.assertRaises(SharedReadError) as failure:
                        SharedBoard("fixture-board").invoke("my-queue")
                    self.assertEqual(failure.exception.retryable, expected)
                    self.assertNotIn("private URL", str(failure.exception))
                    self.assertEqual(call.call_count, 1)
                    with self.assertRaisesRegex(RuntimeError, "Shared write outcome unknown"):
                        SharedBoard("fixture-board").invoke("advance-task", write=True)
                    self.assertEqual(call.call_count, 2)

    def test_legacy_plain_error_carrier_still_classifies_the_status(self):
        result = subprocess.CompletedProcess(
            [], 1, "", "Error: service action failed (HTTP 409)\nCode: INTEGRATION_INVOKE_FAILED\n",
        )
        with patch("taskboard_client.connection.subprocess.run", return_value=result) as invoke:
            with self.assertRaisesRegex(RuntimeError, r"Shared write rejected.*HTTP 409"):
                SharedBoard("fixture-board").invoke("advance-task", write=True)
        self.assertEqual(invoke.call_count, 1)
