#!/usr/bin/env python3
"""Require a recorded disposition when a free agent is offered Ready work."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from uuid import UUID, uuid4

from taskboard_client import SharedActionUnavailable, SharedBoard, SharedReadError
from taskboard_client.connection import BEFORE_DISPATCH, RAFT_BINDING_GUIDANCE, carrier_error, reply_json
from taskboard_client.raft_status import named_status
from taskboard_client.wake_text import (
    INBOX_DRAIN, STALLED_WORK_COMPACT_DISPOSITION, STALLED_WORK_DISPOSITION, stalled_wake_text,
)
from taskboard_cli.goal_wake import (
    GOAL_PROJECT, GoalWake, WakeScheduleStopped, reminder_title,
)
from taskboard_cli.shared import assert_actor, task_url


def runtime_observer(board, project, observe, emit, *, raft_source=False):
    run_id = str(uuid4())
    last_slot = None

    def record(status):
        nonlocal last_slot
        now = datetime.now(timezone.utc)
        slot = now.replace(second=0, microsecond=0)
        if last_slot is not None and slot <= last_slot:
            return
        last_slot = slot
        if raft_source:
            if not status:
                return
            state, label = status
            source = {"raft_status": label}
        else:
            state = {"working": "working", "idle": "idle", "stopped": "unavailable"}.get(status, "unknown")
            source = {}
        try:
            board.invoke("report-runtime-observation", {
                "project": project, "state": state,
                "observed_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                "run_id": run_id, **source,
            }, write=True, timeout=5)
        except RuntimeError:
            emit({"kind": "runtime-observation-unavailable", "at": observation_time()})

    def sample(handle):
        try:
            status = observe(handle)
        except RuntimeError:
            record(None)
            raise
        record(status)
        return status

    return sample


def watcher_reporter(board, project, *, stalled, goals, emit, checkout=None):
    root = checkout or Path(__file__).resolve().parents[4]
    fields = {"project": project, "stalled": str(stalled).lower(), "goals": str(goals).lower()}
    try:
        def git(*args):
            return subprocess.check_output(["git", "-C", str(root), *args], text=True,
                                           stderr=subprocess.DEVNULL, timeout=2).strip()

        if (root / ".git").exists() and not git("status", "--porcelain", "--untracked-files=no"):
            revision = git("rev-parse", "--verify", "HEAD")
            if re.fullmatch(r"[0-9a-f]{40}", revision):
                fields["revision"] = revision
    except (OSError, subprocess.SubprocessError):
        pass

    next_report = 0

    def report(state):
        nonlocal next_report
        now = monotonic()
        if state == "running" and now < next_report:
            return
        next_report = now + 600
        try:
            board.invoke("report-watcher-health", {**fields, "state": state}, write=True, timeout=5)
        except RuntimeError:
            emit({"kind": "watcher-health-unavailable", "at": observation_time()})

    return report


def current_ready_offer(task, actor, offer):
    return (task["key"], task["state"], task["dri"], task["event_id"]) == (
        offer["task"], "ready", actor, offer["ready_event"],
    )


def offer_work(board, actor, *, for_handler=False):
    ready = board.invoke("my-queue", {"scope": "all", "state": "ready", "order": "priority", "limit": 1})["items"]
    if ready:
        task = ready[0]
        if task["dri"] != actor or task["state"] != "ready":
            raise RuntimeError("The Ready queue returned work outside the signed-in agent's scope.")
        offer = {"kind": "task", "task": task["key"], "ready_event": task["event_id"],
                 **({"goal": True} if task.get("goal_kind") else {})}
        if for_handler:
            detail = board.invoke("task", {"id": offer["task"]})
            if not current_ready_offer(detail["task"], actor, offer):
                raise RuntimeError("The offer changed before pickup. Recheck the queue.")
            if prompt := detail.get("workflow_prompt"):
                offer["workflow_prompt"] = prompt
        return offer
    for review in board.pages("my-reviews"):
        if review["status"] == "planned":
            offer = {"kind": "review", "task": review["task_key"], "worker_run": f"W-{review['id']}"}
            if for_handler and (prompt := review.get("workflow_prompt")):
                offer["workflow_prompt"] = prompt
            return offer
    return None


def offer_stalled_work(board, actor, *, exclude_events=(), paused=(), acknowledged=None,
                       include_goals=True, prefer_goals=False, goal_project=None, occurrence_project=None):
    """Find an owned In progress event that can still use the agent's attention."""
    ordinary = None
    for queued in board.pages("my-queue", {"scope": "all", "state": "in_progress"}):
        if queued["dri"] != actor or queued["state"] != "in_progress":
            raise SharedReadError("The In progress queue returned work outside the signed-in agent's scope.",
                                  reason="queue-scope")

        is_goal = bool(queued.get("goal_kind"))
        if queued["key"] in paused or (is_goal and not include_goals) or (ordinary is not None and not is_goal):
            continue
        if occurrence_project and is_goal and queued["key"].startswith(f"{occurrence_project}-"):
            continue
        detail = board.invoke("task", {"id": queued["key"]})
        task = detail["task"]
        requires_disposition = acknowledged is not None and not is_goal
        acknowledged_event = (acknowledged or {}).get(queued["key"])
        if (task["dri"] != actor or task["state"] != "in_progress" or
                task["event_id"] == acknowledged_event or task["event_id"] in exclude_events):
            continue
        goal = detail.get("goal")
        if goal and goal.get("keep_exploring") and detail.get("routine_explore_paused"):
            continue
        if goal_project and task["key"].startswith(f"{goal_project}-") and goal and goal.get("keep_exploring"):
            continue
        if any(run["execution_state"] == "running" for run in detail["workers"]):
            continue

        kind = "in_progress"
        peer = task.get("peer_request")
        if peer and peer["phase"] == "in_progress":
            linked_review = peer.get("review_run_id")
            legacy = "review_run_id" not in peer
            if linked_review is not None or legacy:
                source = board.invoke("task", {"id": peer["source_key"]})
                if any(run["execution_state"] == "running" and run["role"] == "review" and run["worker"] == actor
                       and (legacy or run["id"] == linked_review) for run in source["workers"]):
                    continue
            kind = "request"

        offer = {"kind": kind, "task": task["key"], "task_id": task["id"], "event_id": task["event_id"],
                 **({"goal": True} if is_goal else {}),
                 **({"requires_disposition": True} if requires_disposition else {})}
        if is_goal or not prefer_goals:
            return offer
        ordinary = offer
    return ordinary


def review_run(detail, actor, offer):
    return next((run for run in detail["workers"]
                 if f"W-{run['id']}" == offer["worker_run"] and run["worker"] == actor), None)


def offer_reference(offer):
    return offer.get("worker_run") or f"{offer['task']} (Ready event {offer['ready_event']})"


def disposition(board, actor, offer):
    fields = {"id": offer["task"]}
    if offer["kind"] == "review":
        run = review_run(board.invoke("task", fields), actor, offer)
        if run and run["handle"] and run["started_at"]:
            return "started"
    deferred = f"Deferred Ready checkpoint for {offer_reference(offer)}."
    for event in board.pages("task-activity", fields):
        if event["id"] <= offer.get("ready_event", 0):
            break
        if event["actor"] != actor:
            continue
        if offer["kind"] == "task" and event["action"] == "start":
            return "started"
        if event["action"] == "log" and (event.get("headline") or event["note"]) == deferred and event.get("details"):
            return "deferred"
    return None


def agent_context(board, owner):
    context = board.invoke("context")
    actor = context["actor"]
    if actor["kind"] != "agent":
        raise ValueError("Use a verified Taskboard agent for the Ready checkpoint.")
    assert_actor(owner, actor)
    return context


