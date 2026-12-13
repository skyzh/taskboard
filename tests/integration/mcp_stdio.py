"""Exercise the Taskboard adapter with an official MCP client and a mounted fixture."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/release"))
from compatibility_fixture import (
    FIXTURE_RAFT_CHANNEL_ID, FIXTURE_RAFT_CHANNEL_NAME, MOUNT,
    cli, cli_success, fixture_server, io_action, read_json, request, seed,
)
from release_compatibility import certificate


def connect(environment):
    entrypoint = os.environ.get("TASKBOARD_MCP_FIXTURE_ENTRYPOINT")
    command = [entrypoint] if entrypoint else ["uv", "run", "--locked", "--script", str(ROOT / "tasks_mcp.py")]
    process = StdioServerParameters(command=command[0], args=command[1:], cwd=ROOT, env=environment)
    return Client(stdio_client(process), read_timeout_seconds=30)


def with_lost_receipt(folder, environment):
    bin_dir = folder / "lost-receipt"
    bin_dir.mkdir()
    shim = bin_dir / "raft"
    shim.write_text(f"""#!{sys.executable}
import os
import subprocess
import sys
arguments = sys.argv[1:]
payload = sys.stdin.buffer.read() if '--data-file' in arguments else None
result = subprocess.run([os.environ['TASKBOARD_TEST_RAFT'], *arguments],
                        input=payload, capture_output=True)
