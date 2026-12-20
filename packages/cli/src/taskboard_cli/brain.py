"""Refresh a private, read-only Markdown copy of shared Knowledge."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import tomllib
from uuid import uuid4

from taskboard_client import references


def document(url, item):
    key = item["key"]
    synced = datetime.now(timezone.utc).isoformat()
    content = (
        f'key = "{key}"\nboard = {json.dumps(url)}\nversion = {item["version"]}\n'
        f'modified_at = {json.dumps(item["modified_at"])}\nsynced_at = "{synced}"\n+++\n\n'
        f'# {item["title"]}\n\n[{key}]({url.rstrip("/")}/knowledge/{key})\n\n{item["brief"]}\n'
    ).encode()
    return f'+++\nsha256 = "{sha256(content).hexdigest()}"\n'.encode() + content


def saved_version(path, url):
    """A missing or changed header also counts as a local edit."""
    if path.is_symlink() or not path.is_file():
        return None
    raw = path.read_bytes()
    if not raw.startswith(b"+++\n"):
        return None
    header, end, _ = raw[4:].partition(b"\n+++\n")
    if not end:
        return None
    try:
        meta = tomllib.loads(header.decode())
    except ValueError:
        return None
    if (meta.get("board") == url and meta.get("key") == path.stem
            and meta.get("sha256") == sha256(raw[4:].partition(b"\n")[2]).hexdigest()):
        return meta.get("version")


def save(path, data, url, expected_version):
    with TemporaryDirectory(dir=path.parent) as scratch:
        temp = Path(scratch) / path.name
        temp.touch(mode=0o600)
        temp.write_bytes(data)
        if expected_version is None:
            try:
                path.hardlink_to(temp)
            except FileExistsError:
                return False
        elif saved_version(path, url) == expected_version:
            temp.replace(path)
        else:
            return False
        return True


def pull(board, url, root, project):
    filters = {"project": project} if project else {}
    index = board.invoke("pull-brain", filters)["items"]
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    entries = {}
    for item in index:
        key = item["key"]
        prefix, number = references.identifier(key)
        if key != f"{prefix}-{number}" or (project and project != prefix):
            raise ValueError("Unexpected Knowledge key in the index.")
        entries[key] = item
    previous = {}
    updated = unchanged = withdrawn = warnings = 0
    # Check each actual destination, including on case-insensitive filesystems.
    paths = {root / f"{key}.md" for key in entries}
    for path in sorted(paths | set(root.glob("*.md"))):
        if not path.exists() and not path.is_symlink():
            continue
        try:
            prefix, _ = references.identifier(path.stem)
        except ValueError:
            continue
        if project and prefix != project:
            continue
        item = entries.get(path.stem)
        version = saved_version(path, url)
        if version is None:
            print(f"Warning: {path} was modified locally or is unmanaged. Left untouched.", file=sys.stderr)
            warnings += 1
        elif not item:
            # The entry was archived, moved or is no longer visible. Preserve the old copy off the search path.
            folder = root / ".withdrawn"
            folder.mkdir(mode=0o700, exist_ok=True)
            path.rename(folder / f"{path.stem}-{version}-{uuid4().hex}.txt")
            withdrawn += 1
        elif item["version"] != version:
            previous[path.stem] = version
            continue
        else:
            unchanged += 1
        entries.pop(path.stem, None)
    for key in entries:
        rows = board.invoke("pull-brain", {**filters, "id": key})["items"]
        if len(rows) != 1 or rows[0]["key"] != key:
            raise ValueError(f"{key} changed visibility during sync. Run pull-brain again.")
        path = root / f"{key}.md"
        if save(path, document(url, rows[0]), url, previous.get(key)):
            updated += 1
        else:
            print(f"Warning: {path} was modified locally during download. Left untouched.", file=sys.stderr)
            warnings += 1
    return f"Knowledge: {updated} downloaded, {unchanged} unchanged, {withdrawn} withdrawn, {warnings} warnings."