def checkpoint(board, owner, handle_offer, *, idle_handoff=None):
    context = agent_context(board, owner)
    actor = context["actor"]
    offer = offer_work(board, actor["id"], for_handler=True)
    if offer is None:
        if idle_handoff is not None and raft_idle(actor["username"]):
            result = board.invoke("idle-goal-offer", {"handoff_id": str(idle_handoff)}, write=True)
            if goal := result["offer"]:
                offered = {"outcome": "goal-offered", "board": context["board"], **goal}
                if prompt := result.get("goal_review_prompt"):
                    offered["goal_review_prompt"] = prompt
                return offered
        return {"outcome": "empty"}

    handler_offer = {**offer, "board": context["board"]}
    offer.pop("workflow_prompt", None)
    decision = handle_offer(handler_offer)
    if decision == {"action": "take"}:
        if disposition(board, actor["id"], offer) != "started":
            raise RuntimeError("The offered work has no confirmed start. Read the ticket before retrying.")
        return {"outcome": "started", **offer}
    if not isinstance(decision, dict) or decision.keys() != {"action", "reason"} or decision["action"] != "defer":
        raise ValueError("Return a take decision or a defer decision with a concrete reason.")

    reason = decision["reason"]
    if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 400:
        raise ValueError("Give a concrete defer reason of up to 400 characters.")
    detail = board.invoke("task", {"id": offer["task"]})
    if offer["kind"] == "task":
        current = current_ready_offer(detail["task"], actor["id"], offer)
    else:
        run = review_run(detail, actor["id"], offer)
        current = run and run["status"] == "planned"
    if not current:
        raise RuntimeError("The offer changed before deferral. Recheck the queue.")

    reason = reason.strip()
    fields = {"id": offer["task"], "note": f"Deferred Ready checkpoint for {offer_reference(offer)}.",
              "details": reason}
    if offer["kind"] == "review" and detail["task"]["dri"] != actor["id"]:
        # The named reviewer explicitly deferred this offer and supplied its reason.
        fields.update(force=True, force_reason=reason)
    receipt = board.invoke("record-activity", fields, write=True)["receipt"]
    return {"outcome": "deferred", **offer, "receipt": receipt}


