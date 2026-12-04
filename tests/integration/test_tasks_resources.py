"""Signed resource claim contract exercised against the SQLite and PostgreSQL ledgers."""

from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
import sqlite3
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import UUID

from taskboard_server.inbox_batch import BatchMember
import tasks_core as ledger
import tasks_projects as projects
import tasks_resources as resources
import tasks_ring1 as ring1
import tasks_storage as storage
import tasks_wake_members as members
import test_tasks_service as fixture


def replay_resource_claims(test, board, make_app, open_board):
    now = "2030-04-01T12:00:00Z"
    test.enterContext(patch("tasks_core.timestamp", side_effect=lambda: now))
    app = make_app()
    manager, manager_id = board.login(app, "Avery")
    member, member_id = board.login(app, "Blake")
    outsider, _ = board.login(app, "Sam")
    with closing(open_board()) as connection, storage.write(connection):
        projects.register(connection, "LAB", "Resource fixture", manager_id)
        ring1.mark_private(connection, "LAB", [manager_id, member_id])
        projects.set_owner(connection, "T", manager_id, True)

    def ticket(project):
        return board.action(manager, "create-task", {
            "title": "Fictional equipment check", "step": "Read the conditions.", "project": project,
        })["receipt"].split()[0]

    lab_ticket, public_ticket = ticket("LAB"), ticket("T")
    browser = "/api/v1/projects/LAB/resources"
    definition = {"title": "Shared test bench", "conditions": "Confirm the bench is clear.", "max_minutes": 5}
    lookup = {"project": "LAB", "key": "bench"}
    anonymous = app.test_client()
    board.call(anonymous, browser, status=404)
    board.call(anonymous, browser + "/bench/history", status=404)
    board.call(outsider, browser, status=404)
    board.action(outsider, "project-resources", query_string={"project": "LAB"}, status=404)
    board.action(outsider, "resource-history", query_string=lookup, status=404)
    board.action(member, "define-resource", {**lookup, **definition}, status=403)

    def signed_write(client, name, action, payload):
        request_body = board.scratch / "resource-request.json"
        request_body.write_text(json.dumps(payload), encoding="utf-8")
        manifest = board.call(client, "/.well-known/raft-agent-manifest.json").json["actions"]
        with (
            patch.dict(os.environ, {"SLOCK_CURRENT_AGENT_ID": board.provider.people[name]["sub"],
                                    "TASKBOARD_URL": fixture.ORIGIN + fixture.BASE}),
            patch("taskboard_cli.shared.SharedBoard.action_manifest", return_value=manifest),
        ):
            status, output, error = board.shared_cli(
                client, "api", f"/api/v1/raft/{action}", "--method", "POST", "--data-file", str(request_body),
            )
        test.assertEqual((status, error), (0, ""))
        result = json.loads(output)
        test.assertTrue(result["receipt"])
        return result

    defined = signed_write(manager, "Avery", "define-resource", {**lookup, **definition})
    test.assertEqual(board.call(manager, browser + "/bench", method="PUT", json=definition).json, defined)
    test.assertTrue(board.call(manager, browser).json["can_define"])
    listing = board.call(member, browser).json
    test.assertEqual(listing, board.action(member, "project-resources", query_string={"project": "LAB"}))
    test.assertEqual(listing["as_of"], now)
    test.assertFalse(listing["can_define"])
    test.assertTrue(listing["items"][0]["can_claim"])

    def request_key(value):
        return str(UUID(int=value))

    claim = {"request_key": request_key(1), "minutes": 5, "checked_conditions": True, "ticket": lab_ticket}
    public_lookup = {"project": "T", "key": "bench"}
    board.action(manager, "define-resource", {**public_lookup, **definition})
    board.action(manager, "claim-resource", {**public_lookup, **claim}, status=409)
    board.action(outsider, "claim-resource", {**public_lookup, **claim}, status=404)
    board.action(outsider, "claim-resource", {**public_lookup, **claim, "ticket": "LAB-99999"}, status=404)
    public_item, = board.action(outsider, "project-resources", query_string={"project": "T"})["items"]
    test.assertIsNone(public_item["claim"])
    public_path = "/api/v1/projects/T/resources"
    public_listing = board.call(anonymous, public_path).json
    public_read, = public_listing["items"]
    test.assertEqual(public_read["title"], definition["title"])
    test.assertFalse(public_listing["can_define"])
    test.assertFalse(public_read["can_claim"])
    test.assertFalse(public_read["can_enqueue"])
    test.assertEqual(board.call(anonymous, public_path + "/bench/history").json["items"], [])
    board.call(anonymous, public_path + "/bench", method="PUT", json=definition, status=401)
    board.call(anonymous, public_path + "/bench/claim", method="POST", json=claim, status=401)
    for mismatch, status in (
        ({"checked_conditions": False}, 400), ({"minutes": 6}, 409), ({"ticket": "LAB-99999"}, 404),
        ({"ticket": public_ticket}, 409), ({"pr_url": "https://github.com/example/fixture/pull/1"}, 400),
    ):
        board.action(member, "claim-resource", {**lookup, **claim, **mismatch}, status=status)
    claimed = signed_write(member, "Blake", "claim-resource", {**lookup, **claim})
    test.assertEqual(board.call(member, browser + "/bench/claim", method="POST", json=claim).json, claimed)
    test.assertEqual(board.action(member, "claim-resource", {**lookup, **claim}), claimed)
    test.assertEqual(claimed["claim"]["holder"], {"id": member_id, "name": "Blake"})
    test.assertEqual(claimed["claim"]["url"], f"{fixture.ORIGIN}{fixture.BASE}/tickets/{lab_ticket}")
    identifier = claimed["claim"]["claim_id"]
    test.assertEqual(UUID(identifier).version, 4)
    test.assertFalse(board.call(manager, browser).json["items"][0]["can_release"])
    test.assertTrue(board.call(member, browser).json["items"][0]["can_renew"])
    board.action(member, "claim-resource", {**lookup, **claim, "minutes": 4}, status=409)
    board.action(manager, "claim-resource", {**lookup, **claim, "request_key": request_key(2)}, status=409)

    now = "2030-04-01T12:01:00Z"
    renew = {**lookup, "request_key": request_key(3), "claim_id": identifier, "revision": 1, "minutes": 5}
    board.action(manager, "renew-resource", renew, status=403)
    renewed = signed_write(member, "Blake", "renew-resource", renew)
    test.assertEqual(renewed["claim"]["claim_id"], identifier)
    test.assertEqual(renewed["claim"]["revision"], 2)
    test.assertEqual(renewed["claim"]["expires_at"], "2030-04-01T12:06:00Z")
    test.assertEqual(board.action(member, "renew-resource", renew), renewed)
    active_history = board.call(manager, browser + "/bench/history").json
    test.assertEqual((active_history["as_of"], active_history["claim"]), (now, renewed["claim"]))
    release = {**lookup, "request_key": request_key(4), "claim_id": identifier, "revision": 1}
    board.action(member, "release-resource", release, status=409)

    now = "2030-04-01T12:05:59Z"
    before_expiry = board.action(member, "project-resources", query_string={"project": "LAB"})
    test.assertEqual(before_expiry["as_of"], now)
    test.assertEqual(before_expiry["items"][0]["claim"], renewed["claim"])

    revision = board.call(member, "/api/v1/revision").json
    now = renewed["claim"]["expires_at"]
    at_expiry = board.action(member, "project-resources", query_string={"project": "LAB"})
    test.assertEqual(at_expiry["as_of"], now)
    test.assertEqual(board.call(member, browser).json, at_expiry)
    test.assertEqual(board.call(member, "/api/v1/revision").json, revision)
    board.action(member, "renew-resource", {**renew, "request_key": request_key(5), "revision": 2}, status=409)
    item, = at_expiry["items"]
    test.assertIsNone(item["claim"])
    test.assertTrue(item["can_claim"])
    test.assertFalse(item["can_renew"])
    first_page = board.call(member, browser + "/bench/history", query_string={"limit": 1}).json
    expiry, = first_page["items"]
    test.assertEqual((expiry["event_id"], expiry["action"], expiry["at"], expiry["actor"]),
                     (3, "expire", now, None))
    test.assertEqual(expiry["claim"], renewed["claim"])
    test.assertEqual(first_page["next_cursor"], expiry["event_id"])
    older = board.action(member, "resource-history", query_string={**lookup, "before": expiry["event_id"]})
    test.assertEqual([row["action"] for row in older["items"]], ["renew", "claim"])
    test.assertNotIn("as_of", older)
    test.assertNotIn("claim", older)

    # Rebuild the app and its signed sessions against the same database without altering the claim records.
    app = make_app()
    manager, _ = board.login(app, "Avery")
    member, _ = board.login(app, "Blake")
    test.assertEqual(board.call(member, browser + "/bench/history", query_string={"limit": 1}).json, first_page)
    replacement = {**lookup, "request_key": request_key(6), "minutes": 2, "checked_conditions": "true",
                   "pr_url": "https://github.com/Example/Fixture/pull/1"}
    fresh = board.action(manager, "claim-resource", replacement)
    test.assertNotEqual(fresh["claim"]["claim_id"], identifier)
    test.assertEqual(fresh["claim"]["url"], "https://github.com/example/fixture/pull/1")
    test.assertIsNone(fresh["claim"]["ticket"])
    test.assertEqual(board.action(member, "claim-resource", {**lookup, **claim}), claimed)
    test.assertEqual(board.call(member, browser).json["items"][0]["claim"], fresh["claim"])
    board.action(member, "release-resource", {**release, "revision": 2}, status=409)
    release = {**lookup, "request_key": request_key(7), "claim_id": fresh["claim"]["claim_id"], "revision": 1}
    now = "2030-04-01T12:06:30Z"
    released = signed_write(manager, "Avery", "release-resource", release)
    test.assertIsNone(released["claim"])
    test.assertEqual(board.action(manager, "release-resource", release), released)
    released_history = board.call(manager, browser + "/bench/history").json
    test.assertEqual((released_history["as_of"], released_history["claim"]), (now, None))
    history = released_history["items"]
    test.assertEqual([row["action"] for row in history], ["release", "claim", "expire", "renew", "claim"])
    test.assertEqual(history[0]["at"], now)
    test.assertEqual(history[2], expiry)

    race_lookup = {"project": "LAB", "key": "race"}
    board.action(manager, "define-resource", {**race_lookup, **definition})
    barrier = Barrier(2, timeout=3)

    def contend(pair):
        index, client = pair
        payload = {**claim, "request_key": request_key(8 + index)}
        barrier.wait()
        response = client.post(
            fixture.BASE + browser + "/race/claim", base_url=fixture.ORIGIN,
            headers={fixture.PORTAL_HEADER: fixture.PORTAL_FIXTURE}, json=payload,
        )
        return response.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        test.assertEqual(sorted(pool.map(contend, enumerate((manager, member)))), [200, 409])
    race_history = board.action(manager, "resource-history", query_string=race_lookup)["items"]
    test.assertEqual([row["action"] for row in race_history], ["claim"])


class ResourceClaimsTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()

    def test_signed_resource_claims(self):
        board = self.board

        def make_app():
            board.provider = fixture.FixtureRaft()
            return board.app(portal_reader=True)

        replay_resource_claims(self, board, make_app, board.connect)

    def test_signed_weighted_resources(self):
        board = self.board
        replay_weighted_resources(self, board, lambda: board.app(portal_reader=True),
                                  board.connect)

    def test_weighted_upgrade_preserves_single_slot(self):
        board = self.board

        def make_app():
            board.provider = fixture.FixtureRaft()
            return board.app(portal_reader=True)

        replay_weighted_upgrade(self, board, make_app, board.connect)


def restore_single_slot_schema(db):
    for table in ("project_resource_events", "project_resource_queue"):
        relation = f" ON {table}" if isinstance(db, storage.Postgres) else ""
        db.execute(f"DROP TRIGGER {table}_require_weighted_units{relation}")
    db.execute("DROP TABLE project_resource_reservations")
    db.execute("ALTER TABLE project_resource_queue DROP COLUMN units")
    for name in ("capacity", "per_dri_cap", "release_policy"):
        db.execute(f"ALTER TABLE project_resources DROP COLUMN {name}")


def replay_weighted_upgrade(test, board, make_app, open_board):
    test.enterContext(patch("tasks_core.timestamp", return_value="2030-04-01T12:00:00Z"))
    app = make_app()
    manager, manager_id = board.login(app, "Avery")
    with closing(open_board()) as db, storage.write(db):
        projects.set_owner(db, "T", manager_id, True)
    scope = {"project": "T", "key": "legacy"}
    definition = {**scope, "title": "Single fixture slot", "conditions": "Verify.", "max_minutes": 5}
    board.action(manager, "define-resource", definition)
    payload = {**scope, "request_key": str(UUID(int=1)), "minutes": 2, "checked_conditions": True,
               "pr_url": "https://github.com/example/fixture/pull/1"}
    receipt = board.action(manager, "claim-resource", payload)
    expected = board.action(manager, "project-resources", query_string={"project": "T"})
    # Recreate the pre-capacity schema while retaining the real current claim and event.
    with closing(open_board()) as db, storage.write(db):
        restore_single_slot_schema(db)
    manager, _ = board.login(make_app(), "Avery")
    test.assertEqual(board.action(manager, "project-resources", query_string={"project": "T"}), expected)
    test.assertEqual(board.action(manager, "claim-resource", payload), receipt)
    weighted = {**definition, "capacity": 4}
    board.action(manager, "define-resource", weighted, status=409)
    board.action(manager, "release-resource", {
        **scope, "request_key": str(UUID(int=2)), "claim_id": receipt["claim"]["claim_id"], "revision": 1,
    })
    result = board.action(manager, "define-resource", weighted)
    test.assertEqual((result["capacity"], result["claims"]), (4, []))
    test.assertEqual(board.action(manager, "claim-resource", payload), receipt)
    claimed = board.action(manager, "claim-resource", {**payload, "request_key": str(UUID(int=3)), "units": 3})
    test.assertEqual(claimed["claim"]["units"], 3)


