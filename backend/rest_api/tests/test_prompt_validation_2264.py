"""REST coverage for the three prompt-validation stages (issue #2264).

Mirrors the JWT + APIClient pattern of ``test_prompt_template_slots.py``.
"""
from __future__ import annotations

import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from application.prompt_validation_service import (
    PROMPT_HARDOFF_VIOLATION,
    PROMPT_MISSING_REQUIRED,
    PROMPT_UNKNOWN_VAR,
)
from auth_tenancy.models import ROLE_ADMIN, ROLE_EDITOR, UserRole
from persistence.middleware import clear_request_tenant, set_request_tenant
from persistence.models import Tenant, User, Workspace

_JWT_OVERRIDES = dict(
    AUTH_JWT_SECRET="test-secret-not-a-real-key",
    AUTH_JWT_ISSUER="reqflow",
    AUTH_JWT_AUDIENCE="reqflow-api",
    AUTH_JWT_TTL_SECONDS=3600,
)

_BASE = "/api/v1/prompt-templates/slots/"


@pytest.fixture
def pv_rest_ctx(db):
    tenant = Tenant.objects.create(name="PVR T", slug="pvr-t", is_active=True)
    admin = User.objects.create(
        username="pvradmin", email="pvradmin@t.test", tenant=tenant
    )
    admin.set_password("pvrpass123")
    admin.save(update_fields=["password"])
    editor = User.objects.create(
        username="pvreditor", email="pvreditor@t.test", tenant=tenant
    )
    editor.set_password("pvrpass123")
    editor.save(update_fields=["password"])
    set_request_tenant(tenant.id)
    try:
        workspace = Workspace.objects.create(
            tenant=tenant, name="PVR WS", preset={"name": "extended"}
        )
        UserRole.objects.create(
            tenant=tenant, user=admin, workspace=workspace, role=ROLE_ADMIN
        )
        UserRole.objects.create(
            tenant=tenant, user=editor, workspace=workspace, role=ROLE_EDITOR
        )
        yield tenant, workspace
    finally:
        clear_request_tenant()


def _client(username: str = "pvradmin") -> APIClient:
    client = APIClient()
    resp = client.post(
        "/api/v1/auth/login/",
        {"username": username, "password": "pvrpass123"},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {resp.json()['token']}")
    return client


def _codes(body: dict) -> list[str]:
    return [item["code"] for item in body["findings"]]


# ---------------------------------------------------------------------------
# Stage 1
# ---------------------------------------------------------------------------


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_validate_reports_unknown_placeholder(pv_rest_ctx):
    resp = _client().post(
        f"{_BASE}need_to_sysreq/validate/",
        {"content": "You are an assistant. Your task: {typo_var}."},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["source"] == "provided"
    assert body["valid"] is False
    assert PROMPT_UNKNOWN_VAR in _codes(body)
    assert body["unknown_placeholders"] == ["typo_var"]


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_validate_reports_empty_body(pv_rest_ctx):
    resp = _client().post(
        f"{_BASE}need_to_sysreq/validate/", {"content": ""}, format="json"
    )
    assert resp.status_code == 200, resp.content
    assert _codes(resp.json()) == [PROMPT_MISSING_REQUIRED]


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_validate_accepts_the_factory_bundle_compression_default(pv_rest_ctx):
    """#2577: the shipped factory default no longer violates its HARD_OFF contract.

    The detection itself is still pinned by the injected-body case below.
    """
    resp = _client().post(f"{_BASE}bundle_compression/validate/", {}, format="json")
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["source"] == "factory"
    assert PROMPT_HARDOFF_VIOLATION not in _codes(body)


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_validate_still_flags_a_memory_reference_on_a_hard_off_slot(pv_rest_ctx):
    """Regression (issue #2264): an injected body that references memory is flagged."""
    resp = _client().post(
        f"{_BASE}bundle_compression/validate/",
        {"content": "Compress this. Context: {memory_context}\n{unknown_thing}"},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    assert PROMPT_HARDOFF_VIOLATION in _codes(resp.json())


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_validate_unknown_slot_is_404(pv_rest_ctx):
    resp = _client().post(f"{_BASE}no_such_slot/validate/", {}, format="json")
    assert resp.status_code == 404, resp.content


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_validate_requires_admin(pv_rest_ctx):
    resp = _client("pvreditor").post(
        f"{_BASE}need_to_sysreq/validate/", {}, format="json"
    )
    assert resp.status_code == 403


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_put_returns_static_validation_without_blocking_the_save(pv_rest_ctx):
    """Issue #2264: the save path reports stage-1 findings, additively."""
    resp = _client().put(
        f"{_BASE}need_to_sysreq/",
        {"content": "You are an assistant. Your task: {typo_var}."},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["effective_content"] == "You are an assistant. Your task: {typo_var}."
    assert body["validation"]["valid"] is False
    assert PROMPT_UNKNOWN_VAR in _codes(body["validation"])


# ---------------------------------------------------------------------------
# Stage 2
# ---------------------------------------------------------------------------


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_render_preview_returns_rendered_text_and_resolved_values(pv_rest_ctx):
    resp = _client().post(
        f"{_BASE}need_to_sysreq/render-preview/",
        {
            "fixtures": "workspace",
            "variables": {
                "need_title": "Preview Title",
                "need_description": "Preview description",
            },
        },
        format="json",
    )
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert "Preview Title" in body["rendered"]
    assert body["resolved_variables"]["need_title"] == "Preview Title"
    assert body["unfilled"] == []
    assert body["token_estimate"] > 0
    assert body["validation"]["valid"] is True


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_render_preview_malformed_variables_is_400(pv_rest_ctx):
    resp = _client().post(
        f"{_BASE}need_to_sysreq/render-preview/",
        {"variables": ["not", "an", "object"]},
        format="json",
    )
    assert resp.status_code == 400, resp.content


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_render_preview_scope_workspace_without_override_is_404(pv_rest_ctx):
    _, workspace = pv_rest_ctx
    resp = _client().post(
        f"{_BASE}need_to_sysreq/render-preview/?workspace_id={workspace.id}",
        {"scope": "workspace"},
        format="json",
    )
    assert resp.status_code == 404, resp.content


# ---------------------------------------------------------------------------
# Stage 3
# ---------------------------------------------------------------------------


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_review_degrades_to_unavailable_with_mock(pv_rest_ctx, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    resp = _client().post(
        f"{_BASE}need_to_sysreq/review/",
        {"content": "You are an assistant. Your task: review this."},
        format="json",
    )
    assert resp.status_code == 200, resp.content
    body = resp.json()
    assert body["status"] == "unavailable"
    assert body["degraded"] is True
    assert body["reason"] == "mock_provider"
    assert body["score"] is None


@override_settings(**_JWT_OVERRIDES)
@pytest.mark.django_db
def test_review_requires_admin(pv_rest_ctx):
    resp = _client("pvreditor").post(
        f"{_BASE}need_to_sysreq/review/", {}, format="json"
    )
    assert resp.status_code == 403