def run_handler(command, offer):
    try:
        result = subprocess.run(
            command, input=json.dumps(offer) + "\n", text=True, capture_output=True, timeout=90,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError("The offer handler did not respond. Check the ticket before retrying.") from error
    if result.returncode:
        raise RuntimeError("The offer handler failed. Check the ticket before retrying.")
    try:
        return json.loads(result.stdout)
    except ValueError as error:
        raise ValueError("The offer handler must return a JSON decision.") from error


MINIMUM_CONFIRMED_IDLE_SECONDS = 30


@dataclass(frozen=True)
class WatcherClock:
    """The wait function may advance a test clock or interrupt a poll on shutdown."""
    monotonic: Callable[[], float] = lambda: monotonic()
    wait: Callable[[float], object] = lambda seconds: sleep(seconds)
    timestamp: Callable[[], str] = lambda: observation_time()


def watch_idle(board, owner, is_idle, notify, duration, interval=10, idle_delay=0, *, clock=WatcherClock()):
    """Wait for an explicitly idle agent and deliver one deduplicated offer."""
    deadline = clock.monotonic() + duration
    context = agent_context(board, owner)
    return check_when_idle(context, is_idle, lambda: offer_work(board, context["actor"]["id"]),
                           notify, deadline, interval, idle_delay, clock=clock)


def check_when_idle(context, is_idle, lookup, notify, deadline, interval, idle_delay, *, delayed_lookup=None,
                    continue_after=None, shared_idle=False, stop_requested=None, clock=WatcherClock()):
    handle = context["actor"]["username"]
    if not handle:
        raise ValueError("The signed-in Taskboard agent has no verified Raft handle.")

    idle_since = None
    observed_idle = 0
    status_checks = 0

    def can_wake():
        nonlocal idle_since, observed_idle, status_checks
        if (stop_requested and stop_requested()) or clock.monotonic() >= deadline:
            return False
        status_checks += 1
        try:
            idle = is_idle(handle)
        except SharedReadError:
            raise
        except RuntimeError:
            idle = False
        now = clock.monotonic()
        if idle is not True:
            idle_since = None
            return False
        if idle_since is None:
            idle_since = now
        observed_idle = now - idle_since
        if stop_requested and stop_requested():
            return False
        if shared_idle:
            return now < deadline and observed_idle >= MINIMUM_CONFIRMED_IDLE_SECONDS
        return now < deadline and observed_idle > MINIMUM_CONFIRMED_IDLE_SECONDS and observed_idle >= idle_delay

    while clock.monotonic() < deadline:
        if stop_requested and stop_requested():
            return {"outcome": "stopped"}
        if can_wake():
            offer = lookup()
            if offer is None and delayed_lookup is not None:
                offer = delayed_lookup(observed_idle)
            if offer is not None:
                outcome = notify({**offer, "board": context["board"]}, can_wake)
                if outcome is not None:
                    result = {"outcome": outcome, **offer}
                    if shared_idle or idle_delay:
                        result.update(idle_seconds=round(observed_idle, 3), status_checks=status_checks)
                    if continue_after is None or not continue_after(result):
                        return result
        if stop_requested and stop_requested():
            return {"outcome": "stopped"}
        pause = deadline - clock.monotonic()
        if pause > 0:
            clock.wait(min(interval, pause))
    return {"outcome": "timed-out"}


def watch_two_pickups(board, owner, is_idle, notify, duration, interval=10, idle_delay=0, *, clock=WatcherClock()):
    """Verify each pickup before offering another ticket from the same process."""
    deadline = clock.monotonic() + duration
    context = agent_context(board, owner)
    actor = context["actor"]["id"]
    pickups = []
    for _ in range(2):
        offer = check_when_idle(context, is_idle, lambda: offer_work(board, actor),
                                notify, deadline, interval, idle_delay, clock=clock)
        if offer["outcome"] != "wake-requested":
            return {**offer, "pickups": pickups}

        while clock.monotonic() < deadline:
            recorded = disposition(board, actor, offer)
            if clock.monotonic() >= deadline:
                continue
            if recorded == "deferred":
                return {"outcome": "deferred", "offer": offer, "pickups": pickups}
            if recorded == "started":
                pickups.append(offer)
                break
            clock.wait(max(0, min(interval, deadline - clock.monotonic())))
        else:
            return {"outcome": "unconfirmed-start", "offer": offer, "pickups": pickups}

    return {"outcome": "two-pickups-confirmed", "pickups": pickups}


STALLED_IDLE_SECONDS = 2 * 60
LONG_FOLLOW_UP_IDLE_SECONDS = 30 * 60
FOLLOW_UP_POLL_SECONDS = 30
STALLED_READ = "stalled work"
GOAL_READ = "goal cues"
ASK_RECHECK_READ = "ask recheck"
INBOX_WAKE_READ = "Inbox wake"
MANAGED_RESTART = 75


class ReadyReadStopped(RuntimeError):
    def __init__(self, stage, reason):
        self.stage = stage
        self.reason = reason
        if reason == "raft-client-binding":
            self.guidance = RAFT_BINDING_GUIDANCE
        elif reason == "http-401":
            self.guidance = (
                "Sign in to the registered Tasks app and verify your session with `./tasks --shared context` before restarting."
            )
        else:
            self.guidance = "Verify the registered app, shared session, and queue access before restarting."

        super().__init__(f"Ready watcher stopped during {stage} read ({reason}). {self.guidance}")


def _match_goal_candidates(candidates, project_goals):
    """Match signed Inbox order to one fresh offer per project for this read only."""
    offers = {}
    for item in candidates:
        ticket = item.get("ticket") if isinstance(item, dict) else None
        if (not isinstance(ticket, str) or not re.fullmatch(r"[A-Z][A-Z0-9]*-[1-9][0-9]*", ticket)
                or not isinstance(item.get("key"), str)):
            raise SharedReadError("The signed Inbox wake returned an invalid goal candidate.", reason="queue-scope")
        project = ticket.rsplit("-", 1)[0]
        if project not in offers:
            watcher = project_goals(project)
            offers[project] = watcher, watcher.lookup()
        watcher, offer = offers[project]
        if offer and offer["task"] == ticket and offer["goal_key"] == item["key"]:
            return watcher, offer
    return None, None


class ReadyWatcher:
    """One repeat watcher. The host runs start on its own thread or executor."""

    def __init__(self, board, owner, is_idle, notify, emit, *, clock=None, stop_requested=None, **options):
        self._stop = Event()
        self._status = "new"
        self._run = partial(
            watch_ready_count, board, owner, is_idle, notify, emit,
            clock=clock or WatcherClock(wait=self._stop.wait),
            stop_requested=lambda: self._stop.is_set() or (stop_requested and stop_requested()),
            **options,
        )

    def start(self):
        if self._status != "new":
            raise RuntimeError("Create a new watcher to restart.")
        self._status = "running"
        try:
            self._run()
        except Exception:
            self._status = "failed"
            raise
        finally:
            if self._status == "running":
                self._status = "stopped"

    def stop(self):
        self._stop.set()

    def health(self):
        return {"status": self._status}


def watch_ready_count(board, owner, is_idle, notify, emit, interval=10,
                      idle_delay=MINIMUM_CONFIRMED_IDLE_SECONDS, *, observe_status=None,
                      notify_stalled=None, goal_state=None, notify_goal=None, notify_ask=None, notify_inbox=None,
                      report_health=None, measure_status=True, goal_occurrences=False, stop_requested=None,
                      goal_state_factory=None, clock=WatcherClock()):
    """Wake for new Ready work, then check recovery paths during Idle."""
    if stop_requested and stop_requested():
        return
    try:
        context = agent_context(board, owner)
    except SharedReadError as error:
        context = recover_ready_read(lambda: agent_context(board, owner), "startup context", error, emit, interval,
                                     stop_requested=stop_requested, clock=clock)
        if context is None:
            return
    actor = context["actor"]["id"]
    shared_idle = notify_inbox is not None and context.get("inbox_wake_cues") is True
    primary_project = GOAL_PROJECT if goal_state else (context.get("default_project") or GOAL_PROJECT)
    include_occurrences = goal_occurrences and context.get("goal_occurrence_cues") is True
    goal_options = {
        "include_timed": context.get("timed_goal_cues") is True,
        "for_wake": shared_idle,
        "include_occurrences": include_occurrences,
    }
    goal_wakes = {}

    def project_goals(project):
        if project not in goal_wakes:
            goal_wakes[project] = GoalWake.for_project(
                board, context["board"], actor, project, state_factory=goal_state_factory,
                path=goal_state if project == primary_project else None, **goal_options,
            )
        return goal_wakes[project]

    goal_wake = project_goals(primary_project) if notify_goal is not None else None
    selected_goal = goal_wake
    stalled_context = {}
    noticed_inbox = set()
    filters = {"scope": "all", "state": "ready", "limit": 100}
    noticed_ready_event = 0
    current = frozenset()
    noticed_stalled = set()
    next_stalled_attempt = {}
    noticed_workers = set()
    worker_wakes_available = notify_stalled is not None
    next_planned_check = next_stalled_check = 0
    long_idle = False
    stage = "eligible queue"
    recheck_filters = {flag: "true" for flag in ("timed_ask_rechecks", "feedback_rechecks")
                       if context.get(flag) is True}
    timed_kinds = ("team_answer", "question_evidence", "decision_evidence", "question_review", "decision_review")
    recheck_kinds = ("decision", "attention")
    if "timed_ask_rechecks" in recheck_filters:
        recheck_kinds += timed_kinds
    if "feedback_rechecks" in recheck_filters:
        recheck_kinds += ("feedback",)
    ask_wakes = notify_ask is not None and goal_wake is not None and context.get("ask_recheck_cues") is True

    def ask_offer():
        nonlocal stage
        stage = ASK_RECHECK_READ
        filters = {"scope": "all", **recheck_filters}
        try:
            ask = board.invoke("my-next", filters).get("ask_recheck")
        except SharedActionUnavailable as error:
            raise SharedReadError(str(error), reason="action-unavailable") from error
        if ask is None:
            return None
        if not isinstance(ask, dict) or not (
            isinstance(ask.get("ticket"), str) and re.fullmatch(r"[A-Z][A-Z0-9]*-[1-9][0-9]*", ask["ticket"])
            and ask.get("kind") in recheck_kinds
            and type(ask.get("request_id")) is int and ask["request_id"] > 0
            and isinstance(ask.get("remind_on"), str)
            and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)?", ask["remind_on"])
            and (ask["kind"] not in ("feedback", *timed_kinds) or ask["remind_on"].endswith("Z"))
            and ask.get("cue_key") == f"{ask['kind']}:{ask['request_id']}:{ask['remind_on']}"
        ):
            raise SharedReadError("The board returned an invalid ask recheck cue.", reason="queue-scope")
        return {field: ask[field] for field in ("ticket", "kind", "request_id", "remind_on", "cue_key")}

    def event_still_selected(snapshot, offer):
        if offer["kind"] not in ("feedback", *timed_kinds):
            return True
        recheck = snapshot.get("ask_recheck")
        return isinstance(recheck, dict) and recheck.get("cue_key") == offer["cue_key"]

    def ready_events(read_stage):
        nonlocal stage
        stage = read_stage
        ready = set()
        try:
            for task in board.pages("my-queue", filters):
                if task["dri"] != actor or task["state"] != "ready":
                    raise SharedReadError("The Ready queue returned work outside the signed-in agent's scope.",
                                          reason="queue-scope")
                ready.add(task["event_id"])
        except SharedActionUnavailable as error:
            raise SharedReadError(str(error), reason="action-unavailable") from error
        return frozenset(ready)

    def next_count():
        nonlocal current
        current = ready_events("eligible queue")
        if current and goal_wake is not None:
            goal_wake.state.observe_busy()
        if has_new_ready(current):
            return {"ready_count": len(current), "ready_event": max(current)}
        return None

    def has_new_ready(ready):
        return max(ready, default=0) > noticed_ready_event

    def notify_count(notice, can_wake):
        if observe_status is not None and measure_status:
            notice = {**notice, "owner": actor}
        outcome = notify(notice, lambda: ready_events("eligible queue") == current and can_wake())
        return None if outcome == "pending-ready-wake" else outcome

    def worker_offer(status, paused=()):
        nonlocal worker_wakes_available, stage
        if not worker_wakes_available:
            return None
        stage = STALLED_READ
        try:
            for run in board.pages("my-wake-workers", {"status": status}):
                check = run["check_event"] if status == "checkpoint" else None
                if run["task_key"] not in paused and (status, run["id"], check) not in noticed_workers:
                    return {"kind": "worker", "task": run["task_key"], "task_id": run["task_id"],
                            "worker_run": run["id"], "worker_status": status, "coordinator": bool(run["coordinator"]),
                            "check_event": check, "check_mode": run["check_mode"] if check else None}
        except SharedActionUnavailable:
            # A previous server still supports owned Ready work and stalled tickets.
            worker_wakes_available = False
        return None

    def defer_stalled(event_id):
        # Both a pending reminder and a new delivery give this event time for a disposition.
        next_stalled_attempt[event_id] = clock.monotonic() + STALLED_IDLE_SECONDS

    def stalled_outcome(offer, outcome, *, changed=False):
        if outcome == "pending-stalled-wake":
            defer_stalled(offer["event_id"])
            return None
        return "stalled-step-changed" if changed else outcome

    def stalled_offer():
        nonlocal stage
        stage = STALLED_READ
        try:
            paused = set()
            acknowledged = None
            if context.get("watcher_cue_pauses") is True:
                pauses = board.invoke("my-cue-pauses")
                acknowledged = pauses.get("acknowledged_stalled")
                # An in-progress goal also qualifies for automatic stalled recovery.
                paused = {item["ticket"] for item in pauses["items"] if item.get("kind") != "explore"}
            if long_idle and (offer := worker_offer("running", paused)):
                return offer
            now = clock.monotonic()
            for event, retry in list(next_stalled_attempt.items()):
                if retry <= now:
                    del next_stalled_attempt[event]
            goal_project = (
                goal_wake.state.project if goal_wake and context.get("goal_continuation_cues") is True else None
            )
            occurrence_filter = {}
            if goal_wake and goal_wake.include_occurrences:
                occurrence_filter["occurrence_project"] = goal_wake.state.project
            return offer_stalled_work(
                board, actor, exclude_events=noticed_stalled | next_stalled_attempt.keys(),
                paused=paused, acknowledged=acknowledged, include_goals=long_idle, prefer_goals=long_idle,
                goal_project=goal_project, **occurrence_filter,
            )
        except SharedActionUnavailable as error:
            raise SharedReadError(str(error), reason="action-unavailable") from error

    inbox_filters = {"scope": "all", **recheck_filters}
    if include_occurrences:
        inbox_filters["include_occurrences"] = "true"

    def signed_inbox_wake():
        nonlocal stage
        stage = INBOX_WAKE_READ
        try:
            return board.invoke("my-inbox-wake", inbox_filters)
        except SharedActionUnavailable as error:
            raise SharedReadError(str(error), reason="action-unavailable") from error

    def occurrence_inbox_goal(snapshot):
        nonlocal stage
        if snapshot.get("work") or snapshot.get("ask_recheck"):
            return None, None
        candidates = snapshot.get("goal_candidates")
        if not isinstance(candidates, list):
            raise SharedReadError("The signed Inbox wake returned invalid goal candidates.", reason="queue-scope")
        stage = GOAL_READ
        return _match_goal_candidates(candidates, project_goals)

    def next_inbox():
        nonlocal stage, selected_goal, stalled_context
        snapshot = signed_inbox_wake()
        stalled_context = snapshot.get("stalled_context") or {}
        if work := snapshot.get("work"):
            if goal_wake is not None:
                for goals in goal_wakes.values():
                    goals.state.observe_busy()
            event_id = work.get("source_event")
            kind = work.get("kind")
            if (type(event_id) is not int or event_id < 1 or not isinstance(kind, str)
                    or type(work.get("id")) is not int or not isinstance(work.get("key"), str)
                    or not re.fullmatch(r"[A-Z][A-Z0-9]*-[1-9][0-9]*", work["key"])):
                raise SharedReadError("The signed Inbox wake is missing its source event.", reason="queue-scope")
            if kind == "in_progress" and not work.get("goal") and notify_stalled is not None:
                if event_id in noticed_stalled or clock.monotonic() < next_stalled_attempt.get(event_id, 0):
                    return None
                return {"inbox_work": work, "event_id": event_id, "requires_disposition": True}
            return {"inbox_work": work} if (kind, event_id) not in noticed_inbox else None
        if snapshot.get("ask_recheck") and ask_wakes:
            offer = ask_offer()
            if (offer is not None and event_still_selected(snapshot, offer)
                    and goal_wake.state.ask_available(offer["cue_key"])):
                return offer
            return None
        if goal_wake is not None and include_occurrences:
            selected_goal, offer = occurrence_inbox_goal(snapshot)
            return offer
        if goal_wake is not None and (project := snapshot.get("goal_project")):
            if not isinstance(project, str) or not re.fullmatch(r"[A-Z][A-Z0-9]*", project):
                raise SharedReadError("The signed Inbox wake returned an invalid project.", reason="queue-scope")
            stage = GOAL_READ
            selected_goal = project_goals(project)
            offer = selected_goal.lookup()
            ticket = snapshot.get("goal_ticket")
            return offer if not ticket or (offer and offer["task"] == ticket) else None
        return None

    def next_follow_up(idle_seconds):
        nonlocal stage, next_planned_check, next_stalled_check, long_idle
        now = clock.monotonic()
        if worker_wakes_available and now >= next_planned_check:
            next_planned_check = now + FOLLOW_UP_POLL_SECONDS
            if offer := worker_offer("checkpoint"):
                return offer
            if not current and (offer := worker_offer("planned")):
                return offer
        if notify_stalled is not None and idle_seconds >= STALLED_IDLE_SECONDS and now >= next_stalled_check:
            next_stalled_check = now + FOLLOW_UP_POLL_SECONDS
            long_idle = idle_seconds >= LONG_FOLLOW_UP_IDLE_SECONDS
            if offer := stalled_offer():
                return offer
        if ask_wakes and not current and (offer := ask_offer()):
            if goal_wake.state.ask_available(offer["cue_key"]):
                return offer
            return None
        if goal_wake is not None and not current:
            stage = GOAL_READ
            return goal_wake.lookup()
        return None

    def notify_current(notice, can_wake):
        def with_context(offer):
            return {**offer, "stalled_context": stalled_context} if stalled_context else offer

        def context_matches(snapshot):
            return (snapshot.get("stalled_context") or {}) == stalled_context

        if "inbox_work" in notice:
            work = notice["inbox_work"]

            def still_selected():
                if not can_wake():
                    return False
                snapshot = signed_inbox_wake()
                return snapshot.get("work") == work and context_matches(snapshot) and can_wake()

            if notice.get("requires_disposition"):
                offer = {"kind": "in_progress", "task": work["key"], "task_id": work["id"],
                         "event_id": work["source_event"], "requires_disposition": True, "board": notice["board"]}
                return stalled_outcome(offer, notify_stalled(with_context(offer), still_selected))
            if work["kind"] == "worker_checkpoint" and notify_stalled is not None:
                return notify_stalled(with_context({
                    "kind": "worker", "task": work["key"], "task_id": work["id"], "board": notice["board"],
                    "worker_run": work["worker_run"], "worker_status": "checkpoint",
                    "check_event": work["source_event"], "check_mode": work["check_mode"],
                    "coordinator": work["coordinator"],
                }), still_selected)
            return notify_inbox(with_context(notice), still_selected)
        if "ready_count" in notice:
            return notify_count(notice, can_wake)
        if "cue_key" in notice:
            candidate = {key: value for key, value in notice.items() if key != "board"}

            reserved = False

            def recheck_still_selected():
                snapshot = signed_inbox_wake()
                return context_matches(snapshot) and event_still_selected(snapshot, candidate)

            def reserve_current_ask():
                nonlocal reserved
                # A second call follows a confirmed failed spawn.
                if reserved:
                    goal_wake.state.release_unstarted_ask(candidate["cue_key"])
                reserved = (can_wake() and ask_offer() == candidate
                            and (not shared_idle or recheck_still_selected())
                            and can_wake() and goal_wake.state.reserve_ask(candidate))
                return reserved

            def record_ask(reference):
                goal_wake.state.record_ask_wake(candidate["cue_key"], reference)
                emit({"kind": "ask-recheck-wake-requested", "owner": actor, "at": clock.timestamp(),
                      "ticket": candidate["ticket"], "cue_key": candidate["cue_key"], "reminder": reference})

            try:
                outcome = notify_ask(with_context(notice), reserve_current_ask, record_ask)
            except WakeScheduleStopped as error:
                if reserved and error.reason == "carrier-not-started":
                    goal_wake.state.release_unstarted_ask(candidate["cue_key"])
                raise
            if outcome == "already-queued":
                reserve_current_ask()
            return outcome
        if "goal_key" in notice:
            def goal_still_selected():
                if shared_idle:
                    selected = signed_inbox_wake()
                    if not context_matches(selected):
                        return False
                    if include_occurrences:
                        watcher, offer = occurrence_inbox_goal(selected)
                        if watcher is not selected_goal or offer != {
                            key: value for key, value in notice.items() if key != "board"
                        }:
                            return False
                    elif (selected.get("goal_project") != selected_goal.state.project
                          or selected.get("goal_ticket") not in (None, notice["task"])):
                        return False
                return can_wake()

            return selected_goal.notify(
                notice, goal_still_selected,
                lambda offer, check, record: notify_goal(with_context(offer), check, record),
            )

        changed = False

        def still_current():
            nonlocal changed
            if has_new_ready(ready_events("eligible queue")):
                return False
            if notice.get("worker_status") in ("planned", "checkpoint"):
                current_offer = worker_offer(notice["worker_status"])
            else:
                current_offer = stalled_offer()
            changed = current_offer is None or notice != {**current_offer, "board": context["board"]}
            return not changed and can_wake()

        outcome = notify_stalled(notice, still_current)
        return stalled_outcome(notice, outcome, changed=changed)

    def continue_after(result):
        if result["outcome"] != "wake-requested" or not result.get("requires_disposition"):
            return False
        defer_stalled(result["event_id"])
        emit(result)
        return True

    if observe_status is not None:
        def observed_status(handle):
            status = observe_status(handle)
            if status == "working":
                for goals in goal_wakes.values():
                    goals.state.observe_working()
            return status

        is_idle = measured_idle(
            observed_status, actor, lambda: ready_events("idle sample"), emit if measure_status else None, clock=clock,
        )
    if report_health and context.get("watcher_health_reports") is True:
        read_idle = is_idle

        def is_idle(username):
            report_health("running")
            return read_idle(username)

    while True:
        try:
            follow_up = next_follow_up if not shared_idle and (notify_stalled is not None or goal_wake) else None
            result = check_when_idle(
                context, is_idle, next_inbox if shared_idle else next_count, notify_current,
                float("inf"), interval, idle_delay, delayed_lookup=follow_up, continue_after=continue_after,
                shared_idle=shared_idle, stop_requested=stop_requested, clock=clock,
            )
        except SharedReadError as error:
            if stop_requested and stop_requested():
                return
            if stage == GOAL_READ:
                if error.reason == "action-unavailable":
                    emit({"kind": "goal-check-unavailable", "at": clock.timestamp(), "reason": error.reason})
                    goal_wake = None
                else:
                    recover_ready_read(selected_goal.lookup, stage, error, emit, interval, stop_requested=stop_requested, clock=clock)
            elif stage == INBOX_WAKE_READ:
                recover_ready_read(signed_inbox_wake, stage, error, emit, interval, stop_requested=stop_requested, clock=clock)
            elif stage == ASK_RECHECK_READ:
                recover_ready_read(ask_offer, stage, error, emit, interval, stop_requested=stop_requested, clock=clock)
            elif stage == STALLED_READ:
                recover_ready_read(stalled_offer, stage, error, emit, interval, stop_requested=stop_requested, clock=clock)
            else:
                recover_ready_read(lambda: ready_events(stage), stage, error, emit, interval, count_ready=True,
                                   stop_requested=stop_requested, clock=clock)
            continue
        if result["outcome"] == "stopped":
            return
        if result["outcome"] == "stalled-step-changed":
            continue
        if "ready_count" in result:
            noticed_ready_event = result["ready_event"]
        elif "worker_run" in result:
            noticed_workers.add((result["worker_status"], result["worker_run"], result["check_event"]))
        elif "goal_key" in result:
            result.update(at=clock.timestamp(), owner=actor, reminder=selected_goal.state.reminder(result))
        elif "inbox_work" in result:
            work = result["inbox_work"]
            if not result.get("requires_disposition"):
                noticed_inbox.add((work["kind"], work["source_event"]))
        elif "cue_key" not in result and not result.get("requires_disposition"):
            noticed_stalled.add(result["event_id"])
        emit(result)


