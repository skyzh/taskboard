from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

import test_tasks_service as service
from taskboard_server import ongoing_trace


PATH = "/api/v1/reports/ongoing-trace"
SESSION = "/api/v1/session"
BUILD = "a" * 40
ORIGIN = {"Origin": service.ORIGIN}
EVENT = dict(seq=1, ms=23, generation=2, request=4, source="tasks", phase="receive", page_index=0, filter_bits=0)
BATCH = dict(page="b" * 32, build=BUILD, events=[EVENT])


class OngoingTraceTest(unittest.TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.fixture = fixture = service.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.call = fixture.call
        self.config = dict(board_url=service.ORIGIN + service.BASE, server_id=service.SERVER,
                           viewer_subject=fixture.provider.people["Sam"]["sub"], build=BUILD,
                           expires_at=(ongoing_trace.now() + timedelta(minutes=5)).isoformat())

    def test_default_off_and_mismatched_config(self):
        app = self.fixture.app(portal_reader=True)
        client, _ = self.fixture.login(app, "Sam")
        self.assertNotIn("ongoing_trace", self.call(client, SESSION).json)
        self.call(client, PATH, status=404)
        self.call(client, PATH, method="POST", headers=ORIGIN, json=BATCH, status=404)
        for fields in [{}, dict(board_url="https://other.test"), dict(server_id="other"),
                       dict(build="c" * 40), dict(expires_at="2020-01-01T00:00:00Z"),
                       dict(expires_at="2099-01-01T00:00:00Z")]:
            raw = json.dumps({**self.config, **fields} if fields else {})
            self.assertIsNone(ongoing_trace.configure(raw, service.ORIGIN + service.BASE, service.SERVER, lambda: BUILD))

    def test_session_limits_and_cleanup(self):
        with patch("tasks_service.release_info", return_value={"commit": BUILD}):
            app = self.fixture.app(portal_reader=True, dev_ongoing_trace=json.dumps(self.config))
        viewer, _ = self.fixture.login(app, "Sam")
        self.assertEqual(self.call(viewer, SESSION).json["ongoing_trace"],
                         dict(origin=service.ORIGIN, expires_at=self.config["expires_at"], build=BUILD))
        for other in [app.test_client(), self.fixture.login(app, "Avery")[0], self.fixture.login(app, "Quinn")[0]]:
            self.assertNotIn("ongoing_trace", self.call(other, SESSION).json)
            self.call(other, PATH, status=404)
            self.call(other, PATH, method="POST", headers=ORIGIN, json=BATCH, status=404)
        self.call(viewer, PATH, method="POST", headers={"Origin": "https://wrong.test"}, json=BATCH, status=403)
        self.call(viewer, PATH, method="POST", headers={**ORIGIN, "Host": "wrong.test"}, json=BATCH, status=404)
        for invalid in [dict(title="text"), dict(ms=True), dict(visible=["T-1"]), dict(source="unknown"),
                        dict(added=list(range(257))), dict(seq=-1), dict(request=1.2)]:
            self.call(viewer, PATH, method="POST", headers=ORIGIN, status=400,
                      json=dict(BATCH, events=[dict(EVENT, **invalid)]))
        for invalid in [dict(page="url"), dict(build="c"*40), dict(events=[]), dict(events=[EVENT]*33)]:
            self.call(viewer, PATH, method="POST", headers=ORIGIN, status=400, json=dict(BATCH, **invalid))
        self.call(viewer, PATH, method="POST", headers=ORIGIN, status=413, json=dict(BATCH, page="a"*17000))
        self.assertEqual(self.call(viewer, PATH).json, {"batches": []})
        with patch.object(ongoing_trace, "Timer") as timer:
            self.call(viewer, PATH, method="POST", headers=ORIGIN, status=204, json=BATCH)
            timer.return_value.start.assert_called_once()
        response = self.call(viewer, PATH)
        self.assertTrue(response.cache_control.no_store)
        self.assertEqual(response.json, {"batches": [BATCH]})
        for _ in range(31):
            self.call(viewer, PATH, method="POST", headers=ORIGIN, status=204, json=dict(BATCH, events=[EVENT]*32))
        self.call(viewer, PATH, method="POST", headers=ORIGIN, status=429, json=dict(BATCH, events=[EVENT]*32))
        timer.call_args.args[1]()
        self.assertEqual(self.call(viewer, PATH).json, {"batches": []})
        with patch.object(ongoing_trace, "now", return_value=datetime.fromisoformat(self.config["expires_at"])):
            self.assertNotIn("ongoing_trace", self.call(viewer, SESSION).json)
            self.call(viewer, PATH, status=404)
            self.call(viewer, PATH, method="POST", headers=ORIGIN, json=BATCH, status=404)
