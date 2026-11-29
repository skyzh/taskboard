"""Summarize Taskboard slow-request records from private log text on stdin."""

from argparse import ArgumentParser
import json
import sys

from checkout import add_packages

add_packages("server")
from taskboard_server.slow_requests import summarize, utc_timestamp


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="start", type=utc_timestamp, metavar="UTC",
                        help="Include completions at or after this ISO UTC timestamp.")
    parser.add_argument("--to", dest="end", type=utc_timestamp, metavar="UTC",
                        help="Include completions before this ISO UTC timestamp.")
    args = parser.parse_args()
    if (args.start is None) != (args.end is None) or (args.start is not None and args.start >= args.end):
        parser.error("Supply an increasing pair of UTC timestamps with --from and --to.")
    window = (args.start, args.end) if args.start is not None else None
    print(json.dumps(summarize(sys.stdin.buffer, window=window), indent=2))


if __name__ == "__main__":
    main()