def replay_single_slot_operator_tick(test, board, app, open_board, operator_tick):
    now = "2030-04-01T12:00:00Z"
    test.enterContext(patch("tasks_core.timestamp", side_effect=lambda: now))
    manager, manager_id = board.login(app, "Avery")
    member, member_id = board.login(app, "Blake")
    with closing(open_board()) as db, storage.write(db):
        projects.register(db, "LAB", "Operator resource fixture", manager_id)
        ring1.mark_private(db, "LAB", [manager_id, member_id])
    scope = {"project": "LAB", "key": "legacy"}
    board.action(manager, "define-resource", {
        **scope, "title": "Single test slot", "conditions": "Confirm the slot is clear.", "max_minutes": 5,
    })

    def request(client, number, minutes):
        ticket = board.action(client, "create-task", {
            "project": "LAB", "title": "Use the legacy slot", "step": "Check the exact handoff.",
        })["receipt"].split()[0]
        return {"ticket": ticket, "request_key": str(UUID(int=number)), "minutes": minutes, "checked_conditions": True}

    def enqueue(client, request):
        return board.action(client, "enqueue-resource", {**scope, **request})["queue"]

    def strip_capacity():
        with closing(open_board()) as db, storage.write(db):
            restore_single_slot_schema(db)

    def resource():
        return board.action(manager, "project-resources", query_string={"project": "LAB"})["items"][0]

    claim = board.action(manager, "claim-resource", {**scope, **request(manager, 1, 1)})["claim"]
    first, next_request = request(member, 2, 2), request(member, 3, 2)
    waiting = enqueue(member, first)
    next_waiting = enqueue(member, next_request)
    expected_early = resource()
    strip_capacity()
    test.assertNotIn("resource_grants", json.loads(operator_tick(now, "--deferrals-only")))
    test.assertEqual(resource(), expected_early)

    strip_capacity()
    now = claim["expires_at"]
    grant, = json.loads(operator_tick(now))["resource_grants"]
    test.assertEqual(grant["queue_id"], waiting["id"])
    first_grant = enqueue(member, first)
    test.assertEqual((first_grant["state"], first_grant["ready_event_id"]), ("granted", grant["ready_event_id"]))
    test.assertEqual(first_grant["claim"]["claimed_at"], now)
    test.assertNotIn("units", first_grant["claim"])
    test.assertEqual([entry["id"] for entry in resource()["queue"]], [next_waiting["id"]])
    test.assertNotIn("resource_grants", json.loads(operator_tick(now)))

    # Do not restart the prepared web app. Each ordinary write sees the old schema again.
    strip_capacity()
    start = {"id": first["ticket"], "transition": "start", "note": "Use the exact grant."}
    now = first_grant["claim"]["expires_at"]
    denied = board.action(member, "advance-task", start, status=409)
    test.assertIn("resource claim has ended", denied["error"])
    with closing(open_board()) as db:
        test.assertFalse(storage.has_table(db, "project_resource_reservations"))
    now = first_grant["claim"]["claimed_at"]
    board.action(member, "advance-task", start)
    test.assertEqual(resource()["claim"], first_grant["claim"])
    strip_capacity()
    now = "2030-04-01T12:01:10Z"
    board.action(member, "advance-task", {"id": first["ticket"], "transition": "done", "note": "Release the slot."})
    successor_grant = enqueue(member, next_request)
    test.assertEqual((successor_grant["state"], successor_grant["claim"]["claimed_at"]), ("granted", now))
    test.assertEqual(resource()["claim"], successor_grant["claim"])
    test.assertNotIn("capacity", resource())
    history = board.action(manager, "resource-history", query_string=scope)["items"]
    test.assertEqual([(item["event_id"], item["action"]) for item in history],
                     [(5, "claim"), (4, "release"), (3, "claim"), (2, "expire"), (1, "claim")])


