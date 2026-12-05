"""REST adapter for embedding maintenance actions (GitHub #2210).

Covers the guards that make the two destructive-capable actions safe:

* admin-only RBAC (``HasOperationPermission`` with ``WORKSPACE_CONFIG``);
* ``dry_run`` previews change nothing;
* every apply needs the explicit confirmation token, and ``align`` apply
  additionally needs a Django superuser (deployment-wide DDL);
* an applied action writes exactly one audit entry, a preview writes none;
* ``reembed`` is idempotent/resumable and refuses to run while the storage
  cannot accept the provider's vectors.
"""
from __future__ import annotations

import pytest
from django.db import connection
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from admin_ops.embedding_maintenance import (
    ALIGN_CONFIRMATION_TEXT,
    REEMBED_CONFIRMATION_TEXT,
)
from admin_ops.embedding_rest import (
    EmbeddingAlignView,
    EmbeddingReembedView,
    EmbeddingStatusView,
)
from audit.models import AuditEntry
from auth_tenancy.context import AuthContext, AuthMethod
from auth_tenancy.models import ROLE_ADMIN
from auth_tenancy.rest import HasOperationPermission
from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS
from persistence.embedding_schema import column_type, embedding_columns
from persistence.models import Requirement
from persistence.tests.factories import make_requirement, make_workspace

from .conftest import active_tenant


def _request(method: str, url: str, *, body=None, auth: AuthContext | None = None):
    factory = APIRequestFactory()
    raw = (
        factory.get(url)
        if method == "GET"
        else factory.post(url, data=body or {}, format="json")
    )
    request = Request(raw, parsers=[JSONParser()])
    request.auth_context = auth
    request.parser_context = {"kwargs": {}, "args": (), "view": None}
    return request


def _superuser_ctx(user, tenant) -> AuthContext:
    return AuthContext(
        user_id=user.id,
        tenant_id=tenant.id,
        active_roles=(ROLE_ADMIN,),
        auth_method=AuthMethod.BEARER_TOKEN,
    )


def _column_types() -> dict[str, str | None]:
    with connection.cursor() as cursor:
        return {
            column.label: column_type(cursor, column.table, column.column)
            for column in embedding_columns()
        }


def _drift_requirement_column(embedded_rows: int) -> None:
    """Turn ``Requirement.embedding`` into ``vector(768)`` with N vectors.

    Simulates the QS deployment: the physical column is wider than the
    configured 384, and it holds vectors that an align would discard. The
    change is DDL inside the test transaction, so it rolls back automatically.
    """
    with connection.cursor() as cursor:
        # Django creates every FK DEFERRABLE INITIALLY DEFERRED; rows written
        # earlier in this (pytest) transaction leave pending trigger events,
        # and Postgres refuses ALTER TABLE while they exist — the same rule
        # ``align_embedding_dimensions`` flushes for.
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE;")
        try:
            cursor.execute("DROP INDEX IF EXISTS pl_req_embedding_hnsw;")
            cursor.execute(
                "ALTER TABLE pl_requirement ALTER COLUMN embedding "
                "TYPE vector(768) USING NULL::vector(768);"
            )
        finally:
            cursor.execute("SET CONSTRAINTS ALL DEFERRED;")
    rows = list(Requirement.objects.order_by("id")[:embedded_rows])
    for row in rows:
        row.embedding = [0.1] * 768
        row.save(update_fields=["embedding"])


class TestEmbeddingPermission:
    def test_non_admin_denied(self, regular_ctx: AuthContext) -> None:
        request = _request("GET", "/api/v1/admin/embeddings/status/", auth=regular_ctx)
        assert HasOperationPermission().has_permission(request, EmbeddingStatusView()) is False

    def test_admin_allowed(self, admin_ctx: AuthContext) -> None:
        request = _request("GET", "/api/v1/admin/embeddings/status/", auth=admin_ctx)
        assert HasOperationPermission().has_permission(request, EmbeddingStatusView()) is True

    def test_no_auth_denied(self) -> None:
        request = _request("GET", "/api/v1/admin/embeddings/status/")
        assert HasOperationPermission().has_permission(request, EmbeddingStatusView()) is False


