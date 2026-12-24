"""Run one Linux server that must not outlive the backend that started it.

Started as a script with the backend's pid and the server's argv, in its own session. The
process group therefore holds only this guard, the server, and the server's descendants, and
the guard stops all of it when either the backend or the server exits.
"""

from __future__ import annotations

import ctypes
import os
import select
import signal
import subprocess
import sys

_PR_SET_PDEATHSIG = 1


def main(argv: list[str]) -> int:
    if sys.platform != "linux":
        raise RuntimeError("the process guard runs only on Linux")
    backend_pid, command = int(argv[0]), argv[1:]
    try:
        # A pidfd follows the backend process, whichever of its threads started this guard.
        backend = os.pidfd_open(backend_pid)
    except ProcessLookupError:
        return 1
    if os.getppid() != backend_pid:
        return 1

    guard_pid = os.getpid()
    libc = ctypes.CDLL(None, use_errno=True)

    def stop_with_guard() -> None:
        # Covers a killed guard. The guard has one thread, so the parent-death signal, which
        # follows the parent's thread, and code between fork and exec are both safe here.
        if libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0 or os.getppid() != guard_pid:
            os._exit(1)

    server = subprocess.Popen(command, preexec_fn=stop_with_guard)
    watcher = select.poll()
    watcher.register(backend, select.POLLIN)
    watcher.register(os.pidfd_open(server.pid), select.POLLIN)
    watcher.poll()
    os.killpg(0, signal.SIGKILL)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
