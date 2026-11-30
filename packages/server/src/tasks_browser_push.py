"""Browser subscriptions and best-effort delivery for committed human asks."""

from base64 import b64decode, urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import logging
from pathlib import Path
import re
import sys
from time import time
from urllib.parse import urlsplit
from uuid import uuid4

import tasks_core as ledger
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS browser_push_subscriptions (
        endpoint TEXT PRIMARY KEY, recipient TEXT NOT NULL, session TEXT NOT NULL UNIQUE,
        p256dh TEXT NOT NULL, auth TEXT NOT NULL, expires_at BIGINT, enrollment TEXT NOT NULL UNIQUE,
        detailed_enrollment TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS browser_push_recipient ON browser_push_subscriptions (recipient)""",
    """CREATE TABLE IF NOT EXISTS browser_push_receipts (
        endpoint TEXT NOT NULL REFERENCES browser_push_subscriptions(endpoint) ON DELETE CASCADE,
        kind TEXT NOT NULL, ask_id BIGINT NOT NULL, PRIMARY KEY (endpoint, kind, ask_id)
    )""",
)
PUSH_HOSTS = frozenset({"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"})


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)
    if "detailed_enrollment" not in tasks_storage.table_columns(db, "browser_push_subscriptions"):
        db.execute("ALTER TABLE browser_push_subscriptions ADD COLUMN detailed_enrollment TEXT")


def decode_key(value, length):
    if not isinstance(value, str) or len(value) > 100:
        raise ValueError("Invalid Web Push key.")
    try:
        key = b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except ValueError:
        raise ValueError("Invalid Web Push key.") from None
    if len(key) != length:
        raise ValueError("Invalid Web Push key.")
    return key


def subscription(data):
    from cryptography.hazmat.primitives.asymmetric import ec

    endpoint = data.get("endpoint")
    if not isinstance(endpoint, str) or len(endpoint) > 2048 or not endpoint.isascii():
        raise ValueError("Use a supported browser push endpoint.")
    host = urlsplit(endpoint)
    if (host.scheme != "https" or host.netloc not in PUSH_HOSTS or host.fragment or not host.path.strip("/")
            or any(character.isspace() for character in endpoint)):
        raise ValueError("Use a supported browser push endpoint.")
    keys = data.get("keys")
    if not isinstance(keys, dict) or set(keys) != {"p256dh", "auth"}:
        raise ValueError("Include the browser push keys.")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode_key(keys["p256dh"], 65))
    except ValueError:
        raise ValueError("Invalid Web Push public key.") from None
    decode_key(keys["auth"], 16)
    expiry = data.get("expirationTime")
    if expiry is not None and (type(expiry) is not int or not time() * 1000 < expiry <= 2**53 - 1):
        raise ValueError("The browser push subscription has expired.")
    return endpoint, keys["p256dh"], keys["auth"], expiry


def save(db, owner, session, data):
    endpoint, p256dh, auth, expiry = subscription(data)
    details = data.get("include_details", False)
    require_boolean(details)
    enrollment = uuid4().hex
    db.execute("DELETE FROM browser_push_subscriptions WHERE session = ? AND endpoint <> ?", (session, endpoint))
    db.execute("""
        INSERT INTO browser_push_subscriptions
            (endpoint, recipient, session, p256dh, auth, expires_at, enrollment, detailed_enrollment)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (endpoint) DO UPDATE SET recipient = excluded.recipient, session = excluded.session,
            p256dh = excluded.p256dh, auth = excluded.auth, expires_at = excluded.expires_at,
            enrollment = excluded.enrollment, detailed_enrollment = excluded.detailed_enrollment
    """, (endpoint, owner, session, p256dh, auth, expiry, enrollment, enrollment if details else None))


def require_boolean(value):
    if type(value) is not bool:
        raise ValueError("Use true or false for including request details.")


def set_details(db, owner, session, value):
    require_boolean(value)
    changed = db.execute("""
        UPDATE browser_push_subscriptions
        SET detailed_enrollment = CASE WHEN ? THEN enrollment ELSE NULL END
        WHERE session = ? AND recipient = ? AND (expires_at IS NULL OR expires_at > ?)
    """, (value, session, owner, int(time() * 1000))).rowcount
    if not changed:
        raise LookupError("Enable notifications in this browser first.")


def remove(db, session):
    db.execute("DELETE FROM browser_push_subscriptions WHERE session = ?", (session,))


def enrollment(db, owner, session):
    return db.execute("""
        SELECT endpoint, enrollment, detailed_enrollment FROM browser_push_subscriptions
        WHERE session = ? AND recipient = ? AND (expires_at IS NULL OR expires_at > ?)
    """, (session, owner, int(time() * 1000))).fetchone()


def includes_details(row):
    # An older server can rotate an enrollment without knowing about this preference.
    return row is not None and row["detailed_enrollment"] == row["enrollment"]


def remove_enrollment(db, value):
    db.execute("DELETE FROM browser_push_subscriptions WHERE enrollment = ?", (value,))


def pending_attention(db, ticket, ask_id):
    return db.execute("""
        SELECT recipient, reason FROM attention_requests WHERE id = ? AND task_id = ?
        AND handled_at IS NULL AND canceled_at IS NULL AND remind_on IS NULL
    """, (ask_id, ticket)).fetchone()


def is_current_decision(task, ask_id):
    return task is not None and task["state"] == "human_review" and task["event_id"] == ask_id


def recipient_for(db, kind, ticket, ask_id):
    if kind == "decision":
        task = ledger.find_task(db, ticket)
        return task["waiting_on"] if is_current_decision(task, ask_id) else None
    row = pending_attention(db, ticket, ask_id)
    return row["recipient"] if row else None


def preview_id(value):
    if re.fullmatch(r"[1-9][0-9]{0,18}", value or "") and (number := int(value)) <= projects.MAX_ID:
        return number
    return None


def preview_text(value, maximum):
    value = "".join(character for character in value if character.isprintable() or character.isspace())
    value = " ".join(value.split())
    return value if len(value) <= maximum else value[:maximum - 1].rstrip() + "…"


def notification(db, row, owner, kind, ticket, ask_id):
    ticket, ask_id = preview_id(ticket), preview_id(ask_id)
    if row is None or kind not in {"decision", "attention"} or ticket is None or ask_id is None:
        return None
    # Only render an occurrence actually claimed for this browser, and keep
    # private projects in Taskboard as on the original push path.
    if db.execute("""
        SELECT 1 FROM browser_push_receipts WHERE endpoint = ? AND kind = ? AND ask_id = ?
    """, (row["endpoint"], kind, ask_id)).fetchone() is None:
        return None
    task = ledger.find_task(db, ticket)
    if task is None or ring1.private(db, projects.row_project(task)):
        return None
    if kind == "decision":
        if not is_current_decision(task, ask_id) or task["waiting_on"] != owner:
            return None
        if db.execute("SELECT 1 FROM decision_reminders WHERE request_event_id = ?", (ask_id,)).fetchone():
            return None
        request_text = task["note"]
    else:
        ask = pending_attention(db, ticket, ask_id)
        if ask is None or ask["recipient"] != owner:
            return None
        request_text = ask["reason"]
    href = f"#task-{projects.anchor(task)}?{kind}-request={ask_id}"
    if includes_details(row):
        title, body = preview_text(task["title"], 120), preview_text(request_text, 220)
        if title and body:
            return {"title": title, "body": body, "href": href}
    return {"title": "Taskboard", "body": "You have a new request.", "href": href}


@dataclass(frozen=True)
class Configuration:
    public_key: str
    send: object


def configuration(environ):
    key_file = environ.get("TASKS_WEB_PUSH_VAPID_KEY_FILE")
    if not key_file:
        return None
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from py_vapid import Vapid
    from py_vapid.jwt import sign
    from pywebpush import WebPushException, webpush
    from requests import RequestException, Session

    contact = environ.get("TASKS_WEB_PUSH_CONTACT", "")
    email_contact = contact.startswith("mailto:") and "@" in contact
    https_contact = False
    if contact.startswith("https://") and contact.isascii() and contact.isprintable() and " " not in contact:
        parsed = urlsplit(contact)
        https_contact = bool(parsed.hostname and parsed.username is None and not parsed.fragment and "\\" not in contact)
    if not (email_contact or https_contact):
        raise ValueError("Set TASKS_WEB_PUSH_CONTACT to a mailto URI or a public HTTPS contact URL.")
    material = Path(key_file).read_bytes()
    key = serialization.load_pem_private_key(material, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("Use a P-256 Web Push VAPID private key.")
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    public_key = urlsafe_b64encode(public).decode().rstrip("=")

    class HTTPSContactVapid(Vapid):
        # pywebpush supplies the audience and expiry. The pinned Vapid signer
        # rejects HTTPS contact paths before it reaches the ES256 signing step.
        def sign(self, claims, crypto_key=None):
            token = sign(claims, self.private_key)
            return {"Authorization": f"vapid t={token},k={public_key}"}

    signer = HTTPSContactVapid(key) if https_contact else Vapid(key)

    class PushTransport(Session):
        def post(self, url, *args, **kwargs):
            return super().post(url, *args, allow_redirects=False, **kwargs)

    def send(row, ttl):
        payload = {"enrollment": row["enrollment"]}
        if "kind" in row:
            payload.update(kind=row["kind"], ticket=row["ticket"], ask_id=row["ask_id"])
        try:
            with PushTransport() as transport:
                response = webpush(
                    {"endpoint": row["endpoint"], "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}},
                    data=json.dumps(payload),
                    vapid_private_key=signer, vapid_claims={"sub": contact}, ttl=ttl,
                    content_encoding="aes128gcm", timeout=3, requests_session=transport,
                )
            return response.status_code
        except WebPushException as error:
            if error.response is None:
                raise
            return error.response.status_code
        except RequestException:
            return None

    return Configuration(public_key, send)


def operator_configuration(environ):
    try:
        return configuration(environ)
    except (ImportError, OSError, TypeError, ValueError):
        logging.getLogger(__name__).warning("Browser push is disabled. Check the Web Push extra and VAPID configuration.")
        return None


class Delivery:
    def __init__(self, app, database, auth, config):
        self.app = app
        self.database = database
        self.auth = auth
        self.config = config
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="taskboard-browser-push")

    def submit(self, kind, ticket, ask_id):
        try:
            self.executor.submit(self.deliver, kind, ticket, ask_id).add_done_callback(self.report_failure)
        except RuntimeError:
            self.app.logger.warning("Browser push delivery is unavailable.")

    def report_failure(self, result):
        if result.exception():
            self.app.logger.warning("Browser push delivery failed.")

    def deliver(self, kind, ticket, ask_id):
        with self.app.app_context():
            db = self.database()
            recipient = recipient_for(db, kind, ticket, ask_id)
            if not recipient:
                return
            rows = db.execute("""
                SELECT * FROM browser_push_subscriptions WHERE recipient = ?
                AND (expires_at IS NULL OR expires_at > ?)
            """, (recipient, int(time() * 1000))).fetchall()
            for row in rows:
                self.deliver_subscription(db, row, kind, ticket, ask_id)

    def deliver_subscription(self, db, row, kind, ticket, ask_id):
        remaining = self.auth.human_session_remaining(row["session"])
        if remaining is None or remaining < 1:
            with tasks_storage.write(db):
                remove_enrollment(db, row["enrollment"])
            return
        expires = row["expires_at"]
        ttl = min(300, int(remaining))
        if expires is not None:
            ttl = min(ttl, int((expires - time() * 1000) / 1000))
        if ttl < 1:
            return
        with tasks_storage.write(db):
            current = db.execute(
                "SELECT enrollment FROM browser_push_subscriptions WHERE endpoint = ?", (row["endpoint"],),
            ).fetchone()
            if not current or current["enrollment"] != row["enrollment"]:
                return
            if recipient_for(db, kind, ticket, ask_id) != row["recipient"]:
                return
            claimed = db.execute("""
                INSERT INTO browser_push_receipts (endpoint, kind, ask_id) VALUES (?, ?, ?)
                ON CONFLICT DO NOTHING
            """, (row["endpoint"], kind, ask_id)).rowcount
        if not claimed:
            return
        try:
            status = self.config.send({**dict(row), "kind": kind, "ticket": ticket, "ask_id": ask_id}, ttl)
        except Exception:
            self.log_outcome(kind, ask_id, "preparation_error")
            return
        if status is None:
            outcome = "transport_error"
        elif 200 <= status < 300:
            outcome = "accepted"
        else:
            outcome = "rejected"
        self.log_outcome(kind, ask_id, outcome)
        if status in (404, 410):
            with tasks_storage.write(db):
                remove_enrollment(db, row["enrollment"])

    @staticmethod
    def log_outcome(kind, ask_id, outcome):
        # The operator's journal projection matches the entire message.
        try:
            sys.stderr.write(f"Browser push outcome kind={kind} request_id={ask_id} outcome={outcome}\n")
        except OSError:
            pass  # A failed diagnostic must leave browser delivery usable.
