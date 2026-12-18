"""Import-time guards for the MFA policy settings (#1308, Plan E / WP E3.2).

``reqogniloom/settings.py`` refuses four MFA policy values while the module is
being imported instead of clamping them or failing later on first use. That is
deliberate: every one of them widens or narrows a security budget, so a typo
must be a loud startup error rather than a silently reinterpreted number.

The four guards and their exact ranges:

=============================  ==========================================
``MFA_STAFF_ENFORCEMENT``      ``off`` | ``optional`` | ``required``
                               (stripped + lowercased, so ``REQUIRED`` and
                               ``" Required "`` are accepted, ``""`` is not)
``MFA_CHALLENGE_TTL_SECONDS``  ``1 <= n <= 900``
``MFA_TOTP_VALID_WINDOW``      ``0 <= n <= 2``
``MFA_ENROLL_GRANT_TTL_SECONDS``  ``n <= 86400`` (24 h)
=============================  ==========================================

Why this module runs subprocesses
---------------------------------
The guards are module-level statements in ``settings.py``, so they run exactly
once per interpreter. Patching ``os.environ`` and re-importing in-process would
either hit ``sys.modules`` (no re-execution, a test that can never fail) or
mutate the settings instance the rest of the suite shares. A fresh interpreter
per case is the only honest way to observe import-time behaviour — the same
pattern ``test_secret_strength.py`` uses for the weak-secret gate.

Why the environment is scrubbed
-------------------------------
The backend test stack exports ``MFA_STAFF_ENFORCEMENT=optional``
(``testing/docker-compose.test.yml``), so an inherited value would mask the
"defaults are valid" case and make an ambient override look like the default.
Every ``MFA_*`` variable is therefore removed before a case's own values are
applied, and the base environment is pinned to a *production* deployment with
synthetic secrets purely so the weak-secret gate of ``settings.py`` cannot be
the reason a case goes red (its marker is asserted absent below, see
``_WEAK_SECRET_MARKER``). No real credential is read, generated for storage or
leaked: the two literals are fixed throwaway strings and the Fernet key is
generated per case and discarded.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from reqogniloom import settings as project_settings

# ``settings.py`` lives in ``backend/reqogniloom`` -> parents[1] is the backend
# directory both on the CI runner and inside the test image (mounted at /app).
BACKEND_DIR = Path(project_settings.__file__).resolve().parents[1]

#: Fixed, throwaway values (>= 32 chars, no placeholder marker) so the cases
#: below never depend on -- and never consume -- a real credential.
_STRONG_SECRET_KEY = (
    "3f9c1d7a2b8e4f60a5c3d91e7b2f4a68c0d5e1b9f7a3c2d8e6b4a0f1c9d7e3b5a"
)
_STRONG_AUTH_JWT_SECRET = (
    "8b2e6d0a4c9f1e7b3d5a0c8f2e6b9d1a7c3f5e0b8d2a6c4f9e1b7d3a5c0f8e2b6"
)

#: Prefix of every variable the guards read; scrubbed from the inherited
#: environment so an ambient value can never masquerade as the default.
_MFA_ENV_PREFIX = "MFA_"

#: Fragment of the weak-secret gate's message. Its absence in a failure proves
#: the case failed on the guard it targets, not on the synthetic secrets.
_WEAK_SECRET_MARKER = "weak or placeholder value"


def _settings_import_env(**overrides: str) -> dict[str, str]:
    """Environment for one production-context ``reqogniloom.settings`` import.

    Args:
        **overrides: Variables applied last, so a case can both add and
            replace base values (e.g. ``DJANGO_ENV="development"``).

    Returns:
        A copy of the ambient environment with the base configuration pinned,
        every inherited ``MFA_*`` variable removed and the overrides applied.
    """
    env = dict(os.environ)
    env.update(
        {
            "DJANGO_ENV": "production",
            "DEBUG": "False",
            "DJANGO_SETTINGS_MODULE": "reqogniloom.settings",
            "SECRET_KEY": _STRONG_SECRET_KEY,
            "AUTH_JWT_SECRET": _STRONG_AUTH_JWT_SECRET,
            # Required at import time; generated per call so nothing is stored.
            "FIELD_ENCRYPTION_KEY": Fernet.generate_key().decode(),
            "DB_PASSWORD": "subprocess-test-password",
        }
    )
    for name in [name for name in env if name.startswith(_MFA_ENV_PREFIX)]:
        del env[name]
    env.update(overrides)
    return env


def _import_settings(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Import ``reqogniloom.settings`` in a fresh interpreter."""
    return subprocess.run(
        [sys.executable, "-c", "import reqogniloom.settings"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _assert_imports(env: dict[str, str]) -> None:
    """Assert the import succeeded."""
    result = _import_settings(env)
    assert result.returncode == 0, result.stderr


def _assert_import_refused(env: dict[str, str], expected_message: str) -> None:
    """Assert the import aborted with ``expected_message`` from the guard."""
    result = _import_settings(env)

    assert result.returncode != 0, (
        f"the guard did not fire: {expected_message!r} was accepted"
    )
    assert expected_message in result.stderr, result.stderr
    # A guard, not a crash: the module refuses with ImproperlyConfigured while
    # settings.py is still being imported.
    assert "ImproperlyConfigured" in result.stderr, result.stderr
    assert "reqogniloom/settings.py" in result.stderr, result.stderr
    assert _WEAK_SECRET_MARKER not in result.stderr, (
        "the case failed on the secret-strength gate instead of the MFA guard"
    )


# ---------------------------------------------------------------------------
# The harness itself: the accepted side imports *this* checkout
# ---------------------------------------------------------------------------


def test_harness_imports_the_repository_module() -> None:
    """The accepted cases import the checked-out module, not a lookalike.

    The refused cases pin the module path through the traceback frame
    (``reqogniloom/settings.py``, see ``_assert_import_refused``). A passing
    import emits no traceback, so without this control a subprocess that
    resolved an installed ``reqogniloom`` package elsewhere would make every
    accepted case pass for the wrong reason.
    """
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import reqogniloom.settings as s; print(s.__file__)",
        ],
        cwd=BACKEND_DIR,
        env=_settings_import_env(),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    imported_from = Path(result.stdout.strip()).resolve()
    assert imported_from.parent == BACKEND_DIR / "reqogniloom", imported_from


# ---------------------------------------------------------------------------
# The valid side: defaults, explicit defaults and the exact boundaries
# ---------------------------------------------------------------------------


def test_module_constants_are_the_documented_ones() -> None:
    """Pin the caps/modes the messages below quote (drift must fail here)."""
    assert project_settings.MFA_ENFORCEMENT_MODES == ("off", "optional", "required")
    assert project_settings.MFA_CHALLENGE_TTL_MAX_SECONDS == 900
    assert project_settings.MFA_TOTP_VALID_WINDOW_MAX == 2
    assert project_settings.MFA_ENROLL_GRANT_MAX_TTL_SECONDS == 86400


def test_baseline_configuration_imports() -> None:
    """No ``MFA_*`` variable set at all: every default passes every guard.

    This is the missing-value half of the pin: none of the four settings is
    mandatory, so a deployment that never mentions them must still boot.
    """
    _assert_imports(_settings_import_env())


def test_explicit_defaults_import() -> None:
    """The shipped defaults, written out, are accepted verbatim."""
    _assert_imports(
        _settings_import_env(
            MFA_STAFF_ENFORCEMENT="optional",
            MFA_CHALLENGE_TTL_SECONDS="300",
            MFA_TOTP_VALID_WINDOW="1",
            MFA_ENROLL_GRANT_TTL_SECONDS="86400",
        )
    )


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"MFA_STAFF_ENFORCEMENT": "off"}, id="enforcement-off"),
        pytest.param({"MFA_STAFF_ENFORCEMENT": "required"}, id="enforcement-required"),
        # Normalised (strip + lower), so a stylised value is not a typo.
        pytest.param({"MFA_STAFF_ENFORCEMENT": "REQUIRED"}, id="enforcement-upper"),
        pytest.param({"MFA_STAFF_ENFORCEMENT": " Required "}, id="enforcement-padded"),
        # Boundaries of the challenge-TTL range (1..900).
        pytest.param({"MFA_CHALLENGE_TTL_SECONDS": "1"}, id="challenge-ttl-min"),
        pytest.param({"MFA_CHALLENGE_TTL_SECONDS": "900"}, id="challenge-ttl-max"),
        # Boundaries of the clock-drift window (0..2).
        pytest.param({"MFA_TOTP_VALID_WINDOW": "0"}, id="totp-window-min"),
        pytest.param({"MFA_TOTP_VALID_WINDOW": "2"}, id="totp-window-max"),
        # Exactly the 24 h grant cap, and a shorter grant.
        pytest.param({"MFA_ENROLL_GRANT_TTL_SECONDS": "86400"}, id="grant-ttl-cap"),
        pytest.param({"MFA_ENROLL_GRANT_TTL_SECONDS": "3600"}, id="grant-ttl-hour"),
    ],
)
def test_accepted_values_import(overrides: dict[str, str]) -> None:
    _assert_imports(_settings_import_env(**overrides))