def recover_ready_read(read, stage, error, emit, interval, *, count_ready=False, stop_requested=None,
                       clock=WatcherClock()):
    for attempt in range(1, 4):
        if not error.retryable:
            break
        delay = min(60, interval * 2 ** (attempt - 1))
        emit({"kind": "ready-read-retry", "at": clock.timestamp(), "stage": stage,
              "reason": error.reason, "attempt": attempt, "retry_in_seconds": delay})
        clock.wait(delay)
        if stop_requested and stop_requested():
            return None
        try:
            result = read()
        except SharedReadError as failure:
            error = failure
        else:
            event = {"kind": "ready-read-recovered", "at": clock.timestamp(), "stage": stage}
            if count_ready:
                event["ready_count"] = len(result)
            emit(event)
            return result
    if stop_requested and stop_requested():
        return None
    stopped = {"kind": "ready-read-stopped", "at": clock.timestamp(), "stage": stage,
               "reason": error.reason, "retryable": error.retryable}
    if error.carrier is not None:
        stopped["carrier"] = error.carrier
    emit(stopped)
    raise ReadyReadStopped(stage, error.reason) from None


def observation_time():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def measured_idle(get_status, owner, ready_events, emit, *, clock=WatcherClock()):
    previous = None

    def is_idle(handle):
        nonlocal previous
        try:
            status = get_status(handle)
        except RuntimeError:
            status = "unavailable"
        if emit is not None and status != previous:
            event = {"kind": "status", "owner": owner, "at": clock.timestamp(), "status": status}
            if status == "idle":
                try:
                    event["ready_count"] = len(ready_events())
                    event["ready_observed_at"] = clock.timestamp()
                except SharedReadError:
                    emit({**event, "ready_count": None})
                    previous = status
                    raise
                except RuntimeError:
                    event["ready_count"] = None
            emit(event)
            previous = status
        return status == "idle"

    return is_idle


