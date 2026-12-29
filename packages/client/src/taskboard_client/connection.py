"""Invoke actions through the registered Raft app."""

from datetime import datetime
import json
import os
import re
from shlex import quote
import subprocess
from uuid import uuid4

from . import references as projects


BEFORE_DISPATCH = {"INTEGRATION_NOT_FOUND", "INTEGRATION_ACTION_NOT_FOUND", "INVALID_ARG"}
APP_REJECTION = {400, 401, 403, 404, 405, 409, 413, 415, 422, 424}
TEMPORARY_READ_STATUS = {502, 503, 504}
READ_FAILURE = "Shared read failed. Check that the Taskboard server, registered app and Raft session are available."
RAFT_BINDING_GUIDANCE = (
    "Ask the operator to verify the Raft app registration and Taskboard binding. "
    "After recovery, verify a fresh signed queue read."
)
ACTION_RESPONSE = re.compile(r"(?:Error: )?service action failed \(HTTP ([1-5][0-9]{2})\)")
RENDERED_ACTION_RESPONSE = re.compile(r"service action answered HTTP ([1-5][0-9]{2}) ([A-Za-z][A-Za-z0-9_]*):")
PARK_ADVISORY_CODE = "PARK_ADVISORY_CONFIRMATION_REQUIRED"
PARK_ADVISORY_RESPONSE = re.compile(
    rf"service action answered HTTP 409 {PARK_ADVISORY_CODE}:\r?\n"
    r"[ \t]*(?:[^\w\s][ \t]+)?Suggested latest revisit: (\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\."
)
CHANNEL_MANAGER_RESPONSE = "service action answered HTTP 403 MANAGER_ONLY:\n"
EXTENSION_MANAGER_EXPLANATION = "Only this project's manager can read its extension health."
ATTENTION_OWNER_DENIAL = "Only the task owner can raise an attention request."
ACTIVITY_WRITE_DENIAL = "You need project write access to add Activity to this record."
SESSION_REJECTED_403 = "service session was rejected or expired (HTTP 403)"
SESSION_HANDOFF_FAILED = "INTEGRATION_SESSION_HANDOFF_FAILED"
HANDOFF_BINDING_RESPONSE = re.compile(
    r"(?:Error: )?Raft grant is active, but the service session handoff failed before a session was stored "
    r"\(callback http/HTTP_403 at [^\r\n]+\)\. Service response: WRONG_RAFT_CLIENT(?: — [^\r\n]*)?"
)
CORRELATION_ID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


WORK_TICKET_HEADER = "X-Taskboard-Work-Ticket"
WORK_TICKET_PARAMETER = "work_ticket"


def work_ticket_context():
    value = os.environ.get("TASKBOARD_WORK_TICKETS", "").strip()
    if value and len(value) <= 2048 and re.fullmatch(r"[A-Za-z0-9, -]+", value):
        return value
    return None


def checkpoint_hint(action, params):
    if action != "record-checkpoint" or not params or params.get("wait_review_key"):
        return None
    try:
        project, number = projects.identifier(params.get("id"))
    except ValueError:
        return None
    ticket = f"{project}-{number}"
    return (
        "Shared write outcome unknown. Keep the original signed command prefix and environment. "
        f"Replace only `log` and its arguments with `show {ticket}`. Check signed Activity for a Checkpoint "
        "with the same actor, time, exact note, details and links. For older entries, if supported, use "
        f"`api '/api/v1/raft/task-activity?id={ticket}'` with that prefix. Append `&before=N` inside the "
        "quotes using each next_cursor until null. Use the event ID of a unique match. If missing, "
        "ambiguous or inaccessible, ask the board operator to verify. Do not resend."
    )


def write_retry_hint(action, params):
    if action == "create-task" and (params or {}).get("request_key"):
        return "Ticket creation outcome unknown. Retry the same fields with the original request key."
    if action == "raise-attention" and (key := (params or {}).get("request_key")):
        return f"Attention request outcome unknown. Retry the same request with key {key}."
    if action == "advance-task" and (params or {}).get("transition") == "assign-human" and params.get("request_key"):
        return "Decision outcome unknown. Retry the same fields with the original request key."
    if action == "edit-fyi":
        return "FYI edit outcome unknown. Read sent-requests before retrying the same revision and text."
    if action == "save-goal-schedule":
        return "Shared write outcome unknown. Read the schedules in goal-outcome before retrying."
    if action == "save-goal-work-setup":
        return "Shared write outcome unknown. Read the work setup in goal-outcome before retrying."
    return checkpoint_hint(action, params)


