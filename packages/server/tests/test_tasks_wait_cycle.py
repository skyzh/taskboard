"""Check new exact waits against current direct and peer dependencies."""

from argparse import Namespace
import unittest

from selected_storage import empty_database, prepared_postgres, snapshot
from taskboard_server.migrations.settings import CREATE_SETTINGS
import tasks_core as ledger
import tasks_peer_asks as peer_asks
import tasks_projects as projects
import tasks_ring1 as ring1
from tasks_service import prepare_ledger
import tasks_storage as storage


class WaitCycleTest(unittest.TestCase):
    def setUp(self):
        if getattr(self, "postgres_dsn", None):
            _, self.db = prepared_postgres(self, "https://example.test/tasks")
            return
        self.db = empty_database(self, foreign_keys=False)
        with storage.write(self.db):
            self.db.execute(CREATE_SETTINGS)
            prepare_ledger(self.db, "https://example.test/tasks", None, initial_project=("T", "Fixture tasks"))

    def add(self, *, state="in_progress", owner="Avery", project="T"):
        with storage.write(self.db):
            return ledger.create_task_record(self.db, Namespace(
                title="Fictional dependency fixture", brief="", by=owner, dri=owner, step="Check the fixture.", project=project,
            ), [], state=state)

    def advance(self, task_id, **options):
        args = Namespace(id=task_id, command="wait", by="Avery", on=None, automation=False,
                         note="Wait for the exact prerequisite.", force_delivery=True)
        vars(args).update(options)
        return ledger.save_task(self.db, args, [])

    def ask(self, task_id, **options):
        args = Namespace(id=task_id, command=peer_asks.COMMAND, change="create", by="Avery", recipient="Blake",
                         note="Check the exact prerequisite.", review_run=None, force_delivery=True)
        vars(args).update(options)
        return ledger.save_task(self.db, args, [])

    def key(self, task_id):
        return projects.row_reference(ledger.get_task(self.db, task_id))

    def saved(self, task_id):
        row = ledger.get_task(self.db, task_id)
        return row["event_id"], ledger.event_context(row)

    def test_mixed_direct_and_typed_agent_wait_reject_cycle_without_writes(self):
        origin, direct, named, target = (self.add() for _ in range(4))
        self.advance(direct, blocked_by=self.key(named))
        self.advance(named, on="Blake", peer_recipient="Blake", prerequisite_ticket=self.key(target))
        self.advance(target, blocked_by=self.key(origin))

        self.assertEqual(self.saved(named)[1]["prerequisite_ticket"], target)
        before = snapshot(self.db)
        with self.assertRaises(ledger.DependencyCycle) as blocked:
            self.advance(origin, blocked_by=self.key(direct))
        self.assertEqual(blocked.exception.path, (origin, direct, named, target, origin))
        self.assertEqual(str(blocked.exception), "That would create a dependency cycle.")
        self.assertEqual(snapshot(self.db), before)

    def test_exact_current_peer_request_edge_counts_but_superseded_wait_does_not(self):
        origin, source = (self.add() for _ in range(2))
        reference = self.ask(source).split()[0]
        request = projects.resolve(self.db, reference)
        with storage.write(self.db):
            ledger.record(self.db, request, "wait", "Blake", "waiting", "Wait for the fixture.", self.key(origin), [],
                          {"blocked_by": origin})
        self.assertEqual(ledger.dependency_cycle(self.db, origin, source), (origin, source, request, origin))
        with storage.write(self.db):
            ledger.record(self.db, source, "resume", "Avery", "in_progress", "Continue without the peer request.",
                          None, [])
        self.assertIsNone(ledger.dependency_cycle(self.db, origin, source))

    def test_hidden_graph_edge_is_detected_without_putting_labels_in_the_error(self):
        origin, visible = (self.add() for _ in range(2))
        with storage.write(self.db):
            projects.register(self.db, "LAB", "Restricted fixture", "Blake")
            ring1.mark_private(self.db, "LAB", ["Blake"])
        hidden = self.add(owner="Blake", project="LAB")
        with storage.write(self.db):
            for source, target in ((visible, hidden), (hidden, origin)):
                ledger.record(self.db, source, "wait", "Blake", "waiting", "Imported legacy fixture.",
                              self.key(target), [], {"blocked_by": target})
        with self.assertRaises(ledger.DependencyCycle) as blocked:
            self.advance(origin, blocked_by=self.key(visible))
        self.assertEqual(blocked.exception.path, (origin, visible, hidden, origin))
        self.assertEqual(str(blocked.exception), "That would create a dependency cycle.")

    def test_named_and_peer_create_reject_cycle_before_opening_peer_work(self):
        source, target = (self.add() for _ in range(2))
        self.advance(target, blocked_by=self.key(source))
        before = snapshot(self.db)
        for proposed in (
            lambda: self.advance(source, on="Blake", peer_recipient="Blake", prerequisite_ticket=self.key(target)),
            lambda: self.ask(source, prerequisite_ticket=self.key(target)),
        ):
            with self.assertRaises(ledger.DependencyCycle) as blocked:
                proposed()
            self.assertEqual(blocked.exception.path, (source, target, source))
            self.assertEqual(snapshot(self.db), before)
        self.assertIsNone(peer_asks.current_wait(self.db, ledger.get_task(self.db, source)))

    def test_peer_refresh_persists_exact_typed_wait_and_keeps_unrelated_actor_waits_independent(self):
        origin, first, second, standalone = (self.add() for _ in range(4))
        unrelated = self.add()
        self.advance(unrelated, on="Blake", peer_recipient="Blake")
        opened = self.ask(origin, prerequisite_ticket=self.key(first))
        prior_event, opening = self.saved(origin)
        self.assertEqual(opening["prerequisite_ticket"], first)
        self.assertIsNone(ledger.dependency_cycle(self.db, origin, unrelated))
        self.ask(origin, prerequisite_ticket=self.key(second))
        event, updated = self.saved(origin)
        self.assertNotEqual(event, prior_event)
        self.assertEqual(updated["prerequisite_ticket"], second)
        self.assertEqual(updated["peer_ask_ticket"], opening["peer_ask_ticket"])
        self.assertEqual(opened.split()[0], opening["peer_ask_ticket"])
        self.ask(origin, prerequisite_ticket=self.key(second))
        self.assertEqual(self.saved(origin), (event, updated))
        ready = self.add(state="ready")
        with self.assertRaisesRegex(ValueError, "Start the source ticket"):
            self.ask(ready, prerequisite_ticket=self.key(first))
        with self.assertRaisesRegex(ValueError, "ordinary named agent wait"):
            self.advance(standalone, on="external process", automation=True, prerequisite_ticket=self.key(first))
        with self.assertRaisesRegex(ValueError, "ordinary named agent wait"):
            self.advance(standalone, on="Blake", peer_recipient="Blake", prerequisite_ticket=self.key(first),
                         recheck_at="2099-10-01T09:00:00-07:00")

    def test_wait_cycle_escalation_metadata_survives_named_agent_and_human_transitions(self):
        source, other, target = (self.add() for _ in range(3))
        for task_id, recipient, options in (
            (source, "Blake", {"peer_recipient": "Blake"}),
            (other, "Sam", {"human_wait": True, "option": []}),
        ):
            metadata = {"source_event": self.saved(task_id)[0], "prerequisite": target, "actor": "Avery"}
            self.advance(task_id, on=recipient, wait_cycle_escalation=metadata, **options)
            self.assertEqual(self.saved(task_id)[1]["wait_cycle_escalation"], metadata)
