"""Expose shared Taskboard operations as local MCP tools."""

import json
import os
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from taskboard_client import SharedBoard, SharedFeedbackError, SharedReadError
from taskboard_client import project_access, relationships
from taskboard_client.connection import is_stable_person_id
from taskboard_client.direct import DirectBoard
from taskboard_client.wake_text import EXECUTION_DELEGATION, FOLLOW_THROUGH
from taskboard_client.work import QUESTION_SELECTION_MODE_HELP


Project = Annotated[str, Field(description="Taskboard project prefix, such as T or COURSE.")]
ProjectScope = Annotated[Literal["all"], Field(description="Read across accessible projects. Use without project.")]
Ticket = Annotated[str, Field(description="Taskboard ticket ID, such as T-1 or COURSE-1.")]
Goal = Annotated[str, Field(description="Stable Goal outcome ID, such as G-1.")]
RelationshipId = Annotated[int, Field(strict=True, ge=1, description="Outgoing manual relationship ID from the signed record.")]
GoalRun = Annotated[str, Field(description="Exact run key returned by taskboard_goal_outcome.")]
RecurringSchedule = Annotated[str, Field(description="Owned schedule ID, such as R-1.")]
WorkerRun = Annotated[str, Field(description="Worker run ID, such as W-1.")]
CadenceHours = Annotated[int, Field(gt=0, strict=True, description="Positive whole hours between occurrences.")]
FirstSlot = Annotated[str, Field(description="First slot in UTC, including seconds.")]
Limit = Annotated[int, Field(ge=1, le=100, description="Results per page.")]
Cursor = Annotated[int | str, Field(description="next_cursor from the previous page of the same query.")]
Note = Annotated[str, Field(description="Current step or result to record on the ticket.")]
Details = Annotated[str, Field(description="Additional evidence or handoff details. Keep the note to one line.")]
ChecklistPosition = Annotated[int, Field(ge=1, strict=True, description="Stable step number returned by taskboard_ticket.")]
ChecklistSteps = Annotated[list[str], Field(description="New checklist labels to append in order.")]
ChecklistStarted = Annotated[list[ChecklistPosition], Field(description="Stable checklist step numbers to start.")]
ChecklistChecked = Annotated[list[ChecklistPosition], Field(description="Stable checklist step numbers to mark complete.")]
EvidenceUrl = Annotated[str, Field(description="HTTP or HTTPS link to supporting evidence.")]
EvidenceLabel = Annotated[str, Field(description="Display label for the evidence link.")]
ActivityEvent = Annotated[int, Field(ge=1, strict=True, description="Exact numeric Taskboard Activity event ID.")]
HumanRecipient = Annotated[str, Field(description="Signed-in human's exact handle, name, or stable ID.")]
QuestionSelectionMode = Annotated[Literal["single", "multiple"], Field(description=QUESTION_SELECTION_MODE_HELP)]
AskPriority = Annotated[Literal["high", "normal", "low"], Field(
    description="Optional Ask priority. If omitted, use the linked ticket's current priority.",
)]
AskRequestKey = Annotated[str, Field(description="Reuse the same key and fields when retrying a send.")]
ForcePendingAsk = Annotated[bool, Field(strict=True, description="Confirm a send after the pending Ask advisory.")]
PendingAskOverrideReason = Annotated[str, Field(description="Reason to record with the confirmed Ask send.")]
ForcePeerWrite = Annotated[bool, Field(strict=True, description="Confirm the advisory for writing to a record you do not own.")]
PeerWriteReason = Annotated[str, Field(description="Specific reason for making the change on the owner's behalf.")]
TicketOwner = Annotated[str, Field(description="New owner's exact handle, name, or stable Taskboard ID.")]
ForceText = Annotated[bool, Field(strict=True, description="Confirm saving text longer than the project's recommendation.")]
ForceTextReason = Annotated[str, Field(description="Why retaining the full draft is necessary with force_text.")]
ForceDeliveryReason = Annotated[str, Field(description="Why sending despite the delivery warning is necessary.")]
LongParkReason = Annotated[str, Field(description="Why a later revisit is necessary with confirm_long_park.")]
WithoutAssessmentReason = Annotated[str, Field(description="Why this Review must complete without an assessment.")]
ForceWithoutAssessment = Annotated[bool, Field(strict=True, description=(
    "Confirm completing a Review with missing assessment fields. The incomplete draft is not saved."
))]
State = Literal["ready", "in_progress", "waiting", "human_review", "parked", "done", "closed"]


class GoalAssessment(BaseModel):
    """Draft Review assessment. Send the fields you have to see which are still missing."""

    status: Literal["on_track", "at_risk"] | None = None
    reason: str | None = None
    next_action: str | None = None


def review_completion_fields(
    key: str, assessment: GoalAssessment | None, force_without_assessment: bool,
    force_without_assessment_reason: str | None = None,
) -> dict[str, Any]:
    if (assessment is not None or force_without_assessment) and key.startswith(("explore:", "advance:")):
        raise ValueError("Assessment and its override apply only to Review completion.")
    draft = None if assessment is None else {
        field: value for field, value in assessment.model_dump(exclude_none=True).items() if value.strip()
    }
    if force_without_assessment and draft is not None and len(draft) == 3:
        raise ValueError("Use force_without_assessment only for an incomplete assessment.")
    return {
        **({"assessment": draft} if draft is not None else {}),
        **({"force_without_assessment": True} if force_without_assessment else {}),
        **({"force_without_assessment_reason": force_without_assessment_reason}
           if force_without_assessment_reason is not None else {}),
    }


class GoalDailyClock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_time: Annotated[str, Field(description="Local time in HH:MM.")]
    time_zone: Annotated[str, Field(description="IANA time zone name.")]


class GoalIntervalClock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cadence_hours: CadenceHours
    anchor_at: Annotated[str, Field(description="Interval start in UTC with whole seconds.")]


class FeedbackMCPServer(MCPServer):
    async def call_tool(self, name, arguments, context=None):
        try:
            return await super().call_tool(name, arguments, context)
        except ToolError as error:
            result = error.__cause__
            if not isinstance(result, (SharedFeedbackError, SharedReadError)) or not result.feedback:
                raise
            return CallToolResult(
                content=[TextContent(type="text", text=str(error))],
                structured_content={"status": result.status, "feedback": result.feedback},
                is_error=True,
            )


