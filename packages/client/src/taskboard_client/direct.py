"""Use the shared Taskboard API over HTTPS."""

from datetime import datetime
from hashlib import sha256
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import stat
from tempfile import NamedTemporaryFile
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID
import webbrowser

from .connection import (
    APP_REJECTION, WORK_TICKET_HEADER, SharedBoard, SharedFeedbackError, SharedReadError, TEMPORARY_READ_STATUS,
    confirms_write, permission_denial, postgres_write_error, reply_json, response_feedback, work_ticket_context,
    write_retry_hint,
)
from .references import prefix as project_prefix


TOKEN = re.compile(r"tbpa_[A-Za-z0-9_-]{43}")
TEAM_CLAIM = re.compile(r"tbea_claim_[A-Za-z0-9_-]{43}")
TEAM_TOKEN = re.compile(r"tbea_[A-Za-z0-9_-]{43}")
TEAM_ADVANCE_FIELDS = {"id", "note", "transition", "details", "force_text", "force_text_reason"}
BOARD_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)*")
API_PATH = re.compile(r"/api/v1(?:/[A-Za-z0-9._~-]+)+")
ACTION_MANIFEST_PATH = "/.well-known/raft-agent-manifest.json"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, url):
        return None


def board_url(value):
    parsed = urlsplit(value)
    mount = parsed.path.rstrip("/")
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or "?" in value or "#" in value or parsed.port == 0
            or not BOARD_PATH.fullmatch(mount) or "//" in parsed.path
            or any(part in (".", "..") for part in mount.split("/"))
            or any(not char.isprintable() or char.isspace() or char == "\\" for char in value)):
        raise ValueError("Use the Taskboard HTTPS URL, including its mount path.")
    return f"{parsed.scheme}://{parsed.netloc}{mount}"


class BoardCredential:
    def __init__(self, base, *, enrollment_id=None):
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        self.directory = config / "taskboard" / "sessions"
        scope = base if enrollment_id is None else f"{base}\nteam-dri:{enrollment_id}"
        self.path = self.directory / (sha256(scope.encode()).hexdigest() + ".json")
        self.token_pattern = TOKEN if enrollment_id is None else TEAM_TOKEN

    def read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return None
        with os.fdopen(fd, encoding="utf-8") as saved:
            info = os.fstat(saved.fileno())
            if not stat.S_ISREG(info.st_mode) or (
                os.name == "posix" and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600)
            ):
                raise ValueError("The saved Taskboard credential must be an owner-only file.")
            token = reply_json(saved.read()).get("token")
        if not isinstance(token, str) or not self.token_pattern.fullmatch(token):
            raise ValueError("The saved Taskboard credential is invalid. Run Taskboard login again.")
        return token

    def save(self, token):
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        info = self.directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or (
            os.name == "posix" and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700)
        ):
            raise ValueError("The Taskboard session directory must be owner-only (0700).")
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory, delete=False) as temporary:
            path = Path(temporary.name)
            try:
                json.dump({"token": token}, temporary)
                temporary.flush()
                os.fsync(temporary.fileno())
                temporary.close()
                os.replace(path, self.path)
            finally:
                path.unlink(missing_ok=True)

    def clear(self):
        self.path.unlink(missing_ok=True)


