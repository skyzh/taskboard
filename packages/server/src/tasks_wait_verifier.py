"""Exact signed review and confirmation for a proposed Waiting transition."""

from argparse import Namespace
import json

import tasks_core as ledger
from tasks_done_verifier import insert_setting, setting
from tasks_guidance import set_project_value
import tasks_projects as projects


def policy_key(project):
    return f"wait-review-required:{project}"


def needs_review(db, project, *, blocker=None, step=None, recheck_at=None):
    if not setting(db, policy_key(project)):
        return False
    if recheck_at is not None or (blocker is not None and step is None):
        return True
    return blocker is not None and ledger.get_work_task(db, projects.resolve(db, blocker))["state"] == "parked"


def current_key(task_id):
    return f"wait-review-current:{task_id}"


def attempt(db, task_id, attempt_id):
    saved = setting(db, f"wait-review-attempt:{attempt_id}")
    return saved if saved and saved["source"]["id"] == task_id else None


def verdict(db, attempt_id):
    return setting(db, f"wait-review-verdict:{attempt_id}")


def source_snapshot(task):
    return {"id": task["id"], "ticket": projects.row_reference(task), "project": projects.row_project(task),
            "owner": task["dri"], "state": task["state"], "event_id": task["event_id"]}


def target_snapshot(db, task, wait):
    reference = wait.get("blocked_by")
    if reference is None:
        return None
    target = ledger.get_work_task(db, projects.resolve(db, reference))
    ledger.require_acyclic_wait(db, task["id"], target["id"])
    if target["state"] in ("done", "closed"):
        raise ValueError("The blocking ticket has finished. Record the available next step.")
    result = source_snapshot(target)
    if (pos := wait.get("blocked_by_step")) is not None:
        step = next((row for row in ledger.checklist_rows(db, target["id"]) if row["position"] == pos), None)
        label = wait.get("blocked_by_step_label")
        if step is None or (label is not None and step["label"] != label) or step["checked"]:
            raise ValueError("The exact blocking checklist step changed or is already complete.")
        result["step"] = {"position": pos, "label": step["label"]}
    return result


def propose(db, task, actor, attempt_key, reviewer, wait, links):
    request_key = f"wait-review-request:{task['id']}:{attempt_key}"
    inputs = {"proposer": actor, "reviewer": reviewer, "wait": wait, "links": [list(link) for link in links]}
    if previous := setting(db, request_key):
        saved = attempt(db, task["id"], previous)
        if any(saved[key] != value for key, value in inputs.items()):
            raise ValueError("This attempt key identifies a different proposed wait. Use a new key.")
        return previous
    if task["state"] not in ledger.TRANSITIONS["wait"][0]:
        raise ValueError("Open the current actionable ticket before proposing a wait.")
    target = target_snapshot(db, task, wait)
    event_id = ledger.record(db, task["id"], "log", actor, task["state"], "Independent wait review requested.",
                             None, [], {"wait_review": "proposal"})
    insert_setting(db, f"wait-review-attempt:{event_id}", {
        **inputs, "source": source_snapshot(task), "target": target,
    })
    insert_setting(db, request_key, event_id)
    set_project_value(db, current_key(task["id"]), json.dumps(event_id))
    ledger.bump_revision(db, projects.row_project(task))
    return event_id


def require_current(db, task, attempt_id, saved):
    if setting(db, current_key(task["id"])) != attempt_id or source_snapshot(task) != saved["source"]:
        raise ValueError("The proposed wait is stale. Propose it again from the current ticket.")
    if target_snapshot(db, task, saved["wait"]) != saved["target"]:
        raise ValueError("The blocking ticket or checklist changed. Propose a new wait.")


def record_verdict(db, task, attempt_id, saved, actor, value, note, links):
    inputs = {"reviewer": actor, "verdict": value, "note": note, "links": [list(link) for link in links]}
    if previous := verdict(db, attempt_id):
        if any(previous[key] != content for key, content in inputs.items()):
            raise ValueError("This attempt already has a different verdict. Propose a new wait.")
        return previous["event_id"]
    require_current(db, task, attempt_id, saved)
    event_id = ledger.record(db, task["id"], "log", actor, task["state"], "Independent wait review recorded.",
                             None, [], {"wait_review": "verdict", "attempt_id": attempt_id})
    insert_setting(db, f"wait-review-verdict:{attempt_id}", {**inputs, "event_id": event_id})
    ledger.bump_revision(db, projects.row_project(task))
    return event_id


def committed(db, attempt_id):
    return setting(db, f"wait-review-committed:{attempt_id}")


def commit(db, task, attempt_id, saved, actor, *, native_signed):
    if previous := committed(db, attempt_id):
        return previous
    require_current(db, task, attempt_id, saved)
    result = verdict(db, attempt_id)
    if result is None or result["verdict"] != "pass":
        raise ValueError("The independent reviewer must pass this exact attempt before Waiting.")
    wait = saved["wait"]
    context = {"reviewed_wait": {"attempt_id": attempt_id, "verdict_event_id": result["event_id"]}}
    args = Namespace(command="wait", id=task["id"], by=actor, note=wait["note"],
                     on=wait.get("external_actor"), automation=False,
                     blocked_by=wait.get("blocked_by"), blocked_by_step=wait.get("blocked_by_step"),
                     blocked_by_step_label=wait.get("blocked_by_step_label"),
                     force_delivery=False, recheck_at=wait.get("recheck_at"),
                     reviewed_external_wait="external_actor" in wait,
                     reviewed_wait_context=context, signed_wake_recovery=native_signed)
    receipt = ledger.change_task(db, args, [tuple(link) for link in saved["links"]])
    current = ledger.get_work_task(db, task["id"])
    saved_receipt = {"receipt": receipt, "attempt_id": attempt_id, "wait_event_id": current["event_id"]}
    insert_setting(db, f"wait-review-committed:{attempt_id}", saved_receipt)
    ledger.bump_revision(db, projects.row_project(task))
    return saved_receipt


def confirm(db, task, wait_event, actor, note, links):
    storage_key = f"external-wait-confirmation:{wait_event}"
    requested = {"task_id": task["id"], "actor": actor, "note": note, "links": [list(link) for link in links]}
    if previous := setting(db, storage_key):
        if any(previous[key] != value for key, value in requested.items()):
            raise ValueError("That external wait already has a different confirmation.")
        return previous["receipt"]
    context = ledger.event_context(task)
    if task["state"] != "waiting" or task["event_id"] != wait_event or not context.get("external_wait"):
        raise ValueError("Choose the current exact external wait to confirm.")
    args = Namespace(command="resume", id=task["id"], by=actor, note=note,
                     reviewed_wait_context={"confirmed_external_wait": wait_event})
    result = ledger.change_task(db, args, links)
    receipt = {"receipt": result, "wait_event_id": wait_event,
               "event_id": ledger.get_work_task(db, task["id"])["event_id"]}
    insert_setting(db, storage_key, {**requested, "receipt": receipt})
    ledger.bump_revision(db, projects.row_project(task))
    return receipt