def replay_weighted_resources(test, board, make_app, open_board):
    now = "2030-04-01T12:00:00Z"
    test.enterContext(patch("tasks_core.timestamp", side_effect=lambda: now))
    app = make_app()
    manager, manager_id = board.login(app, "Avery")
    member, member_id = board.login(app, "Blake")
    third, third_id = board.login(app, "Sam")
    with closing(open_board()) as db, storage.write(db):
        projects.register(db, "LAB", "Weighted fixture", manager_id)
        ring1.mark_private(db, "LAB", [manager_id, member_id, third_id])
    path = "/api/v1/projects/LAB/resources"
    definition = {"title": "Shared budget", "conditions": "Check the workspace.", "max_minutes": 5,
                  "capacity": 6, "per_dri_cap": 4}

    def action(client, operation, key, status=200, **fields):
        return board.action(client, operation, {"project": "LAB", "key": key, **fields}, status=status)

    def request(number, units, minutes=5):
        return {"request_key": str(UUID(int=number)), "units": units, "minutes": minutes, "checked_conditions": True}

    def fence(claim, number):
        return {"request_key": str(UUID(int=number)), "claim_id": claim["claim_id"], "revision": claim["revision"]}

    def listing(client, key):
        return next(row for row in board.call(client, path).json["items"] if row["key"] == key)

    def history(client, key, **fields):
        return board.action(client, "resource-history", query_string={"project": "LAB", "key": key, **fields})

    def create(client):
        return board.action(client, "create-task", {"project": "LAB", "title": "Scoped fixture", "step": "Sample."})[
            "receipt"
        ].split()[0]

    def transition(client, ticket, action_name, status=200, **fields):
        return board.action(client, "advance-task", {"id": ticket, "transition": action_name, "note": "Verify.", **fields},
                            status=status)

    board.call(app.test_client(), path, status=404)
    action(member, "define-resource", "budget", status=403, **definition)
    action(manager, "define-resource", "budget", status=409, **{**definition, "per_dri_cap": 7})
    expected = action(manager, "define-resource", "budget", **definition, release_policy="expiry_only")
    test.assertEqual((expected["used_units"], expected["available_units"], expected["per_dri_cap"]), (0, 6, 4))
    test.assertEqual((expected["claim"], expected["claims"], expected["next_expiry_at"]), (None, [], None))
    first_ticket = create(manager)
    first_data = {**request(1, 4, minutes=3), "ticket": first_ticket}
    first = action(manager, "claim-resource", "budget", **first_data)
    transition(manager, first_ticket, "start")
    transition(manager, first_ticket, "done")
    test.assertEqual(listing(manager, "budget")["my_used_units"], 4)
    action(manager, "claim-resource", "budget", status=409, **request(2, 1))
    action(manager, "claim-resource", "budget", status=400, **request(2, 0))
    action(member, "claim-resource", "budget", **request(3, 2))
    action(third, "claim-resource", "budget", status=409, **request(4, 1))
    test.assertEqual(action(manager, "claim-resource", "budget", **first_data), first)
    action(manager, "claim-resource", "budget", status=409, **{**first_data, "units": 3})
    action(manager, "release-resource", "budget", status=409, **fence(first["claim"], 5))

    # A predecessor omits units in both its event and waiting row writes.
    with closing(open_board()) as db:
        if isinstance(db, storage.Postgres):
            from psycopg.errors import CheckViolation
            rejected = CheckViolation
        else:
            rejected = sqlite3.IntegrityError
        error = "Weighted resources require a compatible Taskboard server."
        legacy_holder = {key: value for key, value in first["claim"].items() if key != "units"}
        with test.assertRaisesRegex(rejected, error), storage.write(db):
            db.execute("""
                INSERT INTO project_resource_events (project, resource_key, event_id, action, at, holder)
                SELECT project, resource_key, last_event + 1, 'claim', ?, ?
                FROM project_resources WHERE project = 'LAB' AND resource_key = 'budget'
            """, (now, json.dumps(legacy_holder)))
        with test.assertRaisesRegex(rejected, error), storage.write(db):
            db.execute("""
                INSERT INTO project_resource_queue
                  (project, resource_key, owner, ticket_id, request_key, minutes, enqueued_at,
                   prior_event_id, wait_event_id, state, requires_roster)
                SELECT 'LAB', 'budget', ?, task_id, ?, 1, ?, id, id, 'waiting', 0
                FROM events WHERE task_id = ? ORDER BY id LIMIT 1
            """, (manager_id, str(UUID(int=500)), now, projects.resolve(db, first_ticket)))
    active = listing(manager, "budget")
    test.assertEqual((active["used_units"], active["my_available_units"], active["next_expiry_at"]),
                     (6, 0, first["claim"]["expires_at"]))
    test.assertFalse(active["can_release"])

    # The first ticket waits even once a later, smaller request could fit.
    first_wait, second_wait = create(manager), create(member)
    action(manager, "enqueue-resource", "budget", status=409, ticket=first_wait, **request(6, 5))
    waiting_a = action(manager, "enqueue-resource", "budget", ticket=first_wait, **request(7, 4, minutes=2))["queue"]
    waiting_b = action(member, "enqueue-resource", "budget", ticket=second_wait, **request(8, 1))["queue"]
    test.assertEqual((waiting_a["state"], waiting_b["state"], waiting_a["units"]), ("waiting", "waiting", 4))
    now = first["claim"]["expires_at"]
    test.assertEqual(now, "2030-04-01T12:03:00Z")
    action(third, "claim-resource", "budget", status=409, **request(9, 1))
    expired = history(manager, "budget", limit=1)["items"][0]
    test.assertEqual((expired["action"], expired["claim"]), ("expire", first["claim"]))
    with closing(open_board()) as db, storage.write(db):
        grants = resources.advance_due(db, now, "LAB")
    test.assertEqual([grant["queue_id"] for grant in grants], [waiting_a["id"]])
    test.assertEqual(history(manager, "budget")["items"][1], expired)
    granted_a = action(manager, "enqueue-resource", "budget", ticket=first_wait, **request(7, 4, minutes=2))["queue"]
    test.assertEqual(granted_a["ready_event_id"], grants[0]["ready_event_id"])

    with closing(open_board()) as db, storage.write(db):
        task = ledger.get_work_task(db, projects.resolve(db, first_wait))
        event = granted_a["ready_event_id"]
        envelope = "taskboard-inbox-" + "a" * 64
        batch = BatchMember("ready", first_wait, f"ready:{event}", task["id"], event, task["at"])
        members.record(db, recipient=manager_id, envelope=envelope, members=[batch], acceptance="accepted", at=now)
    wake = members.member_id(envelope, 0)
    board.action(manager, "open-ready-wake", {"wake_member": wake})
    picked_up = transition(manager, first_wait, "start", wake_member=wake)
    test.assertEqual(transition(manager, first_wait, "start", wake_member=wake), picked_up)
    transition(manager, first_wait, "done")
    test.assertEqual(listing(manager, "budget")["my_used_units"], 4)
    now = granted_a["claim"]["expires_at"]
    with closing(open_board()) as db, storage.write(db):
        grants = resources.advance_due(db, now, "LAB")
    test.assertEqual([grant["queue_id"] for grant in grants], [waiting_b["id"]])

    action(manager, "define-resource", "explicit", **definition)
    direct_data = request(10, 4, minutes=2)
    direct = action(manager, "claim-resource", "explicit", **direct_data)
    waiting = create(member)
    waiting_data = {"ticket": waiting, **request(11, 3)}
    test.assertEqual(action(member, "enqueue-resource", "explicit", **waiting_data)["queue"]["state"], "waiting")
    now = "2030-04-01T12:06:00Z"
    action(manager, "renew-resource", "explicit", status=409, minutes=5, **fence(direct["claim"], 12))
    renewed = action(manager, "renew-resource", "explicit", minutes=4, **fence(direct["claim"], 12))["claim"]
    test.assertEqual((renewed["expires_at"], renewed["revision"], renewed["units"]), ("2030-04-01T12:10:00Z", 2, 4))
    test.assertEqual(action(manager, "claim-resource", "explicit", **direct_data), direct)
    action(member, "release-resource", "explicit", status=403, **fence(renewed, 13))
    ended = action(manager, "release-resource", "explicit", **fence(renewed, 13))
    test.assertEqual(action(manager, "release-resource", "explicit", **fence(renewed, 13)), ended)
    granted = action(member, "enqueue-resource", "explicit", **waiting_data)["queue"]
    test.assertEqual((granted["state"], granted["claim"]["units"]), ("granted", 3))
    test.assertEqual(listing(manager, "explicit")["available_units"], 3)
    now = granted["claim"]["expires_at"]
    transition(member, waiting, "start", status=409)

    action(manager, "define-resource", "race", **definition)
    barrier = Barrier(2)

    def contend(item):
        client, number = item
        barrier.wait(timeout=5)
        return client.post(fixture.BASE + path + "/race/claim", base_url=fixture.ORIGIN,
                           headers={fixture.PORTAL_HEADER: fixture.PORTAL_FIXTURE},
                           json=request(number, 4)).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        test.assertEqual(sorted(pool.map(contend, ((manager, 14), (member, 15)))), [200, 409])
    test.assertEqual(listing(manager, "race")["available_units"], 2)


