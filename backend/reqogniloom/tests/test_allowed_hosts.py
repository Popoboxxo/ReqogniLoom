"""Regression tests for ``ALLOWED_HOSTS`` resolution (#2145).

The dev stack is reached through whatever LAN address the machine has
(``http://172.20.5.64:8001``); the strict ``ALLOWED_HOSTS`` list rejected every
such request with ``DisallowedHost`` (HTTP 400) in
``CommonMiddleware.process_request``. The resolver lets a dev overlay supply
``DJANGO_ALLOWED_HOSTS`` without editing the strict production ``.env`` value.

Load-bearing semantics:

* A non-empty ``DJANGO_ALLOWED_HOSTS`` wins over the ``ALLOWED_HOSTS`` list; an
  empty/whitespace-only override falls back to that list.
* Empty and whitespace-only entries are dropped on both paths.
* ``"*"`` under ``DJANGO_ENV=production`` warns (a dev box is legitimately
  labelled ``production``, so raising would break it); under any non-production
  environment it stays silent.
"""

from __future__ import annotations

import pytest

from reqogniloom import settings as project_settings


def _resolve(override: str, hosts: list[str], django_env: str) -> list[str]:
    return project_settings._resolve_allowed_hosts(
        override=override, hosts=hosts, django_env=django_env
    )


def test_override_wins_over_base_list() -> None:
    assert _resolve(
        override="172.20.5.64,example.com",
        hosts=["localhost", "backend"],
        django_env="production",
    ) == ["172.20.5.64", "example.com"]


def test_empty_override_falls_back_to_base_list() -> None:
    assert _resolve(
        override="",
        hosts=["localhost", "127.0.0.1", "backend"],
        django_env="production",
    ) == ["localhost", "127.0.0.1", "backend"]


@pytest.mark.parametrize(
    ("override", "hosts", "expected"),
    [
        (" , , ", ["localhost", "  ", "backend"], ["localhost", "backend"]),
        (" 172.20.5.64 ,, example.com ", ["localhost"], ["172.20.5.64", "example.com"]),
        ("", ["localhost", "", "   "], ["localhost"]),
    ],
)
def test_empty_and_whitespace_entries_are_dropped(
    override: str, hosts: list[str], expected: list[str]
) -> None:
    assert _resolve(override=override, hosts=hosts, django_env="development") == expected


def test_wildcard_override_in_production_warns() -> None:
    with pytest.warns(RuntimeWarning, match="DJANGO_ALLOWED_HOSTS"):
        result = _resolve(override="*", hosts=["localhost"], django_env="production")
    assert result == ["*"]


def test_wildcard_in_base_list_in_production_warns() -> None:
    with pytest.warns(RuntimeWarning, match="ALLOWED_HOSTS"):
        result = _resolve(override="", hosts=["*"], django_env="production")
    assert result == ["*"]


def test_wildcard_in_development_does_not_warn(
    recwarn: pytest.WarningsRecorder,
) -> None:
    assert _resolve(override="*", hosts=["localhost"], django_env="development") == ["*"]
    assert not recwarn


def test_explicit_production_list_is_unchanged_and_silent(
    recwarn: pytest.WarningsRecorder,
) -> None:
    hosts = ["localhost", "127.0.0.1", "backend"]
    assert _resolve(override="", hosts=hosts, django_env="production") == hosts
    assert not recwarn