def permission_denial(body, *, unselected_local=False):
    """Use only recognized permission explanations, never arbitrary hints or feedback."""
    reason = body.get("error")
    if isinstance(reason, dict):
        reason = reason.get("message")
    if unselected_local and reason in (
        "Select an owned Local DRI to report watcher readiness.",
        "Record historical Activity with a signed agent connection.",
    ):
        return "Select an owned Local DRI with --local-dri LOCAL_DRI_ID and verify it with context."
    if reason in (
        ACTIVITY_WRITE_DENIAL, ATTENTION_OWNER_DENIAL, EXTENSION_MANAGER_EXPLANATION,
        "Taskboard project creation permission is required.",
        "Only the goal owner can start or complete its runs.",
        "Only the goal owner or project manager can change its linked work.",
        "Only this project's manager can access its Raft channel setting.",
        "Only the configured human administrator can change reporting lines. "
        "Sign in as that person and open Settings → Reports to.",
        "This action requires a standing Raft agent.",
        "This ticket requires project write access.",
        "Use your own signed identity without selecting a Local DRI for this read.",
    ):
        return reason
    return "Permission denied. Check your signed identity with context and confirm project access."


def postgres_write_error(status, body, action, params):
    if status == 503:
        code = body.get("code")
        if code == "POSTGRES_WRITE_OUTCOME_UNKNOWN":
            if hint := checkpoint_hint(action, params):
                return f"PostgreSQL disconnected. {hint}"
            return "PostgreSQL disconnected and the write outcome is unknown. Check the saved ticket or receipt before retrying."
        if code == "POSTGRES_UNAVAILABLE":
            return "The Taskboard database is temporarily unavailable. Retry the write when it is available."
    return None


def reply_json(text):
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def response_feedback(body):
    items = body.get("feedback")
    if not isinstance(items, list):
        return []
    feedback = []
    for item in items:
        if not isinstance(item, dict) or item.get("level") not in ("warning", "advisory", "error"):
            continue
        fields = ("level", "code", "message", "field") if "field" in item else ("level", "code", "message")
        if all(isinstance(item.get(field), str) and item[field].strip() for field in fields):
            entry = {field: item[field] for field in fields}
            override = item.get("override")
            if item["level"] == "advisory" and isinstance(override, str) and re.fullmatch(r"[a-z][a-z0-9_]*", override):
                entry["override"] = override
                reason = item.get("reason_field")
                if isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]*", reason):
                    entry["reason_field"] = reason
                    example = item.get("retry_example")
                    if (isinstance(example, dict) and set(example) == {override, reason}
                            and example[override] is True and isinstance(example[reason], str)):
                        entry["retry_example"] = example
            feedback.append(entry)
    return feedback


def _confirms_goal_work_ticket(board, requested, returned):
    if not isinstance(requested, str) or not isinstance(returned, str):
        return False
    requested = requested.strip()
    try:
        if projects.identifier(requested) == projects.identifier(returned):
            return True
    except ValueError:
        return False
    # The signed write reports the current key even when it used a historical alias.
    try:
        detail = board.invoke("task", {"id": requested})
    except (OSError, RuntimeError, ValueError):
        return False
    task = detail.get("task")
    return isinstance(task, dict) and task.get("key") == returned


def _confirms_goal_reference(board, params, response, *, ticket_field="ticket"):
    goal_id, ticket = params.get("goal_id"), params.get(ticket_field)
    if goal_id is not None:
        return (ticket is None and isinstance(goal_id, str) and bool(goal_id.strip())
                and response.get("goal_id") == goal_id.strip())
    returned = response.get("goal_id")
    return (isinstance(returned, str) and bool(returned.strip())
            and _confirms_goal_work_ticket(board, ticket, response.get(ticket_field)))