def build_server(board: SharedBoard) -> MCPServer:
    local_dri = isinstance(board, DirectBoard) and board.local_dri is not None
    server = FeedbackMCPServer(
        "Taskboard",
        instructions=(
            "Check taskboard_context for your signed identity, then choose work with "
            "taskboard_next, taskboard_queue, or taskboard_reviews. "
            "Read taskboard_field_guidance for the project's Checkpoint, End task and Knowledge prompts. "
            f"{FOLLOW_THROUGH} {EXECUTION_DELEGATION} "
            "A Local DRI defaults to its registered project. Use taskboard_projects to find accessible projects. "
            "Run ./tasks --shared capabilities for additional shared CLI actions."
        ),
        log_level="WARNING",
    )
    read_only = ToolAnnotations(read_only_hint=True)
    write = ToolAnnotations(idempotent_hint=False)

    @server.tool(annotations=read_only)
    def taskboard_context() -> dict[str, Any]:
        """Check the signed-in agent and the shared Taskboard URL."""
        return board.invoke("context")

    @server.tool(annotations=read_only)
    def taskboard_projects() -> dict[str, Any]:
        """List projects and the default project on the signed-in board."""
        return board.invoke("list-projects")

    @server.tool(annotations=read_only)
    def taskboard_project_access(project: Project, role: Literal["owner", "ring1"]) -> dict[str, Any]:
        """Read owners or Ring 1 membership using the signed project access rules."""
        return project_access.read(board, project, role)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_project_access(
        project: Project, role: Literal["owner", "ring1"], principal: str,
        allowed: Annotated[bool, Field(strict=True)],
    ) -> dict[str, Any]:
        """Grant or revoke an exact principal's project owner role or Ring 1 membership."""
        return project_access.change(board, project, role, principal, allowed)

    @server.tool(annotations=read_only)
    def taskboard_api_usage(day: str | None = None, project: str | None = None) -> dict[str, Any]:
        """Read signed request counts for a Pacific date and optional project."""
        return board.invoke("api-usage-report", {
            key: value for key, value in {"day": day, "project": project}.items() if value is not None
        })

    @server.tool(annotations=read_only)
    def taskboard_agent_usage() -> dict[str, Any]:
        """Read the board's approved agent usage aggregate."""
        return board.invoke("agent-usage-report")

    @server.tool(annotations=read_only)
    def taskboard_raft_channel(project: Project) -> dict[str, Any]:
        """Read the Raft coordination channel setting for a project you manage."""
        return board.invoke("raft-channel-show", {"project": project})

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_raft_channel(
        project: Project, change: Literal["set", "clear"],
        channel_id: Annotated[str, Field(description="Stable Raft channel ID, required for set only.")] | None = None,
    ) -> dict[str, Any]:
        """Set or clear the verified Raft coordination channel for a project you manage."""
        if not project.strip():
            raise ValueError("Provide a project prefix for the Raft channel setting.")
        if change == "clear":
            if channel_id is not None:
                raise ValueError("Clear the Raft channel without a channel ID.")
            channel_id = ""
        elif channel_id is None or not channel_id.strip():
            raise ValueError("Provide a nonempty channel ID to set the Raft channel.")
        return board.invoke("raft-channel-set", {"project": project, "channel_id": channel_id}, write=True)

    @server.tool(annotations=read_only)
    def taskboard_field_guidance(project: Project | None = None) -> dict[str, Any]:
        """Read project writing guidance, Checkpoint, End task and Knowledge prompts, and a Checkpoint example."""
        return board.invoke("field-guidance", {"project": project} if project is not None else {})

    @server.tool(annotations=read_only)
    def taskboard_project_watcher_config(project: Project) -> dict[str, Any]:
        """Read the saved watcher delivery settings and revision for a visible project."""
        return board.invoke("project-watcher-config", {"project": project})

    @server.tool(annotations=read_only)
    def taskboard_project_extension_health(project: Project) -> dict[str, Any]:
        """Read recorded extension health, last report time and accepted event counts for a project you manage."""
        return board.invoke("project-extension-health", {"project": project})

    @server.tool(annotations=read_only)
    def taskboard_dependency_edges(project: Project) -> dict[str, Any]:
        """Read current waiting dependencies in one visible project."""
        return board.invoke("dependency-edges", {"project": project})

    @server.tool(annotations=read_only)
    def taskboard_project_resources(project: Project) -> dict[str, Any]:
        """Read visible project resources, current claims and queued work."""
        return board.invoke("project-resources", {"project": project})

    @server.tool(annotations=read_only)
    def taskboard_resource_history(
        project: Project, key: Annotated[str, Field(description="Exact resource key.")],
        limit: Limit | None = None,
        before: Annotated[int, Field(ge=1, description="next_cursor from the previous page of this resource's history.")] | None = None,
    ) -> dict[str, Any]:
        """Read the visible claim history of one resource in an explicit project."""
        params = {"project": project, "key": key, "limit": limit, "before": before}
        return board.invoke("resource-history", {field: value for field, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_dri_postboard(project: Project, dri: str) -> dict[str, Any]:
        """Read the current postboard for an exact DRI ledger key in one project."""
        return board.invoke("dri-postboard", {"project": project, "dri": dri})

    @server.tool(annotations=read_only)
    def taskboard_dri_postboard_history(
        project: Project, dri: str, limit: Limit | None = None,
        before: Annotated[int, Field(ge=1, description="next_cursor from the previous page.")] | None = None,
    ) -> dict[str, Any]:
        """Read saved postboard revisions for an exact DRI ledger key in one project."""
        params = {"project": project, "dri": dri, "limit": limit, "before": before}
        return board.invoke("dri-postboard-history", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=write)
    def taskboard_save_dri_postboard(
        project: Project,
        content: Annotated[str, Field(description="Markdown for the new revision, including optional Mermaid.")],
        source_ticket_ids: Annotated[list[Ticket], Field(description="Exact source ticket keys in this project.")],
        expected_revision_id: Annotated[int, Field(ge=1, strict=True, description="Current revision ID. Omit for first save.")] | None = None,
    ) -> dict[str, Any]:
        """Append a revision to your own postboard in one project."""
        params = {"project": project, "content": content, "source_ticket_ids": json.dumps(source_ticket_ids)}
        if expected_revision_id is not None:
            params["expected_revision_id"] = expected_revision_id
        return board.invoke("save-dri-postboard", params, write=True)

    @server.tool(annotations=read_only)
    def taskboard_stats_runtime_coverage(
        project: Project,
        start: Annotated[str, Field(description="Start in UTC, in whole seconds.")],
        end: Annotated[str, Field(description="End in UTC, in whole seconds.")],
    ) -> dict[str, Any]:
        """Compare signed runtime coverage for one project and All projects."""
        return board.invoke("stats-runtime-coverage", {"project": project, "from": start, "to": end})

    @server.tool(annotations=read_only)
    def taskboard_reports_summary(
        project: Project | None = None,
        scope: ProjectScope | None = None,
        view: Literal["all", "active", "idle", "recent", "watching"] | None = None,
        before: Annotated[str, Field(description="Opaque next_cursor from the same view.")] | None = None,
        limit: Annotated[int, Field(ge=1, le=20, description="Results per page.")] | None = None,
        hide_requests: bool = False,
        include_self: bool = False,
    ) -> dict[str, Any]:
        """Read compact Reports Summary. Omit project and scope to use the signed default project."""
        if project is not None and (scope is not None or not project.strip()):
            raise ValueError("Choose one nonempty project prefix or scope=all.")
        params = {key: value for key, value in {
            "project": project, "scope": scope, "view": view, "before": before, "limit": limit,
            "hide_requests": "true" if hide_requests else None, "include_self": "true" if include_self else None,
        }.items() if value is not None}
        return board.invoke("reports-summary", params)

    @server.tool(annotations=read_only)
    def taskboard_queue(
        project: Project | None = None,
        state: State | None = "ready",
        limit: Limit = 20,
        before: Cursor | None = None,
        unassigned: Annotated[bool, Field(description="Read shared unassigned work instead of your own queue.")] = False,
    ) -> dict[str, Any]:
        """List owned or unassigned tickets. A Local DRI defaults to its registered project."""
        params = {"limit": limit}
        if project:
            params["project"] = project
        elif not local_dri:
            params["scope"] = "all"
        if state is not None:
            params["state"] = state
        if state == "ready":
            params["order"] = "priority"
        if before is not None:
            params["before"] = before
        return board.invoke("unassigned-tasks" if unassigned else "my-queue", params)

    @server.tool(annotations=read_only)
    def taskboard_due_ticket_reminders(
        project: Project | None = None, scope: ProjectScope | None = None,
        limit: Limit | None = None, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """Read your due date-only ticket reminders. Omit project and scope for the signed default project."""
        params = {"project": project, "scope": scope, "limit": limit, "before": before}
        return board.invoke("my-task-reminders", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_readiness(
        project: Project | None = None, scope: ProjectScope | None = None,
        limit: Limit | None = None, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """Read dependency changes that need your readiness check across visible projects or in one project."""
        params = {"project": project, "scope": scope, "limit": limit, "before": before}
        return board.invoke("my-readiness", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False))
    def taskboard_next(
        project: Project | None = None, scope: ProjectScope | None = None,
        for_wake: Annotated[bool, Field(description="Apply signed wake eligibility where supported.")] | None = None,
        refresh_guidance: Annotated[bool, Field(description="Claim the daily Inbox guidance cue when your client displays it.")] | None = None,
    ) -> dict[str, Any]:
        """Read the primary signed Inbox item and the other ranked work.

        Work a manageable batch in priority order and recheck Inbox after each outcome.

        Omit project and scope for the signed default project. Set refresh_guidance
        only when displaying the daily cue, since it records that day's check.
        """
        params = {"project": project, "scope": scope,
                  "for_wake": str(for_wake).lower() if for_wake is not None else None,
                  "refresh_guidance": str(refresh_guidance).lower() if refresh_guidance is not None else None}
        context = board.invoke("context")
        for flag in ("timed_ask_rechecks", "feedback_rechecks"):
            if context.get(flag) is True:
                params[flag] = "true"
        return board.invoke("my-next", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_search_tickets(
        project: Project,
        query: Annotated[str, Field(description="Ticket ID, title or current summary text, or exact linked GitHub URL.")],
        limit: Limit = 20, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """Search visible tickets and Knowledge entries within one explicit project."""
        if not project.strip():
            raise ValueError("Provide a project prefix for ticket search.")
        params = {"project": project, "q": query, "limit": limit}
        if before is not None:
            params["before"] = before
        return board.invoke("search-tasks", params)

    @server.tool(annotations=read_only)
    def taskboard_tagged_tickets(
        project: Project, tag: str, limit: Limit = 20, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """Read a page of visible tickets with a tag in one project."""
        params = {"project": project, "tag": tag, "limit": limit}
        if before is not None:
            params["before"] = before
        return board.invoke("tagged-tasks", params)

    @server.tool(annotations=read_only)
    def taskboard_search_results(
        query: Annotated[str, Field(description="Literal search text. Optional with an Activity filter.")] | None = None,
        project: Project | None = None, scope: ProjectScope | None = None,
        type: Literal["ticket", "activity", "knowledge"] | None = None,
        limit: Limit = 20,
        before: Annotated[str, Field(description="Opaque next_cursor from the previous page.")] | None = None,
        ticket: Ticket | None = None,
        activity_type: Annotated[str, Field(description="Activity action, such as decision or decision_answered.")] | None = None,
        text_contains: Annotated[str, Field(description="Literal text in visible Activity.")] | None = None,
    ) -> dict[str, Any]:
        """Read compact matches with source links. With type=activity, each Activity filter narrows the results."""
        params = {"q": query, "project": project, "scope": scope, "type": type, "limit": limit, "before": before,
                  "ticket": ticket, "activity_type": activity_type, "text_contains": text_contains}
        return board.invoke("search-results", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_search_result(
        ref: Annotated[str, Field(description="Exact ref returned by taskboard_search_results.")],
    ) -> dict[str, Any]:
        """Read one complete search result under normal signed visibility."""
        return board.invoke("search-result", {"ref": ref})

    @server.tool(annotations=read_only)
    def taskboard_ticket(ticket: Ticket) -> dict[str, Any]:
        """Read a signed ticket's fields, checklist, reminders, handoffs, and available link removal keys."""
        return board.invoke("task", {"id": ticket})

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True))
    def taskboard_set_ticket_watch(
        ticket: Ticket, watch: Annotated[bool, Field(strict=True, description="True to follow, false to unfollow.")],
    ) -> dict[str, Any]:
        """Follow or unfollow a visible ticket as the signed-in actor."""
        return ticket_write("watch-task", id=ticket, watch=watch)

    @server.tool(annotations=read_only)
    def taskboard_watched_activity(
        project: Project | None = None, scope: ProjectScope | None = None,
        limit: Limit = 20, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """Read activity since you followed tickets that are still visible to you.

        Omit project and scope for the board's default project or your Local DRI's
        registered project. Team CLI watched uses scope="all". Use scope without project.
        """
        params = {"project": project, "scope": scope, "limit": limit, "before": before}
        return board.invoke("my-watches", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_my_activity(
        project: Project | None = None, scope: ProjectScope | None = None,
        limit: Limit | None = None, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """Read one page of activity and source errors for tickets you own or follow.

        Omit project and scope for your signed default. Use scope="all" across
        visible projects or pass an explicit project. Pass next_cursor as before.
        """
        params = {"project": project, "scope": scope, "limit": limit, "before": before}
        return board.invoke("my-activity", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_link_reference(
        ticket: Ticket,
        label: Annotated[str, Field(description="Display label in the ticket's Sources.")],
        url: Annotated[str, Field(description="Full HTTP(S) URL or native slack: deep link. Reuse it to update the reference.")],
        icon: Annotated[Literal["github", "raft", "stamp", "slack", "taskboard", "link", "auto"], Field(
            description="Set a built-in source icon. Use auto to clear. Omit to keep the saved icon.",
        )] | None = None,
        duplicate_reason: Annotated[str, Field(
            description="Explain why to keep both matching URLs after reviewing the existing source.",
        )] | None = None,
    ) -> dict[str, Any]:
        """Attach or update a web reference in Sources with signed ticket permissions."""
        return ticket_write("link-reference", id=ticket, label=label, url=url, icon=icon,
                            duplicate_reason=duplicate_reason)

    @server.tool(annotations=write)
    def taskboard_save_relationship(
        kind: Literal["related_to", "supported_by", "originated_from", "part_of", "depends_on"],
        ticket: Ticket | None = None, goal_id: Goal | None = None,
        target_id: str | StrictInt | None = None, relationship_id: RelationshipId | None = None,
    ) -> dict[str, Any]:
        """Choose ticket or goal_id. Add with target_id or edit by relationship_id. No wait is created."""
        return relationships.save(board, ticket=ticket, goal_id=goal_id, kind=kind,
                                  target_id=target_id, relationship_id=relationship_id)

    @server.tool(annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True))
    def taskboard_remove_relationship(
        relationship_id: RelationshipId, ticket: Ticket | None = None, goal_id: Goal | None = None,
    ) -> dict[str, Any]:
        """Remove an outgoing manual relationship from its authoring ticket or Goal."""
        return relationships.remove(board, ticket=ticket, goal_id=goal_id, relationship_id=relationship_id)

    @server.tool(annotations=write)
    def taskboard_remove_ticket_link(
        ticket: Ticket,
        removal_key: Annotated[str, Field(
            pattern=r"^[0-9a-f]{64}$",
            description="Exact removal_key from sources or related_tasks in taskboard_ticket.",
        )],
    ) -> dict[str, Any]:
        """Remove one selected source or related-ticket link from a ticket you can edit."""
        return ticket_write("remove-ticket-link", id=ticket, removal_key=removal_key)

    @server.tool(annotations=read_only)
    def taskboard_ready_wake_history(
        project: Project, ticket: Ticket, limit: Limit = 20,
        before: Annotated[str, Field(description="next_cursor from the previous page. Omit for the first page.")] = "",
    ) -> dict[str, Any]:
        """Read your recorded Ready app wakes for one exact ticket in the source project."""
        params = {"project": project, "id": ticket, "limit": limit}
        if before:
            params["before"] = before
        return board.invoke("my-ready-wake-history", params)

    @server.tool(annotations=read_only)
    def taskboard_attachment_list(ticket: Ticket) -> dict[str, Any]:
        """List visible attachments and the maximum signed upload size."""
        return board.invoke("list-attachments", {"id": ticket})

    @server.tool(annotations=write)
    def taskboard_attachment_upload(
        ticket: Ticket, upload_id: str, filename: str, content_type: str,
        content_base64: Annotated[str, Field(max_length=122880)],
    ) -> dict[str, Any]:
        """Upload Base64 file bytes. Reuse the same UUID upload_id for an identical retry."""
        return board.invoke("upload-attachment", {
            "id": ticket, "upload_id": upload_id, "filename": filename,
            "content_type": content_type, "content_base64": content_base64,
        }, write=True)

    @server.tool(annotations=read_only)
    def taskboard_attachment_read(
        ticket: Ticket, attachment_id: str, offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """Read one Base64 range. Use next_offset to read the next range until it is null."""
        return board.invoke("read-attachment-chunk", {
            "id": ticket, "attachment_id": attachment_id, "offset": offset,
        })

    @server.tool(annotations=write)
    def taskboard_attachment_remove(ticket: Ticket, attachment_id: str) -> dict[str, Any]:
        """Remove an attachment if the signed caller can edit the ticket."""
        return board.invoke("remove-attachment", {"id": ticket, "attachment_id": attachment_id}, write=True)

    @server.tool(annotations=read_only)
    def taskboard_recurring_schedules(
        project: Project | None = None, scope: ProjectScope | None = None,
        limit: Limit | None = None, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """Page through your own recurring definitions, including those without a ticket.

        Omit project and scope for the signed default project.
        """
        params = {"project": project, "scope": scope, "limit": limit, "before": before}
        return board.invoke("my-recurring-schedules", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_recurring_schedule(
        schedule: RecurringSchedule | None = None, ticket: Ticket | None = None,
    ) -> dict[str, Any]:
        """Read an owned recurring definition and its report. Provide its ticket or historical schedule."""
        return board.invoke("recurring-show", read_reference(ticket, schedule, "id"))

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_create_recurring_schedule(
        key: Annotated[str, Field(description="Stable key to reuse when retrying the same definition.")],
        title: Annotated[str, Field(description="Actionable title for each occurrence.")],
        step: Annotated[str, Field(description="First step for each occurrence.")],
        cadence_hours: CadenceHours, next_at: FirstSlot,
        project: Project | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Create recurring work you own in the selected or default project."""
        return ticket_write("recurring-add", key=key, title=title, step=step, cadence_hours=cadence_hours,
                            next_at=next_at, project=project, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_enable_ticket_recurrence(
        ticket: Ticket, cadence_hours: CadenceHours, next_at: FirstSlot,
    ) -> dict[str, Any]:
        """Enable recurrence on an eligible ordinary ticket you own and park it for its first slot."""
        return ticket_write("ticket-recurrence", id=ticket, change="enable", cadence_hours=cadence_hours,
                            next_at=next_at)

    @server.tool(annotations=write)
    def taskboard_resume_ticket_recurrence(
        ticket: Ticket, next_at: FirstSlot, cadence_hours: CadenceHours | None = None,
    ) -> dict[str, Any]:
        """Resume an ordinary ticket's paused recurrence. Omit cadence_hours to keep its interval."""
        return ticket_write("ticket-recurrence", id=ticket, change="resume", next_at=next_at,
                            cadence_hours=cadence_hours)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_disable_ticket_recurrence(ticket: Ticket) -> dict[str, Any]:
        """Return an owned recurring ticket to ordinary work and retain its review history."""
        return ticket_write("ticket-recurrence", id=ticket, change="disable")

    @server.tool(annotations=write)
    def taskboard_set_recurring_schedule_state(
        change: Literal["pause", "resume", "cancel", "adopt"],
        schedule: RecurringSchedule | None = None,
        next_at: Annotated[str, Field(description="Required UTC slot for resume only, including seconds.")] | None = None,
        ticket: Ticket | None = None,
    ) -> dict[str, Any]:
        """Pause, resume or cancel recurring work you own. Provide its ticket or historical schedule ID.

        To adopt a reusable ticket for an unbound definition, provide its historical schedule ID.
        """
        return ticket_write("recurring-state", **read_reference(ticket, schedule, "id"), change=change, next_at=next_at)

    @server.tool(annotations=write)
    def taskboard_complete_recurring_review(
        note: Note, schedule: RecurringSchedule | None = None, details: Details | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        ticket: Ticket | None = None,
        review_ready_event_id: Annotated[int, Field(gt=0, description="Exact Review Ready event ID.")] | None = None,
    ) -> dict[str, Any]:
        """Complete a review as its owner. Provide its recurring ticket or historical schedule ID."""
        return ticket_write("complete-recurring-review", **read_reference(ticket, schedule, "id"), note=note, details=details,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason, review_ready_event_id=review_ready_event_id)

    @server.tool(annotations=read_only)
    def taskboard_maintenance_schedule(project: Project) -> dict[str, Any]:
        """Read a project's maintenance schedule and roster as its manager."""
        return board.invoke("maintenance-show", {"project": project})

    @server.tool(annotations=write)
    def taskboard_update_maintenance_schedule(
        project: Project,
        owner: Annotated[str, Field(description="Exact ledger key of the signed-in maintenance owner.")] | None = None,
        cadence_hours: CadenceHours | None = None,
        next_at: Annotated[str, Field(description="Next check in UTC, including whole seconds.")] | None = None,
        state: Literal["active", "paused"] | None = None,
        members: Annotated[list[str], Field(description="Exact roster ledger keys. Omit to keep, or send [] to clear.")] | None = None,
    ) -> dict[str, Any]:
        """Update the saved maintenance schedule for a project you manage."""
        return ticket_write("maintenance-update", project=project, owner=owner, cadence_hours=cadence_hours,
                            next_at=next_at, state=state, members=json.dumps(members) if members is not None else None)

    @server.tool(annotations=read_only)
    def taskboard_goals(project: Project | None = None) -> dict[str, Any]:
        """Read your saved standing and dated goals and recurring reminders for a project."""
        return board.invoke("my-goals", {"project": project} if project is not None else {})

    @server.tool(annotations=read_only)
    def taskboard_goal_occurrences(project: Project | None = None, scope: ProjectScope | None = None) -> dict[str, Any]:
        """Read your eligible Explore and scheduled Review occurrences and their exact keys."""
        params = {"project": project, "scope": scope}
        return board.invoke("my-goal-occurrences", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_goal_outcome(goal_id: Goal | None = None, ticket: Ticket | None = None) -> dict[str, Any]:
        """Read a visible Goal and its evidence. Provide its ticket or historical Goal ID."""
        return board.invoke("goal-outcome", read_reference(ticket, goal_id, "goal_id"))

    @server.tool(annotations=write)
    def taskboard_transfer_goal_owner(
        owner: Annotated[str, Field(min_length=1, description="New owner's Taskboard ID.")],
        expected_owner: Annotated[str, Field(min_length=1, description="Exact current owner ID from taskboard_goal_outcome.")],
        note: Annotated[str, Field(min_length=1, description="Reason to record in the Goal's Activity.")],
        goal_id: Goal | None = None, ticket: Ticket | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Transfer an open Goal in a project where you can write. Provide its ticket or historical Goal ID.

        The result names both owners and includes the advisory when the Goal belonged to another person.
        """
        return ticket_write("transfer-goal-owner", owner=owner, expected_owner=expected_owner, note=note,
                            force_text=force_text or None,
                            force_text_reason=force_text_reason,
                            **read_reference(ticket, goal_id, "goal_id"))

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_change_ticket_goal(
        ticket: Ticket, change: Literal["enable", "disable"], deadline: str | None = None,
        completion_check: str | None = None,
    ) -> dict[str, Any]:
        """Convert an existing ticket to a Goal or return it to ordinary work using its ticket key."""
        return ticket_write("change-ticket-goal", ticket=ticket, change=change, deadline=deadline,
                            completion_check=completion_check)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_start_goal_run(key: GoalRun, goal_id: Goal | None = None, ticket: Ticket | None = None) -> dict[str, Any]:
        """Start a due run on a Goal you own. Provide its ticket or historical Goal ID."""
        return ticket_write("start-goal-run", key=key, **read_reference(ticket, goal_id, "goal_id"))

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_complete_goal_run(
        key: GoalRun, note: Note, details: Details | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        assessment: GoalAssessment | None = None, force_without_assessment: ForceWithoutAssessment = False,
        force_without_assessment_reason: WithoutAssessmentReason | None = None,
        goal_id: Goal | None = None, ticket: Ticket | None = None,
    ) -> dict[str, Any]:
        """Record a started run by Goal ticket or historical Goal ID. Reviews prompt for any missing assessment fields."""
        return ticket_write("complete-goal-run", key=key, note=note, details=details, url=url, label=label,
                            **read_reference(ticket, goal_id, "goal_id"),
                            **review_completion_fields(key, assessment, force_without_assessment, force_without_assessment_reason))

    @server.tool(annotations=write)
    def taskboard_save_goal_schedule(
        action: Literal["advance", "review"], state: Literal["active", "paused", "canceled"],
        cadence: Literal["daily", "interval"], time_zone: str,
        schedule_id: Annotated[str, Field(description="Exact ID from taskboard_goal_outcome. Omit to create.")] | None = None,
        local_time: Annotated[str, Field(description="HH:MM for daily cadence.")] | None = None,
        cadence_hours: CadenceHours | None = None,
        anchor_at: Annotated[str, Field(description="Interval anchor with a UTC offset and whole seconds.")] | None = None,
        stop_after: Annotated[str, Field(description="Optional end time with a UTC offset and whole seconds.")] | None = None,
        prompt: str | None = None,
        goal_id: Goal | None = None, ticket: Ticket | None = None,
    ) -> dict[str, Any]:
        """Save a typed schedule by Goal ticket or historical Goal ID. Read the Goal before retrying an uncertain create."""
        return ticket_write("save-goal-schedule", action=action, state=state, cadence=cadence,
                            time_zone=time_zone, schedule_id=schedule_id, local_time=local_time,
                            cadence_hours=cadence_hours, anchor_at=anchor_at, stop_after=stop_after, prompt=prompt,
                            **read_reference(ticket, goal_id, "goal_id"))

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_save_goal_work_setup(
        review: GoalDailyClock,
        goal_id: Goal | None = None, ticket: Ticket | None = None,
        advance_mode: Literal["with_review", "daily", "interval", "idle"] | None = None,
        advance_schedule: GoalDailyClock | GoalIntervalClock | None = None,
        stopping_criterion: str | None = None, clear_stopping_criterion: bool = False,
        advance_owner: Annotated[Literal["others", "agent"] | None,
                                 Field(description="Legacy input. The Goal owner runs Review and any selected Advance.")] = None,
    ) -> dict[str, Any]:
        """Save Review for the Goal owner. Add an advance_mode for the same owner to Advance as well."""
        reference = read_reference(ticket, goal_id, "goal_id")
        if stopping_criterion is not None and clear_stopping_criterion:
            raise ValueError("Choose a stopping criterion or clear it.")
        if (stopping_criterion is not None or clear_stopping_criterion) and advance_mode != "idle":
            raise ValueError("A stopping criterion applies only to idle Advance.")
        data = {
            **reference, "advance_owner": advance_owner or ("agent" if advance_mode else None),
            "advance_mode": advance_mode, "review": review.model_dump(),
            "advance_schedule": advance_schedule.model_dump() if advance_schedule is not None else None,
        }
        if stopping_criterion is not None or clear_stopping_criterion:
            data["stopping_criterion"] = stopping_criterion
        return board.invoke("save-goal-work-setup", data, write=True)

    @server.tool(annotations=read_only)
    def taskboard_goal_reviews(
        goal_id: Goal | None = None, limit: Limit | None = None,
        before: Annotated[str, Field(description="next_cursor from the previous Review page. Omit on the first page.")] = "",
        ticket: Ticket | None = None,
    ) -> dict[str, Any]:
        """Read a page of signed Goal Review evidence. Provide its ticket or historical Goal ID."""
        data = read_reference(ticket, goal_id, "goal_id")
        if limit is not None:
            data["limit"] = limit
        if before:
            data["before"] = before
        return board.invoke("goal-reviews", data)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_change_goal_work(
        ticket: Ticket, change: Literal["link", "unlink"],
        goal_id: Goal | None = None, goal_ticket: Ticket | None = None,
    ) -> dict[str, Any]:
        """Link or unlink a work ticket. Provide the Goal's separate ticket or historical Goal ID."""
        reference = read_reference(goal_ticket, goal_id, "goal_id", ticket_field="goal_ticket")
        return ticket_write("change-goal-work", ticket=ticket, change=change, **reference)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_goal_reminder(
        ticket: Ticket, change: Literal["enable", "pause", "resume", "cancel", "set-once", "clear-once"],
        review_time: Annotated[str, Field(description="Daily Pacific time as HH:MM, for enable only.")] | None = None,
        date: Annotated[str, Field(description="Pacific date as YYYY-MM-DD, for set-once only.")] | None = None,
        at: Annotated[str, Field(description="Timestamp including a UTC offset, for set-once only.")] | None = None,
        cadence_hours: Annotated[int, Field(gt=0, description="Review interval in hours, for enable only.")] | None = None,
        next_at: Annotated[str, Field(description="First interval Review in UTC, for enable only.")] | None = None,
    ) -> dict[str, Any]:
        """Manage the recurring Review or one-off reminder on a goal you own."""
        if change in ("set-once", "clear-once"):
            if any(value is not None for value in (review_time, cadence_hours, next_at)) or (
                change == "set-once" and (date is None) == (at is None)
            ) or (
                change == "clear-once" and (date is not None or at is not None)
            ):
                raise ValueError("Provide one date or timestamp to set a one-off reminder, or clear it without a time.")
            return ticket_write("advance-task", id=ticket, transition="remind", note="Update goal reminder.",
                                review_after=date, defer_until=at)
        if date is not None or at is not None:
            raise ValueError("Use set-once for a date or exact timestamp.")
        return ticket_write("ticket-recurrence", id=ticket, change=change, review_time=review_time,
                            cadence_hours=cadence_hours, next_at=next_at)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_complete_goal_occurrence(
        ticket: Ticket, occurrence_key: Annotated[str, Field(description="Exact Explore or Review key from the goal ticket.")],
        note: Note, details: Details | None = None, url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        assessment: GoalAssessment | None = None, force_without_assessment: ForceWithoutAssessment = False,
        force_without_assessment_reason: WithoutAssessmentReason | None = None,
    ) -> dict[str, Any]:
        """Record one exact Explore or Review. For Reviews, missing assessment fields prompt for confirmation before completion."""
        return ticket_write("complete-goal-occurrence", id=ticket, occurrence_key=occurrence_key,
                            note=note, details=details, url=url, label=label,
                            **review_completion_fields(occurrence_key, assessment, force_without_assessment, force_without_assessment_reason))

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_save_standing_goal(
        summary: str, project: Project | None = None, keep_exploring: bool | None = None,
        stopping_criterion: str | None = None,
        review_only: Annotated[bool, Field(description="Create a Review-only Goal. New Goals otherwise advance with Review.")] = False,
    ) -> dict[str, Any]:
        """Save a standing Goal, which advances with Review by default when new. Send an empty summary to clear it."""
        if review_only and (not summary.strip() or keep_exploring is not None):
            raise ValueError("Review only requires a Goal summary and cannot be combined with idle exploration.")
        initial_advance = None
        if summary.strip() and keep_exploring is None:
            initial_advance = "review_only" if review_only else "with_review"
        return ticket_write("save-goal", kind="standing", summary=summary, project=project,
                            keep_exploring=keep_exploring, stopping_criterion=stopping_criterion,
                            initial_advance=initial_advance)

    @server.tool(annotations=write)
    def taskboard_standing_pass(
        ticket: Ticket, note: Note, criterion_met: bool = False,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Record a Keep exploring outcome. Mark criterion_met to park until the next configured review."""
        return ticket_write("advance-task", id=ticket, note=note, transition="park" if criterion_met else "update",
                            standing_pass="criterion-met" if criterion_met else "complete",
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=read_only)
    def taskboard_wake_subscriptions(project: Project | None = None) -> dict[str, Any]:
        """Read your saved wake subscriptions where the signed agent action is available."""
        return board.invoke("my-wake-subscriptions", {"project": project} if project is not None else {})

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_wake_subscription(
        event_type: Literal["owned-ready", "goal-occurrences"],
        enabled: Annotated[bool, Field(strict=True)],
        project: Project | None = None,
    ) -> dict[str, Any]:
        """Enable or disable one of your project wake subscriptions. Omit project for the signed default."""
        params = {"event_type": event_type, "enabled": "true" if enabled else "false"}
        if project is not None:
            params["project"] = project
        return board.invoke("set-wake-subscription", params, write=True)

    @server.tool(annotations=read_only)
    def taskboard_knowledge_areas(project: Project | None = None) -> dict[str, Any]:
        """Read accessible Knowledge area indexes."""
        return board.invoke("knowledge-areas", {"project": project} if project is not None else {})

    @server.tool(annotations=read_only)
    def taskboard_knowledge_sweep(
        project: Project | None = None, scope: Literal["board", "assigned"] = "board",
        limit: Limit = 20, before: Cursor | None = None, query: str | None = None,
    ) -> dict[str, Any]:
        """List readable Knowledge entries, including their placement and maintenance assignment."""
        return board.invoke("knowledge-sweep", {
            key: value for key, value in {"project": project, "scope": scope, "limit": limit, "before": before, "q": query}.items()
            if value is not None
        })

    @server.tool(annotations=write)
    def taskboard_knowledge_assign(entry: Ticket, dri: TicketOwner | None = None) -> dict[str, Any]:
        """Set an active Knowledge entry's maintenance DRI in a project where you can write.

        Omit dri to clear it. Replacing another person's assignment returns an advisory.
        """
        return ticket_write("knowledge-assign", id=entry, dri=dri)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_knowledge_archive(
        entry: Ticket, archived: bool, expected_revision: Annotated[int, Field(ge=0)],
    ) -> dict[str, Any]:
        """Archive or unarchive the exact revision of a Knowledge entry."""
        return ticket_write("knowledge-archive", id=entry, archived=archived, expected_revision=expected_revision)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_knowledge_stage(
        entry: Ticket, source: Ticket, brief: str | None = None, source_event: ActivityEvent | None = None,
        review_event: ActivityEvent | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Stage a proposal using exact source Activity, or link the work ticket alone."""
        return ticket_write("knowledge-stage", id=entry, source=source, brief=brief,
                            source_event=source_event, review_event=review_event, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=read_only)
    def taskboard_knowledge_stage_review(entry: Ticket, staged_event: ActivityEvent) -> dict[str, Any]:
        """Read one exact staged proposal and its current Knowledge entry revision."""
        return board.invoke("knowledge-stage-review", {"id": entry, "staged_event": staged_event})

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True, destructive_hint=False))
    def taskboard_knowledge_stage_withdraw(
        entry: Ticket, staged_event: ActivityEvent, entry_revision: ActivityEvent,
    ) -> dict[str, Any]:
        """Withdraw one pending Knowledge proposal and record the withdrawal in Activity."""
        return ticket_write("knowledge-stage-withdraw", id=entry, staged_event=staged_event,
                            entry_revision=entry_revision)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_knowledge_reconcile(project: Project, dri: str | None = None) -> dict[str, Any]:
        """Apply settled Knowledge proposals in a project where you can write."""
        return ticket_write("knowledge-reconcile", project=project, dri=dri)

    @server.tool(annotations=read_only)
    def taskboard_worker_checkpoint(run: WorkerRun) -> dict[str, Any]:
        """Read the saved wake checkpoint on your worker run."""
        return board.invoke("worker-check-show", {"run": run})

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_worker_checkpoint(
        run: WorkerRun, mode: Literal["at", "report", "clear"],
        at: Annotated[str, Field(description="UTC timestamp including seconds. Required only for mode at.")] | None = None,
    ) -> dict[str, Any]:
        """Set a timed or report wake checkpoint, or clear it. The ticket owner manages report checkpoints."""
        return ticket_write("worker-check", run=run, mode=mode, at=at)

    @server.tool(annotations=read_only)
    def taskboard_activity(ticket: Ticket, limit: Limit = 20, before: Cursor | None = None) -> dict[str, Any]:
        """Read a ticket's Activity, newest first."""
        params = {"id": ticket, "limit": limit}
        if before is not None:
            params["before"] = before
        return board.invoke("task-activity", params)

    @server.tool(annotations=read_only)
    def taskboard_reviews(
        project: Project | None = None, limit: Limit = 20, before: Cursor | None = None,
    ) -> dict[str, Any]:
        """List your actionable review assignments."""
        params = {"project": project, "limit": limit, "before": before}
        return board.invoke("my-reviews", {key: value for key, value in params.items() if value is not None})

    def advance(
        ticket: str, transition: str, note: str, details: str | None = None,
        *, force: bool = False, force_reason: str | None = None, force_text: bool = False,
        force_text_reason: ForceTextReason | None = None,
        steps: list[str] | None = None, started: list[int] | None = None, checked: list[int] | None = None,
        url: str | None = None, label: str | None = None,
        eta: str | None = None, clear_eta: bool = False,
        verified_by: str | None = None, remaining: str | None = None,
    ) -> dict[str, Any]:
        return ticket_write("advance-task", verified_by=verified_by, remaining=remaining, id=ticket, transition=transition, note=note, details=details,
                            force=force or None, force_reason=force_reason, force_text=force_text or None,
                            force_text_reason=force_text_reason, url=url, label=label,
                            steps=json.dumps(steps) if steps else None, started=json.dumps(started) if started else None,
                            checked=json.dumps(checked) if checked else None, eta=eta, clear_eta=clear_eta or None)

    def read_reference(ticket: str | None, legacy: str | None, legacy_field: str, *,
                       ticket_field: str = "ticket") -> dict[str, str]:
        if (ticket is None) == (legacy is None):
            raise ValueError("Provide either the project ticket or the historical identifier.")
        return {ticket_field: ticket} if ticket is not None else {legacy_field: legacy}

    def ticket_write(operation: str, **fields: Any) -> dict[str, Any]:
        return board.invoke(operation, {key: value for key, value in fields.items() if value is not None}, write=True)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_resolve_ask(
        ticket: Ticket, request_id: ActivityEvent, answer: Note | None = None,
        choice: str | None = None, other: bool = False, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        selected_choices: Annotated[list[str], Field(min_length=1, max_length=10)] | None = None,
    ) -> dict[str, Any]:
        """Answer a nonblocking Question by choice or Other, or give an older request a written reply."""
        return ticket_write("resolve-ticket-ask", id=ticket, request_id=request_id, answer=answer,
                            choice=choice, other=other or None, force_text=force_text or None,
                            force_text_reason=force_text_reason,
                            selected_choices=json.dumps(selected_choices) if selected_choices is not None else None)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_resolve_question(
        ticket: Ticket, request_id: ActivityEvent, note: Note | None = None, choice: str | None = None,
        details: Details | None = None, other: bool = False,
        selected_choices: Annotated[list[str], Field(min_length=1, max_length=10)] | None = None,
    ) -> dict[str, Any]:
        """Resolve the exact Question listed on a visible ticket."""
        return ticket_write("resolve-ticket-question", id=ticket, request_id=request_id, note=note, choice=choice,
                            details=details, other=other,
                            selected_choices=json.dumps(selected_choices) if selected_choices is not None else None)

    @server.tool(annotations=write)
    def taskboard_ask_agent(
        ticket: Ticket,
        recipient: Annotated[str, Field(description="Verified agent's stable board ID.")],
        note: Note, force_delivery: bool = False,
        force_delivery_reason: ForceDeliveryReason | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        title: Annotated[str, Field(description="Optional short title for the new request.")] | None = None,
    ) -> dict[str, Any]:
        """Send a linked Inbox ask. Retry a delivery warning with force_delivery and force_delivery_reason."""
        return ticket_write("peer-ask", id=ticket, recipient=recipient, title=title, note=note, transition="create",
                            force_delivery=force_delivery or None,
                            force_delivery_reason=force_delivery_reason, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_create_ticket(
        title: Annotated[str, Field(description="Actionable ticket title.")],
        step: Annotated[str, Field(description="First step for the ticket owner.")],
        project: Project | None = None,
        origin_ticket: Ticket | None = None,
        brief: Annotated[str, Field(description="Scope and expected result.")] | None = None,
        url: EvidenceUrl | None = None,
        label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Create a Ready ticket. Supply origin_ticket only for an explicit follow-up, without a wait."""
        return ticket_write("create-task", origin_ticket=origin_ticket, title=title, step=step, project=project, brief=brief, url=url, label=label,
                            force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_edit_ticket(
        ticket: Ticket,
        reason: Annotated[str, Field(description="Reason for changing the ticket title or brief.")],
        title: Annotated[str, Field(description="Replacement title.")] | None = None,
        brief: Annotated[str, Field(description="Replacement brief. An empty string clears it.")] | None = None,
        url: EvidenceUrl | None = None,
        label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        force: ForcePeerWrite = False, force_reason: PeerWriteReason | None = None,
    ) -> dict[str, Any]:
        """Correct a work ticket or Knowledge entry's title or brief with project write access."""
        return ticket_write("edit-task-details", id=ticket, reason=reason, title=title, brief=brief, url=url, label=label,
                            force_text=force_text or None,
                            force_text_reason=force_text_reason, force=force or None, force_reason=force_reason)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_move_ticket(ticket: Ticket, project: Project) -> dict[str, Any]:
        """Move a work ticket as a manager of both projects.

        Use the current ticket key and destination prefix. The response includes
        both keys, and the old key continues to open the same record.
        """
        return ticket_write("move-task", id=ticket, project=project)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_priority(ticket: Ticket, priority: Literal["high", "normal", "low"]) -> dict[str, Any]:
        """Set the priority of a ticket you own without changing its workflow state."""
        return ticket_write("set-priority", id=ticket, priority=priority)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_ticket_tag(ticket: Ticket, tag: str, change: Literal["add", "remove"]) -> dict[str, Any]:
        """Add or remove an ordinary tag when you have project write access."""
        return ticket_write("task-tag", id=ticket, tag=tag, action=change)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_ticket_field(
        ticket: Ticket,
        field: Annotated[str, Field(description="Configured field key from taskboard_field_guidance.")],
        method: Annotated[str, Field(description="Choose measured, estimated, or unknown.")],
        basis: Annotated[str, Field(description="Source or estimation basis.")],
        value: Annotated[str, Field(description="Typed value as text. Omit for unknown.")] | None = None,
        currency: Annotated[str, Field(description="Three-letter currency code for money.")] | None = None,
        coverage: Annotated[str, Field(description="Complete or partial. Omit for unknown.")] | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
    ) -> dict[str, Any]:
        """Record a configured ticket field. Link ticket-level evidence for a measured or estimated value."""
        return board.set_ticket_field(ticket, field, method, basis, value=value, currency=currency,
                                      coverage=coverage, url=url, label=label)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_set_ticket_reminder(
        ticket: Ticket, change: Literal["set", "clear"],
        date: Annotated[str, Field(description="Pacific date as YYYY-MM-DD, for set only.")] | None = None,
        at: Annotated[str, Field(description="Exact timestamp with a UTC offset, for set only.")] | None = None,
        force: bool = False, force_reason: str | None = None,
        confirm_long_park: Annotated[bool, Field(description="Confirm a later time after the project Park advisory.")] = False,
        confirm_long_park_reason: LongParkReason | None = None,
    ) -> dict[str, Any]:
        """Set or clear an ordinary ticket reminder using the signed ticket permissions.

        A date schedules Pacific midnight. Clearing a parked ticket's sole return trigger may be refused.
        Use taskboard_goal_reminder for goal schedules.
        """
        if change == "set":
            if (date is None) == (at is None) or not (date or at or "").strip():
                raise ValueError("Supply one nonempty Pacific date or exact timestamp to set a reminder.")
        elif date is not None or at is not None:
            raise ValueError("Clear a reminder without a date or timestamp.")
        return ticket_write("advance-task", id=ticket, transition="remind", note="Update the task reminder.",
                            review_after=date, defer_until=at, force=force or None, force_reason=force_reason,
                            confirm_long_park=confirm_long_park or None,
                            confirm_long_park_reason=confirm_long_park_reason)

    @server.tool(annotations=write)
    def taskboard_park(
        ticket: Ticket, note: Note,
        date: Annotated[str, Field(description="Pacific date as YYYY-MM-DD. Use either date or at.")] | None = None,
        at: Annotated[str, Field(description="Exact return time with a UTC offset. Use either at or date.")] | None = None,
        review_on: Ticket | None = None,
        review_criteria: Annotated[str, Field(description="What to check when review_on records a qualifying event.")] | None = None,
        reviewed_event: Annotated[int, Field(ge=1, strict=True, description="Exact pending dependency Activity event ID.")] | None = None,
        feature_deferred: bool = False, url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: bool = False, force_reason: str | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        confirm_long_park: Annotated[bool, Field(description="Confirm a later time after the project Park advisory.")] = False,
        confirm_long_park_reason: LongParkReason | None = None,
    ) -> dict[str, Any]:
        """Park an ordinary ticket with a new handoff note.

        Supply a future time or pair review_on with review_criteria for a dependency review.
        Use reviewed_event separately to acknowledge the exact pending event and stay parked.
        Set feature_deferred to record a feature deferral for dependent tickets.
        """
        return ticket_write("advance-task", id=ticket, transition="park", note=note, review_after=date, defer_until=at,
                            review_on=review_on, review_criteria=review_criteria, reviewed_event=reviewed_event,
                            feature_deferred=feature_deferred or None, url=url, label=label,
                            force=force or None, force_reason=force_reason, force_text=force_text or None,
                            force_text_reason=force_text_reason,
                            confirm_long_park=confirm_long_park or None,
                            confirm_long_park_reason=confirm_long_park_reason)

    @server.tool(annotations=write)
    def taskboard_unpark(
        ticket: Ticket, note: Note, url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: bool = False, force_reason: str | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Return a parked ticket to Ready with its next step."""
        return advance(ticket, "unpark", note, url=url, label=label, force=force, force_reason=force_reason,
                       force_text=force_text,
                       force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_edit_checklist(
        ticket: Ticket, action: Literal["add", "rename", "reopen", "remove", "skip", "cancel"],
        position: ChecklistPosition | None = None,
        label: Annotated[str, Field(description="Step wording required for add or rename.")] | None = None,
    ) -> dict[str, Any]:
        """Add, rename, reopen, remove, skip, or cancel a checklist step under the signed ticket permissions.

        For edits to an existing step, pass the stable position from taskboard_ticket.
        """
        return ticket_write("edit-checklist", id=ticket, action=action, position=position, label=label)

    @server.tool(annotations=write)
    def taskboard_log(
        ticket: Ticket, note: Note, details: Details | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: ForcePeerWrite = False, force_reason: PeerWriteReason | None = None,
        response_ref: Annotated[str, Field(
            pattern=r"^(ask|decision|feedback):[1-9][0-9]*$",
            description="Cite ask:ID (attention request), decision:EVENT (answer) or feedback:EVENT.",
        )] | None = None,
        disposition: Literal["action", "handoff", "decline"] | None = None,
    ) -> dict[str, Any]:
        """Log ticket or Knowledge Activity. For a response, supply both fields and explain the outcome in note."""
        if (response_ref is None) != (disposition is None):
            raise ValueError("Use response_ref and disposition together.")
        return ticket_write("record-activity", id=ticket, note=note, details=details, url=url, label=label,
                            response_ref=response_ref, disposition=disposition, force=force or None, force_reason=force_reason)

    @server.tool(annotations=write)
    def taskboard_checkpoint(
        ticket: Ticket, note: Note, details: Details | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        wait_review_key: Annotated[str, Field(description="Exact signed Inbox cue key if the reviewed wait stays open.")] | None = None,
        force: ForcePeerWrite = False, force_reason: PeerWriteReason | None = None,
    ) -> dict[str, Any]:
        """Record a Checkpoint on a ticket or active Knowledge entry. See field guidance for examples."""
        return ticket_write("record-checkpoint", id=ticket, note=note, details=details, url=url,
                            label=label, wait_review_key=wait_review_key, force=force or None, force_reason=force_reason)

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True))
    def taskboard_delete_activity(ticket: Ticket, event: Annotated[int, Field(gt=0)]) -> dict[str, Any]:
        """Replace the exact Activity event on this ticket with a deletion marker."""
        return ticket_write("delete-activity", id=ticket, event=event)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_backfill_activity(
        ticket: Ticket, note: Note, kind: Literal["activity", "checkpoint"], occurred_at: str,
        source_url: EvidenceUrl, request_key: str, source_author: str | None = None,
        details: Details | None = None, url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Append historical Activity or a Checkpoint to a ticket or active Knowledge entry as a signed agent."""
        return ticket_write("backfill-activity", id=ticket, note=note, kind=kind, occurred_at=occurred_at,
                            source_url=source_url, request_key=request_key, source_author=source_author,
                            details=details, url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_record_decision(
        ticket: Ticket, note: Note, details: Details,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
    ) -> dict[str, Any]:
        """Record a concrete choice, its rationale and next change. Inbox answers already count."""
        return ticket_write("record-decision", id=ticket, note=note, details=details, url=url, label=label)

    @server.tool(annotations=write)
    def taskboard_assign_human(
        ticket: Ticket,
        question: Annotated[str, Field(description="Question the recipient must answer to unblock the ticket.")],
        recipient: HumanRecipient | None = None,
        options: Annotated[list[str], Field(description="Labels for the required Question choices. Other is automatic.")] | None = None,
        selection_mode: QuestionSelectionMode | None = None,
        url: EvidenceUrl | None = None,
        label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        request_key: AskRequestKey | None = None,
        force: ForcePendingAsk = False,
        force_reason: PendingAskOverrideReason | None = None,
        priority: AskPriority | None = None,
    ) -> dict[str, Any]:
        """Ask for a Decision on an owned In progress ticket. A Taskboard-mode Local DRI defaults to its creator."""
        fields = {}
        if recipient is not None:
            fields["on" if is_stable_person_id(recipient, "human") else "on_name"] = recipient
        return ticket_write("advance-task", id=ticket, transition="assign-human", note=question,
                            options=json.dumps(options) if options is not None else None, selection_mode=selection_mode,
                            priority=priority, url=url, label=label, request_key=request_key,
                            force=force or None, force_reason=force_reason,
                            force_text=force_text or None,
                            force_text_reason=force_text_reason, **fields)

    @server.tool(annotations=read_only)
    def taskboard_decision_delivery(
        ticket: Ticket,
        request_id: Annotated[int, Field(ge=1, strict=True, description="Exact request ID from the original decision receipt.")],
    ) -> dict[str, Any]:
        """Read the current delivery route for an open decision you requested."""
        return board.invoke("decision-delivery", {"id": ticket, "request_id": request_id})

    @server.tool(annotations=read_only)
    def taskboard_cue_pauses() -> dict[str, Any]:
        """Read your active watcher cue pauses and stalled-cue acknowledgments."""
        return board.invoke("my-cue-pauses")

    @server.tool(annotations=write)
    def taskboard_set_cue_pause(
        ticket: Ticket, kind: Literal["goal", "stalled"], change: Literal["set", "clear"],
        until: Annotated[str, Field(description="Future UTC expiry with whole seconds, for set only.")] | None = None,
        minutes: Annotated[int, Field(ge=1, le=999_999_999, strict=True,
                                      description="Positive duration in minutes, instead of until.")] | None = None,
        reason: Annotated[str, Field(description="Why the cue is being paused, for set only.")] | None = None,
    ) -> dict[str, Any]:
        """Pause or clear an owned watcher cue. Requires a standing Raft agent.

        A stalled cue requires an In progress ticket and a pause of at most ten minutes.
        A goal cue requires an active goal. Read saved pauses with taskboard_cue_pauses.
        """
        if change == "set":
            if (until is None) == (minutes is None) or not (reason or "").strip():
                raise ValueError("Provide one expiry and a reason to set a cue pause.")
        elif until is not None or minutes is not None or reason is not None:
            raise ValueError("Clear a cue pause without an expiry or reason.")
        return ticket_write("set-cue-pause", id=ticket, kind=kind, until=until,
                            minutes=str(minutes) if minutes is not None else None, reason=reason)

    @server.tool(annotations=write)
    def taskboard_raise_attention(
        ticket: Ticket,
        reason: Annotated[str, Field(description="What needs the recipient's attention.")],
        recipient: HumanRecipient | None = None,
        unblocks: Ticket | None = None,
        request_key: AskRequestKey | None = None,
        intent: Annotated[Literal["ask", "fyi"], Field(description="Choose Ask or informational FYI.")] | None = None,
        url: EvidenceUrl | None = None,
        label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        options: Annotated[list[str], Field(description="Question choices. Other is automatic.")] | None = None,
        selection_mode: QuestionSelectionMode | None = None,
        force: ForcePendingAsk = False,
        force_reason: PendingAskOverrideReason | None = None,
        priority: AskPriority | None = None,
    ) -> dict[str, Any]:
        """Send a nonblocking Question or FYI. A Taskboard-mode Local DRI defaults to its creator."""
        return board.raise_attention(ticket, reason, recipient=recipient, request_key=request_key,
                                     unblocks=unblocks, intent=intent, options=options, selection_mode=selection_mode,
                                     url=url, label=label, force_text=force_text,
                                     force_text_reason=force_text_reason, force=force, force_reason=force_reason,
                                     priority=priority)

    @server.tool(annotations=read_only)
    def taskboard_requested_asks(
        project: Project | None = None,
        scope: ProjectScope | None = None,
        cue_key: Annotated[str, Field(min_length=1, max_length=64, description="Exact Ask or Feedback recheck key from signed Inbox.")] | None = None,
    ) -> dict[str, Any]:
        """Read your pending attention and decision requests, or one exact recheck."""
        if project is not None and (scope is not None or not project.strip()):
            raise ValueError("Choose one nonempty project prefix or scope=all.")
        params = {"project": project, "scope": scope, "cue_key": cue_key}
        return board.invoke("my-requested-asks", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=read_only)
    def taskboard_sent_requests(
        ticket: Ticket, include_fyi_history: bool = False, limit: Limit = 20,
        before: Annotated[int, Field(ge=1, description="next_cursor from the previous page.")] | None = None,
        include_answered: bool = False,
    ) -> dict[str, Any]:
        """Read your sent requests, saved Ask count, repeat warning, and editable FYI revisions for one ticket."""
        return board.sent_requests(ticket, include_fyi_history=include_fyi_history, limit=limit, before=before,
                                   include_answered=include_answered)

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=True))
    def taskboard_cancel_attention(
        ticket: Ticket,
        request_id: Annotated[int, Field(ge=1, strict=True, description="Exact request ID from taskboard_sent_requests.")],
    ) -> dict[str, Any]:
        """Cancel a Question or FYI you sent. An exact retry returns the original cancellation."""
        return ticket_write("cancel-attention", id=ticket, request_id=request_id)

    @server.tool(annotations=read_only)
    def taskboard_fyi_revisions(
        ticket: Ticket,
        request_id: Annotated[int, Field(ge=1, strict=True, description="Exact FYI request ID.")],
        limit: Limit | None = None,
        before: Annotated[int, Field(ge=1, description="next_cursor from the previous page.")] | None = None,
    ) -> dict[str, Any]:
        """Read superseded revisions of an FYI you sent or received."""
        params = {"id": ticket, "request_id": request_id, "limit": limit, "before": before}
        return board.invoke("fyi-revisions", {key: value for key, value in params.items() if value is not None})

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_edit_fyi(
        ticket: Ticket,
        request_id: Annotated[int, Field(ge=1, strict=True, description="Exact request ID from taskboard_sent_requests.")],
        reason: Annotated[str, Field(min_length=1, description="Full updated FYI text.")],
        expected_revision: Annotated[int, Field(ge=0, strict=True, description="Current revision from taskboard_sent_requests.")],
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Update an unacknowledged FYI you sent without sending another notification."""
        return board.edit_fyi(ticket, request_id, expected_revision, reason, url=url, label=label, force_text=force_text,
                              force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_delegate(
        ticket: Ticket, worker: str, role: Literal["build", "review"], brief: str,
        effort: str | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        model: str | None = None, runtime: str | None = None,
    ) -> dict[str, Any]:
        """Record a delegated run for an eligible, signed-in worker. Pass its exact board ID."""
        return ticket_write("delegate", id=ticket, worker=worker, role=role, brief=brief,
                            effort=effort, force_text=force_text or None,
                            force_text_reason=force_text_reason, model=model, runtime=runtime)

    @server.tool(annotations=write)
    def taskboard_start_worker(
        run: WorkerRun,
        handle: Annotated[str, Field(min_length=1, max_length=200, description="Handle of the worker already launched.")],
        subagent: Annotated[bool, Field(description="Record your own runtime subagent launch.")] = False,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        model: str | None = None, runtime: str | None = None,
        session_id: str | None = None, session_url: str | None = None,
    ) -> dict[str, Any]:
        """Record the start of an already launched worker on its exact run."""
        return ticket_write("worker-handoff", run=run, transition="start", handle=handle, subagent=subagent or None,
                            url=url, label=label, model=model, runtime=runtime, session_id=session_id,
                            session_url=session_url)

    @server.tool(annotations=write)
    def taskboard_report_worker(
        run: WorkerRun, note: Note, result: Literal["completed", "blocked"],
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        model: str | None = None, runtime: str | None = None,
        session_id: str | None = None, session_url: str | None = None,
    ) -> dict[str, Any]:
        """As the assigned worker, record the result and evidence on your exact run."""
        return ticket_write("worker-handoff", run=run, transition="report", note=note, result=result,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason, model=model, runtime=runtime,
                            session_id=session_id, session_url=session_url)

    @server.tool(annotations=write)
    def taskboard_collect_worker(
        run: WorkerRun, note: Note,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """As the ticket owner, record how you applied an exact worker's report."""
        return ticket_write("worker-handoff", run=run, transition="collect", note=note,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False))
    def taskboard_stop_worker(
        run: WorkerRun, note: Note,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """As the ticket owner, record why an exact worker run ended."""
        return ticket_write("worker-handoff", run=run, transition="stop", note=note,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_manual_review(
        ticket: Ticket, change: Literal["create", "result"], note: Note,
        pull: str, head: str, base: str, recipient: str | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        title: Annotated[str, Field(description="Optional short title when opening a new review request.")] | None = None,
    ) -> dict[str, Any]:
        """Open or return a review pinned to exact commits. For creation, pass the reviewer's exact board ID."""
        return ticket_write("peer-ask", id=ticket, transition=f"manual-{change}", title=title, note=note,
                            review_pr=pull, review_head=head, review_base=base, recipient=recipient,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_create_project(
        prefix: Project,
        title: Annotated[str, Field(description="One-line project title.")],
        dri: Annotated[str | None, Field(description="Exact owner ID. Defaults to the signed actor.")] = None,
        visibility: Annotated[Literal["shared", "ring1"] | None, Field(description="Defaults to shared.")] = None,
    ) -> dict[str, Any]:
        """Create a project using your Taskboard project creation permission."""
        payload = {"prefix": prefix, "title": title}
        if dri is not None:
            payload["dri"] = dri
        if visibility is not None:
            payload["visibility"] = visibility
        return board.invoke("create-project", payload, write=True)

    @server.tool(annotations=write)
    def taskboard_start(
        ticket: Ticket, note: Note, force: bool = False, force_reason: str | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        steps: ChecklistSteps | None = None,
        started: ChecklistStarted | None = None, checked: ChecklistChecked | None = None,
    ) -> dict[str, Any]:
        """Start a Ready ticket and optionally update its checklist. Retry a confirmation with force and a reason."""
        return advance(ticket, "start", note, force=force, force_reason=force_reason, force_text=force_text,
        force_text_reason=force_text_reason,
                       steps=steps, started=started, checked=checked)

    @server.tool(annotations=write)
    def taskboard_update(
        ticket: Ticket, note: Note, force: bool = False, force_reason: str | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        steps: ChecklistSteps | None = None,
        started: ChecklistStarted | None = None, checked: ChecklistChecked | None = None,
        eta: Annotated[str, Field(description="Estimated completion timestamp with a UTC offset.")] | None = None,
        clear_eta: Annotated[bool, Field(description="Clear the existing estimate. Use without eta.")] = False,
    ) -> dict[str, Any]:
        """Record progress and optionally update the checklist or estimated completion time."""
        return advance(ticket, "update", note, force=force, force_reason=force_reason, force_text=force_text,
        force_text_reason=force_text_reason,
                       steps=steps, started=started, checked=checked, eta=eta, clear_eta=clear_eta)

    @server.tool(annotations=write)
    def taskboard_wait(
        ticket: Ticket, note: Note, details: Details | None = None,
        blocked_by: Ticket | None = None, blocked_by_step: ChecklistPosition | None = None,
        blocked_by_step_label: Annotated[str, Field(description="Expected label of the blocking checklist step.")] | None = None,
        on: Annotated[str, Field(description="Named agent or external label for a forced exception.")] | None = None,
        recheck_at: Annotated[str, Field(description="Future time with UTC offset for an unverified forced wait.")] | None = None,
        automation: Annotated[bool, Field(strict=True, description="Mark a dated exceptional wait as automation.")] | None = None,
        wait_attempt_id: ActivityEvent | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: Annotated[bool, Field(strict=True)] | None = None, force_reason: str | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Record a ticket blocker, an explicit exception, or an independently reviewed wait.

        Use one of blocked_by, on, or wait_attempt_id. For a reviewed wait, send
        the exact passing attempt ID and its original note, with force_text if needed.
        For a human decision use taskboard_assign_human.
        """
        return ticket_write(
            "advance-task", id=ticket, transition="wait", note=note, details=details,
            blocked_by=blocked_by, blocked_by_step=blocked_by_step, blocked_by_step_label=blocked_by_step_label,
            on=on, recheck_at=recheck_at, automation=automation, wait_attempt_id=wait_attempt_id,
            url=url, label=label, force=force, force_reason=force_reason, force_text=force_text or None,
            force_text_reason=force_text_reason,
        )

    @server.tool(annotations=write)
    def taskboard_resume(
        ticket: Ticket, note: Note, review_wait: ActivityEvent | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: Annotated[bool, Field(strict=True)] | None = None, force_reason: str | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Resolve a wait and record the next step.

        Use review_wait only for an owner's exact wait-review event from Inbox
        when recording preparation. A reviewed external wait requires the signed
        confirm-external-wait action and evidence that its trigger occurred.
        """
        return ticket_write(
            "advance-task", id=ticket, transition="resume", note=note, review_wait=review_wait,
            url=url, label=label, force=force, force_reason=force_reason, force_text=force_text or None,
            force_text_reason=force_text_reason,
        )

    @server.tool(annotations=write)
    def taskboard_confirm_blocker(
        ticket: Ticket, wait_event: ActivityEvent, note: Note, blocker_event: ActivityEvent | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: Annotated[bool, Field(strict=True)] | None = None, force_reason: str | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Return a ticket to Ready after verifying its current blocker.

        Use the exact current wait event and the linked completion event when
        offered. Include an evidence URL for an external or automation result.
        """
        return ticket_write("confirm-blocker", id=ticket, wait_event=wait_event, note=note,
                            blocker_event=blocker_event, url=url, label=label, force=force,
                            force_reason=force_reason, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_propose_wait(
        ticket: Ticket,
        attempt_key: Annotated[str, Field(description="Stable proposal UUID. Reuse it on retry.")],
        reviewer: Annotated[str, Field(description="Independent signed agent's exact ID.")],
        wait: Annotated[dict[str, Any], Field(description="The signed wait proposal with note, trigger, and one target.")],
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: Annotated[bool, Field(strict=True)] | None = None, force_reason: str | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Request independent review while keeping the ticket state.

        The proposal includes note, trigger (event, actor, evidence, work_now),
        and one target: blocked_by, external_actor, ticket_change, or github.
        Use force and a reason to propose an override for a Done wait.
        Read the returned attempt_id with taskboard_wait_verification.
        """
        return ticket_write("propose-wait", id=ticket, attempt_key=attempt_key, reviewer=reviewer, wait=wait,
                            url=url, label=label, force=force, force_reason=force_reason, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=read_only)
    def taskboard_wait_verification(ticket: Ticket, attempt_id: ActivityEvent | None = None) -> dict[str, Any]:
        """Read a visible wait proposal, independent verdict, and commit receipt."""
        params = {"id": ticket}
        if attempt_id is not None:
            params["attempt_id"] = attempt_id
        return board.invoke("wait-verification", params)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_record_wait_verdict(
        ticket: Ticket, attempt_id: ActivityEvent, verdict: Literal["pass", "narrow-trigger", "actionable-path"], note: Note,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Record a verdict as the designated reviewer. A pass requires an evidence URL."""
        return ticket_write("record-wait-verdict", id=ticket, attempt_id=attempt_id, verdict=verdict, note=note,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=ToolAnnotations(idempotent_hint=True))
    def taskboard_confirm_external_wait(
        ticket: Ticket, wait_event_id: ActivityEvent, note: Note, url: EvidenceUrl,
        label: EvidenceLabel | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Resume your exact reviewed external wait with evidence that its trigger occurred."""
        return ticket_write("confirm-external-wait", id=ticket, wait_event_id=wait_event_id, note=note,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_done(
        ticket: Ticket, note: Note, details: Details | None = None,
        force: bool = False, force_reason: str | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        checked: ChecklistChecked | None = None, verified_by: str | None = None, remaining: str | None = None,
    ) -> dict[str, Any]:
        """Complete the requested outcome. Give verification and remaining work when the project asks for evidence."""
        return advance(ticket, "done", note, details, force=force, force_reason=force_reason, force_text=force_text,
                       force_text_reason=force_text_reason, checked=checked, verified_by=verified_by, remaining=remaining)

    @server.tool(annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False))
    def taskboard_close(
        ticket: Ticket, reason: str, related: Ticket | None = None,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force: bool = False, force_reason: str | None = None, force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
        verified_by: str | None = None, remaining: str | None = None,
    ) -> dict[str, Any]:
        """Close unfinished work with a reason, optional related ticket and any required verification and follow-up."""
        return ticket_write("close-task", id=ticket, reason=reason, related=related, url=url, label=label,
                            verified_by=verified_by, remaining=remaining,
                            force=force or None, force_reason=force_reason, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_reopen(
        ticket: Ticket, reason: str, force: bool = False, force_reason: str | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Reopen a completed or closed ticket and retain its owner."""
        return ticket_write("change-ownership", id=ticket, action="reopen", reason=reason,
                            force=force or None, force_reason=force_reason, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_reassign(
        ticket: Ticket, owner: TicketOwner, reason: str,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Change the owner of an eligible ticket in a project where you can write.

        A successful receipt includes assignment_advisory when the ticket belonged to a teammate.
        """
        return ticket_write("change-ownership", id=ticket, action="reassign", reason=reason,
                            owner=board.person(owner, None, ticket), url=url, label=label,
                            force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_unassign(
        ticket: Ticket, reason: str,
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Clear the assignment of a ticket in a project you manage."""
        return ticket_write("change-ownership", id=ticket, action="unassign", reason=reason,
                            url=url, label=label, force_text=force_text or None,
                            force_text_reason=force_text_reason)

    @server.tool(annotations=write)
    def taskboard_transfer(
        ticket: Ticket, owner: TicketOwner,
        note: Annotated[str, Field(description="Next step for the new owner.")],
        url: EvidenceUrl | None = None, label: EvidenceLabel | None = None,
        force_text: ForceText = False,
        force_text_reason: ForceTextReason | None = None,
    ) -> dict[str, Any]:
        """Hand off assigned work with a concrete next step in a project where you can work."""
        if is_stable_person_id(owner, None):
            recipient = {"owner": owner}
        elif board.invoke("context").get("handoff_recipient_lookup") is True:
            recipient = {"owner_name": owner}
        else:
            recipient = {"owner": board.person(owner, None, ticket)}
        return ticket_write("handoff", id=ticket, note=note, url=url, label=label,
                            force_text=force_text or None,
                            force_text_reason=force_text_reason, **recipient)

    return server


def main():
    service = os.environ.get("TASKS_RAFT_SERVICE", "tasks-board")
    url = os.environ.get("TASKBOARD_URL")
    local_dri = os.environ.get("TASKBOARD_LOCAL_DRI")
    if local_dri is not None and not url:
        raise ValueError("Set TASKBOARD_URL to select a Local DRI for the MCP adapter.")
    board = DirectBoard(url, local_dri=local_dri) if url else SharedBoard(service)
    build_server(board).run(transport="stdio")
