"""Check a mounted Taskboard against a disposable HTTPS OpenID Connect issuer."""

from argparse import Namespace
from contextlib import closing
from hashlib import sha256
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
import os
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4
from base64 import urlsafe_b64encode
import unittest
from unittest.mock import patch

from flask import Flask, redirect, request
from PIL import Image
from werkzeug.serving import WSGIRequestHandler, make_server

import tasks_browser_push as push
from postgres_fixture import disposable_schema
from raft_sessions import PrivateSessionStore
from tasks_core import create_task_record
from tasks_projects import for_task, register
from tasks_ring1 import mark_private
from tasks_service import create_app, set_oidc_member, set_oidc_member_on
from tasks_storage import Postgres, open_sqlite, write
from tasks_oidc import configuration


ORIGIN = "https://board.example.test"
PUBLIC = ORIGIN + "/tasks"
CLIENT = "synthetic-board"
PORTAL = {"X-Portal-Upstream-Token": "synthetic-portal-fixture"}
BROWSER_PUSH = "/api/v1/notifications/browser-push"
REQUESTS = "/api/v1/notifications/requests"


class Quiet(WSGIRequestHandler):
    def log_request(self, code="-", size="-"):
        pass


class Issuer:
    def __init__(self, directory):
        from joserfc.jwk import RSAKey
        from joserfc.jwt import encode

        self.sign = encode
        self.key = RSAKey.generate_key(auto_kid=True)
        self.other_key = RSAKey.generate_key()
        self.pending = {}
        self.subject = "fixture-one"
        self.name = "Same Name"
        self.claims = {}
        self.invalid_signature = False
        self.include_id_token = True
        self.metadata_issuer = None
        self.photos = {}
        self.photo_requests = []

        directory = Path(directory)
        cert = self.certificate = directory / "issuer.pem"
        private = directory / "tls.key"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
             "-addext", "subjectAltName=DNS:localhost", "-keyout", private, "-out", cert],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=15,
        )
        app = Flask(__name__)
        self.server = make_server("127.0.0.1", 0, app, ssl_context=(cert, private), request_handler=Quiet)
        self.origin = f"https://localhost:{self.server.server_port}"
        self.url = self.origin + "/provider"
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.callback = PUBLIC + "/auth/callback"
        app.add_url_rule("/provider/.well-known/openid-configuration", view_func=self.metadata)
        app.add_url_rule("/provider/auth", view_func=self.authorize)
        app.add_url_rule("/provider/token", view_func=self.token, methods=["POST"])
        app.add_url_rule("/provider/jwks", view_func=self.jwks)
        app.add_url_rule("/photos/<name>", view_func=self.photo)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def metadata(self):
        return {"issuer": self.metadata_issuer or self.url, "authorization_endpoint": self.url + "/auth",
                "token_endpoint": self.url + "/token", "jwks_uri": self.url + "/jwks",
                "id_token_signing_alg_values_supported": ["RS256"]}

    def jwks(self):
        return {"keys": [self.key.as_dict()]}

    def photo(self, name):
        self.photo_requests.append((name, request.headers.get("Authorization"), request.headers.get("Cookie")))
        if name == "redirect.png":
            return redirect(self.origin + "/photos/member.png")
        return self.photos.get(name, (b"", 503))

    def issue_code(self, query):
        assert query["client_id"] == CLIENT
        assert query["redirect_uri"] == self.callback
        assert query["code_challenge_method"] == "S256"
        assert len(query["code_challenge"]) == 43 and query["nonce"] and query["state"]
        code = uuid4().hex
        self.pending[code] = query
        return code

    def authorize(self):
        query = request.args.to_dict()
        code = self.issue_code(query)
        return redirect(self.callback + "?" + urlencode({"code": code, "state": query["state"], "iss": self.url}))

    def token(self):
        flow = self.pending.pop(request.form.get("code"), None)
        verifier = request.form.get("code_verifier", "")
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        auth = request.authorization
        if (flow is None or request.form.get("redirect_uri") != self.callback or challenge != flow["code_challenge"]
                or not auth or (auth.username, auth.password) != (CLIENT, "synthetic-only")):
            return {"error": "invalid_grant"}, 400
        claims = {"sub": self.subject, "iss": self.url, "aud": CLIENT, "nonce": flow["nonce"],
                  "iat": int(time()) - 1, "exp": int(time()) + 240, "name": self.name, **self.claims}
        signature = self.other_key if self.invalid_signature else self.key
        result = {"access_token": "synthetic-and-unstored", "token_type": "Bearer"}
        if self.include_id_token:
            result["id_token"] = self.sign({"alg": "RS256", "kid": self.key.kid}, claims, signature)
        else:
            result["userinfo"] = claims
        return result


