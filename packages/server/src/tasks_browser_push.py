"""Browser subscriptions and best-effort delivery for committed Inbox events."""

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

import tasks_activity_deletions as activity_deletions
import tasks_core as ledger
import tasks_projects as projects
from tasks_queries import REMINDER_DEFERRED, pacific_day, team_ask_scope
import tasks_ring1 as ring1
import tasks_storage
import tasks_watch_delivery as watch_delivery
import watches


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS browser_push_subscriptions (
        endpoint TEXT PRIMARY KEY, recipient TEXT NOT NULL, session TEXT NOT NULL UNIQUE,
        p256dh TEXT NOT NULL, auth TEXT NOT NULL, expires_at BIGINT, enrollment TEXT NOT NULL UNIQUE,
        detailed_enrollment TEXT, category_preferences TEXT
    )""",
    """CREATE INDEX IF NOT EXISTS browser_push_recipient ON browser_push_subscriptions (recipient)""",
    """CREATE TABLE IF NOT EXISTS browser_push_receipts (
        endpoint TEXT NOT NULL REFERENCES browser_push_subscriptions(endpoint) ON DELETE CASCADE,
        kind TEXT NOT NULL, ask_id BIGINT NOT NULL, PRIMARY KEY (endpoint, kind, ask_id)
    )""",
)
DEFAULT_CATEGORIES = {"question": True, "fyi": True, "watched": False}
PUSH_HOSTS = frozenset({"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"})


def ensure_schema(db):
    for statement in SCHEMA:
        db.execute(statement)
    columns = tasks_storage.table_columns(db, "browser_push_subscriptions")
    for column in ("detailed_enrollment", "category_preferences"):
        if column not in columns:
            db.execute(f"ALTER TABLE browser_push_subscriptions ADD COLUMN {column} TEXT")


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
    selected = category_data(data["categories"]) if "categories" in data else {}
    preferences = encode_categories(enrollment, {**DEFAULT_CATEGORIES, **selected})
    db.execute("DELETE FROM browser_push_subscriptions WHERE session = ? AND endpoint <> ?", (session, endpoint))
    db.execute("""
        INSERT INTO browser_push_subscriptions
            (endpoint, recipient, session, p256dh, auth, expires_at, enrollment, detailed_enrollment, category_preferences)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (endpoint) DO UPDATE SET recipient = excluded.recipient, session = excluded.session,
            p256dh = excluded.p256dh, auth = excluded.auth, expires_at = excluded.expires_at,
            enrollment = excluded.enrollment, detailed_enrollment = excluded.detailed_enrollment,
            category_preferences = excluded.category_preferences
    """, (endpoint, owner, session, p256dh, auth, expiry, enrollment, enrollment if details else None, preferences))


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
        SELECT endpoint, enrollment, detailed_enrollment, category_preferences FROM browser_push_subscriptions
        WHERE session = ? AND recipient = ? AND (expires_at IS NULL OR expires_at > ?)
    """, (session, owner, int(time() * 1000))).fetchone()


def includes_details(row):
    # An older server can rotate an enrollment without knowing about this preference.
    return row is not None and row["detailed_enrollment"] == row["enrollment"]


def category_data(value):
    if (not isinstance(value, dict) or not value or value.keys() - DEFAULT_CATEGORIES.keys()
            or any(type(enabled) is not bool for enabled in value.values())):
        raise ValueError("Use true or false for question, fyi, or watched notification categories.")
    return value


def encode_categories(enrollment, selected):
    return json.dumps({"enrollment": enrollment, "selected": selected})


def categories(row):
    if row is not None and row["category_preferences"] is not None:
        saved = json.loads(row["category_preferences"])
        # An older server can rotate the enrollment while leaving these fields behind.
        if saved["enrollment"] == row["enrollment"]:
            return saved["selected"]
    return DEFAULT_CATEGORIES.copy()


def set_categories(db, owner, session, value):
    selected = category_data(value)
    current = enrollment(db, owner, session)
    if current is None:
        raise LookupError("Enable notifications in this browser first.")
    db.execute("UPDATE browser_push_subscriptions SET category_preferences = ? WHERE enrollment = ?", (
        encode_categories(current["enrollment"], {**categories(current), **selected}), current["enrollment"],
    ))


def remove_enrollment(db, value):
    db.execute("DELETE FROM browser_push_subscriptions WHERE enrollment = ?", (value,))


def pending_attention(db, ticket, ask_id, project):
    return db.execute(f"""
        SELECT recipient, sender, reason, intent, raised_at FROM attention_requests AS ask
        WHERE id = ? AND task_id = ? AND (recipient <> '' OR ({team_ask_scope("ask", "?")}))
        AND handled_at IS NULL AND canceled_at IS NULL AND remind_on IS NULL
    """, (ask_id, ticket, project)).fetchone()


def is_current_decision(task, ask_id):
    return task is not None and task["state"] == "human_review" and task["event_id"] == ask_id


def watched_event(db, owner, ticket, event):
    now = ledger.timestamp()
    return db.execute(f"""
        SELECT events.note, {watch_delivery.GOAL_COMPLETION_SQL} AS goal_completion
        FROM events WHERE events.id = ? AND events.task_id = ?
          AND (EXISTS (
              SELECT 1 FROM task_watches WHERE task_watches.task_id = events.task_id
                AND task_watches.watcher = ? AND {watches.INBOX_EVENT_SQL}
                AND {watches.TICKET_ACTIVITY_EVENT_FILTER}
          ) OR ({watch_delivery.GOAL_COMPLETION_SQL} AND NOT events.backfill AND EXISTS (
              SELECT 1 FROM goal_watches WHERE goal_watches.task_id = events.task_id
                AND goal_watches.watcher = ? AND {watches.GOAL_INBOX_EVENT_SQL}
          )))
          AND {activity_deletions.visible_sql(db)}
          AND NOT EXISTS (
              SELECT 1 FROM watched_fyi_receipts WHERE event_id = events.id AND recipient = ?
          )
          AND NOT EXISTS (
              SELECT 1 FROM watched_notification_deferrals
              WHERE event_id = events.id AND recipient = ? AND {REMINDER_DEFERRED}
          )
    """, (event, ticket, owner, owner, owner, owner, pacific_day(now), now)).fetchone()


