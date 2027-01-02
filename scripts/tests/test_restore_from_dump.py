"""Tests for scripts/restore-from-dump.sh (issue #2703).

Covers the safety contract: explicit args, fail-closed flags, status/log
markers, and detached fallback. Uses fake docker/psql binaries (no real DB).
"""
from __future__ import annotations

import os
import stat
import subprocess
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "restore-from-dump.sh"


def _write_exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _base_env(tmp_path: Path) -> dict[str, str]:
    env = os.environ.copy()
    # Keep PATH minimal but functional; tests prepend fake bin.
    env["PATH"] = f"{tmp_path / 'bin'}:{env.get('PATH', '')}"
    return env


def _make_fake_docker(bin_dir: Path, *, fail: bool = False, log_path: Path | None = None) -> None:
    # Fake `docker` that emulates the tiny subset used by the restore script:
    #   docker exec -i <container> psql -U ... -d ... [--single-transaction -v ON_ERROR_STOP=1|-tA -c ...]
    # It reads stdin (the dump) so the pipeline behaves realistically.
    fail_flag = "1" if fail else "0"
    log = str(log_path) if log_path else ""
    _write_exe(
        bin_dir / "docker",
        textwrap.dedent(
            f"""\
            #!/usr/bin/env bash
            set -euo pipefail
            printf '%s\\n' "$@" >> {log!r} || true
            # consume stdin if any (dump pipe)
            if [ ! -t 0 ]; then cat >/dev/null || true; fi
            # count query
            for a in "$@"; do
              if [ "$a" = "SELECT count(*) FROM pg_stat_user_tables;" ]; then
                echo "  42"
                exit 0
              fi
              if [[ "$a" == SELECT\\ relname* ]]; then
                echo "artifact=10"
                echo "project=32"
                exit 0
              fi
            done
            # restore invocation: fail if requested
            if [ "{fail_flag}" = "1" ]; then
              echo "psql: simulated failure" >&2
              exit 2
            fi
            exit 0
            """
        ),
    )


