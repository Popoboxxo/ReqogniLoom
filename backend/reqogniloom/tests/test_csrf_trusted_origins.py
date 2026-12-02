"""Regression tests for ``CSRF_TRUSTED_ORIGINS`` resolution (#2153).

The dev UI is opened at ``http://127.0.0.1:5173`` or a LAN address
(``http://172.20.5.64:5173``). Django's CSRF origin check rejected every
state-changing request from those origins with
``CSRF Failed: Origin checking failed … does not match any trusted origins``
(HTTP 403) while GETs kept succeeding, because the repo-root ``.env`` narrows
``CSRF_TRUSTED_ORIGINS`` to ``http://localhost:5173``. The resolver lets a dev
overlay supply ``DJANGO_CSRF_TRUSTED_ORIGINS`` without editing the explicit
production value.

Load-bearing semantics:

* A non-empty ``DJANGO_CSRF_TRUSTED_ORIGINS`` wins over the
  ``CSRF_TRUSTED_ORIGINS`` list; an empty/whitespace-only override falls back to
  that list.
* Empty and whitespace-only entries are dropped on both paths, entries are
  trimmed.
* Origins are passed through verbatim (scheme and port untouched) — an origin
  has to match the browser's ``Origin`` header byte for byte.
* No path warns or raises: unlike ``_resolve_allowed_hosts`` there is no
  wildcard hazard, an unlisted origin simply keeps getting 403.
"""

from __future__ import annotations

import pytest

from reqogniloom import settings as project_settings


def _resolve(override: str, origins: list[str]) -> list[str]:
    return project_settings._resolve_csrf_trusted_origins(
        override=override, origins=origins
    )


def test_override_wins_over_base_list() -> None:
    assert _resolve(
        override="http://localhost:5173,http://127.0.0.1:5173",
        origins=["https://reqogniloom.example.com"],
    ) == ["http://localhost:5173", "http://127.0.0.1:5173"]


def test_empty_override_falls_back_to_base_list() -> None:
    origins = ["http://localhost:5173", "https://reqogniloom.example.com"]
    assert _resolve(override="", origins=origins) == origins


@pytest.mark.parametrize(
    ("override", "origins", "expected"),
    [
        (
            " , , ",
            ["http://localhost:5173", "  ", "http://a:1"],
            ["http://localhost:5173", "http://a:1"],
        ),
        (
            " http://a:1 ,, http://b:2 ",
            ["http://localhost:5173"],
            ["http://a:1", "http://b:2"],
        ),
        ("", ["http://localhost:5173", "", "   "], ["http://localhost:5173"]),
    ],
)
def test_empty_and_whitespace_entries_are_dropped(
    override: str, origins: list[str], expected: list[str]
) -> None:
    assert _resolve(override=override, origins=origins) == expected


def test_explicit_origins_are_preserved_verbatim(
    recwarn: pytest.WarningsRecorder,
) -> None:
    origins = [
        "https://reqogniloom.example.com",
        "http://172.20.5.64:5173",
        "http://localhost:3000",
    ]
    assert _resolve(override="", origins=origins) == origins
    assert not recwarn


def test_lan_ip_override_is_accepted_without_warning(
    recwarn: pytest.WarningsRecorder,
) -> None:
    assert _resolve(
        override="http://172.20.5.64:5173,http://127.0.0.1:5173",
        origins=["http://localhost:5173"],
    ) == ["http://172.20.5.64:5173", "http://127.0.0.1:5173"]
    assert not recwarn
