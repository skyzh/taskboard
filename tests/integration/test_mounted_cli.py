"""Exercise signed CLI and HTTP workflows against a disposable mounted server."""

from argparse import Namespace
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from postgres_fixture import disposable_schema
from tasks_core import create_task_record
from tasks_service import prepare
from tasks_storage import Postgres, open_sqlite, write
from tools.checkout import ROOT

with patch.object(sys, "path", [str(ROOT / "tools/release"), *sys.path]):
    from compatibility_fixture import MOUNT, cli, cli_success, fixture_server, io_action, read_json, request, seed
    from release_compatibility import certificate


def human_session(origin, name):
    with request(origin, MOUNT + "/auth/login", follow_redirects=False) as response:
        pending = response.headers["Set-Cookie"].split(";", 1)[0]
        state = parse_qs(urlsplit(response.headers["Location"]).query)["state"][0]
    with request(origin, MOUNT + "/auth/callback", cookie=pending, query={"code": name, "state": state},
                 follow_redirects=False) as response:
        cookie = response.headers["Set-Cookie"].split(";", 1)[0]
    read_json(origin, MOUNT + "/api/v1/session", cookie=cookie)
    return cookie


def local_reader(origin, environment, folder, public_cert, sam):
    site = MOUNT + "/api/v1/personal-agents/"
    origin_header = {"Origin": origin}
    local_dri = read_json(origin, site + "local-dris", cookie=sam, headers=origin_header,
                          data={"name": "Local reader", "project": "COURSE"})["local_dri"]["id"]
    token = read_json(origin, site + "connections", cookie=sam, headers=origin_header,
                      data={"session": "Readback fixture"})["token"]
    config = folder / "config"
    sessions = config / "taskboard" / "sessions"
    sessions.mkdir(mode=0o700, parents=True)
    saved = sessions / (sha256((origin + MOUNT).encode()).hexdigest() + ".json")
    saved.write_text(json.dumps({"token": token}))
    saved.chmod(0o600)
    return ({**environment, "TASKBOARD_URL": origin + MOUNT, "TASKBOARD_LOCAL_DRI": local_dri,
             "XDG_CONFIG_HOME": str(config), "SSL_CERT_FILE": str(public_cert)},
            {"Authorization": f"Bearer {token}", "X-Taskboard-Local-DRI": local_dri})


class MountedCliTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def test_existing_ticket_survives_service_edit_and_stopped_server(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            database = folder / "existing.sqlite3"
            # PostgreSQL validates the persisted public URL at startup.
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            prepare(database, f"https://127.0.0.1:{port}" + MOUNT + "/", str(UUID(int=17)), initial_project=("T", "Tasks"))
            public_cert, key = certificate(folder)
            title, step = "Review the original export", "Compare the existing sample."
            with closing(sqlite3.connect(database)) as db, write(db):
                db.row_factory = sqlite3.Row
                create_task_record(db, Namespace(title=title, step=step, project="T", brief="",
                                                 dri="Avery", by="Avery"), [])

            def run(env, *arguments):
                return subprocess.run([sys.executable, "-B", ROOT / "tasks", *arguments], cwd=folder,
                                      env=env, capture_output=True, text=True, timeout=15)

            binding = run(None, "--db", database, "bind-owner", "--server", str(UUID(int=17)),
                          "--kind", "agent", "--subject", str(UUID(int=40)), "--ledger-key", "Avery")
            self.assertEqual(binding.returncode, 0, binding.stderr)
            dsn = None
            if self.postgres_dsn:
                from tasks_storage_import import import_snapshot
                dsn = disposable_schema(self.postgres_dsn, self.addCleanup)
                import_snapshot(database, dsn)
            with fixture_server(sys.executable, ROOT, folder / "service", public_cert, key,
                                database=database, postgres_dsn=dsn, port=port) as mounted:
                origin, cookie, _, env = mounted
                read = run(env, "show", "T-1", "--json")
                self.assertEqual(read.returncode, 0, read.stderr)
                original = json.loads(read.stdout)["task"]
                self.assertEqual((original["id"], original["key"], original["title"], original["dri"], original["note"]),
                                 (1, "T-1", title, "Avery", step))
                reason, revised = "Check the revised sample.", "Review the revised export"
                edited = run(env, "edit", "T-1", reason, "--title", revised)
                self.assertEqual(edited.returncode, 0, edited.stderr)
                self.assertIn("Details updated", edited.stdout)
                signed = io_action(origin, "task", cookie=cookie, query={"id": "T-1"})
                self.assertEqual(json.loads(cli_success(sys.executable, ROOT, env, "show", "T-1", "--json")), signed)
                saved = signed["task"]
                self.assertEqual((saved["id"], saved["key"], saved["title"], saved["dri"], saved["note"]),
                                 (1, "T-1", revised, "Avery", step))
                activity = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-1"})["items"]
                self.assertEqual([(event["action"], event["actor"], event["note"]) for event in activity[:2]],
                                 [("log", "Avery", "Ticket details updated."), ("add", "Avery", step)])
                self.assertEqual(activity[0]["details"], reason)

            def persisted():
                if not dsn:
                    return database.read_bytes()
                import psycopg
                with psycopg.connect(dsn) as db:
                    return [db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                            for table in ("tasks", "events")]

            before = persisted()
            direct = {"TASKBOARD_URL": origin + MOUNT, "SSL_CERT_FILE": str(public_cert),
                      "XDG_CONFIG_HOME": str(folder / "empty-config"), "NO_PROXY": "127.0.0.1"}
            for args in (("show", "T-1"), ("edit", "T-1", "Try after stopping.", "--title", "Rejected")):
                with self.subTest(command=args[0]):
                    stopped = run(direct, *args)
                    self.assertEqual(stopped.returncode, 1, stopped.stderr)
                    self.assertIn("Could not reach Taskboard.", stopped.stderr)
                    self.assertEqual(persisted(), before)

    def mount(self, **options):
        dsn = disposable_schema(self.postgres_dsn, self.addCleanup) if self.postgres_dsn else None
        self.mounted_dsn = dsn
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.public_cert, key = certificate(self.folder)
        origin, cookie, self.database, env = self.enterContext(fixture_server(
            sys.executable, ROOT, self.folder / "service", self.public_cert, key, postgres_dsn=dsn, **options,
        ))
        self.actor = seed(sys.executable, ROOT, origin, cookie, self.database, postgres_dsn=dsn)
        return origin, cookie, env

    def test_single_choice_question_shows_signed_resolution_commands(self):
        origin, cookie, env = self.mount()
        human_session(origin, "Sam")

        def run(*args):
            return cli_success(sys.executable, ROOT, env, *args)

        for ticket, args in (("T-1", ("--choice", "Alpha")), ("T-2", ("--other", "Gamma"))):
            run("start", ticket, "Check the options.")
            run("assign-human", ticket, "Which sample?", "--on", "Sam", "--selection-mode", "single",
                "--option", "Alpha", "--option", "Beta")
            detail = io_action(origin, "task", cookie=cookie, query={"id": ticket})
            request_id = str(detail["ticket_question"]["request_id"])
            command = ("resolve-question", ticket, request_id)
            shown = run("show", ticket)
            self.assertIn(" ".join(command) + " --choice LABEL", shown)
            self.assertIn(" ".join(command) + " --other ANSWER", shown)
            answer = json.loads(run(*command, *args))
            retry = json.loads(run(*command, *args))
            self.assertEqual(answer["answer_event_id"], retry["answer_event_id"])

    def test_activity_normalization_across_mounted_writers(self):
        origin, cookie, team = self.mount(direct_reads=True, project_admin=True)
        local, headers = local_reader(origin, team, self.folder, self.public_cert, human_session(origin, "Sam"))
        ticket = read_json(origin, MOUNT + "/api/v1/raft/create-task", headers=headers, data={
            "project": "COURSE", "title": "Local Activity", "step": "Read the results.",
        })["receipt"].split()[0]
        path = MOUNT + "/api/v1/tasks/T-2/activity"
        for note, details, structured in (
            ("Ready to review.", None, True),
            ("Empty details.", "", True),
            ("Inspect /tmp/sample.", None, False),
            ("a" * 181, None, False),
            ("Keep both lines.\nSecond line.", None, False),
            ("See /tmp/proof.", "  First\nSecond  ", True),
        ):
            args = () if details is None else ("--details", details)
            cli_success(sys.executable, ROOT, team, "log", "T-2", note, *args)
            cli_success(sys.executable, ROOT, local, "--local-dri", local["TASKBOARD_LOCAL_DRI"], "log", ticket, note, *args)
            read_json(origin, path, cookie=cookie, data={"note": note, **({} if details is None else {"details": details})})
            http, signed = read_json(origin, path, cookie=cookie)["items"][:2]
            direct = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket})["items"][0]
            for event in (signed, direct, http):
                with self.subTest(note=note, event=event["id"]):
                    self.assertEqual(event["note"], note)
                    self.assertEqual(event.get("headline"), note if structured else None)
                    self.assertEqual(event.get("details"), details.strip() if details else None)
        for env, options, ref in ((team, (), "T-2"), (local, ("--local-dri", local["TASKBOARD_LOCAL_DRI"]), ticket)):
            result = cli(sys.executable, ROOT, env, *options, "log", ref, "a" * 181, "--checkpoint")
            self.assertEqual(result.returncode, 1)
            self.assertIn("one-line Activity headline", result.stderr)
            self.assertIn("Error [INVALID_REQUEST]", result.stderr)

    def test_two_signed_clients_delegate_collect_and_reopen(self):
        origin, cookie, owner = self.mount()
        with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
            reviewer_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
        reviewer = {**owner, "TASKBOARD_COMPAT_COOKIE": reviewer_cookie}
        blake = io_action(origin, "context", cookie=reviewer_cookie)["actor"]["id"]

        def run(env, *args):
            return cli_success(sys.executable, ROOT, env, *args)

        def rejected(env, *args):
            result = cli(sys.executable, ROOT, env, *args)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn("write rejected", result.stderr)

        def task():
            return io_action(origin, "task", cookie=cookie, query={"id": "T-2"})

        rejected(reviewer, "start", "T-2", "Wrong owner.")
        run(owner, "start", "T-2", "Check the sample.")
        run(owner, "delegate", "T-2", blake, "Verify the sample.", "--role", "review",
            "--model", "planned-model", "--runtime", "planned-runtime")
        work, = task()["workers"]
        worker = f"W-{work['id']}"
        session = "https://harness.example.test/sessions/fictional-52"
        run(owner, "worker-start", worker, "fixture-launch", "--runtime", "fixture-runtime",
            "--session-id", "fictional-52", "--session-url", session)
        run(owner, "worker-check", worker, "--on-report")
        rejected(reviewer, "worker-check", worker, "--clear")
        self.assertIn("report", run(owner, "worker-check", worker, "--show"))
        run(owner, "worker-check", worker, "--clear")
        report = ("worker-report", worker, "Verified the sample.", "--result", "completed",
                  "--model", "fixture-model", "--link", "Worker proof", "https://example.test/proof")
        rejected(owner, *report)
        run(reviewer, *report)
        collect = ("worker-collect", worker, "Applied the report.")
        rejected(reviewer, *collect)
        run(owner, *collect)
        rejected(owner, *collect)
        saved, = task()["workers"]
        self.assertEqual(json.loads(run(reviewer, "show", "T-2", "--json"))["workers"], [saved])
        self.assertEqual((saved["status"], saved["planned_model"], saved["planned_runtime"],
                          saved["model"], saved["runtime"], saved["session_url"]),
                         ("collected", "planned-model", "planned-runtime",
                          "fixture-model", "fixture-runtime", session))
        activity = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-2"})["items"]
        event, = [row for row in activity if row["context"].get("worker_report_id") == saved["id"]]
        self.assertEqual((event["actor"], event["links"][0]["url"]), (blake, report[-1]))
        self.assertNotIn(session, json.dumps(activity))

        run(owner, "update", "T-2", "Estimate the remaining work.", "--eta", "2099-01-06T10:30:00-08:00")
        self.assertEqual(task()["task"]["eta"], "2099-01-06T18:30:00Z")
        run(owner, "update", "T-2", "Clear the estimate.", "--clear-eta")
        self.assertIsNone(task()["task"]["eta"])
        run(owner, "done", "T-2", "Verified the sample.", "--details", "Fixture proof.")
        self.assertEqual(task()["task"]["state"], "done")
        reopen = ("reopen", "T-2", "Check the corrected fixture.")
        rejected(reviewer, *reopen)
        reason = "The expected fixture was corrected."
        run(reviewer, *reopen, "--force", "--force-reason", reason)
        reopened = task()["task"]
        self.assertEqual((reopened["state"], reopened["dri"]), ("ready", self.actor))
        latest, = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-2", "limit": 1})["items"]
        self.assertEqual((latest["actor"], latest["context"]["transition_override"]["reason"]), (blake, reason))

    def test_ready_history_matches_cli_cursor_and_recipient(self):
        origin, cookie, environment = self.mount()
        with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
            blake = response.headers["Set-Cookie"].split(";", 1)[0]
        io_action(origin, "create-task", cookie=blake, data={
            "project": "T", "title": "Reviewer roster fixture", "step": "Read the sample.",
        })
        picked, unknown = (f"taskboard-inbox-{marker * 64}" for marker in ("1", "2"))
        ledger = Postgres(self.mounted_dsn) if self.mounted_dsn else open_sqlite(self.database, write_existing=True)
        with closing(ledger) as db, write(db):
            task_id, source = db.execute(
                "SELECT tasks.id, events.id FROM tasks JOIN events ON events.task_id = tasks.id "
                "WHERE tasks.project_prefix = 'T' AND tasks.id = 1 AND events.action = 'add'",
            ).fetchone()
            for envelope, acceptance, at in (
                (picked, "accepted", "2099-01-01T00:00:00Z"),
                (unknown, "unknown", "2099-01-01T00:01:00Z"),
            ):
                db.execute("""INSERT INTO inbox_wake_members (
                    id, recipient, project, task_id, ticket, cue_kind, cue_key, source_event_id,
                    receipt_ref, acceptance, observed_at
                ) VALUES (?, ?, 'T', ?, 'T-1', 'ready', ?, ?, ?, ?, ?)""",
                    (f"{envelope}:000000", self.actor, task_id, f"ready:{source}", source, envelope, acceptance, at))
        reference = f"{picked}:000000"
        offer = io_action(origin, "open-ready-wake", cookie=cookie, data={"wake_member": reference})
        start = io_action(origin, "advance-task", cookie=cookie, data={
            "id": "T-1", "transition": "start", "note": "Check the fixture.", "wake_member": reference,
        })
        cli_args = ("ready-wake-history", "T-1", "--project", "T", "--limit", "1")
        other_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}

        def page(session, env, before=None):
            args = cli_args if before is None else (*cli_args, "--before", before)
            query = {"project": "T", "limit": 1, "id": "T-1"}
            if before is not None:
                query["before"] = before
            signed = io_action(origin, "my-ready-wake-history", cookie=session, query=query)
            self.assertEqual(json.loads(cli_success(sys.executable, ROOT, env, *args)), signed)
            return signed

        first = page(cookie, environment)
        unknown_row, = first["items"]
        self.assertEqual(unknown_row["id"], f"{unknown}:000000")
        self.assertIsNone(unknown_row["accepted_at"])
        self.assertIsNotNone(first["next_cursor"])
        second = page(cookie, environment, first["next_cursor"])
        picked_row, = second["items"]
        self.assertEqual((picked_row["id"], picked_row["source_event_id"], picked_row["offered_at"],
                          picked_row["start_event_id"]),
                         (reference, source, offer["offered_at"], start["start_event_id"]))
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(page(blake, other_env), {"items": [], "next_cursor": None})

    def test_reporting_line_admin_cli(self):
        origin, _, team = self.mount(direct_reads=True, project_admin=True)
        admin, _ = local_reader(origin, team, self.folder, self.public_cert, human_session(origin, "Sam"))
        local = admin.pop("TASKBOARD_LOCAL_DRI")

        def run(*args):
            return json.loads(cli_success(sys.executable, ROOT, admin, *args))

        lines = run("reporting-lines", "T")
        self.assertTrue(lines["editable"])
        agent = next(item["key"] for item in lines["items"] if item["kind"] == "team_dri")
        parent = next(item["key"] for item in lines["items"] if item["kind"] == "human")
        for args, expected in ((("--reports-to", parent), parent), (("--clear",), None)):
            saved = run("set-reporting-line", agent, *args)
            self.assertEqual(saved["reports_to"], expected)
            for project in ("T", "COURSE"):
                rows = run("reporting-lines", project)["items"]
                self.assertEqual(next(row["reports_to"] for row in rows if row["key"] == agent), expected)
            denied = cli(sys.executable, ROOT, admin, "--local-dri", local, "set-reporting-line", agent, *args)
            self.assertNotEqual(denied.returncode, 0)

    def test_project_reads_and_postboards_match_team_and_local_cli(self):
        origin, cookie, team = self.mount(direct_reads=True, runtime_coverage=True, project_admin=True)
        sam = human_session(origin, "Sam")
        local, headers = local_reader(origin, team, self.folder, self.public_cert, sam)
        read_json(origin, MOUNT + "/api/v1/projects", cookie=sam, data={
            "prefix": "LAB", "title": "Private runtime fixture", "visibility": "ring1",
        })
        now = datetime.now(timezone.utc).replace(microsecond=0)
        minute = now.replace(second=0)
        start = (minute - timedelta(minutes=3)).isoformat()
        end = (minute + timedelta(minutes=1)).isoformat()
        observed = (now - timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
        io_action(origin, "report-runtime-observation", cookie=cookie, data={
            "project": "T", "state": "working", "observed_at": observed,
            "raft_status": "active; working", "run_id": str(UUID(int=1)),
        })
        coverage = "stats-runtime-coverage"
        expected = io_action(origin, coverage, cookie=cookie, query={"project": "T", "from": start, "to": end})
        self.assertEqual(expected["project"]["observed_through"], observed)
        self.assertNotIn("LAB", {entry["project"] for entry in expected["all"]["projects"]})
        window = ("--from", start, "--to", end)
        self.assertEqual(json.loads(cli_success(sys.executable, ROOT, team, coverage, "T", *window)), expected)

        path = MOUNT + "/api/v1/projects/COURSE/watcher-config"
        initial = read_json(origin, path, cookie=cookie)
        settings = {**initial["settings"], "batch_window_seconds": 60, "ci_mode": "summary"}
        saved = read_json(origin, path, method="PUT", cookie=cookie, headers={"Origin": origin},
                          data={"expected_revision": initial["revision"], "settings": settings})
        self.assertGreater(saved["revision"], initial["revision"])
        self.assertEqual(read_json(origin, path, cookie=cookie), saved)
        bench = {"project": "COURSE", "key": "bench"}
        io_action(origin, "define-resource", cookie=cookie, data={
            **bench, "title": "Fixture bench", "conditions": "Check bench availability.", "max_minutes": 5,
        })
        claim = io_action(origin, "claim-resource", cookie=cookie, data={
            **bench, "request_key": str(UUID(int=1)), "minutes": 5, "checked_conditions": True, "ticket": "COURSE-1",
        })["claim"]
        renewed = io_action(origin, "renew-resource", cookie=cookie, data={
            **bench, "request_key": str(UUID(int=2)), "claim_id": claim["claim_id"], "revision": claim["revision"],
            "minutes": 5,
        })["claim"]

        for env, auth, options in (
            (team, {"cookie": cookie}, ()),
            (local, {"headers": headers}, ("--local-dri", local["TASKBOARD_LOCAL_DRI"])),
        ):
            def compare(action, *args, **query):
                signed = read_json(origin, MOUNT + "/api/v1/raft/" + action, query=query, **auth)
                result = json.loads(cli_success(sys.executable, ROOT, env, *options, action, *args))
                if "as_of" in signed:
                    datetime.fromisoformat(signed.pop("as_of"))
                    datetime.fromisoformat(result.pop("as_of"))
                self.assertEqual(result, signed)
                return signed

            if options:
                denied = cli(sys.executable, ROOT, env, *options, "project-extension-health", "COURSE")
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn("manager", denied.stderr)
            else:
                lines = compare("reporting-lines", "COURSE", project="COURSE")
                self.assertFalse(lines["editable"])
                agent = next(item["key"] for item in lines["items"] if item["kind"] == "team_dri")
                denied = cli(sys.executable, ROOT, team, "set-reporting-line", agent, "--clear")
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn("Settings → Reports to", denied.stderr)
                health = compare("project-extension-health", "COURSE", project="COURSE")
                browser = read_json(origin, MOUNT + "/api/v1/projects/COURSE/extension-health", cookie=cookie)
                self.assertEqual({k: v for k, v in health.items() if k != "next_step"}, browser)
            forbidden = "COURSE" if options else "LAB"
            denied = cli(sys.executable, ROOT, env, *options, coverage, forbidden, *window)
            self.assertNotEqual(denied.returncode, 0)
            self.assertIn("Not found", denied.stderr)
            watched = compare("project-watcher-config", "COURSE", project="COURSE")
            self.assertEqual({k: v for k, v in watched.items() if k != "next_step"},
                             {**saved, "editable": not options})
            listed = compare("project-resources", "course", project="COURSE")
            self.assertEqual(listed["items"][0]["claim"], renewed)
            history = ("resource-history", "COURSE", "bench", "--limit", "1")
            first = compare(*history, **bench, limit=1)
            cursor = first["next_cursor"]
            second = compare(*history, "--before", str(cursor), **bench, limit=1, before=cursor)
            self.assertEqual([row["action"] for row in first["items"] + second["items"]], ["renew", "claim"])
            self.assertIsNone(second["next_cursor"])
            scope = () if options else ("--scope", "all")
            filters = {} if options else {"scope": "all"}
            summary = compare("reports-summary", *scope, "--view", "all", "--limit", "1",
                              "--preview-limit", "10", view="all", limit=1, preview_limit=10, **filters)
            self.assertTrue(summary["items"])
            if options:
                with self.assertRaises(HTTPError) as error:
                    read_json(origin, MOUNT + "/api/v1/reports", query={"summary": "true"}, **auth)
                self.assertEqual(error.exception.code, 403)
                error.exception.close()
            owner = read_json(origin, MOUNT + "/api/v1/raft/context", **auth)["actor"]["id"]
            query = {"project": "COURSE", "dri": owner}
            self.assertIsNone(compare("dri-postboard", "COURSE", owner, **query)["current"])
            content = self.folder / "postboard.md"
            save = (*options, "save-dri-postboard", "COURSE", "--content-file", str(content),
                    "--source-ticket", "COURSE-1")
            content.write_text("Read the sample.")
            original = json.loads(cli_success(sys.executable, ROOT, env, *save))["current"]
            content.write_text("Reviewed the sample.")
            update = (*save, "--expected-revision-id", "1")
            latest = json.loads(cli_success(sys.executable, ROOT, env, *update))["current"]
            self.assertEqual([source["key"] for source in latest["sources"]], ["COURSE-1"])
            stale = cli(sys.executable, ROOT, env, *update)
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn("The postboard changed", stale.stderr)
            self.assertEqual(compare("dri-postboard", "COURSE", owner, **query)["current"], latest)
            pages = ("dri-postboard-history", "COURSE", owner, "--limit", "1")
            newest = compare(*pages, **query, limit=1)
            self.assertEqual((newest["items"], newest["next_cursor"]), ([latest], 2))
            older = compare(*pages, "--before", "2", **query, limit=1, before=2)
            self.assertEqual((older["items"], older["next_cursor"]), ([original], None))

    def test_goal_relationship_and_advisory_retries_cross_signed_interfaces(self):
        origin, cookie, env = self.mount()

        def run(*args):
            return cli_success(sys.executable, ROOT, env, *args)

        def write_action(name, **data):
            return io_action(origin, name, cookie=cookie, data=data)

        goal = write_action("change-ticket-goal", ticket="T-2", change="enable")
        created = json.loads(run("save-relationship", "--ticket", "T-1",
                                 "--kind", "related_to", "--target-id", goal["goal_id"]))
        row_id = created["relationship"]["id"]
        edited = write_action("save-relationship", id="T-1", kind="supported_by", relationship_id=row_id)
        self.assertEqual(edited["relationship"]["id"], row_id)
        self.assertIn(f"relationship ID {row_id}", run("show", "T-1"))
        inverse, = json.loads(run("show", "T-2", "--json"))["relationships"]
        self.assertEqual((inverse["direction"], inverse["can_edit"]), ("incoming", False))
        self.assertIn("Supports · T-1", run("show", "T-2"))
        disabled = write_action("change-ticket-goal", ticket="T-2", change="disable")
        self.assertEqual(json.loads(run("change-ticket-goal", "T-2", "disable")), {**disabled, "changed": False})

        url = "https://example.test/notes"
        write_action("link-reference", id="T-1", label="Notes", url=url + "?id=private-value")
        args = ("link-reference", "T-1", "Section", url + "#section")
        duplicate = cli(sys.executable, ROOT, env, *args)
        self.assertEqual(duplicate.returncode, 1)
        self.assertIn("--duplicate-reason", duplicate.stderr)
        self.assertNotIn("private-value", duplicate.stderr)
        run(*args, "--duplicate-reason", "Keep the specific section.")

        human_session(origin, "Sam")
        draft = {"id": "T-1", "reason": "Which format?", "recipient_name": "Sam",
                 "options": '["CSV"]', "request_key": "format"}
        write_action("raise-attention", **{**draft, "reason": "Which scope?", "request_key": "scope"})
        terminal = ("raise-attention", "T-1", draft["reason"], "--on", "Sam", "--option", "CSV",
                    "--request-key", draft["request_key"])
        rejected = cli(sys.executable, ROOT, env, *terminal)
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ""))
        self.assertIn("Advisory [ASK_ALREADY_PENDING]", rejected.stderr)
        self.assertIn("--force-reason", rejected.stderr)
        saved = write_action("raise-attention", **draft, force=True,
                             force_reason="The export format needs a separate answer.")
        self.assertIn(f"Attention request ID: {saved['id']}", run(*terminal))
        sent = io_action(origin, "my-sent-requests", cookie=cookie, query={"id": "T-1"})
        self.assertEqual(len(sent["items"]), 2)