class RaftCommandError(RuntimeError):
    def __init__(self, command, reason):
        self.reason = reason
        super().__init__(f"The Raft {command} command failed ({reason}).")


def raft_cli(*args):
    command = " ".join(args[:2])
    try:
        result = subprocess.run(
            ["raft", *args], text=True, capture_output=True, timeout=20,
        )
    except OSError as error:
        reason = "carrier-not-started" if error.filename == "raft" else "carrier-no-reply"
        raise RaftCommandError(command, reason) from None
    except subprocess.TimeoutExpired:
        raise RaftCommandError(command, "carrier-timeout") from None
    if result.returncode:
        _, code = carrier_error(result, reply_json(result.stdout))
        reason = "carrier-rejected" if code in BEFORE_DISPATCH else "carrier-no-reply"
        raise RaftCommandError(command, reason)
    return result.stdout


def raft_status_line(handle):
    info = raft_cli("user", "info", f"@{handle}", "--limit", "1")
    return named_status(info, handle)


def raft_runtime_status(handle):
    status = raft_status_line(handle)
    if status == "Status: stopped":
        return "offline", "stopped"
    match = re.fullmatch(r"Status: ((?:active|inactive|stopped); (online|thinking|working|error|offline))(?:: (.*))?",
                         status or "")
    if match is None:
        return None
    label, activity, detail = match.groups()
    if activity == "online" and detail == "Idle":
        label += ": Idle"
    return activity, label


def raft_status(handle):
    status = raft_status_line(handle)
    if status == "Status: active; online: Idle":
        return "idle"
    if status and status.startswith("Status: active; working"):
        return "working"
    if status and re.match(r"Status: (?:active; )?stopped\b", status, flags=re.IGNORECASE):
        return "stopped"
    return "unavailable"


def raft_idle(handle):
    return raft_status(handle) == "idle"


RAFT_REMINDER_TITLE_LIMIT = 500
_RECHECK_INBOX = "Recheck signed Inbox for the next eligible item. Continue an offered Keep exploring goal."