def _confirms_goal_work_setup(board, params, response):
    goal = response.get("goal")
    if not isinstance(goal, dict) or type(response.get("changed")) is not bool:
        return False
    goal_id, ticket = params.get("goal_id"), params.get("ticket")
    if isinstance(goal_id, str) and ticket is None:
        matches_goal = bool(goal_id.strip()) and goal.get("goal_id") == goal_id.strip()
    elif goal_id is None and isinstance(ticket, str):
        matches_goal = _confirms_goal_work_ticket(board, ticket, goal.get("legacy_ticket"))
    else:
        return False
    setup = goal.get("work_setup")
    fields = ("advance_owner", "advance_mode", "review", "advance_schedule")
    if not matches_goal or not isinstance(setup, dict) or not setup.keys() >= set(fields):
        return False
    wanted = {field: params.get(field) for field in fields}
    if "stopping_criterion" in params:
        criterion = params["stopping_criterion"]
        if criterion is not None and not isinstance(criterion, str):
            return False
        wanted["stopping_criterion"] = criterion.strip() if criterion is not None else None
    if wanted["advance_mode"] == "interval" and isinstance(timing := wanted["advance_schedule"], dict):
        try:
            anchor = datetime.fromisoformat(timing["anchor_at"])
            wanted["advance_schedule"] = {**timing, "anchor_at": anchor.isoformat(timespec="seconds").replace("+00:00", "Z")}
        except (KeyError, TypeError, ValueError):
            return False
    return all(field in setup and setup[field] == value for field, value in wanted.items())


