"""Issue #2309 — env-driven staticfiles storage switch (dev-only opt-out).

The DRF Browsable API renders ``rest_framework/css/*`` through ``{% static %}``.
With ``ManifestStaticFilesStorage`` and no ``staticfiles.json`` manifest (the
dev compose overlay hides the image's baked ``/app/staticfiles/`` behind the
``./backend:/app`` bind mount) that render raises and the request becomes a 500.

``reqogniloom.settings._staticfiles_storage_backend`` keeps the manifest backend
as the DEFAULT and only switches to plain storage for an explicit
``STATICFILES_USE_MANIFEST=False``. These tests prove both halves:

* ``test_opt_out_selects_plain_storage`` — fails if the switch does not exist
  (that is the negative control for the fix);
* ``test_default_keeps_manifest_storage`` — the "production is not weakened"
  guarantee: with nothing set, the resolved backend is unchanged.

Why a module reload instead of asserting ``django.conf.settings``: the live
settings object wraps ``reqogniloom.settings_test``, which deliberately
overrides ``STORAGES`` to plain storage (see settings_test.py). Asserting the
live value would therefore say nothing about the production default. Reloading
``reqogniloom.settings`` reads the module's own resolution path; the autouse
fixture reinstalls it with the opt-out removed afterwards, so no later test sees
a leaked value. ``django.conf.settings`` itself is not touched by the reload.
"""

from __future__ import annotations

import importlib
import os

import pytest

import reqogniloom.settings as base_settings

MANIFEST_BACKEND = "whitenoise.storage.CompressedManifestStaticFilesStorage"
PLAIN_BACKEND = "django.contrib.staticfiles.storage.StaticFilesStorage"
_OPT_OUT_ENV_VAR = "STATICFILES_USE_MANIFEST"


@pytest.fixture(autouse=True)
def _restore_base_settings() -> None:
    """Reload ``reqogniloom.settings`` with the opt-out removed after each test.

    Without this, a test that reloaded the module while
    ``STATICFILES_USE_MANIFEST=False`` was set would leave the plain backend in
    ``sys.modules['reqogniloom.settings']`` for the rest of the session.
    """
    yield
    os.environ.pop(_OPT_OUT_ENV_VAR, None)
    importlib.reload(base_settings)


def test_default_keeps_manifest_storage(monkeypatch) -> None:
    """(d) Nothing set -> the production manifest backend (unchanged default)."""
    monkeypatch.delenv(_OPT_OUT_ENV_VAR, raising=False)
    importlib.reload(base_settings)

    assert base_settings._staticfiles_storage_backend() == MANIFEST_BACKEND
    assert base_settings.STORAGES["staticfiles"]["BACKEND"] == MANIFEST_BACKEND


def test_opt_out_selects_plain_storage(monkeypatch) -> None:
    """(b) ``STATICFILES_USE_MANIFEST=False`` -> plain, manifest-free storage."""
    monkeypatch.setenv(_OPT_OUT_ENV_VAR, "False")
    importlib.reload(base_settings)

    assert base_settings._staticfiles_storage_backend() == PLAIN_BACKEND
    assert base_settings.STORAGES["staticfiles"]["BACKEND"] == PLAIN_BACKEND


def test_explicit_true_keeps_manifest_storage(monkeypatch) -> None:
    """An explicit ``True`` (e.g. a prod operator pinning it) is not the opt-out."""
    monkeypatch.setenv(_OPT_OUT_ENV_VAR, "True")
    importlib.reload(base_settings)

    assert base_settings.STORAGES["staticfiles"]["BACKEND"] == MANIFEST_BACKEND
