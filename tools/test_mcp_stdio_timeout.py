"""Verify that an installed replay deadline stops an MCP SDK stdio session."""

from contextlib import suppress
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep

import anyio
from mcp import StdioServerParameters
from mcp.client.stdio import stdio_client


SCRIPT = Path(__file__).resolve()


def serve_forever(receipt):
    with receipt.open("w", buffering=1) as output:
        print(f"{os.getpid()} {os.getpgrp()}", file=output)
        while True:
            print("running", file=output)
            sleep(0.03)


async def launch_server(receipt):
    server = StdioServerParameters(command=sys.executable, args=["-I", str(SCRIPT), "serve", str(receipt)])
    async with stdio_client(server):
        await anyio.sleep_forever()


def check_timeout():
    sys.path.insert(0, str(SCRIPT.parent))
    from check_package_installs import check_installed_stdio

    with TemporaryDirectory(prefix="taskboard-mcp-timeout-") as temporary:
        directory = Path(temporary)
        receipt = directory / "server.log"
        command = [sys.executable, "-I", SCRIPT, "launch", receipt]
        try:
            try:
                check_installed_stdio(command, cwd=directory, environment=os.environ, timeout=5)
            except subprocess.TimeoutExpired:
                assert receipt.is_file(), "The SDK stdio server did not start before the deadline."
            else:
                raise AssertionError("The package replay did not enforce its deadline.")
            pid, group = map(int, receipt.read_text().splitlines()[0].split())
            assert pid == group, "The SDK stdio server did not open a separate process group."
            before = receipt.stat().st_size
            sleep(0.2)
            assert receipt.stat().st_size == before, "The detached SDK stdio server survived the deadline."
        finally:
            if receipt.is_file() and (lines := receipt.read_text().splitlines()):
                pid = int(lines[0].split()[0])
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
    print("The installed MCP replay deadline stopped the detached SDK stdio session.", flush=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        serve_forever(Path(sys.argv[2]))
    elif sys.argv[1:2] == ["launch"]:
        anyio.run(launch_server, Path(sys.argv[2]))
    else:
        check_timeout()
