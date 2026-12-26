"""Signed client acceptance checks for T-6709."""
from unittest.mock import patch

import test_tasks_service as svc


class BriefEdits(svc.BackendTestCase):
    def setUp(self):
        self.board = svc.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.board.setUp()
        self.addCleanup(self.board.doCleanups)
        app = self.board.app(portal_reader=True)
        self.owner, self.owner_id = self.board.login(app, "Avery")
        self.board.action(self.owner, "create-task", {
            "title": "Prepare review", "step": "Check the shipment.", "brief": "Keep the sample.",
        })

    def detail(self):
        return self.board.action(self.owner, "task", query_string={"id": "T-1"})

    def test_edit_preserves_blank_and_omitted(self):
        for title, fields in (("Omitted", {}), ("Empty", {"brief": ""}), ("Whitespace", {"brief": " \t "})):
            self.board.action(self.owner, "edit-task-details", {
                "id": "T-1", "title": title, "reason": "Change title.", **fields,
            })
            result = self.detail()
            self.assertEqual((result["task"]["title"], result["brief"]), (title, "Keep the sample."))

    def test_replace_then_explicit_clear(self):
        def edit(status=200, **fields):
            self.board.action(self.owner, "edit-task-details", {
                "id": "T-1", "reason": "Adjust scope.", **fields,
            }, status=status)
            return self.detail()["brief"]

        self.assertEqual(edit(brief="New sample."), "New sample.")
        for blank in ("", " \n"):
            self.assertEqual(edit(brief=blank), "New sample.")
        self.assertEqual(edit(409, clear_brief="true", brief="Other."), "New sample.")
        self.assertEqual(edit(400, clear_brief="yes"), "New sample.")
        self.assertEqual(edit(clear_brief="true"), "")

    def test_shared_cli_never_forwards_blank_to_a_prior_server(self):
        with patch.object(self.owner, "post", wraps=self.owner.post) as post:
            code, _, err = self.board.shared_cli(self.owner, "edit", "T-1", "Update.", "--title", "New", "--brief", " ")
        self.assertNotIn("brief", post.call_args.kwargs["json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.detail()["brief"], "Keep the sample.")
        code, _, err = self.board.shared_cli(self.owner, "edit", "T-1", "Remove.", "--clear-brief")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.detail()["brief"], "")

    def test_clear_requires_the_full_flag(self):
        for option in ("--c", "--cl", "--clear", "--clear-brie"):
            with self.subTest(option=option), patch.object(self.owner, "post", wraps=self.owner.post) as post:
                with self.assertRaises(SystemExit) as rejected:
                    self.board.shared_cli(self.owner, "edit", "T-1", "Update.", "--title", "New", option)
                self.assertEqual(rejected.exception.code, 2)
                post.assert_not_called()
                self.assertEqual(self.detail()["brief"], "Keep the sample.")