name = arguments[arguments.index('--action') + 1]
if name == 'advance-task':
    sys.exit(1)
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
sys.exit(result.returncode)
""")
    shim.chmod(0o700)
    return {
        **environment, "PATH": os.pathsep.join((str(bin_dir), environment["PATH"])),
        "TASKBOARD_TEST_RAFT": str(folder / "service/raft"),
    }


def human_session(origin, name):
    with request(origin, MOUNT + "/auth/login", follow_redirects=False) as response:
        pending = response.headers["Set-Cookie"].split(";", 1)[0]
        state = parse_qs(urlsplit(response.headers["Location"]).query)["state"][0]
    with request(origin, MOUNT + "/auth/callback", cookie=pending, query={"code": name, "state": state},
                 follow_redirects=False) as response:
        cookie = response.headers["Set-Cookie"].split(";", 1)[0]
    read_json(origin, MOUNT + "/api/v1/session", cookie=cookie)
    return cookie


def allow_long_parks(database, *projects):
    document = json.dumps({"revision": 1, "settings": {"max_park_hours": None}})
    with closing(sqlite3.connect(database)) as db, db:
        db.executemany("INSERT INTO board_settings (key, value) VALUES (?, ?)",
                       [(f"project:{prefix}:advanced_settings", document) for prefix in projects])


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


class TaskboardStdioTest(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_follow_up_and_manual_relationships_across_signed_clients(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        dsn = os.environ.get("TASKBOARD_MCP_TEST_POSTGRES_DSN")
        with TemporaryDirectory(prefix="taskboard-origin-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), postgres_dsn=dsn) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database, postgres_dsn=dsn)

                def run(*args):
                    return cli_success(python, ROOT, environment, *args)

                def detail(ticket):
                    return json.loads(run("show", ticket, "--json"))

                async with connect(environment) as client:
                    async def call(name, *, fail=False, **fields):
                        result = await client.call_tool("taskboard_" + name, fields)
                        self.assertEqual(result.is_error, fail, result.content)
                        return result.structured_content

                    direct = await call("create_ticket", title="Direct", step="Read", project="T")
                    direct_id = direct["key"]
                    self.assertFalse(detail(direct_id)["relationships"])
                    child = await call("create_ticket", title="Follow up", step="Read", project="T", origin_ticket="T-1")
                    key = child["key"]
                    record = detail(key)
                    self.assertEqual(record["task"]["state"], "ready")
                    row, = record["relationships"]
                    self.assertEqual((row["target"]["key"], row["kind"]), ("T-1", "originated_from"))
                    self.assertIn("Originated from · T-1", run("show", key))
                    self.assertIn("Follow-ups · " + key, run("show", "T-1"))
                    await call("save_relationship", fail=True, ticket="T-1", target_id=key, kind="related_to")
                    await call("save_relationship", fail=True, ticket=key, target_id=key, kind="part_of")
                    await call("remove_relationship", fail=True, ticket="T-1", relationship_id=row["id"])
                    for kind, inverse in (("depends_on", "Required by"), ("part_of", "Contains")):
                        run("save-relationship", "--ticket", key, "--kind", kind, "--relationship-id", str(row["id"]))
                        self.assertIn(inverse + " · " + key, run("show", "T-1"))
                        self.assertEqual(detail(key)["task"]["state"], "ready")
                    await call("save_relationship", ticket="T-1", target_id=direct_id, kind="part_of")
                    await call("save_relationship", fail=True, ticket=direct_id, target_id=key, kind="part_of")
                    await call("remove_relationship", ticket=key, relationship_id=row["id"])
                    self.assertFalse(detail(key)["relationships"])
                    self.assertNotIn("Contains · " + key, run("show", "T-1"))
                    run("add", "From CLI", "--step", "Read", "--project", "T", "--origin-ticket", key)
                    incoming, = detail(key)["relationships"]
                    self.assertEqual(incoming["direction"], "incoming")
                    run("remove-relationship", "--ticket", incoming["target"]["key"],
                        "--relationship-id", str(incoming["id"]))
                    self.assertFalse(detail(key)["relationships"])

    async def test_signed_relationship_edits_keep_the_same_row_across_clients(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        dsn = os.environ.get("TASKBOARD_MCP_TEST_POSTGRES_DSN")
        with TemporaryDirectory(prefix="taskboard-relationship-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), postgres_dsn=dsn) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database, postgres_dsn=dsn)
                goal = io_action(origin, "change-ticket-goal", cookie=cookie, data={"ticket": "T-2", "change": "enable"})
                result = cli_success(python, ROOT, environment, "save-relationship", "--ticket", "T-1",
                                     "--kind", "related_to", "--target-id", goal["goal_id"])
                row = json.loads(result)["relationship"]
                async with connect(environment) as client:
                    edited = await client.call_tool("taskboard_save_relationship", {
                        "ticket": "T-1", "kind": "supported_by", "relationship_id": row["id"],
                    })
                    self.assertFalse(edited.is_error, edited.content)
                    self.assertEqual(edited.structured_content["relationship"]["id"], row["id"])
                    inverse = await client.call_tool("taskboard_ticket", {"ticket": "T-2"})
                    incoming, = inverse.structured_content["relationships"]
                    self.assertEqual(incoming["direction"], "incoming")
                    self.assertFalse(incoming["can_edit"])
                author = cli_success(python, ROOT, environment, "show", "T-1")
                self.assertIn("Supported by · T-2", author)
                self.assertIn(f"relationship ID {row['id']}", author)
                target = cli_success(python, ROOT, environment, "show", "T-2")
                self.assertIn("Supports · T-1", target)
                self.assertNotIn("relationship ID", target)

    async def test_goal_conversion_matches_signed_http_cli_and_mcp(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-goal-conversion-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                ticket = "T-1"
                enable = {"ticket": ticket, "change": "enable"}
                opened = io_action(origin, "change-ticket-goal", cookie=cookie, data=enable)
                self.assertEqual((opened["ticket"], opened["enabled"], opened["changed"]), (ticket, True, True))
                async with connect(environment) as client:
                    goal = await client.call_tool("taskboard_goal_outcome", {"ticket": ticket})
                    self.assertFalse(goal.is_error, goal.content)
                    self.assertEqual(goal.structured_content["goal_id"], opened["goal_id"])
                    disabled = await client.call_tool("taskboard_change_ticket_goal", {"ticket": ticket, "change": "disable"})
                    self.assertFalse(disabled.is_error, disabled.content)
                    self.assertEqual(disabled.structured_content, {**opened, "enabled": False,
                                                                   "receipt": f"{ticket} · Ordinary work"})
                replay = cli_success(python, ROOT, environment, "change-ticket-goal", ticket, "disable")
                self.assertEqual(json.loads(replay), {**disabled.structured_content, "changed": False})

    async def test_owner_transfers_match_signed_http_cli_and_mcp(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-owner-transfers-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                avery = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                blake = io_action(origin, "context", cookie=blake_cookie)["actor"]["id"]
                ticket = "T-1"
                io_action(origin, "change-ticket-goal", cookie=cookie, data={"ticket": ticket, "change": "enable"})
                query = {"ticket": ticket}
                before = io_action(origin, "goal-outcome", cookie=cookie, query=query)
                note = "Blake will check the fixture."
                cli_result = json.loads(cli_success(
                    python, ROOT, environment, "transfer-goal-owner", "--ticket", ticket,
                    "--owner", blake, "--expected-owner", avery, note,
                ))
                self.assertTrue(cli_result["changed"])
                self.assertEqual((cli_result["previous_owner"], cli_result["owner"]), (avery, blake))
                entry = io_action(origin, "create-knowledge", cookie=cookie, data={
                    "project": "T", "title": "Fixture Knowledge ownership", "brief": "Keep the sample result.",
                })["id"]
                async with connect(environment) as client:
                    retry = await client.call_tool("taskboard_transfer_goal_owner", {
                        **query, "owner": blake, "expected_owner": avery, "note": note,
                    })
                    self.assertFalse(retry.is_error, retry.content)
                    self.assertEqual(retry.structured_content, {**cli_result, "changed": False})
                    returned = await client.call_tool("taskboard_transfer_goal_owner", {
                        "goal_id": before["goal_id"], "owner": avery, "expected_owner": blake,
                        "note": "Avery will handle the remaining work.",
                    })
                    self.assertFalse(returned.is_error, returned.content)
                    self.assertTrue(returned.structured_content["advisory"])
                    assignment = await client.call_tool("taskboard_knowledge_assign", {"entry": entry, "dri": blake})
                    self.assertFalse(assignment.is_error, assignment.content)
                    self.assertEqual(assignment.structured_content["knowledge_dri"], blake)

                goal = io_action(origin, "goal-outcome", cookie=cookie, query=query)
                self.assertEqual((goal["goal_id"], goal["owner"], goal["schedules"]),
                                 (before["goal_id"], avery, before["schedules"]))
                shown = cli_success(python, ROOT, environment, "knowledge-assign", entry, "--dri", avery)
                self.assertIn("Advisory · ", shown)
                history = io_action(origin, "task-activity", cookie=cookie, query={"id": entry})["items"]
                self.assertEqual(history[0]["context"]["knowledge_dri"], avery)

    async def test_worker_runtime_across_raft_and_local_dri(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-worker-runtime-") as temporary:
            folder = Path(temporary)
            public_cert, key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, key, direct_reads=True) as mounted:
                origin, owner_cookie, database, owner_env = mounted
                owner_id = seed(python, ROOT, origin, owner_cookie, database)
                sam = human_session(origin, "Sam")
                worker_env, headers = local_reader(origin, owner_env, folder, public_cert, sam)
                worker_id = worker_env["TASKBOARD_LOCAL_DRI"]
                ticket = "COURSE-1"
                delegated = io_action(origin, "delegate", cookie=owner_cookie, data={
                    "id": ticket, "worker": worker_id, "role": "build", "brief": "Check fictional evidence.",
                    "model": "planned-model", "runtime": "planned-harness",
                })
                run = delegated["receipt"].split()[0]
                started = cli_success(python, ROOT, owner_env, "worker-start", run, "fixture-launch",
                                      "--runtime", "local-harness", "--session-id", "fictional-42")
                self.assertIn(f"{run} · Running · {ticket}", started)
                async with connect(worker_env) as worker, connect(owner_env) as owner:
                    context = await worker.call_tool("taskboard_context", {})
                    self.assertFalse(context.is_error, context.content)
                    self.assertEqual(context.structured_content["actor"]["id"], worker_id)
                    reported = await worker.call_tool("taskboard_report_worker", {
                        "run": run, "note": "The fictional evidence matched.", "result": "completed",
                        "model": "local-model", "session_url": "https://harness.example.test/sessions/fictional-42",
                    })
                    self.assertFalse(reported.is_error, reported.content)
                    self.assertEqual(reported.structured_content["receipt"], f"{run} · Reported · {ticket}")
                    collected = io_action(origin, "worker-handoff", cookie=owner_cookie, data={
                        "run": run, "transition": "collect", "note": "Applied the checked result.",
                    })
                    self.assertEqual(collected["receipt"], f"{run} · Collected · {ticket}")
                    expected = io_action(origin, "task", cookie=owner_cookie, query={"id": ticket})["workers"]
                    remote = read_json(origin, MOUNT + "/api/v1/raft/task", headers=headers, query={"id": ticket})
                    self.assertEqual(remote["workers"], expected)
                    for client in (worker, owner):
                        detail = await client.call_tool("taskboard_ticket", {"ticket": ticket})
                        self.assertFalse(detail.is_error, detail.content)
                        self.assertEqual(detail.structured_content["workers"], expected)
                    cli_output = cli_success(python, ROOT, worker_env, "--local-dri", worker_id, "show", ticket, "--json")
                    self.assertEqual(json.loads(cli_output)["workers"], expected)
                    details = cli_success(python, ROOT, owner_env, "workers", ticket)
                    self.assertIn("Recorded · local-model · local-harness", details)
                    self.assertIn("Session ID · fictional-42", details)
                activity = io_action(origin, "task-activity", cookie=owner_cookie, query={"id": ticket})["items"]
                report, = [event for event in activity if event["context"].get("worker_report_id") == expected[0]["id"]]
                collect, = [event for event in activity if event["context"].get("worker_disposition_id") == expected[0]["id"]]
                self.assertEqual((report["actor"], collect["actor"]), (worker_id, owner_id))

    async def test_historical_activity_matches_signed_http_cli_and_mcp(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-backfill-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                entry = io_action(origin, "create-knowledge", cookie=cookie, data={
                    "project": "COURSE", "title": "Sample reflection", "brief": "Keep the evidence.",
                })["id"]
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                blake_actor = io_action(origin, "context", cookie=blake_cookie)["actor"]["id"]
                for ticket, signer, session in (("T-1", actor, cookie), (entry, blake_actor, blake_cookie)):
                    writer_env = {**environment, "TASKBOARD_COMPAT_COOKIE": session}
                    payload = {"ticket": ticket, "kind": "checkpoint", "note": "Original reflection.",
                               "occurred_at": "2025-06-02T00:00:00Z", "request_key": f"reflection:fictional:{ticket}",
                               "source_url": "https://example.test/old-reflection", "source_author": "Original author"}
                    async with connect(writer_env) as client:
                        result = await client.call_tool("taskboard_backfill_activity", payload)
                        self.assertFalse(result.is_error, result.content)
                        receipt = result.structured_content
                        cli_receipt = cli_success(python, ROOT, writer_env, "backfill-activity", ticket, payload["note"],
                                                  "--kind", payload["kind"], "--occurred-at", payload["occurred_at"],
                                                  "--request-key", payload["request_key"], "--source-url", payload["source_url"],
                                                  "--source-author", payload["source_author"])
                        self.assertEqual(json.loads(cli_receipt), receipt)
                        http = {"id": ticket, **{key: value for key, value in payload.items() if key != "ticket"}}
                        self.assertEqual(io_action(origin, "backfill-activity", cookie=session, data=http), receipt)
                        activity = io_action(origin, "task-activity", cookie=session, query={"id": ticket})["items"]
                        event, = [item for item in activity if item.get("backfill")]
                        self.assertEqual((event["id"], event["at"], event["actor"]),
                                         (receipt["event_id"], payload["occurred_at"], signer))

    async def test_goal_creation_choices_and_advisory_match_http_cli_and_mcp(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-goal-setup-feedback-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                kind = {"kind": "standing"}
                legacy = io_action(origin, "save-goal", cookie=cookie, data={
                    **kind, "summary": "Legacy Goal creation.",
                })
                self.assertEqual(legacy["feedback"][0]["code"], "GOAL_ADVANCE_SETUP_GUIDANCE")
                clear = {**kind, "summary": ""}
                io_action(origin, "save-goal", cookie=cookie, data=clear)
                async with connect(environment) as client:
                    summary = "Check a new Goal with the default schedule."
                    terminal = cli_success(python, ROOT, environment, "save-goal", "standing", summary)
                    self.assertIn("Committed", terminal)
                    first = io_action(origin, "save-goal", cookie=cookie, data={
                        **kind, "summary": summary, "initial_advance": "with_review",
                    })
                    self.assertNotIn("feedback", first)
                    saved = await client.call_tool("taskboard_save_standing_goal", {"summary": summary})
                    self.assertFalse(saved.is_error, saved.content)
                    self.assertEqual(saved.structured_content, first)
                    outcome = io_action(origin, "goal-outcome", cookie=cookie, query={"ticket": first["ticket"]})
                    self.assertEqual(outcome["work_setup"]["advance_mode"], "with_review")
                    self.assertEqual(outcome["schedules"], [])
                    io_action(origin, "save-goal", cookie=cookie, data=clear)

                summary = "Review a separate contributor's sample."
                create = {**kind, "summary": summary, "initial_advance": "review_only"}
                first = io_action(origin, "save-goal", cookie=cookie, data=create)
                ticket = first["ticket"]
                self.assertEqual((first["feedback"][0]["level"], first["feedback"][0]["code"]),
                                 ("advisory", "GOAL_REVIEW_ONLY_GUIDANCE"))
                self.assertNotIn("override", first["feedback"][0])
                terminal = cli_success(python, ROOT, environment, "save-goal", "standing", summary, "--review-only")
                self.assertIn("Committed", terminal)
                self.assertIn("Advisory [GOAL_REVIEW_ONLY_GUIDANCE]", terminal)
                self.assertEqual(terminal.count(first["feedback"][0]["message"]), 1)
                setup = {"ticket": ticket, "advance_owner": None, "review": {"local_time": "09:00", "time_zone": "UTC"}}
                async with connect(environment) as client:
                    saved = await client.call_tool("taskboard_save_standing_goal", {"summary": summary, "review_only": True})
                    self.assertFalse(saved.is_error, saved.content)
                    self.assertEqual(saved.structured_content, first)
                    result = await client.call_tool("taskboard_save_goal_work_setup", setup)
                    self.assertFalse(result.is_error, result.content)
                    self.assertTrue(result.structured_content["changed"])
                    self.assertEqual(result.structured_content["feedback"], [{
                        "level": "warning", "code": "GOAL_ADVANCE_UNCONFIGURED", "field": "advance_mode",
                        "message": "Schedule a Review for the Goal owner. Assign linked tickets to contributors when they share the outcome.",
                    }])
                    direct = io_action(origin, "save-goal-work-setup", cookie=cookie, data=setup)
                    terminal = cli_success(python, ROOT, environment, "save-goal-work-setup", "--ticket", ticket,
                                           "--advance-owner", "unset", "--review", "09:00", "UTC")
                    self.assertEqual(json.loads(terminal), direct)
                    self.assertEqual(result.structured_content["feedback"], direct["feedback"])
                    configured = await client.call_tool("taskboard_save_goal_work_setup", {
                        **setup, "advance_owner": "agent", "advance_mode": "with_review",
                    })
                    self.assertFalse(configured.is_error, configured.content)
                    self.assertNotIn("feedback", configured.structured_content)
                    io_action(origin, "save-goal", cookie=cookie, data=create)
                    outcome = io_action(origin, "goal-outcome", cookie=cookie, query={"ticket": ticket})
                    self.assertEqual(outcome["work_setup"]["advance_mode"], "with_review")

    async def test_source_duplicate_advisory_and_retry(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        dsn = os.environ.get("TASKBOARD_MCP_TEST_POSTGRES_DSN")
        with TemporaryDirectory(prefix="taskboard-source-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), postgres_dsn=dsn) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database, postgres_dsn=dsn)
                url = "https://example.test/notes"
                io_action(origin, "link-reference", cookie=cookie, data={
                    "id": "T-1", "label": "Notes", "url": url + "?id=private-value",
                })
                args = ("link-reference", "T-1", "Section", url + "#section")
                terminal = cli(python, ROOT, environment, *args)
                self.assertEqual(terminal.returncode, 1)
                self.assertIn("--duplicate-reason", terminal.stderr)
                self.assertNotIn("private-value", terminal.stderr)
                async with connect(environment) as client:
                    params = {"ticket": "T-1", "label": "Section", "url": url + "#section"}
                    advisory = await client.call_tool("taskboard_link_reference", params)
                    self.assertTrue(advisory.is_error)
                    self.assertEqual(advisory.structured_content["feedback"][0]["code"], "DUPLICATE_SOURCE")
                    self.assertNotIn("private-value", str(advisory))
                    saved = await client.call_tool("taskboard_link_reference", {
                        **params, "duplicate_reason": "Keep section."
                    })
                    self.assertFalse(saved.is_error, saved.content)
                terminal = cli(python, ROOT, environment, *args[:-1], url + "#appendix",
                               "--duplicate-reason", "Keep appendix.")
                self.assertEqual(terminal.returncode, 0, terminal.stderr)

    async def test_signed_action_feedback_matches_http_cli_and_mcp(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-feedback-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                note = "A complete note with useful detail. " * 120
                before = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-1"})["items"]
                body = {"id": "T-1", "transition": "start", "note": note}
                with self.assertRaises(HTTPError) as advised:
                    io_action(origin, "advance-task", cookie=cookie, data=body)
                with advised.exception as error:
                    self.assertEqual(error.code, 400)
                    expected = json.load(error)["feedback"]
                self.assertEqual((expected[0]["level"], expected[0]["override"]), ("advisory", "force_text"))
                self.assertEqual(expected[0]["reason_field"], "force_text_reason")
                terminal = cli(python, ROOT, environment, "start", "T-1", note)
                self.assertEqual((terminal.returncode, terminal.stdout), (1, ""))
                self.assertIn("Advisory [TEXT_LENGTH_CONFIRMATION_REQUIRED]", terminal.stderr)
                self.assertIn("--force-text", terminal.stderr)
                terminal = cli(python, ROOT, environment, "complete-goal-run", "G-999", "fictional-run", "Review evidence.")
                self.assertEqual((terminal.returncode, terminal.stdout), (1, ""))
                self.assertEqual(json.loads(terminal.stderr)["feedback"][0]["level"], "error")
                async with connect(environment) as client:
                    parameters = {"ticket": "T-1", "note": note}
                    advisory = await client.call_tool("taskboard_start", parameters)
                    self.assertTrue(advisory.is_error)
                    self.assertEqual(advisory.structured_content, {"status": 400, "feedback": expected})
                    missing = await client.call_tool("taskboard_start", {**parameters, "force_text": True})
                    self.assertTrue(missing.is_error)
                    self.assertEqual(missing.structured_content["feedback"][0]["code"], "ADVISORY_REASON_REQUIRED")
                    self.assertEqual(io_action(origin, "task-activity", cookie=cookie, query={"id": "T-1"})["items"], before)
                    saved = await client.call_tool("taskboard_start", {**parameters, "force_text": True, "force_text_reason": "Keep the full fixture text."})
                    self.assertFalse(saved.is_error, saved.content)
                    self.assertIn("T-1", saved.structured_content["receipt"])
                    self.assertEqual(len(io_action(origin, "task-activity", cookie=cookie, query={"id": "T-1"})["items"]),
                                     len(before) + 1)

    async def test_pending_ask_feedback_and_exact_retry_across_clients(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-ask-advisory-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                human_session(origin, "Sam")
                action = "raise-attention"
                draft = {"id": "T-1", "reason": "Which format?", "recipient_name": "Sam",
                         "options": '["CSV"]', "request_key": "format"}
                io_action(origin, action, cookie=cookie, data={
                    **draft, "reason": "Which scope?", "request_key": "scope",
                })

                def sent():
                    return io_action(origin, "my-sent-requests", cookie=cookie, query={"id": "T-1"})

                before = sent()
                with self.assertRaises(HTTPError) as advised:
                    io_action(origin, action, cookie=cookie, data=draft)
                with advised.exception as error:
                    self.assertEqual(error.code, 409)
                    body = json.load(error)
                self.assertEqual(body["code"], "ASK_ALREADY_PENDING")
                self.assertEqual((body["feedback"][0]["level"], body["feedback"][0]["override"]), ("advisory", "force"))

                terminal = (action, "T-1", draft["reason"], "--on", "Sam", "--option", "CSV",
                            "--request-key", draft["request_key"])
                rejected = cli(python, ROOT, environment, *terminal)
                self.assertEqual((rejected.returncode, rejected.stdout), (1, ""))
                self.assertIn("Advisory [ASK_ALREADY_PENDING]", rejected.stderr)
                self.assertIn("--force-reason", rejected.stderr)
                tool = "taskboard_raise_attention"
                parameters = {"ticket": "T-1", "reason": draft["reason"], "recipient": "Sam",
                              "options": ["CSV"], "request_key": draft["request_key"]}
                async with connect(environment) as client:
                    advisory = await client.call_tool(tool, parameters)
                    self.assertTrue(advisory.is_error)
                    self.assertEqual(advisory.structured_content, {"status": 409, "feedback": body["feedback"]})
                    self.assertEqual(sent(), before)
                    saved = await client.call_tool(tool, {
                        **parameters, "force": True, "force_reason": "The export format needs a separate answer.",
                    })
                    self.assertFalse(saved.is_error, saved.content)
                    replay = cli_success(python, ROOT, environment, *terminal)
                    self.assertIn(f"Attention request ID: {saved.structured_content['id']}", replay)
                    self.assertEqual(len(sent()["items"]), len(before["items"]) + 1)

    async def test_review_assessment_feedback_preserves_the_offered_occurrence(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-review-feedback-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                saved = io_action(origin, "save-goal", cookie=cookie, data={"kind": "standing", "summary": "Fixture Goal"})
                ticket = saved["ticket"]
                start_at = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
                async with connect(environment) as client:
                    schedule = await client.call_tool("taskboard_goal_reminder", {
                        "ticket": ticket, "change": "enable", "cadence_hours": 6, "next_at": start_at,
                    })
                    self.assertFalse(schedule.is_error, schedule.content)
                    offers = io_action(origin, "my-goal-occurrences", cookie=cookie)["items"]
                    review, = [item for item in offers if item["ticket"] == ticket and item["kind"] == "review"]
                    note = "Review the exact scheduled slot."
                    body = {"id": ticket, "occurrence_key": review["key"], "note": note}
                    with self.assertRaises(HTTPError) as advised:
                        io_action(origin, "complete-goal-occurrence", cookie=cookie, data=body)
                    with advised.exception as error:
                        self.assertEqual(error.code, 409)
                        response = json.load(error)
                    feedback = response["feedback"]
                    self.assertEqual(response["missing_fields"], ["status", "reason", "next_action"])
                    self.assertEqual((feedback[0]["level"], feedback[0]["override"]),
                                     ("advisory", "force_without_assessment"))
                    invalid = {**body, "force_without_assessment": 1}
                    with self.assertRaises(HTTPError) as rejected:
                        io_action(origin, "complete-goal-occurrence", cookie=cookie, data=invalid)
                    with rejected.exception as error:
                        self.assertEqual(error.code, 400)
                        self.assertEqual(json.load(error)["feedback"][0]["level"], "error")
                    terminal = cli(python, ROOT, environment, "goal-complete", ticket, review["key"], note)
                    self.assertEqual((terminal.returncode, terminal.stdout), (1, ""))
                    self.assertIn("Advisory [GOAL_REVIEW_ASSESSMENT_REQUIRED]", terminal.stderr)
                    tool = "taskboard_complete_goal_occurrence"
                    payload = {"ticket": ticket, "occurrence_key": review["key"], "note": note}
                    held = await client.call_tool(tool, payload)
                    self.assertTrue(held.is_error, held.content)
                    self.assertEqual(held.structured_content, {"status": 409, "feedback": feedback})
                    offers = io_action(origin, "my-goal-occurrences", cookie=cookie)["items"]
                    self.assertIn(review["key"], {item["key"] for item in offers})
                    forced = await client.call_tool(tool, {**payload, "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path."})
                    self.assertFalse(forced.is_error, forced.content)
                    self.assertEqual(forced.structured_content, io_action(origin, "complete-goal-occurrence",
                                                                        cookie=cookie, data=body))

    async def test_stats_runtime_coverage_matches_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-stats-coverage-") as temporary:
            folder = Path(temporary)
            public_cert, key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, key, direct_reads=True,
                                project_admin=True, runtime_coverage=True) as mounted:
                origin, team_cookie, database, team_env = mounted
                seed(python, ROOT, origin, team_cookie, database)
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, team_env, folder, public_cert, sam)
                read_json(origin, MOUNT + "/api/v1/projects", cookie=sam, data={
                    "prefix": "LAB", "title": "Private runtime fixture", "visibility": "ring1",
                })
                now = datetime.now(timezone.utc).replace(microsecond=0)
                minute = now.replace(second=0)
                start = (minute - timedelta(minutes=3)).isoformat()
                end = (minute + timedelta(minutes=1)).isoformat()
                observed = (now - timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
                action = "stats-runtime-coverage"
                tool = "taskboard_stats_runtime_coverage"
                query = {"from": start, "to": end}
                io_action(origin, "report-runtime-observation", cookie=team_cookie, data={
                    "project": "T", "state": "working", "observed_at": observed,
                    "raft_status": "active; working", "run_id": str(UUID(int=1)),
                })
                expected = io_action(origin, action, cookie=team_cookie, query={"project": "T", **query})
                self.assertEqual(expected["project"]["observed_through"], observed)
                project_agent = next(agent for agent in expected["project"]["agents"] if agent["name"] == "Avery")
                all_projects_agent = next(agent for agent in expected["all"]["agents"] if agent["id"] == project_agent["id"])
                self.assertEqual(all_projects_agent, project_agent)
                self.assertNotIn("LAB", {entry["project"] for entry in expected["all"]["projects"]})
                self.assertEqual(json.loads(cli_success(python, ROOT, team_env, action, "T", "--from", start, "--to", end)),
                                 expected)
                endpoint = MOUNT + "/api/v1/raft/" + action
                async with connect(team_env) as team, connect(local_env) as local:
                    result = await team.call_tool(tool, {"project": "T", "start": start, "end": end})
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(result.structured_content, expected)

                    for project, client, environment, cli_options, http_auth in (
                        ("LAB", team, team_env, (), {"cookie": team_cookie}),
                        ("COURSE", local, local_env, ("--local-dri", local_env["TASKBOARD_LOCAL_DRI"]),
                         {"headers": local_headers}),
                    ):
                        params = {"project": project, **query}
                        with self.assertRaises(HTTPError) as denied:
                            read_json(origin, endpoint, query=params, **http_auth)
                        with denied.exception as error:
                            self.assertEqual(error.code, 404)
                        terminal = cli(python, ROOT, environment, *cli_options, action, project, "--from", start, "--to", end)
                        self.assertNotEqual(terminal.returncode, 0)
                        self.assertIn("Not found", terminal.stderr)
                        result = await client.call_tool(tool, {"project": project, "start": start, "end": end})
                        self.assertTrue(result.is_error, result.content)
                        self.assertIn("Not found", result.content[0].text)

    async def test_project_reads_match_browser_http_and_signed_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-watcher-settings-") as temporary:
            folder = Path(temporary)
            public_cert, key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, key, direct_reads=True) as mounted:
                origin, team_cookie, database, team_env = mounted
                seed(python, ROOT, origin, team_cookie, database)
                local_env, local_headers = local_reader(origin, team_env, folder, public_cert, human_session(origin, "Sam"))
                path = MOUNT + "/api/v1/projects/COURSE/watcher-config"
                initial = read_json(origin, path, cookie=team_cookie)
                settings = {**initial["settings"], "batch_window_seconds": 60, "ci_mode": "summary"}
                saved = read_json(origin, path, method="PUT", cookie=team_cookie, headers={"Origin": origin},
                                  data={"expected_revision": initial["revision"], "settings": settings})
                self.assertGreater(saved["revision"], initial["revision"])
                browser = read_json(origin, path, cookie=team_cookie)
                self.assertEqual(browser, saved)

                bench = {"project": "COURSE", "key": "bench"}
                io_action(origin, "define-resource", cookie=team_cookie, data={
                    **bench, "title": "Fixture bench", "conditions": "Check bench availability.", "max_minutes": 5,
                })
                claim = io_action(origin, "claim-resource", cookie=team_cookie, data={
                    **bench, "request_key": str(UUID(int=1)), "minutes": 5, "checked_conditions": True, "ticket": "COURSE-1",
                })["claim"]
                renewed = io_action(origin, "renew-resource", cookie=team_cookie, data={
                    **bench, "request_key": str(UUID(int=2)), "claim_id": claim["claim_id"], "revision": claim["revision"],
                    "minutes": 5,
                })["claim"]

                def resource_payload(response):
                    stable = dict(response)
                    if "as_of" in stable:
                        datetime.fromisoformat(stable.pop("as_of"))
                    return stable

                for environment, auth, options, editable in (
                    (team_env, {"cookie": team_cookie}, (), True),
                    (local_env, {"headers": local_headers}, ("--local-dri", local_env["TASKBOARD_LOCAL_DRI"]), False),
                ):
                    action = read_json(origin, MOUNT + "/api/v1/raft/project-watcher-config",
                                       query={"project": "COURSE"}, **auth)
                    terminal = cli_success(python, ROOT, environment, *options, "project-watcher-config", "COURSE")
                    self.assertEqual({key: value for key, value in action.items() if key != "next_step"},
                                     {**browser, "editable": editable})
                    self.assertEqual(json.loads(terminal), action)
                    async with connect(environment) as client:
                        result = await client.call_tool("taskboard_project_watcher_config", {"project": "COURSE"})
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, action)

                        async def resource_read(action_name, filters, arguments):
                            signed = read_json(origin, MOUNT + "/api/v1/raft/" + action_name, query=filters, **auth)
                            terminal = cli_success(python, ROOT, environment, *options, action_name, *arguments)
                            result = await client.call_tool("taskboard_" + action_name.replace("-", "_"), filters)
                            self.assertFalse(result.is_error, result.content)
                            self.assertEqual(resource_payload(json.loads(terminal)), resource_payload(signed))
                            self.assertEqual(resource_payload(result.structured_content), resource_payload(signed))
                            return signed

                        listed = await resource_read("project-resources", {"project": "COURSE"}, ("course",))
                        self.assertEqual([entry["key"] for entry in listed["items"]], ["bench"])
                        self.assertEqual(listed["items"][0]["claim"], renewed)
                        first = await resource_read("resource-history", {**bench, "limit": 1}, ("COURSE", "bench", "--limit", "1"))
                        cursor = first["next_cursor"]
                        self.assertIsInstance(cursor, int)
                        second = await resource_read("resource-history", {**bench, "limit": 1, "before": cursor},
                                                     ("COURSE", "bench", "--limit", "1", "--before", str(cursor)))
                        self.assertEqual([row["action"] for row in first["items"] + second["items"]], ["renew", "claim"])
                        self.assertIsNone(second["next_cursor"])

                        filters = {"view": "all", "limit": 1}
                        scope_options = () if options else ("--scope", "all")
                        if scope_options:
                            filters["scope"] = "all"
                        action_path = MOUNT + "/api/v1/raft/reports-summary"
                        signed = read_json(origin, action_path, query=filters, **auth)
                        self.assertTrue(signed["items"])
                        if options:
                            explicit = read_json(origin, action_path, query={**filters, "project": "COURSE"}, **auth)
                            self.assertEqual(signed, explicit)
                            with self.assertRaises(HTTPError) as denied:
                                read_json(origin, MOUNT + "/api/v1/reports",
                                          query={**filters, "summary": "true"}, **auth)
                            self.assertEqual(denied.exception.code, 403)
                            denied.exception.close()
                        else:
                            summary = read_json(origin, MOUNT + "/api/v1/reports",
                                                query={**filters, "summary": "true"}, **auth)
                            self.assertEqual({key: value for key, value in signed.items() if key != "next_step"}, summary)
                        output = cli_success(python, ROOT, environment, *options, "reports-summary",
                                             *scope_options, "--view", "all", "--limit", "1")
                        self.assertEqual(json.loads(output), signed)
                        result = await client.call_tool("taskboard_reports_summary", filters)
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, signed)
                        await self.verify_project_postboard(python, origin, folder, environment, options, auth, client)

    async def verify_project_postboard(self, python, origin, folder, environment, options, auth, client):
        async def tool(action, **fields):
            result = await client.call_tool(action, fields)
            self.assertFalse(result.is_error, result.content)
            return result.structured_content

        def read(action, **fields):
            return read_json(origin, MOUNT + "/api/v1/raft/" + action, query=fields, **auth)

        def terminal(*args):
            return json.loads(cli_success(python, ROOT, environment, *options, *args))

        owner = read_json(origin, MOUNT + "/api/v1/raft/context", **auth)["actor"]["id"]
        project = "COURSE"
        query = {"project": project, "dri": owner}
        initial = read("dri-postboard", **query)
        self.assertIsNone(initial["current"])
        self.assertTrue(initial["can_edit"])
        self.assertEqual(await tool("taskboard_dri_postboard", **query), initial)
        self.assertEqual(terminal("dri-postboard", project, owner), initial)

        content = folder / "postboard.md"
        notes = "Fixture postboard\n\n```mermaid\nflowchart LR\n  A --> B\n```\n"
        content.write_text(notes, encoding="utf-8")
        save = ("save-dri-postboard", project, "--content-file", str(content), "--source-ticket", "COURSE-1")
        first = terminal(*save)["current"]
        self.assertEqual((first["revision_id"], first["content"]), (1, notes))
        second = (await tool("taskboard_save_dri_postboard", project=project, content="Reviewed the fixture.",
                             source_ticket_ids=["COURSE-1"], expected_revision_id=1))["current"]
        self.assertEqual(second["revision_id"], 2)
        self.assertEqual([source["key"] for source in second["sources"]], ["COURSE-1"])

        stale = cli(python, ROOT, environment, *options, *save, "--expected-revision-id", "1")
        self.assertNotEqual(stale.returncode, 0)
        self.assertIn("The postboard changed", stale.stderr)
        current = read("dri-postboard", **query)
        self.assertEqual(current["current"], second)
        self.assertEqual(await tool("taskboard_dri_postboard", **query), current)
        self.assertEqual(terminal("dri-postboard", project, owner), current)

        history = ("dri-postboard-history", project, owner, "--limit", "1")
        newest = read("dri-postboard-history", **query, limit=1)
        self.assertEqual((newest["items"], newest["next_cursor"]), ([second], 2))
        self.assertEqual(await tool("taskboard_dri_postboard_history", **query, limit=1), newest)
        self.assertEqual(terminal(*history), newest)
        older = read("dri-postboard-history", **query, limit=1, before=2)
        self.assertEqual((older["items"], older["next_cursor"]), ([first], None))
        self.assertEqual(await tool("taskboard_dri_postboard_history", **query, limit=1, before=2), older)
        self.assertEqual(terminal(*history, "--before", "2"), older)

        if options:
            denied = await client.call_tool("taskboard_dri_postboard", {"project": "T", "dri": owner})
            self.assertTrue(denied.is_error, denied.content)
            self.assertIn("Not found", denied.content[0].text)

    async def test_project_extension_health_matches_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-extension-health-") as temporary:
            folder = Path(temporary)
            public_cert, key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, key, direct_reads=True) as mounted:
                origin, team_cookie, database, team_env = mounted
                seed(python, ROOT, origin, team_cookie, database)
                with closing(sqlite3.connect(database)) as db, db:
                    db.execute(
                        """INSERT INTO extension_health (project, extension_id, last_report_at, events_accepted)
                           VALUES ('COURSE', 'external-agent:fixture', '2020-01-01T00:00:00Z', 12)""",
                    )
                browser = read_json(origin, MOUNT + "/api/v1/projects/COURSE/extension-health", cookie=team_cookie)
                self.assertEqual(browser, {"project": "COURSE", "items": [{
                    "extension_id": "external-agent:fixture", "state": "stale",
                    "last_report_at": "2020-01-01T00:00:00Z", "events_accepted": 12,
                }]})
                signed_path = MOUNT + "/api/v1/raft/project-extension-health"
                params = {"project": "COURSE"}
                action = read_json(origin, signed_path, cookie=team_cookie, query=params)
                self.assertEqual({key: value for key, value in action.items() if key != "next_step"}, browser)
                cli_read = cli_success(python, ROOT, team_env, "project-extension-health", "COURSE")
                self.assertEqual(json.loads(cli_read), action)
                async with connect(team_env) as client:
                    result = await client.call_tool("taskboard_project_extension_health", params)
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(result.structured_content, action)

                local_env, local_headers = local_reader(origin, team_env, folder, public_cert, human_session(origin, "Sam"))
                with self.assertRaises(HTTPError) as denied:
                    read_json(origin, signed_path, headers=local_headers, query=params)
                self.assertEqual(denied.exception.code, 403)
                denied.exception.close()
                result = cli(python, ROOT, local_env, "--local-dri", local_env["TASKBOARD_LOCAL_DRI"],
                             "project-extension-health", "COURSE")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("manager", result.stderr)
                async with connect(local_env) as client:
                    result = await client.call_tool("taskboard_project_extension_health", params)
                    self.assertTrue(result.is_error)
                    self.assertIn("manager", result.content[0].text)

    async def test_decision_delivery_read_matches_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-decision-route-") as temporary:
            folder = Path(temporary)
            public_cert, key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, key, direct_reads=True) as mounted:
                origin, team_cookie, database, team_env = mounted
                seed(python, ROOT, origin, team_cookie, database)
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, team_env, folder, public_cert, sam)
                local_dri = local_env["TASKBOARD_LOCAL_DRI"]
                read_json(origin, MOUNT + f"/api/v1/personal-agents/local-dris/{local_dri}",
                          cookie=sam, method="PUT", headers={"Origin": origin}, data={"human_questions": "taskboard"})
                io_action(origin, "handoff", cookie=team_cookie,
                          data={"id": "COURSE-1", "owner": local_dri, "note": "Review this sample."})
                action_path = "/api/v1/raft/"
                team_cli_env = {**team_env, "TASKBOARD_URL": origin + MOUNT, "SSL_CERT_FILE": str(public_cert),
                                "SLOCK_CURRENT_AGENT_ID": str(UUID(int=40))}

                async def verify(ticket, env, auth, cli_env, cli_options, recipient):
                    def action(name, **options):
                        return read_json(origin, MOUNT + action_path + name, **auth, **options)

                    action("advance-task", data={"id": ticket, "transition": "start", "note": "Check the sample."})
                    sent = action("advance-task", data={
                        "id": ticket, "transition": "assign-human", "note": "Which format?",
                        "options": '["Summary"]', "selection_mode": "single", **recipient,
                    })["decision_delivery"]
                    query = {"id": ticket, "request_id": sent["request_id"]}
                    signed = action("decision-delivery", query=query)
                    cli_path = action_path + f"decision-delivery?id={ticket}&request_id={sent['request_id']}"
                    self.assertEqual(json.loads(cli_success(python, ROOT, cli_env, *cli_options, "api", cli_path)), signed)
                    arguments = (*cli_options, "decision-delivery", ticket, str(sent["request_id"]))
                    self.assertEqual(json.loads(cli_success(python, ROOT, cli_env, *arguments)), signed)
                    async with connect(env) as client:
                        tool = "taskboard_decision_delivery"
                        params = {"ticket": ticket, "request_id": sent["request_id"]}
                        result = await client.call_tool(tool, params)
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, signed)
                        read_json(origin, MOUNT + f"/api/v1/tasks/{ticket}/decision", cookie=sam,
                                  data={"request_id": sent["request_id"], "choice": "Summary", "note": "Summary"})
                        with self.assertRaises(HTTPError) as closed:
                            action("decision-delivery", query=query)
                        with closed.exception as response:
                            self.assertEqual(response.code, 404)
                        result = await client.call_tool(tool, params)
                        self.assertTrue(result.is_error, result.content)
                        denied = cli(python, ROOT, cli_env, *arguments)
                        self.assertNotEqual(denied.returncode, 0)
                        self.assertIn("Not found", denied.stderr)

                await verify("T-1", team_env, {"cookie": team_cookie}, team_cli_env, (), {"on_name": "Sam"})
                await verify("COURSE-1", local_env, {"headers": local_headers}, local_env, ("--local-dri", local_dri), {})

    def test_server_cli_preserves_existing_ticket_and_requires_the_server(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-upgraded-ledger-") as temporary:
            folder = Path(temporary)
            database = folder / "existing.sqlite3"
            public_cert, key = certificate(folder)
            old_title = "Review the original export"
            new_title = "Review the revised export"
            first_step = "Compare the existing sample."
            edit_reason = "Check the revised sample."

            def run(entrypoint, *arguments, env=None):
                return subprocess.run(
                    [python, "-B", entrypoint, *arguments], cwd=folder, env=env,
                    capture_output=True, text=True, timeout=15,
                )

            legacy = run(ROOT / "tests/integration/mcp_existing_ticket.py", database, old_title, first_step)
            self.assertEqual(legacy.returncode, 0, legacy.stderr)
            tasks = ROOT / "tasks"
            # The mounted Raft provider uses these deterministic synthetic identities.
            binding = run(tasks, "--db", database, "bind-owner", "--server", str(UUID(int=17)),
                          "--kind", "agent", "--subject", str(UUID(int=40)), "--ledger-key", "Avery")
            self.assertEqual(binding.returncode, 0, binding.stderr)

            with fixture_server(python, ROOT, folder / "service", public_cert, key, database=database) as mounted:
                origin, cookie, _, environment = mounted
                read = run(tasks, "show", "T-1", "--json", env=environment)
                self.assertEqual(read.returncode, 0, read.stderr)
                original = json.loads(read.stdout)["task"]
                self.assertEqual((original["id"], original["key"], original["title"], original["dri"], original["note"]),
                                 (1, "T-1", old_title, "Avery", first_step))

                edited = run(tasks, "edit", "T-1", edit_reason, "--title", new_title, env=environment)
                self.assertEqual(edited.returncode, 0, edited.stderr)
                self.assertIn("Details updated", edited.stdout)
                compatibility = run(tasks, "--shared", "show", "T-1", "--json", env=environment)
                self.assertEqual(compatibility.returncode, 0, compatibility.stderr)
                signed = io_action(origin, "task", cookie=cookie, query={"id": "T-1"})
                self.assertEqual(json.loads(compatibility.stdout), signed)
                self.assertEqual((signed["task"]["id"], signed["task"]["key"], signed["task"]["title"],
                                  signed["task"]["dri"], signed["task"]["note"]),
                                 (1, "T-1", new_title, "Avery", first_step))
                activity = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-1"})["items"]
                self.assertEqual([(event["action"], event["actor"], event["note"]) for event in activity[:2]],
                                 [("log", "Avery", "Ticket details updated."), ("add", "Avery", first_step)])
                self.assertEqual(activity[0]["details"], edit_reason)

            before = database.read_bytes()
            direct_env = {"TASKBOARD_URL": origin + MOUNT, "SSL_CERT_FILE": str(public_cert),
                          "XDG_CONFIG_HOME": str(folder / "empty-config"), "NO_PROXY": "127.0.0.1"}
            for arguments in (("show", "T-1"), ("edit", "T-1", "Try after stopping.", "--title", "Rejected")):
                with self.subTest(command=arguments[0]):
                    stopped = run(tasks, *arguments, env=direct_env)
                    self.assertEqual(stopped.returncode, 1, stopped.stderr)
                    self.assertIn("Could not reach Taskboard.", stopped.stderr)
                    self.assertEqual(database.read_bytes(), before)

    async def test_raft_channel_mutation_matches_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-raft-channel-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), raft_channel=True) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                teammate_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                project = {"project": "COURSE"}
                path = MOUNT + "/api/v1/projects/COURSE/raft-channel"
                tool = "taskboard_set_raft_channel"
                denial = "Only this project's manager can access its Raft channel setting."
                channel = {"id": FIXTURE_RAFT_CHANNEL_ID, "name": FIXTURE_RAFT_CHANNEL_NAME}

                def http_state():
                    return read_json(origin, path, cookie=cookie)

                async with connect(environment) as manager, connect(teammate_env) as teammate:
                    for options, channel_id, flags, state, expected_channel in (
                        ({"change": "set", "channel_id": channel["id"]},
                         channel["id"], ("--channel-id", channel["id"]), "configured", channel),
                        ({"change": "clear"}, "", ("--clear",), "unconfigured", None),
                    ):
                        before = http_state()
                        params = {**project, **options}
                        wire = {**project, "channel_id": channel_id}
                        blocked = await teammate.call_tool(tool, params)
                        self.assertTrue(blocked.is_error, blocked.content)
                        self.assertIn(denial, blocked.content[0].text)
                        with self.assertRaises(HTTPError) as rejected:
                            io_action(origin, "raft-channel-set", cookie=blake, data=wire)
                        with rejected.exception as response:
                            self.assertEqual((response.code, json.load(response)["error"]), (403, denial))
                        command = ("raft-channel-set", "COURSE", *flags)
                        denied_cli = cli(python, ROOT, teammate_env, *command)
                        self.assertNotEqual(denied_cli.returncode, 0)
                        self.assertIn(denial, denied_cli.stderr)
                        self.assertEqual(http_state(), before)

                        saved = await manager.call_tool(tool, params)
                        self.assertFalse(saved.is_error, saved.content)
                        expected = {**project, "state": state, "channel": expected_channel}
                        self.assertEqual({key: saved.structured_content[key] for key in expected}, expected)
                        self.assertEqual(
                            saved.structured_content, io_action(origin, "raft-channel-set", cookie=cookie, data=wire),
                        )
                        browser = read_json(origin, path, cookie=cookie, method="PUT", data={"channel_id": channel_id})
                        self.assertEqual(browser, {**expected, "receipt": saved.structured_content["receipt"]})
                        summary = f"{channel['name']} · {channel['id']}" if expected_channel else "Unconfigured"
                        self.assertIn(summary, cli_success(python, ROOT, environment, *command))

                        read = await manager.call_tool("taskboard_raft_channel", project)
                        self.assertFalse(read.is_error, read.content)
                        signed = io_action(origin, "raft-channel-show", cookie=cookie, query=project)
                        self.assertEqual(read.structured_content, signed)
                        self.assertEqual({key: signed[key] for key in expected}, expected)
                        self.assertEqual(http_state(), expected)
                        self.assertIn(summary, cli_success(python, ROOT, environment, "raft-channel-show", "COURSE"))

                        if expected_channel:
                            for invalid in ("", " ", "00000000-0000-0000-0000-000000000042"):
                                rejected = await manager.call_tool(tool, {**project, "change": "set", "channel_id": invalid})
                                self.assertTrue(rejected.is_error, rejected.content)
                                self.assertEqual(http_state(), expected)

    async def test_own_ready_history_matches_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-ready-history-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                avery = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                io_action(origin, "create-task", cookie=blake, data={
                    "project": "T", "title": "Reviewer roster fixture", "step": "Read the sample.",
                })
                picked, unknown = (f"taskboard-inbox-{marker * 64}" for marker in ("1", "2"))
                with closing(sqlite3.connect(database)) as db, db:
                    task_id, source = db.execute(
                        "SELECT tasks.id, events.id FROM tasks JOIN events ON events.task_id = tasks.id "
                        "WHERE tasks.project_prefix = 'T' AND tasks.id = 1 AND events.action = 'add'",
                    ).fetchone()
                    db.executemany(
                        """INSERT INTO inbox_wake_members (
                            id, recipient, project, task_id, ticket, cue_kind, cue_key, source_event_id,
                            receipt_ref, acceptance, observed_at
                        ) VALUES (?, ?, 'T', ?, 'T-1', 'ready', ?, ?, ?, ?, ?)""",
                        [(f"{envelope}:000000", avery, task_id, f"ready:{source}", source, envelope, acceptance, at)
                         for envelope, acceptance, at in (
                            (picked, "accepted", "2099-01-01T00:00:00Z"),
                            (unknown, "unknown", "2099-01-01T00:01:00Z"),
                        )],
                    )
                reference = f"{picked}:000000"
                offer = io_action(origin, "open-ready-wake", cookie=cookie, data={"wake_member": reference})
                start = io_action(origin, "advance-task", cookie=cookie, data={
                    "id": "T-1", "transition": "start", "note": "Check the fixture.", "wake_member": reference,
                })
                cli_args = ("ready-wake-history", "T-1", "--project", "T", "--limit", "1")
                other_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                async with connect(environment) as owner, connect(other_env) as other:
                    async def matching_page(client, session, env, before=None):
                        cursor = {} if before is None else {"before": before}
                        args = cli_args if before is None else (*cli_args, "--before", before)
                        query = {"project": "T", "limit": 1, **cursor}
                        signed = io_action(origin, "my-ready-wake-history", cookie=session,
                                           query={**query, "id": "T-1"})
                        self.assertEqual(json.loads(cli_success(python, ROOT, env, *args)), signed)
                        result = await client.call_tool("taskboard_ready_wake_history", {**query, "ticket": "T-1"})
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, signed)
                        return signed

                    first = await matching_page(owner, cookie, environment)
                    unknown_row, = first["items"]
                    self.assertEqual(unknown_row["id"], f"{unknown}:000000")
                    self.assertIsNone(unknown_row["accepted_at"])
                    self.assertIsNotNone(first["next_cursor"])
                    second = await matching_page(owner, cookie, environment, first["next_cursor"])
                    picked_row, = second["items"]
                    self.assertEqual((picked_row["id"], picked_row["source_event_id"], picked_row["offered_at"],
                                      picked_row["start_event_id"]),
                                     (reference, source, offer["offered_at"], start["start_event_id"]))
                    self.assertIsNone(second["next_cursor"])
                    self.assertEqual(await matching_page(other, blake, other_env),
                                     {"items": [], "next_cursor": None})

    async def test_project_ticket_search_keeps_signed_order_cursor_and_visibility(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-project-search-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), project_admin=True) as mounted:
                origin, cookie, _, environment = mounted
                actor = io_action(origin, "context", cookie=cookie)["actor"]["id"]
                sam = human_session(origin, "Sam")
                projects = MOUNT + "/api/v1/projects"
                read_json(origin, projects, cookie=sam, data={
                    "prefix": "LAB", "title": "Private search fixture", "visibility": "ring1",
                })
                read_json(origin, projects + "/LAB/ring1", cookie=sam, method="PUT", data={
                    "principal": actor, "allowed": True,
                })
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                denied_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}

                for project, title in (
                    ("LAB", "Release résumé"), ("LAB", "Release checklist"), ("LAB", "Archive samples"),
                    ("T", "Release outside the selected project"), ("LAB", "Release notes"),
                ):
                    io_action(origin, "create-task", cookie=cookie, data={
                        "project": project, "title": title, "step": "Read the fixture.",
                    })
                knowledge = io_action(origin, "create-knowledge", cookie=cookie, data={
                    "project": "LAB", "title": "Release guidance", "brief": "Review the fictional release guidance.",
                })["id"]

                tool = "taskboard_search_tickets"
                query = "ReLeAsE"
                cli_args = ("search", query, "--project", "LAB", "--limit", "2")
                async with connect(environment) as owner, connect(denied_env) as denied:
                    async def page(before, expected):
                        cursor = {} if before is None else {"before": before}
                        params = {"project": "LAB", "query": query, "limit": 2, **cursor}
                        wire = {"project": "LAB", "q": query, "limit": 2, **cursor}
                        args = cli_args if before is None else (*cli_args, "--before", str(before))
                        signed = io_action(origin, "search-tasks", cookie=cookie, query=wire)
                        result = await owner.call_tool(tool, params)
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, signed)
                        self.assertEqual([row["key"] for row in signed["items"]], expected)

                        cli_output = cli_success(python, ROOT, environment, *args)
                        self.assertEqual(
                            [line for line in cli_output.splitlines() if line.startswith(("LAB-", "T-"))],
                            [f"{row['key']} · {'Knowledge' if row.get('record_kind') == 'knowledge' else 'Ready'}"
                             f" · {row['title']}" for row in signed["items"]],
                        )
                        self.assertEqual([row["key"] for row in signed["items"] if row.get("record_kind") == "knowledge"],
                                         [knowledge] if knowledge in expected else [])
                        next_cursor = signed["next_cursor"]
                        if next_cursor is not None:
                            self.assertIn(f"More results: repeat with --before {next_cursor}.", cli_output)
                        else:
                            self.assertNotIn("More results:", cli_output)

                        with self.assertRaises(HTTPError) as rejected:
                            io_action(origin, "search-tasks", cookie=blake, query=wire)
                        with rejected.exception as response:
                            self.assertEqual(response.code, 404)
                        denied_cli = cli(python, ROOT, denied_env, *args)
                        self.assertNotEqual(denied_cli.returncode, 0)
                        self.assertIn("HTTP 404", denied_cli.stderr)
                        self.assertNotIn("LAB-", denied_cli.stdout + denied_cli.stderr)
                        refused = await denied.call_tool(tool, params)
                        self.assertTrue(refused.is_error, refused.content)
                        self.assertIn("Not found", refused.content[0].text)
                        self.assertNotIn("LAB-", refused.content[0].text)
                        return next_cursor

                    missing_scope = await owner.call_tool(tool, {"query": query})
                    self.assertTrue(missing_scope.is_error, missing_scope.content)
                    self.assertIn("project", missing_scope.content[0].text)
                    for blank in ("", " \t\n"):
                        invalid_scope = await owner.call_tool(tool, {"project": blank, "query": query})
                        self.assertTrue(invalid_scope.is_error, invalid_scope.content)
                        self.assertIn("Provide a project prefix", invalid_scope.content[0].text)
                    cursor = await page(None, [knowledge, "LAB-4"])
                    self.assertIsNotNone(cursor)
                    self.assertIsNone(await page(cursor, ["LAB-2", "LAB-1"]))

                    typed_wire = {"project": "LAB", "q": query, "type": "knowledge", "limit": 2}
                    typed_page = io_action(origin, "search-results", cookie=cookie, query=typed_wire)
                    hit, = typed_page["items"]
                    self.assertEqual((hit["type"], hit["key"]), ("knowledge", knowledge))
                    self.assertTrue(any(segment["match"] for segment in hit["snippet"]))
                    listed = await owner.call_tool("taskboard_search_results", {
                        "project": "LAB", "query": query, "type": "knowledge", "limit": 2,
                    })
                    self.assertFalse(listed.is_error, listed.content)
                    self.assertEqual(listed.structured_content, typed_page)
                    typed_cli = cli_success(python, ROOT, environment, "search-results", query,
                                            "--project", "LAB", "--type", "knowledge", "--limit", "2")
                    self.assertEqual(json.loads(typed_cli), typed_page)
                    exact_params = {"ref": hit["ref"]}
                    exact = io_action(origin, "search-result", cookie=cookie, query=exact_params)
                    detail = await owner.call_tool("taskboard_search_result", exact_params)
                    self.assertFalse(detail.is_error, detail.content)
                    self.assertEqual(detail.structured_content, exact)
                    self.assertEqual(json.loads(cli_success(python, ROOT, environment, "search-result", hit["ref"])),
                                     exact)
                    inaccessible = await denied.call_tool("taskboard_search_result", exact_params)
                    self.assertTrue(inaccessible.is_error, inaccessible.content)
                    self.assertIn("Not found", inaccessible.content[0].text)
                    self.assertNotIn(knowledge, inaccessible.content[0].text)

                    for note in ("Keep the cache", "Retain the sample"):
                        io_action(origin, "record-decision", cookie=cookie, data={
                            "id": "LAB-1", "note": note, "details": "Use this choice for the fictional fixture.",
                        })
                    typed_filters = {"type": "activity", "ticket": "LAB-1", "activity_type": "decision"}
                    activity_tool = "taskboard_search_results"
                    for text in (None, "cache"):
                        filters = {**typed_filters, **({"text_contains": text} if text else {})}
                        signed = io_action(origin, "search-results", cookie=cookie, query=filters)
                        result = await owner.call_tool(activity_tool, filters)
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, signed)
                        self.assertEqual(len(signed["items"]), 1 if text else 2)
                        args = ("--text-contains", text) if text else ()
                        output = cli_success(python, ROOT, environment, "search-results", "--type", "activity",
                                             "--ticket", "LAB-1", "--activity-type", "decision", *args)
                        self.assertEqual(json.loads(output), signed)
                    inaccessible = await denied.call_tool(activity_tool, typed_filters)
                    self.assertTrue(inaccessible.is_error, inaccessible.content)
                    self.assertIn("Not found", inaccessible.content[0].text)

    async def test_done_evidence_is_project_scoped(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        dsn = os.environ.get("TASKBOARD_MCP_TEST_POSTGRES_DSN")
        with TemporaryDirectory(prefix="taskboard-mcp-done-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), postgres_dsn=dsn) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database, postgres_dsn=dsn)
                document = io_action(origin, "project-advanced-settings", cookie=cookie, query={"project": "COURSE"})
                io_action(origin, "set-project-advanced-settings", cookie=cookie, data={
                    "project": "COURSE", "revision": str(document["revision"]),
                    "settings": {**document["settings"], "done_evidence_advisory": True},
                })
                async with connect(environment) as owner:
                    for ticket in ("T-1", "COURSE-1"):
                        draft = {"ticket": ticket, "note": "Checked the sample."}
                        start = await owner.call_tool("taskboard_start", draft)
                        self.assertFalse(start.is_error, start.content)
                        result = await owner.call_tool("taskboard_done", draft)
                        if ticket == "COURSE-1":
                            self.assertTrue(result.is_error)
                            self.assertIn("verified_by", result.content[0].text)
                            result = await owner.call_tool("taskboard_done", {
                                **draft, "verified_by": "Compared both rows.", "remaining": "None",
                            })
                        self.assertFalse(result.is_error, result.content)
                        saved = io_action(origin, "task", cookie=cookie, query={"id": ticket})["task"]
                        self.assertEqual(saved["state"], "done")
                        self.assertEqual("done_evidence" in saved["context"], ticket == "COURSE-1")

                    sam = human_session(origin, "Sam")
                    for via_mcp in (True, False):
                        created = io_action(origin, "create-task", cookie=cookie, data={
                            "project": "COURSE", "title": "Check for a duplicate", "step": "Compare both reports.",
                        })
                        ticket = created["key"]
                        ask = io_action(origin, "raise-attention", cookie=cookie, data={
                            "id": ticket, "reason": "Which report should we retain?", "recipient_name": "Sam",
                            "options": '["Original"]', "request_key": f"retain-{ticket}",
                        })
                        read_json(origin, MOUNT + f"/api/v1/notifications/requests/{ask['id']}/answer",
                                  cookie=sam, headers={"Origin": origin}, data={"selected_choices": ["Original"]})
                        ref = f"ask:{ask['id']}"
                        evidence = {"verified_by": "Compared both reports.", "remaining": "None"}
                        reason = "Duplicate of the original."
                        draft = {"ticket": ticket, "reason": reason, **evidence}
                        denied = await owner.call_tool("taskboard_close", draft)
                        self.assertTrue(denied.is_error)
                        self.assertIn(ref, denied.content[0].text)
                        note = "Retained the original report."
                        if via_mcp:
                            logged = await owner.call_tool("taskboard_log", {
                                "ticket": ticket, "note": note, "response_ref": ref, "disposition": "action",
                            })
                            self.assertFalse(logged.is_error, logged.content)
                            closed = await owner.call_tool("taskboard_close", draft)
                            self.assertFalse(closed.is_error, closed.content)
                        else:
                            cli_success(python, ROOT, environment, "log", ticket, note,
                                        "--response-ref", ref, "--disposition", "action")
                            cli_success(python, ROOT, environment, "close", ticket, reason,
                                        "--verified-by", evidence["verified_by"], "--remaining", evidence["remaining"])
                        history = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket})["items"]
                        self.assertEqual(history[0]["context"]["done_evidence"], evidence)
                        self.assertEqual(history[1]["context"]["response_acknowledgment"],
                                         {"response_ref": ref, "disposition": "action"})

    async def test_checklist_round_trip_uses_signed_permissions_and_stable_positions(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-checklist-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                editor = io_action(origin, "context", cookie=blake_cookie)["actor"]["id"]
                editor_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake_cookie}
                ticket = "T-1"

                def detail():
                    return io_action(origin, "task", cookie=cookie, query={"id": ticket})

                async def save(client, tool, **fields):
                    result = await client.call_tool(tool, {"ticket": ticket, **fields})
                    self.assertFalse(result.is_error, result.content)
                    self.assertIn("receipt", result.structured_content)

                async def readback(client):
                    result = await client.call_tool("taskboard_ticket", {"ticket": ticket})
                    self.assertFalse(result.is_error, result.content)
                    return result.structured_content

                self.assertIn("Checklist step added", cli_success(
                    python, ROOT, environment, "checklist", ticket, "add", "--label", "Verify sample",
                ))
                added = io_action(origin, "edit-checklist", cookie=cookie, data={
                    "id": ticket, "action": "add", "label": "Record baseline",
                })
                self.assertIn("Checklist step added", added["receipt"])

                async with connect(environment) as owner, connect(editor_env) as colleague:
                    saved = await readback(owner)
                    self.assertEqual(saved, detail())
                    self.assertEqual([(step["position"], step["label"]) for step in saved["checklist"]], [
                        (1, "Verify sample"), (2, "Record baseline"),
                    ])

                    edit = "taskboard_edit_checklist"
                    await save(owner, edit, action="add", label="Keep the result")
                    await save(owner, "taskboard_start", note="Read the samples.",
                               steps=["Discard this step"], started=[1], checked=[2])
                    steps = detail()["checklist"]
                    self.assertEqual([step["position"] for step in steps], [1, 2, 3, 4])
                    self.assertEqual((steps[0]["started_by"], steps[0]["checked"], steps[1]["completed_by"]),
                                     (actor, 0, actor))

                    await save(colleague, edit, action="rename", position=1, label="Verify current sample")
                    before = detail()
                    for action, position in (("reopen", 2), ("remove", 4)):
                        denied = await colleague.call_tool(edit, {"ticket": ticket, "action": action, "position": position})
                        self.assertTrue(denied.is_error, denied.content)
                        self.assertEqual(detail(), before)
                    await save(owner, edit, action="reopen", position=2)
                    self.assertEqual(detail()["checklist"][1]["checked"], 0)
                    await save(owner, edit, action="remove", position=4)
                    await save(owner, "taskboard_update", note="Record the review.",
                               steps=["Publish result"], started=[5], checked=[1, 2, 3])
                    await save(owner, "taskboard_done", note="Published the result.", checked=[5])

                    saved = await readback(owner)
                    self.assertEqual(saved, detail())
                    self.assertEqual(saved, json.loads(cli_success(python, ROOT, environment, "show", ticket, "--json")))
                    self.assertEqual(saved["task"]["state"], "done")
                    self.assertEqual([(step["position"], step["label"], step["completed_by"]) for step in saved["checklist"]], [
                        (1, "Verify current sample", actor), (2, "Record baseline", actor),
                        (3, "Keep the result", actor), (5, "Publish result", actor),
                    ])
                    self.assertEqual(saved["checklist"][-1]["started_by"], actor)
                    events = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket, "limit": 30})["items"]
                    rename, = [row for row in events if row["context"].get("audit", {}).get("action") == "checklist-rename"]
                    self.assertEqual(rename["actor"], editor)
                    self.assertEqual(rename["context"]["audit"]["previous_label"], "Verify sample")

    async def test_project_move_matches_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-project-move-") as temporary:
            folder = Path(temporary)
            public_cert, key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, key, direct_reads=True) as mounted:
                origin, cookie, database, environment = mounted
                avery = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                blake_id = io_action(origin, "context", cookie=blake)["actor"]["id"]
                blake_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, environment, folder, public_cert, sam)
                local_args = ("--local-dri", local_env["TASKBOARD_LOCAL_DRI"])
                for project, manager in (("LAB", avery), ("OTHER", blake_id)):
                    subprocess.run(
                        [python, ROOT / "tasks", "--db", database,
                         "register-project", project, project, "--dri", manager],
                        check=True, capture_output=True, text=True, timeout=15,
                    )
                ticket = "COURSE-1"
                path = MOUNT + "/api/v1/tasks/"
                denial = "Only a manager of both projects can move the ticket."
                tool = "taskboard_move_ticket"

                def detail(key):
                    return io_action(origin, "task", cookie=cookie, query={"id": key})

                def history():
                    return io_action(origin, "task-activity", cookie=cookie, query={"id": ticket})["items"]

                async def rejected(client, env, args, project):
                    result = await client.call_tool(tool, {"ticket": ticket, "project": project})
                    self.assertTrue(result.is_error, result.content)
                    self.assertIn(denial, result.content[0].text)
                    result = cli(python, ROOT, env, *args, "move-task", ticket, project)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(denial, result.stderr)

                before = detail(ticket)
                events = history()
                async with connect(blake_env) as colleague, connect(local_env) as local:
                    with self.assertRaises(HTTPError) as signed:
                        io_action(origin, "move-task", cookie=blake, data={"id": ticket, "project": "OTHER"})
                    with signed.exception as response:
                        self.assertEqual((response.code, json.load(response)["error"]), (403, denial))
                    with self.assertRaises(HTTPError) as signed:
                        read_json(origin, MOUNT + "/api/v1/raft/move-task", headers=local_headers,
                                  data={"id": ticket, "project": "LAB"})
                    with signed.exception as response:
                        self.assertEqual((response.code, json.load(response)["error"]), (403, denial))
                    await rejected(colleague, blake_env, (), "OTHER")
                    await rejected(local, local_env, local_args, "LAB")
                    self.assertEqual(detail(ticket), before)
                    self.assertEqual(history(), events)

                with self.assertRaises(HTTPError) as denied:
                    io_action(origin, "move-task", cookie=cookie, data={"id": ticket, "project": "OTHER"})
                with denied.exception as response:
                    self.assertEqual((response.code, json.load(response)["error"]), (403, denial))
                first = {"previous": ticket, "key": "LAB-1", "receipt": "LAB-1 · Moved from COURSE-1"}
                moved = json.loads(cli_success(python, ROOT, environment, "move-task", ticket, "LAB"))
                self.assertEqual({key: moved[key] for key in first}, first)

                async with connect(environment) as manager:
                    retry = await manager.call_tool(tool, {"ticket": ticket, "project": "LAB"})
                    self.assertFalse(retry.is_error, retry.content)
                    self.assertEqual({key: retry.structured_content[key] for key in first}, {
                        **first, "receipt": "LAB-1 · Already in this project",
                    })
                    self.assertEqual(retry.structured_content, io_action(
                        origin, "move-task", cookie=cookie, data={"id": ticket, "project": "LAB"},
                    ))
                    self.assertEqual(detail(ticket), detail(first["key"]))
                    self.assertEqual(detail(ticket)["task"]["id"], before["task"]["id"])

                    result = await manager.call_tool(tool, {"ticket": first["key"], "project": "COURSE"})
                    self.assertFalse(result.is_error, result.content)
                    returned = "COURSE-2"
                    self.assertEqual({key: result.structured_content[key] for key in first}, {
                        "previous": "LAB-1", "key": returned, "receipt": "COURSE-2 · Moved from LAB-1",
                    })
                    retry = read_json(origin, path + "LAB-1/project", cookie=cookie, data={"project": "COURSE"})
                    signed = json.loads(cli_success(python, ROOT, environment, "move-task", "LAB-1", "COURSE"))
                    self.assertEqual(retry, {key: signed[key] for key in first})
                    self.assertEqual(retry, {
                        "previous": "LAB-1", "key": returned, "receipt": "COURSE-2 · Already in this project",
                    })
                    self.assertEqual(detail(ticket), detail(returned))
                    self.assertEqual(detail("LAB-1"), detail(returned))
                    self.assertEqual(detail(ticket)["task"]["id"], before["task"]["id"])
                    moves = [(audit["previous"], audit["current"]) for row in history()
                             if (audit := row["context"].get("audit", {})).get("action") == "move-project"]
                    self.assertEqual(moves, [("LAB-1", returned), (ticket, "LAB-1")])

    async def test_ticket_priority_mutation_matches_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-priority-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                colleague_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                ticket = io_action(origin, "create-task", cookie=cookie, data={
                    "title": "Check the same ticket priority", "step": "Verify the sample.",
                })["receipt"].split()[0]
                path = MOUNT + "/api/v1/tasks/" + ticket
                tool = "taskboard_set_priority"
                params = {"id": ticket}

                def detail():
                    return io_action(origin, "task", cookie=cookie, query=params)

                initial = detail()["task"]
                async with connect(environment) as owner, connect(colleague_env) as colleague:
                    async def read_back(expected):
                        saved = detail()
                        self.assertEqual(saved["task"], {**initial, "priority": expected})
                        self.assertEqual(read_json(origin, path, cookie=cookie)["task"], saved["task"])
                        shown = cli_success(python, ROOT, environment, "show", ticket, "--json")
                        self.assertEqual(json.loads(shown), saved)
                        result = await owner.call_tool("taskboard_ticket", {"ticket": ticket})
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, saved)

                    priority = {**params, "priority": "high"}
                    with self.assertRaises(HTTPError) as denied:
                        io_action(origin, "set-priority", cookie=blake, data=priority)
                    with denied.exception as response:
                        self.assertEqual(response.code, 409)
                        self.assertIn("is owned by", json.load(response)["error"])
                    denied_cli = cli(python, ROOT, colleague_env, "priority", ticket, "high")
                    self.assertNotEqual(denied_cli.returncode, 0)
                    self.assertIn("is owned by", denied_cli.stderr)
                    rejected = await colleague.call_tool(tool, {"ticket": ticket, "priority": "high"})
                    self.assertTrue(rejected.is_error, rejected.content)
                    self.assertIn("is owned by", rejected.content[0].text)
                    await read_back("normal")

                    io_action(origin, "set-priority", cookie=cookie, data={**params, "priority": "low"})
                    await read_back("low")
                    cli_success(python, ROOT, environment, "priority", ticket, "normal")
                    await read_back("normal")
                    for _ in range(2):
                        result = await owner.call_tool(tool, {"ticket": ticket, "priority": "high"})
                        self.assertFalse(result.is_error, result.content)
                        self.assertIn("Priority High", result.structured_content["receipt"])
                    await read_back("high")

                    history = io_action(origin, "task-activity", cookie=cookie, query=params)
                    reported = await owner.call_tool("taskboard_activity", {"ticket": ticket})
                    self.assertFalse(reported.is_error, reported.content)
                    self.assertEqual(reported.structured_content, history)
                    events = [(row["actor"], audit["previous"], audit["current"])
                              for row in history["items"] if (audit := row["context"].get("audit", {})).get("action")
                              == "priority-change"]
                    self.assertEqual(events, [(actor, "normal", "high"), (actor, "low", "normal"),
                                              (actor, "normal", "low")])

    async def test_ticket_field_mutation_matches_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-ticket-field-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), project_admin=True) as mounted:
                origin, cookie, _, environment = mounted
                actor = io_action(origin, "context", cookie=cookie)["actor"]["id"]
                sam = human_session(origin, "Sam")
                io_action(origin, "create-project", cookie=sam, data={
                    "prefix": "LAB", "title": "Restricted field fixture", "dri": actor, "visibility": "ring1",
                })
                ticket = io_action(origin, "create-task", cookie=cookie, data={
                    "project": "LAB", "title": "Check the ticket bill", "step": "Verify the evidence.",
                })["receipt"].split()[0]
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                colleague_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                field = "agent_cost"
                path = MOUNT + f"/api/v1/tasks/{ticket}/ticket-fields"
                read_json(origin, MOUNT + "/api/v1/projects/LAB/ticket-fields", cookie=cookie,
                          headers={"Origin": origin}, method="PUT", data={"fields": [
                              {"key": field, "label": "Agent cost", "kind": "money", "prompt": "Link the bill."},
                          ]})
                tool = "taskboard_set_ticket_field"
                unknown = {"method": "unknown", "basis": "No ticket-linked bill yet."}
                zero = {"method": "measured", "basis": "The provider confirmed zero cost.", "value": "0",
                        "currency": "USD", "coverage": "complete", "url": "https://example.test/bill",
                        "label": "Provider bill"}

                def signed(values, session=cookie):
                    return io_action(origin, "set-ticket-field", cookie=session,
                                     data={"id": ticket, "field": field, **values})

                def arguments(values):
                    return ("set-ticket-field", ticket, field,
                            *(part for key, value in values.items() for part in (f"--{key}", value)))

                async def mcp(client, values):
                    return await client.call_tool(tool, {"ticket": ticket, "field": field, **values})

                async def rejected(client, env, session, values, code):
                    with self.assertRaises(HTTPError) as error:
                        signed(values, session)
                    with error.exception as response:
                        self.assertEqual(response.code, code)
                        reason = json.load(response)["error"]
                    cli_result = cli(python, ROOT, env, *arguments(values))
                    self.assertNotEqual(cli_result.returncode, 0)
                    self.assertIn(reason, cli_result.stderr)
                    mcp_result = await mcp(client, values)
                    self.assertTrue(mcp_result.is_error, mcp_result.content)
                    self.assertIn(reason, mcp_result.content[0].text)

                async with connect(environment) as owner, connect(colleague_env) as colleague:
                    await rejected(colleague, colleague_env, blake, zero, 404)
                    await rejected(owner, environment, cookie, {**zero, "currency": "usd"}, 400)
                    await rejected(owner, environment, cookie, {key: zero[key] for key in (
                        "method", "basis", "value", "currency", "coverage",
                    )}, 400)
                    original = json.loads(cli_success(python, ROOT, environment, *arguments(unknown)))
                    self.assertEqual((original["field"]["method"], original["field"]["value"]), ("unknown", None))
                    acknowledged = await mcp(owner, unknown)
                    self.assertFalse(acknowledged.is_error, acknowledged.content)
                    self.assertEqual(acknowledged.structured_content, original)
                    self.assertEqual(signed(unknown), original)

                    written = await mcp(owner, zero)
                    self.assertFalse(written.is_error, written.content)
                    measured = written.structured_content
                    self.assertEqual((measured["field"]["method"], measured["field"]["value"]), ("measured", "0"))
                    self.assertNotEqual(measured["event_id"], original["event_id"])
                    self.assertEqual(json.loads(cli_success(python, ROOT, environment, *arguments(zero))), measured)
                    self.assertEqual(signed(zero), measured)

                receipt = read_json(origin, path, cookie=cookie, query={"event": measured["event_id"]})
                self.assertEqual(receipt["links"], [{"label": zero["label"], "url": zero["url"], "unavailable": False}])
                old = read_json(origin, path, cookie=cookie, query={"event": original["event_id"]})
                self.assertEqual((old["value"], old["method"], old["links"]), (None, "unknown", []))
                history = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket})["items"]
                events = [row["id"] for row in history
                          if row["context"].get("audit", {}).get("action") == "set-ticket-field"]
                self.assertEqual(events, [measured["event_id"], original["event_id"]])

    async def test_ticket_ownership_matches_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-ownership-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                avery = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                blake = io_action(origin, "context", cookie=blake_cookie)["actor"]["id"]
                colleague_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake_cookie}
                ticket = "COURSE-1"
                query = {"id": ticket}

                def detail():
                    return io_action(origin, "task", cookie=cookie, query=query)

                async with connect(environment) as manager, connect(colleague_env) as colleague:
                    async def denied(action, payload, command, options, status, message):
                        before = detail()
                        with self.assertRaises(HTTPError) as rejected:
                            io_action(origin, action, cookie=blake_cookie, data={**query, **payload})
                        with rejected.exception as response:
                            self.assertEqual(response.code, status)
                            self.assertIn(message, json.load(response)["error"])
                        result = cli(python, ROOT, colleague_env, *command)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn(message, result.stderr)
                        result = await colleague.call_tool(f"taskboard_{command[0]}", {"ticket": ticket, **options})
                        self.assertTrue(result.is_error, result.content)
                        self.assertIn(message, result.content[0].text)
                        self.assertEqual(detail(), before)

                    async def read_back(owner, note, label, actor):
                        saved = detail()
                        task = saved["task"]
                        self.assertEqual((task["dri"], task["state"], task["note"]), (owner, "ready", note))
                        shown = cli_success(python, ROOT, environment, "show", ticket, "--json")
                        self.assertEqual(json.loads(shown), saved)
                        result = await manager.call_tool("taskboard_ticket", {"ticket": ticket})
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, saved)
                        history = io_action(origin, "task-activity", cookie=cookie, query=query)
                        result = await manager.call_tool("taskboard_activity", {"ticket": ticket})
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, history)
                        latest = history["items"][0]
                        self.assertEqual((latest["label"], latest["actor"], latest["note"]), (label, actor, note))

                    reason = "Return the fixture to the project queue."
                    result = await manager.call_tool("taskboard_unassign", {"ticket": ticket, "reason": reason})
                    self.assertFalse(result.is_error, result.content)
                    await read_back("", reason, "Owner cleared", avery)

                    note = "Take ownership of the fixture."
                    await denied("handoff", {"owner": blake, "note": note},
                                 ("transfer", ticket, note, "--dri", blake), {"owner": blake, "note": note},
                                 409, "is unassigned")

                    reason = "Blake can verify the fixture."
                    result = await manager.call_tool("taskboard_reassign", {
                        "ticket": ticket, "owner": "@Blake", "reason": reason,
                    })
                    self.assertFalse(result.is_error, result.content)
                    self.assertNotIn("assignment_advisory", result.structured_content)
                    await read_back(blake, reason, "Owner changed", avery)

                    await denied("change-ownership", {"action": "unassign", "reason": reason},
                                 ("unassign", ticket, reason), {"reason": reason},
                                 403, "Only this project's manager can change task ownership.")

                    note = "Review the fixture decision."
                    result = await colleague.call_tool("taskboard_transfer", {
                        "ticket": ticket, "owner": "@Avery", "note": note,
                    })
                    self.assertFalse(result.is_error, result.content)
                    await read_back(avery, note, "Transferred", blake)

                    reason = "Blake will take the second review."
                    result = await colleague.call_tool("taskboard_reassign", {
                        "ticket": ticket, "owner": "@Blake", "reason": reason,
                    })
                    self.assertFalse(result.is_error, result.content)
                    advisory = result.structured_content["assignment_advisory"]
                    self.assertIsInstance(advisory, str)
                    self.assertTrue(advisory.strip())
                    await read_back(blake, reason, "Owner changed", blake)

                    reason = "Avery will finish the review."
                    shown = cli_success(python, ROOT, environment, "reassign", ticket, reason, "--dri", avery)
                    self.assertIn(f"Committed · {ticket}", shown)
                    self.assertIn("Advisory · ", shown)
                    await read_back(avery, reason, "Owner changed", avery)

                    reason = "Superseded by the original fixture."
                    related = "T-1"
                    await denied("close-task", {"reason": reason, "related": related},
                                 ("close", ticket, reason, "--related", related),
                                 {"reason": reason, "related": related}, 409,
                                 "belongs to another owner")
                    result = await manager.call_tool("taskboard_close", {
                        "ticket": ticket, "reason": reason, "related": related,
                    })
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(result.structured_content["receipt"], f"{ticket} · Closed")
                    saved = detail()
                    self.assertEqual((saved["task"]["state"], saved["task"]["note"]), ("done", reason))
                    shown = cli_success(python, ROOT, environment, "show", ticket, "--json")
                    self.assertEqual(json.loads(shown), saved)
                    history = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket})
                    self.assertEqual(history["items"][0]["context"]["closure"], {"related": related})

    async def test_due_date_only_reminder_pages_match_browser_http_cli_and_mcp(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-due-reminders-") as temporary:
            folder = Path(temporary)
            public_cert, private_key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, private_key,
                                project_admin=True, direct_reads=True) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, environment, folder, public_cert, sam)

                projects = MOUNT + "/api/v1/projects"
                read_json(origin, projects, cookie=sam, data={
                    "prefix": "LAB", "title": "Private test project", "visibility": "ring1",
                })
                ring1 = projects + "/LAB/ring1"
                read_json(origin, ring1, cookie=sam, method="PUT", data={"principal": actor, "allowed": True})
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                signed = MOUNT + "/api/v1/raft/"
                browser = MOUNT + "/api/v1/notifications/task-reminders"
                action = "my-task-reminders"
                tool = "taskboard_due_ticket_reminders"
                due, future = "2001-01-01", "2099-01-01"

                def park_date(ticket, owner, day):
                    # Preserve the historical date-only event without scheduling an exact release.
                    project, number = ticket.split("-")
                    with closing(sqlite3.connect(database)) as db, db:
                        inserted = db.execute("""
                            INSERT INTO events (task_id, action, actor, at, state, note, waiting_on, links, context)
                            SELECT id, 'park', dri, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'parked',
                                   'Read the dated fixture.', NULL, '[]', ?
                            FROM tasks WHERE project_prefix = ? AND dri = ?
                                AND CASE WHEN project_prefix = 'T' THEN id ELSE project_number END = ?
                        """, (json.dumps({"review_after": day}), project, owner, int(number)))
                        self.assertEqual(inserted.rowcount, 1)

                park_date("T-1", actor, due)
                park_date("T-2", actor, due)
                park_date("COURSE-1", actor, future)
                private = io_action(origin, "create-task", cookie=cookie, data={
                    "title": "Review the private sample", "step": "Read the sample.", "project": "LAB",
                })["receipt"].split()[0]
                park_date(private, actor, due)
                local_actor = read_json(origin, signed + "context", headers=local_headers)["actor"]["id"]
                local = read_json(origin, signed + "create-task", headers=local_headers, data={
                    "title": "Review the Local DRI sample", "step": "Read the sample.",
                })["receipt"].split()[0]
                self.assertTrue(local.startswith("COURSE-"))
                park_date(local, local_actor, due)
                local_other = read_json(origin, signed + "create-task", headers=local_headers, data={
                    "title": "Review the other project sample", "step": "Read the sample.", "project": "T",
                })["receipt"].split()[0]
                park_date(local_other, local_actor, due)

                async def compare(client, keys, *, params=None, env=environment, headers=None):
                    params = params or {}
                    auth = {"headers": headers} if headers is not None else {"cookie": cookie}
                    signed_page = read_json(origin, signed + action, query=params, **auth)
                    args = ("--local-dri", env["TASKBOARD_LOCAL_DRI"]) if headers is not None else ()
                    flags = [argument for key, value in params.items() for argument in (f"--{key}", str(value))]
                    cli_page = cli_success(python, ROOT, env, *args, "reminder-list", *flags)
                    result = await client.call_tool(tool, params)
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(result.structured_content, signed_page)
                    self.assertEqual(json.loads(cli_page), signed_page)
                    if headers is None:
                        self.assertEqual({key: value for key, value in signed_page.items() if key != "next_step"},
                                         read_json(origin, browser, cookie=cookie, query=params))
                    self.assertEqual([row["key"] for row in signed_page["items"]], keys)
                    self.assertTrue(all(row["context"]["review_after"] == due for row in signed_page["items"]))
                    return signed_page["next_cursor"]

                async with connect(environment) as owner, connect(local_env) as local_dri:
                    cursor = await compare(owner, ["T-2"], params={"limit": 1})
                    self.assertIsInstance(cursor, int)
                    self.assertIsNone(await compare(owner, ["T-1"], params={"limit": 1, "before": cursor}))
                    await compare(owner, [private, "T-2", "T-1"], params={"scope": "all"})
                    await compare(owner, [], params={"project": "COURSE"})
                    await compare(local_dri, [local], env=local_env, headers=local_headers)
                    await compare(local_dri, [local_other], params={"project": "T"}, env=local_env, headers=local_headers)
                    self.assertEqual(io_action(origin, action, cookie=blake)["items"], [])
                    read_json(origin, ring1, cookie=sam, method="PUT", data={"principal": actor, "allowed": False})
                    await compare(owner, ["T-2", "T-1"], params={"scope": "all"})
                    denied = await owner.call_tool(tool, {"project": "LAB"})
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Not found", denied.content[0].text)

    async def test_ordinary_ticket_reminder_mutation_matches_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-reminder-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                allow_long_parks(database, "T")
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                colleague_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                note, evidence = "Read the current sample.", "https://example.test/sample"
                ticket = io_action(origin, "create-task", cookie=cookie, data={
                    "title": "Check the ordinary reminder", "step": note, "label": "Sample", "url": evidence,
                })["receipt"].split()[0]
                path = MOUNT + "/api/v1/tasks/" + ticket
                tool = "taskboard_set_ticket_reminder"

                def detail():
                    return io_action(origin, "task", cookie=cookie, query={"id": ticket})

                async def read_back(expected):
                    signed = detail()
                    self.assertEqual(signed["task"]["reminder"], expected)
                    self.assertEqual(read_json(origin, path, cookie=cookie)["task"], signed["task"])
                    self.assertEqual(json.loads(cli_success(python, ROOT, environment, "show", ticket, "--json")), signed)
                    async with connect(environment) as fresh:
                        read = await fresh.call_tool("taskboard_ticket", {"ticket": ticket})
                    self.assertFalse(read.is_error, read.content)
                    self.assertEqual(read.structured_content, signed)
                    return signed

                def set_http(fields):
                    return read_json(origin, path + "/reminder", cookie=cookie, method="PUT", data=fields)

                def verify_unchanged(http_fields, cli_flag, saved):
                    self.assertIn("Reminder unchanged", set_http(http_fields)["receipt"])
                    self.assertIn("Reminder unchanged", cli_success(python, ROOT, environment, "remind", ticket, *cli_flag))
                    self.assertEqual(detail(), saved)

                day, instant = "2099-01-05", "2099-01-06T18:30:00Z"
                date_input = {"ticket": ticket, "change": "set", "date": day}
                clear = {"ticket": ticket, "change": "clear"}
                async with connect(environment) as owner, connect(colleague_env) as colleague:
                    before = detail()
                    denial = await colleague.call_tool(tool, date_input)
                    self.assertTrue(denial.is_error, denial.content)
                    self.assertIn("belongs to another owner", denial.content[0].text)
                    self.assertEqual(detail(), before)

                    for options, http_fields, cli_flag, expected in (
                        (date_input, {"date": day}, ("--on", day), {"kind": "exact", "at": day + "T08:00:00Z"}),
                        ({"ticket": ticket, "change": "set", "at": instant}, {"at": instant[:-1], "time_zone": "UTC"},
                         ("--until", instant), {"kind": "exact", "at": instant}),
                    ):
                        saved = await owner.call_tool(tool, options)
                        self.assertFalse(saved.is_error, saved.content)
                        read = await read_back(expected)
                        self.assertEqual(read["task"]["context"].get("review_after"), http_fields.get("date"))
                        verify_unchanged(http_fields, cli_flag, read)

                    before = detail()
                    for options in ({"change": "set"}, {"change": "set", "date": "  "},
                                    {"change": "set", "date": day, "at": instant}, {**clear, "date": day}):
                        invalid = await owner.call_tool(tool, {"ticket": ticket, **options})
                        self.assertTrue(invalid.is_error, invalid.content)
                    blocked = await owner.call_tool(tool, clear)
                    self.assertTrue(blocked.is_error, blocked.content)
                    self.assertIn("Choose an exact future time or dependency review", blocked.content[0].text)
                    with self.assertRaises(HTTPError) as rejected:
                        set_http({"date": None})
                    with rejected.exception as response:
                        self.assertEqual(response.code, 409)
                    denied_cli = cli(python, ROOT, environment, "remind", ticket, "--clear")
                    self.assertNotEqual(denied_cli.returncode, 0)
                    self.assertIn("Choose an exact future time or dependency review", denied_cli.stderr)
                    self.assertEqual(detail(), before)

                    read_json(origin, path + "/parking", cookie=cookie, data={
                        "note": note, "review_on": "T-1", "review_criteria": "Verify the original sample.",
                    })
                    readiness = detail()["task"]["context"]["readiness"]
                    cleared = await owner.call_tool(tool, clear)
                    self.assertFalse(cleared.is_error, cleared.content)
                    read = await read_back(None)
                    task = read["task"]
                    self.assertEqual((task["state"], task["dri"], task["note"]), ("parked", actor, note))
                    self.assertEqual(task["context"], {"readiness": readiness})
                    self.assertEqual([link["url"] for link in task["links"]], [evidence])
                    verify_unchanged({"date": None}, ("--clear",), read)

    async def test_wait_resume_match_signed_team_and_local_transitions(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-wait-") as temporary:
            folder = Path(temporary)
            public_cert, private_key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, private_key,
                                project_admin=True, direct_reads=True) as mounted:
                origin, avery, database, environment = mounted
                seed(python, ROOT, origin, avery, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                blake_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                blake_id = io_action(origin, "context", cookie=blake)["actor"]["id"]
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, environment, folder, public_cert, sam)
                read_json(origin, MOUNT + "/api/v1/projects", cookie=sam, data={
                    "prefix": "LAB", "title": "Restricted fixture", "visibility": "ring1",
                })
                read_json(origin, MOUNT + "/api/v1/projects/LAB/ring1", cookie=sam, method="PUT",
                          data={"principal": blake_id, "allowed": True})
                hidden = io_action(origin, "create-task", cookie=blake, data={
                    "project": "LAB", "title": "Private blocker", "step": "Record private evidence.",
                })["receipt"].split()[0]

                async def saved(client, transition, **fields):
                    result = await client.call_tool(f"taskboard_{transition}", fields)
                    self.assertFalse(result.is_error, result.content)
                    return result.structured_content

                async def reject(client, transition, message, **fields):
                    result = await client.call_tool(f"taskboard_{transition}", fields)
                    self.assertTrue(result.is_error, result.content)
                    self.assertIn(message, result.content[0].text)

                def team_detail(ticket):
                    return io_action(origin, "task", cookie=avery, query={"id": ticket})["task"]

                async with connect(environment) as owner, connect(blake_env) as colleague, connect(local_env) as local:
                    await reject(owner, "dependency_edges", "Not found", project="LAB")
                    await reject(owner, "project_resources", "Not found", project="LAB")
                    await reject(owner, "resource_history", "Not found", project="LAB", key="bench")
                    await saved(owner, "start", ticket="T-1", note="Check the fixture.")
                    await saved(owner, "start", ticket="T-2", note="Verify evidence.", steps=["Check the report."])
                    proposed = {"ticket": "T-1", "note": "Wait for the report."}
                    await reject(owner, "wait", "Not found", **proposed, blocked_by=hidden)
                    before = team_detail("T-1")
                    await reject(owner, "wait", "blocking checklist step changed", **proposed,
                                 blocked_by="T-2", blocked_by_step=1, blocked_by_step_label="Wrong label.")
                    self.assertEqual(team_detail("T-1"), before)
                    proof = {"url": "https://example.test/report", "label": "Report evidence"}
                    await saved(owner, "wait", **proposed, blocked_by="T-2", blocked_by_step=1,
                                blocked_by_step_label="Check the report.", details="Resume after the report is signed.", **proof)
                    waiting = team_detail("T-1")
                    self.assertEqual((waiting["state"], waiting["waiting_on"], waiting["note"]),
                                     ("waiting", "T-2", proposed["note"]))
                    self.assertEqual(waiting["context"]["blocked_by_step"], {"position": 1, "label": "Check the report."})
                    self.assertEqual([(link["label"], link["url"]) for link in waiting["links"]], [(proof["label"], proof["url"])])
                    team_edges = io_action(origin, "dependency-edges", cookie=avery, query={"project": "T"})
                    self.assertIn(("T-1", waiting["event_id"]),
                                  [(edge["source"]["key"], edge["wait"]["event_id"]) for edge in team_edges["items"]])
                    self.assertEqual(await saved(owner, "dependency_edges", project="T"), team_edges)
                    self.assertEqual(json.loads(cli_success(python, ROOT, environment, "dependency-edges", "t")), team_edges)
                    await reject(owner, "wait", "dependency cycle", ticket="T-2", blocked_by="T-1", note="Reverse the wait.")
                    await reject(owner, "resume", "has changed or has a linked request", ticket="T-1",
                                 review_wait=waiting["event_id"], note="Prepare from the wait review.")
                    resumed = await saved(owner, "resume", ticket="T-1", note="Check the independent report.", **proof)
                    self.assertIn("Resumed", resumed["receipt"])
                    current = team_detail("T-1")
                    self.assertEqual((current["state"], current["note"]), ("in_progress", "Check the independent report."))

                    await reject(owner, "wait", "blocking ticket or open a peer request", **proposed, on=blake_id)
                    await reject(owner, "wait", "Provide a nonblank force_reason", **proposed, on=blake_id, force=True)
                    reason = "The verified fixture agent controls the exceptional trigger."
                    await saved(owner, "wait", **proposed, on=blake_id, force=True, force_reason=reason)
                    exception = team_detail("T-1")
                    self.assertEqual(exception["context"], {"wait_kind": "agent-override", "wait_override_reason": reason})
                    preparation = {"ticket": "T-1", "note": "Prepare the independent fixture now."}
                    await reject(colleague, "resume", "Only the ticket owner", **preparation, review_wait=exception["event_id"])
                    await reject(owner, "resume", "This wait has changed", **preparation, review_wait=exception["event_id"] - 1)
                    await saved(owner, "resume", **preparation, review_wait=exception["event_id"])
                    self.assertEqual(team_detail("T-1")["note"], preparation["note"])
                    at = "2099-01-06T10:30:00-08:00"
                    await saved(owner, "wait", **proposed, on="External verification job", automation=True,
                                force=True, force_reason="The job runs outside Taskboard.", recheck_at=at)
                    waiting = team_detail("T-1")
                    self.assertEqual(waiting["reminder"], {"kind": "exact", "at": "2099-01-06T18:30:00Z"})
                    confirmation = {"ticket": "T-1", "note": "The verification job finished.", **proof}
                    await reject(owner, "confirm_blocker", "This blocker has changed",
                                 **confirmation, wait_event=exception["event_id"])
                    self.assertEqual(team_detail("T-1"), waiting)
                    receipt = await saved(owner, "confirm_blocker", **confirmation, wait_event=waiting["event_id"])
                    await reject(owner, "confirm_blocker", "This blocker has changed",
                                 **confirmation, wait_event=waiting["event_id"])
                    ready = (await saved(owner, "ticket", ticket="T-1"))["task"]
                    self.assertEqual(team_detail("T-1"), ready)
                    cli_output = cli_success(python, ROOT, environment, "show", "T-1", "--json")
                    self.assertEqual(json.loads(cli_output)["task"], ready)
                    self.assertEqual((ready["state"], ready["dri"], ready["event_id"]),
                                     ("ready", waiting["dri"], receipt["event_id"]))
                    self.assertEqual(ready["context"]["confirmed_blocker_event"], waiting["event_id"])
                    await saved(owner, "done", ticket="T-2", note="The checklist report is verified.", checked=[1])
                    completion = team_detail("T-2")["event_id"]
                    await saved(owner, "start", ticket="T-1", note="Check the completed report.")
                    await saved(owner, "wait", **proposed, blocked_by="T-2")
                    waiting = team_detail("T-1")
                    confirmation = {"ticket": "T-1", "wait_event": waiting["event_id"],
                                    "note": "The linked report is verified."}
                    await reject(owner, "confirm_blocker", "The linked completion changed",
                                 **confirmation, blocker_event=waiting["event_id"])
                    await saved(owner, "confirm_blocker", **confirmation, blocker_event=completion)
                    self.assertTrue(team_detail("T-1")["links"][0]["url"].endswith(f"/#event-{completion}-log"))

                    created = await saved(local, "create_ticket", title="Local wait fixture", step="Compare the checks.")
                    ticket = created["receipt"].split()[0]
                    self.assertTrue(ticket.startswith("COURSE-"), ticket)
                    await saved(local, "start", ticket=ticket, note="Check a local fixture.")
                    await saved(local, "wait", ticket=ticket, blocked_by="COURSE-1", note="Wait for the course fixture.")
                    waiting = read_json(origin, MOUNT + "/api/v1/raft/task", query={"id": ticket}, headers=local_headers)["task"]
                    self.assertEqual((waiting["state"], waiting["waiting_on"]), ("waiting", "COURSE-1"))
                    local_edges = read_json(origin, MOUNT + "/api/v1/raft/dependency-edges",
                                            query={"project": "COURSE"}, headers=local_headers)
                    self.assertIn((ticket, waiting["event_id"]),
                                  [(edge["source"]["key"], edge["wait"]["event_id"]) for edge in local_edges["items"]])
                    self.assertEqual(await saved(local, "dependency_edges", project="COURSE"), local_edges)
                    output = cli_success(python, ROOT, local_env, "--local-dri", local_env["TASKBOARD_LOCAL_DRI"],
                                         "dependency-edges", "COURSE")
                    self.assertEqual(json.loads(output), local_edges)
                    cli_output = cli_success(python, ROOT, local_env, "--local-dri", local_env["TASKBOARD_LOCAL_DRI"],
                                             "show", ticket, "--json")
                    self.assertEqual(json.loads(cli_output)["task"], waiting)
                    updated = await saved(local, "resume", ticket=ticket, note="Continue the local fixture.")
                    self.assertIn("Resumed", updated["receipt"])
                    task = (await saved(local, "ticket", ticket=ticket))["task"]
                    self.assertEqual((task["state"], task["note"]), ("in_progress", "Continue the local fixture."))
                    await saved(local, "wait", ticket=ticket, note="Wait for the fixture import.",
                                on="External fixture import", force=True, recheck_at=at,
                                force_reason="The fixture import runs outside Taskboard.")
                    waiting = (await saved(local, "ticket", ticket=ticket))["task"]
                    receipt = await saved(local, "confirm_blocker", ticket=ticket, wait_event=waiting["event_id"],
                                          note="The fixture import finished.", **proof)
                    activity = read_json(origin, MOUNT + "/api/v1/raft/task-activity",
                                         query={"id": ticket, "limit": 1}, headers=local_headers)["items"][0]
                    self.assertEqual((activity["id"], activity["actor"], activity["state"]),
                                     (receipt["event_id"], waiting["dri"], "ready"))

    async def test_wait_commits_only_the_exact_independently_reviewed_attempt(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-reviewed-wait-") as temporary:
            folder = Path(temporary)
            public_cert, private_key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, private_key, direct_reads=True) as mounted:
                origin, owner, database, environment = mounted
                seed(python, ROOT, origin, owner, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    reviewer = response.headers["Set-Cookie"].split(";", 1)[0]
                reviewer_id = io_action(origin, "context", cookie=reviewer)["actor"]["id"]
                reviewer_env = {**environment, "TASKBOARD_COMPAT_COOKIE": reviewer}
                ticket = "COURSE-1"
                io_action(origin, "set-wait-review-policy", cookie=owner, data={"project": "COURSE", "required": True})
                io_action(origin, "advance-task", cookie=owner, data={
                    "id": ticket, "transition": "start", "note": "Inspect the signed fixture.",
                })

                def signed(name, *, cookie=owner, data=None, query=None):
                    return io_action(origin, name, cookie=cookie, data=data, query=query)

                def detail():
                    return signed("task", query={"id": ticket})["task"]

                async def reject(client, tool, fields, message):
                    denied = await client.call_tool(tool, fields)
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn(message, denied.content[0].text)

                async def saved(client, tool, **fields):
                    result = await client.call_tool(tool, fields)
                    self.assertFalse(result.is_error, result.content)
                    return result.structured_content

                note = "Wait for the operator's verified result."
                before = detail()
                draft = {"external_actor": "Fixture operator", "note": note, "trigger": {
                    "event": "The operator publishes the result", "actor": "Fixture operator",
                    "evidence": "A signed result link", "work_now": "Prepare a separate résumé check.",
                }}
                attempt_key = str(UUID(int=71))
                evidence = {"url": "https://example.test/proposal", "label": "Proposal evidence"}
                proposal_file = folder / "wait.json"
                proposal_file.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
                proposal_args = ("propose-wait", ticket, "--reviewer", reviewer_id, "--link", evidence["label"], evidence["url"])
                exact_args = (*proposal_args, "--attempt-key", attempt_key)

                def from_stdin(content):
                    return subprocess.run(
                        [python, "-B", ROOT / "tasks", "--shared", *exact_args, "--wait-file", "-"],
                        cwd=ROOT, env=environment, input=content, text=True, capture_output=True, timeout=20,
                    )

                malformed = from_stdin("{\n")
                self.assertNotEqual(malformed.returncode, 0)
                self.assertIn("Invalid wait JSON at line 2, column 1", malformed.stderr)
                proposal = json.loads(cli_success(python, ROOT, environment, *exact_args, "--wait-file", str(proposal_file)))
                streamed = from_stdin(json.dumps(draft, ensure_ascii=False))
                self.assertEqual((streamed.returncode, json.loads(streamed.stdout)), (0, proposal), streamed.stderr)
                attempt = proposal["attempt_id"]
                fields = {"ticket": ticket, "note": note, "wait_attempt_id": attempt}
                async with connect(environment) as client, connect(reviewer_env) as reviewer_client:
                    self.assertEqual(await saved(client, "taskboard_propose_wait", ticket=ticket, attempt_key=attempt_key,
                                                 reviewer=reviewer_id, wait=draft, **evidence), proposal)
                    self.assertEqual(signed("propose-wait", data={
                        "id": ticket, "attempt_key": attempt_key, "reviewer": reviewer_id, "wait": draft, **evidence,
                    }), proposal)
                    readback = await saved(client, "taskboard_wait_verification", ticket=ticket)
                    self.assertEqual(readback["attempt"]["wait"], draft)
                    self.assertEqual(readback["attempt"]["links"], [[evidence["label"], evidence["url"]]])
                    self.assertIsNone(readback["verdict"])
                    self.assertEqual(readback, json.loads(cli_success(python, ROOT, environment,
                                                                     "wait-verification", ticket, "--attempt-id", str(attempt))))
                    await reject(client, "taskboard_wait", {
                        "ticket": ticket, "note": note, "on": "Fixture operator", "force": True,
                        "force_reason": "An external gate exists.", "recheck_at": "2099-01-01T00:00:00Z",
                    }, "exact independently reviewed wait attempt")
                    await reject(client, "taskboard_wait", fields, "independent reviewer must pass")
                    self.assertEqual(detail(), before)
                    verdict = {"ticket": ticket, "attempt_id": attempt, "verdict": "pass",
                               "note": "The exact trigger is verifiable.", "url": "https://example.test/review"}
                    await reject(client, "taskboard_record_wait_verdict", verdict, "Only the designated independent reviewer")
                    await reject(reviewer_client, "taskboard_record_wait_verdict",
                                 {key: value for key, value in verdict.items() if key != "url"}, "Link the evidence")
                    decided = await saved(reviewer_client, "taskboard_record_wait_verdict", **verdict)
                    self.assertEqual(decided, json.loads(cli_success(
                        python, ROOT, reviewer_env, "record-wait-verdict", ticket, str(attempt), "pass", verdict["note"],
                        "--link", "Evidence", verdict["url"],
                    )))
                    approved = await saved(client, "taskboard_wait_verification", ticket=ticket, attempt_id=attempt)
                    self.assertEqual(approved, signed("wait-verification", query={"id": ticket, "attempt_id": attempt}))
                    self.assertEqual(approved["verdict"]["event_id"], decided["verdict_event_id"])
                    await reject(client, "taskboard_wait", {**fields, "note": "A different result."}, "differs from the reviewed proposal")
                    for extra in ({"blocked_by": "T-2"}, {"force": False}):
                        await reject(client, "taskboard_wait", {**fields, **extra}, "just its exact attempt and original note")
                    self.assertEqual(detail(), before)
                    committed = await client.call_tool("taskboard_wait", fields)
                    self.assertFalse(committed.is_error, committed.content)
                    receipt = committed.structured_content
                    replayed = await client.call_tool("taskboard_wait", fields)
                    self.assertFalse(replayed.is_error, replayed.content)
                    self.assertEqual(replayed.structured_content, receipt)
                    self.assertEqual(receipt, signed("advance-task", data={
                        "id": ticket, "transition": "wait", "note": note, "wait_attempt_id": attempt,
                    }))
                    waiting = detail()
                    self.assertEqual((waiting["state"], waiting["event_id"], waiting["context"]["external_wait"]),
                                     ("waiting", receipt["wait_event_id"], {"actor": "Fixture operator"}))
                    await reject(client, "taskboard_resume", {"ticket": ticket, "note": "Assume the external trigger."},
                                 "exact event and signed evidence")
                    self.assertEqual(detail(), waiting)
                    confirmed = {"ticket": ticket, "wait_event_id": waiting["event_id"], "note": "The verified result arrived.",
                                 "url": "https://example.test/result", "label": "External evidence"}
                    await reject(reviewer_client, "taskboard_confirm_external_wait", confirmed, "Only the current owner")
                    await reject(client, "taskboard_confirm_external_wait",
                                 {**confirmed, "wait_event_id": confirmed["wait_event_id"] - 1}, "current exact external wait")
                    receipt = await saved(client, "taskboard_confirm_external_wait", **confirmed)
                    self.assertEqual(receipt, json.loads(cli_success(
                        python, ROOT, environment, "confirm-external-wait", ticket, str(confirmed["wait_event_id"]),
                        confirmed["note"], confirmed["url"], "--label", confirmed["label"],
                    )))
                    current = detail()
                    self.assertEqual((current["state"], current["note"], current["event_id"]),
                                     ("in_progress", confirmed["note"], receipt["event_id"]))
                    self.assertEqual([(link["label"], link["url"]) for link in current["links"]],
                                     [(confirmed["label"], confirmed["url"])])

                    long_draft = {**draft, "note": "A" * 4020}
                    long_args = (*proposal_args, "--attempt-key", str(UUID(int=72)))
                    proposal_file.write_text(json.dumps(long_draft), encoding="utf-8")
                    unconfirmed = cli(python, ROOT, environment, *long_args, "--wait-file", str(proposal_file))
                    self.assertNotEqual(unconfirmed.returncode, 0)
                    self.assertIn("4,000", unconfirmed.stderr)
                    long_proposal = json.loads(cli_success(python, ROOT, environment, *long_args,
                                                           "--wait-file", str(proposal_file), "--force-text", "--force-text-reason", "Keep the full fixture text."))
                    self.assertEqual((await saved(client, "taskboard_wait_verification", ticket=ticket,
                                                  attempt_id=long_proposal["attempt_id"]))["attempt"]["wait"], long_draft)

                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, environment, folder, public_cert, sam)
                async with connect(local_env) as local:
                    local_ticket = (await saved(local, "taskboard_create_ticket", title="Local wait proposal fixture",
                                                 step="Check the fixture."))["receipt"].split()[0]
                    await saved(local, "taskboard_start", ticket=local_ticket, note="Read the evidence.")
                    local_proposal = await saved(local, "taskboard_propose_wait", ticket=local_ticket,
                                                 attempt_key=str(UUID(int=73)), reviewer=reviewer_id, wait=draft)
                    local_read = await saved(local, "taskboard_wait_verification", ticket=local_ticket)
                    self.assertEqual(local_read, read_json(origin, MOUNT + "/api/v1/raft/wait-verification",
                                                          query={"id": local_ticket}, headers=local_headers))
                    self.assertEqual((local_read["attempt_id"], local_read["attempt"]["wait"]),
                                     (local_proposal["attempt_id"], draft))

    async def test_authored_park_and_unpark_use_signed_return_triggers(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-park-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                allow_long_parks(database, "T")
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                colleague_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}

                def create(owner, title):
                    return io_action(origin, "create-task", cookie=owner, data={
                        "title": title, "step": "Read the sample.",
                    })["receipt"].split()[0]

                def detail(ticket, owner=cookie):
                    return io_action(origin, "task", cookie=owner, query={"id": ticket})["task"]

                def tick(at):
                    result = subprocess.run([python, "-B", ROOT / "tasks", "--db", database,
                                             "recurring-tick", "--as-of", at], cwd=ROOT,
                                            check=True, capture_output=True, text=True, timeout=15)
                    return json.loads(result.stdout).get("released_deferrals", [])

                async def saved(client, operation, fields):
                    result = await client.call_tool(operation, fields)
                    self.assertFalse(result.is_error, result.content)
                    return result.structured_content

                ticket, dependency = create(cookie, "Review the sample"), create(blake, "Publish the sample")
                follow_through = create(cookie, "Check the other sample")
                review_note = "Revisit the sample when publication changes."
                criteria = "Check a published result or an explicit deferral."
                url = "https://example.test/sample"
                later, instant = "2099-01-06T10:30:00-08:00", "2099-01-06T18:30:00Z"
                park = {"ticket": ticket, "note": review_note, "date": "2099-01-07", "review_on": dependency,
                        "review_criteria": criteria, "url": url, "label": "Sample"}
                async with connect(environment) as owner, connect(colleague_env) as colleague:
                    before = detail(ticket)
                    denied = await colleague.call_tool("taskboard_park", park)
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("belongs to another owner", denied.content[0].text)
                    for invalid in ({**park, "at": later}, {key: value for key, value in park.items() if key != "review_criteria"}):
                        result = await owner.call_tool("taskboard_park", invalid)
                        self.assertTrue(result.is_error, result.content)
                    self.assertEqual(detail(ticket), before)

                    parked = await saved(owner, "taskboard_park", park)
                    self.assertIn("Parked", parked["receipt"])
                    current = detail(ticket)
                    self.assertEqual((current["state"], current["note"]), ("parked", review_note))
                    self.assertEqual(current["reminder"], {"kind": "exact", "at": "2099-01-07T08:00:00Z"})
                    self.assertEqual([link["url"] for link in current["links"]], [url])
                    registration = current["context"]["readiness"]
                    self.assertEqual((registration["source_key"], registration["criteria"]), (dependency, criteria))
                    await saved(owner, "taskboard_park", {**park, "ticket": follow_through})

                    prior_dependency = detail(dependency, blake)["event_id"]
                    deferred_note = "Defer publication to the next sample cycle."
                    await saved(colleague, "taskboard_park", {
                        "ticket": dependency, "note": deferred_note, "at": later, "feature_deferred": True,
                    })
                    deferred = detail(dependency, blake)
                    self.assertEqual(deferred["context"], {"defer_at": later, "defer_until": instant, "feature_deferred": True})
                    readiness_tool = "taskboard_readiness"
                    first = await saved(owner, readiness_tool, {"project": "T", "limit": 1})
                    self.assertEqual(first, io_action(origin, "my-readiness", cookie=cookie,
                                                      query={"project": "T", "limit": 1}))
                    self.assertEqual([item["key"] for item in first["items"]], [follow_through])
                    self.assertIsNotNone(first["next_cursor"])
                    second = await saved(owner, readiness_tool, {"scope": "all", "limit": 1,
                                                                  "before": first["next_cursor"]})
                    self.assertEqual(second, io_action(origin, "my-readiness", cookie=cookie, query={
                        "scope": "all", "limit": 1, "before": first["next_cursor"],
                    }))
                    self.assertIsNone(second["next_cursor"])
                    self.assertEqual((await saved(colleague, readiness_tool, {}))["items"], [])
                    pending, = second["items"]
                    self.assertEqual((pending["key"], pending["event_id"], pending["event_kind"]),
                                     (ticket, deferred["event_id"], "deferred"))
                    cli_readiness = cli_success(python, ROOT, environment, "readiness", "--project", "T")
                    for expected in (f"#task-{pending['id']}", f"#task-{first['items'][0]['id']}",
                                     f"#event-{pending['event_id']}-log"):
                        self.assertIn(expected, cli_readiness)
                    acknowledge = {"ticket": ticket, "note": "Reviewed the feature deferral.",
                                   "reviewed_event": pending["event_id"]}
                    stale = await owner.call_tool("taskboard_park", {**acknowledge, "reviewed_event": prior_dependency})
                    self.assertTrue(stale.is_error, stale.content)
                    self.assertIn("current pending dependency event", stale.content[0].text)
                    self.assertEqual(detail(ticket), current)
                    await saved(owner, "taskboard_park", acknowledge)
                    acknowledged = detail(ticket)
                    self.assertEqual(acknowledged["context"]["readiness"]["reviewed_event"], pending["event_id"])
                    self.assertEqual(acknowledged["reminder"], current["reminder"])
                    self.assertEqual(acknowledged["links"], current["links"])
                    replay = await saved(owner, "taskboard_park", acknowledge)
                    self.assertIn("Dependency event already reviewed", replay["receipt"])
                    self.assertEqual(detail(ticket), acknowledged)
                    remaining = await saved(owner, readiness_tool, {})
                    self.assertEqual([item["key"] for item in remaining["items"]], [follow_through])

                    next_step = "Check the sample now."
                    next_url, next_label = "https://example.test/new-sample", "New sample"
                    await saved(owner, "taskboard_unpark", {
                        "ticket": ticket, "note": next_step, "url": next_url, "label": next_label,
                    })
                    ready = detail(ticket)
                    self.assertEqual((ready["state"], ready["note"], ready["reminder"]), ("ready", next_step, None))
                    event, = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket, "limit": 1})["items"]
                    self.assertEqual((event["id"], event["action"], event["note"]), (ready["event_id"], "unpark", next_step))
                    self.assertEqual([(link["label"], link["url"]) for link in event["links"]], [(next_label, next_url)])
                    self.assertEqual(tick("2099-01-06T18:29:59Z"), [])
                    self.assertEqual(detail(dependency, blake), deferred)
                    self.assertEqual(tick(instant), [dependency])
                    due = detail(dependency, blake)
                    self.assertEqual((due["state"], due["note"], due["context"]),
                                     ("ready", deferred_note, {"deferred_event_id": deferred["event_id"]}))
                    self.assertEqual(tick(instant), [])

    async def test_maintenance_update_matches_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-maintenance-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                colleague_id = io_action(origin, "context", cookie=blake)["actor"]["id"]
                colleague_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                params = {"project": "COURSE"}
                path = MOUNT + "/api/v1/schedules"
                tool = "taskboard_update_maintenance_schedule"
                roster = sorted([actor, colleague_id])
                first, second, third = (f"2099-01-0{day}T18:30:00Z" for day in (5, 6, 7))

                async with connect(environment) as manager, connect(colleague_env) as colleague:
                    async def read_back(expected):
                        signed = io_action(origin, "maintenance-show", cookie=cookie, query=params)
                        self.assertEqual(signed["schedule"], expected)
                        browser = read_json(origin, path, cookie=cookie, query=params)["maintenance"]
                        self.assertTrue(browser["editable"])
                        self.assertEqual({key: browser["schedule"][key] for key in expected}, expected)
                        shown = cli_success(python, ROOT, environment, "maintenance-show", params["project"])
                        self.assertEqual(json.loads(shown)["schedule"], expected)
                        result = await manager.call_tool("taskboard_maintenance_schedule", params)
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content, signed)

                    written = read_json(origin, path + "/maintenance", cookie=cookie, data={
                        **params, "owner": actor, "cadence_hours": 24, "next_at": first,
                        "state": "active", "members": roster,
                    })
                    initial = json.loads(written["receipt"])["schedule"]
                    expected = {"id": initial["id"], "owner": actor, "cadence_hours": 24, "next_at": first,
                                "state": "active", "members": roster}
                    await read_back(expected)

                    cli_success(python, ROOT, environment, "maintenance-update", params["project"],
                                "--cadence-hours", "12", "--next-at", second, "--state", "paused")
                    expected.update(cadence_hours=12, next_at=second, state="paused")
                    await read_back(expected)

                    result = await manager.call_tool(tool, {
                        **params, "owner": colleague_id, "cadence_hours": 6, "next_at": third, "state": "active",
                    })
                    self.assertFalse(result.is_error, result.content)
                    expected.update(owner=colleague_id, cadence_hours=6, next_at=third, state="active")
                    self.assertEqual(json.loads(result.structured_content["receipt"])["schedule"], expected)
                    await read_back(expected)

                    clear = {**params, "members": []}
                    with self.assertRaises(HTTPError) as denied:
                        io_action(origin, "maintenance-update", cookie=blake, data={**params, "members": "[]"})
                    with denied.exception as response:
                        self.assertEqual(response.code, 403)
                    denied_cli = cli(python, ROOT, colleague_env, "maintenance-update", params["project"], "--clear-members")
                    self.assertNotEqual(denied_cli.returncode, 0)
                    self.assertIn("manager can manage its maintenance schedule", denied_cli.stderr)
                    rejected = await colleague.call_tool(tool, clear)
                    self.assertTrue(rejected.is_error, rejected.content)
                    self.assertIn("manager can manage its maintenance schedule", rejected.content[0].text)
                    await read_back(expected)

                    cleared = await manager.call_tool(tool, clear)
                    self.assertFalse(cleared.is_error, cleared.content)
                    expected["members"] = []
                    self.assertEqual(json.loads(cleared.structured_content["receipt"])["schedule"], expected)
                    await read_back(expected)

    async def test_recurrence_writes_match_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-recurrence-writes-") as temporary:
            folder = Path(temporary)
            public_cert, private_key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, private_key,
                                project_admin=True, direct_reads=True) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                colleague_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, environment, folder, public_cert, sam)
                projects = MOUNT + "/api/v1/projects"
                read_json(origin, projects, cookie=sam, data={
                    "prefix": "LAB", "title": "Private fixture", "visibility": "ring1",
                })
                read_json(origin, projects + "/LAB/ring1", cookie=sam, method="PUT", data={
                    "principal": actor, "allowed": True,
                })

                async def call(client, name, params):
                    response = await client.call_tool(name, params)
                    self.assertFalse(response.is_error, response.content)
                    return response.structured_content

                async def read_schedule(client, schedule, expected, *, env=environment, credentials=None):
                    path = MOUNT + "/api/v1/raft/recurring-show"
                    auth = {"cookie": cookie} if credentials is None else {"headers": credentials}
                    signed = read_json(origin, path, query={"id": schedule}, **auth)
                    actual = await call(client, "taskboard_recurring_schedule", {"schedule": schedule})
                    cli_args = ("--local-dri", env["TASKBOARD_LOCAL_DRI"]) if credentials else ()
                    cli_result = json.loads(cli_success(python, ROOT, env, *cli_args, "recurring-show", schedule))
                    for result in (signed, actual, cli_result):
                        self.assertEqual({key: result[key] for key in expected}, expected)
                    if credentials is None:
                        browser = read_json(origin, MOUNT + "/api/v1/schedules/" + schedule, cookie=cookie)["schedule"]
                        self.assertEqual({key: browser[key] for key in expected if key != "key"},
                                         {key: value for key, value in expected.items() if key != "key"})
                    return signed

                async def list_schedules(client, ids, *, env=environment, credentials=None, **scope):
                    tool = "taskboard_recurring_schedules"
                    path = MOUNT + "/api/v1/raft/my-recurring-schedules"
                    auth = {"cookie": cookie} if credentials is None else {"headers": credentials}
                    signed = read_json(origin, path, query=scope, **auth)
                    result = await call(client, tool, scope)
                    args = ("--local-dri", env["TASKBOARD_LOCAL_DRI"]) if credentials else ()
                    flags = [argument for name, value in scope.items() for argument in (f"--{name}", str(value))]
                    cli_page = json.loads(cli_success(python, ROOT, env, *args, "recurring-list", *flags))

                    def stable(page):
                        # The report observation time can advance across the three carriers.
                        return {**page, "items": [{key: value for key, value in row.items() if key != "as_of"}
                                                  for row in page["items"]]}

                    self.assertEqual(stable(result), stable(signed))
                    self.assertEqual(stable(cli_page), stable(signed))
                    self.assertEqual([row["id"] for row in result["items"]], ids)
                    return result["next_cursor"]

                first = "2099-01-05T18:30:00Z"
                timing = {"cadence_hours": 4, "next_at": first}
                create_tool, enable_tool = "taskboard_create_recurring_schedule", "taskboard_enable_ticket_recurrence"
                draft = {"key": "fixture-recurrence", "title": "Check the recurring sample",
                         "step": "Read the signed report.", **timing}
                async with connect(environment) as owner, connect(colleague_env) as colleague:
                    private = {**draft, "project": "LAB"}
                    denied = await colleague.call_tool(create_tool, private)
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Not found", denied.content[0].text)
                    created = await call(owner, create_tool, private)
                    schedule = created["receipt"].split()[0]
                    retry = io_action(origin, "recurring-add", cookie=cookie, data=private)
                    self.assertIn(f"{schedule} · Existing recurrence", retry["receipt"])
                    retry_cli = cli_success(python, ROOT, environment, "recurring-add", draft["key"], draft["title"],
                                            "--step", draft["step"], "--cadence-hours", "4",
                                            "--next-at", first, "--project", "LAB")
                    self.assertIn(f"Committed · {retry['ticket']} · Existing recurrence", retry_cli)
                    self.assertIn(f"{draft['title']} · {schedule}", retry_cli)
                    definition = await read_schedule(owner, schedule, {
                        **private, "id": schedule, "owner": actor, "first_at": first, "state": "active",
                    })
                    self.assertTrue(definition["reusable_ticket"]["key"].startswith("LAB-"))
                    hidden = await colleague.call_tool("taskboard_recurring_schedule", {"schedule": schedule})
                    self.assertTrue(hidden.is_error, hidden.content)

                    ticket = "T-1"
                    before = io_action(origin, "task", cookie=cookie, query={"id": ticket})
                    recurrence_path = MOUNT + f"/api/v1/tasks/{ticket}/recurrence"
                    enable = {"change": "enable", **timing}
                    denied = await colleague.call_tool(enable_tool, {"ticket": ticket, **timing})
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Only the ticket owner can change its recurrence", denied.content[0].text)
                    with self.assertRaises(HTTPError) as rejected:
                        read_json(origin, recurrence_path, cookie=blake, data=enable)
                    with rejected.exception as response:
                        self.assertEqual(response.code, 403)
                    self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": ticket}), before)
                    enabled = await call(owner, enable_tool, {"ticket": ticket, **timing})
                    attached = enabled["receipt"].split()[-1]
                    original = before["task"]
                    await read_schedule(owner, attached, {
                        **timing, "id": attached, "project": "T", "owner": actor, "first_at": first, "state": "active",
                        "title": original["title"], "step": original["note"],
                        "reusable_ticket": {"id": original["id"], "key": ticket},
                    })
                    parked = io_action(origin, "task", cookie=cookie, query={"id": ticket})
                    self.assertEqual((parked["task"]["state"], parked["recurrence"]["id"]), ("parked", attached))
                    repeat = cli(python, ROOT, environment, "ticket-recurrence", ticket, "enable",
                                 "--cadence-hours", "4", "--next-at", first)
                    self.assertNotEqual(repeat.returncode, 0)
                    self.assertIn("Enable recurrence on an eligible Ready or Parked ticket", repeat.stderr)
                    with self.assertRaises(HTTPError) as rejected:
                        read_json(origin, recurrence_path, cookie=cookie, data=enable)
                    with rejected.exception as response:
                        self.assertEqual(response.code, 409)
                    self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": ticket}), parked)
                    self.assertIsNone(await list_schedules(owner, [attached]))
                    cursor = await list_schedules(owner, [attached], scope="all", limit=1)
                    self.assertIsInstance(cursor, int)
                    self.assertIsNone(await list_schedules(owner, [schedule], scope="all", limit=1, before=cursor))
                    denied = await colleague.call_tool("taskboard_recurring_schedules", {"project": "LAB"})
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Not found", denied.content[0].text)
                    self.assertEqual((await call(colleague, "taskboard_recurring_schedules", {"scope": "all"}))["items"], [])

                    io_action(origin, "ticket-recurrence", cookie=cookie, data={"id": ticket, "change": "pause"})
                    paused = io_action(origin, "task", cookie=cookie, query={"id": ticket})
                    resumed = "2099-01-06T18:30:00Z"
                    options = {"ticket": ticket, "cadence_hours": 6, "next_at": resumed}
                    resume_tool = "taskboard_resume_ticket_recurrence"
                    denied = await colleague.call_tool(resume_tool, options)
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Only the ticket owner", denied.content[0].text)
                    self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": ticket}), paused)
                    await call(owner, resume_tool, options)
                    await read_schedule(owner, attached, {"first_at": first, "next_at": resumed, "cadence_hours": 6})
                    restored = io_action(origin, "task", cookie=cookie, query={"id": ticket})
                    self.assertEqual((restored["task"]["state"], restored["recurrence"]["id"]), ("parked", attached))
                    disable_tool = "taskboard_disable_ticket_recurrence"
                    denied = await colleague.call_tool(disable_tool, {"ticket": ticket})
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Only the ticket owner", denied.content[0].text)
                    await call(owner, disable_tool, {"ticket": ticket})
                    ordinary = io_action(origin, "task", cookie=cookie, query={"id": ticket})
                    self.assertNotIn("recurrence", ordinary)
                    self.assertEqual((ordinary["task"]["id"], ordinary["task"]["state"]), (original["id"], "ready"))
                    repeat = cli_success(python, ROOT, environment, "ticket-recurrence", ticket, "disable")
                    self.assertIn(f"{ticket} · Recurrence disabled", repeat)
                    self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": ticket}), ordinary)
                    await read_schedule(owner, attached, {
                        "state": "canceled", "former_ticket": {"id": original["id"], "key": ticket},
                    })

                async with connect(local_env) as local:
                    blocked = await local.call_tool(create_tool, {**draft, "project": "LAB"})
                    self.assertTrue(blocked.is_error, blocked.content)
                    self.assertIn("Not found", blocked.content[0].text)
                    local_actor = local_env["TASKBOARD_LOCAL_DRI"]
                    created = await call(local, create_tool, draft)
                    local_schedule = created["receipt"].split()[0]
                    await read_schedule(local, local_schedule, {
                        **draft, "id": local_schedule, "owner": local_actor, "project": "COURSE",
                        "first_at": first, "state": "active",
                    }, env=local_env, credentials=local_headers)
                    title, step = "Check the local sample", "Review the local evidence."
                    work = await call(local, "taskboard_create_ticket", {"title": title, "step": step})
                    local_ticket = work["receipt"].split()[0]
                    self.assertTrue(local_ticket.startswith("COURSE-"))
                    enabled = await call(local, enable_tool, {"ticket": local_ticket, **timing})
                    local_attached = enabled["receipt"].split()[-1]
                    definition = await read_schedule(local, local_attached, {
                        **timing, "id": local_attached, "project": "COURSE", "owner": local_actor,
                        "first_at": first, "state": "active", "title": title, "step": step,
                    }, env=local_env, credentials=local_headers)
                    self.assertEqual(definition["reusable_ticket"]["key"], local_ticket)
                    outside = await call(local, create_tool, {**draft, "key": "another-project", "project": "T"})
                    outside_schedule = outside["receipt"].split()[0]
                    self.assertIsNone(await list_schedules(local, [local_attached, local_schedule],
                                                           env=local_env, credentials=local_headers))
                    self.assertIsNone(await list_schedules(local, [outside_schedule, local_attached, local_schedule],
                                                           env=local_env, credentials=local_headers, scope="all"))

    async def test_recurring_review_uses_signed_schedule_owner(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-recurring-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                now = datetime.now(timezone.utc)
                first = (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                due = (now + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
                # Seed the legacy definition without its reusable ticket.
                with closing(sqlite3.connect(database)) as connection, connection:
                    row = connection.execute(
                        """INSERT INTO recurring_definitions
                           (owner, schedule_key, title, step, cadence_hours, first_at, next_at, state, project_prefix)
                           VALUES (?, 'legacy-sample', 'Check the sample', 'Read the sample.', 4, ?, ?, 'active', 'T')
                           RETURNING id""", (actor, first, first),
                    ).fetchone()
                schedule = f"R-{row[0]}"

                def show():
                    return io_action(origin, "recurring-show", cookie=cookie, query={"id": schedule})

                blake_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake_cookie}
                async with connect(environment) as owner, connect(blake_env) as non_owner:
                    state_tool = "taskboard_set_recurring_schedule_state"
                    for change, fields in (("pause", {}), ("adopt", {}), ("resume", {"next_at": due})):
                        params = {"schedule": schedule, "change": change, **fields}
                        before = show()
                        denial = await non_owner.call_tool(state_tool, params)
                        self.assertTrue(denial.is_error, denial.content)
                        self.assertIn(f"No recurring definition {schedule} for this owner.", denial.content[0].text)
                        after = show()
                        self.assertEqual((after["state"], after["next_at"], after["reusable_ticket"]),
                                         (before["state"], before["next_at"], before["reusable_ticket"]))
                        saved = await owner.call_tool(state_tool, params)
                        self.assertFalse(saved.is_error, saved.content)
                        if change == "pause":
                            self.assertTrue(show()["adoption"]["can_adopt"])
                        elif change == "adopt":
                            ticket = show()["reusable_ticket"]["key"]
                        else:
                            self.assertEqual((show()["state"], show()["next_at"]), ("active", due))

                    pause = {"ticket": ticket, "change": "pause"}
                    denied = await non_owner.call_tool(state_tool, pause)
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Only the ticket owner", denied.content[0].text)
                    for _ in range(2):
                        result = await owner.call_tool(state_tool, pause)
                        self.assertFalse(result.is_error, result.content)
                        self.assertEqual(result.structured_content["receipt"], f"{ticket} · Paused")
                    resume = {"ticket": ticket, "change": "resume", "next_at": due}
                    result = await owner.call_tool(state_tool, resume)
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(result.structured_content["receipt"], f"{ticket} · Active")
                    self.assertTrue((await owner.call_tool(state_tool, resume)).is_error)
                    self.assertEqual((show()["state"], show()["next_at"]), ("active", due))

                    # Move the disposable schedule into the current window so the
                    # real-clock Start occurs after due without a ten-minute wait.
                    slot = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                    with closing(sqlite3.connect(database)) as connection, connection:
                        connection.execute("UPDATE recurring_definitions SET next_at = ? WHERE id = ?", (slot, row[0]))
                    subprocess.run([python, "-B", ROOT / "tasks", "--db", database,
                                    "recurring-tick", "--as-of", slot], check=True, capture_output=True, timeout=15)
                    started = await owner.call_tool("taskboard_start", {"ticket": ticket, "note": "Read the sample."})
                    self.assertFalse(started.is_error, started.content)
                    self.assertTrue(show()["can_complete_review"])

                    params = {"note": "The sample passed.", "details": "Both readings matched.",
                              "url": "https://example.test/sample", "label": "Fixture evidence"}
                    completion_tool = "taskboard_complete_recurring_review"
                    denial = await non_owner.call_tool(completion_tool, {"schedule": schedule, **params})
                    self.assertTrue(denial.is_error, denial.content)
                    self.assertIn(f"No recurring definition {schedule} for this owner.", denial.content[0].text)
                    self.assertTrue(show()["can_complete_review"])
                    canonical = {"ticket": ticket, **params}
                    completed = await owner.call_tool(completion_tool, canonical)
                    self.assertFalse(completed.is_error, completed.content)
                    self.assertEqual(completed.structured_content["receipt"], f"{ticket} · Recurring review recorded")
                    self.assertTrue((await owner.call_tool(completion_tool, canonical)).is_error)
                    after = show()
                    self.assertIsNotNone(after["last_reviewed_at"])
                    self.assertFalse(after["can_complete_review"])
                    task = io_action(origin, "task", cookie=cookie, query={"id": ticket})["task"]
                    self.assertEqual((task["state"], task["note"]), ("parked", params["note"]))
                    event, = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket, "limit": 1})["items"]
                    self.assertEqual((event["actor"], event["details"]), (actor, params["details"]))
                    self.assertIn((params["label"], params["url"]),
                                  [(link["label"], link["url"]) for link in event["links"]])
                    subprocess.run([python, "-B", ROOT / "tasks", "--db", database,
                                    "register-project", "T", "Taskboard", "--dri", actor],
                                   check=True, capture_output=True, timeout=15)
                    entry = io_action(origin, "create-knowledge", cookie=cookie, data={
                        "project": "T", "title": "Sample policy", "brief": "Use the previous threshold.",
                    })["id"]
                    proposal = {"entry": entry, "source": ticket, "brief": "Use the verified threshold.",
                                "source_event": event["id"]}
                    staged = await owner.call_tool("taskboard_knowledge_stage", proposal)
                    self.assertFalse(staged.is_error, staged.content)
                    self.assertEqual(staged.structured_content["receipt"], "Knowledge change staged.")
                    wrong_owner = await non_owner.call_tool("taskboard_knowledge_stage", proposal)
                    self.assertTrue(wrong_owner.is_error, wrong_owner.content)
                    self.assertIn("Only the source ticket owner or project manager", wrong_owner.content[0].text)
                    readback = io_action(origin, "task", cookie=cookie, query={"id": entry})
                    self.assertEqual(readback["knowledge_stages"][0]["review_event_id"], event["id"])
                    stage_id = readback["knowledge_stages"][0]["staged_event_id"]
                    selection = {"entry": entry, "staged_event": stage_id}
                    inspected = await owner.call_tool("taskboard_knowledge_stage_review", selection)
                    self.assertFalse(inspected.is_error, inspected.content)
                    revision = inspected.structured_content["entry_revision"]
                    cli_review = cli_success(python, ROOT, environment, "knowledge-stage-review", entry, str(stage_id))
                    self.assertEqual(json.loads(cli_review), inspected.structured_content)
                    withdrawn = await owner.call_tool("taskboard_knowledge_stage_withdraw", {
                        **selection, "entry_revision": revision,
                    })
                    self.assertFalse(withdrawn.is_error, withdrawn.content)
                    retry = cli_success(python, ROOT, environment, "knowledge-stage-withdraw", entry, str(stage_id),
                                        "--entry-revision", str(revision))
                    self.assertIn("Knowledge proposal withdrawn.", retry)
                    self.assertFalse(io_action(origin, "task", cookie=cookie, query={"id": entry}).get("knowledge_stages"))
                    restaged = await owner.call_tool("taskboard_knowledge_stage", proposal)
                    self.assertFalse(restaged.is_error, restaged.content)
                    applied = await owner.call_tool("taskboard_knowledge_reconcile", {"project": "T"})
                    self.assertFalse(applied.is_error, applied.content)
                    self.assertEqual(applied.structured_content["applied"][0]["review_event_id"], event["id"])
                    retry = cli_success(python, ROOT, environment, "knowledge-stage", entry, ticket,
                                        "--brief", proposal["brief"], "--source-event", str(event["id"]))
                    self.assertIn("Knowledge stage unchanged.", retry)
                    canceled = await owner.call_tool(state_tool, {"ticket": ticket, "change": "cancel"})
                    self.assertFalse(canceled.is_error, canceled.content)
                    self.assertEqual(canceled.structured_content["receipt"], f"{ticket} · Canceled")
                    canceled = await owner.call_tool(state_tool, {"schedule": schedule, "change": "cancel"})
                    self.assertFalse(canceled.is_error, canceled.content)
                    self.assertEqual(canceled.structured_content["receipt"], f"{schedule} · Canceled")
                    self.assertEqual(show()["last_reviewed_at"], after["last_reviewed_at"])

    async def test_peer_delivery_warning_and_confirmation(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-peer-ask-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                blake = io_action(origin, "context", cookie=blake_cookie)["actor"]["id"]
                draft = {"ticket": "T-1", "recipient": blake, "title": "Check the fixture totals",
                         "note": "Check the fixture.\n\nReturn the exact values."}
                before = io_action(origin, "task", cookie=cookie, query={"id": "T-1"})
                async with connect(environment) as owner:
                    rejected = await owner.call_tool("taskboard_ask_agent", draft)
                    self.assertTrue(rejected.is_error)
                    self.assertIn("force_delivery", rejected.content[0].text)
                    missing = await owner.call_tool("taskboard_ask_agent", {**draft, "force_delivery": True})
                    self.assertTrue(missing.is_error)
                    self.assertEqual(missing.structured_content["feedback"][0]["reason_field"], "force_delivery_reason")
                    self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": "T-1"}), before)
                    sent = await owner.call_tool("taskboard_ask_agent", {**draft, "force_delivery": True, "force_delivery_reason": "Deliver this fixture request."})
                    self.assertFalse(sent.is_error, sent.content)
                    retry = await owner.call_tool("taskboard_ask_agent", {**draft, "force_delivery": True, "force_delivery_reason": "Deliver this fixture request."})
                    self.assertFalse(retry.is_error, retry.content)
                    reference = sent.structured_content["receipt"].split()[0]
                    self.assertEqual(retry.structured_content["receipt"], f"{reference} · Existing peer request")
                task = io_action(origin, "task", cookie=blake_cookie, query={"id": reference})["task"]
                self.assertEqual((task["state"], task["dri"]), ("ready", blake))
                self.assertEqual((task["title"], task["note"], task["peer_request"]["source_key"]),
                                 (draft["title"], draft["note"], draft["ticket"]))

    async def test_fresh_readers_see_saved_ticket_fields(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-readback-") as temporary:
            folder = Path(temporary)
            public_cert, private_key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, private_key,
                                project_admin=True, direct_reads=True) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                allow_long_parks(database, "COURSE", "LAB")
                ticket, path = "COURSE-1", MOUNT + "/api/v1/tasks/COURSE-1"
                day = "2099-01-05"
                io_action(origin, "edit-task-details", cookie=cookie, data={
                    "id": ticket, "brief": "Keep the whole fixture brief.", "reason": "Check stored text.",
                })
                io_action(origin, "edit-checklist", cookie=cookie, data={"id": ticket, "action": "add", "label": "Check receipt"})
                for tagged_ticket in ("T-1", "T-2"):
                    io_action(origin, "task-tag", cookie=cookie,
                              data={"id": tagged_ticket, "action": "add", "tag": "fixture"})
                async with connect(environment) as owner:
                    tag_write = {"ticket": ticket, "tag": "Fixture", "change": "add"}
                    added = await owner.call_tool("taskboard_set_ticket_tag", tag_write)
                    self.assertFalse(added.is_error, added.content)
                    self.assertEqual(added.structured_content["receipt"], f"{ticket} · Tag added · fixture")
                    retry = await owner.call_tool("taskboard_set_ticket_tag", tag_write)
                    self.assertFalse(retry.is_error, retry.content)
                    self.assertEqual(retry.structured_content["receipt"], f"{ticket} · Tags unchanged · fixture")
                    removed = await owner.call_tool("taskboard_set_ticket_tag", {**tag_write, "change": "remove"})
                    self.assertFalse(removed.is_error, removed.content)
                    self.assertEqual(removed.structured_content["receipt"], f"{ticket} · Tag removed · fixture")
                self.assertNotIn("tags", io_action(origin, "task", cookie=cookie, query={"id": ticket})["task"])
                self.assertIn("Tag added", cli_success(python, ROOT, environment, "tag", ticket, "add", "fixture"))
                io_action(origin, "configure-ticket-fields", cookie=cookie, data={"project": "COURSE", "fields": json.dumps([
                    {"key": "effort", "label": "Effort", "kind": "duration", "prompt": "Read the fixture evidence."},
                ])})
                io_action(origin, "set-ticket-field", cookie=cookie, data={
                    "id": ticket, "field": "effort", "method": "measured", "coverage": "complete",
                    "value": "120", "basis": "A two-minute sample.", "url": "https://example.test/sample",
                })
                io_action(origin, "advance-task", cookie=cookie, data={
                    "id": ticket, "transition": "start", "note": "Check the fixture.",
                })
                io_action(origin, "advance-task", cookie=cookie, data={
                    "id": ticket, "transition": "update", "note": "Check the fixture.",
                    "eta": "2099-01-04T18:00:00Z", "started": "[1]",
                })
                io_action(origin, "advance-task", cookie=cookie, data={
                    "id": ticket, "transition": "park", "note": "Wait for the sample.", "review_after": day,
                    "review_on": "T-1", "review_criteria": "Resume after the sample is checked.",
                })

                # These readers sign in after the initial write.
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                team_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                sam = human_session(origin, "Sam")
                local_env, signed_local = local_reader(origin, environment, folder, public_cert, sam)
                local_args = ("--local-dri", local_env["TASKBOARD_LOCAL_DRI"])
                io_action(origin, "watch-task", cookie=blake, data={"id": ticket})

                async def verify(expected, *, review_day=None):
                    for env, credentials, browser_cookie, prefix, watching in (
                        (team_env, {"cookie": blake}, blake, (), True),
                        (local_env, {"headers": signed_local}, sam, local_args, False),
                    ):
                        signed = read_json(origin, MOUNT + "/api/v1/raft/task", query={"id": ticket}, **credentials)
                        browser = read_json(origin, path, cookie=browser_cookie)
                        self.assertEqual(browser["task"], signed["task"])
                        self.assertEqual(browser["watching"], watching)
                        self.assertEqual(signed["task"]["reminder"], expected)
                        self.assertEqual(signed["task"]["eta"], "2099-01-04T18:00:00Z")
                        self.assertEqual(signed["task"]["priority"], "high")
                        self.assertEqual(signed["task"]["tags"], ["fixture"])
                        self.assertEqual(signed["brief"], "Keep the whole fixture brief.")
                        self.assertEqual(signed["checklist"][0]["label"], "Check receipt")
                        field, = signed["ticket_fields"]["fields"]
                        self.assertEqual((field["value"], field["basis"]), ("120", "A two-minute sample."))
                        self.assertEqual(json.loads(cli_success(python, ROOT, env, *prefix, "show", ticket, "--json")), signed)
                        async with connect(env) as reader:
                            detail = await reader.call_tool("taskboard_ticket", {"ticket": ticket})
                            self.assertFalse(detail.is_error, detail.content)
                            self.assertEqual(detail.structured_content, signed)
                            history = await reader.call_tool("taskboard_activity", {"ticket": ticket, "limit": 1})
                            self.assertFalse(history.is_error, history.content)
                            activity = read_json(origin, MOUNT + "/api/v1/raft/task-activity",
                                                 query={"id": ticket, "limit": 1}, **credentials)
                            self.assertEqual(history.structured_content, activity)
                            context = activity["items"][0]["context"]
                            self.assertEqual(context.get("review_after"), review_day)
                            self.assertEqual(context.get("defer_until"), expected and expected.get("at"))

                date_reminder = {"kind": "exact", "at": f"{day}T08:00:00Z"}
                await verify(date_reminder, review_day=day)
                self.assertIn(f"Deferred until {day}", cli_success(python, ROOT, team_env, "show", ticket))
                read_json(origin, path + "/reminder", cookie=cookie, method="PUT",
                          data={"at": "2099-01-06T10:30", "time_zone": "America/Los_Angeles"})
                await verify({"kind": "exact", "at": "2099-01-06T18:30:00Z"})
                self.assertIn("Deferred until 2099-01-06", cli_success(python, ROOT, local_env, *local_args, "show", ticket))
                cli_success(python, ROOT, environment, "remind", ticket, "--clear")
                await verify(None)
                shared = json.loads(cli_success(python, ROOT, local_env, *local_args, "show", "T-1", "--json"))
                self.assertEqual(shared["task"]["key"], "T-1")
                async with connect(local_env) as reader:
                    other_project = await reader.call_tool("taskboard_ticket", {"ticket": "T-1"})
                    self.assertFalse(other_project.is_error, other_project.content)
                    self.assertEqual(other_project.structured_content, shared)
                with self.assertRaises(HTTPError) as denied_browser:
                    read_json(origin, path, headers=signed_local)
                self.assertEqual(denied_browser.exception.code, 403)

                read_json(origin, MOUNT + "/api/v1/projects", cookie=sam, headers={"Origin": origin}, data={
                    "prefix": "LAB", "title": "Private fixture", "visibility": "ring1",
                })
                avery = io_action(origin, "context", cookie=cookie)["actor"]["id"]
                read_json(origin, MOUNT + "/api/v1/projects/LAB/ring1", cookie=sam, headers={"Origin": origin},
                          method="PUT", data={"principal": avery, "allowed": True})
                private = io_action(origin, "create-task", cookie=cookie, data={
                    "project": "LAB", "title": "Private ticket", "step": "Read the fixture.",
                })["receipt"].split()[0]
                io_action(origin, "advance-task", cookie=cookie, data={
                    "id": private, "transition": "park", "note": "Wait for the private sample.", "review_after": day,
                })
                self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": private})["task"]["reminder"],
                                 date_reminder)
                with self.assertRaises(HTTPError) as hidden:
                    io_action(origin, "task", cookie=blake, query={"id": private})
                self.assertEqual(hidden.exception.code, 404)
                for env in (team_env, local_env):
                    async with connect(env) as reader:
                        self.assertTrue((await reader.call_tool("taskboard_ticket", {"ticket": private})).is_error)
                        self.assertTrue((await reader.call_tool("taskboard_activity", {"ticket": private})).is_error)
                        self.assertTrue((await reader.call_tool("taskboard_tagged_tickets", {
                            "project": "LAB", "tag": "fixture",
                        })).is_error)
                        self.assertTrue((await reader.call_tool("taskboard_set_ticket_tag", {
                            "ticket": private, "tag": "fixture", "change": "add",
                        })).is_error)
                tag_query = {"project": "T", "tag": "FIXTURE", "limit": 1}
                async with connect(team_env) as reader:
                    first = await reader.call_tool("taskboard_tagged_tickets", tag_query)
                    self.assertFalse(first.is_error, first.content)
                    page = first.structured_content
                    self.assertEqual(page, io_action(origin, "tagged-tasks", cookie=blake, query=tag_query))
                    next_query = {**tag_query, "before": page["next_cursor"]}
                    second = await reader.call_tool("taskboard_tagged_tickets", next_query)
                    self.assertFalse(second.is_error, second.content)
                    last = second.structured_content
                    self.assertEqual(last, io_action(origin, "tagged-tasks", cookie=blake, query=next_query))
                    self.assertIsNone(last["next_cursor"])
                    self.assertEqual({row["key"] for row in page["items"] + last["items"]}, {"T-1", "T-2"})
                local_id = signed_local["X-Taskboard-Local-DRI"]
                async with connect(local_env) as reader:
                    payload = {"prefix": "LOCAL", "title": "Fictional Local project"}
                    self.assertTrue((await reader.call_tool("taskboard_create_project", payload)).is_error)
                    read_json(origin, MOUNT + "/api/v1/admin/project-creation", cookie=sam,
                              method="PUT", headers={"Origin": origin}, data={"principal": local_id, "allowed": True})
                    created = await reader.call_tool("taskboard_create_project", payload)
                    self.assertFalse(created.is_error, created.content)
                    self.assertEqual(created.structured_content["project"]["dri"], local_id)
                    params = {"project": "LAB", "role": "ring1"}
                    self.assertTrue((await reader.call_tool("taskboard_project_access", params)).is_error)
                    for path in ("ring1", "owners"):
                        read_json(origin, MOUNT + f"/api/v1/projects/LAB/{path}", cookie=sam,
                                  method="PUT", headers={"Origin": origin}, data={"principal": local_id, "allowed": True})
                    members = await reader.call_tool("taskboard_project_access", params)
                    self.assertFalse(members.is_error, members.content)
                    self.assertIn(local_id, {member["id"] for member in members.structured_content["members"]})
                    updated = await reader.call_tool("taskboard_set_project_access", {
                        **params, "principal": avery, "allowed": False,
                    })
                    self.assertFalse(updated.is_error, updated.content)
                    self.assertNotIn(avery, {member["id"] for member in updated.structured_content["members"]})
                    usage = await reader.call_tool("taskboard_agent_usage", {})
                    self.assertFalse(usage.is_error, usage.content)
                    self.assertEqual(usage.structured_content["scope"], "board")
                    source = await reader.call_tool("taskboard_create_ticket", {
                        "project": "LOCAL", "title": "Verify a pinned result", "step": "Record the signed review.",
                    })
                    self.assertFalse(source.is_error, source.content)
                    key = source.structured_content["receipt"].split()[0]
                    pull = "https://github.com/example/fixture/pull/3"
                    with request(origin, MOUNT + "/api/v1/raft/link-github", headers={
                        **signed_local, "Origin": origin,
                    }, data={"id": key, "github_url": pull}):
                        pass
                    review = await reader.call_tool("taskboard_manual_review", {
                        "ticket": key, "change": "create", "note": "Review the fixture.",
                        "pull": pull, "head": "a" * 40, "base": "b" * 40, "recipient": avery,
                        "title": "Verify the exact fixture revision",
                    })
                    self.assertFalse(review.is_error, review.content)
                    reference = review.structured_content["receipt"].split()[0]
                    review_task = io_action(origin, "task", cookie=cookie, query={"id": reference})["task"]
                    self.assertEqual((review_task["title"], review_task["note"], review_task["peer_request"]["source_key"]),
                                     ("Verify the exact fixture revision", "Review the fixture.", key))
                    source = io_action(origin, "create-task", cookie=cookie, data={
                        "project": "COURSE", "title": "Review the second fixture", "step": "Verify the linked result.",
                    })["receipt"].split()[0]
                    io_action(origin, "link-github", cookie=cookie, data={"id": source, "github_url": pull})
                    pin = {"review_pr": pull, "review_head": "c" * 40, "review_base": "d" * 40}
                    receipt = io_action(origin, "peer-ask", cookie=cookie, data={
                        "id": source, "transition": "manual-create", "note": "Check the fixture.",
                        "recipient": local_id, **pin,
                    })["receipt"]
                    ask = receipt.split()[0]
                    started = await reader.call_tool("taskboard_start", {"ticket": ask, "note": "Check the fixture."})
                    self.assertFalse(started.is_error, started.content)
                    outcome = await reader.call_tool("taskboard_manual_review", {
                        "ticket": ask, "change": "result", "note": "Verified the fictional result.",
                        "pull": pull, "head": pin["review_head"], "base": pin["review_base"],
                        "url": pull, "label": "Fictional evidence",
                    })
                    self.assertFalse(outcome.is_error, outcome.content)
                    self.assertIn("Ready for acknowledgment", outcome.structured_content["receipt"])

    async def test_inbox_discovery_matches_signed_scopes_and_guidance(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-inbox-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                other_environment = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}

                def signed(action, *, data=None, **query):
                    return io_action(origin, action, cookie=cookie, data=data, query=query)

                goals = {}
                for project in ("T", "COURSE"):
                    signed("save-goal", data={"project": project, "kind": "standing", "summary": f"Review {project} samples."})
                    goal = signed("my-goals", project=project)["standing_goal"]["ticket"]
                    signed("set-goal-review-time", data={"id": goal, "time": "00:00"})
                    goals[project] = goal

                async def read(client, tool, **options):
                    result = await client.call_tool(tool, options)
                    self.assertFalse(result.is_error, result.content)
                    return result.structured_content

                async with connect(environment) as owner, connect(other_environment) as other:
                    capabilities = await read(owner, "taskboard_context")
                    self.assertTrue(capabilities["inbox_wake_cues"])
                    self.assertTrue(capabilities["daily_inbox_refresh"])
                    for scope, expected in (({}, {goals["T"]}), ({"project": "COURSE"}, {goals["COURSE"]}),
                                            ({"scope": "all"}, set(goals.values()))):
                        occurrences = await read(owner, "taskboard_goal_occurrences", **scope)
                        self.assertEqual(occurrences, signed("my-goal-occurrences", **scope))
                        self.assertEqual({item["ticket"] for item in occurrences["items"]}, expected)
                        self.assertEqual({item["kind"] for item in occurrences["items"]}, {"explore", "review"})
                        result = await read(owner, "taskboard_next", **scope)
                        self.assertEqual(result, signed("my-next", **scope))
                        self.assertTrue(result["ranked_items"])
                        self.assertIsNone(result["inbox_refresh"])

                    self.assertEqual((await read(other, "taskboard_goal_occurrences", scope="all"))["items"], [])
                    for tool in ("taskboard_goal_occurrences", "taskboard_next"):
                        invalid = await owner.call_tool(tool, {"scope": "all", "project": "T"})
                        self.assertTrue(invalid.is_error, invalid.content)
                        self.assertIn("Choose one project prefix or scope=all", invalid.content[0].text)

                    wake = await read(owner, "taskboard_next", project="T", for_wake=True)
                    self.assertEqual(wake, signed("my-next", project="T", for_wake="true"))
                    self.assertNotIn("ranked_items", wake)
                    refreshed = await read(owner, "taskboard_next", refresh_guidance=True)
                    self.assertIn("Review your Inbox follow-up prompt", refreshed["inbox_refresh"])
                    self.assertIsNone(signed("my-next", refresh_guidance="true")["inbox_refresh"])

                    cue = {"ticket": goals["T"], "kind": "goal"}
                    paused = await read(owner, "taskboard_set_cue_pause", **cue, change="set", minutes=5,
                                        reason="Finish the current fixture first.")
                    self.assertEqual(signed("my-cue-pauses")["items"][0]["until"], paused["until"])
                    self.assertIsNone((await read(owner, "taskboard_set_cue_pause", **cue, change="clear"))["until"])

    async def test_ticket_watches_match_signed_activity_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-watches-") as temporary:
            folder = Path(temporary)
            public_cert, private_key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, private_key,
                                project_admin=True, direct_reads=True) as mounted:
                origin, avery, database, environment = mounted
                seed(python, ROOT, origin, avery, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake = response.headers["Set-Cookie"].split(";", 1)[0]
                team_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake}
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, environment, folder, public_cert, sam)
                local_args = ("--local-dri", local_env["TASKBOARD_LOCAL_DRI"])
                projects = MOUNT + "/api/v1/projects"
                read_json(origin, projects, cookie=sam, data={
                    "prefix": "LAB", "title": "Private watch fixture", "visibility": "ring1",
                })
                avery_id = io_action(origin, "context", cookie=avery)["actor"]["id"]
                read_json(origin, projects + "/LAB/ring1", cookie=sam, method="PUT",
                          data={"principal": avery_id, "allowed": True})
                hidden = io_action(origin, "create-task", cookie=avery, data={
                    "project": "LAB", "title": "Private watched sample", "step": "Verify the sample.",
                })["receipt"].split()[0]
                blake_id = io_action(origin, "context", cookie=blake)["actor"]["id"]

                async def call(client, tool, **params):
                    result = await client.call_tool(tool, params)
                    self.assertFalse(result.is_error, result.content)
                    return result.structured_content

                def activity(ticket, note):
                    io_action(origin, "record-activity", cookie=avery, data={"id": ticket, "note": note})

                def signed_watches(**params):
                    return io_action(origin, "my-watches", cookie=blake, query=params)

                watch_tool, read_tool = "taskboard_set_ticket_watch", "taskboard_watched_activity"
                async with connect(team_env) as follower, connect(local_env) as local, connect(environment) as author:
                    activity("T-1", "Before following.")
                    for ticket in ("T-1", "COURSE-1"):
                        saved = await call(follower, watch_tool, ticket=ticket, watch=True)
                        self.assertIn(f"{blake_id} now watches {ticket}", saved["receipt"])
                        self.assertTrue((await call(follower, "taskboard_ticket", ticket=ticket))["watching"])
                        self.assertFalse((await call(author, "taskboard_ticket", ticket=ticket))["watching"])
                        await call(local, watch_tool, ticket=ticket, watch=True)
                    self.assertEqual((await call(follower, read_tool, scope="all"))["items"], [])
                    activity("T-1", "First watched update.")
                    retried = await call(follower, watch_tool, ticket="T-1", watch=True)
                    self.assertEqual(retried, io_action(origin, "watch-task", cookie=blake,
                                                        data={"id": "T-1", "watch": True}))
                    self.assertIn("already watches", retried["receipt"])
                    activity("COURSE-1", "Course watched update.")
                    activity("T-1", "Latest watched update.")

                    for params, keys in (({}, ["T-1", "T-1"]), ({"project": "COURSE"}, ["COURSE-1"]),
                                         ({"scope": "all"}, ["T-1", "COURSE-1", "T-1"])):
                        page = await call(follower, read_tool, **params)
                        self.assertEqual(page, signed_watches(**params))
                        self.assertEqual([item["task_key"] for item in page["items"]], keys)
                    page = await call(follower, read_tool, scope="all", limit=1)
                    cursor = page["next_cursor"]
                    self.assertIsNotNone(cursor)
                    more = await call(follower, read_tool, scope="all", limit=1, before=cursor)
                    self.assertEqual(more, signed_watches(scope="all", limit=1, before=cursor))
                    self.assertEqual([item["task_key"] for item in more["items"]], ["COURSE-1"])
                    self.assertEqual((await call(author, read_tool, scope="all"))["items"], [])
                    invalid = await follower.call_tool(read_tool, {"project": "T", "scope": "all"})
                    self.assertTrue(invalid.is_error, invalid.content)
                    self.assertIn("Choose one project prefix or scope=all", invalid.content[0].text)

                    for params, keys in (({}, ["COURSE-1"]), ({"scope": "all"}, ["T-1", "COURSE-1", "T-1"])):
                        local_page = await call(local, read_tool, **params)
                        signed_local = read_json(origin, MOUNT + "/api/v1/raft/my-watches", query=params, headers=local_headers)
                        self.assertEqual(local_page, signed_local)
                        self.assertEqual([item["task_key"] for item in local_page["items"]], keys)
                    local_output = cli_success(python, ROOT, local_env, *local_args, "watched", "Local reader")
                    team_output = cli_success(python, ROOT, team_env, "watched", "Blake")
                    self.assertIn("COURSE-1", local_output)
                    self.assertNotIn("T-1", local_output)
                    self.assertIn("COURSE-1", team_output)
                    self.assertIn("T-1", team_output)

                    denied = await follower.call_tool(watch_tool, {"ticket": hidden, "watch": True})
                    self.assertTrue(denied.is_error, denied.content)
                    self.assertIn("Not found", denied.content[0].text)
                    read_json(origin, projects + "/LAB/ring1", cookie=sam, method="PUT",
                              data={"principal": blake_id, "allowed": True})
                    await call(follower, watch_tool, ticket=hidden, watch=True)
                    activity(hidden, "Private update.")
                    self.assertEqual((await call(follower, read_tool, project="LAB"))["items"][0]["task_key"], hidden)
                    read_json(origin, projects + "/LAB/ring1", cookie=sam, method="PUT",
                              data={"principal": blake_id, "allowed": False})
                    private_feed = await follower.call_tool(read_tool, {"project": "LAB"})
                    self.assertTrue(private_feed.is_error, private_feed.content)
                    page = await call(follower, read_tool, scope="all")
                    self.assertEqual(page, signed_watches(scope="all"))
                    self.assertNotIn(hidden, {item["task_key"] for item in page["items"]})

                    related_tool = "taskboard_my_activity"
                    related_path = MOUNT + "/api/v1/raft/my-activity"
                    first = await call(follower, related_tool, scope="all", limit=1)
                    cursor = first["next_cursor"]
                    self.assertIsNotNone(cursor)
                    self.assertEqual(len(first["items"]), 1)
                    second = await call(follower, related_tool, scope="all", limit=1, before=cursor)
                    self.assertLess(second["items"][0]["id"], first["items"][0]["id"])
                    for expected, extra in ((first, {}), (second, {"before": cursor})):
                        params = {"scope": "all", "limit": 1, **extra}
                        options = [part for key, value in params.items() for part in ("--" + key, str(value))]
                        signed = io_action(origin, "my-activity", cookie=blake, query=params)
                        self.assertEqual(signed, expected)
                        self.assertEqual(signed, json.loads(cli_success(python, ROOT, team_env, "my-activity", *options)))
                        self.assertNotIn(hidden, {item["task_key"] for item in signed["items"]})
                    local_page = await call(local, related_tool)
                    self.assertEqual(local_page, read_json(origin, related_path, headers=local_headers))
                    self.assertEqual(local_page, json.loads(cli_success(python, ROOT, local_env, *local_args, "my-activity")))
                    self.assertEqual({item["task_key"] for item in local_page["items"]}, {"COURSE-1"})
                    self.assertEqual((await call(author, related_tool, project="T"))["items"][0]["task_key"], "T-1")
                    self.assertTrue((await follower.call_tool(related_tool, {"project": "LAB"})).is_error)

                    stopped = await call(follower, watch_tool, ticket="COURSE-1", watch=False)
                    self.assertIn("stopped watching COURSE-1", stopped["receipt"])
                    self.assertFalse((await call(follower, "taskboard_ticket", ticket="COURSE-1"))["watching"])
                    self.assertTrue((await call(local, "taskboard_ticket", ticket="COURSE-1"))["watching"])
                    stopped_again = await call(follower, watch_tool, ticket="COURSE-1", watch=False)
                    self.assertEqual(stopped_again, io_action(origin, "watch-task", cookie=blake,
                                                              data={"id": "COURSE-1", "watch": False}))
                    activity("COURSE-1", "After unfollowing.")
                    self.assertEqual((await call(follower, read_tool, project="COURSE"))["items"], [])
                    self.assertEqual(len((await call(local, read_tool))["items"]), 2)

    async def test_typed_goal_schedules_match_the_team_and_local_dri_interfaces(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-goal-schedule-") as temporary:
            folder = Path(temporary)
            public_cert, private_key = certificate(folder)
            with fixture_server(python, ROOT, folder / "service", public_cert, private_key,
                                project_admin=True, direct_reads=True) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database)
                sam = human_session(origin, "Sam")
                local_env, local_headers = local_reader(origin, environment, folder, public_cert, sam)
                signed = MOUNT + "/api/v1/raft/"
                io_action(origin, "save-goal", cookie=cookie,
                          data={"kind": "standing", "summary": "Review the Team sample."})
                read_json(origin, signed + "save-goal", headers=local_headers,
                          data={"kind": "standing", "summary": "Review the Local DRI sample."})
                local_ticket = read_json(origin, signed + "my-goals", headers=local_headers)["standing_goal"]["ticket"]

                def migrate(project, *options):
                    result = subprocess.run(
                        [python, "-B", ROOT / "tasks", "--db", database,
                         "migrate-goals", "--project", project, *options],
                        check=True, capture_output=True, text=True, timeout=15,
                    )
                    return json.loads(result.stdout)

                def typed_goal(project):
                    plan = migrate(project)
                    migrate(project, "--apply", plan["digest"])
                    return plan["mappings"][0]["goal_id"]

                team_goal = typed_goal("T")
                local_goal = typed_goal("COURSE")
                operation = "save-goal-schedule"
                tool = "taskboard_save_goal_schedule"

                def flags(fields):
                    return tuple(part for key, value in fields.items() if key != "goal_id"
                                 for part in ("--" + key.replace("_", "-"), str(value)))

                daily = {"goal_id": team_goal, "action": "review", "state": "active", "cadence": "daily",
                         "time_zone": "America/Los_Angeles", "local_time": "09:30", "prompt": "Review the sample."}
                interval = {"goal_id": local_goal, "action": "advance", "state": "active", "cadence": "interval",
                            "time_zone": "UTC", "cadence_hours": 8, "anchor_at": "2099-01-06T10:00:00+00:00",
                            "stop_after": "2099-01-08T10:00:00+00:00"}
                created = json.loads(cli_success(python, ROOT, environment, operation, team_goal, *flags(daily)))
                sid = created["schedule_id"]
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    fresh = response.headers["Set-Cookie"].split(";", 1)[0]
                signed_read = io_action(origin, "goal-outcome", cookie=fresh, query={"goal_id": team_goal})
                self.assertEqual(signed_read["schedules"], [created["schedule"]])
                async with connect(environment) as team, connect(local_env) as local:
                    native_pause = await local.call_tool("taskboard_set_cue_pause", {
                        "ticket": local_ticket, "kind": "goal", "change": "set", "minutes": 5,
                        "reason": "Check the standing agent requirement.",
                    })
                    self.assertTrue(native_pause.is_error, native_pause.content)
                    self.assertIn("requires a standing Raft agent", native_pause.content[0].text)
                    forbidden = await local.call_tool(tool, {**daily, "schedule_id": sid, "state": "paused"})
                    self.assertTrue(forbidden.is_error, forbidden.content)
                    paused = await team.call_tool(tool, {**daily, "schedule_id": sid, "state": "paused"})
                    self.assertFalse(paused.is_error, paused.content)
                    browser = read_json(origin, MOUNT + f"/api/v1/goals/{team_goal}", cookie=cookie)
                    self.assertEqual(browser["schedules"], [paused.structured_content["schedule"]])

                    saved = await local.call_tool(tool, interval)
                    self.assertFalse(saved.is_error, saved.content)
                    local_sid = saved.structured_content["schedule_id"]
                    self.assertNotEqual(local_sid, sid)
                    self.assertEqual(saved.structured_content["schedule"]["anchor_at"], "2099-01-06T10:00:00Z")
                    canceled = json.loads(cli_success(
                        python, ROOT, local_env, "--local-dri", local_env["TASKBOARD_LOCAL_DRI"],
                        operation, local_goal, *flags({**interval, "schedule_id": local_sid, "state": "canceled"}),
                    ))
                    self.assertTrue(canceled["changed"])
                    self.assertEqual(canceled["schedule"]["state"], "canceled")
                    signed_read = read_json(origin, signed + "goal-outcome", headers=local_headers,
                                            query={"goal_id": local_goal})
                    self.assertEqual(signed_read["schedules"], [canceled["schedule"]])
                    wrong_goal = await team.call_tool(tool, {**daily, "schedule_id": local_sid})
                    self.assertTrue(wrong_goal.is_error, wrong_goal.content)

    async def test_goal_detail_reviews_and_work_match_signed_http_and_cli(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-goal-detail-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder)) as mounted:
                origin, cookie, database, environment = mounted
                actor = seed(python, ROOT, origin, cookie, database)
                subprocess.run([python, "-B", ROOT / "tasks", "--db", database,
                                "register-project", "T", "Taskboard", "--dri", actor],
                               check=True, capture_output=True, timeout=15)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]

                def action(name, data=None, **query):
                    return io_action(origin, name, cookie=cookie, data=data, query=query)

                action("save-goal", {"kind": "standing", "summary": "Check the sampling result."})
                standing = action("my-goals")["standing_goal"]["ticket"]
                first = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
                action("ticket-recurrence", {"id": standing, "change": "enable", "cadence_hours": 6, "next_at": first})
                review, = [item for item in action("my-goal-occurrences")["items"]
                           if item["ticket"] == standing and item["kind"] == "review"]
                saved = action("complete-goal-occurrence", {
                    "id": standing, "occurrence_key": review["key"], "note": "Verified the sampling result.",
                    "url": "https://example.test/sampling", "label": "Sample",
                    "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
                })

                def migrate(*options):
                    result = subprocess.run(
                        [python, "-B", ROOT / "tasks", "--db", database,
                         "migrate-goals", "--project", "T", *options],
                        check=True, capture_output=True, text=True, timeout=15,
                    )
                    return json.loads(result.stdout)

                plan = migrate()
                migrate("--apply", plan["digest"])
                goal = plan["mappings"][0]["goal_id"]
                with closing(sqlite3.connect(database)) as connection, connection:
                    connection.execute("""
                        INSERT INTO goal_outcome_runs (goal_id, key, action, completed_at)
                        VALUES (?, 'historical-review-without-evidence', 'review', '2000-01-01T00:00:00Z')
                    """, (goal,))
                blake_env = {**environment, "TASKBOARD_COMPAT_COOKIE": blake_cookie}
                async with connect(environment) as owner, connect(blake_env) as reviewer:
                    detail = await owner.call_tool("taskboard_goal_outcome", {"goal_id": goal})
                    self.assertFalse(detail.is_error, detail.content)
                    self.assertEqual(detail.structured_content, action("goal-outcome", goal_id=goal))
                    self.assertEqual(detail.structured_content,
                                     json.loads(cli_success(python, ROOT, environment, "goal-outcome", goal)))
                    first_page = await owner.call_tool("taskboard_goal_reviews", {"goal_id": goal, "limit": 1})
                    self.assertFalse(first_page.is_error, first_page.content)
                    page = first_page.structured_content
                    self.assertEqual(page["items"][0]["completed_event_id"], saved["event_id"])
                    self.assertIsInstance(page["next_cursor"], str)
                    next_page = await owner.call_tool("taskboard_goal_reviews", {
                        "goal_id": goal, "limit": 1, "before": page["next_cursor"],
                    })
                    self.assertFalse(next_page.is_error, next_page.content)
                    self.assertEqual(next_page.structured_content,
                                     action("goal-reviews", goal_id=goal, limit=1, before=page["next_cursor"]))
                    self.assertEqual(next_page.structured_content,
                                     json.loads(cli_success(python, ROOT, environment, "goal-reviews", goal,
                                                            "--limit", "1", "--before", page["next_cursor"])))
                    now = datetime.now(timezone.utc).replace(microsecond=0)
                    due = (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
                    read_json(origin, f"{MOUNT}/api/v1/goals/{goal}/schedules", cookie=cookie, data={
                        "action": "advance", "state": "active", "cadence": "interval", "time_zone": "UTC",
                        "cadence_hours": 1, "anchor_at": due,
                    })
                    with closing(sqlite3.connect(database)) as connection, connection:
                        connection.execute("""
                            UPDATE goal_outcome_schedules SET resumed_at = ?
                            WHERE goal_id = ? AND legacy = 0
                        """, ((now - timedelta(hours=1)).isoformat(), goal))
                    subprocess.run([python, "-B", ROOT / "tasks", "--db", database,
                                    "recurring-tick", "--as-of", now.isoformat()],
                                   check=True, capture_output=True, timeout=15)
                    run, = [row for row in action("goal-outcome", goal_id=goal)["runs"] if row["due_at"] == due]
                    fields = {"goal_id": goal, "key": run["key"]}
                    start_tool, complete_tool = "taskboard_start_goal_run", "taskboard_complete_goal_run"
                    outcome = {**fields, "note": "Verified the mounted run.", "details": "Exact signed event."}
                    denied = await reviewer.call_tool(start_tool, fields)
                    self.assertTrue(denied.is_error, denied.content)
                    unstarted = await owner.call_tool(complete_tool, outcome)
                    self.assertTrue(unstarted.is_error, unstarted.content)
                    started = await owner.call_tool(start_tool, fields)
                    self.assertFalse(started.is_error, started.content)
                    self.assertEqual(started.structured_content, action("start-goal-run", fields))
                    completed = await owner.call_tool(complete_tool, outcome)
                    self.assertFalse(completed.is_error, completed.content)
                    self.assertEqual(completed.structured_content, action("complete-goal-run", outcome))
                    old_key = "COURSE-1"
                    moved = action("move-task", {"id": old_key, "project": "T"})["key"]
                    tool = "taskboard_change_goal_work"
                    params = {"goal_id": goal, "ticket": old_key, "change": "link"}
                    denial = await reviewer.call_tool(tool, params)
                    self.assertTrue(denial.is_error, denial.content)
                    self.assertIn("Only the goal owner or project manager", denial.content[0].text)
                    result = await owner.call_tool(tool, params)
                    self.assertFalse(result.is_error, result.content)
                    retry = action("change-goal-work", params)
                    self.assertEqual(retry["ticket"], moved)
                    self.assertEqual(result.structured_content, {**retry, "changed": True})
                    unlinked = json.loads(cli_success(python, ROOT, environment, "change-goal-work", goal, "unlink", old_key))
                    self.assertEqual((unlinked["ticket"], unlinked["changed"], unlinked["linked"]), (moved, True, False))
                    self.assertEqual(action("goal-outcome", goal_id=goal)["linked_work"], [])

    async def test_two_agent_workflow(self):
        # The HTTP fixture uses the application dependencies while the tool process uses its own locked SDK.
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), project_admin=True) as mounted:
                origin, cookie, database, avery_environment = mounted
                seed(python, ROOT, origin, cookie, database)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                blake_environment = {**avery_environment, "TASKBOARD_COMPAT_COOKIE": blake_cookie}
                blake = io_action(origin, "context", cookie=blake_cookie)["actor"]
                async with connect(avery_environment) as owner, connect(blake_environment) as reviewer:
                    await self.verify_workflow(owner, reviewer, python, origin, cookie, avery_environment, blake)
                    await self.verify_field_guidance(owner, reviewer, python, origin, cookie, blake_cookie,
                                                     avery_environment)
                    await self.verify_raft_channel(owner, reviewer, python, origin, cookie, blake_cookie,
                                                   avery_environment, blake_environment)
                    await self.verify_project_creation(owner, reviewer, python, origin, cookie, database, avery_environment)
                    await self.verify_ticket_tools(owner, reviewer, python, origin, cookie, blake_cookie,
                                                   avery_environment)
                    await self.verify_source_references(owner, reviewer, origin, cookie, blake_cookie)
                    await self.verify_saved_project_fields(owner, reviewer, python, origin, cookie, avery_environment)
                    await self.verify_needs_you(owner, reviewer, python, origin, cookie, avery_environment, blake_environment)
                async with connect(with_lost_receipt(folder, avery_environment)) as owner:
                    lost = await owner.call_tool("taskboard_start", {"ticket": "T-1", "note": "Start the spare fixture."})
                    self.assertTrue(lost.is_error)
                    self.assertIn("Shared write outcome unknown", lost.content[0].text)
                history = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-1"})
                self.assertEqual([event["action"] for event in history["items"]].count("start"), 1)

    @unittest.skipUnless(os.environ.get("TASKBOARD_MCP_TEST_POSTGRES_DSN"), "requires a disposable PostgreSQL schema")
    async def test_postgres_signed_workflow(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        dsn = os.environ["TASKBOARD_MCP_TEST_POSTGRES_DSN"]
        with TemporaryDirectory(prefix="taskboard-mcp-postgres-") as temporary:
            folder = Path(temporary)
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), postgres_dsn=dsn) as mounted:
                origin, cookie, database, environment = mounted
                seed(python, ROOT, origin, cookie, database, postgres_dsn=dsn)
                with request(origin, MOUNT + "/auth/callback", query={"code": "Blake"}) as response:
                    blake_cookie = response.headers["Set-Cookie"].split(";", 1)[0]
                blake = io_action(origin, "context", cookie=blake_cookie)["actor"]
                reviewer_environment = {**environment, "TASKBOARD_COMPAT_COOKIE": blake_cookie}
                async with connect(environment) as owner, connect(reviewer_environment) as reviewer:
                    await self.verify_workflow(owner, reviewer, python, origin, cookie, environment, blake)

    async def test_configured_named_prompts_match_signed_http(self):
        python = Path(os.environ["TASKBOARD_MCP_FIXTURE_PYTHON"]).absolute()
        with TemporaryDirectory(prefix="taskboard-mcp-prompts-") as temporary:
            folder = Path(temporary)
            guidance = folder / "agent-guidance.toml"
            checkpoint = "Keep a backed-up fixture and record the reason it is representative."
            end_task = "Read back the published artifact before closing the ticket."
            knowledge = "Link the checked source before editing the handbook."
            inbox_follow_up = "Reply in the original thread when the Inbox update needs a response."
            goal_review = "Read the linked goal and identify its next owner."
            app_delivery = "Open the signed Inbox before starting the sample."
            workflow = {
                "goal-advance": "Advance the sample and record the verified change.",
                "goal-explore": "Check one sample and record the next exploration handoff.",
                "ready-pickup": "Check the ready sample.",
                "stalled-follow-up": "Read the saved sample checkpoint.",
                "review-handoff": "Verify the pinned sample revision.",
                "worker-handoff": "Read the sample worker result.",
                "next-action": "Choose one concrete sample check.",
                "unblock-review": "Identify the next sample event and work that can proceed now.",
                "wait-cycle-escalation": "Ask the fixture project owner which ticket should move next.",
            }
            guidance.write_text(
                f'[agent_guidance.prompts]\ncheckpoint = "{checkpoint}"\nend-task = "{end_task}"\n'
                f'knowledge = "{knowledge}"\ninbox-follow-up = "{inbox_follow_up}"\ngoal-review = "{goal_review}"\n'
                f'app-delivery = "{app_delivery}"\n'
                + "".join(f'{key} = "{prompt}"\n' for key, prompt in workflow.items()),
                encoding="utf-8",
            )
            with fixture_server(python, ROOT, folder / "service", *certificate(folder), guidance=guidance) as mounted:
                origin, cookie, _, environment = mounted
                signed = io_action(origin, "field-guidance", cookie=cookie)
                async with connect(environment) as owner:
                    result = await owner.call_tool("taskboard_field_guidance", {})
                    self.assertFalse(result.is_error, result.content)
                    self.assertEqual(result.structured_content, signed)
                self.assertEqual(signed["prompts"]["checkpoint"]["prompt"], checkpoint)
                self.assertEqual(signed["prompts"]["end-task"]["prompt"], end_task)
                self.assertEqual(signed["prompts"]["knowledge"], {"prompt": knowledge, "source": "board"})
                self.assertEqual(
                    signed["prompts"]["inbox-follow-up"], {"prompt": inbox_follow_up, "source": "board"},
                )
                self.assertEqual(signed["prompts"]["goal-review"], {"prompt": goal_review, "source": "board"})
                self.assertEqual(signed["prompts"]["app-delivery"], {
                    "prompt": app_delivery, "source": "board", "max_length": 1200,
                })
                for key, prompt in workflow.items():
                    self.assertEqual(signed["prompts"][key], {"prompt": prompt, "source": "board"})
                self.assertEqual({entry["source"] for entry in signed["prompts"].values()}, {"board"})
                self.assertIn("current_handoff", signed["prompts"]["checkpoint"]["example"])
                self.assertEqual(
                    {field["source"] for field in signed["fields"].values()}, {"default"},
                )

    async def verify_needs_you(self, owner, reviewer, python, origin, cookie, environment, reviewer_env):
        sam_cookie = human_session(origin, "Sam")
        with request(origin, MOUNT + "/api/v1/session", cookie=sam_cookie) as response:
            self.assertEqual(json.load(response)["actor"]["name"], "Sam")
        created = io_action(origin, "create-task", cookie=cookie, data={
            "title": "Needs You fixture", "step": "Ask about the export.",
        })
        ticket = created["receipt"].split()[0]
        choices = ["Phone layout", "Desktop layout", "Keyboard navigation"]
        selected = [choices[0], choices[2]]
        opened = {"ticket": ticket, "reason": "Which checks should we run?", "recipient": "@Sam",
                  "request_key": "one-ask", "options": choices}
        rejected = await reviewer.call_tool("taskboard_raise_attention", opened)
        self.assertTrue(rejected.is_error)
        self.assertIn("Only the task owner", rejected.content[0].text)
        attention = await owner.call_tool("taskboard_raise_attention", opened)
        self.assertFalse(attention.is_error, attention.content)
        receipt = attention.structured_content
        self.assertIn(f"Attention request ID: {receipt['id']}", cli_success(
            python, ROOT, environment, "raise-attention", ticket, opened["reason"], "--on", "@Sam",
            "--request-key", "one-ask",
            "--option", choices[0], "--option", choices[1], "--option", choices[2],
        ))
        signed = io_action(origin, "raise-attention", cookie=cookie, data={
            "id": ticket, "reason": opened["reason"], "recipient_name": "Sam", "request_key": "one-ask",
            "options": json.dumps(choices),
        })
        self.assertEqual(signed, receipt)
        with request(origin, MOUNT + "/api/v1/notifications/requests", cookie=sam_cookie) as response:
            requests = json.load(response)["items"]
        self.assertEqual([row["id"] for row in requests], [receipt["id"]])
        self.assertEqual(requests[0]["choices"], choices)
        self.assertEqual(requests[0]["selection_mode"], "multiple")

        filters = {"scope": "all"}
        pending = io_action(origin, "my-requested-asks", cookie=cookie, query=filters)
        self.assertIn(receipt["id"], {row["request_id"] for row in pending["items"]})
        options = await owner.call_tool("taskboard_requested_asks", filters)
        self.assertFalse(options.is_error, options.content)
        self.assertEqual(options.structured_content, pending)
        self.assertEqual(json.loads(cli_success(python, ROOT, environment, "requested-asks", "--scope", "all")), pending)

        fyi = await owner.call_tool("taskboard_raise_attention", {
            "ticket": ticket, "recipient": "@Sam", "intent": "fyi",
            "reason": "The sample export passed.", "request_key": "one-fyi",
        })
        self.assertFalse(fyi.is_error, fyi.content)
        fyi_id = fyi.structured_content["id"]
        sent_requests = await owner.call_tool("taskboard_sent_requests", {"ticket": ticket})
        self.assertFalse(sent_requests.is_error, sent_requests.content)
        fyi_row, = [row for row in sent_requests.structured_content["items"] if row["id"] == fyi_id]
        self.assertEqual((fyi_row["revision"], fyi_row["can_edit"]), (0, True))
        self.assertEqual(json.loads(cli_success(python, ROOT, environment, "sent-requests", ticket)),
                         sent_requests.structured_content)

        edit = {
            "ticket": ticket, "request_id": fyi_id, "reason": "Both sample exports passed.", "expected_revision": 0,
        }
        edited = await owner.call_tool("taskboard_edit_fyi", edit)
        self.assertFalse(edited.is_error, edited.content)
        self.assertEqual((edited.structured_content["id"], edited.structured_content["revision"]), (fyi_id, 1))
        replay = cli_success(python, ROOT, environment, "edit-fyi", ticket, str(fyi_id), edit["reason"],
                             "--expected-revision", "0")
        self.assertEqual(json.loads(replay), edited.structured_content)
        with request(origin, MOUNT + "/api/v1/notifications/requests", cookie=sam_cookie) as response:
            current = {row["id"]: row for row in json.load(response)["items"]}
        self.assertEqual(set(current), {receipt["id"], fyi_id})
        self.assertEqual(current[fyi_id]["reason"], edit["reason"])

        cli_success(python, ROOT, environment, "edit-fyi", ticket, str(fyi_id), "The archive also passed.",
                    "--expected-revision", "1")
        fyi_tool = "taskboard_fyi_revisions"
        fyi_query = {"id": ticket, "request_id": fyi_id, "limit": 1}
        page = io_action(origin, "fyi-revisions", cookie=cookie, query=fyi_query)
        self.assertEqual(page["next_cursor"], 1)
        self.assertEqual(page["items"][0]["reason"], edit["reason"])
        history_path = MOUNT + f"/api/v1/tasks/{ticket}/requests/{fyi_id}/fyi-revisions"
        recipient_page = read_json(origin, history_path, cookie=sam_cookie, query={"limit": 1})
        self.assertEqual(recipient_page, {key: value for key, value in page.items() if key != "next_step"})
        result = await owner.call_tool(fyi_tool, {"ticket": ticket, "request_id": fyi_id, "limit": 1})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(result.structured_content, page)
        cli_args = ("fyi-revisions", ticket, str(fyi_id), "--limit", "1")
        self.assertEqual(json.loads(cli_success(python, ROOT, environment, *cli_args)), page)
        previous = io_action(origin, "fyi-revisions", cookie=cookie, query={**fyi_query, "before": page["next_cursor"]})
        self.assertEqual(previous["items"][0]["reason"], "The sample export passed.")
        self.assertIsNone(previous["next_cursor"])
        older = await owner.call_tool(fyi_tool, {"ticket": ticket, "request_id": fyi_id, "limit": 1, "before": 1})
        self.assertFalse(older.is_error, older.content)
        self.assertEqual(older.structured_content, previous)
        self.assertEqual(json.loads(cli_success(python, ROOT, environment, *cli_args, "--before", "1")), previous)
        denied = await reviewer.call_tool(fyi_tool, {"ticket": ticket, "request_id": fyi_id})
        self.assertTrue(denied.is_error, denied.content)
        self.assertIn("Not found", denied.content[0].text)

        cancellation = {"ticket": ticket, "request_id": fyi_id}
        denied = await reviewer.call_tool("taskboard_cancel_attention", cancellation)
        self.assertTrue(denied.is_error, denied.content)
        self.assertIn("Not found", denied.content[0].text)
        canceled = await owner.call_tool("taskboard_cancel_attention", cancellation)
        self.assertFalse(canceled.is_error, canceled.content)
        signed_cancel = io_action(origin, "cancel-attention", cookie=cookie, data={"id": ticket, "request_id": fyi_id})
        self.assertEqual(canceled.structured_content, signed_cancel)
        self.assertEqual((signed_cancel["id"], signed_cancel["status"]), (fyi_id, "canceled"))
        self.assertTrue(signed_cancel["canceled_at"])
        self.assertTrue(signed_cancel["receipt"])
        self.assertEqual(json.loads(cli_success(python, ROOT, environment, "cancel-attention", ticket, str(fyi_id))),
                         signed_cancel)
        pending_requests = io_action(origin, "my-sent-requests", cookie=cookie, query={"id": ticket})
        self.assertEqual([row["id"] for row in pending_requests["items"]], [receipt["id"]])
        response = await reviewer.call_tool("taskboard_resolve_ask", {
            "ticket": ticket, "request_id": receipt["id"], "selected_choices": selected[::-1],
        })
        self.assertFalse(response.is_error, response.content)
        self.assertEqual(response.structured_content["selected_choices"], selected)
        self.assertEqual(json.loads(cli_success(
            python, ROOT, reviewer_env, "resolve-ask", ticket, str(receipt["id"]),
            "--select", selected[0], "--select", selected[1],
        )), response.structured_content)
        sent = await owner.call_tool("taskboard_sent_requests", {"ticket": ticket, "include_answered": True})
        self.assertFalse(sent.is_error, sent.content)
        self.assertEqual([row["selected_choices"] for row in sent.structured_content["items"]], [selected])
        self.assertEqual(json.loads(cli_success(python, ROOT, environment, "sent-requests", ticket, "--include-answered")),
                         sent.structured_content)

        detail = io_action(origin, "task", cookie=cookie, query={"id": ticket})
        self.assertEqual(detail["task"]["state"], "ready")

        cli_success(python, ROOT, environment, "start", ticket, "Ask about the export.")
        reason = "Complete the signed decision fixture."
        cli_success(python, ROOT, environment, "cue-pause", ticket, "stalled", "--minutes", "5", "--reason", reason)
        pauses = io_action(origin, "my-cue-pauses", cookie=cookie)
        result = await owner.call_tool("taskboard_cue_pauses", {})
        self.assertFalse(result.is_error, result.content)
        self.assertEqual(result.structured_content, pauses)
        self.assertIn(reason, cli_success(python, ROOT, environment, "cue-pauses"))
        colleague = await reviewer.call_tool("taskboard_cue_pauses", {})
        self.assertFalse(colleague.is_error, colleague.content)
        self.assertEqual(colleague.structured_content["items"], [])
        tool = "taskboard_set_cue_pause"
        cue = {"ticket": ticket, "kind": "stalled"}
        until = (datetime.now(timezone.utc) + timedelta(minutes=4)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
        setting = {**cue, "change": "set", "until": until, "reason": "Finish the readback before the next cue."}
        denied = await reviewer.call_tool(tool, setting)
        self.assertTrue(denied.is_error, denied.content)
        self.assertIn("Choose a ticket you own", denied.content[0].text)
        for invalid in (cue, {**cue, "change": "set"}, {**setting, "minutes": 5}, {**setting, "change": "clear"}):
            error = await owner.call_tool(tool, invalid)
            self.assertTrue(error.is_error, error.content)
        outside_limit = await owner.call_tool(tool, {**cue, "change": "set", "minutes": 11, "reason": reason})
        self.assertTrue(outside_limit.is_error, outside_limit.content)
        self.assertIn("at most 10 minutes", outside_limit.content[0].text)
        self.assertEqual(io_action(origin, "my-cue-pauses", cookie=cookie), pauses)
        saved = await owner.call_tool(tool, setting)
        self.assertFalse(saved.is_error, saved.content)
        signed_saved = io_action(origin, "set-cue-pause", cookie=cookie, data={
            "id": ticket, "kind": "stalled", "reason": setting["reason"], "until": until,
        })
        self.assertEqual(saved.structured_content, signed_saved)
        self.assertIn(until, cli_success(python, ROOT, environment, "cue-pauses"))
        cleared = await owner.call_tool(tool, {**cue, "change": "clear"})
        self.assertFalse(cleared.is_error, cleared.content)
        self.assertIsNone(cleared.structured_content["until"])
        self.assertEqual(io_action(origin, "my-cue-pauses", cookie=cookie)["items"], [])
        question = {"ticket": ticket, "question": "Which checks should we run?", "recipient": "Sam",
                    "options": choices}
        denied = await reviewer.call_tool("taskboard_assign_human", question)
        self.assertTrue(denied.is_error)
        sent = await owner.call_tool("taskboard_assign_human", question)
        self.assertFalse(sent.is_error, sent.content)
        repeated = await owner.call_tool("taskboard_assign_human", question)
        self.assertTrue(repeated.is_error)
        history = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket})["items"]
        self.assertEqual([row["action"] for row in history].count("assign-human"), 1)
        with request(origin, MOUNT + "/api/v1/notifications/decisions", cookie=sam_cookie) as response:
            decision, = json.load(response)["items"]
        self.assertEqual((decision["note"], decision["context"]["choices"]), (question["question"], choices))
        self.assertEqual(decision["context"]["selection_mode"], "multiple")
        response = await reviewer.call_tool("taskboard_resolve_question", {
            "ticket": ticket, "request_id": decision["event_id"], "selected_choices": selected[::-1],
        })
        self.assertFalse(response.is_error, response.content)
        self.assertEqual(response.structured_content["selected_choices"], selected)
        self.assertEqual(json.loads(cli_success(
            python, ROOT, reviewer_env, "resolve-question", ticket, str(decision["event_id"]),
            "--select", selected[0], "--select", selected[1],
        )), response.structured_content)

    async def verify_field_guidance(self, owner, reviewer, python, origin, cookie, blake_cookie, environment):
        async def compare(project=None):
            params = {"project": project} if project is not None else {}
            result = await owner.call_tool("taskboard_field_guidance", params)
            self.assertFalse(result.is_error, result.content)
            signed = io_action(origin, "field-guidance", cookie=cookie, query=params)
            self.assertEqual(result.structured_content, signed)
            prefix = project or "T"
            self.assertEqual(signed["project"], prefix)
            with request(origin, MOUNT + f"/api/v1/projects/{prefix}/field-guidance", cookie=cookie) as response:
                browser = json.load(response)
            self.assertEqual(browser, {
                key: signed[key] for key in ("project", "editable", "prompts_editable", "fields", "prompts",
                                             "writing_recommendation", "knowledge_writing_recommendation")
            })
            cli_args = ("--project", project) if project is not None else ()
            printed = cli_success(python, ROOT, environment, "field-guidance", *cli_args)
            self.assertIn(f"{prefix} · Writing guidance", printed)
            for field in signed["fields"].values():
                for key in ("guidance", "where", "example", "format"):
                    self.assertIn(field[key], printed)
            return signed

        default = await compare()
        self.assertEqual((default["writing_recommendation"], default["knowledge_writing_recommendation"]), (4000, 12000))
        self.assertEqual({field["source"] for field in default["fields"].values()}, {"default"})
        self.assertIn("An unchanged idle check needs no write.", default["prompts"]["checkpoint"]["prompt"])
        self.assertIn("current_handoff", default["prompts"]["checkpoint"]["example"])
        self.assertIn("Before marking the ticket Done", default["prompts"]["end-task"]["prompt"])
        self.assertIn("observable outcome", default["prompts"]["ready-pickup"]["prompt"])
        self.assertIn("change approach", default["prompts"]["next-action"]["prompt"])
        self.assertIn("escalate", default["prompts"]["stalled-follow-up"]["prompt"])
        self.assertIn("affected user", default["prompts"]["end-task"]["prompt"])
        self.assertIn("linked sources", default["prompts"]["knowledge"]["prompt"])
        self.assertEqual(default["prompts"]["inbox-follow-up"]["source"], "default")
        self.assertIn("original Raft thread or channel", default["prompts"]["inbox-follow-up"]["prompt"])
        course = await compare("COURSE")
        self.assertTrue(course["editable"])
        self.assertEqual(course["fields"], default["fields"])
        path = MOUNT + "/api/v1/projects/COURSE/field-guidance"
        text = "Describe a concrete result in the course title."
        with request(origin, path, method="PUT", cookie=cookie,
                     data={"field": "title", "guidance": text}) as response:
            self.assertEqual(response.status, 200)
        updated = await compare("COURSE")
        self.assertEqual(updated["fields"], {
            **course["fields"], "title": {**course["fields"]["title"], "guidance": text, "source": "project"},
        })
        self.assertEqual(await compare(), default)

        prompt = "Keep the evidence and the follow-up in the course handbook."
        with request(origin, path, method="PUT", cookie=cookie,
                     data={"prompt": "knowledge", "guidance": prompt}) as response:
            self.assertEqual(response.status, 200)
        with_prompt = await compare("COURSE")
        self.assertEqual(with_prompt["prompts"], {
            **updated["prompts"], "knowledge": {"prompt": prompt, "source": "project"},
        })
        self.assertEqual(await compare(), default)
        other = await reviewer.call_tool("taskboard_field_guidance", {"project": "COURSE"})
        self.assertFalse(other.is_error, other.content)
        self.assertEqual(other.structured_content, io_action(
            origin, "field-guidance", cookie=blake_cookie, query={"project": "COURSE"},
        ))
        self.assertFalse(other.structured_content["editable"])
        self.assertEqual(other.structured_content["fields"], updated["fields"])
        self.assertEqual(other.structured_content["prompts"], with_prompt["prompts"])
        with request(origin, path, method="PUT", cookie=cookie,
                     data={"prompt": "knowledge", "guidance": None}) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(await compare("COURSE"), updated)

        unsigned_env = {**environment, "TASKBOARD_COMPAT_COOKIE": ""}
        async with connect(unsigned_env) as unsigned:
            for client, session, env, project, status in (
                (owner, cookie, environment, "MISSING", 404),
                (unsigned, "", unsigned_env, "COURSE", 401),
            ):
                params = {"project": project}
                with self.assertRaises(HTTPError) as blocked:
                    io_action(origin, "field-guidance", cookie=session, query=params)
                with blocked.exception as response:
                    self.assertEqual(response.code, status)
                    error = json.load(response)["error"]
                if status == 401:
                    error = "The Tasks app did not accept the current Raft session."
                rejected = await client.call_tool("taskboard_field_guidance", params)
                self.assertTrue(rejected.is_error)
                self.assertIn(error, rejected.content[0].text)
                denied = cli(python, ROOT, env, "field-guidance", "--project", project)
                self.assertNotEqual(denied.returncode, 0)
                self.assertIn(error, denied.stderr)

    async def verify_raft_channel(self, owner, reviewer, python, origin, cookie, blake_cookie,
                                  environment, blake_environment):
        params = {"project": "COURSE"}
        result = await owner.call_tool("taskboard_raft_channel", params)
        self.assertFalse(result.is_error, result.content)
        signed = io_action(origin, "raft-channel-show", cookie=cookie, query=params)
        self.assertEqual(result.structured_content, signed)
        value = {"project": "COURSE", "state": "unavailable", "channel": None}
        self.assertEqual({key: signed[key] for key in value}, value)
        with request(origin, MOUNT + "/api/v1/projects/COURSE/raft-channel", cookie=cookie) as response:
            self.assertEqual(json.load(response), value)
        output = cli_success(python, ROOT, environment, "raft-channel-show", "COURSE")
        self.assertIn("COURSE · Raft channel · Unavailable", output)

        with self.assertRaises(HTTPError) as blocked:
            io_action(origin, "raft-channel-show", cookie=blake_cookie, query=params)
        with blocked.exception as response:
            self.assertEqual(response.code, 403)
            error = json.load(response)["error"]
        self.assertEqual(error["code"], "MANAGER_ONLY")
        message = error["message"]
        rejected = await reviewer.call_tool("taskboard_raft_channel", params)
        self.assertTrue(rejected.is_error)
        self.assertIn(message, rejected.content[0].text)
        denied = cli(python, ROOT, blake_environment, "raft-channel-show", "COURSE")
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn(message, denied.stderr)

    async def verify_project_creation(self, owner, reviewer, python, origin, cookie, database, environment):
        actor = io_action(origin, "context", cookie=cookie)["actor"]
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("INSERT INTO project_admin_grants VALUES (?)", (actor["id"],))

        params = {"prefix": "LAB", "title": "Fictional Lab"}
        denied = await reviewer.call_tool("taskboard_create_project", params)
        self.assertTrue(denied.is_error)
        self.assertIn("Taskboard project creation permission is required.", denied.content[0].text)

        created = await owner.call_tool("taskboard_create_project", params)
        self.assertFalse(created.is_error, created.content)
        project = {**params, "dri": actor["id"]}
        self.assertEqual(created.structured_content["project"], project)
        with request(origin, MOUNT + "/api/v1/projects", data=params, cookie=cookie) as response:
            self.assertEqual(json.load(response)["project"], project)
        self.assertIn("Project LAB · Registered", cli_success(
            python, ROOT, environment, "create-project", "LAB", "Fictional Lab",
        ))
        with request(origin, MOUNT + "/api/v1/projects") as response:
            self.assertEqual([row["prefix"] for row in json.load(response)["items"]].count("LAB"), 1)
        listed = await owner.call_tool("taskboard_projects")
        self.assertFalse(listed.is_error, listed.content)
        directory = listed.structured_content
        self.assertEqual(directory, json.loads(cli_success(python, ROOT, environment, "projects", "--json")))
        with request(origin, MOUNT + "/api/v1/projects", cookie=cookie) as response:
            self.assertEqual({key: directory[key] for key in ("default_project", "items")}, json.load(response))
        self.assertEqual(directory["default_project"], "T")
        self.assertEqual([row["prefix"] for row in directory["items"]], ["T", "COURSE", "LAB"])
        human_output = cli_success(python, ROOT, environment, "projects")
        self.assertIn("Default project: T", human_output)
        self.assertIn("LAB · Fictional Lab", human_output)

        private = await owner.call_tool("taskboard_create_project", {
            "prefix": "RINGLAB", "title": "Fictional restricted lab", "visibility": "ring1",
        })
        self.assertFalse(private.is_error, private.content)
        self.assertEqual(private.structured_content["project"]["visibility"], "ring1")
        ticket = await owner.call_tool("taskboard_create_ticket", {
            "project": "RINGLAB", "title": "Fictional specimen report", "step": "Record the sample result.",
        })
        self.assertFalse(ticket.is_error, ticket.content)
        key = ticket.structured_content["receipt"].split()[0]
        allowed = await owner.call_tool("taskboard_ticket", {"ticket": key})
        self.assertFalse(allowed.is_error, allowed.content)
        denied = await reviewer.call_tool("taskboard_ticket", {"ticket": key})
        self.assertTrue(denied.is_error)
        self.assertNotIn("Fictional specimen report", denied.content[0].text)
        outsider = await reviewer.call_tool("taskboard_projects")
        self.assertFalse(outsider.is_error, outsider.content)
        self.assertNotIn("RINGLAB", [item["prefix"] for item in outsider.structured_content["items"]])

    async def verify_ticket_tools(self, owner, reviewer, python, origin, cookie, blake_cookie, environment):
        created = await owner.call_tool("taskboard_create_ticket", {
            "project": "COURSE", "title": "Check a fixture outcome",
            "step": "Read the signed response.", "brief": "Compare the output.",
            "label": "Fixture specification", "url": "https://example.test/specification",
        })
        self.assertFalse(created.is_error, created.content)
        receipt = created.structured_content["receipt"]
        ticket = receipt.split()[0]
        self.assertEqual(ticket, "COURSE-2")
        self.assertIn("created", receipt)
        self.assertIn("COURSE-2 · Ready", cli_success(python, ROOT, environment, "show", ticket))

        correction = {"title": "Verify the fixture outcome", "brief": "", "reason": "Clarify scope."}
        edited = await reviewer.call_tool("taskboard_edit_ticket", {
            "ticket": ticket, **correction, "force": True, "force_reason": "Correct the title using the reviewed scope.",
        })
        self.assertFalse(edited.is_error, edited.content)
        self.assertEqual(edited.structured_content["receipt"], f"{ticket} · Details updated")
        expected_actor = io_action(origin, "context", cookie=blake_cookie)["actor"]["id"]
        mcp_event, = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket, "limit": 1})["items"]
        self.assertEqual(mcp_event["actor"], expected_actor)
        with request(origin, MOUNT + f"/api/v1/tasks/{ticket}/details", cookie=blake_cookie,
                     data={"brief": "Retain the signed response.", "reason": "Add evidence.",
                           "force": True, "force_reason": "Attach the reviewed response to the owner’s ticket."}) as response:
            self.assertEqual(json.load(response)["receipt"], f"{ticket} · Details updated")
        output = cli_success(python, ROOT, {**environment, "TASKBOARD_COMPAT_COOKIE": blake_cookie},
                             "edit", ticket, "Clear the temporary brief.", "--brief", "", "--force", "--force-reason",
                             "The signed response is preserved in Activity.")
        self.assertIn("Details updated", output)
        records = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket, "limit": 3})["items"]
        self.assertEqual([event["actor"] for event in records], [expected_actor] * 3)
        self.assertEqual(records[0]["context"]["audit"]["previous"]["brief"], "Retain the signed response.")
        logged = await owner.call_tool("taskboard_log", {
            "ticket": ticket, "note": "Compare fixture responses", "details": "The records agree.",
            "label": "Fixture readback", "url": "https://example.test/readback",
        })
        self.assertFalse(logged.is_error, logged.content)
        self.assertEqual(logged.structured_content["receipt"], f"{ticket} · Activity logged")

        with request(origin, MOUNT + f"/api/v1/tasks/{ticket}", cookie=cookie) as response:
            stored = json.load(response)
        self.assertEqual(stored["task"]["title"], correction["title"])
        self.assertEqual(stored["task"]["state"], "ready")
        self.assertEqual(stored["task"]["dri"], io_action(origin, "context", cookie=cookie)["actor"]["id"])
        self.assertEqual(stored["brief"], "")
        page = await owner.call_tool("taskboard_activity", {"ticket": ticket, "limit": 1})
        self.assertFalse(page.is_error, page.content)
        recent = page.structured_content
        expected = io_action(origin, "task-activity", cookie=cookie, query={"id": ticket, "limit": 1})
        self.assertEqual(recent, expected)
        self.assertEqual(recent["items"][0]["details"], "The records agree.")
        older = await owner.call_tool("taskboard_activity", {
            "ticket": ticket, "limit": 1, "before": recent["next_cursor"],
        })
        self.assertFalse(older.is_error, older.content)
        self.assertLess(older.structured_content["items"][0]["id"], recent["items"][0]["id"])
        shown = cli_success(python, ROOT, environment, "show", ticket)
        self.assertIn("Compare fixture responses", shown)
        self.assertIn("https://example.test/readback", shown)
        long_text = "## Results\n\n" + ("Keep a full **readable** paragraph.\n\n" * 130) + "End."
        fields = {"ticket": ticket, "reason": "Retain the full scope.", "brief": long_text}
        rejected = await owner.call_tool("taskboard_edit_ticket", fields)
        self.assertTrue(rejected.is_error)
        self.assertIn("force_text=true", rejected.content[0].text)
        self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": ticket})["brief"], "")
        saved = await owner.call_tool("taskboard_edit_ticket", {**fields, "force_text": True, "force_text_reason": "Keep the full fixture text."})
        self.assertFalse(saved.is_error, saved.content)
        self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": ticket})["brief"], long_text)
        checkpoint_fields = {
            "ticket": ticket, "note": "Resume on the signed fixture.", "details": "Use the checked fixture because it is repeatable.",
            "label": "Fixture evidence", "url": "https://example.test/fixture",
        }
        rejected = await reviewer.call_tool("taskboard_checkpoint", checkpoint_fields)
        self.assertTrue(rejected.is_error)
        self.assertEqual(rejected.structured_content["feedback"][0]["code"], "PEER_CONTENT_CONFIRMATION_REQUIRED")
        reason = "Record the reviewer’s repeatability finding before the owner resumes."
        checkpoint = await reviewer.call_tool("taskboard_checkpoint", {
            **checkpoint_fields, "force": True, "force_reason": reason,
        })
        self.assertFalse(checkpoint.is_error, checkpoint.content)
        self.assertEqual(checkpoint.structured_content["receipt"], f"{ticket} · Checkpoint")
        view = await owner.call_tool("taskboard_activity", {"ticket": ticket, "limit": 1})
        self.assertFalse(view.is_error, view.content)
        event, = view.structured_content["items"]
        self.assertEqual((event["action"], event["label"], event["actor"]), ("log", "Checkpoint", expected_actor))
        self.assertIs(event["context"]["checkpoint"], True)
        self.assertEqual(event["context"]["transition_override"]["reason"], reason)
        self.assertEqual(event["details"], "Use the checked fixture because it is repeatable.")
        self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": ticket})["task"], stored["task"])

        entry = io_action(origin, "create-knowledge", cookie=cookie, data={
            "project": "COURSE", "title": "Fixture guidance", "brief": "Review the planned outcome.",
        })["id"]
        edited = await reviewer.call_tool("taskboard_edit_ticket", {
            "ticket": entry, "brief": "Review the verified outcome.", "reason": "Record the checked result.",
            "force": True, "force_reason": "Record the checked result before a maintainer is assigned.",
        })
        self.assertFalse(edited.is_error, edited.content)
        self.assertEqual(edited.structured_content["receipt"], f"{entry} · Details updated")
        with request(origin, MOUNT + f"/api/v1/tasks/{entry}", cookie=blake_cookie) as response:
            stored = json.load(response)
        self.assertEqual(stored["task"]["record_kind"], "knowledge")
        self.assertEqual(stored["brief"], "Review the verified outcome.")
        event, = io_action(origin, "task-activity", cookie=cookie, query={"id": entry, "limit": 1})["items"]
        self.assertEqual(event["actor"], expected_actor)

    async def verify_source_references(self, owner, reviewer, origin, cookie, blake_cookie):
        tool = "taskboard_link_reference"
        ticket = "T-1"
        slack_url = "https://fixture.slack.com/archives/C0FIXTURE/p1700000000000000?thread_ts=1700000000.000000"
        slack_dm = "https://app.slack.com/client/T0FIXTURE/D0FIXTURE"
        slack_native = "slack://channel?team=T0FIXTURE&id=D0FIXTURE"
        pd_url = "https://fixture.pagerduty.com/incidents/EXAMPLE"
        expected = {}
        row_keys = {}
        for url, label, icon in (
            (slack_url, "Slack · Escalation thread", "slack"),
            (slack_dm, "Slack · Fictional direct message", "slack"),
            (slack_native, "Slack · Fictional deep link", "slack"),
            (pd_url, "PagerDuty · Synthetic incident", "link"),
            (slack_url, "Slack · Resolved escalation", "slack"),
        ):
            result = await owner.call_tool(tool, {"ticket": ticket, "label": label, "url": url})
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(result.structured_content["receipt"], f"{ticket} linked to {label}.")
            expected[url] = {"label": label, "url": url, "unavailable": False, "icon": icon}
            detail = await owner.call_tool("taskboard_ticket", {"ticket": ticket})
            self.assertFalse(detail.is_error, detail.content)
            sources = detail.structured_content["sources"]
            displayed = [
                {field: value for field, value in source.items() if field not in ("removal_key", "row_key")}
                for source in sources
            ]
            self.assertCountEqual(displayed, expected.values())
            for source in sources:
                self.assertRegex(source["removal_key"], r"^[0-9a-f]{64}$")
                self.assertRegex(source["row_key"], r"^[0-9a-f]{64}$")
                self.assertEqual(source["row_key"], row_keys.setdefault(source["url"], source["row_key"]))
            self.assertEqual(sources, io_action(origin, "task", cookie=cookie, query={"id": ticket})["sources"])

        selected = next(source for source in sources if source["url"] == pd_url)
        remove = {"ticket": ticket, "removal_key": selected["removal_key"]}
        receipt = await owner.call_tool("taskboard_remove_ticket_link", remove)
        self.assertFalse(receipt.is_error, receipt.content)
        self.assertIs(receipt.structured_content["removed"], True)
        remaining = io_action(origin, "task", cookie=cookie, query={"id": ticket})["sources"]
        self.assertCountEqual([source["url"] for source in remaining], [url for url in expected if url != pd_url])

        io_action(origin, "save-goal", cookie=cookie, data={"kind": "standing", "summary": "Protected source fixture"})
        goal = io_action(origin, "my-goals", cookie=cookie)["standing_goal"]["ticket"]
        before = io_action(origin, "task", cookie=blake_cookie, query={"id": goal})["sources"]
        payload = {"id": goal, "label": "Unapproved edit", "url": slack_url}
        with self.assertRaises(HTTPError) as rejected:
            io_action(origin, "link-reference", cookie=blake_cookie, data=payload)
        with rejected.exception as response:
            self.assertEqual(response.code, 409)
        denied = await reviewer.call_tool(tool, {"ticket": goal, "label": payload["label"], "url": slack_url})
        self.assertTrue(denied.is_error, denied.content)
        self.assertIn("is owned by", denied.content[0].text)
        self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": goal})["sources"], before)

    async def verify_saved_project_fields(self, owner, reviewer, python, origin, cookie, environment):
        def action(name, data=None, **query):
            return io_action(origin, name, cookie=cookie, data=data, query=query)

        async def compare(tool, name, query, **params):
            expected = action(name, **query)
            result = await owner.call_tool(tool, params)
            self.assertFalse(result.is_error, result.content)
            actual = result.structured_content
            if name == "recurring-show":
                for report in (actual, expected):
                    self.assertEqual(datetime.fromisoformat(report["as_of"]).utcoffset(), timedelta(0))
                self.assertEqual({key: value for key, value in actual.items() if key != "as_of"},
                                 {key: value for key, value in expected.items() if key != "as_of"})
            else:
                self.assertEqual(actual, expected)
            return expected

        project = {"project": "COURSE"}
        first = "2099-01-05T18:30:00Z"
        recurrence = action("recurring-add", {**project, "title": "Check the next sample", "key": "sample-check",
                                              "step": "Read the signed sample.", "cadence_hours": 24, "next_at": first})
        schedule = recurrence["receipt"].split()[0]
        definition = await compare("taskboard_recurring_schedule", "recurring-show", {"id": schedule}, schedule=schedule)
        self.assertEqual((definition["step"], definition["first_at"], definition["next_at"]),
                         ("Read the signed sample.", first, first))
        shown = json.loads(cli_success(python, ROOT, environment, "recurring-show", schedule))
        self.assertEqual(shown["step"], definition["step"])
        browser = read_json(origin, MOUNT + "/api/v1/schedules/" + schedule, cookie=cookie, query=project)
        self.assertEqual(browser["schedule"]["step"], definition["step"])
        self.assertTrue((await reviewer.call_tool("taskboard_recurring_schedule", {"schedule": schedule})).is_error)

        actor = action("context")["actor"]["id"]
        action("maintenance-update", {**project, "owner": actor, "cadence_hours": 24, "next_at": first,
                                      "members": json.dumps([actor]), "state": "active"})
        maintenance = await compare("taskboard_maintenance_schedule", "maintenance-show", project, **project)
        self.assertEqual(maintenance["schedule"]["members"], [actor])
        self.assertTrue((await reviewer.call_tool("taskboard_maintenance_schedule", project)).is_error)

        action("save-goal", {**project, "kind": "standing", "summary": "Improve fixture readback"})
        standing = action("my-goals", **project)["standing_goal"]["ticket"]
        action("set-goal-review-time", {"id": standing, "time": "09:15"})
        goals = await compare("taskboard_goals", "my-goals", project, **project)
        self.assertEqual(goals["review_times"], {standing: "09:15"})
        self.assertEqual(goals["review_schedules"][standing]["state"], "active")
        paused = await owner.call_tool("taskboard_goal_reminder", {"ticket": standing, "change": "pause"})
        self.assertFalse(paused.is_error, paused.content)
        saved = await compare("taskboard_goals", "my-goals", project, **project)
        self.assertEqual(saved["review_schedules"][standing]["state"], "paused")
        resumed = await owner.call_tool("taskboard_goal_reminder", {"ticket": standing, "change": "resume"})
        self.assertFalse(resumed.is_error, resumed.content)
        timed = await owner.call_tool("taskboard_goal_reminder", {
            "ticket": standing, "change": "set-once", "at": "2099-11-25T09:00:00-08:00",
        })
        self.assertFalse(timed.is_error, timed.content)
        self.assertEqual(action("task", id=standing)["task"]["reminder"],
                         {"kind": "exact", "at": "2099-11-25T17:00:00Z"})
        cleared = await owner.call_tool("taskboard_goal_reminder", {"ticket": standing, "change": "clear-once"})
        self.assertFalse(cleared.is_error, cleared.content)
        self.assertIsNone(action("task", id=standing)["task"]["reminder"])
        self.assertEqual(action("my-goals", **project)["review_times"][standing], "09:15")
        opted = await owner.call_tool("taskboard_save_standing_goal", {
            **project, "summary": "Improve fixture readback", "keep_exploring": True,
            "stopping_criterion": "Two fictional receipts checked",
        })
        self.assertFalse(opted.is_error, opted.content)
        saved = await compare("taskboard_goals", "my-goals", project, **project)
        self.assertEqual(saved["standing_goal"]["stopping_criterion"], "Two fictional receipts checked")
        action("advance-task", {"id": standing, "transition": "start", "note": "Review the first fixture receipt."})
        continued = await owner.call_tool("taskboard_standing_pass", {
            "ticket": standing, "note": "One receipt matched.",
        })
        self.assertFalse(continued.is_error, continued.content)
        parked = await owner.call_tool("taskboard_standing_pass", {
            "ticket": standing, "note": "Both fictional receipts matched.", "criterion_met": True,
        })
        self.assertFalse(parked.is_error, parked.content)
        self.assertEqual(action("task", id=standing)["task"]["state"], "parked")

        start_at = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(microsecond=0).isoformat()
        interval = await owner.call_tool("taskboard_goal_reminder", {
            "ticket": standing, "change": "enable", "cadence_hours": 6, "next_at": start_at,
        })
        self.assertFalse(interval.is_error, interval.content)
        cadence = action("my-goals", **project)["review_schedules"][standing]
        self.assertEqual((cadence["cadence"], cadence["cadence_hours"]), ("interval", 6))
        offered = action("my-goal-occurrences", **project)["items"]
        review, = [item for item in offered if item["ticket"] == standing and item["kind"] == "review"]
        completed = {"ticket": standing, "occurrence_key": review["key"], "note": "Checked this scheduled slot."}
        first_receipt = await owner.call_tool("taskboard_complete_goal_occurrence", {
            **completed, "force_without_assessment": True, "force_without_assessment_reason": "This fixture verifies the incomplete Review path.",
        })
        second_receipt = await owner.call_tool("taskboard_complete_goal_occurrence", completed)
        self.assertFalse(first_receipt.is_error, first_receipt.content)
        self.assertEqual(first_receipt.structured_content, second_receipt.structured_content)

        cli_success(python, ROOT, environment, "wake-subscribe", "owned-ready", "--project", "COURSE")
        subs = await compare("taskboard_wake_subscriptions", "my-wake-subscriptions", project, **project)
        self.assertEqual(subs["subscriptions"], ["owned-ready"])
        subscription_tool = "taskboard_set_wake_subscription"
        for enabled, expected in ((False, []), (True, ["owned-ready"]), (True, ["owned-ready"])):
            changed = await owner.call_tool(subscription_tool, {**project, "event_type": "owned-ready", "enabled": enabled})
            self.assertFalse(changed.is_error, changed.content)
            subs = await compare("taskboard_wake_subscriptions", "my-wake-subscriptions", project, **project)
            self.assertEqual(changed.structured_content["subscriptions"], expected)
            self.assertEqual(subs["subscriptions"], expected)
        denied = await owner.call_tool(subscription_tool, {**project, "event_type": "goal-occurrences", "enabled": True})
        self.assertTrue(denied.is_error, denied.content)
        self.assertEqual(action("my-wake-subscriptions", **project)["subscriptions"], ["owned-ready"])
        original = await reviewer.call_tool("taskboard_wake_subscriptions", {})
        self.assertFalse(original.is_error, original.content)
        enabled = await owner.call_tool(subscription_tool, {"event_type": "goal-occurrences", "enabled": True})
        self.assertFalse(enabled.is_error, enabled.content)
        default = await compare("taskboard_wake_subscriptions", "my-wake-subscriptions", {})
        self.assertEqual(default["project"], "T")
        self.assertIn("goal-occurrences", default["subscriptions"])
        self.assertEqual(enabled.structured_content["subscriptions"], default["subscriptions"])
        reader = await reviewer.call_tool("taskboard_wake_subscriptions", {})
        self.assertFalse(reader.is_error, reader.content)
        self.assertEqual(reader.structured_content, original.structured_content)

        entry = action("create-knowledge", {**project, "title": "Fixture index", "brief": "Collect readbacks."})["id"]
        action("knowledge-assign", {"id": entry, "dri": actor})
        action("knowledge-place", {"id": entry, "area": "Readback", "index": "true"})
        areas = await compare("taskboard_knowledge_areas", "knowledge-areas", project, **project)
        self.assertTrue(areas["areas"])
        sweep = await compare("taskboard_knowledge_sweep", "knowledge-sweep", {**project, "scope": "assigned", "limit": 20},
                              **project, scope="assigned")
        self.assertEqual([item["key"] for item in sweep["items"]], [entry])

    async def verify_workflow(self, owner, reviewer, python, origin, cookie, environment, blake):
        async def value(client, name, **params):
            result = await client.call_tool(name, params)
            self.assertFalse(result.is_error, result.content)
            return result.structured_content

        tools = {tool.name: tool for tool in (await owner.list_tools()).tools}
        self.assertEqual(set(tools), {
            "taskboard_context", "taskboard_queue", "taskboard_reviews", "taskboard_ticket", "taskboard_search_tickets",
            "taskboard_search_results", "taskboard_search_result", "taskboard_tagged_tickets",
            "taskboard_next", "taskboard_goal_occurrences", "taskboard_set_ticket_watch", "taskboard_watched_activity",
            "taskboard_save_relationship", "taskboard_remove_relationship",
            "taskboard_link_reference", "taskboard_remove_ticket_link", "taskboard_my_activity",
            "taskboard_ready_wake_history", "taskboard_due_ticket_reminders", "taskboard_readiness",
            "taskboard_start", "taskboard_update", "taskboard_wait", "taskboard_resume", "taskboard_done",
            "taskboard_close",
            "taskboard_propose_wait", "taskboard_wait_verification", "taskboard_record_wait_verdict",
            "taskboard_confirm_blocker", "taskboard_confirm_external_wait",
            "taskboard_reopen", "taskboard_create_project", "taskboard_move_ticket",
            "taskboard_reassign", "taskboard_unassign", "taskboard_transfer",
            "taskboard_assign_human", "taskboard_decision_delivery", "taskboard_raise_attention",
            "taskboard_requested_asks", "taskboard_sent_requests", "taskboard_edit_fyi", "taskboard_cancel_attention",
            "taskboard_cue_pauses", "taskboard_set_cue_pause", "taskboard_fyi_revisions",
            "taskboard_resolve_ask", "taskboard_resolve_question",
            "taskboard_activity", "taskboard_create_ticket", "taskboard_edit_ticket", "taskboard_log",
            "taskboard_set_priority", "taskboard_set_ticket_field", "taskboard_set_ticket_tag",
            "taskboard_edit_checklist", "taskboard_set_ticket_reminder", "taskboard_record_decision",
            "taskboard_park", "taskboard_unpark",
            "taskboard_projects", "taskboard_field_guidance", "taskboard_project_watcher_config",
            "taskboard_project_extension_health", "taskboard_reports_summary", "taskboard_dependency_edges",
            "taskboard_project_resources", "taskboard_resource_history",
            "taskboard_stats_runtime_coverage",
            "taskboard_dri_postboard", "taskboard_dri_postboard_history", "taskboard_save_dri_postboard",
            "taskboard_raft_channel", "taskboard_set_raft_channel",
            "taskboard_checkpoint", "taskboard_backfill_activity", "taskboard_delete_activity",
            "taskboard_recurring_schedule", "taskboard_maintenance_schedule", "taskboard_goals", "taskboard_wake_subscriptions",
            "taskboard_set_wake_subscription",
            "taskboard_update_maintenance_schedule",
            "taskboard_create_recurring_schedule", "taskboard_enable_ticket_recurrence",
            "taskboard_recurring_schedules", "taskboard_resume_ticket_recurrence", "taskboard_disable_ticket_recurrence",
            "taskboard_set_recurring_schedule_state", "taskboard_complete_recurring_review",
            "taskboard_goal_reminder", "taskboard_complete_goal_occurrence",
            "taskboard_goal_outcome", "taskboard_goal_reviews", "taskboard_change_goal_work",
            "taskboard_transfer_goal_owner",
            "taskboard_change_ticket_goal",
            "taskboard_start_goal_run", "taskboard_complete_goal_run", "taskboard_save_goal_schedule",
            "taskboard_save_goal_work_setup",
            "taskboard_knowledge_areas", "taskboard_knowledge_sweep", "taskboard_knowledge_assign",
            "taskboard_knowledge_stage", "taskboard_knowledge_archive",
            "taskboard_knowledge_reconcile", "taskboard_worker_checkpoint", "taskboard_set_worker_checkpoint",
            "taskboard_knowledge_stage_review", "taskboard_knowledge_stage_withdraw",
            "taskboard_start_worker", "taskboard_report_worker", "taskboard_collect_worker", "taskboard_stop_worker",
            "taskboard_project_access", "taskboard_set_project_access", "taskboard_agent_usage", "taskboard_api_usage",
            "taskboard_delegate", "taskboard_manual_review", "taskboard_ask_agent",
            "taskboard_save_standing_goal", "taskboard_standing_pass",
            "taskboard_attachment_list", "taskboard_attachment_upload", "taskboard_attachment_read",
            "taskboard_attachment_remove",
        })
        self.assertEqual(tools["taskboard_start"].input_schema["required"], ["ticket", "note"])
        self.assertTrue(tools["taskboard_queue"].annotations.read_only_hint)
        self.assertFalse(tools["taskboard_done"].annotations.idempotent_hint)
        self.assertEqual((await value(owner, "taskboard_context"))["actor"]["name"], "Avery")
        self.assertEqual((await value(reviewer, "taskboard_context"))["actor"]["id"], blake["id"])

        queue_query = {"project": "T", "limit": 1, "state": "ready", "order": "priority"}
        taskboard = await value(owner, "taskboard_queue", project="T", limit=1)
        http_queue = io_action(origin, "my-queue", cookie=cookie, query=queue_query)
        # Separate first-page requests capture their own Ready ranking time.
        cursor = taskboard.pop("next_cursor")
        http_cursor = http_queue.pop("next_cursor")
        self.assertIsInstance(cursor, str)
        self.assertIsInstance(http_cursor, str)
        self.assertEqual(taskboard, http_queue)
        self.assertEqual([row["key"] for row in taskboard["items"]], ["T-2"])
        page_two = await value(owner, "taskboard_queue", project="T", limit=1, before=http_cursor)
        self.assertEqual(page_two, io_action(origin, "my-queue", cookie=cookie, query={**queue_query, "before": cursor}))
        self.assertEqual([row["key"] for row in page_two["items"]], ["T-1"])
        by_recency = await value(owner, "taskboard_queue", project="T", state=None, limit=1)
        self.assertIsInstance(by_recency["next_cursor"], int)
        older = await value(owner, "taskboard_queue", project="T", state=None, limit=1, before=by_recency["next_cursor"])
        self.assertEqual({row["key"] for row in by_recency["items"] + older["items"]}, {"T-1", "T-2"})
        course = await value(owner, "taskboard_queue", project="COURSE")
        self.assertEqual([row["key"] for row in course["items"]], ["COURSE-1"])
        self.assertIn("COURSE-1", cli_success(python, ROOT, environment, "next", "--project", "COURSE"))
        self.assertEqual((await value(reviewer, "taskboard_queue", project="COURSE"))["items"], [])

        rejected = await reviewer.call_tool("taskboard_start", {"ticket": "T-2", "note": "Wrong owner."})
        self.assertTrue(rejected.is_error)
        self.assertIn("write rejected", rejected.content[0].text)
        started = await value(owner, "taskboard_start", ticket="T-2", note="Compare the fixture.")
        self.assertEqual(started["receipt"], "T-2 · Started")
        self.assertIn("--eta", started["next_step"])
        for ticket in ("T-2", "T-1"):
            planned = {"model": "fixture-plan", "runtime": "fixture-coordinator"} if ticket == "T-1" else {}
            await value(owner, "taskboard_delegate", ticket=ticket, role="review",
                        worker=blake["id"], brief="Verify the fixture.", **planned)
        assigned = await value(reviewer, "taskboard_reviews", project="T", limit=1)
        self.assertEqual([row["task_key"] for row in assigned["items"]], ["T-1"])
        run = f"W-{assigned['items'][0]['id']}"
        checkpoint = await value(reviewer, "taskboard_worker_checkpoint", run=run)
        self.assertIsNone(checkpoint["checkpoint"])
        self.assertEqual(checkpoint, await value(owner, "taskboard_worker_checkpoint", run=run))
        self.assertIsInstance(assigned["next_cursor"], int)
        earlier = await value(reviewer, "taskboard_reviews", project="T", limit=1, before=assigned["next_cursor"])
        self.assertEqual([row["task_key"] for row in earlier["items"]], ["T-2"])
        self.assertEqual((await value(reviewer, "taskboard_reviews", project="COURSE"))["items"], [])
        session_url = "https://harness.example.test/sessions/fictional-52"
        launched = await value(owner, "taskboard_start_worker", run=run, handle="fixture-checkpoint",
                               runtime="fixture-worker-harness", session_id="fictional-52", session_url=session_url)
        self.assertEqual(launched["receipt"], f"{run} · Running · T-1")
        set_checkpoint = "taskboard_set_worker_checkpoint"
        at = "2099-01-06T18:30:00Z"
        timed = await value(reviewer, set_checkpoint, run=run, mode="at", at=at)
        self.assertEqual((timed["checkpoint"]["mode"], timed["checkpoint"]["at"]), ("at", at))
        self.assertEqual(timed, await value(reviewer, set_checkpoint, run=run, mode="at", at=at))
        report = await value(owner, set_checkpoint, run=run, mode="report")
        self.assertEqual(report["checkpoint"]["mode"], "report")
        denied = await reviewer.call_tool(set_checkpoint, {"run": run, "mode": "clear"})
        self.assertTrue(denied.is_error, denied.content)
        self.assertIn("The ticket owner manages the report checkpoint", denied.content[0].text)
        saved = io_action(origin, "worker-check-show", cookie=cookie, query={"run": run})
        self.assertEqual(saved["checkpoint"], report["checkpoint"])
        self.assertIn("report", cli_success(python, ROOT, environment, "worker-check", run, "--show"))
        self.assertIsNone((await value(owner, set_checkpoint, run=run, mode="clear"))["checkpoint"])
        self.assertIsNone((await value(reviewer, "taskboard_worker_checkpoint", run=run))["checkpoint"])

        report_params = {"run": run, "note": "The fixture matched.", "result": "completed",
                         "url": "https://example.test/worker-proof", "label": "Worker proof",
                         "model": "fixture-worker-model"}
        denied = await owner.call_tool("taskboard_report_worker", report_params)
        self.assertTrue(denied.is_error, denied.content)
        self.assertIn("Only", denied.content[0].text)
        reported = await value(reviewer, "taskboard_report_worker", **report_params)
        self.assertEqual(reported["receipt"], f"{run} · Reported · T-1")
        note = "Applied the verified result."
        denied = await reviewer.call_tool("taskboard_collect_worker", {"run": run, "note": note})
        self.assertTrue(denied.is_error, denied.content)
        collected = await value(owner, "taskboard_collect_worker", run=run, note=note)
        self.assertEqual(collected["receipt"], f"{run} · Collected · T-1")
        repeated = await owner.call_tool("taskboard_collect_worker", {"run": run, "note": note})
        self.assertTrue(repeated.is_error, repeated.content)
        self.assertIn("in status collected", repeated.content[0].text)
        detail = io_action(origin, "task", cookie=cookie, query={"id": "T-1"})
        saved_run, = detail["workers"]
        self.assertEqual((saved_run["handle"], saved_run["result"], saved_run["report"], saved_run["disposition"]),
                         ("fixture-checkpoint", "completed", report_params["note"], note))
        for field, expected in {
            "planned_model": "fixture-plan", "planned_runtime": "fixture-coordinator",
            "model": "fixture-worker-model", "runtime": "fixture-worker-harness",
            "session_id": "fictional-52", "session_url": session_url,
        }.items():
            self.assertEqual(saved_run[field], expected)
        self.assertEqual((await value(owner, "taskboard_ticket", ticket="T-1"))["workers"], detail["workers"])
        self.assertEqual((await value(reviewer, "taskboard_ticket", ticket="T-1"))["workers"], detail["workers"])
        self.assertEqual(json.loads(cli_success(python, ROOT, environment, "show", "T-1", "--json"))["workers"],
                         detail["workers"])
        self.assertIn("Recorded · fixture-worker-model · fixture-worker-harness",
                      cli_success(python, ROOT, environment, "workers", "T-1"))
        activity = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-1"})["items"]
        report_event, = [row for row in activity if row["context"].get("worker_report_id") == saved_run["id"]]
        self.assertEqual(report_event["actor"], blake["id"])
        self.assertEqual(report_event["links"][0]["url"], report_params["url"])
        self.assertNotIn(session_url, json.dumps(activity))

        spare = f"W-{earlier['items'][0]['id']}"
        stopped = await value(owner, "taskboard_stop_worker", run=spare, note="The spare run is no longer needed.")
        self.assertEqual(stopped["receipt"], f"{spare} · Stopped · T-2")
        saved_spare, = io_action(origin, "task", cookie=cookie, query={"id": "T-2"})["workers"]
        self.assertEqual((saved_spare["status"], saved_spare["disposition"]),
                         ("stopped", "The spare run is no longer needed."))
        self.assertIsNone(saved_spare["planned_model"])
        self.assertIsNone(saved_spare["runtime"])
        updated = await value(owner, "taskboard_update", ticket="T-2", note="Readback passed.")
        self.assertEqual(updated["receipt"], "T-2 · Progress")
        self.assertIn("--eta", updated["next_step"])
        estimate = {"ticket": "T-2", "note": "Estimate the remaining work.", "eta": "2099-01-06T10:30:00-08:00"}
        denied = await reviewer.call_tool("taskboard_update", estimate)
        self.assertTrue(denied.is_error, denied.content)
        self.assertIn("belongs to another owner", denied.content[0].text)
        conflicting = await owner.call_tool("taskboard_update", {**estimate, "clear_eta": True})
        self.assertTrue(conflicting.is_error, conflicting.content)
        self.assertIn("Set or clear the estimated completion time", conflicting.content[0].text)
        self.assertIsNone((await value(owner, "taskboard_ticket", ticket="T-2"))["task"]["eta"])
        await value(owner, "taskboard_update", **estimate)
        stored = "2099-01-06T18:30:00Z"
        self.assertEqual(io_action(origin, "task", cookie=cookie, query={"id": "T-2"})["task"]["eta"], stored)
        self.assertEqual((await value(owner, "taskboard_ticket", ticket="T-2"))["task"]["eta"], stored)
        await value(owner, "taskboard_update", ticket="T-2", note="Clear the estimate.", clear_eta=True)
        self.assertIsNone(io_action(origin, "task", cookie=cookie, query={"id": "T-2"})["task"]["eta"])
        done = await value(owner, "taskboard_done", ticket="T-2", note="The fixture passed.", details="Fixture proof.")
        self.assertEqual(done["receipt"], "T-2 · Completed")
        self.assertIn("Inbox", done["next_step"])
        details = await value(owner, "taskboard_ticket", ticket="T-2")
        self.assertEqual(details, io_action(origin, "task", cookie=cookie, query={"id": "T-2"}))
        self.assertEqual(details["task"]["state"], "done")
        self.assertIn("T-2 · Done", cli_success(python, ROOT, environment, "show", "T-2"))
        self.assertEqual((await value(owner, "taskboard_ticket", ticket="COURSE-1"))["task"]["state"], "ready")

        reopen = {"ticket": "T-2", "reason": "Check the corrected fixture."}
        warning = await reviewer.call_tool("taskboard_reopen", reopen)
        self.assertTrue(warning.is_error)
        self.assertIn("force_reason", warning.content[0].text)
        peer_reason = "The expected fixture was corrected."
        reopened = await value(reviewer, "taskboard_reopen", **reopen, force=True, force_reason=peer_reason)
        self.assertEqual(reopened["receipt"], "T-2 · Reopened")
        task = (await value(owner, "taskboard_ticket", ticket="T-2"))["task"]
        self.assertEqual((task["state"], task["dri"]), ("ready", details["task"]["dri"]))
        event, = io_action(origin, "task-activity", cookie=cookie, query={"id": "T-2", "limit": 1})["items"]
        self.assertEqual(event["actor"], blake["id"])
        self.assertEqual(event["context"]["transition_override"]["reason"], peer_reason)


if __name__ == "__main__":
    unittest.main()
