"""Check the sender's status file across heartbeats and failed publications."""

from contextlib import closing
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

from taskboard_server import managed_ready_service as service


class SenderStatusTest(TestCase):
    def test_each_heartbeat_writes_one_fresh_json_body_and_newline(self):
        with TemporaryDirectory() as directory, closing(service._Publisher()) as publisher:
            path = Path(directory) / "status.json"
            data = {"pid": os.getpid(), "scopes": [{"status": "café"}]}
            for tick in (1, 2):
                data["scopes"][0]["tick"] = tick
                output = NamedTemporaryFile("w", encoding="utf-8", dir=directory, delete=False)
                output.write = Mock(wraps=output.write)
                with patch.object(service, "NamedTemporaryFile", return_value=output):
                    publisher.publish(path, data)
                body = json.dumps(data)
                self.assertEqual(output.write.call_args_list, [call(body), call("\n")])
                self.assertEqual(path.read_bytes(), (body + "\n").encode("utf-8"))

    def test_failed_heartbeat_keeps_previous_file_locked_until_retry(self):
        with TemporaryDirectory() as directory, closing(service._Publisher()) as publisher:
            path = Path(directory) / "status.json"
            publisher.publish(path, {"tick": 1})
            with path.open("rb") as previous:
                with self.assertRaises(TypeError):
                    publisher.publish(path, {"tick": object()})
                with patch.object(service.os, "replace", side_effect=OSError), self.assertRaises(OSError):
                    publisher.publish(path, {"tick": 2})
                self.assertEqual(list(path.parent.iterdir()), [path])
                self.assertEqual(path.read_bytes(), b'{"tick": 1}\n')
                with self.assertRaises(BlockingIOError):
                    flock(previous, LOCK_EX | LOCK_NB)
                publisher.publish(path, {"tick": 3})
                flock(previous, LOCK_EX | LOCK_NB)
                self.assertEqual(path.read_bytes(), b'{"tick": 3}\n')
