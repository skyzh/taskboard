"""Build the public demo workflow from a disposable, signed Taskboard ledger."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from itertools import count
from unittest.mock import patch
from uuid import UUID

from checkout import ROOT, add_packages, add_tests

add_packages("client", "cli", "server")
add_tests()

import tasks_core as ledger  # noqa: E402
from tasks_goal_outcomes import record_due  # noqa: E402
from tasks_projects import resolve  # noqa: E402
from tasks_storage import open_sqlite, write  # noqa: E402
import test_tasks_service as fixture  # noqa: E402


PREFIX = "FLOW"
PROJECT = {"prefix": PREFIX, "title": "FLOW · Development workflow fixture"}
OUTPUT = ROOT / "web/demo/src/workflow.json"
PUBLIC_PULL = "https://github.com/skyzh/taskboard/pull/234"
FIRST_EVENT = datetime(2026, 11, 24, 5, 40, tzinfo=timezone.utc)


def public_data(value):
    """Remove the disposable board origin from internal links."""
    if isinstance(value, dict):
        return {key: public_data(item) for key, item in value.items()}
    if isinstance(value, list):
        return [public_data(item) for item in value]
    if isinstance(value, str):
        return value.removeprefix(fixture.ORIGIN + fixture.BASE + "/").replace("Avery", "Beacon").replace("avery", "beacon")
    return value


class Workflow:
    def __init__(self, board, app):
        self.board = board
        self.author, self.author_id = board.login(app, "Avery")
        self.reviewer, self.reviewer_id = board.login(app, "Blake")
        self.human, self.human_id = board.login(app, "Sam")
        board.cli("register-project", PREFIX, PROJECT["title"], "--dri", self.author_id)
        # Preserve the published PR #234 replay's first five Activity anchors.
        for number in range(1, 6):
            self.add(f"Reserved demo event {number}", "Reserve the historical walkthrough anchor.", project="T")

    def add(self, title, step, *, project=PREFIX, brief=None, client=None):
        fields = {"project": project, "title": title, "step": step}
        if brief is not None:
            fields["brief"] = brief
        return self.board.action(client or self.author, "create-task", fields)["receipt"].split()[0]

    def advance(self, ticket, transition, note, *, client=None, **fields):
        return self.board.action(client or self.author, "advance-task", {
            "id": ticket, "transition": transition, "note": note, **fields,
        })

    def start(self, ticket, note):
        self.advance(ticket, "start", note)
        return ticket

    def populate(self):
        active = self.start(self.add(
            "Test explicit Reports project links",
            "Open Reports from the menu and from a bookmark. Do they show the same project?",
            brief="When I share a link to one project, the person opening it should land on that project.",
        ), "Try refreshing the page and using the Back button.")
        self.board.action(self.author, "link-reference", {
            "id": active, "label": "Public example of this workflow", "url": PUBLIC_PULL,
        })
        self.advance(active, "update", "Refreshing keeps the project selected. Next I’ll open Tasks and go back.", steps='["Verify Back navigation"]')

        awaiting_review = self.start(self.add(
            "Check Reports while signed in", "Prepare the command and recorded result.",
        ), "I’ll sign in with a test account and save the results.")
        self.board.action(self.author, "peer-ask", {
            "id": awaiting_review, "transition": "create", "force_delivery": True, "force_delivery_reason": "Deliver this fixture request.", "recipient": self.reviewer_id,
            "note": "Can you check that this account only sees its own projects?",
        })

        blocked = self.start(self.add(
            "Publish the Reports navigation notes", "Update the notes after the route checks pass.",
        ), "Draft the new navigation behavior.")
        self.advance(blocked, "wait", "I’m waiting for the bookmark test before I publish the instructions.", blocked_by=active)

        automation = self.start(self.add(
            "Verify the release candidate", "Read the protected check results.",
        ), "Check the candidate's protected jobs.")
        # Retain the demo's historical automation row from before shared waits required a recheck.
        with closing(open_sqlite(self.board.database)) as connection, connection:
            ledger.change_task(connection, argparse.Namespace(
                command="wait", id=resolve(connection, automation), by=self.author_id,
                note="The visual check is still running.", on="Visual checks", automation=True,
            ), [])

        decision = self.start(self.add(
            "Choose the next speed check", "We’ve timed one project. Should we try the combined list next?",
        ), "Compare one project with the combined list.")
        with patch.object(ledger, "timestamp", return_value="2026-11-24T06:50:00Z"):
            self.advance(decision, "assign-human", "Which task list should we measure next?",
                         on=self.human_id, options='["One project", "All projects"]', selection_mode="single")

        self.add("Cover an empty project", "Open Reports with a project that has no open tickets.", client=self.reviewer)
        parked = self.add("Revisit Reports copy", "Review the labels after the project default is settled.")
        with closing(open_sqlite(self.board.database)) as connection, connection:
            ledger.record(connection, resolve(connection, parked), "park", self.author_id, "parked",
                          "Check these labels once we know which project opens first.", None, [], {"review_after": "2026-11-27"})
        closed = self.add("Replace both project selectors", "Check whether a second control is needed.")
        self.board.action(self.author, "close-task", {
            "id": closed, "reason": "The existing project selector covers both routes.",
        })

        outcome = self.start(self.add(
            "Verify Tasks links from Reports", "Check that reports link to the same project’s work.",
        ), "Open the linked Tasks views.")
        self.advance(outcome, "done", "Reports links retain the selected project.")

        reviewed = self.start(self.add(
            "Write down how to repeat the test", "Try the commands before we share them in Brain.",
        ), "I’ll list the commands I used while signed in.")
        request = self.board.action(self.author, "peer-ask", {
            "id": reviewed, "transition": "create", "force_delivery": True, "force_delivery_reason": "Deliver this fixture request.", "recipient": self.reviewer_id,
            "note": "Can you run these commands with the test account and compare the results?",
        })["receipt"].split()[0]
        self.advance(request, "start", "Run the documented commands.", client=self.reviewer)
        self.board.action(self.reviewer, "peer-ask", {
            "id": request, "transition": "result", "note": "I ran the commands and got the same list of tasks.",
        })
        self.board.action(self.author, "peer-ask", {
            "id": request, "transition": "acknowledge", "note": "Thanks. I’ll include those commands in the guide.",
        })
        self.advance(reviewed, "start", "Finish the note after applying the review.")
        self.advance(reviewed, "done", "We both ran the steps and saw the same tasks.")

        knowledge = self.board.action(self.author, "create-knowledge", {
            "project": PREFIX, "title": "Reports verification", "brief": "Open a saved project link and check the project name before comparing the task lists.",
        })["id"]
        self.board.action(self.author, "knowledge-place", {"id": knowledge, "area": "Reports testing", "index": "true"})
        self.board.action(self.author, "knowledge-stage", {"id": knowledge, "source": active})

        single_project = self.start(self.add(
            "Verify Reports with one project", "Check that Reports opens directly without a project picker.",
        ), "Compare the single-project layout.")
        in_review = self.board.action(self.author, "peer-ask", {
            "id": single_project, "transition": "create", "force_delivery": True, "force_delivery_reason": "Deliver this fixture request.", "recipient": self.reviewer_id,
            "note": "Check whether the single-project layout still opens Reports directly.",
        })["receipt"].split()[0]
        self.advance(in_review, "start", "I’ll open Reports with an account that has just one project.", client=self.reviewer)
        self.add_goal(outcome)

    def add_goal(self, work):
        planned = "2026-11-24T06:20:00Z"
        explore_at = "2026-11-24T06:25:00Z"
        review_at = "2026-11-24T06:30:00Z"
        with patch.object(ledger, "timestamp", return_value=planned):
            goal = self.board.action(self.author, "save-goal", {
                "kind": "standing", "project": PREFIX, "summary": "Make Taskboard load faster",
                "keep_exploring": True, "stopping_criterion": "At least 95% of requests for the task list finish within 100 ms.",
            })["ticket"]
            self.board.action(self.author, "edit-task-details", {
                "id": goal, "brief": "Each morning, load the task list 30 times and check how often it takes longer than 100 ms.",
                "reason": "Describe the demo outcome.",
            })
            native, = self.goal_list()["items"]
            self.goal_id = native["goal_id"]
            self.board.action(self.author, "change-goal-work", {
                "goal_id": self.goal_id, "ticket": work, "change": "link",
            })
            with patch("tasks_goal_outcomes.uuid4", return_value=UUID(int=1)):
                self.board.action(self.author, "save-goal-schedule", {
                    "goal_id": self.goal_id, "action": "review", "state": "active", "cadence": "daily",
                    "local_time": "22:30", "time_zone": "America/Los_Angeles",
                })
        with patch.object(ledger, "timestamp", return_value=explore_at):
            self.board.action(self.author, "complete-goal-occurrence", {
                "id": goal, "occurrence_key": f"explore:{goal}:2026-11-23",
                "note": "Measured the task list request on the live board.",
            })
        with closing(open_sqlite(self.board.database)) as db, write(db):
            review, = record_due(db, review_at, recorded_at=review_at, project=PREFIX)
        with patch.object(ledger, "timestamp", return_value=review_at):
            fields = {"goal_id": self.goal_id, "key": review["key"]}
            self.board.action(self.author, "start-goal-run", fields)
            self.board.action(self.author, "complete-goal-run", {
                **fields, "note": "The task list still takes too long to load.",
                "assessment": {"status": "at_risk", "reason": "The slowest requests took about half a second. Our target is a tenth of a second.",
                               "next_action": "Repeat the same 30 requests after Loom’s fix goes live."},
            })

    def goal_list(self):
        return self.board.call(self.human, "/api/v1/goals", query_string={"project": PREFIX}).json

    def snapshot(self):
        def get(path, **query):
            return self.board.call(self.human, "/api/v1/" + path, query_string=query).json

        tasks = get("tasks", project=PREFIX, limit=100)["items"]
        knowledge = get("knowledge", limit=100)["items"]
        records = {}
        for item in (*tasks, *knowledge):
            key = item["key"]
            activity = get(f"tasks/{key}/activity", limit=100)["items"]
            detail = get(f"tasks/{key}")
            # The signed fixture can edit links. The public demo only displays them.
            for section in ("sources", "related_tasks"):
                detail[section] = [
                    {field: value for field, value in link.items()
                     if field not in ("removal_key", "removal_blocker", "row_key")}
                    for link in detail[section]
                ]
            records[key] = {
                "detail": detail,
                "events": [event["id"] for event in activity],
                "history": {event["id"]: get(f"tasks/{key}/history/{event['id']}") for event in activity},
            }
        return public_data({
            "project": PROJECT,
            "tasks": tasks,
            "records": records,
            "activity": get("activity", project=PREFIX, detail="all", limit=100)["items"],
            "reports": get("reports", project=PREFIX, view="all", include_self="true", limit=20)["items"],
            "request_log": get("reports/request-log", project=PREFIX, limit=100)["items"],
            "goals": self.goal_list()["items"],
            "goal": get(f"goals/{self.goal_id}"),
            "goal_activity": get("reports/goal-activity", project=PREFIX)["items"],
            "overview": get("overview", project=PREFIX),
            "knowledge": knowledge,
            "areas": get("knowledge/areas")["areas"],
            "decisions": get("notifications/decisions", project=PREFIX)["items"],
            "needs_you": get("notifications/needs-you", project=PREFIX)["items"],
        })


def generate():
    board = fixture.TasksServiceTest()
    board.setUp()
    ticks = count()
    try:
        with patch.object(ledger, "timestamp", side_effect=lambda: (
            FIRST_EVENT + timedelta(seconds=20 * next(ticks))
        ).isoformat()):
            workflow = Workflow(board, board.app(portal_reader=True))
            workflow.populate()
            return workflow.snapshot()
    finally:
        board.doCleanups()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check the committed snapshot against a fresh seed.")
    args = parser.parse_args()
    generated = json.dumps(generate(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text() != generated:
            parser.exit(1, "Demo workflow snapshot is stale. Run tools/generate_demo_workflow.py.\n")
    else:
        OUTPUT.write_text(generated)


if __name__ == "__main__":
    main()