def raft_wake(offer, channel, message_id, can_wake):
    ref = offer_reference(offer)
    ticket = offer["task"]
    identity = f"Taskboard Ready checkpoint for {ref}."
    previous = f"{identity} Check the ticket and record a start or concrete deferral."
    if offer.get("worker_run"):
        outcome = f"Finish the assigned review for {ticket} or record the blocker and next check."
    elif offer.get("goal"):
        outcome = f"Record one concrete outcome on {ticket} and follow the goal’s saved mode."
    else:
        outcome = f"Finish {ticket} or record the blocker and who can act or when to recheck."
    return wake_with_title(f"{identity} Check signed Inbox first. {outcome} {_RECHECK_INBOX}", channel, message_id, can_wake,
                           previous_title=previous, cue=offer["kind"])


def raft_ready_count(notice, channel, message_id, can_wake, *, record_wake=None):
    count = notice["ready_count"]
    noun = "ticket" if count == 1 else "tickets"
    title = (
        f"You have {count} Ready {noun}. Finish the highest-priority ticket offered by signed Inbox, "
        "or record the blocker and who can act or when to recheck. "
        "Recheck Inbox. For a goal, record one outcome and follow its saved mode."
    )
    event = notice.get("ready_event")
    if event is None:
        previous = (f"You have {count} Ready {noun}. Check signed Taskboard Inbox and take the next eligible item. "
                    "When work and reviews clear, follow the offered goal’s saved exploration mode.")
        return wake_with_title(title, channel, message_id, can_wake, status="scheduled", record_wake=record_wake,
                               previous_title=previous, cue="Ready")
    title += f" [Taskboard Ready through event {event}]"
    return wake_with_title(title, channel, message_id, can_wake, record_wake=record_wake, ready_event=event,
                           cue="Ready", cue_identity=str(event))


def raft_inbox_wake(notice, channel, message_id, can_wake, *, record_wake=None):
    work = notice["inbox_work"]
    if work["kind"] == "review":
        return raft_stalled_work({
            "kind": "worker", "task": work["key"], "task_id": work["id"], "board": notice["board"],
            "worker_run": work["source_event"], "worker_status": "planned",
        }, channel, message_id, can_wake, record_wake=record_wake)
    action = {
        "ready": "Finish the offered ticket",
        "shared_ready": "Take the offered shared ticket",
        "review": "Finish the offered review",
        "report": "Review the worker report",
        "request": "Handle the offered request",
        "decision": "Handle the offered decision",
        "resolved-wait": "Confirm the resolved blocker",
        "wait-review": "Review the waiting ticket for an actionable step",
    }.get(work["kind"], "Advance the offered item")
    event = work["source_event"]
    ready_event = event if work["kind"] == "ready" else None
    marker = (f"Taskboard Ready through event {event}" if ready_event
              else f"Taskboard Inbox {work['kind']} {event}")
    url = task_url(notice["board"], {"key": work["key"], "id": work["id"]})
    title = (f"{action} on {work['key']}. Open {url}. Check signed Inbox with ./tasks --shared next --wake. "
             f"Finish it or record the blocker and who can act or when to recheck. {_RECHECK_INBOX} [{marker}]")
    return wake_with_title(title, channel, message_id, can_wake, cue=work["kind"], ready_event=ready_event,
                           cue_identity=f"{work['key']}:{event}", record_wake=record_wake, document_url=url,
                           stalled_context=notice.get("stalled_context"))


def raft_ask_recheck(offer, channel, message_id, can_wake, *, record_wake=None):
    guidance = "Read signed Inbox, record the outcome or real blocker, then recheck Inbox."
    cue, url = "ask recheck", None
    if offer["kind"] == "feedback":
        cue = "feedback recheck"
        url = f"{offer['board']}#event-{offer['request_id']}-log"
        title = (f"Feedback recheck due for {offer['ticket']}. Open {url}. {guidance} "
                 f"[Taskboard feedback {offer['cue_key']}]")
    elif offer["kind"] in ("question_review", "decision_review"):
        title = (f"Unanswered request review due for {offer['ticket']}. {guidance} "
                 f"[Taskboard ask {offer['cue_key']}]")
    elif offer["kind"] in ("question_evidence", "decision_evidence"):
        title = (f"Linked request evidence changed for {offer['ticket']}. {guidance} "
                 f"[Taskboard ask {offer['cue_key']}]")
    elif offer["kind"] == "team_answer":
        url = f"{offer['board']}#event-{offer['request_id']}-log"
        title = (f"Team Ask answered for {offer['ticket']}. Open {url}. {guidance} "
                 f"[Taskboard ask {offer['cue_key']}]")
    else:
        title = (f"Finish the due Taskboard ask recheck for {offer['ticket']}. {guidance} "
                 f"[Taskboard ask {offer['cue_key']}]")
    return wake_with_title(title, channel, message_id, can_wake, record_wake=record_wake,
                           cue=cue, cue_identity=offer["cue_key"], document_url=url,
                           stalled_context=offer.get("stalled_context"))


def raft_stalled_work(offer, channel, message_id, can_wake, *, record_wake=None):
    url = task_url(offer["board"], {"key": offer["task"], "id": offer["task_id"]})
    if "worker_run" in offer:
        run = f"W-{offer['worker_run']}"
        ticket = offer["task"]
        if offer["worker_status"] == "planned":
            previous = "Start the assigned review or record the blocker."
            instruction = f"Finish the assigned review for {ticket} and return the verdict, or record the blocker and next check."
        elif offer.get("check_mode") == "report":
            previous = "A signed report is ready. Read it and record what you applied."
            instruction = "Read and collect the signed report. Record what you applied or what blocks collection."
        elif offer["coordinator"]:
            previous = "Check the existing run handle. Collect the result or record the next step."
            instruction = "Check the existing run handle. Collect the result or record what blocks it and when to recheck."
        else:
            previous = "Check your existing run. Continue or report the blocker."
            instruction = "Finish the assigned work on your existing run and report the result or blocker."
        checkpoint = f" (check {offer['check_event']})" if offer.get("check_event") else ""
        identity = f"Taskboard {offer['worker_status']} worker {run}{checkpoint} on {ticket}. Open {url}."
        title = f"{identity} {instruction} {_RECHECK_INBOX}"
        return wake_with_title(title, channel, message_id, can_wake, record_wake=record_wake,
                               previous_title=f"{identity} {previous}", cue="worker",
                               cue_identity=f"{ticket}:{run}:{offer.get('check_event') or 0}", document_url=url,
                               stalled_context=offer.get("stalled_context"))
    else:
        ticket = offer["task"]
        event = offer["event_id"]
        identity = f"Taskboard idle follow-up for {ticket} (event {event}). "
        outcome = ("Record an outcome and follow the goal’s saved mode." if offer.get("goal")
                   else "Finish or record the blocker and next check.")
        inbox = "signed Inbox with ./tasks --shared next --wake."
        controls = ""
        if offer.get("requires_disposition"):
            controls = f" Acknowledge: ./tasks --shared cue-ack {ticket} {event}, or park."

        def reminder(pause):
            action = f"{identity}Check {inbox} {outcome}{controls} {pause}"
            title = f"{action} Open {url}."
            if len(title) <= RAFT_REMINDER_TITLE_LIMIT:
                return title
            board = sha256(offer["board"].encode()).hexdigest()[:12]
            return f"{action} Board {board}."

        # Each wording makes its own length decision before the document URL is shortened.
        command = f"./tasks --shared cue-pause {ticket} stalled"
        previous = reminder(f"Pause: {command} --minutes N --reason REASON.")
        title = reminder(f"Still working until: {command} --event {event} --minutes 5 --reason REASON.")
        return wake_with_title(title, channel, message_id, can_wake, record_wake=record_wake, previous_title=previous,
                               title_prefix=f"{identity}Open {url} ",
                               retry_outstanding=offer.get("requires_disposition", False), cue="stalled",
                               cue_identity=f"{ticket}:{event}", document_url=url, stalled_context=offer.get("stalled_context"))


