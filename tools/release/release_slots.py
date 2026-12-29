"""Manage two pinned Taskboard user services behind the portal's atomic selector."""

from contextlib import nullcontext
from functools import partial
from http.client import HTTPConnection, HTTPException
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
import time

import managed_start
from attended_launch_log import capture_attended_launch
from decision_answer_launch import SHIM, accept_claim, attended_socket, deadline_open
from release_compatibility import verify_rollback_ledger
from release_plan import check_activation, MountedCheckFailed, ReleaseRejected, SlotCommandFailed, file_hash, verify_manifest
from report_launch import CONFLICTS, SHIM as REPORT_SHIM
from taskboard_server import site_branding


_UNIT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*\.service")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_ADMISSION_HEADER = "X-Portal-Upstream-Token"
_SLOT_PROBE_ATTEMPTS = 8
# A measured Pi cold start took up to 26 seconds to answer both authenticated probes.
_CANDIDATE_STARTUP_ATTEMPTS = 32
_SERVING_POLICY = (
    "--property=Restart=on-failure",
    "--property=RestartSec=5s",
    "--property=StartLimitIntervalSec=2min",
    "--property=StartLimitBurst=5",
    "--property=StartLimitAction=none",
    "--property=TimeoutStopSec=15s",
)


def read_process_environment(pid):
    return Path(f"/proc/{pid}/environ").read_bytes()


