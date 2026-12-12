"""Try one ticket in a disposable offline ledger, with no server or credentials."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from checkout import add_packages

add_packages("client", "server")
import tasks_core as ledger
import tasks_projects as projects


AGENT = "Trial agent"
USER = "You"
OPTIONS = ["Return zero", "Raise ValueError"]


def run(path):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")

        def save(command, *, by=AGENT, **fields):
            args = SimpleNamespace(command=command, by=by, **fields)
            print(ledger.save_task(db, path, args, []))
            return args

        ticket = save("add", title="Handle an empty list in average()", dri=AGENT,
                      brief="Choose the behavior for an empty input.", step="Check the empty case.")
        number = projects.resolve(db, ticket.created_key)
        save("start", id=number, checklist_step=[], start_check=[], check=[], note="Check sum(values) / len(values).")
        checkpoint = "An empty list causes division by zero."
        save("log", id=number, note=checkpoint, checkpoint=True)
        print(checkpoint)
        save("assign-human", id=number, on=USER, option=OPTIONS,
             note="What should average([]) do?")

        question, = ledger.list_tasks(db, "human_review", waiting_on=USER)
        print(f"\nYour Inbox · {ticket.created_key} · {question['note']}")
        choices = ledger.event_context(question)["choices"]
        for index, label in enumerate(choices, 1):
            print(f"  {index}. {label}")
        while True:
            value = input("Choose 1 or 2, or q to stop: ").strip()
            if value.lower() == "q":
                return
            if value in ("1", "2"):
                break
        answer = choices[int(value) - 1]
        save("decide", id=number, by=USER, request_id=question["event_id"], choice=answer, note=answer)

    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        task = ledger.get_task(db, number)
        if task["state"] != "ready" or task["note"] != answer or ledger.list_tasks(db, "human_review", waiting_on=USER):
            raise RuntimeError("Could not verify the saved answer.")
        print(f"Saved answer · {task['note']}")
        print(f"{ticket.created_key} is Ready for {task['dri']}. Your Inbox is empty.")


def main():
    print("Private offline trial. A scripted agent will ask you one question. Nothing is kept after exit.")
    with TemporaryDirectory(prefix="taskboard-trial-") as workspace:
        try:
            run(Path(workspace) / "trial.sqlite3")
        except (EOFError, KeyboardInterrupt):
            print("\nTrial stopped.")
    print("Trial workspace removed.")


if __name__ == "__main__":
    main()