def recover_schedule_receipt(title, channel, previous):
    try:
        reminders = raft_cli("reminder", "list", "--status", "scheduled,fired")
    except RaftCommandError:
        return None
    old_ids = {line.split(maxsplit=1)[0] for line in previous.splitlines() if line.startswith("#")}
    suffix = f' "{title}" ref={channel}'
    for line in reminders.splitlines():
        if not line.endswith(suffix):
            continue
        match = re.match(r"^(#[0-9a-f-]{8,36}) \[(?:scheduled|fired)\] ", line)
        if match and match[1] not in old_ids:
            return match[1]
    return None


def without_stalled_context(text):
    # Scheduled reminders can still carry the wording from before the upgrade.
    disposition = "|".join(map(re.escape, (
        STALLED_WORK_DISPOSITION,
        STALLED_WORK_COMPACT_DISPOSITION,
        "Check the owner and next runnable step. Resume or route runnable work, wait on a named prerequisite with "
        "clearing evidence, or Park with a reason and revisit time.",
        "Resume actionable work or Park it with a reason and revisit time.",
        "Resume or Park with a reason and revisit.",
    )))
    return re.sub(rf" Stalled In progress: [^.]+\. (?:{disposition})", "", text)


def _wake_title_options(body, document_url):
    short_prompt = "Take the next actionable Inbox item and repeat until none remain."
    options = [(body, INBOX_DRAIN), (body, short_prompt)]
    if document_url:
        board = sha256(document_url.encode()).hexdigest()[:12]
        compact_body = body.replace(f"Open {document_url}.", f"Board {board}.")
        compact_body = compact_body.replace(f", then open {document_url}", f" (board {board})")
        options.append((compact_body, short_prompt))
    text, prompt = options[-1]
    compact_body = (text.replace(f" {_RECHECK_INBOX}", "")
                    .replace("Check signed Inbox with ./tasks --shared next --wake.", "Use ./tasks --shared next --wake.")
                    .replace(" Finish or record the blocker and next check.", ""))
    return options, (compact_body, prompt)


def wake_with_title(title, channel, message_id, can_wake, status="scheduled,fired", *, record_wake=None, ready_event=None,
                    title_prefix=None, retry_outstanding=False, previous_title=None, cue=None, cue_identity=None,
                    document_url=None, stalled_context=None):
    if not title.strip() or any(ch in title for ch in "\r\n\0"):
        raise WakeScheduleStopped(cue or "recovery", "carrier-rejected", cue_identity)
    matching_titles = {title, previous_title} - {None}
    if cue is not None:
        # Keep the trailing receipt marker in place for Ready and goal deduplication.
        body, separator, marker = title.rpartition(" [") if title.endswith("]") else (title, "", "")
        options, (compact_body, prompt) = _wake_title_options(body, document_url)
        if cue == "stalled":
            if previous_title:
                prior, compact_prior = _wake_title_options(previous_title, document_url)
                matching_titles.update(f"{value} {suffix}" for value, suffix in (*prior, compact_prior))
            compact_body = compact_body.replace(" Acknowledge: ", " ").replace(", or park.", ".")
        compact = (compact_body, prompt)
        matching_titles.update(f"{text} {prompt}{separator}{marker}" for text, prompt in (*options, compact))
        if stalled_context:
            options.append(compact)
        contexts = (stalled_wake_text(stalled_context), stalled_wake_text(stalled_context, compact=True))
        candidates = (f"{text} {prompt}{' ' + context if context else ''}{separator}{marker}"
                      for text, prompt in options for context in contexts)
        title = next((candidate for candidate in candidates if len(candidate) <= RAFT_REMINDER_TITLE_LIMIT), title)
    if len(title) > RAFT_REMINDER_TITLE_LIMIT:
        raise WakeScheduleStopped(cue or "recovery", "carrier-rejected", cue_identity)
    reminders = raft_cli("reminder", "list", "--status", status)
    fired = None
    for line in reminders.splitlines():
        if not line.startswith("#"):
            continue
        previous = without_stalled_context(line)
        if (any(f' "{candidate}" ref=' in previous for candidate in matching_titles)
                or (title_prefix and f' "{title_prefix}' in line)):
            if not retry_outstanding:
                return "already-queued"
            if " [scheduled] " in line:
                return "pending-stalled-wake"
            if match := re.match(r"^#([0-9a-f-]+) \[fired\].*? fired_at=(\S+)", line):
                candidate = (match[2], match[1])
                if fired is None or candidate > fired:
                    fired = candidate
            elif " [fired] " in line:
                return "pending-stalled-wake"
        if ready_event is not None:
            mark = re.search(r' \[Taskboard Ready through event (\d+)\]" ref=(\S+)$', line)
            if mark and mark[2] == channel:
                if int(mark[1]) >= ready_event:
                    return "already-queued"
                if " [scheduled] " in line:
                    return "pending-ready-wake"
    if fired:
        _, reminder = fired
        inbox = raft_cli("inbox", "read", "--target", f"reminder:{reminder}")
        if not inbox.startswith(f"Nothing unread on reminder:{reminder}."):
            return "pending-stalled-wake"
    if not can_wake():
        return None
    args = ("reminder", "schedule", "--title", title, "--delay-seconds", "1",
            "--channel", channel, "--message-id", message_id)
    try:
        try:
            receipt = raft_cli(*args)
        except RaftCommandError as error:
            # Only a failed spawn proves the command never reached Raft and is safe to retry.
            if not cue or error.reason != "carrier-not-started":
                raise
            if not can_wake():
                return None
            receipt = raft_cli(*args)
        match = re.search(r"^Reminder scheduled: (#[0-9a-f-]{8,36})\s", receipt, flags=re.MULTILINE)
        reference = match[1] if match else None
    except RaftCommandError as error:
        if not cue:
            raise
        reference = None
        if error.reason in ("carrier-timeout", "carrier-no-reply") and status == "scheduled,fired":
            reference = recover_schedule_receipt(title, channel, reminders)
        if reference is None:
            raise WakeScheduleStopped(cue, error.reason, cue_identity) from None
    if record_wake is not None:
        record_wake(reference)
    return "wake-requested"


def recovery_wake(owner, channel, message_id, error, emit):
    if isinstance(error, ReadyReadStopped):
        title = f"Taskboard Ready watcher stopped during {error.stage} ({error.reason}). Check its Raft job log. {error.guidance}"
    elif isinstance(error, WakeScheduleStopped):
        title = (f"Taskboard watcher stopped scheduling a {error.cue} reminder ({error.reason}). "
                 "Check signed Inbox and the Raft job log before restarting.")
    else:
        title = "Taskboard Ready watcher stopped on a checker error. Check its Raft job log and verify the signed queue before restarting."
    event = {"kind": "ready-recovery-wake", "at": observation_time()}
    owner_verified = False
    try:
        reply = json.loads(raft_cli("auth", "whoami"))
        data = reply["data"]
        agent = data["agent"]
        actor_id = data["agentId"]
        names = (agent["name"], actor_id, f"raft:agent:{actor_id}")
        if (reply.get("ok") is True and data.get("serverConfirmed") is True and actor_id
                and agent.get("id") == actor_id
                and owner.removeprefix("@").casefold() in {name.casefold() for name in names if isinstance(name, str)}):
            owner_verified = True
            event["outcome"] = wake_with_title(title, channel, message_id, lambda: True, status="scheduled")
        else:
            event["outcome"] = "owner-unconfirmed"
    except (KeyError, TypeError, AttributeError, RuntimeError, ValueError):
        event["outcome"] = "wake-failed"
    emit(event)
    return owner_verified and event["outcome"] == "wake-failed"


