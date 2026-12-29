"""Opt-in evidence from the normal refresh with merge actions disabled."""

from pathlib import Path
from unittest.mock import patch

from taskboard_server import migrate
import tasks_extensions as extensions
import tasks_release_proofs as proofs
import test_release_effects as f


CONFIG = extensions.configuration('{"T":{"github-events":{"repository":"example/board","merge":false}}}')
SCRIPTS = Path(migrate.__file__).with_name("release_proof_migrations")
ONE = {"recorded": 1, "resumed": 0}


class CaptureFixture(f.ReleaseFixture):
    def setUp(self):
        super().setUp(settings=CONFIG)
        self.engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                       else migrate.sqlite_engine(self.board.database))
        self.addCleanup(self.engine.dispose)

    def install(self):
        return migrate.migrate_extension(self.engine, "release_proof", SCRIPTS, apply=True)

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM github_release_proofs").fetchone()[0]


class CaptureTest(CaptureFixture):
    def test_no_backfill_and_independent_deployment(self):
        self.wait.register(4, "eligible", "notify")
        self.add_ticket("T-2", self.wait.url)
        self.add_ticket("T-3", self.wait.url, release_condition="deployed", release_action="notify")
        self.refresh_pull(CONFIG)
        revision = migrate.migrate(self.engine)
        before = self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        self.assertIsNone(self.install()["recorded_revision"])
        self.assertEqual(self.install()["recorded_revision"], "0001_watch_proof")
        self.assertEqual(revision, migrate.migrate(self.engine))
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.refresh_pull(CONFIG)
        first = self.db.execute("SELECT MIN(accepted_at) FROM github_release_proofs").fetchone()[0]
        with patch.object(f.ledger, "timestamp", return_value=self.observe(offset=15)["observed_at"]):
            self.refresh_pull(CONFIG)
        self.assertEqual(self.count(), 2)
        self.assertEqual(self.db.execute("SELECT MAX(accepted_at) FROM github_release_proofs").fetchone()[0], first)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], before)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM extension_deliveries").fetchone()[0], 0)
        self.assertEqual(self.apply(self.observe(), CONFIG), ONE)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.assertEqual([n for n, _ in self.logs()], [1])
        self.assertEqual(self.apply(self.observe("deployed", offset=20), CONFIG), ONE)
        self.assertEqual([n for n, _ in self.logs()], [1, 3])

    def test_rollback_interrupted_refresh(self):
        self.wait.register(4, "eligible", "notify")
        self.install()
        with patch("tasks_github_extensions.observe_metadata", side_effect=RuntimeError("interrupted")):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.refresh_pull(CONFIG)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)

    def test_current_wait_and_authority(self):
        self.wait.register(4, "eligible")
        attempt = self.wait.propose()["attempt_id"]
        self.wait.approve(attempt)
        self.board.action(self.wait.owner, "advance-task", {
            "id": "T-1", "transition": "wait", "wait_attempt_id": attempt, "note": "Check the release."})
        waiting = f.ledger.get_task(self.db, 1)
        self.install()
        self.refresh_pull(CONFIG)
        self.assertEqual(f.ledger.get_task(self.db, 1)["event_id"], waiting["event_id"])
        self.assertEqual(self.apply(self.observe(), {}), f.NONE)
        with patch.object(proofs.watcher_identity, "eligible", return_value=False):
            self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.assertEqual(self.apply(self.observe(), CONFIG), {"recorded": 1, "resumed": 1})
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)

    def test_relink_during_read_does_not_inherit(self):
        self.wait.register(4, "eligible", "notify")
        self.install()
        self.refresh_pull(CONFIG)

        def replace():
            links = self.board.action(self.wait.owner, "task", query_string={"id": "T-1"})["sources"]
            key = next(link["removal_key"] for link in links if link["url"] == self.wait.url)
            self.board.action(self.wait.owner, "remove-ticket-link", {"id": "T-1", "removal_key": key})
            self.wait.register(4, "eligible", "notify")

        self.refresh_pull(CONFIG, on_read=replace)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.refresh_pull(CONFIG)
        self.assertEqual(self.apply(self.observe(offset=20), CONFIG), ONE)

    def test_conflicts_and_wrong_base(self):
        self.wait.register(4, "eligible", "notify")
        self.install()
        self.refresh_pull(CONFIG, branch="dev")
        self.assertEqual(self.count(), 0)
        self.refresh_pull(CONFIG)
        self.refresh_pull(CONFIG, commit=f.NEXT)
        self.assertEqual(self.count(), 2)
        for commit in (f.SHA, f.NEXT):
            self.assertEqual(self.apply(self.observe(commit=commit), CONFIG), f.NONE)

    def test_completion_after_selection(self):
        self.wait.register(4, "eligible", "notify")
        self.install()
        with patch.object(f.ledger, "timestamp", return_value=self.observe(offset=1)["observed_at"]) as clock:
            self.refresh_pull(CONFIG, on_read=lambda: setattr(clock, "return_value", self.observe(offset=15)["observed_at"]))
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.assertEqual(self.logs(), [])

    def test_project_revoked_during_read(self):
        self.wait.register(4, "eligible", "notify")
        self.install()
        with patch.object(proofs.ring1, "private", return_value=False) as private:
            self.refresh_pull(CONFIG, on_read=lambda: setattr(private, "return_value", True))
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)

    def test_sibling_cannot_supply_a_new_watch(self):
        self.wait.register(4, "eligible", "notify")
        self.install()
        self.refresh_pull(CONFIG)
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify")
        self.assertEqual(self.apply(self.observe(), CONFIG), ONE)
        self.assertEqual([n for n, _ in self.logs()], [1])
        self.refresh_pull(CONFIG)
        self.assertEqual(self.apply(self.observe(offset=20, attempt="1:2:5:6"), CONFIG),
                         {"recorded": 2, "resumed": 0})

    def test_bad_proof_does_not_block_commit(self):
        self.wait.register(4, "eligible", "notify")
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify")
        self.add_ticket("T-3", "https://github.com/example/board/commit/" + f.SHA,
                        release_condition="eligible", release_action="notify")
        self.install()
        self.refresh_pull(CONFIG)
        with f.write(self.db):
            self.db.execute("UPDATE github_release_proofs SET accepted_at = 'broken' WHERE task_id = 1")
        self.assertEqual(self.apply(self.observe(), CONFIG), ONE)
        self.assertEqual([n for n, _ in self.logs()], [3])


