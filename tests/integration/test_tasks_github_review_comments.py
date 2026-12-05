"""Exercise grouped inline GitHub review Activity through the watcher and signed fetch."""

from contextlib import closing
import json

from tasks_extensions import configuration
from tasks_github import GitHubReader
from tasks_github_extensions import refresh
import test_tasks_service as fixture


_API = "https://api.github.com/repos/example/board"
_PAGE = "?per_page=20&page=1"
_PULL = "https://github.com/example/board/pull/2"
_AT = "2026-11-20T10:00:00Z"


def inline(comment_id, review_id, actor="reviewer", *, at=_AT, body="Check this line."):
    return {
        "id": comment_id, "pull_request_review_id": review_id, "created_at": at,
        "user": {"login": actor}, "body": body, "html_url": f"{_PULL}#discussion_r{comment_id}",
    }


class GitHubReviewCommentsTest(fixture.BackendTestCase):
    def setUp(self):
        self.board = fixture.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        self.timeline = []
        self.reviews = []
        self.comments = []
        self.config = configuration(json.dumps({"T": {"github-events": {
            "repository": "example/board", "activity": {"review_comment": {"notify_dri": True}},
        }}}))
        self.reader = GitHubReader(transport=self.transport)
        reader = None if self.postgres_dsn else self.reader
        app = self.board.app(reader, portal_reader=True, project_extensions=self.config)
        self.client, _ = self.board.login(app, "Avery")
        self.board.action(self.client, "create-task", {"title": "Review a sample", "step": "Check the example."})
        self.board.action(self.client, "link-reference", {"id": "T-1", "label": "GitHub", "url": _PULL})

    def transport(self, request):
        endpoints = {
            f"{_API}/issues/2/timeline{_PAGE}": self.timeline,
            f"{_API}/pulls/2/reviews{_PAGE}": self.reviews,
            f"{_API}/pulls/2/comments{_PAGE}": self.comments,
            f"{_API}/pulls/2": {"state": "open", "draft": False, "merged": False},
        }
        return 200, {}, endpoints[request.full_url]

    def tick(self):
        with closing(self.board.connect()) as db:
            result = refresh(db, self.reader, self.config, board_url=fixture.ORIGIN + fixture.BASE)
        self.assertEqual(result["errors"], [])
        return result["activity"]

    def groups(self):
        activity = self.board.call(self.client, "/api/v1/tasks/T-1/activity").json["items"]
        return {event["context"]["github_review_id"]: event for event in activity
                if "github_review_id" in event["context"]}

    def test_groups_by_review_id_and_keeps_late_comments_on_the_same_activity(self):
        first = inline(56, 45)
        second = inline(104, 45, "contributor", body="[example](https://example.test/)")
        separate = inline(65, 46)
        self.comments[:] = [second, separate, first]

        self.assertEqual(self.tick(), 2)
        self.assertEqual(self.tick(), 0)
        groups = self.groups()
        self.assertEqual(set(groups), {45, 46})
        review = groups[45]
        evidence = review["context"]["github_review_comments"]
        self.assertEqual([comment["comment_id"] for comment in evidence], [56, 104])
        self.assertEqual([comment["actor"] for comment in evidence], ["reviewer", "contributor"])
        self.assertEqual([comment["url"] for comment in evidence],
                         [f"{_PULL}#discussion_r56", f"{_PULL}#discussion_r104"])
        self.assertIn(f"{_PULL}#discussion_r104", review["details"])
        self.assertIn(r"\[example\]", review["details"])
        self.assertEqual([link["url"] for link in review["links"]], [_PULL, f"{_PULL}#pullrequestreview-45"])

        late = inline(109, 45, at="2026-11-20T10:01:00Z")
        self.comments[:] = [late, separate]
        if not self.postgres_dsn:
            self.board.action(self.client, "fetch-github", {"id": "T-1"})
        self.assertEqual(self.tick(), 0)
        self.assertEqual(set(self.groups()), {45, 46})
        amended = self.groups()[45]
        self.assertEqual(amended["id"], review["id"])
        self.assertEqual(amended["note"], "GitHub review #45 has 3 inline comments.")
        self.assertEqual([comment["comment_id"] for comment in amended["context"]["github_review_comments"]],
                         [56, 104, 109])
        self.assertIn(f"{_PULL}#discussion_r109", amended["details"])
        with closing(self.board.connect()) as db:
            notices = {row["event_id"] for row in db.execute("SELECT event_id FROM extension_notifications")}
        self.assertEqual(notices, {review["id"], groups[46]["id"]})

    def test_old_receipts_are_kept_and_ordinary_activity_cap_does_not_drop_comments(self):
        self.comments[:] = [inline(56, None)]
        self.assertEqual(self.tick(), 1)
        self.timeline[:] = [
            {"event": "commented", "id": number, "created_at": "2026-11-20T10:01:00Z",
             "user": {"login": "contributor"}, "body": "Ordinary comment."}
            for number in range(200, 220)
        ]
        self.comments[:] = [inline(56, 45), inline(57, 45)]

        self.assertEqual(self.tick(), 1)
        self.assertEqual(self.tick(), 0)
        group = self.groups()[45]
        self.assertEqual([comment["comment_id"] for comment in group["context"]["github_review_comments"]], [57])
        with closing(self.board.connect()) as db:
            receipts = {row["observation"] for row in db.execute("SELECT observation FROM extension_deliveries")}
        self.assertEqual(receipts, {"activity:github:review_comment:56", "activity:github:review_comment:57",
                                    "activity:github:review-inline:45"})
        self.comments[:] = [inline(57, None)]
        self.assertEqual(self.tick(), 0)
        self.assertEqual(self.groups()[45]["id"], group["id"])
