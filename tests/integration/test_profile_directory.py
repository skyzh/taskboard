"""Check the optional wire format against the same authorized, populated read."""

from argparse import Namespace
from contextlib import closing
from unittest.mock import patch

import tasks_core as ledger
import tasks_profiles as profiles
from tasks_storage import write
import test_tasks_service as fixtures


class ProfileDirectoryTest(fixtures.BackendTestCase):
    def test_reports_and_needs_you_match_inline_for_two_viewers(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        _, owner = board.login(app, "Avery")
        viewers = [board.login(app, name) for name in ("Sam", "Quinn")]
        with closing(board.connect()) as db, write(db):
            for index in range(200):
                ticket = ledger.create_task_record(
                    db, Namespace(title=str(index), dri=owner, brief="", project="T", by=owner, step="Review."),
                    [], state="human_review",
                )
                db.execute("UPDATE events SET waiting_on = ? WHERE task_id = ?", (viewers[index % 2][1], ticket))

        with patch("tasks_core.timestamp", return_value="2026-12-25T17:00:00Z"):
            for client, viewer in viewers:
                for path in ("reports?view=all&summary=true", "reports?view=all", "notifications/needs-you?limit=100"):
                    url = "/api/v1/" + path + "&scope=all"
                    with self.subTest(viewer=viewer, path=path):
                        inline = board.call(client, url)
                        with patch.object(profiles, "_visible_by_keys", wraps=profiles._visible_by_keys) as lookup:
                            packed = board.call(client, url + "&profiles=by_id")
                        self.assertEqual(sum(owner in call.args[1] for call in lookup.call_args_list), 1)
                        self.assertTrue(packed.cache_control.no_store)
                        self.assertLess(len(packed.data), len(inline.data))
                        document = packed.json
                        people = document.pop("profiles")
                        seen = set()

                        def restore(value, field=""):
                            if isinstance(value, dict):
                                return {key: restore(item, key) for key, item in value.items()}
                            if isinstance(value, list):
                                return [restore(item) for item in value]
                            if isinstance(value, str) and (field == "profile" or field.endswith("_profile")):
                                seen.add(value)
                                return people[value]
                            return value

                        self.assertEqual(restore(document), inline.json)
                        self.assertEqual(seen, set(people))
                        if path.startswith("notifications"):
                            self.assertEqual(len(document["items"]), 100)
                            self.assertEqual(seen, {owner})