class DirectBoard(SharedBoard):
    action_prefix = "/api/v1/raft/"
    authentication_error = "Sign in with `tasks --shared --url BOARD login`, or use trusted tailnet access."

    def __init__(self, base, *, opener=None, local_dri=None):
        self.base = board_url(base)
        parsed = urlsplit(self.base)
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.credentials = BoardCredential(self.base)
        self.opener = opener or build_opener(NoRedirect())
        if local_dri is not None and not re.fullmatch(r"local-dri:[0-9a-f-]{36}", local_dri):
            raise ValueError("Use the Local DRI ID shown in Taskboard Integrations.")
        self.local_dri = local_dri

    def action_manifest(self, expected_url):
        if expected_url != self.base + ACTION_MANIFEST_PATH:
            raise RuntimeError("The signed context did not name this board's action manifest.")
        status, data = self.request(ACTION_MANIFEST_PATH, authenticate=False)
        if status != 200:
            raise RuntimeError(f"Could not read the Taskboard action manifest (HTTP {status}).")
        return data.get("actions")

    def request(self, path, method="GET", body=None, *, authenticate=True, token=None):
        headers = {"Accept": "application/json"}
        if method != "GET":
            headers["Origin"] = self.origin
        if body is not None:
            headers["Content-Type"] = "application/json"
        if self.local_dri is not None:
            headers["X-Taskboard-Local-DRI"] = self.local_dri
        if authenticate:
            headers.update(self.authentication_headers(token))
        data = json.dumps(body).encode() if body is not None else None
        try:
            with self.opener.open(Request(self.base + path, data, headers, method=method), timeout=20) as response:
                return response.status, reply_json(response.read().decode("utf-8"))
        except HTTPError as error:
            with error:
                return error.code, reply_json(error.read().decode("utf-8", errors="replace"))
        except (TimeoutError, URLError) as error:
            if method == "GET":
                raise SharedReadError("Could not reach Taskboard. Check the server URL and whether it is running.",
                                      reason="transport", retryable=True) from error
            raise RuntimeError("Shared write outcome unknown. Read the record before retrying.") from error

    def authentication_headers(self, token):
        token = token or self.credentials.read()
        headers = {"Authorization": f"Bearer {token}"} if token else {"X-Taskboard-Personal-Agent": "1"}
        if context := work_ticket_context():
            headers[WORK_TICKET_HEADER] = context
        return headers

    def login(self):
        verifier = token_urlsafe(32)
        challenge = sha256(verifier.encode()).hexdigest()
        approval_url = f"{self.base}/#integrations?cli={challenge}"
        print(f"Approve Taskboard CLI sign-in with code {challenge[:8].upper()} at {approval_url}", flush=True)
        webbrowser.open(approval_url)
        deadline = monotonic() + 300
        endpoint = "/api/v1/personal-agents/cli-exchange"
        while monotonic() < deadline:
            status, result = self.request(endpoint, "POST", {"verifier": verifier}, authenticate=False)
            if status == 202:
                sleep(2)
                continue
            token = result.get("token")
            if status == 200 and isinstance(token, str) and TOKEN.fullmatch(token):
                self.credentials.save(token)
                return f"Signed in to {self.base}/"
            raise RuntimeError("Taskboard could not complete this sign-in. Run login again.")
        raise RuntimeError("The Taskboard sign-in request expired. Run login again.")

    def logout(self):
        token = self.credentials.read()
        if token:
            status, _ = self.request("/api/v1/personal-agents/cli-logout", "POST", token=token)
            if status != 204:
                raise RuntimeError("Taskboard could not revoke the saved sign-in. Try logout again.")
            self.credentials.clear()
        return f"Signed out of {self.base}/"

    def api(self, path, method, body=None):
        parsed = urlsplit(path)
        if (parsed.scheme or parsed.netloc or "#" in path or not API_PATH.fullmatch(parsed.path)
                or any(part in (".", "..") for part in parsed.path.split("/"))
                or any(not char.isprintable() or char.isspace() for char in path)):
            raise ValueError("Provide an /api/v1/ path and an optional encoded query.")
        if parsed.path.startswith("/api/v1/personal-agents/cli-"):
            raise ValueError("Use the Taskboard login or logout command for CLI sign-in.")
        action = None
        if method == "POST" and parsed.path.startswith(self.action_prefix):
            action = parsed.path.removeprefix(self.action_prefix)
        retry_hint = write_retry_hint(action, body) if action else None
        try:
            status, result = self.request(path, method, body)
        except (ConnectionError, IncompleteRead) as error:
            if action == "record-checkpoint" and retry_hint:
                raise RuntimeError(retry_hint) from error
            raise
        except RuntimeError as error:
            if retry_hint:
                raise RuntimeError(retry_hint) from error
            raise
        if not 200 <= status < 300:
            feedback = response_feedback(result) if status in APP_REJECTION - {401, 403} else []
            if status == 401:
                message = f"{self.authentication_error} (HTTP 401)"
            elif status == 403:
                reason = permission_denial(result, unselected_local=(
                    self.local_dri is None and parsed.path.startswith("/api/v1/raft/")
                ))
                message = f"{reason} (HTTP 403)"
            elif status in TEMPORARY_READ_STATUS:
                message = f"Taskboard is temporarily unavailable (HTTP {status}). Retry the read when available."
            else:
                message = result.get("error") if status in APP_REJECTION else None
                message = " ".join(message.split())[:300] if isinstance(message, str) else f"Taskboard returned HTTP {status}."
            if method == "GET":
                raise SharedReadError(message, reason=f"http-{status}", retryable=status in TEMPORARY_READ_STATUS,
                                      status=status if feedback else None, feedback=feedback)
            if status not in APP_REJECTION:
                reason = postgres_write_error(status, result, action, body) or retry_hint or (
                    "Shared write outcome unknown. Read the record before retrying."
                )
                raise RuntimeError(f"{reason} (HTTP {status})")
            if feedback:
                raise SharedFeedbackError(message, status=status, feedback=feedback)
            raise RuntimeError(message)
        return result

    def invoke(self, action, params=None, *, write=False):
        path = self.action_prefix + action
        if write:
            response = self.api(path, "POST", params or {})
            if not confirms_write(self, action, params, response):
                retry_hint = write_retry_hint(action, params)
                raise RuntimeError(retry_hint or "Shared write outcome unknown. Read the record before retrying.")
            return response
        query = urlencode(params or {})
        return self.api(f"{path}?{query}" if query else path, "GET")


