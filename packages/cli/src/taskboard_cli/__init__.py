"""Command line entry point for Taskboard."""

import json
import sys

from .arguments import arguments
from .shared import feedback_lines, shared_command


def main(argv=None):
    args = arguments(argv)
    try:
        if args.mode == "shared":
            output = shared_command(args)
            if output is not None:
                print(output)
            return 0
        try:
            from tasks_core import run_operator
        except ModuleNotFoundError as error:
            if error.name != "tasks_core":
                raise
            raise RuntimeError("Install taskboard-server to run server and storage administration commands.") from error
        return run_operator(args)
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
