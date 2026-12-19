"""Join the installed Pi tools to an authorized checked-main slot transition."""

from pathlib import Path

import operator_files
import operator_units
from notification_worker import _private_json
from queue_provenance import SHA256, full_hash
from release_plan import ReleaseRejected, verify_manifest


class InstalledUpdate:
    def __init__(self, config, layout, candidate, base, run):
        settings = config["operator_update"]
        if not isinstance(settings, dict) or settings.keys() != {"directory", "unit_directory", "units"}:
            raise ReleaseRejected("Configure the installed operator directory, unit directory and managed unit list.")
        self.operator = Path(settings["directory"])
        self.directory = Path(settings["unit_directory"])
        self.units = settings["units"]
        if (not isinstance(self.units, list) or not self.units
                or any(not isinstance(name, str) or name not in operator_units.PACKAGED for name in self.units)
                or len(set(self.units)) != len(self.units)):
            raise ReleaseRejected("Select distinct installed Taskboard units.")
        for path in (self.operator, self.directory):
            if (not path.is_absolute() or path.resolve(strict=True) != path or not path.is_dir()
                    or path.is_relative_to(layout.releases) or layout.releases.is_relative_to(path)):
                raise ReleaseRejected("Use real installed directories separate from app releases.")
        if self.operator.is_relative_to(self.directory) or self.directory.is_relative_to(self.operator):
            raise ReleaseRejected("Keep user units separate from operator code.")
        self.config, self.layout, self.run = config, layout, run
        self.candidate, self.base = candidate, base
        self.pin = None
        self.changed = {}
        self.verified = False

    def _verify_pin(self):
        from fallback_worker import worker_matches

        if not worker_matches(self.config, self.layout, self.pin):
            raise ReleaseRejected("Verify the independent worker, release and journal locks.")

    def _verify_managed(self):
        unit = self.config["notification_worker"]["unit"]
        result = self.run(["systemctl", "--user", "show", unit, "--property=ExecStart", "--value"],
                          check=True, capture_output=True, text=True, timeout=5)
        if "--notification-worker-pin" in result.stdout or "--run-notification-worker" not in result.stdout:
            raise ReleaseRejected("Reconcile the managed worker launch or preserve its independent pin.")

    def prepare(self, recovering):
        # Never reverse another release's staged files on this release's rollback.
        for pending in (operator_files.pending(self.operator), operator_units.pending(self.directory)):
            if pending is not None and (not recovering or pending != self.candidate):
                raise ReleaseRejected("Reconcile the outstanding installed update with its original release.")
        if "release_observation_worker" in self.config:
            pin = self.config["release_observation_worker"]
            if not Path(pin["plan"]).is_absolute():
                raise ReleaseRejected("Use an absolute independent worker plan.")
            self.pin = _private_json(Path(pin["plan"]), expected_sha256=full_hash(pin, "sha256", SHA256))
            self._verify_pin()
            # A separately pinned service keeps both its executable and unit.
            self.units = [name for name in self.units if name != self.pin["unit"]]
        else:
            self._verify_managed()

    def wrap(self, mounted):
        def healthy(expected):
            if expected == self.base:
                # Restore the launcher before the prior worker can be restarted.
                try:
                    operator_files.restore(self.operator)
                finally:
                    operator_units.restore(self.directory, run=self.run)
                self.changed.clear()
            if not mounted(expected):
                return False
            if expected == self.candidate:
                release = self.layout.current.resolve(strict=True)
                self.changed["operator"] = operator_files.install(release, expected, self.operator)
                self.changed["units"] = operator_units.install(
                    release, expected, self.directory, self.units, run=self.run)
                verify_manifest(self.config["checks_package"], self.config["checks_manifest"])
                # Exercise the actual newly installed entry points under the
                # service interpreter before accepting the self-update.
                if self.changed["operator"]:
                    for name in ("deploy_hosted.py", "operator_deploy.py"):
                        self.run(["/usr/bin/python3", "-E", "-B", str(self.operator / "tools/release" / name),
                                  "--help"], capture_output=True, check=True, timeout=15)
            if self.pin is not None:
                self._verify_pin()
            else:
                self._verify_managed()
            self.verified = expected == self.candidate
            return True
        return healthy

    def finish(self):
        operator_units.finish(self.directory)
        operator_files.finish(self.operator)