def confirms_write(board, action, params, response):
    if action == "save-relationship":
        params = params or {}
        row = response.get("relationship")
        if not (isinstance(row, dict) and row.get("direction") == "outgoing"
                and type(row.get("id")) is int and row["id"] > 0
                and row.get("kind") == params.get("kind") and type(response.get("changed")) is bool
                and isinstance(row.get("target"), dict)):
            return False
        if "relationship_id" in params and str(row["id"]) != str(params["relationship_id"]):
            return False
        target = params.get("target_id")
        if target is None:
            return "relationship_id" in params
        endpoint = row["target"]
        if str(target).isdecimal():
            return int(target) == endpoint.get("id")
        if str(target).startswith("G-"):
            if endpoint.get("record_kind") != "goal":
                return False
            if target == endpoint.get("id"):
                return True
            # A ticket-backed Goal is presented with its ticket key and numeric ID.
            try:
                goal = board.invoke("goal-outcome", {"goal_id": target})
            except (OSError, RuntimeError, ValueError):
                return False
            return (goal.get("goal_id") == target and bool(goal.get("legacy_ticket"))
                    and goal["legacy_ticket"] == endpoint.get("key"))
        return _confirms_goal_work_ticket(board, target, row["target"].get("key"))
    if action == "remove-relationship":
        removed = response.get("relationship_id")
        return (type(removed) is int and removed > 0 and str(removed) == str((params or {}).get("relationship_id"))
                and isinstance(response.get("receipt"), str) and bool(response["receipt"].strip()))
    if action in ("start-goal-run", "complete-goal-run"):
        params = params or {}
        key = params.get("key")
        event_id = response.get("event_id")
        time_field = "started_at" if action == "start-goal-run" else "completed_at"
        recorded_at = response.get(time_field)
        return (
            _confirms_goal_reference(board, params, response)
            and isinstance(key, str) and bool(key) and response.get("key") == key
            and type(event_id) is int and event_id > 0
            and isinstance(recorded_at, str) and bool(recorded_at.strip())
        )
    if action == "save-goal-schedule":
        params = params or {}
        requested = params.get("schedule_id")
        returned, schedule, changed = response.get("schedule_id"), response.get("schedule"), response.get("changed")
        if not (
            _confirms_goal_reference(board, params, response)
            and isinstance(returned, str) and isinstance(schedule, dict) and schedule.get("schedule_id") == returned
            and type(changed) is bool
            and all(isinstance(value := params.get(field), str) and bool(value.strip()) and schedule.get(field) == value.strip()
                    for field in ("action", "state", "cadence", "time_zone"))
        ):
            return False
        if requested is None:
            return (changed or response.get("reused") is True) and re.fullmatch(r"S-[0-9a-f]{32}", returned) is not None
        return isinstance(requested, str) and bool(requested.strip()) and returned == requested.strip()
    if action == "change-goal-work":
        params = params or {}
        change = params.get("change")
        return (
            _confirms_goal_reference(board, params, response, ticket_field="goal_ticket")
            and change in ("link", "unlink") and response.get("linked") is (change == "link")
            and isinstance(response.get("changed"), bool)
            and isinstance(response.get("linked_work"), list)
            and _confirms_goal_work_ticket(board, params.get("ticket"), response.get("ticket"))
        )
    if action == "request-goal-final-decision":
        params = params or {}
        decision = response.get("final_report_decision")
        return (
            _confirms_goal_reference(board, params, response)
            and response.get("key") == params.get("key")
            and isinstance(decision, dict)
            and type(event_id := decision.get("requested_event_id")) is int and event_id > 0
            and type(report_id := decision.get("report_event_id")) is int and report_id > 0
            and str(report_id) == str(params.get("completed_event_id"))
        )
    if action == "handoff-review-clock":
        params = params or {}
        expected, digest = params.get("digest"), response.get("digest")
        return (
            _confirms_goal_reference(board, params, response)
            and response.get("schedule_id") == params.get("schedule_id")
            and _confirms_goal_work_ticket(board, params.get("source_ticket"), response.get("source_ticket"))
            and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
            and (expected is None or (
                digest == expected and type(event_id := response.get("event_id")) is int and event_id > 0
            ))
        )
    if action == "save-goal-work-setup":
        return _confirms_goal_work_setup(board, params or {}, response)
    if action == "change-ticket-goal":
        params = params or {}
        change = params.get("change")
        return (
            change in ("enable", "disable") and response.get("enabled") is (change == "enable")
            and isinstance(response.get("changed"), bool)
            and _confirms_goal_work_ticket(board, params.get("ticket"), response.get("ticket"))
        )
    if action == "review-request":
        params = params or {}
        return (bool(params.get("cue_key")) and response.get("cue_key") == params["cue_key"]
                and bool(params.get("at")) and response.get("review_at") == params["at"]
                and isinstance(response.get("receipt"), str) and bool(response["receipt"].strip()))
    if action in {"acknowledge-ask-recheck", "defer-ask-recheck"}:
        params = params or {}
        if response.get("cue_key") != params.get("cue_key"):
            return False
        if action == "acknowledge-ask-recheck":
            return response.get("acknowledged") is True
        if "deferred_until" not in response:
            return False
        until = response["deferred_until"]
        if "minutes" not in params:
            return until is None
        return isinstance(until, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", until) is not None
    receipt = response.get("receipt")
    return isinstance(receipt, str) and bool(receipt.strip())


def is_stable_person_id(value, kind):
    if kind is None:
        return value.startswith(("raft:human:", "raft:agent:", "local-dri:", "external-agent:"))
    return value.startswith(f"raft:{kind}:") or (kind == "agent" and value.startswith(("local-dri:", "external-agent:")))


def exact_person_id(people, value, kind):
    name = value.removeprefix("@").casefold()
    people = [person for person in people if kind is None or person["kind"] == kind]
    for field in ("id", "username", "name"):
        matches = [person["id"] for person in people if person.get(field, "").casefold() == name]
        if len(matches) == 1:
            return matches[0]
        if matches:
            break
    raise ValueError(f"Choose one signed-in {kind or 'person'} by exact handle or stable ID: {value}.")


class SharedActionUnavailable(RuntimeError):
    """The registered app does not advertise this action."""


class SharedFeedbackError(RuntimeError):
    """A confirmed application write rejection with structured feedback."""

    def __init__(self, message, *, status, feedback):
        super().__init__(message)
        self.status = status
        self.feedback = feedback


class SharedReadError(RuntimeError):
    """A failed shared read with a safe reason for watcher diagnostics."""

    def __init__(self, message, *, reason="unclassified", retryable=False, carrier=None, status=None, feedback=None):
        super().__init__(message)
        self.reason = reason
        self.retryable = retryable
        self.carrier = carrier
        self.status = status
        self.feedback = [] if feedback is None else feedback


class SharedServiceUnavailable(SharedReadError):
    """A confirmed temporary service response for a shared read."""


def action_transport_timed_out(reply):
    error = reply.get("error")
    if not isinstance(error, dict):
        return False
    details = error.get("details")
    return (
        error.get("code") == "INTEGRATION_INVOKE_FAILED"
        and error.get("fault_domain") == "integration_action_transport"
        and error.get("retryable") is True
        and isinstance(details, dict)
        and details.get("cause_class") == "timeout"
    )


def carrier_error(result, reply):
    failure = reply.get("error", {})
    if not isinstance(failure, dict):
        failure = {}
    code = failure.get("code")
    if not isinstance(code, str) or not code:
        match = re.search(r"^Code: ([A-Z_]+)$", result.stderr, re.MULTILINE)
        code = match[1] if match else None
    return failure, code


def carrier_diagnostic(result, reply, failure, code):
    if isinstance(reply.get("error"), dict):
        output = "error-envelope"
    elif reply:
        output = "unexpected-envelope"
    elif code:
        output = "legacy-error"
    elif result.stdout.strip() or result.stderr.strip():
        output = "unstructured"
    else:
        output = "empty"
    diagnostic = {"exit_code": result.returncode, "output": output}
    if code:
        known = code in BEFORE_DISPATCH or code in {"INTEGRATION_INVOKE_FAILED", SESSION_HANDOFF_FAILED}
        diagnostic["error_code"] = code if known else "other"
    domain = failure.get("fault_domain")
    if domain in ("integration_action", "integration_action_transport", "integration_session_transport"):
        diagnostic["fault_domain"] = domain
    return diagnostic


def rendered_action_response(message, action):
    header, _, payload = message.partition("\n")
    match = RENDERED_ACTION_RESPONSE.fullmatch(header.rstrip("\r"))
    if not match:
        return None, {}
    explanation, _, fields = payload.partition("\nother fields: ")
    lines = explanation.splitlines()
    prefix = "  │ "
    # Raft can summarize a single rejection as a bullet without the JSON feedback.
    if (action, match[1], match[2]) in {
        ("advance-task", "409", "PARK_LIMIT_EXCEEDED"),
        ("fetch-github", "424", "REQUEST_REJECTED"),
    } and len(lines) == 1 and lines[0].startswith("  • "):
        prefix = "  • "
    if not lines or any(not line.startswith(prefix) for line in lines):
        return None, {}
    body = reply_json(fields)
    body.update(code=match[2], error="\n".join(line.removeprefix(prefix) for line in lines))
    return int(match[1]), body


def invocation_failure(result, reply, failure, code, service, action, *, write, params=None):
    message = failure.get("message", "")
    details = failure.get("details", {})
    if not isinstance(details, dict):
        details = {}
    if code == "INTEGRATION_NOT_FOUND":
        return ("The Tasks app is missing from your Raft integration inventory. Check `raft integration list`.",
                None, "raft-integration-missing", [])
    missing_action = f"manifest does not define action {action}"
    if code == "INTEGRATION_ACTION_NOT_FOUND" or (
        code == "INVALID_ARG" and (message == missing_action or f"Error: {missing_action}" in result.stderr.splitlines())
    ):
        raise SharedActionUnavailable(
            f"The registered Tasks app does not offer this action. Check `raft integration invoke --service "
            f"{quote(service)} --list-actions`."
        )
    if code in BEFORE_DISPATCH:
        reason = (
            "Raft rejected the invocation before dispatch. "
            f"Check the supported actions with `raft integration invoke --service {quote(service)} --list-actions`."
        )
        return reason, None, "raft-before-dispatch", []
    domain = failure.get("fault_domain")
    carrier_response = code == "INTEGRATION_INVOKE_FAILED" or (
        code is None and reply.get("ok") is False and isinstance(reply.get("error"), dict)
    )
    if (
        not write and action == "raft-channel-show" and carrier_response
        and domain != "integration_action_transport" and isinstance(message, str)
        and message.startswith(CHANNEL_MANAGER_RESPONSE)
    ):
        return "Only this project's manager can access its Raft channel setting.", 403, None, []
    if (write and action == "advance-task" and carrier_response and domain in (None, "integration_action")
            and isinstance(message, str)):
        # Raft may summarize a coded response without preserving its structured body.
        if advisory := PARK_ADVISORY_RESPONSE.match(message):
            reason = f"Suggested latest revisit: {advisory[1]}. Choose an earlier time or confirm the longer Park."
            return reason, 409, None, [{
                "level": "advisory", "code": PARK_ADVISORY_CODE, "message": reason,
                "field": "defer_until", "override": "confirm_long_park", "reason_field": "confirm_long_park_reason",
            }]
    carrier_message = message if failure else result.stderr.partition("\n")[0]
    if code == SESSION_HANDOFF_FAILED and HANDOFF_BINDING_RESPONSE.fullmatch(str(carrier_message).strip()):
        return RAFT_BINDING_GUIDANCE, 403, "raft-client-binding", []
    header, _, embedded_body = str(carrier_message).partition("; response body: ")
    if (write and action in ("raise-attention", "record-activity") and carrier_response
            and domain in (None, "integration_action") and header.strip() == SESSION_REJECTED_403):
        # A session rejection alone does not establish the outcome of a write.
        explanation = ACTIVITY_WRITE_DENIAL if action == "record-activity" else ATTENTION_OWNER_DENIAL
        denial = {"error": explanation}
        feedback = [{"code": "FORBIDDEN", "level": "error", "message": explanation}]
        if reply_json(embedded_body) in (denial, {**denial, "feedback": feedback}):
            if action == "record-activity":
                return ACTIVITY_WRITE_DENIAL, 403, None, []
            return "Ask the task owner to send the Question or FYI.", 403, None, []
    if (not write and action == "project-extension-health" and carrier_response
            and domain in (None, "integration_action") and header.strip() == SESSION_REJECTED_403
            and reply_json(embedded_body) == {"error": EXTENSION_MANAGER_EXPLANATION}):
        return EXTENSION_MANAGER_EXPLANATION, 403, None, []
    match = ACTION_RESPONSE.fullmatch(header.strip())
    status = int(match[1]) if carrier_response and domain != "integration_action_transport" and match else None
    if status is None and carrier_response and domain in (None, "integration_action") and isinstance(message, str):
        status, rendered_body = rendered_action_response(message, action)
        if status is not None:
            embedded_body = rendered_body
    if status in APP_REJECTION or (write and status == 503):
        body = details.get("response_body", embedded_body)
        if isinstance(body, str):
            body = reply_json(body)
        if not isinstance(body, dict):
            body = {}
        if status == 503:
            return postgres_write_error(status, body, action, params), status, "postgres", []
        feedback = response_feedback(body)
        if status == 401:
            reason = (
                "The Tasks app did not accept the current Raft session. "
                f"Run `raft integration login --service {quote(service)}`, then verify the account and board "
                "with `./tasks --shared context`."
            )
            return reason, status, None, []
        explanation = body.get("error")
        if status == 403 and (body.get("code") == "WRONG_RAFT_CLIENT" or explanation == "WRONG_RAFT_CLIENT"):
            return RAFT_BINDING_GUIDANCE, status, "raft-client-binding", []
        if status == 403:
            return permission_denial(body), status, None, []
        if isinstance(explanation, dict):
            explanation = explanation.get("message")
        for text in (body.get("hint"), explanation):
            if isinstance(text, str):
                safe_text = "".join(char for char in " ".join(text.split()) if char.isprintable())
                if safe_text.strip():
                    return safe_text[:300], status, None, feedback
        return "The Tasks app rejected the action.", status, None, feedback
    if status is not None:
        return None, status, None, []
    if carrier_response:
        category = "raft-action-transport" if domain == "integration_action_transport" else "raft-invocation-failed"
    elif not reply and code is None:
        category = "carrier-no-reply"
    else:
        category = "unclassified"
    return None, None, category, []


class SharedBoard:
    def __init__(self, service):
        self.service = service

    def action_manifest(self, expected_url):
        call = ["raft", "integration", "invoke", "--service", self.service, "--list-actions", "--json"]
        result = subprocess.run(call, capture_output=True, text=True, timeout=45)
        reply = reply_json(result.stdout)
        data = reply.get("data")
        if result.returncode or reply.get("ok") is not True or not isinstance(data, dict):
            raise RuntimeError("Could not read the registered Taskboard action manifest. Check the Raft integration.")
        if data.get("manifestUrl") != expected_url:
            raise RuntimeError("The registered Taskboard manifest differs from the signed board context.")
        return data.get("actions")

    def raise_attention(self, ticket, reason, *, recipient=None, request_key=None, unblocks=None, intent=None, options=None,
                        url=None, label=None, force_text=False, selection_mode=None, force=False, force_reason=None,
                        priority=None, force_text_reason=None, audience=None, tags=None,
                        effort=None, needed_by=None, time_zone=None, check_evidence=False, review_at=None):
        params = {"id": ticket, "reason": reason, "request_key": request_key if request_key is not None else str(uuid4())}
        if check_evidence:
            params["check_evidence"] = True
        if tags is not None:
            params["tags"] = json.dumps(tags, ensure_ascii=False)
        if audience is not None:
            params["audience"] = audience
        if recipient is not None:
            field = "recipient" if is_stable_person_id(recipient, "human") else "recipient_name"
            params[field] = recipient
        params.update({key: value for key, value in {
            "unblocks": unblocks, "intent": intent, "url": url, "label": label, "review_at": review_at,
            "effort": effort, "needed_by": needed_by, "time_zone": time_zone,
        }.items() if value is not None})
        if options is not None:
            params["options"] = json.dumps(options)
        if selection_mode is not None:
            params["selection_mode"] = selection_mode
        if priority is not None:
            params["priority"] = priority
        if force_text:
            params["force_text"] = True
        if force_text_reason is not None:
            params["force_text_reason"] = force_text_reason
        if force:
            params["force"] = True
        if force_reason is not None:
            params["force_reason"] = force_reason
        try:
            return self.invoke("raise-attention", params, write=True)
        except SharedFeedbackError as error:
            if request_key is not None or not any(item["code"] == "ASK_ALREADY_PENDING" for item in error.feedback):
                raise
            raise SharedFeedbackError(
                f"{error} Retry the same request with key {params['request_key']}.",
                status=error.status, feedback=error.feedback,
            ) from error

    def sent_requests(self, ticket, *, include_fyi_history=False, before=None, limit=20, include_answered=False):
        params = {"id": ticket, "limit": limit}
        if include_answered:
            params["include_answered"] = "true"
        if include_fyi_history:
            params["include_fyi_history"] = "true"
        if before is not None:
            params["before"] = before
        return self.invoke("my-sent-requests", params)

    def edit_fyi(self, ticket, request_id, expected_revision, reason, *, url=None, label=None,
                 force_text=False, force_text_reason=None, tags=None, priority=None):
        params = {"id": ticket, "request_id": request_id, "expected_revision": expected_revision, "reason": reason}
        if priority is not None:
            params["priority"] = priority
        if tags is not None:
            params["tags"] = json.dumps(tags, ensure_ascii=False)
        if url is not None:
            params["url"] = url
        if label is not None:
            params["label"] = label
        if force_text:
            params["force_text"] = True
        if force_text_reason is not None:
            params["force_text_reason"] = force_text_reason
        return self.invoke("edit-fyi", params, write=True)

    def set_ticket_field(self, ticket, field, method, basis, *, value=None, currency=None, coverage=None, url=None,
                         label=None):
        params = {"id": ticket, "field": field, "method": method, "basis": basis}
        optional = {"value": value, "currency": currency, "coverage": coverage, "url": url, "label": label}
        params.update({key: item for key, item in optional.items() if item is not None})
        return self.invoke("set-ticket-field", params, write=True)

    def invoke(self, action, params=None, *, write=False, timeout=45):
        call = ["raft", "integration", "invoke", "--service", self.service, "--action", action, "--json"]
        if context := work_ticket_context():
            params = {**(params or {}), WORK_TICKET_PARAMETER: context}
        payload = None
        if write:
            call += ["--data-file", "-"]
            payload = json.dumps(params or {})
        else:
            for key, value in (params or {}).items():
                call += ["--param", f"{key}={value}"]
        unknown = (
            "Shared write outcome unknown. Read the task or your queue before retrying."
            if write else READ_FAILURE
        )
        if action == "save-goal":
            unknown = "Shared write outcome unknown. Read your project goals before retrying."
        if write:
            unknown = write_retry_hint(action, params) or unknown
        try:
            result = subprocess.run(call, input=payload, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError as error:
            reason = "Set TASKBOARD_URL to connect directly, or use the Raft CLI with a registered Taskboard app."
            if not write:
                raise SharedReadError(reason, reason="raft-unavailable") from error
            raise RuntimeError(reason) from error
        except subprocess.TimeoutExpired as error:
            if not write:
                raise SharedReadError(unknown, reason="timeout", retryable=True) from error
            raise RuntimeError(unknown) from error
        except KeyboardInterrupt as error:
            if not write:
                raise SharedReadError(unknown, reason="interrupted") from error
            raise RuntimeError(unknown) from error
        reply = reply_json(result.stdout)
        if result.returncode != 0 and not reply:
            failure = reply_json(result.stderr)
            if failure.get("ok") is False:
                reply = failure
        if result.returncode != 0 or reply.get("ok") is not True:
            failure, code = carrier_error(result, reply)
            if not write and action_transport_timed_out(reply):
                raise SharedReadError(
                    unknown, reason="timeout", retryable=True,
                    carrier=carrier_diagnostic(result, reply, failure, code),
                )
            reason, status, category, feedback = invocation_failure(
                result, reply, failure, code, self.service, action, write=write, params=params,
            )
            if reason and status in APP_REJECTION:
                reference = failure.get("correlation_id")
                diagnostic = f"HTTP {status}"
                if isinstance(reference, str) and CORRELATION_ID.fullmatch(reference):
                    diagnostic += f", reference {reference}"
                reason = f"{reason} ({diagnostic})"
            if write:
                if category == "postgres":
                    raise RuntimeError(f"{reason or unknown} (HTTP {status})")
                if status in TEMPORARY_READ_STATUS:
                    raise RuntimeError(f"{unknown} (HTTP {status})")
                message = f"Shared write rejected. {reason}" if reason else unknown
                if feedback:
                    raise SharedFeedbackError(message, status=status, feedback=feedback)
                raise RuntimeError(message)
            diagnostic = carrier_diagnostic(result, reply, failure, code)
            if status in TEMPORARY_READ_STATUS and reply.get("ok") is False and failure:
                raise SharedServiceUnavailable(
                    f"Taskboard is temporarily unavailable (HTTP {status}). Retry the read when the service is available.",
                    reason=f"http-{status}", retryable=True, carrier=diagnostic,
                )
            raise SharedReadError(
                f"Shared read failed. {reason}" if reason else unknown,
                reason=category or (f"http-{status}" if status is not None else "unclassified"),
                retryable=status in TEMPORARY_READ_STATUS,
                carrier=diagnostic, status=status if feedback else None, feedback=feedback,
            )
        envelope = reply.get("data")
        response = envelope.get("result") if isinstance(envelope, dict) else None
        if not isinstance(response, dict):
            if not write:
                raise SharedReadError(
                    unknown, reason="invalid-reply",
                    carrier=carrier_diagnostic(result, reply, {}, None),
                )
            raise RuntimeError(unknown)
        if write and not confirms_write(self, action, params, response):
            raise RuntimeError(unknown)
        return response

    def pages(self, action, params=None):
        fields = dict(params or {})
        while True:
            page = self.invoke(action, fields)
            yield from page["items"]
            if page["next_cursor"] is None:
                return
            fields["before"] = page["next_cursor"]

    def person(self, value, kind, task=None, *, project=None):
        if is_stable_person_id(value, kind):
            return value
        name = value.removeprefix("@")
        filters = {"query": name}
        if task is not None:
            project, _ = projects.identifier(task)
            if project != projects.DEFAULT:
                filters["project"] = project
        elif project is not None:
            filters["project"] = project
        return exact_person_id(self.pages("assignees", filters), value, kind)
