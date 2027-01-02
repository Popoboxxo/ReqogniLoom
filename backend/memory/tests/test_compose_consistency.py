"""Compose-hygiene guard for the shipped deployment files (C1-T1/T5/T6/T7/T9).

Docker-free: parses the YAML and asserts the invariants that used to drift
between the base and minimal files, and between services:

* every service rotates its logs (the Honcho four were missing it — #1740);
* every service carries ``TZ`` (display only; the DB stays UTC);
* Postgres has explicit shared memory (#1742);
* backend/celery/migrate take their memory limit from an env var with the
  measured default (#1735);
* the TLS overlay is a proxy-only overlay and is not a version carrier.

Run with::

    PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest \
        backend/memory/tests/test_compose_consistency.py -q
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY = REPO_ROOT / "deploy"

BASE = DEPLOY / "docker-compose.yml"
MINIMAL = DEPLOY / "docker-compose.minimal.yml"
TLS = DEPLOY / "docker-compose.tls.example.yml"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _services(path: Path) -> dict:
    return _load(path)["services"]


@pytest.mark.parametrize("path", [BASE, MINIMAL], ids=["base", "minimal"])
def test_every_service_rotates_logs(path: Path) -> None:
    services = _services(path)
    missing = [
        name
        for name, service in services.items()
        if "logging" not in service
        or service["logging"].get("options", {}).get("max-size") is None
    ]
    assert not missing, f"services without log rotation: {missing}"


@pytest.mark.parametrize("path", [BASE, MINIMAL], ids=["base", "minimal"])
def test_every_service_carries_tz(path: Path) -> None:
    services = _services(path)
    missing = []
    for name, service in services.items():
        env = service.get("environment") or {}
        if not isinstance(env, dict) or "TZ" not in env:
            missing.append(name)
    assert not missing, f"services without TZ: {missing}"


@pytest.mark.parametrize("path", [BASE, MINIMAL], ids=["base", "minimal"])
def test_postgres_has_explicit_shm(path: Path) -> None:
    postgres = _services(path)["postgres"]
    assert "shm_size" in postgres
    assert "POSTGRES_SHM_SIZE" in str(postgres["shm_size"])


@pytest.mark.parametrize("path", [BASE, MINIMAL], ids=["base", "minimal"])
def test_redis_maxmemory_is_tunable_and_leaves_container_headroom(path: Path) -> None:
    """#2643: maxmemory must not consume the whole container (AOF-rewrite fork)."""
    redis = _services(path)["redis"]
    command = " ".join(str(redis["command"]).split())
    env = redis.get("environment") or {}

    # env-tunable with a safer default than the old 192mb/256mb sizes (#2702).
    assert "REDIS_MAXMEMORY:-512mb" in command
    assert "maxmemory 256mb" not in command
    assert env.get("REDIS_MAXMEMORY") == "${REDIS_MAXMEMORY:-512mb}"
    # broker safety: writes must fail loudly rather than evicting queue keys.
    assert "--maxmemory-policy noeviction" in command

    limit = str(redis["deploy"]["resources"]["limits"]["memory"])
    assert limit == "512M"


def test_memory_limits_are_env_driven() -> None:
    base = _services(BASE)
    assert "BACKEND_MEM_LIMIT" in str(base["backend"]["deploy"]["resources"]["limits"])
    assert "CELERY_MEM_LIMIT" in str(base["celery"]["deploy"]["resources"]["limits"])
    assert "MIGRATE_MEM_LIMIT" in str(base["migrate"]["deploy"]["resources"]["limits"])

    minimal = _services(MINIMAL)
    assert "BACKEND_MEM_LIMIT" in str(
        minimal["backend"]["deploy"]["resources"]["limits"]
    )
    assert "MIGRATE_MEM_LIMIT" in str(
        minimal["migrate"]["deploy"]["resources"]["limits"]
    )


def test_backend_defaults_to_one_gunicorn_worker() -> None:
    """#2136: one worker by default — each worker loads its own embedding model.

    The model is a class-level lazy singleton (``llm_adapter/embedding_service``),
    so N workers hold N copies against the container's ``BACKEND_MEM_LIMIT``.
    Measured: 4 workers at 1536M were OOMKilled under embedding load, 1 worker
    stayed up. The minimal stack sets no ``command:`` and therefore runs the
    image CMD, which must carry the same default.
    """
    base = BASE.read_text(encoding="utf-8")
    assert "--workers ${BACKEND_WORKERS:-1}" in base
    assert "--workers ${BACKEND_WORKERS:-4}" not in base
    # The bounded worker is what turns `--threads` into a real ASGI concurrency
    # cap (#1166) and what emits the worker/memory warning (#2136).
    assert "-k reqogniloom.worker.BoundedUvicornWorker" in base

    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert '"--workers", "1"' in dockerfile
    assert '"--workers", "4"' not in dockerfile
    assert '"-k", "reqogniloom.worker.BoundedUvicornWorker"' in dockerfile

    # The minimal stack runs that CMD: it must not grow a second default.
    assert "command" not in _services(MINIMAL)["backend"]


def test_gunicorn_recycling_threshold_is_raised_and_tunable() -> None:
    """#2600: the single worker must not recycle every few minutes.

    At the old ``--max-requests 1000`` the QA watcher recycled the only
    gunicorn worker roughly every three minutes; with one worker there is no
    spare process to hand connections to, so a slow drain could open a short
    5xx/401 capacity gap. The finite leak lid is raised to 100000 and made
    env-tunable (``0`` disables periodic recycling). The image CMD keeps the
    fixed high default for the minimal stack, which runs no compose
    ``command:``.
    """
    # Parse the folded `command:` scalar: YAML comments are stripped, so the
    # assertions check the effective argv, not prose mentioning old values.
    command = " ".join(str(_services(BASE)["backend"]["command"]).split())

    assert "--max-requests ${GUNICORN_MAX_REQUESTS:-100000}" in command
    assert "--max-requests-jitter ${GUNICORN_MAX_REQUESTS_JITTER:-1000}" in command
    # The old low active defaults are gone from the effective command.
    assert "--max-requests 1000" not in command
    assert "--max-requests-jitter 50" not in command

    dockerfile = (REPO_ROOT / "backend" / "Dockerfile").read_text(encoding="utf-8")
    assert '"--max-requests", "100000"' in dockerfile
    assert '"--max-requests-jitter", "1000"' in dockerfile
    # Specific JSON flag/value pairs only: never assert the bare numbers,
    # which legitimately appear in the new defaults and in prose comments.
    assert '"--max-requests", "1000"' not in dockerfile
    assert '"--max-requests-jitter", "50"' not in dockerfile


def test_tls_overlay_is_proxy_only_and_not_a_version_carrier() -> None:
    services = _services(TLS)
    assert set(services) == {"caddy"}
    assert "logging" in services["caddy"]
    assert all("REQOGNILOOM_VERSION" not in str(s.get("image", "")) for s in services.values())


def test_honcho_model_pins_use_the_environment() -> None:
    """#1736: no engine module may pin a literal (deprecated) model."""
    text = BASE.read_text(encoding="utf-8")
    assert "${HONCHO_LLM_MODEL:-${LLM_MODEL:-}}" in text
    # Every active module derives from the deployment model; a literal pin may
    # outlive the provider's model and then silently stop deriving.
    assert text.count("${HONCHO_LLM_MODEL:-${LLM_MODEL:-}}") >= 9
    assert "mimo-v2.5" not in text
