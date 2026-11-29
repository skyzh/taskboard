"""Summarize Taskboard slow-request records from private log text on stdin."""

from argparse import ArgumentParser
import json
import sys

from checkout import add_packages

add_packages("server")
from taskboard_server.slow_requests import summarize


def main():
    ArgumentParser(description=__doc__).parse_args()
    print(json.dumps(summarize(sys.stdin.buffer), indent=2))


if __name__ == "__main__":
    main()