class TeamBoard(DirectBoard):
    """Send Team DRI actions with the selected board's enrollment session."""

    action_prefix = "/api/v1/external-agents/actions/"
    project_transitions = False
    authentication_error = "Sign in with a fresh enrollment claim using `login --claim-stdin` for this Team DRI."

    def __init__(self, base, enrollment_id, *, opener=None):
        super().__init__(base, opener=opener)
        try:
            self.enrollment_id = str(UUID(enrollment_id))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("Use the Team DRI enrollment UUID shown by Taskboard.") from None
        self.credentials = BoardCredential(self.base, enrollment_id=self.enrollment_id)

    def authentication_headers(self, token):
        token = token or self.credentials.read()
        if not token or not TEAM_TOKEN.fullmatch(token):
            raise RuntimeError(self.authentication_error)
        return {"Authorization": f"Bearer {token}"}

    def login(self, claim):
        if not isinstance(claim, str) or not TEAM_CLAIM.fullmatch(claim):
            raise ValueError("Provide a fresh Taskboard enrollment claim on standard input.")
        try:
            status, result = self.request("/api/v1/external-agents/claim", "POST", {
                "claim": claim, "enrollment_id": self.enrollment_id,
            }, authenticate=False)
        except RuntimeError as error:
            raise RuntimeError("Could not confirm the Team DRI claim exchange. Ask the enrollment manager for a fresh claim.") from error
        if status != 200:
            raise RuntimeError(f"Taskboard rejected the enrollment claim (HTTP {status}).")
        token, principal, project = (result.get(key) for key in ("token", "principal", "project"))
        try:
            confirmed = (result.get("id") == self.enrollment_id
                         and isinstance(token, str) and TEAM_TOKEN.fullmatch(token)
                         and isinstance(principal, str) and 0 < len(principal) <= 160 and principal.isprintable()
                         and isinstance(project, str) and project_prefix(project) == project
                         and datetime.fromisoformat(result["expires_at"]).utcoffset() is not None)
        except (KeyError, TypeError, ValueError):
            confirmed = False
        if not confirmed:
            raise RuntimeError("Taskboard did not confirm a session for this Team DRI enrollment.")
        self.credentials.save(token)
        return f"Signed in as Team DRI for {project} on {self.base}/"

    def logout(self):
        self.credentials.clear()
        return f"Removed the saved Team DRI session for {self.base}/. An enrollment manager can revoke access."

    def api(self, path, method, body=None):
        prefix, action = self.action_prefix, urlsplit(path).path
        if not action.startswith(prefix) or not re.fullmatch(r"[a-z][a-z0-9-]*", action.removeprefix(prefix)):
            raise ValueError("Use this Team DRI's signed action endpoint.")
        if not self.project_transitions and action == prefix + "advance-task" and body and body.keys() - TEAM_ADVANCE_FIELDS:
            raise ValueError("For Team DRI Start and Done, use a ticket, a note, and optional --details or --force-text.")
        return super().api(path, method, body)