def test_guards_do_not_interact() -> None:
    """All four at once, non-default but valid: still one clean import."""
    _assert_imports(
        _settings_import_env(
            MFA_STAFF_ENFORCEMENT="required",
            MFA_CHALLENGE_TTL_SECONDS="60",
            MFA_TOTP_VALID_WINDOW="2",
            MFA_ENROLL_GRANT_TTL_SECONDS="7200",
        )
    )


# ---------------------------------------------------------------------------
# The refused side: one case per guard condition, message pinned verbatim
# ---------------------------------------------------------------------------

_ENFORCEMENT_MESSAGE = (
    "MFA_STAFF_ENFORCEMENT must be one of ('off', 'optional', 'required')"
)
_CHALLENGE_TTL_MESSAGE = "MFA_CHALLENGE_TTL_SECONDS must be between 1 and 900"
_TOTP_WINDOW_MESSAGE = "MFA_TOTP_VALID_WINDOW must be between 0 and 2"
_ENROLL_GRANT_MESSAGE = "MFA_ENROLL_GRANT_TTL_SECONDS must not exceed 86400 (24 h)"


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    [
        # Guard 1 -- the rollout dial. An unknown mode, and the empty string
        # that a blank compose interpolation produces.
        pytest.param(
            {"MFA_STAFF_ENFORCEMENT": "enforced"},
            f"{_ENFORCEMENT_MESSAGE}, got 'enforced'.",
            id="enforcement-unknown-mode",
        ),
        pytest.param(
            {"MFA_STAFF_ENFORCEMENT": ""},
            f"{_ENFORCEMENT_MESSAGE}, got ''.",
            id="enforcement-empty",
        ),
        # Guard 2 -- challenge lifetime. Outside the range on both ends, so the
        # lower bound cannot decay into "any positive number".
        pytest.param(
            {"MFA_CHALLENGE_TTL_SECONDS": "0"},
            f"{_CHALLENGE_TTL_MESSAGE}, got 0.",
            id="challenge-ttl-zero",
        ),
        pytest.param(
            {"MFA_CHALLENGE_TTL_SECONDS": "901"},
            f"{_CHALLENGE_TTL_MESSAGE}, got 901.",
            id="challenge-ttl-above-cap",
        ),
        # Guard 3 -- clock-drift window.
        pytest.param(
            {"MFA_TOTP_VALID_WINDOW": "-1"},
            f"{_TOTP_WINDOW_MESSAGE}, got -1.",
            id="totp-window-negative",
        ),
        pytest.param(
            {"MFA_TOTP_VALID_WINDOW": "3"},
            f"{_TOTP_WINDOW_MESSAGE}, got 3.",
            id="totp-window-above-cap",
        ),
        # Guard 4 -- enrollment grant lifetime.
        pytest.param(
            {"MFA_ENROLL_GRANT_TTL_SECONDS": "86401"},
            f"{_ENROLL_GRANT_MESSAGE}, got 86401.",
            id="grant-ttl-above-cap",
        ),
    ],
)
def test_invalid_values_abort_the_settings_import(
    overrides: dict[str, str], expected_message: str
) -> None:
    _assert_import_refused(_settings_import_env(**overrides), expected_message)


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    [
        # The guards are range checks, not production-only gates: flipping the
        # deployment switch must not be a way around them (a dev preset with a
        # 25 h grant would still be a 25 h standing enrollment permission).
        pytest.param(
            {"MFA_STAFF_ENFORCEMENT": "sometimes"},
            f"{_ENFORCEMENT_MESSAGE}, got 'sometimes'.",
            id="enforcement-unknown-mode",
        ),
        pytest.param(
            {"MFA_CHALLENGE_TTL_SECONDS": "901"},
            f"{_CHALLENGE_TTL_MESSAGE}, got 901.",
            id="challenge-ttl-above-cap",
        ),
        pytest.param(
            {"MFA_TOTP_VALID_WINDOW": "3"},
            f"{_TOTP_WINDOW_MESSAGE}, got 3.",
            id="totp-window-above-cap",
        ),
        pytest.param(
            {"MFA_ENROLL_GRANT_TTL_SECONDS": "172800"},
            f"{_ENROLL_GRANT_MESSAGE}, got 172800.",
            id="grant-ttl-above-cap",
        ),
    ],
)
def test_invalid_values_abort_outside_production_too(
    overrides: dict[str, str], expected_message: str
) -> None:
    _assert_import_refused(
        _settings_import_env(DJANGO_ENV="development", **overrides), expected_message
    )


