"""Exact signed review and confirmation for a proposed Waiting transition."""

from argparse import Namespace
import json

import tasks_core as ledger
from tasks_done_verifier import insert_setting, setting
from tasks_guidance import set_project_value
import tasks_projects as projects
import tasks_wait_changes as wait_changes
import tasks_ring1 as ring1
import watches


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


def target_snapshot(db, task, wait, *, confirm_override=False):
    if ref := wait.get("source_watch"):
        import tasks_source_watches
        return tasks_source_watches.snapshot(db, task, ref)
    if release := wait.get("github_release"):
        from tasks_release_registration import require_release_schema

        require_release_schema(db)
        target = release["target"]
        kind, path = ("github", "pull") if isinstance(target, int) else ("github_commit", "commit")
        url = f"https://github.com/{release['repo']}/{path}/{target}"
        watch = db.execute(
            """SELECT w.generation FROM github_release_watches w
               JOIN task_sources t ON t.task_id = w.task_id AND t.source_id = w.source_id
               JOIN sources s ON s.id = w.source_id
               WHERE w.task_id = ? AND w.source_id = ? AND w.condition = ?
                 AND w.action = 'resume' AND s.kind = ? AND LOWER(RTRIM(s.target, '/')) = ?""",
            (task["id"], release["source_id"], release["condition"], kind, url),
        ).fetchone()
        if not watch:
            raise ValueError("Register this exact release watch on the waiting ticket first.")
        return {**release, "project": projects.row_project(task), "generation": watch["generation"]}
    if github := wait.get("github"):
        source = next((item for item in watches.linked_sources(db, task["id"])
                       if item["kind"] == "github" and item["target"].lower().rstrip("/") == github["pull"]), None)
        if source is None:
            raise ValueError("Attach this exact pull request as a GitHub source on the waiting ticket.")
        return {"source_id": source["id"], "project": projects.row_project(task), **github}
    change = wait.get("ticket_change")
    reference = change["ticket"] if change else wait.get("blocked_by")
    if reference is None:
        return None
    target = ledger.get_work_task(db, projects.resolve(db, reference))
    ledger.require_acyclic_wait(db, task["id"], target["id"])
    if target["state"] in ("done", "closed"):
        raise ValueError("The blocking ticket has finished. Record the available next step.")
    if not change and "blocked_by_step" not in wait and not wait.get("force_reason"):
        if guidance := ledger.done_wait_activity_guidance(db, target):
            if confirm_override:
                raise ledger.TransitionConfirmationRequired(guidance)
            raise ValueError(f"{guidance} Propose a new wait to request an override.")
    result = source_snapshot(target)
    if change:
        result["after_event"] = wait_changes.latest_event(db, target["id"])
    if (pos := wait.get("blocked_by_step")) is not None:
        step = next((row for row in ledger.checklist_rows(db, target["id"]) if row["position"] == pos), None)
        label = wait.get("blocked_by_step_label")
        if step is None or (label is not None and step["label"] != label) or step["checked"]:
            raise ValueError("The exact blocking checklist step changed or is already complete.")
        result["step"] = {"position": pos, "label": step["label"]}
    return result


def propose(db, task, actor, attempt_key, reviewer, wait, links, *, inferred_blocker=None):
    request_key = f"wait-review-request:{task['id']}:{attempt_key}"
    inputs = {"proposer": actor, "reviewer": reviewer, "wait": wait, "links": [list(link) for link in links]}
    if previous := setting(db, request_key):
        saved = attempt(db, task["id"], previous)
        if "submitted_wait" in saved:
            saved = {**saved, "wait": saved["submitted_wait"]}
        if any(saved[key] != value for key, value in inputs.items()):
            raise ValueError("This attempt key identifies a different proposed wait. Use a new key.")
        return previous
    if task["state"] not in ledger.TRANSITIONS["wait"][0]:
        raise ValueError("Open the current actionable ticket before proposing a wait.")
    if inferred_blocker:
        # The reviewer sees the exact ticket. Retries match the original input,
        # even if the dependency has since closed.
        inputs["submitted_wait"] = wait
        wait = {**wait, "blocked_by": inferred_blocker}
        del wait["external_actor"]
        wait.pop("recheck_at", None)
        inputs["wait"] = wait
    target = target_snapshot(db, task, wait, confirm_override=True)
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
        if "github_release" in saved["wait"]:
            raise ValueError("The release watch changed. Propose a new wait.")
        raise ValueError("The blocking ticket or checklist changed. Propose a new wait.")


def record_verdict(db, task, attempt_id, saved, actor, value, note, links):
    inputs = {"reviewer": actor, "verdict": value, "note": note, "links": [list(link) for link in links]}
    if previous := verdict(db, attempt_id):
        if any(previous[key] != content for key, content in inputs.items()):
            raise ValueError("This attempt already has a different verdict. Propose a new wait.")
        return previous["event_id"]
    require_current(db, task, attempt_id, saved)
    headline = f"Wait review recorded. Read the verdict with wait-verification {projects.row_reference(task)} --attempt-id {attempt_id}."
    event_id = ledger.record(db, task["id"], "log", actor, task["state"], headline,
                             None, [], {"wait_review": "verdict", "attempt_id": attempt_id})
    db.execute("INSERT INTO extension_notifications (event_id, recipient) VALUES (?, ?)",
               (event_id, saved["proposer"]))
    insert_setting(db, f"wait-review-verdict:{attempt_id}", {**inputs, "event_id": event_id})
    ledger.bump_revision(db, projects.row_project(task))
    return event_id


