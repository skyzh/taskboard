"""Keep a saved idle criterion out of pickup while its Goal uses a scheduled Advance."""

from unittest import TestCase
from unittest.mock import patch
from uuid import UUID

import test_tasks_service as fixtures


class GoalPickupModesTest(TestCase):
    backend_matrix = True
    postgres_dsn = None

    def setUp(self):
        self.board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(self.board.doCleanups)
        self.board.setUp()
        self.owner, _ = self.board.login(self.board.app(portal_reader=True), "Avery")
        self.clock = {"local_time": "20:00", "time_zone": "UTC"}
        self.idle = {"advance_owner": "agent", "advance_mode": "idle", "review": self.clock}
        self.scope = {"project": "T"}
        instant = patch("tasks_core.timestamp", return_value="2030-04-01T16:00:00Z")
        instant.start()
        self.addCleanup(instant.stop)

    def action(self, name, payload=None, **options):
        return self.board.action(self.owner, name, payload, **options)

    def goal(self, kind, summary, criterion):
        data = {"kind": kind, "summary": summary}
        if kind == "dated":
            data["deadline"] = "2030-04-10"
        ticket = self.action("save-goal", data)["ticket"]
        self.action("save-goal-work-setup", {"ticket": ticket, **self.idle, "stopping_criterion": criterion})
        self.action("advance-task", {"id": ticket, "transition": "start", "note": "Start the fixture Goal."})
        return ticket

    def schedule_with_review(self, ticket):
        return self.action("save-goal-work-setup", {"ticket": ticket, **self.idle, "advance_mode": "with_review"})

    def test_dormant_condition_preserves_normal_pickup_behind_active_exploration(self):
        criterion = "Verify both linked receipts."
        scheduled = self.goal("standing", "Advance with Review after saving an idle condition", criterion)
        exploring = self.goal("dated", "Keep the newer bounded Explore in the idle lane", "Check the sample.")
        self.schedule_with_review(scheduled)

        signed = self.action("my-next", query_string=self.scope)
        self.assertEqual(signed["work"]["key"], scheduled)
        self.assertEqual([work["key"] for work in signed["ranked_items"] if work["kind"] == "in_progress"],
                         [scheduled, exploring])
        browser = self.board.call(self.owner, "/api/v1/notifications/work", query_string=self.scope).json
        self.assertEqual([work["key"] for work in browser["items"] if work["kind"] == "in_progress"],
                         [scheduled, exploring])
        wake = self.action("my-inbox-wake", query_string={**self.scope, "include_occurrences": "true"})
        self.assertEqual(wake["work"]["key"], scheduled)
        compatible = self.action("my-inbox-wake", query_string=self.scope)
        self.assertEqual(compatible["work"]["key"], scheduled)
        self.assertNotIn("goal_ticket", compatible)

        items = self.action("my-goal-occurrences", query_string=self.scope)["items"]
        self.assertEqual([item["ticket"] for item in items if item["kind"] == "explore"], [exploring])
        restored = self.action("save-goal-work-setup", {"ticket": scheduled, **self.idle})
        self.assertEqual(restored["goal"]["work_setup"]["stopping_criterion"], criterion)
        items = self.action("my-goal-occurrences", query_string=self.scope)["items"]
        self.assertEqual({item["ticket"] for item in items if item["kind"] == "explore"}, {scheduled, exploring})

    def test_scheduled_standing_goal_is_not_a_fresh_idle_offer(self):
        ticket = self.goal("standing", "Only advance the standing Goal with its Review", "Stop after two samples.")
        handoff = {**self.scope, "handoff_id": str(UUID(int=101))}
        active = self.action("idle-goal-offer", handoff)["offer"]
        self.assertEqual(active["task"], ticket)
        self.schedule_with_review(ticket)
        self.action("advance-task", {"id": ticket, "transition": "park", "note": "Wait for scheduled Review."})
        self.assertEqual(self.action("idle-goal-offer", handoff)["offer"], active)

        for identifier, extra in ((102, {}), (103, {"for_wake": "true"})):
            with self.subTest(extra=extra):
                candidate = self.action("idle-goal-offer", {
                    **self.scope, "handoff_id": str(UUID(int=identifier)), **extra,
                })
                self.assertIsNone(candidate["offer"])