@pytest.mark.django_db
class TestEmbeddingStatusEndpoint:
    def test_admin_gets_inventory(self, admin_ctx, tenant_a) -> None:
        with active_tenant(tenant_a):
            response = EmbeddingStatusView().get(
                _request("GET", "/api/v1/admin/embeddings/status/", auth=admin_ctx)
            )

        assert response.status_code == 200
        assert response.data["state"] in {"ok", "dimension_mismatch"}
        assert response.data["configured_dimensions"] == EMBEDDING_VECTOR_DIMENSIONS
        labels = {c["label"] for c in response.data["columns"]}
        assert labels == {
            "Requirement.embedding",
            "TraceLink.embedding",
            "Icd.embedding",
            "MemoryEntry.embedding",
        }


@pytest.mark.django_db
class TestAlignEndpoint:
    def test_dry_run_reports_plan_without_changing_the_schema(
        self, admin_ctx, tenant_a, monkeypatch
    ) -> None:
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant(tenant_a):
            workspace = make_workspace(tenant_a)
            make_requirement(workspace, title="to be discarded")
            _drift_requirement_column(embedded_rows=1)

            response = EmbeddingAlignView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/align/",
                    body={"dry_run": True},
                    auth=admin_ctx,
                )
            )
            types_after_preview = _column_types()

        assert response.status_code == 200
        body = response.data
        assert body["dry_run"] is True
        assert "Requirement.embedding" in body["pending_columns"]
        assert body["target_type"] == f"vector({EMBEDDING_VECTOR_DIMENSIONS})"
        assert body["rows_to_discard"] == 1
        assert body["requires_backup"] is True
        # Nothing changed.
        assert types_after_preview["Requirement.embedding"] == "vector(768)"

    def test_apply_without_confirmation_is_rejected(
        self, tenant_a, superuser
    ) -> None:
        with active_tenant(tenant_a):
            response = EmbeddingAlignView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/align/",
                    body={"dry_run": False},
                    auth=_superuser_ctx(superuser, tenant_a),
                )
            )
        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        assert ALIGN_CONFIRMATION_TEXT in response.data["error"]["message"]

    def test_apply_requires_a_django_superuser(self, admin_ctx, tenant_a) -> None:
        with active_tenant(tenant_a):
            response = EmbeddingAlignView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/align/",
                    body={"dry_run": False, "confirm": ALIGN_CONFIRMATION_TEXT},
                    auth=admin_ctx,
                )
            )
        assert response.status_code == 403
        assert response.data["error"]["code"] == "PERMISSION_DENIED"

    def test_superuser_apply_resizes_columns_and_audits(
        self, tenant_a, superuser, monkeypatch
    ) -> None:
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant(tenant_a):
            workspace = make_workspace(tenant_a)
            make_requirement(workspace, title="to be discarded")
            _drift_requirement_column(embedded_rows=1)

            response = EmbeddingAlignView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/align/",
                    body={
                        "dry_run": False,
                        "confirm": ALIGN_CONFIRMATION_TEXT,
                        "change_reason": "realign 384",
                    },
                    auth=_superuser_ctx(superuser, tenant_a),
                )
            )
            types_after = _column_types()
            audit = AuditEntry.objects.filter(
                entity_type="EmbeddingColumns", change_reason="realign 384"
            )
            assert audit.count() == 1
            stored = audit.first()

        assert response.status_code == 200, response.data
        assert response.data["dry_run"] is False
        assert response.data["resized_columns"] == ["Requirement.embedding"]
        assert response.data["rows_discarded"] == 1
        assert types_after["Requirement.embedding"] == (
            f"vector({EMBEDDING_VECTOR_DIMENSIONS})"
        )
        assert stored.details["action"] == "align"
        assert stored.details["rows_discarded"] == 1