@unittest.skipUnless(find_spec("joserfc") and find_spec("authlib"), "Install the optional OIDC extra.")
class OIDCTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None
    dsn = None

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.provider = Issuer(self.root)
        self.addCleanup(self.provider.close)
        self.enterContext(patch.dict(os.environ, {
            "REQUESTS_CA_BUNDLE": str(self.provider.certificate),
            "SSL_CERT_FILE": str(self.provider.certificate),
        }))
        if self.postgres_dsn:
            self.dsn = disposable_schema(self.postgres_dsn, self.addCleanup)
        self.database = None if self.dsn else self.root / "tasks.sqlite3"
        self.settings = {"issuer": self.provider.url, "client_id": CLIENT, "client_secret": "synthetic-only",
                         "session_dir": self.root / "sessions"}
        if self.dsn:
            private = disposable_schema(self.postgres_dsn, self.addCleanup)
            self.sessions = PrivateSessionStore(lambda: closing(Postgres(private)))
            self.sessions.initialize()
            self.settings["session_dir"] = self.sessions
        self.app = self.board()
        self.one = self.member("fixture-one")
        self.two = self.member("fixture-two")

    def board(self, **options):
        options.setdefault("initial_project", ("T", "Taskboard"))
        return create_app(
            self.database, postgres_dsn=self.dsn, public_url=PUBLIC,
            portal_upstream_token=PORTAL["X-Portal-Upstream-Token"], oidc_config=self.settings, **options,
        )

    def connect(self):
        return Postgres(self.dsn) if self.dsn else open_sqlite(self.database)

    def member(self, subject, *, issuer=None, **options):
        issuer = issuer or self.provider.url
        options = {"admitted": True, **options}
        if self.dsn:
            with closing(self.connect()) as db:
                return set_oidc_member_on(db, issuer, subject, **options)
        return set_oidc_member(self.database, issuer, subject, **options)

    def call(self, client, path, expected=200, **options):
        response = client.open("/tasks" + path, base_url=ORIGIN, headers={**PORTAL, **options.pop("headers", {})},
                               **options)
        self.assertEqual(response.status_code, expected, response.get_data()[:180])
        return response

    def start(self, client, fragment="#task-1"):
        response = self.call(client, "/auth/login", 302, query_string={"fragment": fragment})
        parsed = urlsplit(response.location)
        self.assertEqual(parsed.path, "/provider/auth")
        return {name: fields[0] for name, fields in parse_qs(parsed.query).items()}

    def test_login_preserves_project_and_activity_filter(self):
        client = self.app.test_client()
        fragment = "#activity?detail=all&project=LAB"
        response = self.call(client, "/auth/login", 302, query_string={"fragment": fragment})
        parameters = {name: fields[0] for name, fields in parse_qs(urlsplit(response.location).query).items()}
        callback = self.call(client, "/auth/callback", 302, query_string={
            "code": self.provider.issue_code(parameters), "state": parameters["state"], "iss": self.provider.url,
        })
        self.assertEqual(callback.location, PUBLIC + "/" + fragment)

    def sign_in(self, client, *, status=302, state=None, fragment="#task-1"):
        query = self.start(client, fragment)
        response = self.call(client, "/auth/callback", status, query_string={
            "code": self.provider.issue_code(query), "state": state or query["state"], "iss": self.provider.url,
        })
        if status == 302:
            self.assertEqual(response.location, PUBLIC + "/" + fragment)
        return response

    def actor(self, client):
        return self.call(client, "/api/v1/session").json["actor"]

    def seed_task(self, owner):
        with closing(self.connect()) as db, write(db):
            create_task_record(db, Namespace(
                title="Synthetic work", dri=owner, brief="", project="T", by=owner, step="Review fixture.",
            ), [])

    def test_members_are_required_by_all_ledger_apis_and_bind_by_subject(self):
        visitor = self.app.test_client()
        self.assertEqual(self.call(visitor, "/api/v1/session").json,
                         {"actor": None, "sign_in_available": True, "sign_in_provider": "oidc"})
        self.assertNotIn("viewer_revision", self.call(visitor, "/api/v1/session?revision=true").json)
        self.call(visitor, "/healthz")
        for path in ("/api/v1/overview", "/api/v1/tasks", "/api/v1/stats", "/api/v1/revision",
                     "/api/v1/reports", "/api/v1/assignees", "/api/v1/notifications/inbox",
                     "/api/v1/knowledge", "/api/v1/knowledge/areas"):
            self.call(visitor, path, 401)
        self.provider.subject = "unknown"
        self.sign_in(visitor, status=403)
        self.assertIsNone(self.actor(visitor))
        self.provider.subject = "fixture-one"
        self.sign_in(visitor)
        self.assertEqual((self.actor(visitor)["id"], self.actor(visitor)["name"]), (self.one, "Same Name"))
        self.assertEqual(self.call(visitor, "/api/v1/session?revision=true").json["viewer_revision"],
                         self.call(visitor, "/api/v1/revision?viewer=true").json["viewer_revision"])
        self.call(visitor, "/api/v1/tasks")
        self.call(visitor, "/api/v1/raft/context", 404)
        self.provider.subject = "fixture-two"
        second = self.app.test_client()
        self.sign_in(second)
        self.assertEqual((self.actor(second)["id"], self.actor(second)["name"]), (self.two, "Same Name"))
        self.assertNotEqual(self.one, self.two)
        self.provider.subject = "fixture-one"
        self.provider.name = "New Name"
        self.sign_in(visitor)
        self.assertEqual((self.actor(visitor)["id"], self.actor(visitor)["name"]), (self.one, "New Name"))
        if self.dsn:
            with self.sessions.connection() as db:
                self.assertEqual([r[0] for r in db.execute("SELECT DISTINCT token FROM private_sessions")], [""])
        else:
            with closing(sqlite3.connect(self.root / "sessions" / "oidc-sessions.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT DISTINCT token FROM sessions").fetchall(), [("",)])
        self.member("fixture-one", admitted=False)
        self.call(visitor, "/api/v1/tasks", 401)
        self.assertIsNone(self.actor(visitor))
        self.call(second, "/api/v1/tasks")

    def test_explicit_legacy_binding_preserves_history_and_permissions(self):
        self.seed_task("Legacy person")
        self.assertEqual(self.member("legacy-subject", ledger_key="Legacy person"), "Legacy person")
        with self.assertRaisesRegex(ValueError, "already has"):
            self.member("other-legacy", ledger_key="Legacy person")
        self.provider.subject = "legacy-subject"
        legacy = self.app.test_client()
        self.sign_in(legacy)
        self.assertEqual(self.actor(legacy)["id"], "Legacy person")
        before = self.call(legacy, "/api/v1/tasks/1").json["task"]
        self.assertEqual(before["dri"], "Legacy person")
        events = self.call(legacy, "/api/v1/tasks/1/activity").json["items"]
        self.assertEqual(events[0]["actor"], "Legacy person")
        options = {"method": "POST", "json": {"tag": "test", "action": "add"}}
        tag_path = "/api/v1/tasks/1/tags"
        self.call(legacy, tag_path, 403, headers={"Origin": "https://other.example.test"}, **options)
        self.provider.subject = "fixture-two"
        second = self.app.test_client()
        self.sign_in(second)
        self.call(second, tag_path, **options)
        event = self.call(legacy, "/api/v1/tasks/1/activity").json["items"][0]
        self.assertEqual((event["actor"], event["context"]["audit"]["label"]), (self.two, "test"))
        self.call(second, tag_path, 403, method="POST", json={"tag": "decision-record", "action": "add"})
        self.call(legacy, tag_path, **options)

    def test_login_returns_to_a_mounted_page_destination(self):
        client = self.app.test_client()
        target = "/knowledge/OPS-14?project=OPS&history=all#entry-title"
        login = self.call(client, "/auth/login", 302, query_string={"return_to": target})
        query = {name: fields[0] for name, fields in parse_qs(urlsplit(login.location).query).items()}
        callback = self.call(client, "/auth/callback", 302, query_string={
            "code": self.provider.issue_code(query), "state": query["state"], "iss": self.provider.url,
        })
        self.assertEqual(callback.location, PUBLIC + target)
        self.assertEqual(self.actor(client)["kind"], "human")
        self.call(self.app.test_client(), "/auth/login", 400, query_string={"return_to": "//outside.example"})
        self.call(self.app.test_client(), "/auth/login", 400,
                  query_string={"return_to": "/reports", "fragment": "#task-1"})

    def test_login_returns_to_watching_reports_scope(self):
        for fragment in ("#reports?view=watching", "#reports?project=OPS&view=watching", "#reports-all?view=watching"):
            with self.subTest(fragment=fragment):
                self.sign_in(self.app.test_client(), fragment=fragment)

    def assert_no_private_sessions(self):
        if self.dsn:
            with self.sessions.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM private_sessions").fetchone()[0], 0)

    def test_wrong_context_state_or_token_cannot_create_a_session(self):
        client = self.app.test_client()
        self.call(client, "/auth/callback", 400, query_string={"code": "unused", "state": "none"})
        self.sign_in(client, status=401, state="wrong")
        for changes in (
            {"iss": self.provider.url + "/other"},
            {"aud": "other audience", "azp": CLIENT},
            {"aud": [CLIENT, "other audience"], "azp": CLIENT},
            {"nonce": "other nonce"},
            {"exp": int(time()) - 1},
        ):
            self.provider.claims = changes
            self.sign_in(client, status=401)
            self.assertIsNone(self.actor(client))
        self.provider.claims = {}
        self.provider.invalid_signature = True
        self.sign_in(client, status=401)
        self.assertIsNone(self.actor(client))
        self.assert_no_private_sessions()

    def test_login_requires_validated_id_token_claims(self):
        client = self.app.test_client()
        self.provider.include_id_token = False
        self.sign_in(client, status=401)
        self.assertIsNone(self.actor(client))
        self.provider.include_id_token = True
        self.provider.claims = {"aud": [CLIENT]}
        self.sign_in(client)
        self.assertEqual(self.actor(client)["id"], self.one)

    def test_expiry_logout_restart_and_startup_scope(self):
        client = self.app.test_client()
        self.sign_in(client)
        self.call(client, "/auth/logout", 403, method="POST", headers={"Origin": "https://other.example.test"})
        self.assertEqual(self.actor(client)["id"], self.one)
        saved = client.get_cookie("tasks_oidc_session", domain="board.example.test", path="/tasks/")
        self.assertTrue(saved.secure and saved.http_only and saved.same_site == "Lax")
        restarted = self.board().test_client()
        restarted.set_cookie(saved.key, saved.value, domain=saved.domain, path=saved.path)
        self.assertEqual(self.actor(restarted)["id"], self.one)
        with patch("taskboard_server.login.time", return_value=time() + 241):
            self.assertIsNone(self.actor(restarted))
        self.call(client, "/auth/logout", 204, method="POST", headers={"Origin": ORIGIN})
        self.assertIsNone(self.actor(restarted))
        with self.assertRaisesRegex(ValueError, "different OpenID Connect issuer"):
            self.member("new", issuer="https://other.example.test")
        with self.assertRaisesRegex(ValueError, "portal-reader"):
            self.board(portal_reader=True)
        with self.assertRaisesRegex(ValueError, "issuer, client ID"):
            configuration({"TASKS_IDENTITY_PROVIDER": "oidc"})
        environment = {"TASKS_IDENTITY_PROVIDER": "oidc", "TASKS_OIDC_ISSUER": self.provider.url,
                       "TASKS_OIDC_CLIENT_ID": CLIENT, "TASKS_OIDC_CLIENT_SECRET": "synthetic-only",
                       "TASKS_OIDC_SESSION_DIR": str(self.root / "sessions"),
                       "TASKS_OIDC_PHOTO_ORIGIN": self.provider.origin}
        self.assertEqual(configuration(environment)["photo_origin"], self.provider.origin)

    def test_browser_push_is_unavailable_without_configuration(self):
        client = self.app.test_client()
        self.sign_in(client)
        self.assertEqual(self.call(client, BROWSER_PUSH).json, {"available": False})
        self.call(client, BROWSER_PUSH, 404, method="PUT", headers={"Origin": ORIGIN}, json={})
        self.call(client, "/ask-sw.js", 404)

    def test_browser_push_uses_the_verified_oidc_member_and_browser_session(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        deliveries = []

        def send(row, ttl):
            deliveries.append((row["recipient"], row["enrollment"], row["kind"], row["ask_id"], ttl))
            return 201

        app = self.board(browser_push_config=push.Configuration("fixture-public-key", send))
        origin = {"Origin": ORIGIN}
        device_key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        )
        keys = {"p256dh": urlsafe_b64encode(device_key).decode(), "auth": urlsafe_b64encode(bytes(16)).decode()}

        def enroll(client, label, **preferences):
            return self.call(client, BROWSER_PUSH, method="PUT", headers=origin, json={
                "endpoint": f"https://fcm.googleapis.com/fcm/send/{label}", "keys": keys, **preferences,
            }).json["enrollment"]

        self.call(app.test_client(), BROWSER_PUSH, 401)
        self.call(app.test_client(), BROWSER_PUSH, 401, method="PUT", headers=origin, json={})
        first = app.test_client()
        self.sign_in(first)
        expires = int(time()) + 90
        self.provider.claims = {"exp": expires}
        second = app.test_client()
        self.sign_in(second)
        self.provider.claims = {}
        self.provider.subject = "fixture-two"
        writer = app.test_client()
        self.sign_in(writer)
        self.assertEqual(self.actor(first)["id"], self.one)
        self.assertEqual(self.actor(writer)["id"], self.two)
        self.assertEqual(self.actor(first)["name"], self.actor(writer)["name"])
        self.assertEqual(self.call(first, BROWSER_PUSH).json["public_key"], "fixture-public-key")
        self.call(first, BROWSER_PUSH, 403, method="PUT", headers={"Origin": "https://other.example.test"}, json={
            "endpoint": "https://fcm.googleapis.com/fcm/send/fictional-wrong-origin", "keys": keys,
        })
        first_enrollment = enroll(first, "fictional-first", categories={"watched": True})
        self.assertIsNone(self.call(second, BROWSER_PUSH).json["enrollment"])
        second_enrollment = enroll(second, "fictional-second", categories={"watched": True}, include_details=True)
        other_enrollment = enroll(writer, "fictional-other")
        self.assertEqual(len({first_enrollment, second_enrollment, other_enrollment}), 3)
        self.assertFalse(self.call(first, BROWSER_PUSH).json["include_details"])
        self.assertTrue(self.call(second, BROWSER_PUSH).json["include_details"])

        self.seed_task(self.two)
        watch = self.call(first, "/api/v1/tasks/T-1/watch", method="POST", headers=origin,
                          json={"watch_mode": "inbox_only"})
        self.assertEqual(watch.json, {"watching": True, "watch_mode": "inbox_only"})

        def emit(path, data):
            scheduled = []
            deliveries.clear()
            with patch.object(push.Delivery, "submit", lambda delivery, *args: scheduled.append((delivery, args))):
                self.call(writer, path, method="POST", headers=origin, json=data)
            self.assertEqual(deliveries, [])
            (delivery, args), = scheduled
            delivery.deliver(*args)
            return args

        def update(note):
            return emit("/api/v1/tasks/T-1/activity", {"note": note})

        def receipt(client, occurrence):
            kind, ticket, ask_id = occurrence
            response = self.call(client, BROWSER_PUSH, query_string={"kind": kind, "ticket": ticket, "ask_id": ask_id})
            self.assertIn("no-store", response.headers["Cache-Control"])
            return response.json

        first_update = update("Synthetic watched progress.")
        self.assertEqual(first_update[0], "watched")
        self.assertCountEqual([item[:2] for item in deliveries],
                              [(self.one, first_enrollment), (self.one, second_enrollment)])
        self.assertTrue(all(item[2:4] == ("watched", first_update[2]) and 0 < item[4] <= 300 for item in deliveries))
        self.assertEqual(receipt(second, first_update)["notification"]["body"], "Synthetic watched progress.")
        self.assertNotIn("notification", receipt(writer, first_update))

        def subscriptions():
            with closing(self.connect()) as db:
                return {row["enrollment"] for row in db.execute("SELECT enrollment FROM browser_push_subscriptions")}

        self.call(first, "/auth/logout", 403, method="POST", headers={"Origin": "https://other.example.test"})
        self.assertEqual(self.call(first, BROWSER_PUSH).json["enrollment"], first_enrollment)
        self.call(first, "/auth/logout", 204, method="POST", headers=origin)
        self.call(first, BROWSER_PUSH, 401)
        after_logout = update("Synthetic progress after signing out one browser.")
        self.assertEqual([item[:4] for item in deliveries], [(self.one, second_enrollment, "watched", after_logout[2])])
        self.assertEqual(subscriptions(), {second_enrollment, other_enrollment})

        with patch("taskboard_server.login.time", return_value=expires + 1):
            self.call(second, BROWSER_PUSH, 401)
            update("Synthetic progress after token expiry.")
        self.assertEqual(deliveries, [])
        self.assertEqual(subscriptions(), {other_enrollment})

        self.provider.subject = "fixture-one"
        self.sign_in(first)
        revoked_enrollment = enroll(first, "fictional-revoked", categories={"watched": True})
        self.assertIn(revoked_enrollment, subscriptions())
        self.member("fixture-one", admitted=False)
        self.call(first, BROWSER_PUSH, 401)
        update("Synthetic progress after member revocation.")
        self.assertEqual(deliveries, [])
        self.assertEqual(subscriptions(), {other_enrollment})

        direct = emit("/api/v1/tasks/T-1/needs-you", {
            "kind": "fyi", "recipient": self.two, "reason": "Synthetic reminder for the signed owner.",
        })
        self.assertEqual([item[:4] for item in deliveries], [(self.two, other_enrollment, "attention", direct[2])])
        self.assertTrue(receipt(writer, direct)["display_allowed"])
        self.call(writer, BROWSER_PUSH, method="DELETE", headers=origin)
        self.assertEqual(subscriptions(), set())

    def direct_request_fixture(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        def send(row, _ttl):
            deliveries.append((row["recipient"], row["enrollment"], row["kind"], row["ask_id"]))
            return 201

        def enroll(client, label):
            return self.call(client, BROWSER_PUSH, method="PUT", headers={"Origin": ORIGIN}, json={
                "endpoint": f"https://fcm.googleapis.com/fcm/send/{label}", "keys": keys, "include_details": True,
            }).json["enrollment"]

        def sign_in(subject):
            self.provider.subject = subject
            client = app.test_client()
            self.sign_in(client)
            return client

        deliveries = []
        device_key = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint,
        )
        keys = {"p256dh": urlsafe_b64encode(device_key).decode(), "auth": urlsafe_b64encode(bytes(16)).decode()}
        app = self.board(browser_push_config=push.Configuration("fixture-public-key", send))
        return app, sign_in, enroll, deliveries

    def direct_request_ticket(self, owner, title, *, project="T"):
        with closing(self.connect()) as db, write(db):
            number = create_task_record(db, Namespace(
                title=title, dri=owner, brief="", project=project, by=owner, step="Review fixture.",
            ), [])
            return for_task(db, number)

    def test_nonblocking_requests_reach_only_the_exact_oidc_recipient(self):
        _, login, enroll, deliveries = self.direct_request_fixture()
        writer_id = self.member("fixture-writer")
        writer = login("fixture-writer")
        first = login("fixture-one")
        second = login("fixture-two")
        self.assertEqual(self.actor(first)["name"], self.actor(second)["name"])
        self.assertEqual((self.actor(first)["id"], self.actor(second)["id"]), (self.one, self.two))
        first_enrollment = enroll(first, "oidc-question-recipient")
        second_enrollment = enroll(second, "oidc-fyi-recipient")
        origin = {"Origin": ORIGIN}
        question_ticket = self.direct_request_ticket(writer_id, "Synthetic Question")
        fyi_ticket = self.direct_request_ticket(writer_id, "Synthetic FYI")
        muted_ticket = self.direct_request_ticket(writer_id, "Synthetic quiet FYI")

        def post(ticket, data, expected=200, *, submitted=True):
            deliveries.clear()
            with patch.object(push.Delivery, "submit", autospec=True) as schedule:
                response = self.call(writer, f"/api/v1/tasks/{ticket}/needs-you", expected,
                                     method="POST", headers=origin, json=data)
            if submitted:
                schedule.assert_called_once()
                delivery, *args = schedule.call_args.args
                delivery.deliver(*args)
            else:
                schedule.assert_not_called()
            return response.json

        def inbox(client):
            return {row["id"] for row in self.call(client, REQUESTS).json["items"]}

        def preview(client, occurrence):
            return self.call(client, BROWSER_PUSH, query_string={
                "kind": "attention", "ticket": occurrence["task_id"], "ask_id": occurrence["id"],
            }).json

        question = {"kind": "attention", "recipient": self.one, "options": ["Use CSV", "Use JSON"],
                    "reason": "Which export should we use?", "request_key": "oidc-question"}
        sent = post(question_ticket, question)
        self.assertEqual(deliveries, [(self.one, first_enrollment, "attention", sent["id"])])
        self.assertEqual(inbox(first), {sent["id"]})
        self.assertEqual(inbox(second), set())
        self.assertEqual(inbox(writer), set())
        self.assertEqual(preview(first, sent)["notification"]["body"], question["reason"])
        self.assertFalse(preview(second, sent)["display_allowed"])
        self.assertNotIn("notification", preview(second, sent))
        self.assertEqual(post(question_ticket, question, submitted=False), sent)
        post(question_ticket, {**question, "reason": "A different choice."}, 409, submitted=False)
        self.assertEqual(inbox(first), {sent["id"]})
        after_question = self.call(writer, f"/api/v1/tasks/{question_ticket}").json["task"]
        self.assertEqual((after_question["state"], after_question["dri"]), ("ready", writer_id))
        answer = {"choice": "Use CSV", "answer": "Include headers."}
        self.call(writer, f"{REQUESTS}/{sent['id']}/answer", 404, method="POST", headers=origin,
                  json=answer)
        answered = self.call(first, f"{REQUESTS}/{sent['id']}/answer", method="POST", headers=origin,
                             json=answer).json
        self.assertEqual((answered["answer_choice"], answered["answer"]), ("Use CSV", "Include headers."))

        fyi = {"kind": "fyi", "recipient": self.two, "reason": "The sample is ready.", "request_key": "oidc-fyi"}
        shown = post(fyi_ticket, fyi)
        self.assertEqual(deliveries, [(self.two, second_enrollment, "attention", shown["id"])])
        self.assertEqual(preview(second, shown)["notification"]["body"], fyi["reason"])
        self.assertFalse(preview(first, shown)["display_allowed"])
        self.assertEqual(inbox(second), {shown["id"]})
        self.assertEqual(post(fyi_ticket, fyi, submitted=False), shown)

        saved = self.call(first, BROWSER_PUSH, method="PATCH", headers=origin, json={"categories": {"fyi": False}}).json
        self.assertFalse(saved["categories"]["fyi"])
        muted = post(muted_ticket, {**fyi, "recipient": self.one, "request_key": "oidc-muted-fyi"})
        self.assertEqual(deliveries, [])
        self.assertEqual(inbox(first), {muted["id"]})
        self.assertFalse(preview(first, muted)["display_allowed"])
        self.assertEqual(inbox(second), {shown["id"]})

    def test_nonblocking_request_recipient_picker_and_writes_use_oidc_admission_and_project_scope(self):
        app, login, _, deliveries = self.direct_request_fixture()
        revoked_id = self.member("fixture-revoked")
        first = login("fixture-one")
        second = login("fixture-two")
        revoked = login("fixture-revoked")
        origin = {"Origin": ORIGIN}
        project_query = {"project": "T", "attention": "true", "query": "Same Name", "limit": 1}
        public_ticket = self.direct_request_ticket(self.two, "Synthetic scope check")
        with closing(self.connect()) as db, write(db):
            register(db, "LAB", "Synthetic private project", self.two)
            mark_private(db, "LAB", [self.two, self.one])
        private_ticket = self.direct_request_ticket(self.two, "Synthetic restricted request", project="LAB")

        def eligible(project):
            filters = {**project_query, "project": project}
            matched = set()
            while True:
                page = self.call(second, "/api/v1/assignees", query_string=filters).json
                self.assertTrue(page["items"])
                matched.update(person["id"] for person in page["items"])
                if page["next_cursor"] is None:
                    return matched
                filters["before"] = page["next_cursor"]

        self.assertEqual(eligible("T"), {self.one, self.two, revoked_id})
        self.assertEqual(eligible("LAB"), {self.one, self.two})
        self.member("fixture-revoked", admitted=False)
        self.call(revoked, "/api/v1/assignees", 401, query_string=project_query)
        self.assertEqual(eligible("T"), {self.one, self.two})

        question = {"kind": "attention", "reason": "Which sample?", "options": ["Use the first sample"],
                    "recipient": self.one, "request_key": "scope-check"}
        fyi = {"kind": "fyi", "reason": "A restricted update.", "recipient": self.one, "request_key": "ring-check"}

        def post(client, ticket, data, expected):
            return self.call(client, f"/api/v1/tasks/{ticket}/needs-you", expected,
                             method="POST", headers=origin, json=data).json

        outside = self.member("fixture-outside")
        outsider = login("fixture-outside")
        self.call(outsider, "/api/v1/assignees", 404, query_string={**project_query, "project": "LAB"})
        self.call(second, f"/api/v1/tasks/{public_ticket}/transition", method="POST", headers=origin,
                  json={"transition": "start", "note": "Keep normal Decision rules."})
        with patch.object(push.Delivery, "submit", autospec=True) as schedule:
            post(app.test_client(), public_ticket, question, 401)
            post(first, public_ticket, {**question, "recipient": self.two}, 403)
            post(second, public_ticket, {key: value for key, value in question.items() if key != "recipient"}, 400)
            for recipient in ("fixture-missing", "Same Name", revoked_id):
                post(second, public_ticket, {**question, "recipient": recipient}, 404)
            post(second, private_ticket, {**fyi, "recipient": outside}, 404)
            post(outsider, private_ticket, fyi, 404)
            post(second, public_ticket, {
                "kind": "decision", "on": self.one, "note": "Keep the blocking Decision contract.",
                "options": ["Accept"],
            }, 404)
        schedule.assert_not_called()
        self.assertEqual(deliveries, [])
        for client in (first, second, outsider):
            self.assertEqual(self.call(client, REQUESTS).json["items"], [])
        with closing(self.connect()) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) AS count FROM attention_requests").fetchone()["count"], 0)
        current = self.call(second, f"/api/v1/tasks/{public_ticket}").json["task"]
        self.assertEqual((current["state"], current["dri"]), ("in_progress", self.two))

        with patch.object(push.Delivery, "submit", autospec=True) as schedule:
            restricted = post(second, private_ticket, fyi, 200)
        schedule.assert_not_called()
        visible, = self.call(first, REQUESTS, query_string={"project": "LAB"}).json["items"]
        self.assertEqual(visible["id"], restricted["id"])
        self.assertEqual(self.call(outsider, REQUESTS, query_string={"scope": "all"}).json["items"], [])

    def test_discovery_rejects_a_different_issuer_before_redirect(self):
        self.provider.metadata_issuer = "https://other.example.test"
        self.call(self.app.test_client(), "/auth/login", 503)
        self.assert_no_private_sessions()

    def test_photo_import_requires_configuration_and_admitted_verified_claims(self):
        photo_url = self.provider.origin + "/photos/member.png"
        self.provider.claims = {"picture": photo_url}
        unconfigured = self.app.test_client()
        self.sign_in(unconfigured)
        self.assertIsNone(self.actor(unconfigured)["avatar_url"])
        self.assertEqual(self.provider.photo_requests, [])

        for value in ("http://photos.example.test", "https://photos.example.test/gallery",
                      "https://photos.example.test?x=1", "https://user@photos.example.test"):
            self.settings["photo_origin"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "TASKS_OIDC_PHOTO_ORIGIN"):
                self.board()
        self.settings["photo_origin"] = self.provider.origin + "/"
        client = self.board().test_client()
        self.provider.subject = "unknown"
        self.sign_in(client, status=403)
        self.provider.subject = "fixture-one"
        self.provider.invalid_signature = True
        self.sign_in(client, status=401)
        self.provider.invalid_signature = False
        for claim in ("https://photos.example.test/photo.png", photo_url + "#preview", {"url": photo_url}):
            self.provider.claims = {"picture": claim}
            self.sign_in(client)
            self.assertIsNone(self.actor(client)["avatar_url"])
        self.assertEqual(self.provider.photo_requests, [])

    def test_photo_is_local_and_manual_override_wins_after_provider_failures(self):
        image = BytesIO()
        Image.new("RGB", (300, 150), "blue").save(image, "PNG")
        self.provider.photos["member.png"] = image.getvalue()
        self.provider.photos["invalid.png"] = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
        self.provider.photos["oversized.png"] = bytes(1024 * 1024 + 1)
        self.settings["photo_origin"] = self.provider.origin
        client = self.board().test_client()
        photo_url = self.provider.origin + "/photos/member.png?signature=synthetic"
        self.provider.claims = {"picture": photo_url}
        self.sign_in(client)
        actor = self.actor(client)
        self.assertEqual(actor["id"], self.one)
        avatar = actor["avatar_url"].removeprefix(PUBLIC)
        self.assertTrue(avatar.startswith("/api/v1/avatars/"), avatar)
        self.call(self.board().test_client(), avatar, 401)
        result = self.call(client, avatar)
        self.assertEqual(result.mimetype, "image/png")
        with Image.open(BytesIO(result.data)) as resized:
            self.assertEqual(resized.size, (256, 128))
        with closing(self.connect()) as db:
            source, = db.execute("SELECT provider_avatar_source FROM board_principals WHERE ledger_key = ?",
                                 (self.one,)).fetchone()
        self.assertEqual(source, sha256(photo_url.encode()).hexdigest())
        self.sign_in(client)
        self.assertEqual(self.provider.photo_requests, [("member.png", None, None)])

        for name in ("unavailable.png", "invalid.png", "oversized.png", "redirect.png"):
            self.provider.claims = {"picture": self.provider.origin + "/photos/" + name}
            self.sign_in(client)
            self.assertEqual(self.actor(client)["avatar_url"], actor["avatar_url"])
        self.provider.claims = {}
        self.sign_in(client)
        self.assertEqual(self.actor(client)["avatar_url"], actor["avatar_url"])
        self.assertEqual([name for name, _, _ in self.provider.photo_requests],
                         ["member.png", "unavailable.png", "invalid.png", "oversized.png", "redirect.png"])

        recovered = BytesIO()
        Image.new("RGB", (40, 40), "yellow").save(recovered, "PNG")
        self.provider.photos["unavailable.png"] = recovered.getvalue()
        self.provider.claims = {"picture": self.provider.origin + "/photos/unavailable.png"}
        self.sign_in(client)
        refreshed = self.actor(client)["avatar_url"]
        self.assertNotEqual(refreshed, actor["avatar_url"])
        self.assertEqual(self.provider.photo_requests[-1], ("unavailable.png", None, None))

        manual = BytesIO()
        Image.new("RGB", (48, 48), "green").save(manual, "PNG")
        manual.seek(0)
        self.call(client, "/api/v1/profile/avatar", method="POST", data={"avatar": (manual, "custom.png")})
        saved = self.actor(client)["avatar_url"]
        self.assertNotEqual(saved, refreshed)
        self.provider.claims = {"picture": self.provider.origin + "/photos/member.png?revision=2"}
        self.provider.name = "Updated Member"
        self.sign_in(client)
        updated = self.actor(client)
        self.assertEqual((updated["id"], updated["name"], updated["avatar_url"]),
                         (self.one, "Updated Member", saved))
        self.assertEqual(len(self.provider.photo_requests), 6)


if __name__ == "__main__":
    unittest.main()