class RegistrationTest(CaptureFixture):
    def setUp(self):
        super().setUp()
        self.wait.register(4, "eligible", "notify")
        self.install()

    def replace(self):
        links = self.board.action(self.wait.owner, "task", query_string={"id": "T-1"})["sources"]
        key = next(link["removal_key"] for link in links if link["url"] == self.wait.url)
        self.board.action(self.wait.owner, "remove-ticket-link", {"id": "T-1", "removal_key": key})
        self.wait.register(4, "eligible", "notify")

    def test_relink_with_prior_activity(self):
        self.refresh_pull(f.CONFIG)
        self.refresh_pull(CONFIG, on_read=self.replace)
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.refresh_pull(CONFIG)
        fresh = self.observe(offset=20, attempt="1:2:5:6")
        self.assertEqual(self.apply(fresh, CONFIG), ONE)
        self.assertEqual(self.apply(fresh, CONFIG), f.NONE)

    def test_later_sibling_with_prior_activity(self):
        self.refresh_pull(f.CONFIG)
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify")
        self.add_ticket("T-3", self.wait.url)
        self.add_ticket("T-4", "https://github.com/example/board/commit/" + f.SHA,
                        release_condition="eligible", release_action="notify")
        self.assertEqual(self.count(), 0)
        self.assertEqual(self.apply(self.observe(), CONFIG), ONE)
        self.assertEqual([n for n, _ in self.logs()], [4])
        self.refresh_pull(CONFIG)
        fresh = self.observe(offset=20, attempt="1:2:5:6")
        self.assertEqual(self.apply(fresh, CONFIG), {"recorded": 3, "resumed": 0})
        self.assertEqual(self.apply(fresh, CONFIG), f.NONE)
        self.assertEqual(sorted(n for n, _ in self.logs()), [1, 2, 4, 4])

    def test_activity_generation_is_never_authority(self):
        self.refresh_pull(f.CONFIG)
        self.replace()
        generation = self.db.execute("SELECT generation FROM github_release_watches").fetchone()[0]
        event = self.db.execute("SELECT id, context FROM events WHERE actor = 'watcher:T:github-events' "
                                "AND action = 'log'").fetchone()
        for value in (None, True, generation - 1, generation):
            with self.subTest(value=value):
                data = f.ledger.event_context(event)
                if value is not None:
                    data["verified_release_merge"]["generation"] = value
                with f.write(self.db):
                    self.db.execute("UPDATE events SET context = ? WHERE id = ?", (f.json.dumps(data), event["id"]))
                self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)

    def test_only_current_capture_authorizes(self):
        self.refresh_pull(CONFIG)
        saved = dict(self.db.execute("SELECT * FROM github_release_proofs").fetchone())
        for field, value in (("generation", None), ("generation", True), ("generation", saved["generation"] - 1),
                             ("task_id", 7), ("condition", "deployed"), ("project", "Other")):
            with self.subTest(field=field, value=value):
                altered = dict(saved)
                if value is None:
                    del altered[field]
                else:
                    altered[field] = value
                with patch.object(proofs, "receipts", return_value=[altered]):
                    self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.assertEqual(self.apply(self.observe(), CONFIG), ONE)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)

    def test_unscoped_conflict_blocks_scoped_proof(self):
        self.refresh_pull(f.CONFIG, commit=f.NEXT)
        self.refresh_pull(CONFIG)
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)


class SignedSiblingTest(f.ReleaseFixture):
    def test_fetch_then_later_sibling(self):
        self.wait.register(4, "eligible", "notify")
        engine = (migrate.postgres_engine(self.board.postgres_dsn) if self.postgres_dsn
                  else migrate.sqlite_engine(self.board.database))
        self.addCleanup(engine.dispose)
        migrate.migrate_extension(engine, "release_proof", SCRIPTS, apply=True)
        self.board.action(self.wait.owner, "fetch-github", {
            "id": "T-1", "merge_url": self.wait.url, "merge_commit": f.SHA})
        self.add_ticket("T-2", self.wait.url, release_condition="eligible", release_action="notify")
        self.assertEqual(self.apply(self.observe(), CONFIG), f.NONE)
        self.refresh_pull(CONFIG)
        fresh = self.observe(offset=20, attempt="1:2:5:6")
        self.assertEqual(self.apply(fresh, CONFIG), {"recorded": 2, "resumed": 0})
        self.assertEqual(self.apply(fresh, CONFIG), f.NONE)
        self.assertEqual([n for n, _ in self.logs()], [1, 2])

    def setUp(self):
        def transport(request):
            return 200, {}, {"number": 4, "state": "closed", "merged": True, "merge_commit_sha": f.SHA,
                             "merged_at": self.observe(offset=-5)["observed_at"],
                             "base": {"ref": "main", "repo": {"full_name": "example/board"}}}

        super().setUp(reader=f.GitHubReader(transport=transport), settings=CONFIG)
