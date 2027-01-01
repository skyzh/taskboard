"""One normalized PNG per project, with an address that changes on replacement."""

import tasks_storage
from base64 import b64decode, b64encode
from hashlib import sha256
import json

import tasks_profiles as profiles


SETTING = "project-icon:"
DIGEST_SQL = f"""(SELECT {tasks_storage.json_value('value', 'digest')} FROM board_settings
                  WHERE key = '{SETTING}' || projects.prefix)"""


def save(db, project, contents):
    png = profiles.avatar_png(contents)
    digest = sha256(png).hexdigest()
    value = json.dumps({"digest": digest, "png": b64encode(png).decode("ascii")})
    changed = db.execute("""
        INSERT INTO board_settings (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        WHERE board_settings.value <> excluded.value
    """, (SETTING + project, value)).rowcount
    return digest, changed


def read(db, project, digest):
    row = db.execute("SELECT value FROM board_settings WHERE key = ?", (SETTING + project,)).fetchone()
    if row is not None:
        saved = json.loads(row["value"])
        if digest == saved["digest"]:
            return b64decode(saved["png"])
    return None
