"""Recipient-scoped storage for the managed sender's exact Inbox envelopes.

The worker passes a leased board connection. Never hold its transaction while
contacting Raft. A pending attempt's deadline also prevents a second service
from submitting the same bytes until the existing retry window opens.
"""

from base64 import b64decode, b64encode
import json

import tasks_storage as storage


def scope_key(saved, project):
    """Stable across host moves. The sender verifies its binding before use."""
    return json.dumps([saved["board"], saved["server"], saved["recipient"], project], separators=(",", ":"))


def _encode(row):
    fields = dict(row)
    key = fields.pop("event_key")
    members = fields.pop("members")
    document = fields.pop("document")
    if json.loads(document)["externalEventId"] != key:
        raise ValueError("Sender journal envelope disagrees with its receipt key.")
    return key, b64encode(document).decode("ascii"), members, json.dumps(fields, allow_nan=False)


def _decode(row):
    if row is None:
        return None
    key, document, members, metadata = row
    return dict(json.loads(metadata), event_key=key, document=b64decode(document, validate=True), members=members)


class Journal:
    def __init__(self, db, scope):
        self.db = db
        self.scope = scope

    def _sender(self):
        row = self.db.execute("SELECT metadata FROM sender_journal_scopes WHERE scope = ?", (self.scope,)).fetchone()
        if not row:
            raise ValueError("Initialize or import the managed sender journal first.")
        return json.loads(row[0])

    def sender(self):
        with storage.read(self.db):
            return self._sender()

    def _initialize(self, saved, marker, number=0, submitted_at=None):
        metadata = dict(saved, marker=marker, recovery_number=number, last_recovery=submitted_at)
        if not self.db.execute("""
            INSERT INTO sender_journal_scopes (scope, metadata) VALUES (?, ?) ON CONFLICT DO NOTHING
        """, (self.scope, json.dumps(metadata, allow_nan=False))).rowcount:
            raise ValueError("Cannot replace an existing sender journal.")

    def initialize(self, binding, through, marker, project):
        saved = dict(zip(("ledger", "board", "server", "recipient", "owner", "app", "subscription"),
                         binding, strict=True))
        if scope_key(saved, project) != self.scope:
            raise ValueError("Wrong sender journal scope.")
        saved.update(through_event=through, attempt_event=None, attempts=0, first_attempt=None,
                     retry_at=0, renewed=0, stopped=None)
        with storage.write(self.db):
            self._initialize(saved, marker)

    def _save(self, saved):
        self.db.execute("UPDATE sender_journal_scopes SET metadata = ? WHERE scope = ?",
                        (json.dumps(saved, allow_nan=False), self.scope))

    def validate_mode(self, marker):
        """Pin a fresh pilot atomically. Never reinterpret another mode's pending attempts."""
        saved = self.sender()
        if saved["marker"] == marker:
            return
        if saved["marker"] is None and type(marker) is int and marker > 0:
            with storage.write(self.db):
                current = self._sender()
                if current["marker"] is None:
                    current["marker"] = marker
                    self._save(current)
                    return
                if current["marker"] == marker:
                    return
        raise ValueError("Use the journal bound to this sender mode and pilot event.")

    def advance(self, snapshot, **fields):
        """Only the service which still owns this singleton attempt may change it."""
        with storage.write(self.db):
            current = self._sender()
            if current != snapshot:
                return False
            if fields.get("attempt_event") is not None and (current["stopped"] or self._get() or self._get(slot="recovery")):
                return False
            current.update(fields)
            self._save(current)
            snapshot.update(fields)
            return True

    def update_sender(self, *, retry_at=0, stopped=None):
        with storage.write(self.db):
            saved = self._sender()
            saved["retry_at"] = max(saved["retry_at"], retry_at)
            if stopped:
                saved["stopped"] = stopped
            self._save(saved)

    def observed_in_transaction(self):
        rows = self.db.execute("SELECT members, metadata FROM sender_journal WHERE scope = ? AND slot IS NULL",
                               (self.scope,))
        return {(member["kind"], member["key"]) for exact, metadata in rows
                if json.loads(metadata).get("lane") != "recovery" for member in json.loads(exact)}

    def _get(self, *, slot="active", history=None):
        sql = "SELECT event_key, document, members, metadata FROM sender_journal WHERE scope = ? AND "
        if history is not None:
            result = self.db.execute(sql + "slot IS NULL AND event_key = ?", (self.scope, history))
        else:
            result = self.db.execute(sql + "slot = ?", (self.scope, slot))
        return _decode(result.fetchone())

    def pending(self, *, recovery=False):
        with storage.read(self.db):
            return self._get(slot="recovery" if recovery else "active")

    def history(self, key):
        with storage.read(self.db):
            return self._get(history=key)

    def _insert(self, row, slot):
        key, document, members, metadata = _encode(row)
        return self.db.execute("""
            INSERT INTO sender_journal (scope, event_key, slot, document, members, metadata)
            VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
        """, (self.scope, key, slot, document, members, metadata)).rowcount == 1

    def prepare(self, row):
        """Freeze the chosen InboxBatchDelivery row. Only the winner may proceed."""
        with storage.write(self.db):
            saved = self._sender()
            if saved["stopped"] or saved["attempt_event"] is not None or not self._insert(row, "active"):
                return False
            if row.get("lane") == "recovery":
                if row["recovery_number"] != saved["recovery_number"] + 1:
                    raise ValueError("Recovery sequence changed.")
                saved["recovery_number"] = row["recovery_number"]
                self._save(saved)
            return True

    def _update(self, row, slot="active"):
        key, _, _, metadata = _encode(row)
        self.db.execute("""
            UPDATE sender_journal SET metadata = ?, slot = ?
            WHERE scope = ? AND event_key = ? AND slot = 'active'
        """, (metadata, slot, self.scope, key))

    def claim(self, key, *, now, retry_at, expected_attempts=None):
        """Return the frozen attempt, or None when already claimed or settled."""
        if not retry_at > now:
            raise ValueError("Choose a future retry deadline.")
        with storage.write(self.db):
            saved = self._sender()
            if saved["stopped"] or saved["attempt_event"] is not None or saved["retry_at"] > now:
                return None
            row = self._get()
            if (not row or row["event_key"] != key or row["accepted_at"] is not None
                    or row["retry_at"] > now
                    or (expected_attempts is not None and row["attempts"] != expected_attempts)):
                return None
            row.update(attempts=row["attempts"] + 1, retry_at=retry_at, sending_until=retry_at, claimed_at=now)
            self._update(row)
            return row

    def _attempt(self, claimed):
        row = self._get()
        if row is None or row["event_key"] != claimed["event_key"] or row["attempts"] != claimed["attempts"]:
            return None
        return row

    def submitted(self, claimed, at):
        with storage.write(self.db):
            row = self._attempt(claimed)
            if not row or row["accepted_at"] is not None:
                return False
            if row.get("lane") == "recovery" and row.get("submitted_at") is None:
                saved = self._sender()
                saved["last_recovery"] = at
                self._save(saved)
            if not row["submitted"]:
                row.update(submitted=1, submitted_at=at)
                self._update(row)
            return True

    def restore(self, claimed, previous, *, cancel=False):
        with storage.write(self.db):
            row = self._attempt(claimed)
            if not row or row["accepted_at"] is not None:
                return False
            row["submitted"] = previous["submitted"]
            if cancel:
                row.update(attempts=previous["attempts"], retry_at=previous["retry_at"])
                row.pop("sending_until", None)
            self._update(row)
            return True

    def discard(self, previous):
        with storage.write(self.db):
            row = self._attempt(previous)
            if row and not row["submitted"] and not row["accepted_at"]:
                self.db.execute("DELETE FROM sender_journal WHERE scope = ? AND slot = 'active'", (self.scope,))

    def accepted(self, claimed, at, *, presence, delivery):
        with storage.write(self.db):
            row = self._attempt(claimed)
            if not row or not row["submitted"] or row["accepted_at"] is not None:
                return None
            row.update(accepted_at=at, presence=presence, delivery=delivery)
            row.pop("sending_until", None)
            self._update(row)
            return row

    def retry(self, claimed, *, retry_at, renewed):
        with storage.write(self.db):
            row = self._attempt(claimed)
            if not row or row["accepted_at"] is not None:
                return False
            row.update(retry_at=retry_at, renewed=int(renewed))
            row.pop("sending_until", None)
            self._update(row)
            return True

    def finish(self, claimed, *, acceptance, observed_at, presence=None, delivery=None, record=None):
        """Record item receipts via record(db, row) in the same transaction."""
        if acceptance not in ("accepted", "unknown"):
            raise ValueError("Expected an accepted or unknown observation.")
        with storage.write(self.db):
            row = self._attempt(claimed)
            if not row or not row["submitted"]:
                return False
            if row["accepted_at"] and acceptance != "accepted":
                raise ValueError("An accepted delivery cannot be downgraded.")
            row.update(acceptance=acceptance, observed_at=observed_at)
            row.pop("sending_until", None)
            if acceptance == "accepted":
                row["accepted_at"] = row["accepted_at"] or observed_at
                if presence is not None:
                    row["presence"] = presence
                if delivery is not None:
                    row["delivery"] = delivery
            if record:
                record(self.db, row)
            self._update(row, None)
            return True

    def move_recovery(self, *, suspend):
        source, target = ("active", "recovery") if suspend else ("recovery", "active")
        with storage.write(self.db):
            row = self._get(slot=source)
            if not row or row.get("lane") != "recovery" or self._get(slot=target):
                return False
            self.db.execute("UPDATE sender_journal SET slot = ? WHERE scope = ? AND slot = ?",
                            (target, self.scope, source))
            return True

    def import_legacy(self, state, *, project):
        with storage.write(self.db):
            return self.import_in_transaction(state, project=project)

    def import_in_transaction(self, state, *, project):
        """Import a stopped sender's validated, locked journal without replaying it."""
        saved = state.execute("SELECT * FROM sender WHERE singleton = 1").fetchone()
        if saved is None or scope_key(saved, project) != self.scope:
            raise ValueError("Wrong sender journal scope.")
        auxiliary = (
            ("inbox_batch_lanes", "lane, recovery_number, ready_age, submitted_at", None),
            ("inbox_batch_presence", "gate, observed_at", "presence"),
            ("inbox_batch_delivery", "requested_delivery, effective_delivery, delivery_warnings", "delivery"),
        )
        tables = [(name, fields, label) for name, fields, label in auxiliary if storage.has_table(state, name)]
        marker = state.execute("SELECT event FROM pilot").fetchone() if storage.has_table(state, "pilot") else None
        if marker and marker[0] is not None and marker[0] > 0 and saved["attempt_event"] not in (None, marker[0]):
            raise ValueError("The pending attempt is not for the pinned pilot event.")
        number, submitted_at = (0, None)
        if storage.has_table(state, "inbox_batch_lanes"):
            number, submitted_at = state.execute("""
                SELECT COALESCE(MAX(recovery_number), 0), MAX(submitted_at)
                FROM inbox_batch_lanes WHERE lane = 'recovery'
            """).fetchone()
        self._initialize(saved, marker[0] if marker else "legacy", number, submitted_at)
        count = 0
        for table, slot in (("inbox_batch", "active"), ("inbox_recovery_pending", "recovery"),
                            ("inbox_batch_history", None)):
            if not storage.has_table(state, table):
                continue
            for original in state.execute(f"SELECT * FROM {table}"):
                row = dict(original)
                if slot:
                    row.setdefault("ready_order_at", None)
                    row.setdefault("online_ready", 0)
                for name, fields, label in tables:
                    item = state.execute(f"SELECT {fields} FROM {name} WHERE event_key = ?",
                                         (row["event_key"],)).fetchone()
                    if item is not None:
                        if label is None:
                            row.update(dict(item))
                        else:
                            row[label] = list(item)
                if not self._insert(row, slot):
                    raise ValueError("Conflicting legacy sender journal rows.")
                count += 1
        return count


def for_scope(db, scope):
    _, board, server, recipient, _, _ = scope.binding(db)
    return Journal(db, scope_key(dict(board=board, server=server, recipient=recipient), scope.project))


def state_factory(path, ledger_path, *, db, scope):
    """Use the runtime's existing lease. Neither path selects a local journal."""
    from contextlib import nullcontext
    from taskboard_server.managed_ready import saved_binding

    with storage.read(db):
        state = for_scope(db, scope)
        if not db.execute("SELECT 1 FROM sender_journal_scopes WHERE scope = ?", (state.scope,)).fetchone():
            if path is not None and path.exists():
                raise ValueError("Import the existing sender journal before enabling shared delivery.")
            raise FileNotFoundError("Initialize or import the enrolled sender.")
        if saved_binding(state._sender()) != scope.binding(db):
            raise ValueError("Managed Ready sender scope changed.")
    return nullcontext(state)


def initialize_state(path, db, scope, *, pilot=False, sampled=False):
    from taskboard_server.managed_ready import initialize

    with storage.read(db):
        state = for_scope(db, scope)
    return initialize(state, db, scope, pilot=pilot, sampled=sampled)
