"""Exercise the workflow's Python step directly against temporary pull request events."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest


WORKFLOW = (Path(__file__).resolve().parents[2] / ".github/workflows/coauthor.yml").read_text()
STEP = dedent(WORKFLOW.split("run: |\n", 1)[1])
CHI = "Co-authored-by: skyzh <4198311+skyzh@users.noreply.github.com>"
OTHER = "Co-authored-by: Example <other@example.org>"


class PRAttributionTest(unittest.TestCase):
    def check_body(self, body, action="opened"):
        with TemporaryDirectory() as folder:
            event = Path(folder) / "event.json"
            event.write_text(json.dumps({"action": action, "pull_request": {"body": body}}))
            return subprocess.run(
                [sys.executable, "-c", STEP], capture_output=True, text=True,
                env={**os.environ, "GITHUB_EVENT_PATH": str(event)},
            )

    def test_body_only_fix_rechecks_without_checkout(self):
        self.assertIn("types: [opened, edited, synchronize, reopened, ready_for_review]", WORKFLOW)
        self.assertIn("permissions: {}", WORKFLOW)
        self.assertNotIn("checkout", WORKFLOW)
        for body in (None, "", OTHER, CHI.replace("4198311", "123"), "Prefix " + CHI, CHI + " (example)"):
            with self.subTest(body=body):
                result = self.check_body(body)
                self.assertEqual(result.returncode, 1)
                self.assertIn(CHI, result.stderr)
                self.assertIn("Edit the PR description", result.stderr)
        self.assertEqual(self.check_body(f"Fix `<pre>` rendering.\n\n{CHI}").returncode, 0)
        self.assertEqual(self.check_body(f"Explain `<!--` syntax.\n\n{CHI}").returncode, 0)
        fixed = self.check_body(f"Update\r\n\r\n{OTHER}\r\n{CHI}\r\n\r\nStamp signature", "edited")
        self.assertEqual(fixed.returncode, 0, fixed.stderr)

    def test_examples_do_not_supply_credit(self):
        for sample in (f"```text\n{CHI}\n```", f"~~~\n{CHI}\n~~~", "    " + CHI, f"<!--\n{CHI}\n-->",
                       f"<!--\nCopy this example:\n{CHI}\n-->", f"<!--\n\n{CHI}\n-->",
                       f"```\n    ```\n{CHI}\n```", f"<pre><code>\n{CHI}\n</code></pre>"):
            with self.subTest(sample=sample):
                self.assertEqual(self.check_body(sample).returncode, 1)
                self.assertEqual(self.check_body(f"{sample}\n\n{CHI}\n{OTHER}").returncode, 0)
