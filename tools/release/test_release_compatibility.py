"""Public synthetic release compatibility checks."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from admit_review import enqueue_admitted
from compatibility_fixture import (
    MANIFEST, CompatibilityFailure, actions, cli, fixture_server, read_json, seed, verify_cli,
    verify_contract, verify_queue,
)
from hosted_compatibility import QUALIFICATION, STEP, WORKFLOW
from release_compatibility import (
    PUBLIC_SCHEMA, SCHEMA, certificate, run_matrix, supported_clients,
    verify_create_retirement, verify_missing_action, verify_policy_receipt, verify_receipt,
)
from release_plan import ReleaseRejected


SOURCE = Path(__file__).resolve().parents[2]
BASE, HEAD, LEGACY = "a" * 64, "b" * 64, "c" * 64


def fixture_receipt(base=BASE):
    cases = [("candidate", HEAD, base), ("legacy", LEGACY, HEAD), ("predecessor", base, HEAD)]
    return {
        "schema": SCHEMA, "status": "pass", "candidate": HEAD, "base": base,
        "pairings": [{"client": client, "server": server, "roles": [role], "workflow": "start-wait-resume"}
                     for role, client, server in cases],
        "browser": {"client": base, "server": HEAD, "rendered": True, "assets": {"fixture.js": "d" * 64}},
    }


class ReleaseCompatibilityTest(unittest.TestCase):
    def test_hosted_qualification_workflow_is_optional_and_uses_pinned_public_inputs(self):
        workflow = (SOURCE / WORKFLOW).read_text(encoding="utf-8")
        match = re.search(r"(?ms)^  public-release-qualification:\n(.*?)(?=^  \S|\Z)", workflow)
        self.assertIsNotNone(match)
        job = match.group(1)
        header, steps = job.split("\n    steps:\n", 1)
        guard = header.split("\n    if: >-\n", 1)[1].split("\n    continue-on-error:", 1)[0]
        self.assertEqual(" ".join(guard.split()),
                         "github.event_name == 'push' && github.ref == 'refs/heads/main' && github.ref_protected && "
                         "github.event.created == false && github.event.deleted == false && github.event.forced == false")
        self.assertIn(f"name: {QUALIFICATION}\n", header)
        self.assertIn("\n    continue-on-error: true\n    permissions:\n      contents: read\n", header)
        self.assertNotIn("continue-on-error:", steps)
        self.assertNotIn("public-release-qualification", workflow[:match.start()] + workflow[match.end():])
        self.assertEqual(steps.count("persist-credentials: false"), 2)
        self.assertNotIn("GITHUB_TOKEN", steps)
        self.assertNotIn("secrets.", steps)
        for pin in (
            "ref: c343a1494b0fc8162495638799a72158af5a701a",
            "debian@sha256:65d15c0ac2dd6639a130a05ffaf36b9d60697ef8d07125d79aecaaa9871bc97b",
            "--volume \"$GITHUB_EVENT_PATH:/push.json:ro\"",
            "--env GITHUB_EVENT_PATH=/push.json",
            "sre38/stage.py stage",
            f"name: {STEP}\n",
            "replay_public_ci.sh /candidate /state /fixture/tools/release/sre38 --notice",
        ):
            with self.subTest(pin=pin):
                self.assertIn(pin, steps)

    def test_only_paired_highlights_retirement_is_development_compatible(self):
        action = {"endpoint": {"method": "GET", "path": "/tasks/api/v1/raft/context"},
                  "parameters": {"detail": {"type": "string", "required": False}}}
        previous = {name: action for name in ("context", "highlights", "set-highlights")}
        current = {"context": action}
        self.assertTrue(verify_contract(previous, current, development_fix_forward=True))
        with self.assertRaisesRegex(CompatibilityFailure, "missing"):
            verify_contract(previous, current)
        for retained in ("highlights", "set-highlights"):
            with self.assertRaisesRegex(CompatibilityFailure, "missing"):
                verify_contract(previous, {**current, retained: action}, development_fix_forward=True)
        with self.assertRaisesRegex(CompatibilityFailure, "missing"):
            verify_contract(previous, {}, development_fix_forward=True)
        for path, value in (
            (("endpoint", "path"), "/changed"),
            (("endpoint", "method"), "POST"),
            (("parameters", "detail", "type"), "boolean"),
            (("parameters", "detail", "required"), True),
        ):
            changed = deepcopy(current)
            field = changed["context"]
            for key in path[:-1]:
                field = field[key]
            field[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(CompatibilityFailure):
                verify_contract(previous, changed, development_fix_forward=True)
        receipt = fixture_receipt()
        receipt["pairings"][0]["retired_highlights"] = True
        verify_receipt(receipt, HEAD, BASE, legacy=LEGACY, development_fix_forward=True)
        with self.assertRaisesRegex(CompatibilityFailure, "development fix-forward"):
            verify_receipt(receipt, HEAD, BASE, legacy=LEGACY)

    def test_silent_acceptance_of_a_retired_key_fails_qualification(self):
        old = {"create-task": {"parameters": {"request_key": {"type": "string", "required": False}}}}
        current = {"create-task": {"parameters": {}}}
        with (patch("release_compatibility.read_json", return_value={"revision": 1}),
              patch("release_compatibility.io_action", return_value={"receipt": "created"}) as send,
              self.assertRaisesRegex(CompatibilityFailure, "accepted a retired")):
            verify_create_retirement(old, current, ("old", "cookie"), ("candidate", "cookie"))
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args_list[0].kwargs["data"], send.call_args_list[1].kwargs["data"])

    def test_only_the_refused_optional_create_key_can_be_retired(self):
        key = {"type": "string", "required": False}
        action = {"endpoint": {"method": "POST", "path": "/tasks/api/v1/raft/create-task"},
                  "parameters": {"request_key": key, "brief": key}}
        previous = {"create-task": action, "raise-attention": deepcopy(action)}
        current = deepcopy(previous)
        del current["create-task"]["parameters"]["request_key"]
        with self.assertRaisesRegex(CompatibilityFailure, "request_key"):
            verify_contract(previous, current)
        verify_contract(previous, current, create_key_refused=True)
        for name, field in (("create-task", "brief"), ("raise-attention", "request_key")):
            changed = deepcopy(current)
            del changed[name]["parameters"][field]
            with self.assertRaisesRegex(CompatibilityFailure, field):
                verify_contract(previous, changed, create_key_refused=True)
        for change in ({"type": "boolean"}, {"required": True}):
            prior = deepcopy(previous)
            prior["create-task"]["parameters"]["request_key"] = dict(key, **change)
            with self.assertRaisesRegex(CompatibilityFailure, "request_key"):
                verify_contract(prior, current, create_key_refused=True)
        current["create-task"]["parameters"]["request_key"] = dict(key, type="boolean")
        with self.assertRaisesRegex(CompatibilityFailure, "request_key"):
            verify_contract(previous, current, create_key_refused=True)

    def test_mounted_shared_cli_keeps_its_default_routes_and_receipts(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with fixture_server(sys.executable, SOURCE, root / "board", *certificate(root)) as server:
                origin, cookie, database, env = server
                actor = seed(sys.executable, SOURCE, origin, cookie, database)
                manifest = actions(read_json(origin, MANIFEST))
                verify_queue(origin, cookie)
                verify_cli(sys.executable, SOURCE, env, origin, cookie, actor)
        added = deepcopy(manifest)
        added["context"]["parameters"]["detail"] = {"type": "string", "required": False}
        verify_contract(manifest, added)
        added["context"]["parameters"]["detail"]["required"] = True
        with self.assertRaisesRegex(CompatibilityFailure, "added required parameter"):
            verify_contract(manifest, added)

    def test_original_cli_resumes_an_exact_ticket_wait_recorded_by_the_server(self):
        def retained_cli(python, client, env, *arguments):
            if arguments[0] in {"list", "next"}:
                arguments += ("--project", "T")
            if arguments[0] == "wait":
                self.fail("The original CLI only accepts --on and cannot submit an exact ticket wait")
            return cli(python, client, env, *arguments)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            with fixture_server(sys.executable, SOURCE, root / "board", *certificate(root)) as server:
                origin, cookie, database, env = server
                actor = seed(sys.executable, SOURCE, origin, cookie, database)
                with patch("compatibility_fixture.cli", side_effect=retained_cli):
                    verify_cli(sys.executable, SOURCE, env, origin, cookie, actor, legacy=True)

    def test_first_release_client_is_required_after_bootstrap_and_pins_are_verified(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "tasks").write_text("synthetic fixture\n")
            manifest = root / "SHA256SUMS"
            manifest.write_text(f"{sha256((root / 'tasks').read_bytes()).hexdigest()}  tasks\n")
            digest = sha256(manifest.read_bytes()).hexdigest()
            input_pin = {"artifact": str(root), "manifest": digest}
            policy = {"legacy_client": input_pin}
            with self.assertRaisesRegex(CompatibilityFailure, "retained first real client"):
                supported_clients(policy, root, digest)
            clients = supported_clients({**policy, "first_real_client": input_pin}, root, digest)
            self.assertEqual(clients[digest]["roles"], ["legacy", "predecessor", "first-real"])
            (root / "tasks").write_text("changed fixture")
            with self.assertRaises(ReleaseRejected):
                supported_clients({**policy, "first_real_client": input_pin}, root, digest)

    def test_manual_receipt_needs_exact_pins_and_every_required_pairing(self):
        receipt = fixture_receipt()
        verify_receipt(receipt, HEAD, BASE, legacy=LEGACY)
        with self.assertRaisesRegex(CompatibilityFailure, "exact candidate and base"):
            verify_receipt(receipt, HEAD, "e" * 64, legacy=LEGACY)
        with self.assertRaisesRegex(CompatibilityFailure, "required client pairing"):
            verify_receipt(receipt, HEAD, BASE, legacy=LEGACY, first_real=BASE)
        with self.assertRaisesRegex(CompatibilityFailure, "required unavailable action"):
            verify_receipt(receipt, HEAD, BASE, legacy=LEGACY, unavailable_action="fixture-new")
        receipt["pairings"][0]["unavailable_action"] = "fixture-new"
        verify_receipt(receipt, HEAD, BASE, legacy=LEGACY, unavailable_action="fixture-new")
        receipt["browser"] = {"client": BASE, "server": HEAD, "omitted": "Fixture has no web bundle."}
        with self.assertRaisesRegex(CompatibilityFailure, "predecessor browser"):
            verify_receipt(receipt, HEAD, BASE, legacy=LEGACY)
        verify_receipt(receipt, HEAD, BASE, legacy=LEGACY, browser_required=False)

    def test_public_proof_reuses_only_matching_pairings_and_keeps_retained_checks(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            candidate, predecessor, retained = (root / name for name in ("candidate", "predecessor", "retained"))

            def artifact(path, files):
                manifest = path / "SHA256SUMS"
                entries = []
                for name, value in sorted(files.items()):
                    source = path / name
                    source.parent.mkdir(parents=True, exist_ok=True)
                    source.write_bytes(value)
                    entries.append(f"{sha256(value).hexdigest()}  {name}\n")
                manifest.write_text("".join(entries))
                return sha256(manifest.read_bytes()).hexdigest()

            asset, html = "web/dist/assets/example.js", "web/dist/index.html"
            digest = artifact(candidate, {"tasks": b"candidate"})
            base = artifact(predecessor, {asset: b"script", html: b"page"})
            legacy = artifact(retained, {"tasks": b"legacy"})
            policy = {"legacy_client": {"artifact": str(retained), "manifest": legacy}, "before_first_real": True}
            current_row = {"client": digest, "server": base, "roles": ["candidate"],
                           "workflow": "start-wait-resume", "unavailable_action": "no-new-cli-action-selected"}
            prior_row = {"client": base, "server": digest, "roles": ["predecessor"],
                         "workflow": "start-wait-resume", "default_scope": "all"}
            version = "151.0.7922.108"
            browser = {"client": base, "server": digest, "rendered": True, "task": "T-2", "chromium": version,
                       "old_html": sha256(b"page").hexdigest(), "assets": {asset: sha256(b"script").hexdigest()}}
            proof = {"schema": PUBLIC_SCHEMA, "status": "pass", "candidate": digest, "base": base,
                     "pairings": [current_row, prior_row], "browser": browser}

            def checked_client(_artifact, server, client, source, *_):
                return {"client": client, "server": server, "roles": source["roles"], "workflow": "start-wait-resume"}

            with (patch("release_compatibility.certificate"),
                  patch("release_compatibility.candidate_pair", return_value=current_row) as current,
                  patch("release_compatibility.client_pair", side_effect=checked_client) as client,
                  patch("release_compatibility.browser_pair", return_value=browser) as render):
                receipt = run_matrix(candidate, digest, predecessor, base, policy,
                                     public_proof=proof, browser_version=version)
                verify_policy_receipt(receipt, digest, base, policy, predecessor)
                current.assert_not_called()
                render.assert_not_called()
                self.assertEqual([call.args[2] for call in client.call_args_list], [legacy])

                alias_policy = {**policy, "first_real_client": {"artifact": str(predecessor), "manifest": base}}
                client.reset_mock()
                receipt = run_matrix(candidate, digest, predecessor, base, alias_policy,
                                     public_proof=proof, browser_version=version)
                verify_policy_receipt(receipt, digest, base, alias_policy, predecessor)
                self.assertEqual([call.args[2] for call in client.call_args_list], [legacy, base])
                self.assertEqual([row["roles"] for row in receipt["pairings"]],
                                 [["candidate"], ["legacy"], ["predecessor", "first-real"]])

                for missed, runtime, selected in (
                    (None, version, policy),
                    ({**proof, "base": legacy}, version, policy),
                    ({**proof, "candidate": legacy}, version, policy),
                    ({**proof, "pairings": [current_row]}, version, policy),
                    ({**proof, "browser": {**browser, "assets": {asset: "0" * 64}}}, version, policy),
                    ({**proof, "browser": {**browser, "task": "T-3"}}, version, policy),
                    (proof, "156.0.8078.4", policy),
                    (proof, version, {**policy, "unavailable_action": {"action": "fixture-new"}}),
                ):
                    with self.subTest(proof=missed, runtime=runtime, policy=selected):
                        for check in (current, client, render):
                            check.reset_mock()
                        run_matrix(candidate, digest, predecessor, base, selected,
                                   public_proof=missed, browser_version=runtime)
                        current.assert_called_once()
                        render.assert_called_once()
                        self.assertEqual([call.args[2] for call in client.call_args_list], [legacy, base])

    def test_unavailable_action_must_fail_before_changing_ledger(self):
        policy = {"unavailable_action": {"action": "fixture-new", "command": ["fixture-command"]}}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            mounted = ("https://127.0.0.1:1", "synthetic-cookie", root / "ledger.sqlite3", {})
            def command(_python, _candidate, settings, *argv):
                self.assertEqual(argv, ("fixture-command",))
                Path(settings["TASKBOARD_COMPAT_MISSING_ACTION"]).write_text("fixture-new")
                return subprocess.CompletedProcess(argv, 1, "", "Raft rejected the invocation before dispatch.")

            with (patch("release_compatibility.cli", side_effect=command),
                  patch("release_compatibility.read_json", return_value={"revision": "fixture-revision"})):
                self.assertEqual(verify_missing_action(policy, root, {"fixture-new": {}}, {}, mounted,
                                                       sys.executable), "fixture-new")
            with (patch("release_compatibility.cli", side_effect=command),
                  patch("release_compatibility.read_json", side_effect=[{"revision": "before"}, {"revision": "after"}])):
                with self.assertRaisesRegex(CompatibilityFailure, "ledger revision"):
                    verify_missing_action(policy, root, {"fixture-new": {}}, {}, mounted, sys.executable)

    def test_failed_compatibility_never_creates_the_admission_entry(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            queue = root / "queue"
            commit = "d" * 40
            state = root / "state"
            (state / "commits").mkdir(parents=True)
            (state / "commits" / f"{commit}.json").write_text(json.dumps({"commit": commit}))
            active = root / "SHA256SUMS"
            active.write_text("fixture manifest")
            policy = {"legacy_client": {"manifest": LEGACY}}
            with (patch("admit_review.read_reviewed_job", return_value={"candidate": HEAD}),
                  patch("admit_review.verify_manifest"),
                  patch("admit_review.run_matrix", side_effect=CompatibilityFailure("failed case"))):
                with self.assertRaisesRegex(CompatibilityFailure, "failed case"):
                    enqueue_admitted(None, state, queue, active, commit, 1, 2, (), "T-78",
                                     compatibility_policy=policy)
            self.assertFalse(queue.exists())


    def test_admission_reuses_the_saved_receipt_when_browser_metadata_changes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            queue, state, commit = root / "queue", root / "state", "d" * 40
            (state / "commits").mkdir(parents=True)
            (state / "commits" / f"{commit}.json").write_text(json.dumps({"commit": commit}))
            active = root / "SHA256SUMS"
            active.write_text("fixture manifest")
            first = fixture_receipt(sha256(active.read_bytes()).hexdigest())
            second = deepcopy(first)
            first["browser"]["chromium"] = "first-version"
            second["browser"]["chromium"] = "next-version"
            job = {"candidate": HEAD, "release_id": "fixture-release"}
            policy = {"legacy_client": {"manifest": LEGACY}}
            with (patch("admit_review.read_reviewed_job", side_effect=[dict(job), dict(job)]),
                  patch("admit_review.verify_manifest"),
                  patch("admit_review.run_matrix", side_effect=[first, second])):
                initial = enqueue_admitted(None, state, queue, active, commit, 1, 2, (), "T-78",
                                           compatibility_policy=policy)
                replay = enqueue_admitted(None, state, queue, active, commit, 1, 2, (), "T-78",
                                          compatibility_policy=policy)
            self.assertEqual(replay, initial)
            self.assertEqual(replay["compatibility"]["browser"]["chromium"], "first-version")
            self.assertEqual(json.loads((queue / "fixture-release.json").read_text()), initial)
