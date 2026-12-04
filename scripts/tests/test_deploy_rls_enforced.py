"""D-1: the shipped Compose deployment must actually enforce RLS.

The audit (`SEC-05`, `DB-02`, `DB-01`) found that the default deployment left
the staged RLS policies permissive: the flags default to ``False`` in settings
and the Compose files never set them, so the database was no backstop at all.

The decision (2026-12-04) is to enforce in the deployment while keeping the
*code* default ``False`` so unit tests do not need a tenant GUC. That split is
easy to undo by accident — this guard pins it.
"""
from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "deploy" / "docker-compose.yml"
MINIMAL = REPO_ROOT / "deploy" / "docker-compose.minimal.yml"
ENV_EXAMPLE = REPO_ROOT / ".env.example"
SETTINGS = REPO_ROOT / "backend" / "reqogniloom" / "settings.py"
COMMAND = (
    REPO_ROOT
    / "backend"
    / "persistence"
    / "management"
    / "commands"
    / "enable_rls_hardening.py"
)

TENANT_SERVICES = ("backend", "celery", "celery-beat")


def _service(compose_path: Path, name: str) -> dict:
    document = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    return document["services"][name]


def _enabled(value: object) -> bool:
    """Accept literal true or a Compose default of true (``${X:-true}``)."""
    if value is True:
        return True
    text = str(value)
    return text == "true" or ":-true}" in text


def test_runtime_services_enforce_both_rls_scopes() -> None:
    for compose_path in (COMPOSE, MINIMAL):
        document = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
        present = [name for name in TENANT_SERVICES if name in document["services"]]
        assert "backend" in present, f"{compose_path.name} has no backend service"
        for name in present:
            service = _service(compose_path, name)
            env = service.get("environment") or {}
            for key in ("RLS_AS_ENFORCED", "RLS_PREAUTH_ENFORCED"):
                assert key in env, f"{compose_path.name}:{name} does not set {key}"
                assert _enabled(env[key]), (
                    f"{compose_path.name}:{name} {key}={env[key]!r} is not enforced"
                )


def test_migrate_flips_the_owner_only_hard_switch() -> None:
    for compose_path in (COMPOSE, MINIMAL):
        migrate = _service(compose_path, "migrate")
        env = migrate.get("environment") or {}
        assert "RLS_HARD_ENFORCE" in env, (
            f"{compose_path.name}: migrate does not set RLS_HARD_ENFORCE"
        )
        assert _enabled(env["RLS_HARD_ENFORCE"])
        command = str(migrate.get("command"))
        assert "enable_rls_hardening" in command, (
            f"{compose_path.name}: migrate never flips the hard control row"
        )
        # Regression guard: without `set -e` a failed `migrate` is masked by the
        # trailing hardening command's exit status.
        assert "set -e" in command, (
            f"{compose_path.name}: migrate script has no `set -e`; a failed "
            "migration would be reported as a successful deploy"
        )
        assert COMMAND.is_file(), "enable_rls_hardening command is missing"


def test_code_default_stays_off_for_tests() -> None:
    """The enforcement lives in Compose, not in settings defaults."""
    text = SETTINGS.read_text(encoding="utf-8")
    assert 'config("RLS_AS_ENFORCED", default=False, cast=bool)' in text
    assert 'config("RLS_PREAUTH_ENFORCED", default=False, cast=bool)' in text


def test_env_example_documents_the_switch() -> None:
    text = ENV_EXAMPLE.read_text(encoding="utf-8")
    for key in (
        "RLS_AS_ENFORCED=True",
        "RLS_PREAUTH_ENFORCED=True",
        "RLS_HARD_ENFORCE=True",
    ):
        assert key in text, f".env.example does not document {key}"
