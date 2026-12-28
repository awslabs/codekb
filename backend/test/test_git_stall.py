"""A git clone or fetch ends when git goes quiet, not after a fixed time."""

import os
import stat
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

from src.analysis import git_ops
from src.analysis.git_stall import run_git_with_stall
from src.service.codekb_service import CodeKBService


def _py(script: str) -> list[str]:
    return [sys.executable, "-c", script]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def fake_git(tmp_path, monkeypatch):
    """A stand-in ``git`` on PATH: progress on stderr for $FAKE_GIT_SECONDS, then success."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "git"
    script.write_text(
        "#!/bin/sh\n"
        'case "$*" in *rev-parse*) echo 0123456789abcdef0123456789abcdef01234567; exit 0;; esac\n'
        "i=0\n"
        'while [ $i -lt "$FAKE_GIT_SECONDS" ]; do\n'
        '  echo "Receiving objects: $i%" >&2; sleep 1; i=$((i + 1))\n'
        "done\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return script


def test_a_process_that_keeps_reporting_progress_outlives_the_stall_window():
    script = (
        "import sys, time\n"
        "for _ in range(10):\n"
        "    sys.stderr.write('Receiving objects\\n'); sys.stderr.flush(); time.sleep(0.2)\n"
    )
    result = run_git_with_stall(_py(script), stall_s=1)
    assert result.returncode == 0


def test_a_silent_process_is_killed_and_reported_as_a_timeout():
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_git_with_stall(_py("import time; time.sleep(30)"), stall_s=1)
    assert time.monotonic() - start < 5


def test_the_whole_process_group_is_killed(tmp_path):
    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(60)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        run_git_with_stall(_py(script), stall_s=1.5)
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(child)


def test_a_failing_process_returns_its_exit_code_and_stderr_tail():
    script = "import sys; sys.stderr.write('fatal: nope'); sys.exit(128)"
    result = run_git_with_stall(_py(script), stall_s=5)
    assert result.returncode == 128
    assert "fatal: nope" in result.stderr


def test_the_stderr_tail_is_bounded():
    script = "import sys; sys.stderr.write('a' * 1048576 + 'END')"
    result = run_git_with_stall(_py(script), stall_s=5, tail_chars=100)
    assert len(result.stderr) == 100
    assert result.stderr.endswith("END")


def test_the_overall_ceiling_still_applies_when_given():
    script = (
        "import sys, time\n"
        "while True:\n"
        "    sys.stderr.write('x\\n'); sys.stderr.flush(); time.sleep(0.1)\n"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        run_git_with_stall(_py(script), stall_s=5, timeout_s=1)


def test_clone_shallow_outlives_the_old_flat_timeout(fake_git, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_GIT_SECONDS", "3")
    sha = git_ops.clone_shallow(
        "https://example.invalid/repo.git",
        None,
        tmp_path / "clone",
        env=dict(os.environ),
        stall_s=1.5,
    )
    assert sha == "0123456789abcdef0123456789abcdef01234567"


def test_clone_shallow_kills_a_stalled_clone(fake_git, tmp_path):
    # Replace the progress-reporting stand-in with one that hangs without output.
    fake_git.write_text("#!/bin/sh\nsleep 30\n")
    with pytest.raises(subprocess.TimeoutExpired):
        git_ops.clone_shallow(
            "https://example.invalid/repo.git",
            None,
            tmp_path / "clone",
            env=dict(os.environ),
            stall_s=1,
        )


def test_clone_and_fetch_ask_git_for_progress(tmp_path):
    seen: list[list[str]] = []

    def runner(argv, **kwargs):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    with (
        patch.object(git_ops, "run_git_with_stall", runner),
        patch.object(
            git_ops,
            "run_git",
            lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "abc\n", ""),
        ),
    ):
        git_ops.clone_shallow("https://example.invalid/r.git", None, tmp_path / "c", env={})
        git_ops.fetch_specific_sha(tmp_path, "origin", "abc", env={})
    assert all("--progress" in argv for argv in seen)
    assert len(seen) == 2


def test_a_stalled_first_clone_marks_the_space_failed_with_a_clear_message(tmp_path):
    service = object.__new__(CodeKBService)
    stalled = subprocess.TimeoutExpired(["git", "clone"], 300)
    with (
        patch.object(CodeKBService, "_update_pipeline_status") as status,
        patch("src.service.codekb_service.run_git_with_stall", side_effect=stalled),
    ):
        result = service._acquire_source_git(
            "space-id", str(tmp_path / "x"), "https://github.com/o/r.git"
        )
    assert result is None
    args, kwargs = status.call_args
    assert args[1] == "FAILED"
    assert "stalled" in kwargs["extra"]["error"]


def test_stall_window_comes_from_config():
    with patch("src.analysis.git_ops.get_config", return_value=42):
        assert git_ops.stall_seconds(None) == 42.0
    assert git_ops.stall_seconds(7) == 7
