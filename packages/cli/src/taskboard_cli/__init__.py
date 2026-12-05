"""Command line entry point for Taskboard."""

import json
import sys

from taskboard_client.work import ACTIVITY_TECHNICAL, STRUCTURED_ACTIVITY, activity_details, is_activity_headline

from .arguments import arguments
from .shared import feedback_lines, shared_command


def main(argv=None, *, _fixture_direct_tasks=False):
    args = arguments(argv, _fixture_direct_tasks=_fixture_direct_tasks)
    try:
        if args.command == "park" and (args.review_on is None) != (args.review_criteria is None):
            if args.review_on is None:
                raise ValueError("--review-criteria requires --review-on.")
            raise ValueError("--review-on requires --review-criteria.")
        if args.command in STRUCTURED_ACTIVITY:
            if args.details is not None or getattr(args, "checkpoint", False):
                args.details = activity_details(args.note, args.details or "")
            elif (not getattr(args, "verification_attempt", None)
                  and is_activity_headline(args.note) and not ACTIVITY_TECHNICAL.search(args.note)):
                # Keep long or technical note-only input compatible with existing commands.
                args.details = ""
        if args.mode == "shared":
            print(shared_command(args))
            return 0
        if args.command == "assign-human" and args.on is None:
            raise ValueError("Supply the decision recipient with --on.")
        if args.command == "raise-attention":
            raise ValueError("Attention requests use the shared board. Run `./tasks --shared raise-attention --help`.")
        if args.command in {"search", "search-results", "search-result"}:
            raise ValueError("Search uses the shared board. Run `./tasks --shared search QUERY`.")
        if args.command == "confirm-blocker":
            raise ValueError("Blocker confirmation uses the shared board. Run `./tasks --shared confirm-blocker --help`.")
        try:
            from tasks_core import run_local
        except ModuleNotFoundError as error:
            if error.name != "tasks_core":
                raise
            raise RuntimeError("Install taskboard-server to run server and storage administration commands.") from error
        return run_local(args)
    except (LookupError, ValueError, OSError, OverflowError, RuntimeError) as error:
        feedback = getattr(error, "feedback", None)
        if feedback:
            if (getattr(args, "json", False) or args.command in {
                "api", "start-goal-run", "complete-goal-run", "save-goal-assessment", "save-goal-schedule",
                "save-goal-work-setup", "change-ticket-goal", "transfer-goal-owner",
            }):
                print(json.dumps({"error": str(error), "status": error.status, "feedback": feedback},
                                 ensure_ascii=False), file=sys.stderr)
            else:
                print(f"tasks: {error}", *feedback_lines(feedback), sep="\n", file=sys.stderr)
            return 1
        print(f"tasks: {error}", file=sys.stderr)
        return 1
