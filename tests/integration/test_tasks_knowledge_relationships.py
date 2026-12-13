"""Verify signed and public local and Global Knowledge relationship projections."""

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

    def entry(self, title, project="T", brief="Fictional Knowledge content."):
        return self.board.action(self.owner, "create-knowledge", {
            "project": project, "title": title, "brief": brief,
        })["id"]

    def ticket(self, title, project="T"):
        return self.board.action(self.owner, "create-task", {
            "project": project, "title": title, "step": "Verify the relationship.",
        })["receipt"].split()[0]

    def graph(self, viewer, entry, status=200):
        return self.board.call(viewer, f"/api/v1/knowledge/{entry}/relationships", status=status)

    def test_manual_only_edge_discovers_ticket_in_both_graphs(self):
        entry = self.entry("Manual target")
        ticket = self.ticket("Independent ticket")
        saved = self.board.action(self.owner, "save-relationship", {
            "id": ticket, "target_id": entry, "kind": "supported_by",
        })
        for viewer in (self.viewer, self.app.test_client()):
            for graph in (self.graph(viewer, entry), self.global_graph(viewer)):
                self.assertEqual(graph.json["edges"], [{"from": ticket, "to": entry, "type": "supported_by"}])
        self.board.action(self.owner, "remove-relationship", {
            "id": ticket, "relationship_id": saved["relationship"]["id"],
        })
        self.assertEqual(self.global_graph(self.viewer).json["edges"], [])
        self.assertEqual(self.graph(self.viewer, entry).json["nodes"], [])

    def test_peer_and_manual_edges_between_visible_neighbors_are_distinct(self):
        entry = self.entry("Evidence")
        child, parent = self.ticket("Review"), self.ticket("Parent")
        for key in (child, parent):
            self.board.action(self.owner, "save-relationship", {
                "id": key, "target_id": entry, "kind": "supported_by",
            })
        self.board.action(self.owner, "save-relationship", {
            "id": child, "target_id": parent, "kind": "originated_from",
        })
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            db.execute("INSERT INTO peer_asks (task_id, source_task_id, requester, recipient) VALUES (?, ?, ?, ?)",
                       (projects.resolve(db, child), projects.resolve(db, parent), self.owner_id, self.owner_id))
        for graph in (self.graph(self.viewer, entry), self.global_graph(self.viewer)):
            links = [edge["type"] for edge in graph.json["edges"] if edge["from"] == child and edge["to"] == parent]
            self.assertCountEqual(links, ["originated_from", "peer_request"])

    def test_authored_links_and_saved_edits_match_in_both_graphs(self):
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "T", "Taskboard", self.owner_id)
            projects.register(db, "OPS", "Visible second project", self.owner_id)
        other = self.entry("Referenced Knowledge")
        archived = self.entry("Archived Knowledge")
        restricted = self.ticket("Restricted ticket", "LAB")
        related = self.ticket("Related task")
        staged = self.ticket("Staged work")
        extra = self.ticket("Added later")
        old = self.ticket("Moved task")
        moved = self.board.action(self.owner, "move-task", {"id": old, "project": "OPS"})["key"]
        base = ORIGIN + BASE
        center = self.entry("Center", brief=(
            f"Read [Knowledge]({base}/knowledge?entry={other}) and #task-{old}. See {related}.\n\n"
            f"| Work | Access |\n| --- | --- |\n| [Alias]({base}/tickets/{moved}) | "
            f"[Restricted]({base}/tickets/{restricted}) |\n\n"
            f"[Archived]({base}/knowledge/{archived}) and https://other.example/tickets/{extra}."
        ))
        self.board.action(self.owner, "knowledge-archive", {"id": archived, "archived": True, "expected_revision": 0})
        self.board.action(self.owner, "knowledge-stage", {"id": center, "source": staged})

        def read(visitor):
            return (
                self.graph(visitor, center).json,
                self.global_graph(visitor).json,
                self.board.call(visitor, f"/api/v1/knowledge/graph?entry={center}").json,
            )

        baseline = read(self.viewer)
        expected = {(center, other, "content"), (center, moved, "content"),
                    (center, related, "related"), (staged, center, "stage")}
        archived_edge = (center, archived, "content")
        anonymous = self.app.test_client()
        for index, graph in enumerate(baseline):
            self.assertEqual({(edge["from"], edge["to"], edge["type"]) for edge in graph["edges"]},
                             expected | ({archived_edge} if index == 0 else set()))
            self.assertNotIn(restricted, {node["id"] for node in graph["nodes"]})
            self.assertFalse(graph["truncated"])
        self.assertEqual(read(anonymous), baseline)
        scoped = self.board.call(self.viewer, f"/api/v1/knowledge/graph?project=T&entry={center}").json
        self.assertNotIn(moved, {node["id"] for node in scoped["nodes"]})
        self.board.call(self.viewer, f"/api/v1/knowledge/graph?entry={restricted}", status=404)

        url = f"{base}/tickets/{extra}"
        self.board.action(self.owner, "link-reference", {"id": center, "url": url, "label": "Added later"})
        for graph in read(self.viewer):
            self.assertIn({"from": center, "to": extra, "type": "source"}, graph["edges"])
        detail = self.board.call(self.owner, f"/api/v1/tasks/{center}").json
        saved = next(source for source in detail["sources"] if source["url"] == url)
        self.board.action(self.owner, "remove-ticket-link", {"id": center, "removal_key": saved["removal_key"]})
        self.assertEqual(read(self.viewer), baseline)

    def test_graph_cursors_continue_after_visible_records(self):
        first = self.entry("First Knowledge")
        second = self.entry("Second Knowledge")
        hidden = self.entry("Hidden Knowledge", "LAB")
        third = self.entry("Third Knowledge", brief=f"See {first}, {hidden}, and {second}.")
        with patch.object(relationships, "NEIGHBOR_LIMIT", 1), patch.object(relationships, "GLOBAL_KNOWLEDGE_LIMIT", 1):
            overview = self.global_graph(self.viewer).json
            self.assertEqual([item["id"] for item in overview["nodes"]], [third])
            before = overview["next_before"]
            overview = self.board.call(self.viewer, f"/api/v1/knowledge/graph?before={before}").json
            self.assertEqual([item["id"] for item in overview["nodes"]], [second])
            for visitor in (self.viewer, self.app.test_client()):
                for path in (f"/api/v1/knowledge/{third}/relationships?", f"/api/v1/knowledge/graph?entry={third}&"):
                    page = self.board.call(visitor, path).json
                    self.assertEqual([item["id"] for item in page["nodes"]], [first])
                    page = self.board.call(visitor, f"{path}after={page['next_after']}").json
                    self.assertEqual([item["id"] for item in page["nodes"]], [second])
                    self.assertNotIn("next_after", page)

    def test_supporting_details_classify_and_deduplicate_visible_links(self):
        base = ORIGIN + BASE
        related = self.ticket("Related ticket")
        entry = self.entry("Related Knowledge")
        private = self.entry("Restricted Knowledge", "LAB")
        private_event = self.board.task_event(self.owner, private)["event"]
        event = self.board.task_event(self.owner, related)["event"]
        center = self.entry("Center", brief=f"See {related} and [this guide]({base}/knowledge/{entry}).")
        empty = self.entry("No supporting details")
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for url, label in (
                (f"{base}/tickets/{related}", "Duplicate ticket"),
                (f"{base}/#knowledge?entry={entry}", "Duplicate Knowledge"),
                (f"{base}/knowledge/{private}", "Restricted record link"),
                (f"{base}/activity/events/{private_event}", "Restricted Activity link"),
                (f"{base}/#event-{event}-log", "Legacy Activity link"),
                (f"{base}/activity/events/{event}", "Evidence on the related ticket"),
                ("https://example.org/service-guide", "External service guide"),
            ):
                watches.link_reference(db, projects.resolve(db, center), url, label)

        def detail(client, key):
            return self.board.call(client, f"/api/v1/tasks/{key}?knowledge_support=true").json

        support = detail(self.viewer, center)["knowledge_support"]
        self.assertEqual(support["related"], [
            {"id": related, "title": "Related ticket", "type": "ticket", "href": f"{base}/tickets/{related}"},
            {"id": entry, "title": "Related Knowledge", "type": "knowledge", "href": f"{base}/knowledge/{entry}"},
        ])
        self.assertCountEqual(
            [(source["url"], source["label"]) for source in support["sources"]],
            [(f"{base}/activity/events/{event}", "Evidence on the related ticket"),
             ("https://example.org/service-guide", "External service guide")],
        )
        self.assertEqual(detail(self.viewer, empty)["knowledge_support"], {"related": [], "sources": []})
        public_support = detail(self.app.test_client(), center)["knowledge_support"]
        self.assertEqual(public_support["related"], support["related"])
        self.assertCountEqual(
            [(source["url"], source["label"]) for source in public_support["sources"]],
            [(source["url"], source["label"]) for source in support["sources"]],
        )
        self.assertNotIn("knowledge_support", self.board.call(self.viewer, f"/api/v1/tasks/{center}").json)
        self.assertIn(private, {node["id"] for node in detail(self.owner, center)["knowledge_support"]["related"]})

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
        anonymous = self.app.test_client()
        self.graph(anonymous, hidden, status=404)
        self.board.call(anonymous, f"/api/v1/knowledge/graph?entry={hidden}", status=404)
        self.assertEqual(self.graph(anonymous, center).json, graph)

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
        graph = self.global_graph(self.viewer).json
        self.assertEqual([node["id"] for node in graph["nodes"]], [center, moved])
        self.assertEqual(graph["edges"], result["edges"])
        self.assertEqual([node["id"] for node in self.global_graph(self.viewer, "T").json["nodes"]], [center])

    def global_graph(self, viewer, project=None, status=200):
        query = f"?project={project}" if project is not None else ""
        return self.board.call(viewer, f"/api/v1/knowledge/graph{query}", status=status)

    def test_global_graph_includes_only_visible_active_knowledge_and_its_linked_tickets(self):
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            projects.register(db, "T", "Taskboard", self.owner_id)
            projects.register(db, "OPS", "Other visible project", self.owner_id)
            projects.register(db, "EMPTY", "Empty project", self.owner_id)
        center = self.entry("Project Knowledge")
        remote = self.entry("Other Knowledge", "OPS")
        archived = self.entry("Archived Knowledge")
        hidden = self.entry("Restricted Knowledge", "LAB")
        incoming = self.ticket("Incoming ticket")
        outgoing = self.ticket("Outgoing ticket", "OPS")
        private = self.ticket("Restricted ticket", "LAB")
        self.ticket("Unrelated visible ticket")
        center_event = self.board.task_event(self.owner, center)["event"]
        outgoing_event = self.board.task_event(self.owner, outgoing)["event"]
        base = ORIGIN + BASE
        self.board.action(self.owner, "knowledge-stage", {"id": center, "source": incoming})
        self.board.action(self.owner, "knowledge-archive", {"id": archived, "archived": True, "expected_revision": 0})
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for source, url in (
                (incoming, f"{base}/#event-{center_event}-log"),
                (center, f"{base}/#event-{outgoing_event}-log"),
                (center, f"{base}#event-{outgoing_event}-log"),
                (center, f"{base}/knowledge/{remote}"),
                (center, f"{base}/knowledge/{archived}"),
                (center, f"{base}/tickets/{private}"),
                (private, f"{base}/knowledge/{center}"),
                (hidden, f"{base}/knowledge/{center}"),
                (outgoing, f"{base}/tickets/{incoming}"),
            ):
                watches.link_reference(db, projects.resolve(db, source), url, "Fictional saved source")

        result = self.global_graph(self.viewer)
        self.assertIn("no-store", result.headers["Cache-Control"])
        graph = result.json
        self.assertEqual(set(graph), {"nodes", "edges", "truncated"})
        self.assertEqual({node["id"]: (node["type"], node["href"]) for node in graph["nodes"]}, {
            center: ("knowledge", f"{base}/knowledge/{center}"),
            remote: ("knowledge", f"{base}/knowledge/{remote}"),
            incoming: ("ticket", f"{base}/tickets/{incoming}"),
            outgoing: ("ticket", f"{base}/tickets/{outgoing}"),
        })
        self.assertEqual({(edge["from"], edge["to"], edge["type"]) for edge in graph["edges"]}, {
            (incoming, center, "source"), (incoming, center, "stage"), (center, outgoing, "source"),
            (center, remote, "source"), (outgoing, incoming, "source"),
        })
        self.assertEqual(len(graph["edges"]), 5)
        self.assertFalse(graph["truncated"])
        scoped = self.global_graph(self.viewer, "T").json
        self.assertEqual([node["id"] for node in scoped["nodes"]], [center, incoming])
        self.assertTrue(all({edge["from"], edge["to"]} == {incoming, center} for edge in scoped["edges"]))
        self.assertEqual(self.global_graph(self.viewer, "EMPTY").json, {"nodes": [], "edges": [], "truncated": False})
        self.global_graph(self.viewer, "LAB", status=404)
        self.assertEqual(self.global_graph(self.app.test_client()).json, graph)

    def test_public_graph_and_backlinks_preserve_stages_and_finalized_evidence(self):
        center = self.entry("Maintained guidance")
        source = self.ticket("Finalized evidence")
        draft = self.ticket("Draft evidence")
        self.board.action(self.owner, "knowledge-stage", {"id": center, "source": draft})
        for transition in ("start", "done"):
            self.board.action(self.owner, "advance-task", {
                "id": source, "transition": transition, "note": "Check the fixture.",
            })
        self.board.action(self.owner, "knowledge-stage", {
            "id": center, "source": source, "brief": "Use the verified guidance.",
            "source_event": self.board.task_event(self.owner, source)["event"],
        })
        applied, = self.board.action(self.owner, "knowledge-reconcile", {"project": "T"})["applied"]
        self.assertEqual(applied["entry"], center)
        anonymous = self.app.test_client()
        for graph in (self.graph(anonymous, center).json, self.global_graph(anonymous).json):
            self.assertIn({"from": center, "to": source, "type": "source"}, graph["edges"])
            self.assertIn({"from": draft, "to": center, "type": "stage"}, graph["edges"])
        route = "/api/v1/knowledge"
        for visitor in (anonymous, self.viewer):
            for linked_source in (source, draft):
                page = self.board.call(visitor, route, query_string={"source": linked_source}).json
                self.assertEqual([entry["key"] for entry in page["items"]], [center])

    def test_global_graph_limits_only_visible_nodes_and_excludes_edges_to_omitted_nodes(self):
        center = self.entry("Visible Knowledge")
        hidden = self.entry("Hidden Knowledge", "LAB")
        first = self.ticket("Visible ticket")
        private = self.ticket("Hidden ticket", "LAB")
        base = ORIGIN + BASE
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for source in (first, private, hidden):
                watches.link_reference(db, projects.resolve(db, source), f"{base}/knowledge/{center}", "Saved")
        with patch.object(relationships, "GLOBAL_KNOWLEDGE_LIMIT", 1), patch.object(relationships, "GLOBAL_TICKET_LIMIT", 1):
            graph = self.global_graph(self.viewer).json
            self.assertEqual([node["id"] for node in graph["nodes"]], [center, first])
            self.assertFalse(graph["truncated"])
            second = self.ticket("Another visible ticket")
            with closing(self.board.connect()) as db, tasks_storage.write(db):
                watches.link_reference(db, projects.resolve(db, second), f"{base}/knowledge/{center}", "Saved")
                watches.link_reference(db, projects.resolve(db, first), f"{base}/tickets/{second}", "Saved")
            capped = self.global_graph(self.viewer).json
        self.assertTrue(capped["truncated"])
        self.assertEqual(capped["nodes"], graph["nodes"])
        self.assertEqual(capped["edges"], [{"from": first, "to": center, "type": "source"}])

    def test_progressive_graph_finishes_ticket_overflow_and_cross_batch_links(self):
        center = self.entry("First")
        tickets = [self.ticket(f"Linked work {n}") for n in range(61)]
        private = self.ticket("Hidden work", "LAB")
        hidden = self.entry("Restricted Knowledge", "LAB")
        with closing(self.board.connect()) as db, tasks_storage.write(db):
            for key in tickets + [private, hidden]:
                watches.link_reference(db, projects.resolve(db, key), f"{ORIGIN}{BASE}/knowledge/{center}", "Saved")
            watches.link_reference(db, projects.resolve(db, tickets[0]), f"{ORIGIN}{BASE}/tickets/{tickets[-1]}", "Work")

        def collect(viewer, project, sizes):
            params = {"progressive": "true", **({"project": project} if project else {})}
            nodes, edges = [], []
            for index, size in enumerate(sizes):
                graph = self.board.call(viewer, "/api/v1/knowledge/graph", query_string=params).json
                self.assertEqual(len(graph["nodes"]), size)
                fresh = {item["id"] for item in graph["nodes"]}
                self.assertTrue(fresh.isdisjoint(nodes))
                nodes.extend(item["id"] for item in graph["nodes"])
                for edge in graph["edges"]:
                    pair = {edge["from"], edge["to"]}
                    self.assertTrue(pair.issubset(nodes) and pair & fresh)
                    edges.append((edge["from"], edge["to"], edge["type"]))
                self.assertEqual(graph["truncated"], index + 1 < len(sizes))
                if graph["truncated"]:
                    params["cursor"] = graph["next_cursor"]
                else:
                    self.assertNotIn("next_cursor", graph)
            self.assertEqual(len(set(edges)), len(edges))
            self.assertIn((tickets[0], tickets[-1], "source"), edges)
            self.assertIn((tickets[-1], center, "source"), edges)
            return nodes, edges

        legacy = self.global_graph(self.viewer, "T").json
        self.assertTrue(legacy["truncated"])
        self.assertNotIn("next_before", legacy)
        nodes, edges = collect(self.viewer, "T", [60, 2])
        self.assertEqual(nodes, [center, *tickets])
        self.assertEqual(len(edges), 62)
        self.board.action(self.owner, "knowledge-stage", {"id": center, "source": tickets[-1]})
        self.board.action(self.owner, "save-relationship", {
            "id": tickets[-1], "target_id": center, "kind": "supported_by",
        })
        entries = [self.entry(f"Other {n}") for n in range(59)]
        newest = self.entry("Newest", brief=f"See {center} and {private}.")
        with patch.object(relationships, "QUERY_BATCH", 23):
            nodes, edges = collect(self.viewer, None, [60, 60, 2])
        self.assertEqual(nodes, [newest, *reversed(entries), center, *tickets])
        self.assertIn((newest, center, "related"), edges)
        self.assertIn((tickets[-1], center, "stage"), edges)
        self.assertIn((tickets[-1], center, "supported_by"), edges)
        self.assertEqual(collect(self.app.test_client(), None, [60, 60, 2]), (nodes, edges))
        self.assertIn(private, collect(self.owner, None, [60, 60, 4])[0])
        for query in ("cursor=60", "progressive=true&cursor=-1", "progressive=true&before=2",
                      f"progressive=true&cursor={2**63 - 61}", f"progressive=true&entry={center}"):
            self.board.call(self.viewer, "/api/v1/knowledge/graph?" + query, status=400)
