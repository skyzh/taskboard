"""Pending report counts, previews and continuation pages share one filter."""

from argparse import Namespace
from contextlib import closing

import tasks_core as ledger
import tasks_peer_asks as asks
import tasks_projects as projects
from tasks_storage import write
import test_tasks_service as fixtures


class ReportPendingFilterTest(fixtures.BackendTestCase):
    def test_answered_request_and_linked_review_across_pages(self):
        board = fixtures.TasksServiceTest(postgres_dsn=self.postgres_dsn)
        self.addCleanup(board.doCleanups)
        board.setUp()
        app = board.app(portal_reader=True)
        signed, owner = board.login(app, "Avery")
        _, peer = board.login(app, "Blake")

        def ticket(project):
            return ledger.create_task_record(db, Namespace(
                project=project, title="Check the sample", brief="", step="Read the sample.", by=owner, dri=owner,
            ), [], state="in_progress")

        def report(number, *, linked=False):
            job = Namespace(command="delegate", id=number, by=owner, worker=peer,
                            role="review", brief="Check the counts.", effort="high")
            ledger.change_worker_run(db, job, [])
            if linked:
                asks.create(db, Namespace(id=number, by=owner, recipient=peer, review_run=job.run,
                                          note="Review the sample."), [])
            ledger.change_worker_run(db, Namespace(command="worker-start", by=peer, run=job.run,
                                                   handle=f"sample-{job.run}"), [])
            ledger.change_worker_run(db, Namespace(command="worker-report", by=peer, run=job.run,
                                                   result="completed", note=f"Checked sample {job.run}."), [])
            return job.run

        with closing(board.connect()) as db, write(db):
            projects.register(db, "OPS", "Operations", owner)
            linked = report(ticket("T"), linked=True)
            ask = db.execute("SELECT task_id, result_event_id FROM peer_asks WHERE review_run_id = ?", (linked,)).fetchone()
            request = ledger.get_task(db, ask["task_id"])
            self.assertEqual((request["state"], request["dri"], request["event_id"]), ("ready", owner, ask["result_event_id"]))
            # Place a request report on either side of the ten-row preview boundary.
            older = report(request["id"])
            ordinary = ticket("T")
            runs = [report(ordinary) for _ in range(11)]
            newer = report(request["id"])
            ops = report(ticket("OPS"))

        for client in (app.test_client(), signed):
            for scope in ({"project": "T"}, {"scope": "all"}):
                for hide in (False, True):
                    with self.subTest(signed=client is signed, scope=scope, hide=hide):
                        args = dict(scope, view="active", hide_requests=str(hide).lower())
                        expected = runs if hide else [older, *runs, newer]
                        expected = sorted(expected + ([ops] if "scope" in scope else []), reverse=True)
                        page = board.call(client, "/api/v1/reports", query_string=dict(args, summary="true")).json
                        row = next(item for item in page["items"] if item["owner"] == owner)
                        self.assertEqual(row["report_count"], len(expected))
                        self.assertEqual([item["run_id"] for item in row["pending_reports"]], expected[:10])
                        self.assertEqual(row["pending_reports_before"], expected[9])
                        tail = board.call(client, "/api/v1/reports/pending", query_string=dict(
                            args, owner=owner, before=row["pending_reports_before"],
                        )).json
                        self.assertEqual([item["run_id"] for item in tail["items"]], expected[10:])
                        self.assertIsNone(tail["next_cursor"])

            # Single-project profiles send neither a Reports view nor a request filter.
            for extra in ({}, {"view": "profile"}):
                tail = board.call(client, "/api/v1/reports/pending", query_string={
                    "project": "T", "owner": owner, "before": runs[2], **extra,
                }).json
                self.assertEqual([item["run_id"] for item in tail["items"]], [runs[1], runs[0], older, linked])
