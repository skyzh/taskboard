"""Exercise the checkout command from an empty project without site packages."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tools.checkout import ROOT


class PrivateTrialTest(unittest.TestCase):
    def trial(self, reply):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "existing.sqlite3"
            existing.write_bytes(b"unrelated")
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-S", str(ROOT / "tools/try_taskboard.py")],
                cwd=root, input=reply, text=True, capture_output=True, timeout=30,
                env={**os.environ, "TMPDIR": directory, "HOME": directory, "TASKS_DB": str(existing),
                     "TASKBOARD_URL": "https://unused.invalid"},
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(list(root.iterdir()), [existing])
            self.assertEqual(existing.read_bytes(), b"unrelated")
            self.assertIn("Trial workspace removed", result.stdout)
            return result.stdout

    def test_answers_and_retry(self):
        for reply, expected in (("1\n", "Return zero"), ("invalid\n2\n", "Raise ValueError")):
            output = self.trial(reply)
            for text in ("T-1 · Started", "T-1 · Checkpoint", "Your Inbox · T-1 · What should average([]) do?",
                         f"Saved answer · {expected}", "Ready for Trial agent. Your Inbox is empty."):
                self.assertIn(text, output)

    def test_quit_and_end_of_input(self):
        for reply in ("q\n", ""):
            self.assertNotIn("Saved answer", self.trial(reply))
