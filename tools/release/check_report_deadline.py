"""Run the offline Reports fixture only when native Linux binding works."""

import os
from pathlib import Path
import signal
import socket
import struct
import sys
import unittest


def check_binding():
    if sys.platform != "linux":
        raise RuntimeError("The native Reports check requires Linux.")
    sender, receiver = socket.socketpair()
    with sender, receiver:
        peer = receiver.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        if struct.unpack("3i", peer)[:2] != (os.getpid(), os.getuid()):
            raise RuntimeError("Unexpected socket peer.")
        handle = os.pidfd_open(os.getpid())
        try:
            socket.send_fds(sender, [b"?"], [handle])
            _, (received,), _, _ = socket.recv_fds(receiver, 1, 1)
            try:
                signal.pidfd_send_signal(received, 0)
            finally:
                os.close(received)
        finally:
            os.close(handle)


if __name__ == "__main__":
    check_binding()
    root = Path(__file__).resolve().parents[2]
    sys.path[1:1] = [str(root / path) for path in (
        ".", "packages/server/src", "packages/client/src", "packages/cli/src", "tests/integration",
    )]
    suite = unittest.defaultTestLoader.loadTestsFromNames([
        "test_report_deadline", "test_decision_answer_launch.ReportsLaunchTest", "test_report_stage_sample",
    ])
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
