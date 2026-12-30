"""Send one separately journaled nudge per observed Ready backlog episode."""

from datetime import datetime, timezone
import json

from taskboard_server import ready_backlog_state as journal
from taskboard_server.managed_ready import (
    _DELAY,
    _AppDeliveryPaused,
    _DeliveryEnrollmentChanged,
    _SampledChoiceChanged,
    _SampledStopRequested,
    _Unauthorized,
)
from taskboard_server.managed_ready_grant import GrantStopped, RaftRetry
from taskboard_server.ready_raft import ReadyEventSendError, send_inbox_event
from taskboard_server.sender_poll_timing import timed
import tasks_app_wake_activity as app_wake_activity
from tasks_queries import BoardQueries
import tasks_ring1 as ring1
from tasks_storage import read


class ReadyBacklogDelivery:
    def __init__(self, sender, effective_settings):
        self.sender = sender
        self.settings = effective_settings
        journal.initialize(sender.state)

    @staticmethod
    def document(saved, project, episode):
        key = journal.event_key(saved, project, episode)
        return json.dumps({
            "kind": "event",
            "summary": (
                "Your Taskboard Ready queue is above the delegation threshold. Check signed Inbox, "
                "delegate independent work, or batch related tickets into one subagent assignment."
            ),
            "externalEventId": key,
            "delivery": "wake",
        }).encode()

    def _now(self):
        return datetime.fromtimestamp(self.sender.clock(), timezone.utc)

    def _status(self, board, project, count):
        settings = self.settings(board.db, project)
        return settings["ready_backlog_enabled"], count > settings["ready_backlog_threshold"]

    @timed("ready_count")
    def _counts(self, board, owner, project=None):
        at = self._now().isoformat(timespec="seconds").replace("+00:00", "Z")
        return board.owned_ready_counts(owner, at=at, project=project)

    def _paused(self, owner, project):
        sender = self.sender
        return app_wake_activity.status(
            sender.db, owner, project, now=self._now(), quiet_inbox=sender.app_delivery == "inbox",
        )["paused"]

    def tick(self, saved):
        sender = self.sender
        board = BoardQueries(sender.db, saved["board"], principal=saved["owner"])
        try:
            with read(sender.db):
                sender._check_subscription(saved)
                sender._check_history(saved)
                scope = None if sender.scope.board_wide else sender.scope.project
                projects = board.report_projects() if scope is None else [scope]
                counts = self._counts(board, saved["owner"], project=scope)
                observations = [
                    (project, *self._status(board, project, counts.get(project, 0)))
                    for project in projects if ring1.visible(sender.db, project, saved["owner"])
                ]
            paused = sender.paused_project()
            candidate = None
            for project, enabled, above in observations:
                if (project == paused or not enabled) and above:
                    continue
                row = journal.observe(sender.state, project, above,
                                      make_document=lambda episode: self.document(saved, project, episode))
                if candidate is None and enabled and row is not None and row.pending and sender.clock() >= row.retry_at:
                    with read(sender.db):
                        if not self._paused(saved["owner"], project):
                            candidate = row
            if candidate is not None:
                self._send(board, saved, candidate)
        except (_AppDeliveryPaused, _DeliveryEnrollmentChanged, _SampledChoiceChanged, _SampledStopRequested):
            return
        except GrantStopped:
            # The ordinary lane reports a stopped grant on its next poll.
            return

    def _send(self, board, saved, candidate):
        sender = self.sender
        project, episode = candidate.project, candidate.episode

        def preflight():
            if sender.stop_requested is not None and sender.stop_requested():
                raise _SampledStopRequested
            if project == sender.paused_project():
                raise _SampledChoiceChanged
            with read(sender.db):
                sender._check_subscription(saved)
                sender._check_history(saved)
                sender._check_app_delivery_pause(saved)
                if not ring1.visible(sender.db, project, saved["owner"]):
                    raise _SampledChoiceChanged
                counts = self._counts(board, saved["owner"], project=project)
                enabled, above = self._status(board, project, counts.get(project, 0))
                if not (enabled and above):
                    raise _SampledChoiceChanged
                if self._paused(saved["owner"], project):
                    raise _AppDeliveryPaused

        deadline = candidate.retry_at

        def submit(request):
            nonlocal deadline
            preflight()
            now = sender.clock()
            deadline = now + _DELAY
            if not journal.claim(sender.state, candidate, now, deadline):
                raise _SampledChoiceChanged
            if project == sender.paused_project():
                raise _SampledChoiceChanged
            status, response = sender.grant.event_transport(request, isolated_retry=True)
            if status == 401:
                raise _Unauthorized
            return status, response

        try:
            token = sender.grant.token(preflight=preflight)
            send_inbox_event(candidate.document, access_token=token, transport=submit)
        except _Unauthorized:
            sender.grant.invalidate()
        except RaftRetry as error:
            journal.retry(sender.state, project, episode, sender.clock() + max(error.delay, _DELAY), expected=deadline)
        except ReadyEventSendError:
            pass
        else:
            journal.accept(sender.state, project, episode, expected=deadline,
                           receipt=(saved["owner"], self._now().isoformat()))
