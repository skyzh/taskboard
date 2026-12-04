"""Check the local command adapter's response and subprocess contract."""

import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from time import sleep
import unittest
from unittest.mock import patch

from taskboard_server.ready_command import ReadyCommand, SCHEMA, inbox_document


_INBOX_PLAN = {
    "board": "https://example.test/tasks",
    "project": "T",
    "recipient": "fixture-agent",
    "kind": "stalled",
    "cue_kind": "in_progress",
    "cue_key": "in_progress:1",
    "source_event_id": 1,
    "ticket": "T-1",
    "ticket_url": "https://example.test/tasks/tickets/T-1",
    "text": "Café order needs attention.",
}
_INBOX_RECEIPT = {
    "external_event_id": "fixture-delivery",
    "request_key": "in_progress:1",
    "source_event_id": 1,
    "status": "accepted",
    "receipt_ref": "fictional-receipt",
}


class ReadyCommandTest(unittest.TestCase):
    def command(self, program, *args):
        return ReadyCommand.parse(json.dumps([sys.executable, "-c", program, *args]))

    def test_command_receives_one_bounded_json_cue_and_no_inherited_environment(self):
        cue = {"external_event_id": "fixture-id", "source": {"event": 15}}
        program = (
            "import os, sys\n"
            "assert 'TASKBOARD_TEST_SECRET' not in os.environ\n"
            "assert sys.argv[1] == '--fixture; literal'\n"
            "assert sys.stdin.buffer.read() == sys.argv[2].encode()\n"
            "print('{\"external_event_id\":\"fixture-id\",\"status\":\"accepted\"}')\n"
        )
        command = self.command(program, "--fixture; literal", json.dumps({"schema": SCHEMA, **cue}) + "\n")
        with patch.dict(os.environ, {"TASKBOARD_TEST_SECRET": "fictional"}):
            self.assertEqual(command(cue), "accepted")

    def test_inbox_command_reads_one_frozen_document_and_matches_its_receipt(self):
        document = inbox_document(_INBOX_PLAN, "fixture-delivery")
        self.assertTrue(document.endswith(b"\n"))
        self.assertEqual(json.loads(document), {
            "schema": "taskboard.inbox-command.v1",
            "external_event_id": "fixture-delivery",
            "request_key": "in_progress:1",
            "board": "https://example.test/tasks",
            "project": "T",
            "recipient": "fixture-agent",
            "kind": "stalled",
            "source_event_id": 1,
            "ticket": "T-1",
            "ticket_url": "https://example.test/tasks/tickets/T-1",
            "text": "Café order needs attention.",
        })
        program = (
            "import sys\n"
            "assert sys.stdin.buffer.read() == sys.argv[1].encode()\n"
            "print(sys.argv[2])\n"
        )
        for status, outcome in (("accepted", "accepted"), ("refused", "rejected")):
            with self.subTest(status=status):
                receipt = {**_INBOX_RECEIPT, "status": status}
                command = self.command(program, document.decode(), json.dumps(receipt))
                self.assertEqual(command.deliver_inbox(document), (outcome, receipt["receipt_ref"]))

    def test_inbox_command_leaves_unconfirmed_receipts_unknown(self):
        document = inbox_document(_INBOX_PLAN, "fixture-delivery")
        variants = (
            {"external_event_id": "different-delivery"},
            {"request_key": "ready:1"},
            {"source_event_id": 2},
            {"source_event_id": True},
            {"source_event_id": 1.0},
            {"status": "unknown"},
            {"status": "rejected"},
            {"receipt_ref": None},
            {"receipt_ref": " "},
            {"receipt_ref": "x" * 201},
            {"unexpected": "field"},
        )
        for fields in variants:
            with self.subTest(fields=fields):
                command = self.command("import sys; print(sys.argv[1])", json.dumps({**_INBOX_RECEIPT, **fields}))
                self.assertEqual(command.deliver_inbox(document), ("unknown", None))
        refusal = json.dumps({**_INBOX_RECEIPT, "status": "refused"})
        command = self.command("import sys; print(sys.argv[1]); raise SystemExit(1)", refusal)
        self.assertEqual(command.deliver_inbox(document), ("unknown", None))

    def test_inbox_command_timeout_stays_unknown(self):
        document = inbox_document(_INBOX_PLAN, "fixture-delivery")
        command = self.command("import sys, time; sys.stdin.buffer.read(); time.sleep(10)")
        with patch("taskboard_server.ready_command._TIMEOUT", 0.3):
            self.assertEqual(command.deliver_inbox(document), ("unknown", None))

    def test_invalid_or_unconfirmed_responses_stay_unknown(self):
        cue = {"external_event_id": "fixture-id"}
        cases = (
            self.command("print('{\"external_event_id\":\"other\",\"status\":\"accepted\"}')"),
            self.command("print('{\"external_event_id\":\"fixture-id\",\"status\":\"rejected\"}'); raise SystemExit(1)"),
            self.command("print('[' * 1500 + '0' + ']' * 1500)"),
            self.command("print('unstructured output')"),
            ReadyCommand.parse('["/fictional/example/taskboard-command"]'),
        )
        for i, command in enumerate(cases):
            with self.subTest(case=i):
                self.assertEqual(command(cue), "unknown")

    def test_sustained_stdout_is_stopped_at_the_read_limit(self):
        command = self.command(
            "import os\n"
            "while True:\n"
            "    os.write(1, b'x' * 65536)\n"
        )
        chunks = []

        def capture(fd, requested):
            chunk = os.read(fd, requested)
            chunks.append(len(chunk))
            return chunk

        with patch("taskboard_server.ready_command.read", side_effect=capture):
            self.assertEqual(command({"external_event_id": "fixture-id"}), "unknown")
        self.assertEqual(sum(chunks), 4097)

    def test_one_deadline_covers_waiting_after_stdout_closes(self):
        command = self.command("import os, time; os.close(1); time.sleep(10)")
        with patch("taskboard_server.ready_command._TIMEOUT", 0.3):
            self.assertEqual(command({"external_event_id": "fixture-id"}), "unknown")

    def test_deadline_stops_spawned_helper_after_wrapper_exits(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            listener.settimeout(1)
            helper = (
                "import socket, sys\n"
                "with socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=5) as connection:\n"
                "    connection.sendall(b'1')\n"
                "    connection.recv(1)\n"
            )
            command = self.command(
                "import subprocess, sys; subprocess.Popen([sys.executable, '-c', *sys.argv[1:]])",
                helper, str(listener.getsockname()[1]),
            )
            with patch("taskboard_server.ready_command._TIMEOUT", 1):
                self.assertEqual(command({"external_event_id": "fixture-id"}), "unknown")
            with listener.accept()[0] as child:
                child.settimeout(1)
                self.assertEqual(child.recv(1), b"1")
                self.assertEqual(child.recv(1), b"")

    def test_wrapper_exit_stops_helper_with_separate_stdout(self):
        helper = (
            "from pathlib import Path\n"
            "import sys, time\n"
            "started, release, delivered = map(Path, sys.argv[1:])\n"
            "started.touch()\n"
            "for _ in range(200):\n"
            "    if release.exists():\n"
            "        delivered.touch()\n"
            "        break\n"
            "    time.sleep(0.01)\n"
        )
        wrapper = (
            "from pathlib import Path\n"
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-c', *sys.argv[2:]], stdout=subprocess.DEVNULL)\n"
            "while not Path(sys.argv[3]).exists():\n"
            "    time.sleep(0.01)\n"
            "print('{\"external_event_id\":\"fixture-id\",\"status\":\"accepted\"}')\n"
            "raise SystemExit(int(sys.argv[1]))\n"
        )
        for exit_code, status in ((1, "unknown"), (0, "accepted")):
            with self.subTest(exit_code=exit_code), TemporaryDirectory() as directory:
                started, release, delivered = (Path(directory) / name for name in ("started", "release", "delivered"))
                command = self.command(wrapper, str(exit_code), helper, str(started), str(release), str(delivered))
                self.assertEqual(command({"external_event_id": "fixture-id"}), status)
                self.assertTrue(started.exists())
                release.touch()
                sleep(0.5)
                self.assertFalse(delivered.exists())

    def test_operator_must_configure_argument_array_and_absolute_executable(self):
        for value in ("echo", '"echo hi"', '[]', '["echo"]', '["/bin/echo", null]', "[" * 2000):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ReadyCommand.parse(value)
