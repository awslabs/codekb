"""Run a network git command and end it when it stops making progress.

A flat timeout kills a large clone that is still transferring and lets a hung
connection hold its slot for the whole limit. ``run_git_with_stall`` measures
silence instead: git is run with ``--progress`` so it writes to stderr while it
works, and the process group is killed when no output has arrived for
``stall_s`` seconds. A stall is reported as ``subprocess.TimeoutExpired``.
"""

from __future__ import annotations

import os
import select
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

_POLL_S = 0.1


def _kill_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


def run_git_with_stall(
    argv: Sequence[str],
    *,
    stall_s: float,
    timeout_s: float | None = None,
    env: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    tail_chars: int = 8192,
) -> subprocess.CompletedProcess[str]:
    """Run ``argv`` and kill it after ``stall_s`` seconds without stderr output.

    ``timeout_s`` is an optional ceiling on the total run time. Either limit
    raises ``subprocess.TimeoutExpired`` after killing the whole process group.
    The result carries the exit code and the last ``tail_chars`` of stderr.
    """
    # argv form with no shell, as in git_ops.run_git.
    proc = subprocess.Popen(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
        [*argv],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=env,
        cwd=cwd,
        start_new_session=True,
    )
    started = time.monotonic()
    last_output = started
    tail = bytearray()
    keep = tail_chars * 4  # bytes; trimmed to characters once decoded
    assert proc.stderr is not None
    fd = proc.stderr.fileno()
    try:
        while True:
            ready, _, _ = select.select([fd], [], [], _POLL_S)
            now = time.monotonic()
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                last_output = now
                tail.extend(chunk)
                del tail[:-keep]
                continue
            if now - last_output >= stall_s:
                limit = stall_s
            elif timeout_s is not None and now - started >= timeout_s:
                limit = timeout_s
            else:
                continue
            _kill_group(proc)
            proc.wait()
            raise subprocess.TimeoutExpired(list(argv), limit)
        returncode = proc.wait()
    finally:
        if proc.poll() is None:
            _kill_group(proc)
            proc.wait()
        proc.stderr.close()
    stderr = bytes(tail).decode("utf-8", errors="replace")[-tail_chars:]
    return subprocess.CompletedProcess(list(argv), returncode, "", stderr)