# ---------------------------------------------------------------------------
# SECURE_PROXY_SSL_HEADER is decoupled from SECURE_SSL_REDIRECT (#2518 H-253)
# ---------------------------------------------------------------------------
#
# The header used to be derived from SECURE_SSL_REDIRECT alone, so a deployment
# that terminates TLS at the proxy (and redirects there, or not at all) while
# leaving Django's redirect off never trusted X-Forwarded-Proto: request.is_secure()
# stayed False and CSRF origin checks rejected every browser POST. The redirect
# stays opt-in and the header stays untrusted by default; the new
# TRUST_X_FORWARDED_PROTO opt-in enables the header without the redirect.


def _read_setting_expression(expression: str, env: dict[str, str]) -> str:
    """Import ``reqogniloom.settings`` in a fresh interpreter, print one value."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"import reqogniloom.settings as s; print({expression})",
        ],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_proxy_header_defaults_to_untrusted() -> None:
    """Neither opt-in set: Django must not trust a forgeable header (N3)."""
    env = _settings_import_env(
        SECURE_SSL_REDIRECT="False", TRUST_X_FORWARDED_PROTO="False"
    )

    assert _read_setting_expression("s.SECURE_PROXY_SSL_HEADER", env) == "None"


def test_proxy_header_can_be_trusted_without_the_redirect() -> None:
    """The regression: TLS-terminating proxy, but no Django-side redirect."""
    env = _settings_import_env(
        SECURE_SSL_REDIRECT="False", TRUST_X_FORWARDED_PROTO="True"
    )

    assert (
        _read_setting_expression("s.SECURE_PROXY_SSL_HEADER", env)
        == "('HTTP_X_FORWARDED_PROTO', 'https')"
    )
    # The redirect is still independently opt-in.
    assert _read_setting_expression("s.SECURE_SSL_REDIRECT", env) == "False"


def test_proxy_header_stays_trusted_with_the_redirect() -> None:
    """Backward compatibility: SECURE_SSL_REDIRECT=True still trusts the header."""
    env = _settings_import_env(
        SECURE_SSL_REDIRECT="True", TRUST_X_FORWARDED_PROTO="False"
    )

    assert (
        _read_setting_expression("s.SECURE_PROXY_SSL_HEADER", env)
        == "('HTTP_X_FORWARDED_PROTO', 'https')"
    )