def verdict_guidance(result, attempt_id):
    if result["verdict"] == "pass":
        return f"Use wait with the exact proposed note and --wait-attempt {attempt_id}."
    if result["verdict"] == "narrow-trigger":
        correction = "Specify the exact event, actor and evidence that would let you resume."
    else:
        correction = "Do the available work first. Explain what still blocks progress before proposing another wait."
    return f"{correction} Use a new attempt key for a revised proposal. Reviewer: {result['note']}"


def committed(db, attempt_id):
    return setting(db, f"wait-review-committed:{attempt_id}")


def external_wait_proof(db, row, context):
    if not context.get("external_wait"):
        return None
    reviewed = context.get("reviewed_wait", {})
    attempt_id = reviewed.get("attempt_id")
    receipt = committed(db, attempt_id) if attempt_id else None
    if receipt and receipt["wait_event_id"] == row["event_id"]:
        return reviewed.get("verdict_event_id")
    return None


def commit(db, task, attempt_id, saved, actor, *, native_signed):
    if previous := committed(db, attempt_id):
        return previous
    require_current(db, task, attempt_id, saved)
    result = verdict(db, attempt_id)
    if result and result["verdict"] != "pass":
        raise ValueError(verdict_guidance(result, attempt_id))
    if result is None:
        raise ValueError("The independent reviewer must pass this exact attempt before Waiting.")
    wait = saved["wait"]
    context = {"reviewed_wait": {"attempt_id": attempt_id, "verdict_event_id": result["event_id"]}}
    github = "github" in wait or "github_release" in wait
    if github:
        # Older watchers interpret any unfamiliar github event as a merge.
        field = "github_release"
        if "github" in wait:
            field = "github_ci" if wait["github"]["event"] == "ci-result" else "github"
        context["external_wait"] = {"actor": "GitHub", field: saved["target"], "trigger": wait["trigger"]}
    on = "GitHub" if github else wait.get("external_actor")
    if "source_watch" in wait:
        target = saved["target"]
        on = target["provider"]
        context["external_wait"] = {"actor": on, "source_watch": target, "trigger": wait["trigger"]}
        if target["provider"] == "github" and target["event"] in ("merged", "ci-result"):
            field = "github_ci" if target["event"] == "ci-result" else "github"
            context["external_wait"][field] = dict(target, pull=target["url"])
    if change := wait.get("ticket_change"):
        target = saved["target"]
        on = target["ticket"]
        context.update(wait_kind="ticket-change", ticket_change_wait={
            "source_id": target["id"], "project": target["project"], "after_event": target["after_event"],
            "condition": change["condition"], **({"event": change["event"]} if "event" in change else {}),
        })
    args = Namespace(command="wait", id=task["id"], by=actor, note=wait["note"], on=on, automation=False,
                     blocked_by=wait.get("blocked_by"), blocked_by_step=wait.get("blocked_by_step"),
                     blocked_by_step_label=wait.get("blocked_by_step_label"),
                     force_delivery=False, force_reason=wait.get("force_reason"), recheck_at=wait.get("recheck_at"),
                     reviewed_external_wait=github or "external_actor" in wait or "source_watch" in wait,
                     reviewed_wait_context=context, signed_wake_recovery=native_signed)
    receipt = ledger.change_task(db, args, [tuple(link) for link in saved["links"]])
    current = ledger.get_work_task(db, task["id"])
    if change:
        wait_changes.register(db, saved["target"]["id"], task["id"], current["event_id"])
    saved_receipt = {"receipt": receipt, "attempt_id": attempt_id, "wait_event_id": current["event_id"]}
    if advisory := getattr(args, "relationship_advisory", None):
        saved_receipt["relationship_advisory"] = advisory
    if advisory := getattr(args, "completion_link_advisory", None):
        saved_receipt["completion_link_advisory"] = advisory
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


def release_github_wait(db, task, source_id, source_event, evidence, *, actor=None):
    """Return one current reviewed wait to Ready on a newly verified source event."""
    if task["state"] != "waiting" or not task["dri"] or evidence["at"] <= task["at"]:
        return
    wait = ledger.event_context(task).get("external_wait") or {}
    if target := wait.get("source_watch"):
        import tasks_source_watches
        if target["event"] != "merged":
            return tasks_source_watches.github_activity(db, task, target, source_id, evidence)
        try:
            if tasks_source_watches.snapshot(db, task, target) != target or not external_wait_proof(
                    db, task, ledger.event_context(task)):
                return
        except ValueError:
            return
    github = wait.get("github")
    project = projects.row_project(task)
    if not github or github["source_id"] != source_id or github["project"] != project or ring1.private(db, project):
        return
    kind = evidence["kind"]
    if kind == "deployed" or (github["event"] == "merged" and kind != "pull-merged"):
        return
    if github["event"] == "next-event":
        note = "GitHub reported activity on the linked pull request. Review it against the saved wait condition."
    else:
        note = "GitHub verified that the linked pull request merged. Start the next step."
    links = list(evidence["links"])
    if source_event is not None and (url := ledger.live_board_url(db)):
        links.append(("Verified GitHub activity", f"{url.rstrip('/')}/#event-{source_event}-log"))
    receipt = ({"source_event_id": source_event} if source_event is not None
               else {"provider_receipt": evidence["context"]["github_activity_id"]})
    if actor is None:
        from taskboard_server import watcher_identity
        actor = watcher_identity.resolve(db, project, "github-events")
        if not actor:
            return
    ledger.record_confirmed_blocker(db, task, actor, note, links, {"verified_github_wait": {
        **wait, **receipt, "event": kind, "provider_at": evidence["at"],
        "owner": task["dri"],
    }})
