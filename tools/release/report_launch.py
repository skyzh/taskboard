"""Bind one incoming Reports sample to an independently checked release."""

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys

from decision_answer_launch import DecisionAnswerLaunch, FLAG, deadline_open, request_claim


SHIM = Path("tools/release/report_launch.py")
REPORT = "TASKS_REPORT_STAGE_SAMPLE"
CONFLICTS = (REPORT, "TASKS_RUNTIME_STAGE_SAMPLE", "TASKS_INSTALLER_WITNESS", FLAG)


@dataclass(frozen=True)
class ReportLaunch(DecisionAnswerLaunch):
    candidate: str
    slot: str

    def require_open(self):
        if not isinstance(self.candidate, str) or not re.fullmatch("[0-9a-f]{64}", self.candidate):
            raise ValueError("Provide the exact staged Reports manifest.")
        if self.slot not in ("A", "B") or self.unit != f"taskboard-slot-{self.slot.lower()}.service":
            raise ValueError("Pin the Reports slot to its unit.")
        if not deadline_open(self.expires_at):
            raise ValueError("Use a UTC Reports deadline.")
        remaining = (datetime.fromisoformat(self.expires_at) - datetime.now(timezone.utc)).total_seconds()
        if not 0 < remaining <= 900:
            raise ValueError("Use an open Reports window of at most 15 minutes.")

    def directory(self, records):
        return records / f"report-launch-{self.decision_event}"

    def claim(self, records, candidate, identity):
        if candidate != self.candidate:
            return False
        info = records.lstat()
        if not records.is_dir() or records.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return False
        directory = self.directory(records)
        directory.mkdir(mode=0o700)
        with (directory / "launch.json").open("x", encoding="utf-8") as output:
            json.dump({**asdict(self), "invocation": identity[0]}, output)
        return True


def exec_report(address, expires_at, directory, argv, *, execve=os.execve):
    env = os.environ.copy()
    if any(key in env for key in CONFLICTS):
        raise ValueError("The incoming Reports unit must start unarmed.")
    # Restarts see a retired socket and exec the ordinary service without an override.
    if request_claim(address, expires_at, env.get("INVOCATION_ID")):
        receipt = json.loads((directory / "launch.json").read_text(encoding="utf-8"))
        if receipt["invocation"] != env["INVOCATION_ID"] or receipt["expires_at"] != expires_at:
            raise ValueError("Reports claim does not match the initial invocation.")
        env[REPORT] = json.dumps(dict(release=receipt["commit"], slot=receipt["slot"], port=receipt["port"],
                                      expires_at=expires_at, claim_directory=str(directory)))
    execve(sys.executable, [sys.executable, "-B", *argv], env)


if __name__ == "__main__":
    exec_report(sys.argv[1], sys.argv[2], Path(sys.argv[3]), sys.argv[4:])