@pytest.mark.django_db
class TestReembedEndpoint:
    def test_dry_run_counts_without_writing(self, admin_ctx, tenant_a, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant(tenant_a):
            workspace = make_workspace(tenant_a)
            req = make_requirement(workspace, title="needs an embedding")

            response = EmbeddingReembedView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/reembed/",
                    body={"dry_run": True},
                    auth=admin_ctx,
                )
            )
            req.refresh_from_db()

        assert response.status_code == 200
        assert response.data["rows_pending"] >= 1
        assert response.data["rows_selected"] >= 1
        assert req.embedding is None

    def test_apply_without_confirmation_is_rejected(self, admin_ctx, tenant_a, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant(tenant_a):
            workspace = make_workspace(tenant_a)
            req = make_requirement(workspace, title="untouched")
            response = EmbeddingReembedView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/reembed/",
                    body={"dry_run": False},
                    auth=admin_ctx,
                )
            )
            req.refresh_from_db()

        assert response.status_code == 400
        assert response.data["error"]["code"] == "VALIDATION_ERROR"
        assert REEMBED_CONFIRMATION_TEXT in response.data["error"]["message"]
        assert req.embedding is None

    def test_apply_writes_vectors_and_is_idempotent(self, admin_ctx, tenant_a, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant(tenant_a):
            workspace = make_workspace(tenant_a)
            req = make_requirement(workspace, title="embedded by the action")

            first = EmbeddingReembedView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/reembed/",
                    body={
                        "dry_run": False,
                        "confirm": REEMBED_CONFIRMATION_TEXT,
                    },
                    auth=admin_ctx,
                )
            )
            req.refresh_from_db()
            embedded = len(req.embedding) if req.embedding is not None else None

            second = EmbeddingReembedView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/reembed/",
                    body={
                        "dry_run": False,
                        "confirm": REEMBED_CONFIRMATION_TEXT,
                    },
                    auth=admin_ctx,
                )
            )
            audit_count = AuditEntry.objects.filter(
                entity_type="EmbeddingBackfill"
            ).count()

        assert first.status_code == 200, first.data
        assert first.data["embedded"] >= 1
        assert embedded == EMBEDDING_VECTOR_DIMENSIONS
        # Second run: nothing left to fill without --force.
        assert second.status_code == 200
        assert second.data["embedded"] == 0
        assert audit_count == 2

    def test_force_regenerates_existing_vectors(self, admin_ctx, tenant_a, monkeypatch):
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        sentinel = [0.5] * EMBEDDING_VECTOR_DIMENSIONS
        with active_tenant(tenant_a):
            workspace = make_workspace(tenant_a)
            req = make_requirement(workspace, title="already embedded")
            req.embedding = sentinel
            req.save(update_fields=["embedding"])

            response = EmbeddingReembedView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/reembed/",
                    body={
                        "dry_run": False,
                        "force": True,
                        "confirm": REEMBED_CONFIRMATION_TEXT,
                    },
                    auth=admin_ctx,
                )
            )
            req.refresh_from_db()

        assert response.status_code == 200, response.data
        assert response.data["embedded"] >= 1
        assert [round(v, 4) for v in req.embedding] != [round(v, 4) for v in sentinel]

    def test_refuses_while_the_storage_width_is_wrong(self, admin_ctx, tenant_a, monkeypatch):
        """Re-embedding into a column the provider cannot fill is pointless —
        align first, and say so instead of reporting ``embedded=0``."""
        monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
        with active_tenant(tenant_a):
            workspace = make_workspace(tenant_a)
            make_requirement(workspace, title="cannot be embedded yet")
            _drift_requirement_column(embedded_rows=0)

            response = EmbeddingReembedView().post(
                _request(
                    "POST",
                    "/api/v1/admin/embeddings/reembed/",
                    body={
                        "dry_run": False,
                        "confirm": REEMBED_CONFIRMATION_TEXT,
                    },
                    auth=admin_ctx,
                )
            )

        assert response.status_code == 409
        assert response.data["error"]["code"] == "CONFLICT"
        assert "dimension mismatch" in response.data["error"]["message"].lower()