def main(*, managed_child=False, stop_requested=None, auto_recover=False):
    duration = 300
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Put --follow-checked before watcher flags to follow checked releases in managed repeat mode.",
    )
    parser.add_argument("--by", required=True, help="Expected signed-in Taskboard agent.")
    parser.add_argument("--watch-idle", action="store_true", help="Request one Raft wake when the agent becomes idle.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--two-pickups", action="store_true", help="In watcher mode, verify up to two successive starts.")
    mode.add_argument("--repeat", action="store_true", help="Stay armed and wake for the next signed Inbox item.")
    parser.add_argument("--measure", action="store_true", help="Emit sampled status and wake receipts in repeat mode.")
    parser.add_argument("--wake-stalled", action="store_true", help="Compatibility option. Stalled cues are enabled in repeat mode.")
    parser.add_argument("--goal-state", type=Path, help="Reuse an existing private Project T cue state file instead of the default.")
    parser.add_argument("--goal-occurrences", action="store_true",
                        help="Pilot separate Explore and Review cues on a board that supports them.")
    parser.add_argument("--report-runtime", metavar="PROJECT", help="Opt in to signed runtime samples for this project.")
    parser.add_argument("--report-status", metavar="PROJECT", help="Report redacted watcher health to this project.")
    parser.add_argument(
        "--idle-delay-seconds", type=int,
        help="Set a longer delay on older boards. Shared Inbox wakes use a 30-second Idle gate.",
    )
    parser.add_argument("--idle-handoff", type=UUID, help="Stable runner UUID for an explicit idle goal offer.")
    parser.add_argument("--channel", help="Raft conversation anchoring the watcher.")
    parser.add_argument("--message-id", help="Raft message anchoring the watcher.")
    parser.add_argument("handler", nargs=argparse.REMAINDER, help="Command for the runner's offer handler.")
    args = parser.parse_args()
    command = args.handler[1:] if args.handler[:1] == ["--"] else args.handler
    if managed_child and not (args.watch_idle and args.repeat):
        parser.error("Use --restart-once with --watch-idle --repeat.")
    if args.measure and not (args.watch_idle and args.repeat):
        parser.error("Use --measure only with --watch-idle --repeat.")
    if args.wake_stalled and not (args.watch_idle and args.repeat):
        parser.error("Use --wake-stalled only with --watch-idle --repeat.")
    if args.goal_state and not (args.watch_idle and args.repeat):
        parser.error("Use --goal-state only with --watch-idle --repeat.")
    if args.goal_occurrences and not (args.watch_idle and args.repeat):
        parser.error("Use --goal-occurrences with --watch-idle --repeat.")
    if args.report_runtime and not (args.watch_idle and args.repeat):
        parser.error("Use --report-runtime only with --watch-idle --repeat.")
    if args.report_status and not (args.watch_idle and args.repeat):
        parser.error("Use --report-status only with --watch-idle --repeat.")
    if args.watch_idle:
        if command or not args.channel or not args.message_id or args.idle_handoff:
            parser.error("Use --channel and --message-id for the watcher, without a handler.")
        if args.idle_delay_seconds is not None and not 0 <= args.idle_delay_seconds < duration:
            parser.error(f"The idle delay must be between 0 and {duration - 1} seconds.")
    elif not command or args.channel or args.message_id or args.two_pickups or args.repeat or args.idle_delay_seconds:
        parser.error("Supply the runner's offer handler after --.")
    try:
        board = SharedBoard(os.environ.get("TASKS_RAFT_SERVICE", "tasks-board"))
        if args.watch_idle:
            if args.repeat:
                def emit(event):
                    print(json.dumps(event), flush=True)

                def notify_count(notice, can_wake):
                    def record_wake(reference):
                        emit({
                            "kind": "wake-requested", "owner": notice["owner"], "at": observation_time(),
                            "ready_count": notice["ready_count"], "source_event": notice["ready_event"], "reminder": reference,
                        })

                    return raft_ready_count(
                        notice, args.channel, args.message_id, can_wake,
                        record_wake=record_wake if args.measure else None,
                    )

                def notify_inbox(notice, can_wake):
                    work = notice["inbox_work"]

                    def record_wake(reference):
                        emit({
                            "kind": "inbox-wake-requested", "owner": args.by, "at": observation_time(),
                            "ticket": work["key"], "cue": work["kind"], "source_event": work["source_event"],
                            "reminder": reference,
                        })

                    return raft_inbox_wake(notice, args.channel, args.message_id, can_wake, record_wake=record_wake)

                def notify_stalled(offer, can_wake):
                    def record_wake(reference):
                        emit({
                            "kind": "stalled-wake-requested", "owner": args.by, "at": observation_time(),
                            "task": offer["task"], "source_event": offer.get("check_event") or offer.get("event_id"),
                            "worker_run": offer.get("worker_run"), "reminder": reference,
                        })

                    return raft_stalled_work(offer, args.channel, args.message_id, can_wake, record_wake=record_wake)

                def notify_goal(offer, can_wake, record_wake):
                    ticket = offer["task"]
                    url = task_url(offer["board"], {"key": ticket, "id": int(ticket.rsplit("-", 1)[1])})
                    return wake_with_title(reminder_title(offer), args.channel, args.message_id, can_wake,
                                           record_wake=record_wake, previous_title=reminder_title(offer, legacy=True),
                                           cue="goal", cue_identity=offer["goal_key"], document_url=url,
                                           stalled_context=offer.get("stalled_context"))

                def notify_ask(offer, can_wake, record_wake):
                    return raft_ask_recheck(offer, args.channel, args.message_id, can_wake, record_wake=record_wake)

                health = watcher_reporter(board, args.report_status, stalled=True, goals=True,
                                          emit=emit) if args.report_status else None
                observe = raft_status
                if args.report_runtime:
                    observe = runtime_observer(board, args.report_runtime, observe, emit)

                try:
                    ReadyWatcher(
                        board, args.by, raft_idle, notify_count, emit, clock=WatcherClock(),
                        idle_delay=(MINIMUM_CONFIRMED_IDLE_SECONDS if args.idle_delay_seconds is None
                                    else args.idle_delay_seconds),
                        observe_status=observe, measure_status=args.measure, stop_requested=stop_requested,
                        notify_stalled=notify_stalled,
                        goal_state=args.goal_state, notify_goal=notify_goal, notify_ask=notify_ask,
                        notify_inbox=notify_inbox,
                        report_health=health, goal_occurrences=args.goal_occurrences,
                    ).start()
                except (KeyError, RuntimeError, ValueError) as error:
                    if isinstance(error, WakeScheduleStopped):
                        emit({"kind": "watcher-schedule-stopped", "at": observation_time(),
                              "cue": error.cue, "identity": error.identity, "reason": error.reason})
                    if stop_requested and stop_requested():
                        return 0
                    if health and not (isinstance(error, ReadyReadStopped) and error.reason == "interrupted"):
                        health("exited")
                    # SharedBoard preserves an interrupted signed read as a read error.
                    if not (isinstance(error, ReadyReadStopped) and error.reason == "interrupted"):
                        alert_failed = recovery_wake(args.by, args.channel, args.message_id, error, emit)
                        restartable = (
                            isinstance(error, ReadyReadStopped)
                            and error.reason == "carrier-no-reply" and (auto_recover or error.stage == STALLED_READ)
                        ) or (isinstance(error, WakeScheduleStopped) and error.reason == "carrier-not-started")
                        if managed_child and restartable and (alert_failed or auto_recover):
                            print(f"ready checkpoint: {error}", file=sys.stderr)
                            return MANAGED_RESTART
                    raise
                if health and stop_requested and stop_requested():
                    health("exited")
                return 0
            else:
                watch = watch_two_pickups if args.two_pickups else watch_idle
                result = watch(
                    board, args.by, raft_idle,
                    lambda offer, can_wake: raft_wake(offer, args.channel, args.message_id, can_wake),
                    duration=duration, idle_delay=args.idle_delay_seconds or 0,
                )
        else:
            result = checkpoint(board, args.by, lambda offer: run_handler(command, offer), idle_handoff=args.idle_handoff)
        print(json.dumps(result))
    except (KeyError, RuntimeError, ValueError) as error:
        print(f"ready checkpoint: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
