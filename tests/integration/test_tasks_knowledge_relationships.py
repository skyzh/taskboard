"""Verify the local Knowledge graph's signed one-hop projection."""

from contextlib import closing
from unittest.mock import patch

import tasks_knowledge_relationships as relationships
import tasks_projects as projects
import tasks_ring1 as ring1
import tasks_storage
import watches
from test_tasks_goal_outcomes import set_up_board
from test_tasks_service import BASE, ORIGIN, BackendTestCase


class KnowledgeRelationshipsTest(BackendTestCase):
    def setUp(self):
        self.board = set_up_board(self)
        self.app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(self.app, "Avery")
        self.viewer, _ = self.board.login(self.app, "Blake")
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "LAB", "Restricted examples", self.owner_id)
            ring1.mark_private(db, "LAB", [self.owner_id])

    def entry(self, title, project="T"):
        return self.board.action(self.owner, "create-knowledge", {
            "project": project, "title": title, "brief": "Fictional Knowledge content.",
        })["id"]

    def ticket(self, title, project="T"):
        return self.board.action(self.owner, "create-task", {
            "project": project, "title": title, "step": "Verify the relationship.",
        })["receipt"].split()[0]

    def graph(self, viewer, entry, status=200):
        return self.board.call(viewer, f"/api/v1/knowledge/{entry}/relationships", status=status)

    def test_visible_sources_and_stages_are_directed_and_deduplicated(self):
        center = self.entry("Center")
        other = self.entry("Visible Knowledge")
        source = self.ticket("Staged source ticket")
        second = self.ticket("Second visible ticket")
        hidden = self.entry("Restricted Knowledge", "LAB")
        private_ticket = self.ticket("Restricted ticket", "LAB")
        event = self.board.task_event(self.owner, source)["event"]
        center_event = self.board.task_event(self.owner, center)["event"]
        base = ORIGIN + BASE
        self.board.action(self.owner, "knowledge-stage", {"id": center, "source": source})
        self.board.action(self.owner, "knowledge-stage", {"id": other, "source": second})
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for entry, url in (
                (center, f"{base}/knowledge/{other}"), (center, f"{base}/#knowledge?entry={other}"),
                (other, f"{base}/knowledge/{center}"), (center, f"{base}/#event-{event}-log"),
                (second, f"{base}/#event-{center_event}-log"), (second, f"{base}/tickets/{center}"),
                (hidden, f"{base}/knowledge/{center}"), (center, f"{base}/tickets/{private_ticket}"),
                (center, f"{base}-other/knowledge/{hidden}"), (center, f"{base}/knowledge/{center}"),
                (other, f"{base}/tickets/{source}"), (other, f"{base}/tickets/{private_ticket}"),
                (other, f"{base}/knowledge/{hidden}"), (other, f"{base}/#event-{event}-log"),
            ):
                watches.link_reference(db, projects.resolve(db, entry), url, "Saved fixture source")

        result = self.graph(self.viewer, center)
        self.assertIn("no-store", result.headers["Cache-Control"])
        graph = result.json
        self.assertEqual(graph["center"], {
            "id": center, "title": "Center", "type": "knowledge", "href": f"{base}/knowledge/{center}",
        })
        self.assertEqual([(item["id"], item["type"]) for item in graph["nodes"]], [
            (other, "knowledge"), (source, "ticket"), (second, "ticket"),
        ])
        self.assertEqual({(edge["from"], edge["to"], edge["type"]) for edge in graph["edges"]}, {
            (center, other, "source"), (other, center, "source"), (center, source, "source"),
            (source, center, "stage"), (second, center, "source"),
            (other, source, "source"), (second, other, "stage"),
        })
        self.assertEqual(len(graph["edges"]), 7)
        self.assertFalse(graph["truncated"])
        self.graph(self.viewer, hidden, status=404)
        self.graph(self.viewer, source, status=404)
        self.graph(self.app.test_client(), center, status=401)

    def test_neighbor_edges_only_search_selected_targets(self):
        center, first, second = [self.entry(title) for title in ("Center", "First", "Second")]
        outside = self.ticket("Outside the graph")
        base = ORIGIN + BASE
        second_event = self.board.task_event(self.owner, second)["event"]
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for target in (first, second):
                watches.link_reference(db, projects.resolve(db, center), f"{base}/knowledge/{target}", "Visible")
            first_id = projects.resolve(db, first)
            watches.link_reference(db, first_id, f"{base}/#event-{second_event}-log", "Activity on the second entry")
            watches.link_reference(db, first_id, f"{base}/tickets/{outside}", "Outside the graph")
        with patch("tasks_knowledge_relationships.source_target", wraps=relationships.source_target) as resolve:
            graph = self.graph(self.viewer, center).json
        self.assertEqual([item["id"] for item in graph["nodes"]], [first, second])
        self.assertEqual(resolve.call_count, 2)
        self.assertIn({"from": first, "to": second, "type": "source"}, graph["edges"])
        self.assertFalse(graph["truncated"])

    def test_hidden_nodes_do_not_consume_the_visible_cap(self):
        center = self.entry("Center")
        hidden = self.entry("Restricted example", "LAB")
        first = self.ticket("First visible neighbor")
        second = self.ticket("Second visible neighbor")
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for entry in (hidden, first, second):
                watches.link_reference(db, projects.resolve(db, entry), f"{ORIGIN}{BASE}/knowledge/{center}", "Center")

        with patch("tasks_knowledge_relationships.NEIGHBOR_LIMIT", 2):
            restricted = self.graph(self.viewer, center).json
            permitted = self.graph(self.owner, center).json
        self.assertEqual([item["id"] for item in restricted["nodes"]], [first, second])
        self.assertFalse(restricted["truncated"])
        self.assertEqual([item["id"] for item in permitted["nodes"]], [hidden, first])
        self.assertTrue(permitted["truncated"])

    def test_saved_links_follow_a_visible_moved_ticket(self):
        center = self.entry("Center")
        related = self.ticket("Related work")
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "T", "Taskboard", self.owner_id)
            projects.register(db, "OPS", "Second public project", self.owner_id)
            watches.link_reference(db, projects.resolve(db, center), f"{ORIGIN}{BASE}/tickets/{related}", "Work")
        moved = self.board.action(self.owner, "move-task", {"id": related, "project": "OPS"})["key"]
        result = self.graph(self.viewer, center).json
        self.assertEqual([item["id"] for item in result["nodes"]], [moved])
        self.assertEqual(result["edges"], [{"from": center, "to": moved, "type": "source"}])
