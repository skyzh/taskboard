"""Receipts for signed ticket creation. The ledger writer serializes lookup and insert."""

from dataclasses import dataclass
from hashlib import sha256
import json

import tasks_storage
from taskboard_server.migrations import requester_reviews, summary_owner, ticket_receipts


@dataclass(frozen=True)
class Intent:
    key_digest: str
    payload_digest: str

    @classmethod
    def from_request(cls, key, args, data, links):
        payload = [args.project, args.title, args.step, args.brief or "",
                   data.get("origin"), data.get("origin_ticket"), links]
        return cls(sha256(key.encode()).hexdigest(), sha256(json.dumps(payload).encode()).hexdigest())

    def replay(self, db, args):
        revision = db.execute(f"SELECT version_num FROM {tasks_storage.SCHEMA_REVISION_TABLE}").fetchone()
        supported = (ticket_receipts.REVISION, summary_owner.REVISION, requester_reviews.REVISION,
                     ticket_receipts.RESTORED)
        if not revision or revision[0] not in supported or not tasks_storage.has_table(db, ticket_receipts.TABLE):
            raise ValueError("Upgrade the board to revision 0025 before using ticket creation keys.")
        row = db.execute("""
            SELECT payload_digest, ticket_key, receipt, tasks.project_prefix
            FROM ticket_create_receipts JOIN tasks ON tasks.id = ticket_create_receipts.task_id
            WHERE actor = ? AND key_digest = ?
        """, (args.by, self.key_digest)).fetchone()
        if row is None:
            return None
        if row["payload_digest"] != self.payload_digest:
            raise ValueError("This request key already identifies a different ticket creation.")
        if row["project_prefix"] != args.project:
            raise ValueError("The ticket has moved. Check the original ticket before continuing.")
        args.created_key = row["ticket_key"]
        return row["receipt"]

    def save(self, db, args, number, receipt):
        db.execute("""
            INSERT INTO ticket_create_receipts (actor, key_digest, payload_digest, task_id, ticket_key, receipt)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (args.by, self.key_digest, self.payload_digest, number, args.created_key, receipt))