def replay_resource_queue(test, board, make_app, open_board):
    now = "2030-04-01T12:00:00Z"
    test.enterContext(patch("tasks_core.timestamp", side_effect=lambda: now))
    app = make_app()
    manager, manager_id = board.login(app, "Avery")
    member, member_id = board.login(app, "Blake")
    outsider, _ = board.login(app, "Sam")
    with closing(open_board()) as connection, storage.write(connection):
        projects.register(connection, "LAB", "Queue fixture", manager_id)
        ring1.mark_private(connection, "LAB", [manager_id, member_id])
    scope = {"project": "LAB", "key": "bench"}
    browser = "/api/v1/projects/LAB/resources"
    board.action(manager, "define-resource", {
        **scope, "title": "Shared bench", "conditions": "Confirm the bench is clear.", "max_minutes": 5,
    })

    def create(client):
        return board.action(client, "create-task", {
            "project": "LAB", "title": "Check fixture equipment", "step": "Verify the fixture.",
        })["receipt"].split()[0]

    def transition(client, ticket, action, **fields):
        return board.action(client, "advance-task", {
            "id": ticket, "transition": action, "note": "Check the result.", **fields,
        })

    def request(ticket, number, minutes=5):
        return {"ticket": ticket, "request_key": str(UUID(int=number)), "minutes": minutes, "checked_conditions": True}

    def enqueue(client, data, status=200):
        return board.action(client, "enqueue-resource", {**scope, **data}, status=status).get("queue")

    def resource(client=manager):
        return next(item for item in board.call(client, browser).json["items"] if item["key"] == scope["key"])

    def state(ticket):
        return board.action(manager, "task", query_string={"id": ticket})["task"]["state"]

    def released_payload(claim, number):
        return {**scope, "claim_id": claim["claim_id"], "revision": claim["revision"],
                "request_key": str(UUID(int=number))}

    def offer(client, owner, ticket, grant, marker):
        with closing(open_board()) as db, storage.write(db):
            task = ledger.get_work_task(db, projects.resolve(db, ticket))
            source = grant["ready_event_id"]
            envelope = "taskboard-inbox-" + marker * 64
            receipt = BatchMember("ready", ticket, f"ready:{source}", task["id"], source, task["at"])
            members.record(db, recipient=owner, envelope=envelope, members=[receipt], acceptance="accepted", at=now)
        reference = members.member_id(envelope, 0)
        board.action(client, "open-ready-wake", {"wake_member": reference})
        return reference

    def rejected_start(client, ticket, reference):
        for fields in ({}, {"wake_member": reference}):
            board.action(client, "advance-task", {
                "id": ticket, "transition": "start", "note": "Try the ended grant.", **fields,
            }, status=409)
        test.assertEqual(state(ticket), "ready")
        with closing(open_board()) as db:
            task_id = projects.resolve(db, ticket)
            test.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE task_id = ? AND action = 'start'",
                                        (task_id,)).fetchone()[0], 0)

    direct = create(manager)
    first, canceled, second, fourth = (create(member) for _ in range(4))
    third = create(manager)
    direct_claim = board.action(manager, "claim-resource", {**scope, **request(direct, 1)})["claim"]
    transition(manager, direct, "start")
    transition(manager, direct, "done")
    test.assertEqual(resource()["claim"], direct_claim)
    transition(member, canceled, "start")

    board.action(outsider, "enqueue-resource", {**scope, **request(first, 2)}, status=404)
    enqueue(manager, request(first, 2), status=403)
    enqueue(member, request(first, 2, minutes=6), status=409)
    one = enqueue(member, request(first, 2))
    removed = enqueue(member, request(canceled, 3))
    two = enqueue(member, request(second, 4, minutes=2))
    test.assertEqual(enqueue(member, request(first, 2)), one)
    enqueue(member, request(first, 2, minutes=4), status=409)
    test.assertEqual(state(first), "waiting")
    test.assertFalse(board.action(member, "my-next", query_string={"project": "LAB"}).get("wait_review"))
    board.action(member, "advance-task", {
        "id": first, "transition": "resume", "note": "Try to resume ahead of the grant.",
    }, status=409)
    shown = resource(member)
    test.assertEqual([item["id"] for item in shown["queue"]], [one["id"], removed["id"], two["id"]])
    test.assertTrue(all(item["can_cancel"] for item in shown["queue"]))
    test.assertTrue(all(not item["can_cancel"] for item in resource()["queue"]))
    cancel = {**scope, "queue_id": removed["id"]}
    board.action(manager, "cancel-resource-queue", cancel, status=403)
    result = board.call(member, f"{browser}/bench/cancel", method="POST", json={"queue_id": removed["id"]}).json
    test.assertEqual(board.action(member, "cancel-resource-queue", cancel), result)
    test.assertEqual((result["queue"]["state"], state(canceled)), ("canceled", "in_progress"))

    now = "2030-04-01T12:01:00Z"
    direct_release = released_payload(direct_claim, 5)
    released = board.action(manager, "release-resource", direct_release)
    test.assertIsNone(released["claim"])
    test.assertEqual(released["released_claim"], direct_claim)
    test.assertEqual(board.action(manager, "release-resource", direct_release), released)
    board.action(manager, "release-resource", released_payload(direct_claim, 6), status=409)
    first_grant = enqueue(member, request(first, 2))
    test.assertEqual((first_grant["state"], first_grant["claim"]["claimed_at"], first_grant["claim"]["expires_at"]),
                     ("granted", now, "2030-04-01T12:06:00Z"))
    test.assertEqual((state(first), state(second)), ("ready", "waiting"))
    test.assertEqual([item["id"] for item in resource()["queue"]], [two["id"]])

    now = "2030-04-01T12:02:00Z"
    test.assertFalse(resource(member)["can_renew"])
    board.action(member, "renew-resource", {**released_payload(first_grant["claim"], 11), "minutes": 5}, status=409)
    test.assertEqual(resource(member)["claim"], first_grant["claim"])
    spare = {**scope, "key": "spare"}
    board.action(manager, "define-resource", {
        **spare, "title": "Spare bench", "conditions": "Confirm the bench is clear.", "max_minutes": 5,
    })
    board.action(member, "enqueue-resource", {**spare, **request(first, 12)}, status=409)
    test.assertEqual(enqueue(member, request(first, 2)), first_grant)
    test.assertEqual(state(first), "ready")
    transition(member, first, "start")
    transition(member, first, "done")
    second_grant = enqueue(member, request(second, 4, minutes=2))
    test.assertEqual((second_grant["claim"]["claimed_at"], second_grant["claim"]["expires_at"]),
                     (now, "2030-04-01T12:04:00Z"))
    test.assertEqual(second_grant["claim"], resource()["claim"])
    three = enqueue(manager, request(third, 7))
    now = "2030-04-01T12:03:00Z"
    transition(member, second, "park", review_after="2030-04-02")
    third_grant = enqueue(manager, request(third, 7))
    test.assertEqual(third_grant["claim"]["claimed_at"], now)
    third_offer = offer(manager, manager_id, third, third_grant, "3")
    unrelated = create(manager)
    inbox = board.action(manager, "my-next", query_string={"project": "LAB"})
    test.assertIn(third, {item["key"] for item in inbox["ranked_items"]})
    four = enqueue(member, request(fourth, 8))
    test.assertEqual(state(fourth), "waiting")

    app = make_app()
    manager, _ = board.login(app, "Avery")
    member, _ = board.login(app, "Blake")
    now = third_grant["claim"]["expires_at"]
    board.action(member, "claim-resource", {**scope, **request(fourth, 9)}, status=409)
    tick = board.action(manager, "recurring-tick", {"project": "LAB"})
    grant, = tick["resource_grants"]
    test.assertEqual(grant["queue_id"], four["id"])
    test.assertNotIn("resource_grants", board.action(manager, "recurring-tick", {"project": "LAB"}))
    fourth_grant = enqueue(member, request(fourth, 8))
    test.assertEqual((fourth_grant["ready_event_id"], fourth_grant["claim"]["claimed_at"]),
                     (grant["ready_event_id"], now))
    test.assertEqual(fourth_grant["claim"], resource(manager)["claim"])
    rejected_start(manager, third, third_offer)
    board.action(manager, "open-ready-wake", {"wake_member": third_offer}, status=409)
    inbox = board.action(manager, "my-next", query_string={"project": "LAB"})
    test.assertEqual(inbox["work"]["key"], unrelated)
    test.assertNotIn(third, {item["key"] for item in inbox["ranked_items"]})
    wake = board.action(manager, "my-inbox-wake", query_string={"project": "LAB"})
    test.assertEqual(wake["work"]["key"], unrelated)
    board.action(manager, "renew-resource", {
        **released_payload(third_grant["claim"], 10), "minutes": 5,
    }, status=409)

    with closing(open_board()) as connection:
        for receipt in (first_grant, second_grant, third_grant, fourth_grant):
            event = connection.execute("SELECT * FROM events WHERE id = ?", (receipt["ready_event_id"],)).fetchone()
            test.assertEqual((event["action"], event["state"], event["actor"]), ("unpark", "ready", "Taskboard"))
            claim = json.loads(event["context"])["resource_claim"]
            test.assertEqual((claim["queue_id"], claim["claim_id"], claim["expires_at"]),
                             (receipt["id"], receipt["claim"]["claim_id"], receipt["claim"]["expires_at"]))
            test.assertIsNone(connection.execute(
                "SELECT 1 FROM wake_log WHERE source_event_id = ?", (event["id"],),
            ).fetchone())
        test.assertEqual([item["action"] for item in connection.execute(
            "SELECT action FROM project_resource_events WHERE project = 'LAB' ORDER BY event_id",
        )], ["claim", "release", "claim", "release", "claim", "release", "claim", "expire", "claim"])
    test.assertEqual(three["id"], third_grant["id"])
    fourth_offer = offer(member, member_id, fourth, fourth_grant, "4")
    board.action(member, "release-resource", released_payload(fourth_grant["claim"], 13))
    rejected_start(member, fourth, fourth_offer)
    next_grant = enqueue(member, request(fourth, 14))
    test.assertNotEqual(next_grant["claim"]["claim_id"], fourth_grant["claim"]["claim_id"])
    board.action(member, "advance-task", {
        "id": fourth, "transition": "start", "note": "Try an older Ready offer.", "wake_member": fourth_offer,
    }, status=409)
    next_offer = offer(member, member_id, fourth, next_grant, "5")
    receipt = transition(member, fourth, "start", wake_member=next_offer)
    board.action(member, "release-resource", released_payload(next_grant["claim"], 15))
    test.assertEqual(transition(member, fourth, "start", wake_member=next_offer)["start_event_id"],
                     receipt["start_event_id"])


class ResourceQueueTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()

    def test_signed_queue_lifecycle(self):
        board = self.board

        def make_app():
            board.provider = fixture.FixtureRaft()
            return board.app(portal_reader=True)

        replay_resource_queue(self, board, make_app, board.connect)

    def test_single_slot_operator_tick_and_ticket_writes_without_web_upgrade(self):
        board = self.board

        def operator_tick(at, *options):
            output, errors = StringIO(), StringIO()
            with board.operator_args() as args, redirect_stdout(output), redirect_stderr(errors):
                result = fixture.tasks_main([*args, "recurring-tick", "--as-of", at, *options])
            self.assertEqual(result, 0, errors.getvalue())
            return output.getvalue()

        replay_single_slot_operator_tick(self, board, board.app(portal_reader=True), board.connect, operator_tick)

    def test_operator_tick_preserves_roster_gate_and_records_exact_ready_outbox(self):
        board = self.board
        roster = {board.provider.people[name]["sub"]: name for name in ("Avery", "Blake")}
        now = "2030-04-01T12:00:00Z"
        self.enterContext(patch("tasks_core.timestamp", side_effect=lambda: now))
        app = board.app(portal_reader=True, project_roster=roster)
        manager, manager_id = board.login(app, "Avery")
        member, member_id = board.login(app, "Blake")
        with closing(board.connect()) as db, storage.write(db):
            projects.set_owner(db, "T", manager_id, True)
        scope = {"project": "T", "key": "bench"}
        board.action(manager, "define-resource", {
            **scope, "title": "Shared bench", "conditions": "Confirm the bench is clear.", "max_minutes": 5,
        })
        board.action(member, "set-wake-subscription", {"project": "T", "event_type": "owned-ready", "enabled": "true"})
        tickets = [board.action(client, "create-task", {
            "title": "Check the exact outbox", "step": "Verify the result.",
        })["receipt"].split()[0] for client in (manager, member)]
        claim = board.action(manager, "claim-resource", {
            **scope, "ticket": tickets[0], "request_key": str(UUID(int=1)), "minutes": 1, "checked_conditions": True,
        })["claim"]
        waiting = board.action(member, "enqueue-resource", {
            **scope, "ticket": tickets[1], "request_key": str(UUID(int=2)), "minutes": 2, "checked_conditions": True,
        })["queue"]
        now = claim["expires_at"]
        args = Namespace(command="recurring-tick", as_of=now, deferrals_only=True, by=None)
        with closing(board.connect()) as db:
            with patch.dict(os.environ, {"TASKS_PROJECT_ROSTER": ""}):
                self.assertNotIn("resource_grants", json.loads(ledger.save_task(db, None, args, [])))
            pending = board.call(member, "/api/v1/projects/T/resources").json["items"][0]
            self.assertEqual((pending["claim"], pending["queue"][0]["id"]), (None, waiting["id"]))
            with patch.dict(os.environ, {"TASKS_PROJECT_ROSTER": json.dumps(roster)}):
                result = json.loads(ledger.save_task(db, None, args, []))
                self.assertNotIn("resource_grants", json.loads(ledger.save_task(db, None, args, [])))
            grant, = result["resource_grants"]
            wake = db.execute("SELECT recipient, acceptance FROM wake_log WHERE source_event_id = ?",
                              (grant["ready_event_id"],)).fetchone()
            self.assertEqual(tuple(wake), (member_id, "pending"))
        work = board.action(member, "my-inbox-wake", query_string={"project": "T"})["work"]
        self.assertEqual((work["key"], work["source_event"]), (tickets[1], grant["ready_event_id"]))
        free = {**scope, "key": "free"}
        board.action(manager, "define-resource", {
            **free, "title": "Free bench", "conditions": "Confirm the bench is clear.", "max_minutes": 5,
        })
        immediate = {**free, "ticket": tickets[0], "request_key": str(UUID(int=3)), "minutes": 1,
                     "checked_conditions": True}
        granted = board.action(manager, "enqueue-resource", immediate)["queue"]
        self.assertEqual((granted["state"], granted["claim"]["claimed_at"]), ("granted", now))
        self.assertEqual(board.action(manager, "enqueue-resource", immediate)["queue"], granted)
