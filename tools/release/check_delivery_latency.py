#!/usr/bin/env python3
"""Check a signed Stats latency response against a separately verified timing control."""

import argparse
import json
import sys


INTERVALS = ("eligible_to_acceptance", "acceptance_to_pickup", "acceptance_to_delivery")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--project")
    scope.add_argument("--all", action="store_true")
    parser.add_argument("--from", dest="start", required=True, help="Expected UTC start in whole seconds.")
    parser.add_argument("--to", dest="end", required=True, help="Expected exclusive UTC end in whole seconds.")
    parser.add_argument("--carrier", required=True)
    parser.add_argument("--kind", required=True)
    parser.add_argument("--expect", choices=INTERVALS, action="append", required=True,
                        help="Stage with a known visible receipt, repeatable.")
    args = parser.parse_args()
    expected_scope = {"project": args.project, "from": args.start, "to": args.end}
    receipt = {**expected_scope, "carrier": args.carrier, "kind": args.kind}
    try:
        response = json.load(sys.stdin)
        groups = response["groups"]
        if not isinstance(groups, list) or any(response[key] != value for key, value in expected_scope.items()):
            raise ValueError
        matching = [group for group in groups if group["carrier"] == args.carrier and group["kind"] == args.kind]
        if len(matching) > 1:
            raise ValueError
        counts = {
            stage: matching[0]["intervals"][stage]["samples"] if matching else 0
            for stage in args.expect
        }
        if any(type(count) is not int or count < 0 for count in counts.values()):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        print(json.dumps({**receipt, "status": "fail", "code": "invalid_delivery_latency_response"}))
        return 1
    empty = [stage for stage, count in counts.items() if count == 0]
    receipt["samples"] = counts
    if empty:
        print(json.dumps({**receipt, "status": "fail", "code": "unexpected_zero_delivery_latency", "empty": empty}))
        return 1
    print(json.dumps({**receipt, "status": "pass"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