def direct_notification(db, kind, ticket, ask_id, task, *, owner=None):
    if kind == "decision" and is_current_decision(task, ask_id):
        note = "" if activity_deletions.contains(db, ask_id) else task["note"]
        return task["waiting_on"], "question", note
    project = projects.row_project(task)
    if kind == "attention" and (ask := pending_attention(db, ticket, ask_id, project)) is not None:
        if not projects.current_cue(db, project, ask["raised_at"]):
            return None, None, None
        if ask["recipient"] == "" and owner is not None:
            if owner == ask["sender"] or ring1.dri_removed(db, project, owner):
                return None, None, None
            return owner, "question", ask["reason"]
        return ask["recipient"], ("fyi" if ask["intent"] == "fyi" else "question"), ask["reason"]
    return None, None, None


def pending_notification(db, kind, ticket, ask_id, owner, task):
    if task is None:
        return None, None, False
    project = projects.row_project(task)
    if kind != "attention" and not projects.current_cue(db, project, None, event=ask_id):
        return None, None, False
    if kind == "watched":
        event = watched_event(db, owner, ticket, ask_id)
        return ("watched", event["note"], event["goal_completion"]) if event is not None else (None, None, False)
    recipient, category, content = direct_notification(db, kind, ticket, ask_id, task, owner=owner)
    return (category, content, False) if recipient == owner else (None, None, False)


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
    if row is None or kind not in {"decision", "attention", "watched"} or ticket is None or ask_id is None:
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
    if kind == "decision" and db.execute(
        "SELECT 1 FROM decision_reminders WHERE request_event_id = ?", (ask_id,),
    ).fetchone():
        return None
    category, request_text, goal_completion = pending_notification(db, kind, ticket, ask_id, owner, task)
    if not categories(row).get(category):
        return None
    if goal_completion:
        href = watch_delivery.goal_outcome_href(projects.row_reference(task), projects.row_project(task), ask_id)
        generic_body = "A Goal you follow has a new outcome."
    elif kind == "watched":
        href = f"#event-{ask_id}-log"
        generic_body = "A ticket you follow has a new update."
    else:
        href = f"#task-{projects.anchor(task)}?{kind}-request={ask_id}"
        generic_body = "You have a new request."
    if includes_details(row):
        title, body = preview_text(task["title"], 120), preview_text(request_text, 220)
        if title and body:
            return {"title": title, "body": body, "href": href}
    return {"title": "Taskboard", "body": generic_body, "href": href}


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

    def submit(self, kind, ticket, ask_id, *, goal_only=False):
        try:
            self.executor.submit(self.deliver, kind, ticket, ask_id, goal_only=goal_only).add_done_callback(self.report_failure)
        except RuntimeError:
            self.app.logger.warning("Browser push delivery is unavailable.")

    def report_failure(self, result):
        if result.exception():
            self.app.logger.warning("Browser push delivery failed.")

    def deliver(self, kind, ticket, ask_id, *, goal_only=False):
        with self.app.app_context():
            db = self.database()
            task = ledger.find_task(db, ticket)
            if task is None or ring1.private(db, projects.row_project(task)):
                return
            expires_at = int(time() * 1000)
            if kind == "watched":
                category = "watched"
                table = "goal_watches" if goal_only else "task_watches"
                cutoff = watches.inbox_cutoff_sql(table)
                mode = watches.inbox_mode_sql(table)
                rows = db.execute(f"""
                    SELECT subscription.* FROM browser_push_subscriptions AS subscription
                    JOIN {table} ON {table}.watcher = subscription.recipient
                    WHERE {table}.task_id = ? AND {cutoff} < ? AND {mode}
                      AND (subscription.expires_at IS NULL OR subscription.expires_at > ?)
                """, (ticket, ask_id, expires_at)).fetchall()
            else:
                recipient, category, _ = direct_notification(db, kind, ticket, ask_id, task)
                if recipient is None:
                    return
                # A scoped Team request has an empty recipient. Recheck each human
                # at receipt claim and display, including project access and sender.
                if kind == "attention" and recipient == "":
                    rows = db.execute("""
                        SELECT * FROM browser_push_subscriptions WHERE expires_at IS NULL OR expires_at > ?
                    """, (expires_at,)).fetchall()
                else:
                    rows = db.execute("""
                        SELECT * FROM browser_push_subscriptions WHERE recipient = ?
                        AND (expires_at IS NULL OR expires_at > ?)
                    """, (recipient, expires_at)).fetchall()
            for row in rows:
                if categories(row)[category]:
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
                "SELECT enrollment, category_preferences FROM browser_push_subscriptions WHERE endpoint = ?",
                (row["endpoint"],),
            ).fetchone()
            if not current or current["enrollment"] != row["enrollment"]:
                return
            task = ledger.find_task(db, ticket)
            if task is None or ring1.private(db, projects.row_project(task)):
                return
            category, _, _ = pending_notification(db, kind, ticket, ask_id, row["recipient"], task)
            if not categories(current).get(category):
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
