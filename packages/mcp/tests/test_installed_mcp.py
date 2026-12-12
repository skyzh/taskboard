"""Check the tool contract of an installed Taskboard adapter."""

import unittest
from unittest.mock import call, patch

from mcp.server.mcpserver.exceptions import ToolError

from taskboard_client import SharedBoard
from taskboard_client.direct import DirectBoard
from taskboard_mcp import build_server


class InstalledMcpTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_contract(self):
        server = build_server(SharedBoard("tasks-board"))
        self.assertIn("explicit plan-only request", server.instructions)
        self.assertIn("approved plan through implementation and verification", server.instructions)
        self.assertIn("launch independent parts in parallel", server.instructions)
        tools = {tool.name: tool for tool in await server.list_tools()}
        self.assertEqual(set(tools), {
            "taskboard_context", "taskboard_queue", "taskboard_ticket", "taskboard_reviews", "taskboard_search_tickets",
            "taskboard_search_results", "taskboard_search_result", "taskboard_tagged_tickets",
            "taskboard_next", "taskboard_goal_occurrences", "taskboard_set_ticket_watch", "taskboard_watched_activity",
            "taskboard_save_relationship", "taskboard_remove_relationship",
            "taskboard_link_reference", "taskboard_remove_ticket_link", "taskboard_my_activity",
            "taskboard_ready_wake_history", "taskboard_due_ticket_reminders", "taskboard_readiness",
            "taskboard_start", "taskboard_update", "taskboard_wait", "taskboard_resume", "taskboard_done",
            "taskboard_close",
            "taskboard_propose_wait", "taskboard_wait_verification", "taskboard_record_wait_verdict",
            "taskboard_confirm_blocker", "taskboard_confirm_external_wait",
            "taskboard_reopen", "taskboard_create_project", "taskboard_move_ticket",
            "taskboard_reassign", "taskboard_unassign", "taskboard_transfer",
            "taskboard_assign_human", "taskboard_decision_delivery", "taskboard_raise_attention",
            "taskboard_requested_asks", "taskboard_sent_requests", "taskboard_edit_fyi", "taskboard_cancel_attention",
            "taskboard_cue_pauses", "taskboard_set_cue_pause", "taskboard_fyi_revisions",
            "taskboard_activity", "taskboard_create_ticket", "taskboard_edit_ticket", "taskboard_log",
            "taskboard_set_priority", "taskboard_set_ticket_field", "taskboard_set_ticket_tag",
            "taskboard_edit_checklist", "taskboard_set_ticket_reminder", "taskboard_record_decision",
            "taskboard_park", "taskboard_unpark",
            "taskboard_projects", "taskboard_field_guidance", "taskboard_project_watcher_config",
            "taskboard_project_extension_health",
            "taskboard_reports_summary", "taskboard_dependency_edges", "taskboard_project_resources", "taskboard_resource_history",
            "taskboard_stats_runtime_coverage",
            "taskboard_dri_postboard", "taskboard_dri_postboard_history", "taskboard_save_dri_postboard",
            "taskboard_raft_channel", "taskboard_set_raft_channel",
            "taskboard_checkpoint", "taskboard_backfill_activity", "taskboard_delete_activity",
            "taskboard_recurring_schedule", "taskboard_maintenance_schedule", "taskboard_goals", "taskboard_wake_subscriptions",
            "taskboard_set_wake_subscription",
            "taskboard_update_maintenance_schedule",
            "taskboard_create_recurring_schedule", "taskboard_enable_ticket_recurrence",
            "taskboard_recurring_schedules", "taskboard_resume_ticket_recurrence", "taskboard_disable_ticket_recurrence",
            "taskboard_set_recurring_schedule_state", "taskboard_complete_recurring_review",
            "taskboard_goal_reminder", "taskboard_complete_goal_occurrence",
            "taskboard_goal_outcome", "taskboard_goal_reviews", "taskboard_change_goal_work", "taskboard_transfer_goal_owner",
            "taskboard_change_ticket_goal",
            "taskboard_start_goal_run", "taskboard_complete_goal_run", "taskboard_save_goal_schedule",
            "taskboard_save_goal_work_setup",
            "taskboard_knowledge_areas", "taskboard_knowledge_sweep", "taskboard_worker_checkpoint",
            "taskboard_start_worker", "taskboard_report_worker", "taskboard_collect_worker", "taskboard_stop_worker",
            "taskboard_set_worker_checkpoint",
            "taskboard_knowledge_stage", "taskboard_knowledge_reconcile", "taskboard_knowledge_archive", "taskboard_knowledge_assign",
            "taskboard_knowledge_stage_review", "taskboard_knowledge_stage_withdraw",
            "taskboard_project_access", "taskboard_set_project_access", "taskboard_agent_usage", "taskboard_api_usage",
            "taskboard_delegate", "taskboard_manual_review", "taskboard_ask_agent",
            "taskboard_resolve_ask", "taskboard_resolve_question",
            "taskboard_save_standing_goal", "taskboard_standing_pass",
            "taskboard_attachment_list", "taskboard_attachment_upload", "taskboard_attachment_read",
            "taskboard_attachment_remove",
        })
        stage = tools["taskboard_knowledge_stage"]
        self.assertEqual(stage.input_schema["required"], ["entry", "source"])
        self.assertIn("review_event", stage.input_schema["properties"])
        self.assertTrue(stage.annotations.idempotent_hint)
        self.assertTrue(tools["taskboard_knowledge_stage_review"].annotations.read_only_hint)
        withdraw = tools["taskboard_knowledge_stage_withdraw"]
        self.assertEqual(withdraw.input_schema["required"], ["entry", "staged_event", "entry_revision"])
        self.assertTrue(withdraw.annotations.idempotent_hint)
        reconcile = tools["taskboard_knowledge_reconcile"]
        self.assertEqual(reconcile.input_schema["required"], ["project"])
        self.assertTrue(reconcile.annotations.idempotent_hint)
        self.assertEqual(tools["taskboard_knowledge_assign"].input_schema["required"], ["entry"])
        self.assertEqual(tools["taskboard_transfer_goal_owner"].input_schema["required"],
                         ["owner", "expected_owner", "note"])
        worker_check = tools["taskboard_set_worker_checkpoint"]
        self.assertEqual(worker_check.input_schema["required"], ["run", "mode"])
        self.assertTrue(worker_check.annotations.idempotent_hint)
        for name, fields in (
            ("start", ["run", "handle"]),
            ("report", ["run", "note", "result"]),
            ("collect", ["run", "note"]),
            ("stop", ["run", "note"]),
        ):
            worker_tool = tools[f"taskboard_{name}_worker"]
            self.assertEqual(worker_tool.input_schema["required"], fields)
            self.assertFalse(worker_tool.annotations.idempotent_hint)
        self.assertEqual(tools["taskboard_start"].input_schema["required"], ["ticket", "note"])
        self.assertEqual(tools["taskboard_update"].input_schema["required"], ["ticket", "note"])
        self.assertEqual(tools["taskboard_done"].input_schema["required"], ["ticket", "note"])
        close = tools["taskboard_close"]
        self.assertEqual(close.input_schema["required"], ["ticket", "reason"])
        self.assertTrue(close.annotations.destructive_hint)
        self.assertFalse(close.annotations.idempotent_hint)
        tagged = tools["taskboard_tagged_tickets"]
        self.assertEqual(tagged.input_schema["required"], ["project", "tag"])
        self.assertTrue(tagged.annotations.read_only_hint)
        tag = tools["taskboard_set_ticket_tag"]
        self.assertEqual(tag.input_schema["required"], ["ticket", "tag", "change"])
        self.assertTrue(tag.annotations.idempotent_hint)
        for name, exact_field in (("wait", "wait_attempt_id"), ("resume", "review_wait")):
            operation = tools[f"taskboard_{name}"]
            self.assertEqual(operation.input_schema["required"], ["ticket", "note"])
            self.assertIn(exact_field, operation.input_schema["properties"])
            self.assertFalse(operation.annotations.idempotent_hint)
        proposal = tools["taskboard_propose_wait"]
        self.assertEqual(proposal.input_schema["required"], ["ticket", "attempt_key", "reviewer", "wait"])
        self.assertEqual(proposal.input_schema["properties"]["wait"]["type"], "object")
        self.assertTrue({"force", "force_reason"} <= proposal.input_schema["properties"].keys())
        self.assertTrue(tools["taskboard_wait_verification"].annotations.read_only_hint)
        self.assertEqual(tools["taskboard_record_wait_verdict"].input_schema["required"], ["ticket", "attempt_id", "verdict", "note"])
        self.assertEqual(tools["taskboard_confirm_external_wait"].input_schema["required"], ["ticket", "wait_event_id", "note", "url"])
        confirm = tools["taskboard_confirm_blocker"]
        self.assertEqual(confirm.input_schema["required"], ["ticket", "wait_event", "note"])
        self.assertIn("blocker_event", confirm.input_schema["properties"])
        self.assertFalse(confirm.annotations.idempotent_hint)
        move = tools["taskboard_move_ticket"]
        self.assertEqual(move.input_schema["required"], ["ticket", "project"])
        self.assertTrue(move.annotations.idempotent_hint)
        self.assertTrue({"eta", "clear_eta"} <= set(tools["taskboard_update"].input_schema["properties"]))
        next_work = tools["taskboard_next"]
        self.assertEqual(set(next_work.input_schema["properties"]), {"project", "scope", "for_wake", "refresh_guidance"})
        self.assertFalse(next_work.annotations.read_only_hint)
        self.assertFalse(next_work.annotations.destructive_hint)
        occurrences = tools["taskboard_goal_occurrences"]
        self.assertEqual(set(occurrences.input_schema["properties"]), {"project", "scope"})
        self.assertTrue(occurrences.annotations.read_only_hint)
        watch = tools["taskboard_set_ticket_watch"]
        self.assertEqual(watch.input_schema["required"], ["ticket", "watch"])
        self.assertEqual(watch.input_schema["properties"]["watch"]["type"], "boolean")
        self.assertFalse(watch.annotations.read_only_hint)
        self.assertFalse(watch.annotations.destructive_hint)
        self.assertTrue(watch.annotations.idempotent_hint)
        subscription = tools["taskboard_set_wake_subscription"]
        self.assertEqual(subscription.input_schema["required"], ["event_type", "enabled"])
        self.assertEqual(subscription.input_schema["properties"]["enabled"]["type"], "boolean")
        self.assertTrue(subscription.annotations.idempotent_hint)
        for name in ("taskboard_watched_activity", "taskboard_my_activity"):
            activity = tools[name]
            self.assertEqual(set(activity.input_schema["properties"]), {"project", "scope", "limit", "before"})
            self.assertTrue(activity.annotations.read_only_hint)
        source = tools["taskboard_link_reference"]
        self.assertEqual(source.input_schema["required"], ["ticket", "label", "url"])
        self.assertFalse(source.annotations.read_only_hint)
        self.assertTrue(source.annotations.idempotent_hint)
        remove_link = tools["taskboard_remove_ticket_link"]
        self.assertEqual(remove_link.input_schema["required"], ["ticket", "removal_key"])
        self.assertEqual(remove_link.annotations, tools["taskboard_attachment_remove"].annotations)
        for action, fields in (
            ("reassign", ["ticket", "owner", "reason"]),
            ("unassign", ["ticket", "reason"]),
            ("transfer", ["ticket", "owner", "note"]),
        ):
            tool = tools[f"taskboard_{action}"]
            self.assertEqual(tool.input_schema["required"], fields)
            self.assertFalse(tool.annotations.idempotent_hint)
        edit_checklist = tools["taskboard_edit_checklist"]
        self.assertEqual(edit_checklist.input_schema["required"], ["ticket", "action"])
        self.assertEqual(edit_checklist.input_schema["properties"]["action"]["enum"],
                         ["add", "rename", "reopen", "remove", "skip", "cancel"])
        self.assertFalse(edit_checklist.annotations.idempotent_hint)
        priority = tools["taskboard_set_priority"]
        self.assertEqual(priority.input_schema["required"], ["ticket", "priority"])
        self.assertEqual(priority.input_schema["properties"]["priority"]["enum"], ["high", "normal", "low"])
        self.assertTrue(priority.annotations.idempotent_hint)
        ticket_field = tools["taskboard_set_ticket_field"]
        self.assertEqual(ticket_field.input_schema["required"], ["ticket", "field", "method", "basis"])
        self.assertEqual(set(ticket_field.input_schema["properties"]), {
            "ticket", "field", "method", "basis", "value", "currency", "coverage", "url", "label",
        })
        self.assertFalse(ticket_field.annotations.read_only_hint)
        self.assertTrue(ticket_field.annotations.idempotent_hint)
        reminder = tools["taskboard_set_ticket_reminder"]
        self.assertEqual(reminder.input_schema["required"], ["ticket", "change"])
        self.assertEqual(reminder.input_schema["properties"]["change"]["enum"], ["set", "clear"])
        self.assertTrue(reminder.annotations.idempotent_hint)
        for operation in ("park", "unpark"):
            transition = tools[f"taskboard_{operation}"]
            self.assertEqual(transition.input_schema["required"], ["ticket", "note"])
            self.assertFalse(transition.annotations.idempotent_hint)
        self.assertTrue(tools["taskboard_context"].annotations.read_only_hint)
        self.assertTrue(tools["taskboard_activity"].annotations.read_only_hint)
        self.assertTrue(tools["taskboard_cue_pauses"].annotations.read_only_hint)
        cue_pause = tools["taskboard_set_cue_pause"]
        self.assertEqual(cue_pause.input_schema["required"], ["ticket", "kind", "change"])
        self.assertFalse(cue_pause.annotations.read_only_hint)
        self.assertFalse(cue_pause.annotations.idempotent_hint)
        self.assertTrue(tools["taskboard_fyi_revisions"].annotations.read_only_hint)
        self.assertEqual(tools["taskboard_fyi_revisions"].input_schema["required"], ["ticket", "request_id"])
        for name in ("taskboard_goal_outcome", "taskboard_goal_reviews"):
            schema = tools[name].input_schema
            self.assertFalse(schema.get("required"))
            self.assertTrue({"goal_id", "ticket"} <= schema["properties"].keys())
            self.assertTrue(tools[name].annotations.read_only_hint)
        goal_work = tools["taskboard_change_goal_work"]
        self.assertEqual(goal_work.input_schema["required"], ["ticket", "change"])
        self.assertTrue({"goal_id", "goal_ticket"} <= goal_work.input_schema["properties"].keys())
        self.assertEqual(goal_work.input_schema["properties"]["change"]["enum"], ["link", "unlink"])
        self.assertFalse(goal_work.annotations.read_only_hint)
        self.assertTrue(goal_work.annotations.idempotent_hint)
        conversion = tools["taskboard_change_ticket_goal"]
        self.assertEqual(conversion.input_schema["required"], ["ticket", "change"])
        self.assertFalse(conversion.annotations.read_only_hint)
        self.assertTrue(conversion.annotations.idempotent_hint)
        for operation, required in (("start", ["key"]), ("complete", ["key", "note"])):
            goal_run = tools[f"taskboard_{operation}_goal_run"]
            self.assertEqual(goal_run.input_schema["required"], required)
            self.assertTrue({"goal_id", "ticket"} <= goal_run.input_schema["properties"].keys())
            self.assertFalse(goal_run.annotations.read_only_hint)
            self.assertTrue(goal_run.annotations.idempotent_hint)
        goal_schedule = tools["taskboard_save_goal_schedule"]
        self.assertEqual(goal_schedule.input_schema["required"], ["action", "state", "cadence", "time_zone"])
        self.assertTrue({"goal_id", "ticket"} <= goal_schedule.input_schema["properties"].keys())
        self.assertFalse(goal_schedule.annotations.read_only_hint)
        self.assertFalse(goal_schedule.annotations.idempotent_hint)
        work_setup = tools["taskboard_save_goal_work_setup"]
        self.assertEqual(work_setup.input_schema["required"], ["review"])
        self.assertFalse(work_setup.annotations.read_only_hint)
        self.assertTrue(work_setup.annotations.idempotent_hint)
        self.assertTrue(tools["taskboard_projects"].annotations.read_only_hint)
        self.assertTrue(tools["taskboard_field_guidance"].annotations.read_only_hint)
        for name in ("taskboard_project_watcher_config", "taskboard_project_extension_health", "taskboard_dependency_edges",
                     "taskboard_project_resources"):
            project_read = tools[name]
            self.assertTrue(project_read.annotations.read_only_hint)
            self.assertEqual(project_read.input_schema["required"], ["project"])
        resource_history = tools["taskboard_resource_history"]
        self.assertTrue(resource_history.annotations.read_only_hint)
        self.assertEqual(resource_history.input_schema["required"], ["project", "key"])
        for name in ("taskboard_dri_postboard", "taskboard_dri_postboard_history"):
            self.assertTrue(tools[name].annotations.read_only_hint)
            self.assertEqual(tools[name].input_schema["required"], ["project", "dri"])
        postboard_save = tools["taskboard_save_dri_postboard"]
        self.assertFalse(postboard_save.annotations.read_only_hint)
        self.assertEqual(postboard_save.input_schema["required"], ["project", "content", "source_ticket_ids"])
        stats_coverage = tools["taskboard_stats_runtime_coverage"]
        self.assertTrue(stats_coverage.annotations.read_only_hint)
        self.assertEqual(stats_coverage.input_schema["required"], ["project", "start", "end"])
        reports = tools["taskboard_reports_summary"]
        self.assertTrue(reports.annotations.read_only_hint)
        self.assertEqual(set(reports.input_schema["properties"]),
                         {"project", "scope", "view", "before", "limit", "hide_requests", "include_self"})
        search = tools["taskboard_search_tickets"]
        self.assertEqual(search.input_schema["required"], ["project", "query"])
        self.assertTrue(search.annotations.read_only_hint)
        history = tools["taskboard_ready_wake_history"]
        self.assertEqual(history.input_schema["required"], ["project", "ticket"])
        self.assertTrue(history.annotations.read_only_hint)
        reminders = tools["taskboard_due_ticket_reminders"]
        self.assertEqual(set(reminders.input_schema["properties"]), {"project", "scope", "limit", "before"})
        self.assertTrue(reminders.annotations.read_only_hint)
        readiness = tools["taskboard_readiness"]
        self.assertEqual(set(readiness.input_schema["properties"]), {"project", "scope", "limit", "before"})
        self.assertTrue(readiness.annotations.read_only_hint)
        self.assertTrue(tools["taskboard_raft_channel"].annotations.read_only_hint)
        self.assertEqual(tools["taskboard_raft_channel"].input_schema["required"], ["project"])
        set_channel = tools["taskboard_set_raft_channel"]
        self.assertEqual(set_channel.input_schema["required"], ["project", "change"])
        self.assertEqual(set_channel.input_schema["properties"]["change"]["enum"], ["set", "clear"])
        self.assertTrue(set_channel.annotations.idempotent_hint)
        self.assertFalse(tools["taskboard_done"].annotations.idempotent_hint)
        self.assertFalse(tools["taskboard_checkpoint"].annotations.idempotent_hint)
        self.assertEqual(tools["taskboard_checkpoint"].input_schema["required"], ["ticket", "note"])
        self.assertFalse(tools["taskboard_create_ticket"].annotations.idempotent_hint)
        create_recurrence = tools["taskboard_create_recurring_schedule"]
        self.assertEqual(create_recurrence.input_schema["required"], ["key", "title", "step", "cadence_hours", "next_at"])
        self.assertTrue(create_recurrence.annotations.idempotent_hint)
        enable_recurrence = tools["taskboard_enable_ticket_recurrence"]
        self.assertEqual(enable_recurrence.input_schema["required"], ["ticket", "cadence_hours", "next_at"])
        self.assertFalse(enable_recurrence.annotations.idempotent_hint)
        resume_recurrence = tools["taskboard_resume_ticket_recurrence"]
        self.assertEqual(resume_recurrence.input_schema["required"], ["ticket", "next_at"])
        self.assertIn("cadence_hours", resume_recurrence.input_schema["properties"])
        self.assertFalse(resume_recurrence.annotations.idempotent_hint)
        disable_recurrence = tools["taskboard_disable_ticket_recurrence"]
        self.assertEqual(disable_recurrence.input_schema["required"], ["ticket"])
        self.assertTrue(disable_recurrence.annotations.idempotent_hint)
        recurring_list = tools["taskboard_recurring_schedules"]
        self.assertEqual(set(recurring_list.input_schema["properties"]), {"project", "scope", "limit", "before"})
        self.assertTrue(recurring_list.annotations.read_only_hint)
        maintenance = tools["taskboard_update_maintenance_schedule"]
        self.assertEqual(maintenance.input_schema["required"], ["project"])
        self.assertFalse(maintenance.annotations.idempotent_hint)
        set_state = tools["taskboard_set_recurring_schedule_state"]
        self.assertEqual(set_state.input_schema["required"], ["change"])
        self.assertIn("ticket", set_state.input_schema["properties"])
        self.assertIn("schedule", set_state.input_schema["properties"])
        completion = tools["taskboard_complete_recurring_review"]
        self.assertEqual(completion.input_schema["required"], ["note"])
        self.assertIn("ticket", completion.input_schema["properties"])
        self.assertIn("schedule", completion.input_schema["properties"])
        self.assertIn("review_ready_event_id", completion.input_schema["properties"])
        self.assertFalse(completion.annotations.idempotent_hint)

    async def test_set_raft_channel_routes_set_and_clear_to_the_existing_signed_action(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        channel = "00000000-0000-0000-0000-000000000041"
        for options, expected in (
            ({"change": "set", "channel_id": channel}, channel),
            ({"change": "clear"}, ""),
        ):
            with self.subTest(options=options), patch.object(board, "invoke", return_value={"receipt": "Saved."}) as invoke:
                await server.call_tool("taskboard_set_raft_channel", {"project": "COURSE", **options})
                invoke.assert_called_once_with("raft-channel-set", {"project": "COURSE", "channel_id": expected}, write=True)

    async def test_response_and_close_evidence(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        with patch.object(board, "invoke", return_value={"receipt": "Saved."}) as invoke:
            for ref, disposition, note in (
                ("ask:4", "handoff", "Sam owns the report."),
                ("decision:32", "decline", "The requested format is unavailable."),
                ("feedback:42", "action", "Updated the report."),
            ):
                fields = {"note": note, "response_ref": ref, "disposition": disposition}
                await server.call_tool("taskboard_log", {"ticket": "T-8", **fields})
                invoke.assert_called_with("record-activity", {"id": "T-8", **fields}, write=True)
            close = {"reason": "Duplicate.", "related": "T-7", "verified_by": "Compared both reports.",
                     "remaining": "Sam owns T-7.", "force": True, "force_reason": "Confirmed with Sam."}
            await server.call_tool("taskboard_close", {"ticket": "T-8", **close})
            invoke.assert_called_with("close-task", {"id": "T-8", **close}, write=True)

        with patch.object(board, "invoke") as invoke:
            for partial in ({"response_ref": "ask:4"}, {"disposition": "handoff"}):
                with self.subTest(partial=partial), self.assertRaisesRegex(ToolError, "together"):
                    await server.call_tool("taskboard_log", {"ticket": "T-8", "note": "Sam owns it.", **partial})
            invoke.assert_not_called()

    async def test_set_raft_channel_rejects_ambiguous_changes_before_invoking(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        with patch.object(board, "invoke") as invoke:
            for options, error in (
                ({"change": "set"}, "Provide a nonempty channel ID"),
                ({"change": "set", "channel_id": ""}, "Provide a nonempty channel ID"),
                ({"change": "set", "channel_id": " \t"}, "Provide a nonempty channel ID"),
                ({"change": "clear", "channel_id": ""}, "Clear the Raft channel without a channel ID"),
                ({"change": "clear", "project": " "}, "Provide a project prefix"),
            ):
                with self.subTest(options=options), self.assertRaisesRegex(ToolError, error):
                    await server.call_tool("taskboard_set_raft_channel", {"project": "COURSE", **options})
            invoke.assert_not_called()

    async def test_ticket_search_passes_the_signed_page_through(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        query = {"project": "LAB", "query": "release"}
        first = {"items": [{"id": 9, "key": "LAB-4", "title": "Release checklist", "state": "ready"}],
                 "next_cursor": "opaque-page-cursor"}
        with patch.object(board, "invoke", return_value=first) as invoke:
            response = await server.call_tool("taskboard_search_tickets", query)
            invoke.assert_called_once_with("search-tasks", {"project": "LAB", "q": "release", "limit": 20})
            self.assertEqual(response.structured_content, first)
        with patch.object(board, "invoke", return_value={"items": [], "next_cursor": None}) as invoke:
            await server.call_tool("taskboard_search_tickets", {**query, "limit": 1, "before": first["next_cursor"]})
            invoke.assert_called_once_with("search-tasks", {
                "project": "LAB", "q": "release", "limit": 1, "before": "opaque-page-cursor",
            })

    async def test_ticket_search_rejects_blank_projects_before_invoking(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        with patch.object(board, "invoke") as invoke:
            for project in ("", " \t\n"):
                with self.subTest(project=project), self.assertRaisesRegex(ToolError, "Provide a project prefix"):
                    await server.call_tool("taskboard_search_tickets", {"project": project, "query": "release"})
            invoke.assert_not_called()

    async def test_goal_work_setup_sends_native_objects_and_explicit_nulls(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        tool = "taskboard_save_goal_work_setup"
        review = {"local_time": "09:30", "time_zone": "UTC"}
        setup = {"review": review, "advance_owner": None, "advance_mode": None, "advance_schedule": None}
        response = {"goal": {"goal_id": "G-1", "work_setup": setup}, "changed": True}
        with patch.object(board, "invoke", return_value=response) as invoke:
            receipt = await server.call_tool(tool, {"ticket": "T-1", "review": review, "advance_owner": None})
            self.assertEqual(receipt.structured_content, response)
            invoke.assert_called_once_with("save-goal-work-setup", {"ticket": "T-1", **setup}, write=True)
        interval = {**setup, "advance_owner": "agent", "advance_mode": "interval",
                    "advance_schedule": {"cadence_hours": 4, "anchor_at": "2030-04-01T18:00:00Z"}}
        with patch.object(board, "invoke", return_value=response) as invoke:
            await server.call_tool(tool, {"goal_id": "G-1", **interval})
            invoke.assert_called_once_with("save-goal-work-setup", {"goal_id": "G-1", **interval}, write=True)
        with patch.object(board, "invoke", return_value=response) as invoke:
            await server.call_tool(tool, {"goal_id": "G-1", "review": review, "advance_mode": "with_review"})
            invoke.assert_called_once_with("save-goal-work-setup", {
                "goal_id": "G-1", **setup, "advance_owner": "agent", "advance_mode": "with_review",
            }, write=True)
        with patch.object(board, "invoke") as invoke:
            with self.assertRaisesRegex(ToolError, "Provide either the project ticket or the historical identifier"):
                await server.call_tool(tool, {"ticket": "T-1", "goal_id": "G-1", **setup})
            invoke.assert_not_called()
        idle = {**setup, "advance_owner": "agent", "advance_mode": "idle"}
        for fields, expected in (
            ({}, idle),
            ({"stopping_criterion": "Verify two examples."}, {**idle, "stopping_criterion": "Verify two examples."}),
            ({"clear_stopping_criterion": True}, {**idle, "stopping_criterion": None}),
        ):
            with self.subTest(fields=fields), patch.object(board, "invoke", return_value=response) as invoke:
                await server.call_tool(tool, {"ticket": "T-1", **idle, **fields})
                invoke.assert_called_once_with("save-goal-work-setup", {"ticket": "T-1", **expected}, write=True)
        with patch.object(board, "invoke") as invoke:
            with self.assertRaisesRegex(ToolError, "Choose a stopping criterion or clear it"):
                await server.call_tool(tool, {
                    "ticket": "T-1", **idle, "stopping_criterion": "Check two examples.", "clear_stopping_criterion": True,
                })
            invoke.assert_not_called()

    async def test_standing_goal_initial_schedule_and_exploration_are_distinct(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        tool = "taskboard_save_standing_goal"
        for request, expected in (
            ({"summary": "Check the sample."}, {"initial_advance": "with_review"}),
            ({"summary": "Review the sample.", "review_only": True}, {"initial_advance": "review_only"}),
            ({"summary": "Check the sample.", "keep_exploring": True}, {"keep_exploring": True}),
            ({"summary": "Check the sample.", "keep_exploring": False}, {"keep_exploring": False}),
            ({"summary": ""}, {}),
        ):
            with self.subTest(request=request), patch.object(board, "invoke", return_value={}) as invoke:
                await server.call_tool(tool, request)
                invoke.assert_called_once_with("save-goal", {
                    "kind": "standing", "summary": request["summary"], **expected,
                }, write=True)
        with (
            patch.object(board, "invoke") as invoke,
            self.assertRaisesRegex(ToolError, "cannot be combined with idle exploration"),
        ):
            await server.call_tool(tool, {
                "summary": "Review the sample.", "review_only": True, "keep_exploring": True,
            })
        invoke.assert_not_called()

    async def test_reference_icon_forwards_saved_override_and_clear(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        fields = {"label": "Self-hosted Raft", "url": "https://raft.example.test/team"}
        for options in ({}, {"icon": "raft"}, {"icon": "taskboard"}, {"icon": "auto"}):
            with patch.object(board, "invoke", return_value={"receipt": "Saved."}) as invoke:
                await server.call_tool("taskboard_link_reference", {"ticket": "T-1", **fields, **options})
                invoke.assert_called_once_with("link-reference", {"id": "T-1", **fields, **options}, write=True)

    async def test_relationship_tools_keep_author_and_target_separate(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        tool = "taskboard_save_relationship"
        with patch.object(board, "invoke", return_value={"changed": True}) as invoke:
            await server.call_tool("taskboard_create_ticket", {
                "title": "Replay", "step": "Check", "origin_ticket": "LAB-3",
            })
            invoke.assert_called_once_with("create-task", {
                "title": "Replay", "step": "Check", "origin_ticket": "LAB-3",
            }, write=True)
            await server.call_tool(tool, {"ticket": "T-2", "target_id": "LAB-3", "kind": "originated_from"})
            invoke.assert_called_with("save-relationship", {
                "id": "T-2", "target_id": "LAB-3", "kind": "originated_from",
            }, write=True)
            await server.call_tool(tool, {"goal_id": "G-3", "relationship_id": 4, "kind": "part_of"})
            invoke.assert_called_with("save-relationship", {
                "goal_id": "G-3", "relationship_id": 4, "kind": "part_of",
            }, write=True)
            await server.call_tool("taskboard_remove_relationship", {"ticket": "T-2", "relationship_id": 4})
            invoke.assert_called_with("remove-relationship", {"id": "T-2", "relationship_id": 4}, write=True)
        with patch.object(board, "invoke") as invoke:
            for fields in ({}, {"ticket": "T-2", "goal_id": "G-3"}, {"ticket": "T-2", "target_id": None},
                           {"ticket": "T-2", "target_id": True}):
                with self.assertRaises(ToolError):
                    await server.call_tool(tool, {"kind": "depends_on", "target_id": "T-1", **fields})
            invoke.assert_not_called()

    async def test_remove_ticket_link_forwards_exact_key_and_signed_result(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        tool = "taskboard_remove_ticket_link"
        key = "a" * 64
        receipt = {"receipt": "Ticket link removed.", "removed": True}
        with patch.object(board, "invoke", return_value=receipt) as invoke:
            result = await server.call_tool(tool, {"ticket": "LAB-12", "removal_key": key})
            self.assertEqual(result.structured_content, receipt)
            invoke.assert_called_once_with("remove-ticket-link", {"id": "LAB-12", "removal_key": key}, write=True)
        with patch.object(board, "invoke") as invoke, self.assertRaises(ToolError):
            await server.call_tool(tool, {"ticket": "LAB-12", "removal_key": "A" * 64})
        invoke.assert_not_called()

    async def test_ready_wake_history_uses_the_signed_reader_and_opaque_cursor(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        page = {"items": [{"id": "fixture-member", "start_event_id": None}], "next_cursor": "opaque-cursor"}
        cursor = '["2026-11-29T12:00:00Z", "previous-member"]'
        with patch.object(board, "invoke", return_value=page) as invoke:
            result = await server.call_tool("taskboard_ready_wake_history", {
                "project": "T", "ticket": "T-7", "limit": 1, "before": cursor,
            })
            self.assertEqual(result.structured_content, page)
            invoke.assert_called_once_with("my-ready-wake-history", {
                "project": "T", "id": "T-7", "limit": 1, "before": cursor,
            })

    async def test_fyi_tools_use_signed_request_identity_and_observed_revision(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        page = {"items": [{"id": 12, "revision": 0, "can_edit": True}], "next_cursor": 8}
        with patch.object(board, "invoke", return_value=page) as invoke:
            result = await server.call_tool("taskboard_sent_requests", {
                "ticket": "LAB-7", "include_fyi_history": True, "limit": 2, "before": 9,
            })
            self.assertEqual(result.structured_content, page)
            invoke.assert_called_once_with("my-sent-requests", {
                "id": "LAB-7", "include_fyi_history": "true", "limit": 2, "before": 9,
            })

        receipt = {"id": 12, "task_id": 7, "revision": 1, "receipt": "FYI updated"}
        with patch.object(board, "invoke", return_value=receipt) as invoke:
            result = await server.call_tool("taskboard_edit_fyi", {
                "ticket": "LAB-7", "request_id": 12, "expected_revision": 0, "reason": "Updated report.",
                "url": "https://example.test/result", "label": "Evidence", "force_text": True,
            })
            self.assertEqual(result.structured_content, receipt)
            invoke.assert_called_once_with("edit-fyi", {
                "id": "LAB-7", "request_id": 12, "expected_revision": 0, "reason": "Updated report.",
                "url": "https://example.test/result", "label": "Evidence", "force_text": True,
            }, write=True)

        with patch.object(board, "invoke", return_value=receipt) as invoke:
            await server.call_tool("taskboard_raise_attention", {
                "ticket": "LAB-7", "intent": "fyi", "reason": "Original report.", "request_key": "fixture-fyi",
            })
            invoke.assert_called_once_with("raise-attention", {
                "id": "LAB-7", "intent": "fyi", "reason": "Original report.", "request_key": "fixture-fyi",
            }, write=True)

    async def test_requested_asks_passes_the_exact_signed_read(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        cue = "decision:12:2030-04-01"
        response = {"items": [{"cue_key": cue}], "next_step": "Check signed Inbox."}
        for filters in ({}, {"project": "LAB"}, {"scope": "all"}, {"cue_key": cue}):
            with self.subTest(filters=filters), patch.object(board, "invoke", return_value=response) as invoke:
                result = await server.call_tool("taskboard_requested_asks", filters)
                invoke.assert_called_once_with("my-requested-asks", filters)
                self.assertEqual(result.structured_content, response)
        with patch.object(board, "invoke") as invoke:
            with self.assertRaisesRegex(ToolError, "Choose one nonempty project"):
                await server.call_tool("taskboard_requested_asks", {"project": "LAB", "scope": "all"})
            invoke.assert_not_called()

    async def test_ask_tools_forward_a_confirmed_retry_and_its_original_key(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        receipt = {"id": 2, "receipt": "Ask sent"}
        for tool, input_field, action, fields in (
            ("taskboard_raise_attention", "reason", "raise-attention", {"reason": "Which format?", "recipient_name": "Sam"}),
            ("taskboard_assign_human", "question", "advance-task",
             {"transition": "assign-human", "note": "Which format?", "on_name": "Sam"}),
        ):
            draft = {"ticket": "T-7", input_field: "Which format?", "recipient": "Sam", "options": ["CSV"],
                     "request_key": "exact-ask", "priority": "high"}
            original = {"id": "T-7", "options": '["CSV"]', "request_key": "exact-ask", "priority": "high", **fields}
            with self.subTest(tool=tool), patch.object(board, "invoke", return_value=receipt) as invoke:
                result = await server.call_tool(tool, draft)
                self.assertEqual(result.structured_content, receipt)
                invoke.assert_called_once_with(action, original, write=True)
                result = await server.call_tool(tool, {**draft, "force": True, "force_reason": "Plans changed."})
                self.assertEqual(result.structured_content, receipt)
                invoke.assert_called_with(action, {**original, "force": True, "force_reason": "Plans changed."}, write=True)

    async def test_decision_delivery_reads_the_exact_signed_request(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        tool = next(tool for tool in await server.list_tools() if tool.name == "taskboard_decision_delivery")
        self.assertTrue(tool.annotations.read_only_hint)
        self.assertEqual(set(tool.input_schema["required"]), {"ticket", "request_id"})
        receipt = {"destination": "taskboard", "request_id": 12, "url": "https://example.test/decision"}
        with patch.object(board, "invoke", return_value=receipt) as invoke:
            result = await server.call_tool("taskboard_decision_delivery", {"ticket": "LAB-7", "request_id": 12})
            self.assertEqual(result.structured_content, receipt)
            invoke.assert_called_once_with("decision-delivery", {"id": "LAB-7", "request_id": 12})

    async def test_inbox_reads_preserve_native_scope_and_options(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        result = {"items": [], "next_step": "Check your signed Inbox."}
        default_options = ({}, {"project": "LAB"}, {"scope": "all"})
        for tool, action in (("taskboard_next", "my-next"), ("taskboard_goal_occurrences", "my-goal-occurrences")):
            for options in default_options:
                with self.subTest(tool=tool, options=options), patch.object(board, "invoke", return_value=result) as invoke:
                    response = await server.call_tool(tool, options)
                    self.assertEqual(response.structured_content, result)
                    expected = [call("context")] if tool == "taskboard_next" else []
                    self.assertEqual(invoke.call_args_list, [*expected, call(action, options)])
        with patch.object(board, "invoke", side_effect=[{"timed_ask_rechecks": True}, result]) as invoke:
            await server.call_tool("taskboard_next", {"scope": "all", "for_wake": True, "refresh_guidance": False})
            self.assertEqual(invoke.call_args_list, [call("context"), call("my-next", {
                "scope": "all", "for_wake": "true", "refresh_guidance": "false", "timed_ask_rechecks": "true",
            })])
        capabilities = {"timed_ask_rechecks": True, "feedback_rechecks": True}
        with patch.object(board, "invoke", side_effect=[capabilities, result]) as invoke:
            await server.call_tool("taskboard_next", {"project": "LAB"})
            self.assertEqual(invoke.call_args_list, [call("context"), call("my-next", {
                "project": "LAB", "timed_ask_rechecks": "true", "feedback_rechecks": "true",
            })])

    async def test_wait_and_resume_route_exact_signed_transitions(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        evidence = {"url": "https://example.test/evidence", "label": "Fixture evidence"}
        for transition, fields in (
            ("wait", {"blocked_by": "T-2", "blocked_by_step": 1, "blocked_by_step_label": "Verify the report.",
                      "details": "Wait for the checked report.", **evidence}),
            ("wait", {"on": "Affected operator", "recheck_at": "2099-01-01T00:00:00Z", "automation": True,
                      "force": True, "force_reason": "The external service is outside Taskboard."}),
            ("wait", {"wait_attempt_id": 23, "force_text": True}),
            ("wait", {"wait_attempt_id": 23, "blocked_by": "T-2", "force": False, **evidence}),
            ("resume", {}),
            ("resume", {"review_wait": 19, "force": True, "force_reason": "Owner approved preparation.", **evidence}),
        ):
            with self.subTest(transition=transition, fields=fields), patch.object(board, "invoke") as invoke:
                invoke.return_value = {"receipt": "Saved.", "event_id": 25}
                received = await server.call_tool(f"taskboard_{transition}", {
                    "ticket": "T-1", "note": "Inspect the report.", **fields,
                })
                self.assertEqual(received.structured_content, invoke.return_value)
                invoke.assert_called_once_with("advance-task", {
                    "id": "T-1", "transition": transition, "note": "Inspect the report.", **fields,
                }, write=True)

    async def test_wait_verification_routes_exact_signed_actions(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        evidence = {"url": "https://example.test/evidence", "label": "Fixture evidence", "force_text": True}
        proposal = {"note": "Wait for a separate report.", "blocked_by": "T-2", "blocked_by_step": 2,
                    "trigger": {"event": "The check passes", "actor": "Reviewer", "evidence": "Signed result", "work_now": "Prepare."}}
        done_proposal = {key: value for key, value in proposal.items() if key != "blocked_by_step"}
        for action, fields in (
            ("propose-wait", {"attempt_key": "00000000-0000-0000-0000-000000000001", "reviewer": "raft:agent:reviewer",
                              "wait": proposal, **evidence}),
            ("propose-wait", {"attempt_key": "00000000-0000-0000-0000-000000000002", "reviewer": "raft:agent:reviewer",
                              "wait": done_proposal, "force": True, "force_reason": "Require the final report.", **evidence}),
            ("record-wait-verdict", {"attempt_id": 91, "verdict": "pass", "note": "Check passed.", **evidence}),
            ("confirm-external-wait", {"wait_event_id": 93, "note": "The proof arrived.", **evidence}),
            ("wait-verification", {"attempt_id": 91}),
            ("wait-verification", {}),
        ):
            with self.subTest(action=action, fields=fields), patch.object(board, "invoke") as invoke:
                invoke.return_value = {"receipt": "Saved.", "attempt_id": 91}
                tool = await server.call_tool("taskboard_" + action.replace("-", "_"), {"ticket": "T-1", **fields})
                self.assertEqual(tool.structured_content, invoke.return_value)
                options = {} if action == "wait-verification" else {"write": True}
                invoke.assert_called_once_with(action, {"id": "T-1", **fields}, **options)

    async def test_watch_operations_route_exact_signed_parameters(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        for watched in (True, False):
            result = {"receipt": "Saved watch preference."}
            with patch.object(board, "invoke", return_value=result) as invoke:
                response = await server.call_tool("taskboard_set_ticket_watch", {"ticket": "T-1", "watch": watched})
                self.assertEqual(response.structured_content, result)
                invoke.assert_called_once_with("watch-task", {"id": "T-1", "watch": watched}, write=True)

        for options in ({}, {"project": "T"}, {"scope": "all", "limit": 1, "before": 128}):
            params = {"limit": 20, **options}
            page = {"items": [{"id": 127, "task_key": "T-1"}], "next_cursor": 127}
            with patch.object(board, "invoke", return_value=page) as invoke:
                response = await server.call_tool("taskboard_watched_activity", options)
                self.assertEqual(response.structured_content, page)
                invoke.assert_called_once_with("my-watches", params)

    async def test_my_activity_preserves_the_signed_page(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        page = {"items": [{"id": 127, "task_key": "T-1"}], "next_cursor": 127,
                "source_errors": [{"source_key": "fixture#1", "error": "Source unavailable."}]}
        for options in ({}, {"project": "T"}, {"scope": "all", "limit": 1, "before": 128}):
            with self.subTest(options=options), patch.object(board, "invoke", return_value=page) as invoke:
                response = await server.call_tool("taskboard_my_activity", options)
                self.assertEqual(response.structured_content, page)
                invoke.assert_called_once_with("my-activity", options)

    async def test_update_forwards_only_requested_eta_change(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        base = {"id": "T-1", "transition": "update", "note": "Check the report."}
        for fields in ({}, {"eta": "2099-01-06T10:30:00-08:00"}, {"clear_eta": True}):
            with self.subTest(fields=fields), patch.object(board, "invoke", return_value={"receipt": "Saved."}) as invoke:
                await server.call_tool("taskboard_update", {"ticket": "T-1", "note": base["note"], **fields})
                invoke.assert_called_once_with("advance-task", {**base, **fields}, write=True)

    async def test_goal_review_completion_forwards_assessment_or_explicit_override(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        tools = {tool.name: tool for tool in await server.list_tools()}
        note = "Verified the scheduled review."
        receipt = {"receipt": "Goal Review recorded.", "event_id": 12}
        assessment = {"status": "on_track", "reason": "The sample passed.", "next_action": "Check the next slot."}
        draft = {"reason": "The sample passed."}
        for tool, action, fields, payload in (
            ("taskboard_complete_goal_occurrence", "complete-goal-occurrence",
             {"ticket": "T-1", "occurrence_key": "review:T-1:2030-04-01"},
             {"id": "T-1", "occurrence_key": "review:T-1:2030-04-01"}),
            ("taskboard_complete_goal_run", "complete-goal-run", {"goal_id": "G-1", "key": "run:fixture"},
             {"goal_id": "G-1", "key": "run:fixture"}),
        ):
            schema = tools[tool].input_schema
            flag = schema["properties"]["force_without_assessment"]
            self.assertEqual(flag["type"], "boolean")
            self.assertIs(flag["default"], False)
            assessment_schema = schema["$defs"]["GoalAssessment"]
            self.assertEqual(set(assessment_schema["properties"]), set(assessment))
            self.assertFalse(assessment_schema.get("required"))
            for options, sent in (
                ({}, {}), ({"force_without_assessment": False}, {}),
                ({"assessment": assessment}, {"assessment": assessment}),
                ({"assessment": {"status": None, "next_action": " ", **draft}}, {"assessment": draft}),
                ({"assessment": {}}, {"assessment": {}}),
                ({"force_without_assessment": True}, {"force_without_assessment": True}),
                ({"assessment": draft, "force_without_assessment": True},
                 {"assessment": draft, "force_without_assessment": True}),
            ):
                with self.subTest(tool=tool, options=options), patch.object(board, "invoke", return_value=receipt) as invoke:
                    result = await server.call_tool(tool, {**fields, "note": note, **options})
                    self.assertEqual(result.structured_content, receipt)
                    invoke.assert_called_once_with(action, {**payload, "note": note, **sent}, write=True)
            with patch.object(board, "invoke") as invoke:
                with self.assertRaisesRegex(ToolError, "only for an incomplete assessment"):
                    await server.call_tool(tool, {**fields, "note": note, "assessment": assessment,
                                                  "force_without_assessment": True})
                invoke.assert_not_called()

    async def test_explore_and_advance_reject_review_fields(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        for tool, fields in (
            ("taskboard_complete_goal_occurrence", {"ticket": "T-1", "occurrence_key": "explore:T-1:2030-04-01"}),
            ("taskboard_complete_goal_run", {"goal_id": "G-1", "key": "advance:G-1:S-1:2030-04-01T09:00:00Z"}),
        ):
            for options in ({"assessment": {"reason": "The sample passed."}}, {"force_without_assessment": True}):
                with self.subTest(tool=tool, options=options), patch.object(board, "invoke") as invoke:
                    with self.assertRaisesRegex(ToolError, "only to Review completion"):
                        await server.call_tool(tool, {**fields, "note": "Verified the sample.", **options})
                    invoke.assert_not_called()

    async def test_goal_reviews_forwards_the_signed_cursor_as_an_opaque_string(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        cursor = '["G-7", "2030-04-01T09:00:00Z", "review:T-7:2030-04-01"]'
        page = {"items": [], "next_cursor": None}
        for identity in ({"goal_id": "G-7"}, {"ticket": "T-7"}):
            with self.subTest(identity=identity), patch.object(board, "invoke", return_value=page) as invoke:
                fields = {**identity, "limit": 1, "before": cursor}
                result = await server.call_tool("taskboard_goal_reviews", fields)
                self.assertEqual(result.structured_content, page)
                invoke.assert_called_once_with("goal-reviews", fields)

        for tool, action in (("taskboard_goal_outcome", "goal-outcome"),
                             ("taskboard_recurring_schedule", "recurring-show")):
            with self.subTest(tool=tool), patch.object(board, "invoke", return_value={"ticket": "T-7"}) as invoke:
                await server.call_tool(tool, {"ticket": "T-7"})
                invoke.assert_called_once_with(action, {"ticket": "T-7"})

    async def test_goal_writes_forward_one_canonical_or_historical_reference(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        receipt = {"goal_id": "G-7"}
        schedule = {"action": "review", "state": "active", "cadence": "daily", "time_zone": "UTC",
                    "local_time": "09:00"}
        for action, fields, ticket_field in (
            ("change-goal-work", {"ticket": "T-2", "change": "link"}, "goal_ticket"),
            ("transfer-goal-owner", {
                "owner": "Sam", "expected_owner": "Avery", "note": "Continue the review.", "force_text": True,
            }, "ticket"),
            ("start-goal-run", {"key": "advance:run"}, "ticket"),
            ("complete-goal-run", {"key": "advance:run", "note": "Verified."}, "ticket"),
            ("save-goal-schedule", schedule, "ticket"),
        ):
            tool = "taskboard_" + action.replace("-", "_")
            historical, canonical = {"goal_id": "G-7"}, {ticket_field: "T-7"}
            for reference in (historical, canonical):
                with self.subTest(action=action, reference=reference), patch.object(board, "invoke", return_value=receipt) as invoke:
                    result = await server.call_tool(tool, {**fields, **reference})
                    self.assertEqual(result.structured_content, receipt)
                    invoke.assert_called_once_with(action, {**fields, **reference}, write=True)
            for reference in ({}, {**historical, **canonical}):
                with self.subTest(action=action, invalid=reference), patch.object(board, "invoke") as invoke:
                    with self.assertRaisesRegex(ToolError, "Provide either the project ticket"):
                        await server.call_tool(tool, {**fields, **reference})
                    invoke.assert_not_called()

    async def test_knowledge_assignment_uses_the_existing_action_and_returns_advisory(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        entry = {"entry": "LAB-7"}
        receipt = {"receipt": "Knowledge maintenance DRI updated.", "previous_knowledge_dri": "Avery"}
        advisory = "You replaced another person’s Knowledge maintenance DRI."
        for assignment, result_fields in (
            ({}, {"knowledge_dri": None}),
            ({"dri": "Sam"}, {"knowledge_dri": "Sam", "assignment_advisory": advisory}),
        ):
            result = {**receipt, **result_fields}
            with self.subTest(assignment=assignment), patch.object(board, "invoke", return_value=result) as invoke:
                response = await server.call_tool("taskboard_knowledge_assign", {**entry, **assignment})
                self.assertEqual(response.structured_content, result)
                invoke.assert_called_once_with("knowledge-assign", {"id": entry["entry"], **assignment}, write=True)

    async def test_recurrence_writes_route_the_existing_signed_actions(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        timing = {"cadence_hours": 4, "next_at": "2099-01-05T18:30:00Z"}
        definition = {"key": "fixture", "title": "Check the sample", "step": "Read its report.", **timing}
        with patch.object(board, "invoke", return_value={"receipt": "R-1 · Recurrence created."}) as invoke:
            await server.call_tool("taskboard_create_recurring_schedule", {**definition, "project": "LAB", "force_text": True})
            invoke.assert_called_once_with("recurring-add", {**definition, "project": "LAB", "force_text": True}, write=True)
        with patch.object(board, "invoke", return_value={"receipt": "T-1 · Recurrence enabled · R-2"}) as invoke:
            await server.call_tool("taskboard_enable_ticket_recurrence", {"ticket": "T-1", **timing})
            invoke.assert_called_once_with("ticket-recurrence", {"id": "T-1", "change": "enable", **timing}, write=True)

        for cadence in ({}, {"cadence_hours": 6}):
            fields = {"next_at": timing["next_at"], **cadence}
            with self.subTest(cadence=cadence), patch.object(board, "invoke", return_value={"receipt": "T-1 · Active"}) as invoke:
                await server.call_tool("taskboard_resume_ticket_recurrence", {"ticket": "T-1", **fields})
                invoke.assert_called_once_with("ticket-recurrence", {"id": "T-1", "change": "resume", **fields}, write=True)
        with patch.object(board, "invoke", return_value={"receipt": "T-1 · Recurrence disabled"}) as invoke:
            await server.call_tool("taskboard_disable_ticket_recurrence", {"ticket": "T-1"})
            invoke.assert_called_once_with("ticket-recurrence", {"id": "T-1", "change": "disable"}, write=True)

        state = "taskboard_set_recurring_schedule_state"
        complete = "taskboard_complete_recurring_review"
        for reference, wire in (({"ticket": "T-1"}, {"ticket": "T-1"}), ({"schedule": "R-2"}, {"id": "R-2"})):
            for tool, action, parameters in (
                (state, "recurring-state", {"change": "pause"}),
                (complete, "complete-recurring-review", {"note": "The sample passed."}),
                (complete, "complete-recurring-review", {"note": "The sample passed.", "review_ready_event_id": 7}),
            ):
                with self.subTest(tool=tool, reference=reference), patch.object(board, "invoke", return_value={}) as invoke:
                    await server.call_tool(tool, {**reference, **parameters})
                    invoke.assert_called_once_with(action, {**wire, **parameters}, write=True)

    async def test_recurring_discovery_retains_signed_default_scope_and_cursor(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        result = {"items": [{"id": "R-2"}], "next_cursor": 2}
        for params in ({}, {"project": "COURSE"}, {"scope": "all", "limit": 1, "before": 3}):
            with self.subTest(params=params), patch.object(board, "invoke", return_value=result) as invoke:
                response = await server.call_tool("taskboard_recurring_schedules", params)
                self.assertEqual(response.structured_content, result)
                invoke.assert_called_once_with("my-recurring-schedules", params)

    async def test_maintenance_update_routes_the_existing_signed_action_and_preserves_roster_intent(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        params = {"project": "LAB", "owner": "fixture-owner", "cadence_hours": 12,
                  "next_at": "2099-01-05T18:30:00Z", "state": "active"}
        receipt = {"receipt": '{"project":"LAB","schedule":{"id":"R-1"}}'}
        for roster, wire in (({}, {}), ({"members": []}, {"members": "[]"}),
                             ({"members": ["fixture-member"]}, {"members": '["fixture-member"]'})):
            with self.subTest(roster=roster), patch.object(board, "invoke", return_value=receipt) as invoke:
                result = await server.call_tool("taskboard_update_maintenance_schedule", {**params, **roster})
                invoke.assert_called_once_with("maintenance-update", {**params, **wire}, write=True)
                self.assertEqual(result.structured_content, receipt)

    async def test_ticket_priority_routes_the_existing_signed_action(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        for level in ("high", "normal", "low"):
            with self.subTest(level=level), patch.object(board, "invoke", return_value={"receipt": "Saved."}) as invoke:
                await server.call_tool("taskboard_set_priority", {"ticket": "T-1", "priority": level})
                invoke.assert_called_once_with("set-priority", {"id": "T-1", "priority": level}, write=True)

    async def test_checklist_outcomes_route_the_existing_signed_action(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        for action in ("skip", "cancel"):
            with self.subTest(action=action), patch.object(board, "invoke", return_value={"receipt": "Saved."}) as invoke:
                await server.call_tool("taskboard_edit_checklist", {"ticket": "T-1", "action": action, "position": 2})
                invoke.assert_called_once_with("edit-checklist", {"id": "T-1", "action": action, "position": 2},
                                               write=True)

    async def test_transfer_uses_the_board_recipient_capability(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        stable_id = "raft:agent:recipient"
        wire = {"id": "COURSE-1", "note": "Take the sample.", "force_text": True}
        args = {"ticket": wire["id"], "note": wire["note"], "force_text": True}
        receipt = {"receipt": "COURSE-1 · Transferred"}
        for name, capability, recipient in (
            (stable_id, {}, {"owner": stable_id}),
            ("@blake", {"handoff_recipient_lookup": True}, {"owner_name": "@blake"}),
            ("@blake", {}, {"owner": stable_id}),
        ):
            replies = [receipt] if name == stable_id else [capability, receipt]
            with (
                self.subTest(name=name, capability=capability),
                patch.object(board, "invoke", side_effect=replies) as invoke,
                patch.object(board, "person", return_value=stable_id) as person,
            ):
                result = await server.call_tool("taskboard_transfer", {**args, "owner": name})
                self.assertEqual(result.structured_content, receipt)
                invoke.assert_called_with("handoff", {**wire, **recipient}, write=True)
                self.assertEqual([call.args[0] for call in invoke.call_args_list],
                                 ["handoff"] if name == stable_id else ["context", "handoff"])
                if name != stable_id and not capability:
                    person.assert_called_once_with(name, None, "COURSE-1")
                else:
                    person.assert_not_called()

    async def test_ticket_reminder_routes_the_existing_signed_transition(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        for options, fields in (
            ({"change": "set", "date": "2099-01-05"}, {"review_after": "2099-01-05"}),
            ({"change": "set", "at": "2099-01-06T10:30:00-08:00"}, {"defer_until": "2099-01-06T10:30:00-08:00"}),
            ({"change": "set", "at": "2099-01-06T10:30:00-08:00", "confirm_long_park": True},
             {"defer_until": "2099-01-06T10:30:00-08:00", "confirm_long_park": True}),
            ({"change": "clear"}, {}),
            ({"change": "clear", "force": True, "force_reason": "The owner requested this."},
             {"force": True, "force_reason": "The owner requested this."}),
        ):
            with self.subTest(options=options), patch.object(board, "invoke", return_value={"receipt": "Saved."}) as invoke:
                await server.call_tool("taskboard_set_ticket_reminder", {"ticket": "T-1", **options})
                invoke.assert_called_once_with("advance-task", {
                    "id": "T-1", "transition": "remind", "note": "Update the task reminder.", **fields,
                }, write=True)

    async def test_park_and_unpark_route_existing_signed_transitions(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        evidence = {"url": "https://example.test/report", "label": "Report"}
        overrides = {"force": True, "force_reason": "The owner confirmed.", "force_text": True}
        park_fields = {"review_on": "T-2", "review_criteria": "Check the report.", "feature_deferred": True,
                       **evidence, **overrides}
        for operation, options, fields in (
            ("park", {"date": "2099-01-05", **park_fields}, {"review_after": "2099-01-05", **park_fields}),
            ("park", {"at": "2099-01-06T10:30:00-08:00"}, {"defer_until": "2099-01-06T10:30:00-08:00"}),
            ("park", {"at": "2099-01-06T10:30:00-08:00", "confirm_long_park": True},
             {"defer_until": "2099-01-06T10:30:00-08:00", "confirm_long_park": True}),
            ("park", {"reviewed_event": 23}, {"reviewed_event": 23}),
            ("unpark", {**evidence, **overrides}, {**evidence, **overrides}),
        ):
            with self.subTest(operation=operation, options=options), patch.object(board, "invoke") as invoke:
                invoke.return_value = {"receipt": "Saved."}
                await server.call_tool(f"taskboard_{operation}", {"ticket": "T-1", "note": "Verify the report.", **options})
                invoke.assert_called_once_with("advance-task", {
                    "id": "T-1", "transition": operation, "note": "Verify the report.", **fields,
                }, write=True)

    async def test_attachment_upload_and_range_use_signed_actions(self):
        board = SharedBoard("tasks-board")
        server = build_server(board)
        with patch.object(board, "invoke", return_value={"receipt": "Fixture attachment saved."}) as invoke:
            await server.call_tool("taskboard_attachment_upload", {
                "ticket": "T-1", "upload_id": "00000000-0000-0000-0000-000000000001",
                "filename": "fixture.txt", "content_type": "text/plain", "content_base64": "Zml4dHVyZQ==",
            })
            invoke.assert_called_once_with("upload-attachment", {
                "id": "T-1", "upload_id": "00000000-0000-0000-0000-000000000001",
                "filename": "fixture.txt", "content_type": "text/plain", "content_base64": "Zml4dHVyZQ==",
            }, write=True)
        with patch.object(board, "invoke", return_value={"next_offset": None}) as invoke:
            await server.call_tool("taskboard_attachment_read", {
                "ticket": "T-1", "attachment_id": "opaque", "offset": 32,
            })
            invoke.assert_called_once_with("read-attachment-chunk", {
                "id": "T-1", "attachment_id": "opaque", "offset": 32,
            })

    async def test_record_decision_routes_choice_and_rationale(self):
        board = SharedBoard("tasks-board")
        args = {"ticket": "T-1", "note": "Use CSV", "details": "Keep it tabular. Update the export."}
        with patch.object(board, "invoke", return_value={"receipt": "T-1 · Decision"}) as invoke:
            await build_server(board).call_tool("taskboard_record_decision", args)
            invoke.assert_called_once_with("record-decision", {
                "id": "T-1", "note": args["note"], "details": args["details"],
            }, write=True)

    async def test_local_dri_tools_expose_project_actions_and_keep_the_default_queue(self):
        board = DirectBoard("https://example.test/tasks", local_dri="local-dri:11111111-1111-1111-1111-111111111111")
        tools = {tool.name for tool in await build_server(board).list_tools()}
        self.assertTrue({"taskboard_create_project", "taskboard_project_access", "taskboard_set_project_access",
                         "taskboard_agent_usage"} <= tools)
        self.assertTrue({"taskboard_context", "taskboard_projects", "taskboard_create_ticket", "taskboard_edit_ticket"} <= tools)
        with patch.object(board, "invoke", return_value={"items": [], "next_cursor": None}) as invoke:
            await build_server(board).call_tool("taskboard_queue", {})
            invoke.assert_called_once_with("my-queue", {"limit": 20, "state": "ready", "order": "priority"})


if __name__ == "__main__":
    unittest.main()
