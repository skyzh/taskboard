"""Run from the staged checkout under the operator's writer fence."""

import json
import sys

from checkout import add_packages

add_packages("client", "server")

from taskboard_server.migrate import application_head, main


if __name__ == "__main__":
    if sys.argv[1:] == ["head"]:
        print(json.dumps({"head": application_head()}))
    else:
        raise SystemExit(main())
