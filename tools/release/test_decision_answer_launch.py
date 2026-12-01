"""Exercise one-use Edit answer startup on disposable release slots."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from ci_watch import git
import decision_answer_launch as launch
from decision_answer_launch import DecisionAnswerLaunch, FLAG, SHIM, exec_slot
from deploy_hosted import deploy_once
from operator_deploy import checked_main_receipt, read_main_state, receive_checked_main
from release_plan import ReleaseRejected, copy_release, file_hash, switch_current, write_json
from stage_transfer import extract_transfer, stage_transfer
import test_direct_main as launcher_fixture
import test_release_slots as slot_fixture


CANDIDATE = slot_fixture.CANDIDATE_PORT
PRIOR = slot_fixture.PRIOR_PORT
INVOCATION = "1" * 32
FUTURE = "2099-04-02T19:00:00Z"
PAST = "2000-01-01T00:00:00Z"


class DecisionAnswerLaunchTest(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = slot_fixture.ReleaseSlotsTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.root = fixture.layout.current.parent
        runtime_root = self.enterContext(TemporaryDirectory(prefix="tasks-run-", dir="/tmp"))
        self.runtime = Path(runtime_root) / str(os.getuid())
        self.runtime.mkdir(mode=0o700)
        self.enterContext(patch.object(launch, "_USER_RUNTIME_ROOT", self.runtime.parent))
        self.records = self.root / "private-records"
        self.records.mkdir(mode=0o700)
        self.process = None
        self.restarts = "0"
        self.invocation = INVOCATION
        self.executed = self.root / "fixture-executed"
        self.stopped = []
        self.started = []
        self.fail_stop = False
        self.grant = DecisionAnswerLaunch(
            3042, "a" * 40, "b" * 40, "c" * 40, fixture.base, CANDIDATE, fixture.units[CANDIDATE], FUTURE,
        )
        write_json(fixture.layout.releases / "active-release.json", {
            "manifest": fixture.base, "commit": self.grant.parent, "built_at": PAST, "deployed_at": PAST,
        })
        app = fixture.artifact / "tasks"
        app.write_text(
            'import os\nfrom pathlib import Path\n'
            f'Path({str(self.executed)!r}).write_text(os.environ.get({FLAG!r}, "off"))\n'
        )
        shim = fixture.artifact / SHIM
        shim.parent.mkdir(parents=True)
        shim.write_bytes(Path(__file__).with_name(SHIM.name).read_bytes())
        manifest = fixture.artifact / "SHA256SUMS"
        manifest.write_text(f"{file_hash(app)}  tasks\n{file_hash(shim)}  {SHIM}\n", encoding="ascii")
        fixture.digest = file_hash(manifest)
        fixture.candidate = fixture.layout.releases / fixture.digest
        fixture.entry["candidate"] = fixture.digest
        fixture.entry["checks"][0]["candidate"] = fixture.digest
        fixture.entry["review"]["candidate"] = fixture.digest
        fixture.slots.decision_answer = self.grant
        fixture.slots.claim_records = self.records
        fixture.slots.run = self.systemd
        fixture.slots._check_http.side_effect = self.probe
        self.addCleanup(self.finish_child)
        self.receipt = self.records / f"decision-answer-launch-{self.grant.decision_event}.json"

    def authenticate_peer(self):
        if hasattr(socket, "SO_PEERCRED"):
            return patch("decision_answer_launch.peer_identity", wraps=launch.peer_identity)
        # The operator path uses Linux SO_PEERCRED. Model the kernel identity on other hosts.
        return patch("decision_answer_launch.peer_identity", side_effect=lambda _: (self.process.pid, os.getuid()))

    def finish_child(self):
        if self.process is not None:
            result = self.process.wait(timeout=8)
            self.assertEqual(result, 0)
            self.process = None

    def systemd(self, arguments, **options):
        fixture = self.fixture
        if arguments[0] == "systemd-run":
            self.finish_child()
            port = int(arguments[-1])
            self.assertEqual(port, CANDIDATE)
            unit = fixture.units[port]
            self.assertIn("--property=Restart=on-failure", arguments)
            self.assertIn(f"--property=EnvironmentFile={fixture.settings['environment_file']}", arguments)
            pinned = fixture.candidate
            self.assertIn(f"--property=WorkingDirectory={pinned}", arguments)
            command = arguments[arguments.index(Path(sys.executable)):]
            gated = pinned / SHIM in command
            env = {**os.environ, "INVOCATION_ID": self.invocation}
            env.pop(FLAG, None)
            if gated:
                address = Path(command[command.index(pinned / SHIM) + 1])
                self.assertEqual(address.parent.parent, self.runtime)
                self.assertEqual(stat.S_IMODE(address.parent.stat().st_mode), 0o700)
                self.assertTrue(address.is_socket())
                self.broker_address = address
                env[FLAG] = "1"  # The wrapper must remove inherited values before checking the grant.
            self.command = command
            self.process = subprocess.Popen(command, cwd=pinned, env=env)
            self.pid = self.process.pid
            fixture.processes[unit] = pinned
            self.started.append((port, gated))
            return subprocess.CompletedProcess(arguments, 0, stdout="")
        unit = arguments[3]
        if arguments[:3] == ["systemctl", "--user", "stop"]:
            if self.fail_stop:
                raise subprocess.CalledProcessError(1, arguments)
            self.finish_child()
            fixture.processes.pop(unit, None)
            self.stopped.append(unit)
            return subprocess.CompletedProcess(arguments, 0, stdout="")
        if unit == fixture.units[CANDIDATE]:
            location = fixture.processes.get(unit)
            if "--property=InvocationID" in arguments:
                output = (f"WorkingDirectory={location}\nMainPID={self.pid}\nActiveState=active\n"
                          f"InvocationID={self.invocation}\nNRestarts={self.restarts}\n")
                return subprocess.CompletedProcess(arguments, 0, stdout=output)
            if "--property=WorkingDirectory" in arguments and "--value" in arguments:
                return subprocess.CompletedProcess(arguments, 0, stdout=f"{location or ''}\n")
        return fixture.systemd(arguments, **options)

    def probe(self, port, credential):
        if port == CANDIDATE:
            self.finish_child()
        self.fixture.direct_check(port, credential)

    def test_first_process_claims_and_restarted_process_defaults_off(self):
        with self.authenticate_peer():
            result = self.fixture.release()
        self.assertEqual((result["status"], result["active"]), ("released", self.fixture.digest))
        self.assertEqual(self.executed.read_text(), "1")
        self.assertEqual(self.started, [(CANDIDATE, True)])
        self.assertFalse(self.broker_address.parent.exists())
        self.assertEqual(result["decision_answer_launch"], {
            "decision_event": self.grant.decision_event, "status": "confirmed", "invocation": INVOCATION, "pid": self.pid,
        })
        saved = json.loads(self.receipt.read_text())
        self.assertEqual({key: saved[key] for key in asdict(self.grant)}, asdict(self.grant))
        self.assertEqual((saved["candidate"], saved["invocation"]), (self.fixture.digest, INVOCATION))
        self.assertGreater(saved["pid"], 0)

        # A service manager restart reuses exactly the retired socket path and launcher arguments.
        subprocess.run(self.command, cwd=self.fixture.candidate,
                       env={**os.environ, "INVOCATION_ID": "2" * 32, FLAG: "1"}, check=True, timeout=8)
        self.assertEqual(self.executed.read_text(), "off")
        self.assertEqual(json.loads(self.receipt.read_text()), saved)

    def test_attended_start_requires_a_private_user_runtime_directory(self):
        self.runtime.chmod(0o755)
        result = self.fixture.release()
        self.assertEqual((result["status"], result["active"]), ("rejected", self.fixture.base))
        self.assertEqual(self.fixture.slots.selected(), PRIOR)
        self.assertEqual(self.started, [])
        self.assertFalse(self.receipt.exists())

    def test_automatic_restart_without_a_prior_wrapper_cannot_claim(self):
        self.invocation = "2" * 32
        self.restarts = "1"
        with self.authenticate_peer() as peer:
            result = self.fixture.release()
        peer.assert_not_called()
        self.assertEqual((result["status"], result["reason_code"]), ("rejected", "decision_answer_launch"))
        self.assertEqual(result["decision_answer_launch"]["status"], "initial_identity_unavailable")
        self.assertEqual(self.fixture.slots.selected(), PRIOR)
        self.assertEqual(self.executed.read_text(), "off")
        self.assertFalse(self.receipt.exists())

    def test_wrong_kernel_peer_or_missing_manager_identity_defaults_off(self):
        self.fixture.candidate.mkdir()
        copy_release(self.fixture.artifact, self.fixture.candidate, self.fixture.digest)
        for pid_offset, uid_offset, restarts in ((1, 0, "0"), (0, 1, "0"), (0, 0, "")):
            with self.subTest(pid_offset=pid_offset, uid_offset=uid_offset, restarts=restarts):
                self.restarts = restarts
                with (
                    patch("decision_answer_launch.peer_identity",
                          side_effect=lambda _: (self.pid + pid_offset, os.getuid() + uid_offset)),
                    self.assertRaisesRegex(ReleaseRejected, "did not confirm"),
                ):
                    self.fixture.slots._launch(CANDIDATE, self.fixture.candidate, decision_answer=self.grant)
                self.finish_child()
                status = "peer_identity_mismatch" if restarts else "initial_identity_unavailable"
                self.assertEqual(self.fixture.slots.decision_answer_result["status"], status)
                self.assertEqual(self.executed.read_text(), "off")
                self.assertFalse(self.receipt.exists())

    def test_child_interrupted_after_durable_claim_cannot_rearm(self):
        claim = DecisionAnswerLaunch.claim

        def interrupted(grant, *args):
            granted = claim(grant, *args)
            self.process.kill()
            self.assertLess(self.process.wait(timeout=8), 0)
            self.process = None
            return granted

        with self.authenticate_peer(), patch.object(DecisionAnswerLaunch, "claim", autospec=True,
                                                   side_effect=interrupted):
            result = self.fixture.release()
        self.assertEqual((result["status"], result["reason_code"]), ("rejected", "decision_answer_launch"))
        self.assertIn(result["decision_answer_launch"]["status"], {"claim_unavailable", "child_unconfirmed"})
        self.assertTrue(self.receipt.is_file())
        self.assertFalse(self.executed.exists())
        subprocess.run(self.command, cwd=self.fixture.candidate,
                       env={**os.environ, "INVOCATION_ID": "2" * 32, FLAG: "1"}, check=True, timeout=8)
        self.assertEqual(self.executed.read_text(), "off")

    def test_rejection_and_rollback_retire_only_the_gated_candidate(self):
        with self.authenticate_peer():
            result = self.fixture.release(lambda digest: digest == self.fixture.base)
        self.assertEqual((result["status"], result["active"]), ("rolled_back", self.fixture.base))
        self.assertEqual(self.fixture.slots.selected(), PRIOR)
        self.assertEqual(self.fixture.layout.current.resolve(), self.fixture.previous)
        self.assertEqual(self.stopped, [self.fixture.units[CANDIDATE]])
        self.assertIn(self.fixture.units[PRIOR], self.fixture.processes)
        self.assertTrue(self.receipt.is_file())

    def test_failed_candidate_probe_retires_gated_candidate(self):
        self.fixture.unhealthy_slot = CANDIDATE
        with self.authenticate_peer():
            result = self.fixture.release()
        self.assertEqual((result["status"], result["reason_code"]), ("rejected", "candidate_slot_unavailable"))
        self.assertEqual(self.fixture.slots.selected(), PRIOR)
        self.assertEqual(self.stopped, [self.fixture.units[CANDIDATE]])
        self.assertTrue(self.receipt.is_file())

    def test_operator_interruption_before_or_after_claim_response_does_not_rearm(self):
        for consumed in (False, True):
            with self.subTest(consumed=consumed):
                self.fixture.journal = self.root / f"interrupted-{consumed}.activation"
                self.fixture.slots.decision_answer = replace(self.grant, decision_event=self.grant.decision_event + consumed)
                grant = self.fixture.slots.decision_answer
                receipt = self.records / f"decision-answer-launch-{grant.decision_event}.json"

                def interrupt(*args, **kwargs):
                    if consumed:
                        DecisionAnswerLaunch.claim(grant, self.records, self.fixture.digest, (self.invocation, self.process.pid))
                    raise KeyboardInterrupt

                with patch("release_slots.accept_claim", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
                    self.fixture.release()
                self.finish_child()
                self.assertEqual(self.executed.read_text(), "off")
                self.assertEqual(receipt.exists(), consumed)
                result = self.fixture.release()
                self.assertEqual((result["status"], result["reason_code"]), ("rejected", "activation_interrupted"))
                self.assertEqual(self.fixture.slots.selected(), PRIOR)
                self.assertEqual(self.stopped[-1], self.fixture.units[CANDIDATE])
                self.assertEqual(self.started[-1], (CANDIDATE, True))

    def test_expired_grant_off_even_after_attendant_replies(self):
        launched = Mock()
        connection = Mock()
        connection.recv.return_value = b"1"
        with (
            patch.dict(os.environ, {FLAG: "1", "INVOCATION_ID": INVOCATION}),
            patch("decision_answer_launch.socket.socket") as create,
            patch("decision_answer_launch.deadline_open", side_effect=[True, False]),
        ):
            create.return_value.__enter__.return_value = connection
            exec_slot("/unused", FUTURE, ["tasks"], execve=launched)
        self.assertNotIn(FLAG, launched.call_args.args[2])
        connection.sendall.assert_called_once_with(INVOCATION.encode() + b"\n")

    def test_attended_recovery_rolls_back_healthy_selected_candidate_after_interruption(self):
        def interrupt(digest):
            self.assertEqual(digest, self.fixture.digest)
            self.assertEqual(self.fixture.slots.selected(), CANDIDATE)
            raise KeyboardInterrupt

        with self.authenticate_peer(), self.assertRaises(KeyboardInterrupt):
            self.fixture.release(interrupt)
        self.assertTrue(self.receipt.is_file())
        self.assertEqual(self.fixture.layout.current.resolve(), self.fixture.candidate)
        self.fixture.slots.decision_answer = None
        result = self.fixture.release()
        self.assertEqual((result["status"], result["reason_code"], result["active"]),
                         ("rolled_back", "activation_interrupted", self.fixture.base))
        self.assertEqual(result["decision_answer_launch"]["status"], "interrupted")
        self.assertEqual((self.fixture.slots.selected(), self.fixture.layout.current.resolve()), (PRIOR, self.fixture.previous))
        self.assertEqual(self.stopped, [self.fixture.units[CANDIDATE]])

    def test_unrelated_checked_tip_waits_for_original_attended_recovery(self):
        fixture = self.fixture
        config = {"queue": str(self.root / "queue"), "queue_ticket": "T-3042"}
        commit, later = self.grant.commit, "d" * 40
        original = checked_main_receipt(config, commit)
        unrelated = checked_main_receipt(config, later)
        archive = self.root / "attended.tar"
        stage_transfer(fixture.artifact, fixture.digest, archive)
        later_artifact = self.root / "next-artifact"
        later_digest = fixture.make_artifact(
            later_artifact, f'from pathlib import Path\nPath({str(self.executed)!r}).write_text("off")\n',
        )
        later_archive = self.root / "next.tar"
        stage_transfer(later_artifact, later_digest, later_archive)
        verify = Mock(side_effect=lambda _artifact, job: [{
            "schema_version": 1, "status": "pass", "manifest_sha256": job["candidate"],
            "checks": [{"status": "pass"}],
        }])

        def submit(target, staged, digest, base, healthy=fixture.smoke):
            fixture.journal = checked_main_receipt(config, target).with_suffix(".activation")
            with staged.open("rb") as source:
                return receive_checked_main(
                    config, fixture.layout, target, digest, base, source, verify, self.fail, healthy,
                    slots=fixture.slots,
                )

        with self.authenticate_peer(), self.assertRaises(KeyboardInterrupt):
            submit(commit, archive, fixture.digest, fixture.base, Mock(side_effect=KeyboardInterrupt))
        self.assertFalse(original.exists())
        self.assertEqual(fixture.layout.current.resolve(), fixture.candidate)
        self.assertEqual(self.executed.read_text(), "1")
        self.assertEqual(fixture.slots.selected(), CANDIDATE)
        fixture.slots.decision_answer = None
        fixture.slots.decision_answer_result = None
        for cross_tip in (
            lambda: read_main_state(config, fixture.layout, later),
            lambda: submit(later, later_archive, later_digest, fixture.digest),
        ):
            with self.assertRaisesRegex(ReleaseRejected, original.with_suffix(".activation").name) as refused:
                cross_tip()
            self.assertEqual(refused.exception.code, "activation_unreconciled")
        for archive_input, digest, base in ((later_archive, later_digest, fixture.base),
                                            (archive, fixture.digest, fixture.digest)):
            with self.assertRaisesRegex(ReleaseRejected, "original candidate and base") as refused:
                submit(commit, archive_input, digest, base)
            self.assertEqual(refused.exception.code, "activation_unreconciled")
            self.assertFalse(original.exists())
        self.assertFalse(unrelated.exists())
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(self.started, [(CANDIDATE, True)])

        def assert_failure_stays_fenced(outcome):
            self.assertFalse(original.exists())
            for cross_tip in (
                lambda: read_main_state(config, fixture.layout, later),
                lambda: submit(later, later_archive, later_digest, fixture.base),
            ):
                with self.assertRaisesRegex(ReleaseRejected, original.with_suffix(".activation").name):
                    cross_tip()
            diagnostics = sorted(original.parent.glob(f"{original.stem}.attended-failure-*.json"))
            self.assertIn(outcome, [json.loads(path.read_text()) for path in diagnostics])
            return {path: path.read_bytes() for path in diagnostics}

        with patch.object(fixture.slots, "selected", side_effect=ReleaseRejected("Invalid selector.", "slot_selector")):
            unknown_active = submit(commit, archive, fixture.digest, fixture.base)
        self.assertEqual((unknown_active["status"], unknown_active["reason_code"]), ("rejected", "slot_selector"))
        self.assertNotIn("active", unknown_active)
        prior_diagnostics = assert_failure_stays_fenced(unknown_active)

        with patch.object(fixture.slots, "ensure_running", side_effect=OSError):
            failed_rollback = submit(commit, archive, fixture.digest, fixture.base)
        self.assertEqual(failed_rollback["status"], "rollback_failed")
        self.assertEqual(fixture.slots.selected(), CANDIDATE)
        first_diagnostics = assert_failure_stays_fenced(failed_rollback)

        self.fail_stop = True
        failed_cleanup = submit(commit, archive, fixture.digest, fixture.base)
        self.assertEqual(failed_cleanup["candidate_cleanup_failure"]["slot_failure"],
                         {"stage": "stop", "reason": "nonzero_exit", "returncode": 1})
        self.assertEqual(fixture.slots.selected(), PRIOR)
        self.assertIn(fixture.units[CANDIDATE], fixture.processes)
        all_diagnostics = assert_failure_stays_fenced(failed_cleanup)
        self.assertEqual(len(all_diagnostics), 3)
        self.assertEqual({path: path.read_bytes() for path in prior_diagnostics}, prior_diagnostics)
        self.assertEqual({path: path.read_bytes() for path in first_diagnostics}, first_diagnostics)

        self.fail_stop = False
        restored = submit(commit, archive, fixture.digest, fixture.base)
        self.assertEqual((restored["status"], restored["active"]), ("rejected", fixture.base))
        self.assertNotIn("candidate_cleanup_failure", restored)
        self.assertEqual({path: path.read_bytes() for path in all_diagnostics}, all_diagnostics)
        self.assertEqual(read_main_state(config, fixture.layout, commit)["outcome"], restored)
        original_evidence = {path: path.read_bytes() for path in (original, original.with_suffix(".activation"))}
        self.assertEqual((fixture.slots.selected(), fixture.layout.current.resolve()), (PRIOR, fixture.previous))
        self.assertNotIn(fixture.units[CANDIDATE], fixture.processes)
        self.assertEqual(verify.call_count, 1)

        older_ordinary = checked_main_receipt(config, "e" * 40).with_suffix(".activation")
        write_json(older_ordinary, {"candidate": later_digest})
        self.assertIsNone(read_main_state(config, fixture.layout, later)["outcome"])
        fixture.candidate = fixture.layout.releases / later_digest
        outcome = submit(later, later_archive, later_digest, fixture.base)
        self.assertEqual((outcome["status"], outcome["active"]), ("released", later_digest))
        self.assertEqual(self.started, [(CANDIDATE, True), (CANDIDATE, False)])
        self.assertEqual(self.executed.read_text(), "off")
        self.assertEqual({path: path.read_bytes() for path in original_evidence}, original_evidence)
        self.assertTrue(older_ordinary.is_file())

    def test_legacy_failed_attended_terminals_keep_receipts_and_fence_releases(self):
        fixture = self.fixture
        config = {"queue": str(self.root / "queue"), "queue_ticket": "T-3042"}
        commit, later = self.grant.commit, "f" * 40
        original = checked_main_receipt(config, commit)
        original.parent.mkdir(parents=True)
        archive = self.root / "legacy.tar"
        stage_transfer(fixture.artifact, fixture.digest, archive)
        journal = original.with_suffix(".activation")
        write_json(journal, {"decision_answer_launch": self.grant.decision_event})

        def submit(target):
            with archive.open("rb") as source:
                return receive_checked_main(config, fixture.layout, target, fixture.digest, fixture.base, source,
                                            self.fail, self.fail, fixture.smoke, slots=fixture.slots)

        for outcome in ({"status": "rollback_failed"},
                        {"status": "rolled_back", "candidate_cleanup_failure": {"failure": "SlotCommandFailed"}}):
            write_json(original, {**outcome, "commit": commit, "candidate": fixture.digest, "base": fixture.base})
            saved = original.read_bytes()
            journal_bytes = journal.read_bytes()
            for target in (commit, later):
                with self.subTest(status=outcome["status"], target=target):
                    with self.assertRaisesRegex(ReleaseRejected, "attended Pi activation"):
                        read_main_state(config, fixture.layout, target)
                    with self.assertRaisesRegex(ReleaseRejected, "attended Pi activation"):
                        submit(target)
            self.assertEqual(original.read_bytes(), saved)
            self.assertEqual(journal.read_bytes(), journal_bytes)
            self.assertFalse(checked_main_receipt(config, later).exists())

        journal.rename(self.root / "retained-legacy.activation")
        saved_attended = {"status": "rollback_failed", "commit": commit, "candidate": fixture.digest,
                          "base": fixture.base, "decision_answer_launch": {"decision_event": self.grant.decision_event}}
        write_json(original, saved_attended)
        saved = original.read_bytes()
        for ordinary_journal in (False, True):
            if ordinary_journal:
                write_json(journal, {"candidate": fixture.digest})
            for target in (commit, later):
                with self.subTest(ordinary_journal=ordinary_journal, target=target):
                    with self.assertRaisesRegex(ReleaseRejected, "attended Pi activation"):
                        read_main_state(config, fixture.layout, target)
                    with self.assertRaisesRegex(ReleaseRejected, "attended Pi activation"):
                        submit(target)
            self.assertEqual(original.read_bytes(), saved)
            self.assertFalse(checked_main_receipt(config, later).exists())

        # A persisted failure in an ordinary release still returns the original saved result.
        saved_ordinary = {"status": "rollback_failed", "commit": commit, "candidate": fixture.digest, "base": fixture.base}
        write_json(original, saved_ordinary)
        self.assertEqual(read_main_state(config, fixture.layout, commit)["outcome"], saved_ordinary)
        self.assertEqual(submit(commit), saved_ordinary)
        self.assertIsNone(read_main_state(config, fixture.layout, later)["outcome"])

    def test_initial_process_identity_must_survive_local_and_mounted_probes(self):
        for stage in ("local", "mounted"):
            with self.subTest(stage=stage), self.authenticate_peer():
                self.fixture.journal = self.root / f"changed-{stage}.activation"
                decision_event = self.grant.decision_event + (stage == "mounted")
                self.fixture.slots.decision_answer = replace(self.grant, decision_event=decision_event)
                self.restarts = "0"

                def local(port, credential):
                    self.probe(port, credential)
                    if port == CANDIDATE and stage == "local":
                        self.restarts = "1"

                def mounted(digest):
                    if digest == self.fixture.digest:
                        self.restarts = "1"
                    return True

                self.fixture.slots._check_http.side_effect = local
                result = self.fixture.release(mounted)
                self.assertEqual(result["status"], "rejected" if stage == "local" else "rolled_back")
                self.assertEqual(result["decision_answer_launch"]["status"], "initial_process_changed")
                self.assertEqual(self.fixture.slots.selected(), PRIOR)

    def test_same_decision_consumes_once_under_concurrent_and_replayed_claims(self):
        def compete(pid):
            try:
                return self.grant.claim(self.records, self.fixture.digest, (INVOCATION, pid))
            except FileExistsError:
                return False

        with ThreadPoolExecutor(max_workers=4) as attempts:
            self.assertEqual(sum(attempts.map(compete, range(10, 14))), 1)
        self.assertFalse(compete(15))

    def test_replayed_grant_is_rejected_before_switching_either_pointer(self):
        self.assertTrue(self.grant.claim(self.records, self.fixture.digest, (INVOCATION, 123)))
        with self.authenticate_peer():
            result = self.fixture.release()
        self.assertEqual((result["status"], result["active"]), ("rejected", self.fixture.base))
        self.assertEqual(result["decision_answer_launch"]["status"], "already_consumed")
        self.assertEqual((self.fixture.slots.selected(), self.fixture.layout.current.resolve()), (PRIOR, self.fixture.previous))
        self.assertEqual(self.executed.read_text(), "off")
        self.assertEqual(json.loads(self.receipt.read_text())["pid"], 123)

    def test_gate_checks_base_slot_unit_deadline_and_private_input_before_start(self):
        cases = (
            ({"port": PRIOR}, "decision_answer_slot"), ({"unit": "other.service"}, "decision_answer_slot"),
            ({"parent": self.grant.commit}, "decision_answer_base"), ({"base": "8" * 64}, "decision_answer_base"),
            ({"expires_at": PAST}, "decision_answer_expired"),
        )
        for overrides, code in cases:
            with self.subTest(code=code):
                self.fixture.slots.decision_answer = replace(self.grant, **overrides)
                with self.assertRaises(ReleaseRejected) as error:
                    self.fixture.release()
                self.assertEqual(error.exception.code, code)
                self.assertFalse(self.fixture.journal.exists())
                self.assertEqual(self.started, [])
        path = self.root / "grant.json"
        write_json(path, asdict(self.grant))
        self.assertEqual(DecisionAnswerLaunch.read(path), self.grant)
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "private"):
            DecisionAnswerLaunch.read(path)

    def test_ordinary_launch_and_slot_restore_never_enter_the_gate(self):
        self.fixture.slots.decision_answer = None
        with patch("release_slots.attended_socket") as gate:
            result = self.fixture.release()
            self.assertEqual(result["status"], "released")
            self.assertEqual(self.started, [(CANDIDATE, False)])
            self.fixture.processes.pop(self.fixture.units[CANDIDATE])
            self.fixture.slots.restore_selected(self.fixture.layout)
            gate.assert_not_called()
        self.assertEqual(self.started, [(CANDIDATE, False), (CANDIDATE, False)])
        self.assertEqual(self.executed.read_text(), "off")
        self.assertFalse(self.receipt.exists())


class DecisionAnswerHostedTest(unittest.TestCase):
    def test_exact_fresh_hosted_transfer_preserves_checked_manifest_and_result(self):
        fixture = launcher_fixture.MainReleaseTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        layout, base = fixture.prepare_target()
        repo = fixture.ci.repo
        parent = git(repo, "rev-parse", "HEAD").decode().strip()
        fixture.ci.write("web/src/title.txt", "Attended fixture.")
        commit = fixture.ci.commit("Attended protected release")
        tree = git(repo, "rev-parse", "HEAD^{tree}").decode().strip()
        fixture.config.update(github={"repo": "fixture/taskboard"}, slots={})
        decision = DecisionAnswerLaunch(3042, commit, tree, parent, base, CANDIDATE, "fixture-b.service", FUTURE)
        transfer = []

        def operate(config, record, *, checked_main, read_state=False, **options):
            self.assertEqual(checked_main, commit)
            if read_state:
                self.assertEqual(options, {})
                return {"active": base, "outcome": None}
            self.assertEqual(options["base"], base)
            self.assertEqual(options["decision_answer"], decision)
            candidate = options["candidate"]
            staged = fixture.root / "transfer"
            staged.mkdir()
            extract_transfer(options["source"], staged, candidate)
            release = layout.releases / candidate
            staged.rename(release)
            switch_current(layout.current, release)
            transfer.append(candidate)
            return {"status": "released", "commit": commit, "candidate": candidate, "active": candidate,
                    "at": PAST}

        with (
            patch("deploy_hosted.run_matrix", return_value={"status": "pass"}) as matrix,
            patch("deploy_hosted.verify_policy_receipt") as verify,
        ):
            result = deploy_once(fixture.config, tip=lambda _: commit, fetch=Mock(), trust_protected_merge=True,
                                 operate=operate, decision_answer=decision)
        candidate, = transfer
        self.assertEqual((result["status"], result["active"]), ("released", candidate))
        self.assertEqual((result["evidence"]["build"]["commit"], result["evidence"]["build"]["candidate"]),
                         (commit, candidate))
        matrix.assert_called_once()
        verify.assert_called_once()

    def test_attended_path_rejects_wrong_tip_or_git_pair_before_build_and_wrong_manifest_before_fetch(self):
        fixture = launcher_fixture.MainReleaseTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        _, base = fixture.prepare_target()
        repo = fixture.ci.repo
        parent = git(repo, "rev-parse", "HEAD").decode().strip()
        fixture.ci.write("web/src/title.txt", "Checked fixture.")
        commit = fixture.ci.commit("Fictional protected release")
        tree = git(repo, "rev-parse", "HEAD^{tree}").decode().strip()
        fixture.config.update(github={"repo": "fixture/taskboard"}, slots={})
        grant = DecisionAnswerLaunch(3042, commit, tree, parent, base, CANDIDATE, "fixture-b.service", FUTURE)
        merge = git(repo, "commit-tree", tree, "-p", commit, "-p", parent, "-m", "Fictional two-parent merge").decode().strip()
        with patch("deploy_hosted.build_checked_commit") as build:
            with self.assertRaisesRegex(ReleaseRejected, "sole Git parent"):
                deploy_once(fixture.config, tip=lambda _: merge, fetch=Mock(), trust_protected_merge=True,
                            operate=Mock(return_value={"active": base, "outcome": None}),
                            decision_answer=replace(grant, commit=merge, parent=commit))
            build.assert_not_called()
        for change, pattern in (
            ({"commit": "c" * 40}, "protected tip"),
            ({"tree": "b" * 40}, "candidate tree"),
            ({"parent": "a" * 40}, "sole Git parent"),
            ({"base": "8" * 64}, "active manifest"),
        ):
            fetch = Mock()
            with self.subTest(change=change), patch("deploy_hosted.build_checked_commit") as build:
                with self.assertRaisesRegex(ReleaseRejected, pattern):
                    deploy_once(fixture.config, tip=lambda _: commit, fetch=fetch, trust_protected_merge=True,
                                operate=Mock(return_value={"active": base, "outcome": None}),
                                decision_answer=replace(grant, **change))
                build.assert_not_called()
            if "commit" in change or "base" in change:
                fetch.assert_not_called()
            else:
                fetch.assert_called_once()
