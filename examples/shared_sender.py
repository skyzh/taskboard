"""Example host for an installed taskboard-server. Pass the run-service arguments."""

from pathlib import Path
import sys

from taskboard_server import managed_ready_service, sender_stats


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print("Usage: shared_sender.py CHECKED_RELEASE [run-service options]")
        return managed_ready_service.command(["--help"])
    return managed_ready_service.command(argv[1:], stats=sender_stats.run, release=Path(argv[0]))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