def _run(args: list[str], *, env: dict[str, str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(cwd or REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
    )


def test_bash_syntax_ok() -> None:
    r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_help_mentions_required_flags() -> None:
    r = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True)
    # help exits 2 (usage) but must show contract
    assert "--dump" in r.stderr
    assert "--single-transaction" in r.stderr or "single-transaction" in r.stderr
    assert "--detach" in r.stderr


def test_missing_dump_fails_fast(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    env = _base_env(tmp_path)
    r = _run(["bash", str(SCRIPT), "--db", "reqogniloom", "--db-user", "reqogniloom", "--container", "pg"], env=env)
    assert r.returncode != 0
    assert "dump" in (r.stderr + r.stdout).lower()


def test_missing_target_fails_fast(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    dump = tmp_path / "d.sql.gz"
    dump.write_bytes(b"not-a-real-gzip-but-existence-checked")
    env = _base_env(tmp_path)
    r = _run(["bash", str(SCRIPT), "--dump", str(dump), "--db", "reqogniloom", "--db-user", "reqogniloom"], env=env)
    assert r.returncode != 0
    assert "container" in (r.stderr + r.stdout).lower() or "compose-service" in (r.stderr + r.stdout).lower()


def test_nonexistent_dump_fails_fast(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()
    env = _base_env(tmp_path)
    r = _run(
        ["bash", str(SCRIPT), "--dump", str(tmp_path / "nope.sql.gz"), "--db", "reqogniloom", "--db-user", "reqogniloom", "--container", "pg"],
        env=env,
    )
    assert r.returncode != 0
    assert "not found" in (r.stderr + r.stdout).lower()


def test_foreground_restore_success_writes_done_status(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker_log = tmp_path / "docker.log"
    _make_fake_docker(bin_dir, fail=False, log_path=docker_log)
    dump = tmp_path / "reqogniloom_20260101_000000.sql.gz"
    # content doesn't matter; fake docker consumes stdin, gunzip will be used.
    # use a real gzip stream so gunzip -c works.
    import gzip

    dump.write_bytes(gzip.compress(b"-- dump\nCOPY public.t (id) FROM stdin;\n1\n\\.\n"))
    status = tmp_path / "my.status"
    log = tmp_path / "my.log"
    env = _base_env(tmp_path)
    r = _run(
        [
            "bash", str(SCRIPT),
            "--dump", str(dump),
            "--db", "reqogniloom",
            "--db-user", "reqogniloom",
            "--container", "reqogniloom-postgres-1",
            "--name", "myrestore",
            "--status-file", str(status),
            "--log-file", str(log),
        ],
        env=env,
    )
    assert r.returncode == 0, r.stderr + "\n" + r.stdout
    status_text = status.read_text(encoding="utf-8")
    assert "state=done" in status_text
    assert "exit_code=0" in status_text
    assert "db=reqogniloom" in status_text
    assert str(log) in status_text
    # fail-closed psql flags were passed
    docker_args = docker_log.read_text(encoding="utf-8")
    assert "--single-transaction" in docker_args
    assert "ON_ERROR_STOP=1" in docker_args
    # final status surfaced to operator
    assert "DONE" in r.stderr


def test_foreground_restore_failure_writes_failed_status(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _make_fake_docker(bin_dir, fail=True)
    import gzip

    dump = tmp_path / "dump.sql.gz"
    dump.write_bytes(gzip.compress(b"SELECT 1/0;\n"))
    status = tmp_path / "fail.status"
    log = tmp_path / "fail.log"
    env = _base_env(tmp_path)
    r = _run(
        [
            "bash", str(SCRIPT),
            "--dump", str(dump),
            "--db", "reqogniloom",
            "--db-user", "reqogniloom",
            "--container", "reqogniloom-postgres-1",
            "--status-file", str(status),
            "--log-file", str(log),
        ],
        env=env,
    )
    assert r.returncode != 0
    status_text = status.read_text(encoding="utf-8")
    assert "state=failed" in status_text
    assert "exit_code=0" not in status_text.splitlines()
    # exit code is non-zero
    exit_lines = [l for l in status_text.splitlines() if l.startswith("exit_code=")]
    assert exit_lines and exit_lines[0] != "exit_code=0"
    assert "FAILED" in r.stderr


def test_detach_uses_nohup_fallback_when_no_systemd(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _make_fake_docker(bin_dir, fail=False)
    # Provide nohup that runs the command in foreground (deterministic for test).
    _write_exe(
        bin_dir / "nohup",
        "#!/usr/bin/env bash\n"
        'exec "$@"\n',
    )
    # Force systemd-run path to fail so the script falls back to nohup.
    _write_exe(bin_dir / "systemd-run", "#!/usr/bin/env bash\nexit 1\n")
    env = _base_env(tmp_path)
    env["PATH"] = str(bin_dir) + ":/usr/bin:/bin"
    import gzip

    dump = tmp_path / "dump.sql.gz"
    dump.write_bytes(gzip.compress(b"COPY public.t (id) FROM stdin;\n1\n\\.\n"))
    status = tmp_path / "det.status"
    log = tmp_path / "det.log"
    r = _run(
        [
            "bash", str(SCRIPT),
            "--dump", str(dump),
            "--db", "reqogniloom",
            "--db-user", "reqogniloom",
            "--container", "pg1",
            "--name", "detached",
            "--status-file", str(status),
            "--log-file", str(log),
            "--detach",
        ],
        env=env,
    )
    assert r.returncode == 0, r.stderr + "\n" + r.stdout
    assert "detached via nohup" in r.stderr
    assert str(status) in r.stderr
    assert str(log) in r.stderr
    # Worker runs in background; wait for it to finish.
    import time
    deadline = time.time() + 10
    status_text = ""
    while time.time() < deadline:
        if status.exists():
            status_text = status.read_text(encoding="utf-8")
            if status_text.startswith("state=done") or status_text.startswith("state=failed"):
                break
        time.sleep(0.1)
    assert "state=done" in status_text, status_text + "\nLOG:\n" + (log.read_text() if log.exists() else "")
