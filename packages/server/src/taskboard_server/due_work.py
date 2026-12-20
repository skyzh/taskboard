"""Run scheduled ledger work in the board job host."""

from argparse import Namespace
from contextlib import closing

import tasks_core
from tasks_storage import check_job_binding, open_job_ledger


def tick(ledger, as_of, *, deferrals_only=False):
    """Use the operator transaction. The sender owns directory Stats separately."""
    args = Namespace(command="recurring-tick", as_of=as_of, project=None, deferrals_only=deferrals_only)
    if server := getattr(ledger, "server", None):
        args.authorize = lambda db: check_job_binding(db, server)
    with closing(open_job_ledger(ledger)) as db:
        tasks_core.check_operator_schema(db)
        tasks_core.save_task(db, args, [])
