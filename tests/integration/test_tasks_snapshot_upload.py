"""Replay the signed private upload action with only fictional snapshots."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from importlib.util import find_spec
from io import StringIO
import json
import os
from stat import S_IMODE
import unittest
from unittest.mock import patch
from uuid import UUID

from taskboard_server import installer_witness
from tasks_codex_usage import configuration
from tasks_raft import CODEX_SNAPSHOT_ACTION
from tasks_release_info import METADATA_NAME
import tasks_service
import test_tasks_service as fixtures


INITIAL = "2026-11-23T01:00:00+00:00"
FIRST = "2026-11-23T02:00:00+00:00"
SECOND = "2026-11-23T03:00:00+00:00"
MARKER = "Fictional SRE marker 1092"
MANIFEST = "/.well-known/raft-agent-manifest.json"
ACTION_PATH = f"/api/v1/raft/{CODEX_SNAPSHOT_ACTION}"
VIEW_PATH = "/api/v1/account/codex-usage"
PHASE_STATUS = {"enabled": 200, "revoked": 503, "restored": 404}


def utc_now():
    return datetime.now(timezone.utc)


def capture_installer_requests(app, capture, errors):
    original = app.wsgi_app

    def witnessed(environ, start_response):
        path = environ["SCRIPT_NAME"] + environ["PATH_INFO"]
        if path != fixtures.BASE + ACTION_PATH:
            return original(environ, start_response)
        environ["wsgi.errors"] = errors

        def capture_response(status, headers, exc_info=None):
            capture.append((environ["REQUEST_METHOD"], path, int(status.split()[0])))
            return start_response(status, headers, exc_info)

        return original(environ, capture_response)

    app.wsgi_app = witnessed


def outcome(source="Fixture A", at=FIRST):
    return {
        "source": source, "attempted_at": at, "status": "success", "captured_at": at,
        "result": {
            "rateLimits": {"primary": {"usedPercent": 25}},
            "rateLimitsByLimitId": {MARKER: {"primary": {"usedPercent": 25}}},
        },
    }


class SnapshotUploadTest(fixtures.BackendTestCase):
    sqlite_only = {
        "test_optional_gunicorn_mount_receipts_count_disabled_route_without_request_data":
            "The mounted compatibility fixture launches against an actual SQLite ledger file.",
    }

    def setUp(self):
        self.service = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.service.setUp()
        self.addCleanup(self.service.doCleanups)
        self.uploader = self.service.provider.people["Avery"]["sub"]
        self.viewer_paths = self.snapshots("viewer")
        self.upload_paths = self.snapshots("disposable-uploads")
        self.upload_sources = json.dumps({label: str(path) for label, path in self.upload_paths.items()})
        self.usage = configuration({
            "TASKS_CODEX_USAGE_VIEWER_SUBJECT": self.service.provider.people["Sam"]["sub"],
            "TASKS_CODEX_USAGE_SOURCES": json.dumps({label: str(path) for label, path in self.viewer_paths.items()}),
        })

    def snapshots(self, name):
        folder = self.service.scratch / name
        folder.mkdir(mode=0o700)
        paths = {label: folder / f"{label}.json" for label in ("Fixture A", "Fixture B")}
        for path in paths.values():
            path.write_text(json.dumps({
                "captured_at": INITIAL, "result": {"rateLimits": {"primary": {"usedPercent": 1}}},
            }))
            path.chmod(0o400)
        return paths

    def app(self, enabled=True):
        return self.service.app(portal_reader=True, codex_usage=self.usage,
                                codex_snapshot_uploader=self.uploader if enabled else None,
                                codex_snapshot_upload_sources=self.upload_sources)

    def upload_response(self, client, packet, *, status=200):
        raw = packet if isinstance(packet, str) else json.dumps(packet)
        response = self.service.call(client, ACTION_PATH, method="POST", status=status, json={"outcome": raw})
        self.assertNotIn(MARKER, response.get_data(as_text=True))
        if status == 200:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        return response

    def upload(self, client, packet, *, status=200):
        return self.upload_response(client, packet, status=status).json

    def test_defaults_off_and_requires_a_bound_board_with_two_sources(self):
        app = self.app(enabled=False)
        client, _ = self.service.login(app, "Avery")
        names = [entry["name"] for entry in self.service.call(client, MANIFEST).json["actions"]]
        self.assertNotIn(CODEX_SNAPSHOT_ACTION, names)
        self.upload(client, outcome(), status=404)
        with self.assertRaisesRegex(ValueError, "two configured sources"):
            self.service.app(codex_snapshot_uploader=self.uploader)
        with self.assertRaisesRegex(ValueError, "subject UUID"):
            self.service.app(codex_usage=self.usage, codex_snapshot_uploader="Avery")
        with self.assertRaisesRegex(ValueError, "UPLOAD_SOURCES"):
            self.service.app(codex_usage=self.usage, codex_snapshot_uploader=self.uploader)
        with self.assertRaisesRegex(ValueError, "server-bound Raft"):
            fixtures.create_app(self.service.scratch / "unbound.sqlite3", public_url=fixtures.ORIGIN + fixtures.BASE,
                                codex_usage=self.usage, codex_snapshot_uploader=self.uploader,
                                marketplace_root=self.service.scratch)

    def witness_release(self, now):
        source = self.service.scratch / "witness-release"
        source.mkdir()
        manifest = b"disposable witness manifest\n"
        (source / "SHA256SUMS").write_bytes(manifest)
        fields = {"run_id": "1" * 32, "release": "a" * 40, "expires_at": (now + timedelta(seconds=60)).isoformat()}
        (source.parent / METADATA_NAME).write_text(json.dumps({
            "manifest": sha256(manifest).hexdigest(), "commit": fields["release"],
            "built_at": now.isoformat(), "deployed_at": now.isoformat(),
        }))
        return source, fields

    def test_installer_witness_validates_the_mount_pin_and_exact_utc_window(self):
        now = utc_now()
        source, fields = self.witness_release(now)
        read = installer_witness.configuration
        name = installer_witness.CONFIG
        self.assertIsNone(read({}, source, clock=lambda: now))
        maximum = {**fields, "expires_at": (now + timedelta(seconds=90)).isoformat()}
        self.assertEqual(read({name: json.dumps(maximum)}, source, clock=lambda: now).release, fields["release"])

        for raw in (
            "", "{}", json.dumps(fields)[:-1] + ', "run_id": "' + fields["run_id"] + '"}',
            json.dumps({**fields, "run_id": "A" * 32}), json.dumps({**fields, "release": "b" * 40}),
            json.dumps({**fields, "expires_at": now.isoformat()}),
            json.dumps({**fields, "expires_at": (now + timedelta(seconds=91)).isoformat()}),
            json.dumps({**fields, "expires_at": "2030-04-01T12:00:00"}),
            json.dumps({**fields, "expires_at": "2030-04-01T12:00:00+01:00"}),
        ):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "exact mounted release"):
                read({name: raw}, source, clock=lambda: now)
        (source / "SHA256SUMS").write_bytes(b"mismatched mount")
        with self.assertRaisesRegex(ValueError, "exact mounted release"):
            read({name: json.dumps(fields)}, source, clock=lambda: now)

    def test_expired_witness_leaves_no_request_or_end_receipt(self):
        now = utc_now()
        source, fields = self.witness_release(now)
        witness = installer_witness.configuration({installer_witness.CONFIG: json.dumps(fields)}, source, clock=lambda: now)
        app = self.app(enabled=False)
        app.wsgi_app = witness.wrap(app.wsgi_app)
        captured = StringIO()
        with redirect_stdout(captured), witness.serving():
            now += timedelta(seconds=60)
            self.upload(app.test_client(), outcome(), status=404)
        self.assertEqual(captured.getvalue(), installer_witness.PREFIX + json.dumps({
            "kind": "begin", "run_id": fields["run_id"], "release": fields["release"],
        }, separators=(",", ":")) + "\n")

    @unittest.skipUnless(find_spec("gunicorn") and find_spec("flask_sock"), "install the websocket extra")
    def test_optional_gunicorn_mount_receipts_count_disabled_route_without_request_data(self):
        from gunicorn.app.base import BaseApplication

        now = utc_now()
        source, fields = self.witness_release(now)
        app = self.app(enabled=False)
        uploader, _ = self.service.login(app, "Avery")
        captured = StringIO()
        mount = {"TASKS_PUBLIC_URL": fixtures.ORIGIN + fixtures.BASE, "TASKS_PORTAL_UPSTREAM_TOKEN": fixtures.PORTAL_FIXTURE}

        def run(gunicorn):
            gunicorn.cfg.when_ready(gunicorn)
            self.service.call(uploader, ACTION_PATH, method="POST", status=404,
                              query_string={"fixture": MARKER}, headers={"X-Fixture-Only": MARKER},
                              json={"outcome": MARKER}, environ_overrides={"REMOTE_USER": MARKER})
            self.service.call(uploader, ACTION_PATH, method="GET", status=404)
            self.service.call(uploader, ACTION_PATH + "-other", method="POST", status=404, json={"outcome": MARKER})
            gunicorn.cfg.on_exit(gunicorn)

        (source / "index.html").touch()
        with (redirect_stdout(captured), patch.dict(os.environ, {
                **mount, installer_witness.CONFIG: json.dumps(fields),
        }, clear=True), patch.object(tasks_service, "CHECKOUT", source), patch.object(tasks_service, "DIST", source),
              patch.object(tasks_service, "create_app", return_value=app), patch.object(tasks_service.socket, "socket"),
              patch.object(BaseApplication, "run", autospec=True, side_effect=run)):
            tasks_service.serve(self.service.database, "127.0.0.1", 4397, local_readonly=False,
                                portal_reader=True, websocket_revisions=True)
        records = [json.loads(line.removeprefix(installer_witness.PREFIX)) for line in captured.getvalue().splitlines()
                   if line.startswith(installer_witness.PREFIX)]
        self.assertEqual(records, [
            {"kind": "begin", "run_id": fields["run_id"], "release": fields["release"]},
            {"kind": "request", "run_id": fields["run_id"], "method": "POST",
             "path": fixtures.BASE + ACTION_PATH, "status": 404},
            {"kind": "end", "run_id": fields["run_id"], "release": fields["release"]},
        ])
        self.assertNotIn(MARKER, captured.getvalue())
        self.assertNotIn(self.uploader, captured.getvalue())

    def test_refuses_write_destinations_that_resolve_to_the_viewer_map(self):
        viewer_file = self.viewer_paths["Fixture A"]
        alias = viewer_file.parent.with_name("viewer-alias")
        alias.symlink_to(viewer_file.parent, target_is_directory=True)
        for unsafe_path in (viewer_file, alias / viewer_file.name):
            with self.subTest(path=unsafe_path), self.assertRaisesRegex(ValueError, "separate from the viewer"):
                self.service.app(codex_usage=self.usage, codex_snapshot_uploader=self.uploader,
                                 codex_snapshot_upload_sources=json.dumps({
                                     "Fixture A": str(unsafe_path), "Fixture B": str(self.upload_paths["Fixture B"]),
                                 }))

    def test_denies_other_principals_before_installing(self):
        app = self.app()
        uploader, _ = self.service.login(app, "Avery")
        other, _ = self.service.login(app, "Blake")
        self.service.provider.people["Quinn"]["sub"] = self.uploader
        human_with_same_subject, _ = self.service.login(app, "Quinn")
        with patch("taskboard_server.codex_snapshot.install_with_receipt") as installer:
            self.upload(app.test_client(), outcome(), status=401)
            self.upload(other, outcome(), status=404)
            self.upload(human_with_same_subject, outcome(), status=403)
            with patch.dict(self.service.provider.people["Avery"], server_id=str(UUID(int=999))):
                self.upload(uploader, outcome(), status=401)
            installer.assert_not_called()

    def test_receipts_use_the_stored_capture_and_sources_stay_independent(self):
        app = self.app()
        uploader, _ = self.service.login(app, "Avery")
        viewer, _ = self.service.login(app, "Sam")
        viewer_before = self.service.call(viewer, VIEW_PATH).json
        viewer_files = {path: (path.read_bytes(), path.stat().st_ino) for path in self.viewer_paths.values()}
        self.assertEqual([entry["usage"]["captured_at"] for entry in viewer_before["sources"]], [INITIAL, INITIAL])
        manifest = self.service.call(uploader, MANIFEST).json
        action = next(entry for entry in manifest["actions"] if entry["name"] == CODEX_SNAPSHOT_ACTION)
        self.assertEqual(action["endpoint"], {"method": "POST", "path": fixtures.BASE + ACTION_PATH})
        self.assertEqual(set(action["parameters"]), {"outcome", "work_ticket"})
        self.assertEqual(self.upload(uploader, outcome()), {"status": "installed", "captured_at": FIRST})
        self.assertEqual(self.upload(uploader, outcome("Fixture B", SECOND)),
                         {"status": "installed", "captured_at": SECOND})
        healthy = self.upload_paths["Fixture B"].read_bytes()
        failure = {"source": "Fixture A", "attempted_at": SECOND, "status": "failure", "failure": "timeout"}
        self.assertEqual(self.upload(uploader, failure), {"status": "unavailable", "captured_at": FIRST})
        self.assertEqual(self.upload(uploader, outcome(at=INITIAL)), {"status": "skipped", "captured_at": FIRST})
        self.assertEqual(json.loads(self.upload_paths["Fixture A"].read_bytes())["status"], "unavailable")
        self.assertEqual(self.upload_paths["Fixture B"].read_bytes(), healthy)
        self.assertEqual([S_IMODE(path.stat().st_mode) for path in self.upload_paths.values()], [0o400, 0o400])
        self.service.call(uploader, VIEW_PATH, status=404)
        self.assertEqual(self.service.call(viewer, VIEW_PATH).json, viewer_before)
        self.assertEqual({path: (path.read_bytes(), path.stat().st_ino) for path in self.viewer_paths.values()},
                         viewer_files)

    def test_rejection_and_storage_error_preserve_both_files(self):
        app = self.app()
        uploader, _ = self.service.login(app, "Avery")
        before = {path: path.read_bytes() for path in (*self.viewer_paths.values(), *self.upload_paths.values())}
        for rejected in (
            outcome("Unknown"), {**outcome(), "path": MARKER}, MARKER * 7000,
        ):
            self.assertEqual(self.upload(uploader, rejected, status=400),
                             {"error": "The private snapshot outcome was rejected."})
        with patch("taskboard_server.codex_snapshot.os.replace", side_effect=OSError(MARKER)):
            self.assertEqual(self.upload(uploader, outcome(), status=503),
                             {"error": "The private snapshot installer is unavailable."})
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def installer_cutoff_witness(self):
        stdout, stderr = StringIO(), StringIO()
        capture, requests = [], []
        response_matches = 0

        def probes(phase, client, at):
            nonlocal response_matches
            expected_status = PHASE_STATUS[phase]
            for alias in self.upload_paths:
                before = len(capture)
                response = self.upload_response(client, outcome(alias, at), status=expected_status)
                expected = ("POST", fixtures.BASE + ACTION_PATH, expected_status)
                self.assertEqual(capture[before:], [expected], "Installer request capture is incomplete")
                self.assertEqual(capture[before][2], response.status_code)
                response_matches += response.get_data(as_text=True).count(MARKER)
                requests.append({"phase": phase, "method": expected[0], "path": expected[1],
                                 "status": response.status_code, "at": utc_now().isoformat()})
                if phase == "enabled":
                    self.assertEqual(response.json, {"status": "installed", "captured_at": FIRST})
                elif phase == "revoked":
                    self.assertEqual(response.json, {"error": "The private snapshot installer is unavailable."})

        with redirect_stdout(stdout), redirect_stderr(stderr):
            started_at, cutoff_at, restored_at = self.rehearse_cutoff(capture, stderr, probes)
            ended_at = utc_now()
        expected_count = len(self.upload_paths) * len(PHASE_STATUS)
        self.assertEqual(len(capture), expected_count)
        self.assertTrue(started_at < cutoff_at < restored_at < ended_at <= started_at + timedelta(seconds=90))
        for item in requests:
            at = datetime.fromisoformat(item["at"])
            begin, end = {"enabled": (started_at, cutoff_at), "revoked": (cutoff_at, restored_at),
                          "restored": (restored_at, ended_at)}[item["phase"]]
            self.assertTrue(begin <= at <= end)
        matches = {"stdout": stdout.getvalue().count(MARKER), "stderr": stderr.getvalue().count(MARKER),
                   "installer_responses": response_matches, "carrier": None, "deployed_journal": None}
        observed_matches = sum(value for value in matches.values() if value is not None)
        self.assertEqual(observed_matches, 0, "Fictional marker found in owned capture")
        return {"scope": "disposable_signed_wsgi", "coverage": "complete_for_fixture",
                "started_at": started_at.isoformat(), "cutoff_at": cutoff_at.isoformat(),
                "restored_at": restored_at.isoformat(), "ended_at": ended_at.isoformat(),
                "expected_request_count": expected_count, "observed_request_count": len(capture),
                "requests": requests, "marker_matches": matches, "observed_marker_match_count": observed_matches,
                "viewer_bytes_and_identity_unchanged": True, "installer_action_removed": True,
                "installer_and_viewer_routes_isolated": True, "revoked_bytes_and_identity_unchanged": True}

    def rehearse_cutoff(self, capture, errors, probes):
        started_at = utc_now()
        enabled = self.app()
        capture_installer_requests(enabled, capture, errors)
        uploader, _ = self.service.login(enabled, "Avery")
        viewer, _ = self.service.login(enabled, "Sam")
        original_view = self.service.call(viewer, VIEW_PATH).json
        self.service.call(uploader, VIEW_PATH, status=404)
        viewer_before = {path: (path.read_bytes(), path.stat().st_ino) for path in self.viewer_paths.values()}
        probes("enabled", uploader, FIRST)

        active = next(iter(self.upload_paths.values())).parent
        revoked = active.rename(active.with_name("revoked-fixture-uploads"))
        cutoff_at = utc_now()
        revoked_before = {path.name: (path.read_bytes(), path.stat().st_ino) for path in revoked.iterdir()}
        probes("revoked", uploader, SECOND)
        self.assertFalse(active.exists())
        self.assertEqual({path.name: (path.read_bytes(), path.stat().st_ino) for path in revoked.iterdir()},
                         revoked_before)

        self.service.provider = fixtures.FixtureRaft()
        restored = self.app(enabled=False)
        capture_installer_requests(restored, capture, errors)
        restored_uploader, _ = self.service.login(restored, "Avery")
        restored_viewer, _ = self.service.login(restored, "Sam")
        actions = self.service.call(restored_uploader, MANIFEST).json["actions"]
        self.assertNotIn(CODEX_SNAPSHOT_ACTION, {action["name"] for action in actions})
        restored_at = utc_now()
        probes("restored", restored_uploader, SECOND)
        self.service.call(restored_uploader, VIEW_PATH, status=404)
        self.assertEqual(self.service.call(restored_viewer, VIEW_PATH).json, original_view)
        self.assertEqual({path: (path.read_bytes(), path.stat().st_ino) for path in self.viewer_paths.values()},
                         viewer_before)
        self.assertEqual({path.name: (path.read_bytes(), path.stat().st_ino) for path in revoked.iterdir()},
                         revoked_before)
        return started_at, cutoff_at, restored_at

    def test_revoked_fixture_directory_blocks_fresh_uploads_until_disabled_reopen(self):
        receipt = self.installer_cutoff_witness()
        self.assertEqual([request["status"] for request in receipt["requests"]], [200, 200, 503, 503, 404, 404])
        self.assertEqual(receipt["expected_request_count"], receipt["observed_request_count"])
        self.assertIsNone(receipt["marker_matches"]["carrier"])
        self.assertIsNone(receipt["marker_matches"]["deployed_journal"])
        self.assertNotIn(MARKER, json.dumps(receipt))

    def test_cutoff_witness_rejects_missing_owned_request_capture(self):
        with patch(f"{__name__}.capture_installer_requests"):
            with self.assertRaisesRegex(AssertionError, "capture is incomplete"):
                self.installer_cutoff_witness()

    def test_cutoff_witness_rejects_marker_in_owned_output(self):
        rehearsal = self.rehearse_cutoff

        def noisy_rehearsal(*args):
            print(MARKER)
            return rehearsal(*args)

        with patch.object(self, "rehearse_cutoff", side_effect=noisy_rehearsal):
            with self.assertRaisesRegex(AssertionError, "Fictional marker found in owned capture"):
                self.installer_cutoff_witness()
