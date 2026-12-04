"""Resolve built-in marks for ticket Sources."""

from dataclasses import dataclass
from urllib.parse import urlsplit


ICONS = frozenset({"github", "raft", "stamp", "slack", "taskboard", "link"})
HOST_ICONS = {
    "github.com": "github",
    "app.raft.build": "raft",
    "raft.build": "raft",
    "stamp.build": "stamp",
    "slack.com": "slack",
}
DEFAULT_PORTS = {"http": 80, "https": 443}
REFERENCE_SCHEMES = (*DEFAULT_PORTS, "slack")


@dataclass(frozen=True)
class PrefixRule:
    origin: tuple[str, str, int]
    path: str
    icon: str

    def matches(self, origin, path):
        return self.origin == origin and (path == self.path or path.startswith(self.path + "/"))


def _browser_path(path):
    """Match the navigated path while keeping encoded separators as segment text."""
    if not path:
        return path
    segments = path.split("/")[1:]
    resolved = []
    for segment in segments:
        dot = segment.lower().replace("%2e", ".")
        if dot == "..":
            if resolved:
                resolved.pop()
        elif dot != ".":
            resolved.append(segment)
    if dot in (".", ".."):
        resolved.append("")
    return "/" + "/".join(resolved)


def _web_location(url):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    if (parsed.scheme not in DEFAULT_PORTS or not parsed.hostname
            or parsed.username is not None or parsed.password is not None):
        return None
    return (parsed.scheme, parsed.hostname,
            port if port is not None else DEFAULT_PORTS[parsed.scheme]), _browser_path(parsed.path)


def parse_rules(rows):
    """Validate administrator prefix rules and order the most specific first."""
    if rows is None:
        return ()
    if not isinstance(rows, list):
        raise ValueError("Use source_icon_rules entries with prefix and icon.")
    rules = {}
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"prefix", "icon"}:
            raise ValueError("Each source_icon_rules entry needs prefix and icon.")
        icon = row["icon"]
        if not isinstance(icon, str) or icon not in ICONS:
            raise ValueError("Choose a source icon from github, raft, stamp, slack, taskboard, or link.")
        prefix = row["prefix"]
        location = _web_location(prefix)
        if location is None or any(character.isspace() or character in "?#" for character in prefix):
            raise ValueError("Use an HTTP or HTTPS source icon prefix without credentials, queries, or fragments.")
        origin, path = location
        path = path.removesuffix("/")
        key = origin, path
        if key in rules:
            raise ValueError("Remove duplicate source icon prefixes.")
        rules[key] = PrefixRule(origin, path, icon)
    return tuple(sorted(rules.values(), key=lambda rule: len(rule.path), reverse=True))


def taskboard_prefix(base):
    """Match the configured public origin and mount of this board."""
    if location := _web_location(base):
        origin, path = location
        return PrefixRule(origin, path.removesuffix("/"), "taskboard")
    return None


def resolve(url, saved_icon=None, rules=(), *, taskboard=None):
    location = _web_location(url)
    if location is None:
        if isinstance(url, str) and url.lower().startswith("slack:"):
            return saved_icon if saved_icon in ICONS else "slack"
        return "link"
    origin, path = location
    for rule in rules:
        if rule.matches(origin, path):
            return rule.icon
    if saved_icon in ICONS:
        return saved_icon
    if taskboard is not None and taskboard.matches(origin, path):
        return taskboard.icon
    host = origin[1]
    if host.endswith(".slack.com"):
        return "slack"
    return HOST_ICONS.get(host, "link")