class ReleaseSlots:
    def __init__(self, settings, ledger, *, run=subprocess.run, pause=time.sleep, decision_answer=None,
                 report=None, claim_records=None, writer_fence=None):
        self.generation = settings.get("writer_generation")
        self.writer_fence = writer_fence
        self.development_fix_forward = settings.get("development_fix_forward", False)
        if type(self.development_fix_forward) is not bool:
            raise ValueError("Set development_fix_forward to a boolean.")
        self.selector = Path(settings["selector"])
        self.environment = Path(settings["environment_file"])
        self.admission = Path(settings["admission_file"])
        self.python = Path(settings["python"])
        self.ledger = ledger
        self.mount_path = settings["mount_path"]
        self.units = {int(port): unit for port, unit in settings["units"].items()}
        if (
            len(self.units) != 2 or any(not 1024 <= port <= 65535 for port in self.units)
            or not all(isinstance(unit, str) and _UNIT.fullmatch(unit) for unit in self.units.values())
            or len(set(self.units.values())) != 2
            or not all(path.is_absolute() for path in (self.selector, self.environment, self.admission, self.python))
            or not re.fullmatch(r"(?:/[A-Za-z0-9._~-]+)+", self.mount_path)
        ):
            raise ValueError("Configure two Taskboard loopback ports, user units, and absolute slot paths.")
        self.run = run
        self.pause = pause
        if decision_answer and report:
            raise ValueError("Use only one attended launch.")
        self.report = report
        self.decision_answer = decision_answer
        self.claim_records = claim_records
        self.launch_result = None

    @property
    def grant(self):
        return self.report or self.decision_answer

    @property
    def launch_key(self):
        return "report_launch" if self.report else "decision_answer_launch"

    def check_report(self, port, previous):
        self.report.require_open()
        if self.report.directory(self.claim_records).exists():
            raise ReleaseRejected("The Reports decision was already consumed.")
        self.verify_report_fallback(port, previous)

    def verify_report_fallback(self, port, previous):
        from tasks_release_info import release_info

        grant = self.report
        fallback = self.selected()
        if (fallback == port or (port, self.units[port]) != (grant.port, grant.unit)
                or self.units[fallback] != ("taskboard-slot-b.service" if grant.slot == "A" else "taskboard-slot-a.service")
                or file_hash(previous / "SHA256SUMS") != grant.base or release_info(previous)["commit"] != grant.parent):
            raise ReleaseRejected("Reports slot or fallback changed.")
        pid = self.pinned_pid(fallback, previous)
        names = {item.partition(b"=")[0] for item in read_process_environment(pid).split(b"\0")}
        shared = self.environment.read_bytes()
        if any(key.encode() in names or key.encode() in shared for key in CONFLICTS):
            raise ReleaseRejected("Reports needs an unarmed fallback and shared environment.")
        self.verify(fallback, previous)
        if self.pinned_pid(fallback, previous) != pid or self.selected() != fallback:
            raise ReleaseRejected("Reports fallback changed during verification.")

    def selected(self):
        text = self.selector.read_text(encoding="ascii")
        if text not in {f"{port}\n" for port in self.units}:
            raise ReleaseRejected("Reconcile the Taskboard port selector with the configured slots.", "slot_selector")
        return int(text)

    def plan(self, previous):
        selected = self.selected()
        inactive = next(port for port in self.units if port != selected)
        if self.report:
            self.check_report(inactive, previous)
        else:
            self.verify(selected, previous)
        self._record_release(selected, previous)
        if self.decision_answer is not None:
            from tasks_release_info import release_info

            grant = self.decision_answer
            if not deadline_open(grant.expires_at):
                raise ReleaseRejected("The attended Edit answer launch deadline has expired.", "decision_answer_expired")
            if (grant.port, grant.unit) != (inactive, self.units[inactive]):
                raise ReleaseRejected("The attended Edit answer grant names a different inactive slot.", "decision_answer_slot")
            if file_hash(previous / "SHA256SUMS") != grant.base or release_info(previous)["commit"] != grant.parent:
                raise ReleaseRejected("The attended Edit answer grant names a different serving base.", "decision_answer_base")
        return [selected, inactive]

    @staticmethod
    def _replace_line(path, value):
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(f"{value}\n")
        os.replace(temporary, path)

    def _release_file(self, port):
        return self.selector.with_name(f"{self.selector.name}.{port}.release")

    def _record_release(self, port, release):
        self._replace_line(self._release_file(port), release.name)

    def select(self, port):
        if port not in self.units:
            raise ValueError("Use a configured Taskboard loopback port.")
        self._replace_line(self.selector, port)

    def _systemctl(self, *arguments):
        return self.run(["systemctl", "--user", *arguments], check=True, capture_output=True, text=True, timeout=45)

    def prepare(self, port, release, previous, *, forward=False):
        if self.selected() == port:
            raise ReleaseRejected("The Taskboard candidate port must be inactive.", "slot_selector")
        managed_start.require_enrollment(release, self.generation)
        if self.generation is not None:
            managed_start.preflight(self.ledger, self.generation)
        if not forward:
            verify_rollback_ledger(self.python, previous, release)
        if self.report:
            self.check_report(port, previous)
        self._launch(port, release, attempts=_CANDIDATE_STARTUP_ATTEMPTS, decision_answer=self.decision_answer,
                     report=self.report, previous=previous)
        self._record_release(port, release)

    def restore_selected(self, layout):
        port = self.selected()
        pin = self._release_file(port)
        if pin.exists():
            digest = pin.read_text(encoding="ascii").removesuffix("\n")
            if not _DIGEST.fullmatch(digest):
                raise ReleaseRejected("Reconcile the selected Taskboard port's release pin.", "slot_selector")
            release = layout.releases / digest
        else:
            if any(self._release_file(slot).exists() for slot in self.units):
                raise ReleaseRejected("Restore the selected Taskboard port's release pin.", "slot_selector")
            release = layout.current.resolve(strict=True)
            digest = release.name
        if not _DIGEST.fullmatch(digest) or release.parent != layout.releases or release.resolve() != release:
            raise ReleaseRejected("Select a pinned release in the Taskboard release directory.", "slot_selector")
        with self._admission(port, release):
            check_activation(layout, restoring=(self, port, digest))
            verify_manifest(release, digest)
            self.ensure_running(port, release)

    def _admission(self, port, release):
        managed_start.require_enrollment(release, self.generation)
        if self.generation is None:
            return nullcontext()
        managed_start.preflight(self.ledger, self.generation)
        return managed_start.admitted(self.ledger, self.generation, str(port), release)

    def ensure_running(self, port, release):
        managed_start.require_enrollment(release, self.generation)
        state = self._systemctl("show", self.units[port], "--property=ActiveState", "--value").stdout.strip()
        if state == "active":
            if self.generation is not None:
                raise ReleaseRejected("Cannot adopt an active slot without lease evidence.")
            self.verify(port, release)
        else:
            self._launch(port, release)
        self._record_release(port, release)

    def _run_slot_command(self, stage, command):
        try:
            self.run(command, check=True, capture_output=True, text=True, timeout=45)
        except subprocess.CalledProcessError as error:
            raise SlotCommandFailed(stage, "nonzero_exit", returncode=error.returncode) from None
        except subprocess.TimeoutExpired:
            raise SlotCommandFailed(stage, "timeout") from None
        except OSError:
            raise SlotCommandFailed(stage, "execution_error") from None

    def _launch(self, port, release, *, attempts=_SLOT_PROBE_ATTEMPTS, decision_answer=None, report=None, previous=None):
        with self._admission(port, release):
            self._start_unit(port, release, attempts, decision_answer, report, previous)

    def _start_unit(self, port, release, attempts, decision_answer, report, previous):
        unit = self.units[port]
        grant = report or decision_answer
        if grant is not None:
            self.launch_result = {"decision_event": grant.decision_event, "status": "not_started"}
            if not deadline_open(grant.expires_at):
                self.launch_result["status"] = "expired"
                raise ReleaseRejected("The attended launch deadline has expired.", self.launch_key)
            files = verify_manifest(release, release.name)
            if report and (release.name != report.candidate or REPORT_SHIM not in files
                           or file_hash(release / REPORT_SHIM) != file_hash(Path(__file__).with_name(REPORT_SHIM.name))):
                raise ReleaseRejected("Use the staged Reports manifest and reviewed launcher.")
            if SHIM not in files:
                self.launch_result["status"] = "shim_outside_manifest"
                raise ReleaseRejected("The reviewed attended launcher must be in the candidate manifest.", self.launch_key)
        if self._systemctl("show", unit, "--property=LoadState", "--value").stdout.strip() != "not-found":
            self._run_slot_command("stop", ["systemctl", "--user", "stop", unit])
        command = [
            "systemd-run", "--user", "--collect", f"--unit={unit}", "--property=Type=exec",
            f"--property=WorkingDirectory={release}", f"--property=EnvironmentFile={self.environment}",
            *_SERVING_POLICY,
            *(["--setenv=TASKS_REQUIRE_CURRENT_SCHEMA=1"] if (release / "tools/migrate_database.py").is_file() else []),
            self.python, "-B",
        ]
        serve = [
            release / "tasks", "--db", self.ledger, "serve",
            "--portal-reader", "--websocket-revisions", "--host", "127.0.0.1", "--port", str(port),
        ]
        if self.generation is not None:
            serve = [*managed_start.command(self.ledger, self.generation, str(port)), *serve]
        if grant is None:
            self._run_slot_command("launch", [*command, *serve])
            self.verify(port, release, attempts=attempts)
            return
        with (nullcontext({}) if report else capture_attended_launch()) as diagnostic:
            with attended_socket() as (listener, address):
                diagnostic["stage"] = "start_candidate"
                shim = release / (REPORT_SHIM if report else SHIM)
                extra = [report.directory(self.claim_records)] if report else []
                if report:
                    report.require_open()
                self._run_slot_command("launch", [*command, shim, address, grant.expires_at, *extra, *serve])

                def identity():
                    return self._initial_identity(unit, release)

                def recheck_fallback():
                    try:
                        self.verify_report_fallback(port, previous)
                    except (OSError, ValueError, MountedCheckFailed, subprocess.SubprocessError) as error:
                        self.launch_result["status"] = "fallback_unavailable"
                        raise ReleaseRejected("Recover the selected Reports fallback before proceeding.",
                                              "report_fallback_unavailable") from error

                diagnostic["stage"] = "read_initial_identity"
                first = identity()
                if first is not None:
                    diagnostic["slot_invocation"] = first[0]
                diagnostic["stage"] = "claim_handshake"
                status = accept_claim(listener, first, identity, grant, self.claim_records, release.name,
                                      diagnostic=diagnostic, before_claim=recheck_fallback if report else None)
                self.launch_result["status"] = diagnostic["outcome"] = status
                if status != "confirmed":
                    raise ReleaseRejected("The candidate did not confirm its initial attended claim.", self.launch_key)
                invocation, pid = first
                self.launch_result.update(invocation=invocation, pid=pid)
            diagnostic.update(stage="verify_candidate", outcome="candidate_check_failed")
            self.verify(port, release, attempts=attempts)
            if report:
                recheck_fallback()
            self.verify_initial_process(port, release)
            if report:
                report.require_open()
                if not (report.directory(self.claim_records) / "runtime-stage-sample.claim").is_file():
                    raise ReleaseRejected("The incoming worker did not arm the Reports sample.")
            diagnostic["outcome"] = "candidate_verified"

    def verify_initial_process(self, port, release):
        result = self.launch_result
        if result is not None and result["status"] == "confirmed":
            if self._initial_identity(self.units[port], release) != (result["invocation"], result["pid"]):
                result["status"] = "initial_process_changed"
                raise ReleaseRejected("The claimed initial attended process changed.", self.launch_key)

    def _initial_identity(self, unit, release):
        try:
            details = self._systemctl(
                "show", unit, "--property=WorkingDirectory", "--property=MainPID",
                "--property=InvocationID", "--property=NRestarts", "--property=ActiveState",
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        values = dict(line.split("=", 1) for line in details.splitlines() if "=" in line)
        invocation, pid = values.get("InvocationID", ""), values.get("MainPID", "")
        if (values.get("NRestarts") == "0" and values.get("ActiveState") == "active"
                and values.get("WorkingDirectory") == str(release)
                and re.fullmatch(r"[0-9a-f]{32}", invocation) and invocation != "0" * 32
                and re.fullmatch(r"[1-9][0-9]*", pid)):
            return invocation, int(pid)
        return None

    def stop_unselected_candidate(self, port, release):
        if self.selected() != port:
            unit = self.units[port]
            directory = self._systemctl("show", unit, "--property=WorkingDirectory", "--value").stdout.strip()
            if directory == str(release):
                self._run_slot_command("stop", ["systemctl", "--user", "stop", unit])

    def pinned_pid(self, port, release):
        unit = self.units[port]
        properties = self._systemctl(
            "show", unit, "--property=WorkingDirectory", "--property=MainPID", "--property=ActiveState",
        ).stdout
        values = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
        if (
            values.get("WorkingDirectory") != str(release) or values.get("ActiveState") != "active"
            or not re.fullmatch(r"[1-9][0-9]*", values.get("MainPID", ""))
        ):
            raise MountedCheckFailed([{"name": "slot", "reason": "not_pinned_to_release"}])
        return int(values["MainPID"])

    def startup_branding(self, release, read_environment=read_process_environment):
        port = self.selected()
        pid = self.pinned_pid(port, release)
        names = {b"TASKS_SITE_NAME", b"TASKS_SITE_CREDIT", b"TASKS_SITE_ICON_FILE"}
        values = {}
        try:
            for entry in read_environment(pid).split(b"\0"):
                name, separator, value = entry.partition(b"=")
                if name in names:
                    key = name.decode("ascii")
                    if not separator or key in values:
                        raise MountedCheckFailed([{"name": "branding", "reason": "invalid_startup_environment"}])
                    values[key] = os.fsdecode(value)
        except OSError:
            raise MountedCheckFailed([{"name": "branding", "reason": "startup_environment_unavailable"}]) from None
        try:
            branding = site_branding.configuration(values, load_icon=partial(self._startup_icon, port))
        except ValueError:
            raise MountedCheckFailed([{"name": "branding", "reason": "invalid_startup_branding"}]) from None
        if self.selected() != port or self.pinned_pid(port, release) != pid:
            raise MountedCheckFailed([{"name": "branding", "reason": "selected_slot_changed"}])
        return branding

    def _startup_icon(self, port, value):
        # The selected process retains these bytes even if the configured file is replaced.
        connection = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            credential = self.admission.read_text(encoding="utf-8").strip()
            if not credential:
                raise ValueError
            connection.request("GET", self.mount_path + "/site-icon", headers={_ADMISSION_HEADER: credential})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError
            content = response.read(site_branding.MAX_ICON_BYTES + 1)
            icon = site_branding.icon_from_bytes(Path(value).expanduser(), content)
            if response.headers.get_content_type() != icon.mime_type:
                raise ValueError
            return icon
        except (HTTPException, OSError, RuntimeError, ValueError):
            raise MountedCheckFailed([{"name": "branding", "reason": "startup_icon_unavailable"}]) from None
        finally:
            connection.close()

    def verify(self, port, release, *, attempts=_SLOT_PROBE_ATTEMPTS):
        self.pinned_pid(port, release)
        credential = self.admission.read_text(encoding="utf-8").strip()
        if not credential:
            raise MountedCheckFailed([{"name": "slot", "reason": "missing_portal_admission"}])
        for attempt in range(attempts):
            try:
                self._check_http(port, credential)
                return
            except (OSError, HTTPException):
                if attempt + 1 == attempts:
                    break
                self.pause(1)
        raise MountedCheckFailed([{"name": "slot", "reason": "loopback_unavailable"}])

    def _check_http(self, port, credential):
        connection = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            for suffix in ("/healthz", "/api/v1/revision"):
                connection.request("GET", self.mount_path + suffix, headers={_ADMISSION_HEADER: credential})
                response = connection.getresponse()
                if response.status != 200:
                    if response.status in (502, 503, 504):
                        raise HTTPException()
                    raise MountedCheckFailed([{"name": "slot", "reason": f"http_{response.status}"}])
                response.read(4096)
        finally:
            connection.close()
