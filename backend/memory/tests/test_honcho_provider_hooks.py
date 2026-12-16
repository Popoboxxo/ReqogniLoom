"""Direct unit tests for ``HonchoMemoryBackend``'s provider hooks.

Pins the contract of ``webhook_route``, ``verify_webhook`` and
``reconcile_external`` independently of the outer REST receiver and the
management command. No network and no ``honcho-ai`` import: the SDK boundary is
replaced through the backend's ``_client`` test seam.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest import mock

import pytest
from persistence.models import Tenant
from persistence.tenancy import TenantContext
from persistence.tests.factories import active_tenant, make_user, make_workspace

from memory import webhooks
from memory.backends import WebhookRejected
from memory.honcho_backend import _MAX_PAGE_SIZE, HonchoMemoryBackend
from memory.models import MemoryEntry

pytestmark = pytest.mark.django_db

SECRET = "test-webhook-secret-not-a-real-key"
REMOTE_ADDR = "203.0.113.7"
RAW_BODY = (
    b'{"type":"queue.empty","data":{"session_id":"s_demo",'
    b'"memory":"secret-shaped payload text"}}'
)


def _conclusion(entry_id: str, content: str | None) -> SimpleNamespace:
    """Minimal stand-in for the Honcho ``Conclusion`` fields reconcile reads."""
    return SimpleNamespace(id=entry_id, content=content, level="explicit")


def _client_with_conclusions(
    conclusions_by_peer: dict[str, list[SimpleNamespace]],
    errors_by_peer: dict[str, BaseException] | None = None,
) -> mock.MagicMock:
    """SDK client double: per-peer conclusions list result or exception."""
    client = mock.MagicMock()
    peers: dict[str, mock.MagicMock] = {}
    errors = errors_by_peer or {}

    def _peer(peer_id: str):
        if peer_id not in peers:
            peer = mock.MagicMock()
            if peer_id in errors:
                peer.conclusions.list.side_effect = errors[peer_id]
            else:
                peer.conclusions.list.return_value = SimpleNamespace(
                    items=list(conclusions_by_peer.get(peer_id, []))
                )
            peers[peer_id] = peer
        return peers[peer_id]

    client.peer.side_effect = _peer
    client.peers_by_id = peers
    return client


def _backend_with_client(client: mock.MagicMock) -> HonchoMemoryBackend:
    backend = HonchoMemoryBackend()
    backend._client = client
    return backend


def _request(
    raw_body: bytes = RAW_BODY,
    *,
    signature: str | None = None,
    remote_addr: str = REMOTE_ADDR,
) -> SimpleNamespace:
    headers = {}
    if signature is not None:
        headers[webhooks.SIGNATURE_HEADER] = signature
    return SimpleNamespace(
        body=raw_body,
        headers=headers,
        META={"REMOTE_ADDR": remote_addr},
    )


class TestWebhookRoute:
    def test_honcho_declares_route_and_webhook_capability(self) -> None:
        backend = HonchoMemoryBackend()

        assert HonchoMemoryBackend.capabilities.webhooks is True
        assert backend.webhook_route() == "honcho"


class TestVerifyWebhook:
    @pytest.mark.parametrize("env_value", [None, "", "   "])
    def test_missing_or_blank_secret_is_503_without_configuration_detail(
        self, monkeypatch, env_value: str | None
    ) -> None:
        if env_value is None:
            monkeypatch.delenv(webhooks.SECRET_ENV_VAR, raising=False)
        else:
            monkeypatch.setenv(webhooks.SECRET_ENV_VAR, env_value)

        backend = HonchoMemoryBackend()
        request = _request(signature="deadbeef" * 8)

        with pytest.raises(WebhookRejected) as exc_info:
            backend.verify_webhook(request)

        rejected = exc_info.value
        assert rejected.status == 503
        assert rejected.code == "SERVICE_UNAVAILABLE"
        assert rejected.message == webhooks.DISABLED_MESSAGE == "webhooks disabled"
        assert str(rejected) == "webhooks disabled"
        rendered = f"{rejected!r} {rejected} {rejected.message}"
        assert webhooks.SECRET_ENV_VAR not in rendered
        assert "secret-shaped payload text" not in rendered

    @pytest.mark.parametrize(
        "provided",
        [
            None,
            "deadbeef" * 8,
            webhooks.expected_signature("another-secret", RAW_BODY),
            "\u00e4" * 64,
        ],
    )
    def test_invalid_signature_is_401_and_never_logs_body_or_secret(
        self, monkeypatch, caplog, provided: str | None
    ) -> None:
        monkeypatch.setenv(webhooks.SECRET_ENV_VAR, SECRET)
        backend = HonchoMemoryBackend()
        request = _request(signature=provided)

        with caplog.at_level(logging.WARNING, logger="memory.webhooks"), pytest.raises(
            WebhookRejected
        ) as exc_info:
            backend.verify_webhook(request)

        rejected = exc_info.value
        assert rejected.status == 401
        assert rejected.code == "AUTHENTICATION_REQUIRED"
        assert rejected.message == "invalid webhook signature"
        assert str(rejected) == "invalid webhook signature"

        assert "honcho webhook rejected" in caplog.text
        assert "invalid signature" in caplog.text
        assert REMOTE_ADDR in caplog.text
        assert "secret-shaped payload text" not in caplog.text
        assert SECRET not in caplog.text
        if provided is not None:
            assert provided not in caplog.text

    def test_valid_signature_returns_exact_provider_event_shape(
        self, monkeypatch, caplog
    ) -> None:
        monkeypatch.setenv(webhooks.SECRET_ENV_VAR, SECRET)
        signature = webhooks.expected_signature(SECRET, RAW_BODY)
        backend = HonchoMemoryBackend()

        with caplog.at_level(logging.WARNING, logger="memory.webhooks"):
            events = backend.verify_webhook(_request(signature=signature))

        assert events == [{"provider": "honcho"}]
        assert isinstance(events, list)
        assert len(events) == 1
        assert "honcho webhook rejected" not in caplog.text


class TestReconcileExternal:
    def test_reports_orphans_with_backend_ref_preview_and_warning_shape(
        self,
    ) -> None:
        with active_tenant() as tenant:
            user = make_user(tenant)
            workspace = make_workspace(tenant)
            MemoryEntry.objects.create(
                tenant=tenant,
                scope="user",
                user=user,
                content="local user fact",
                backend_ref="local-user-ref",
            )
            MemoryEntry.objects.create(
                tenant=tenant,
                scope="workspace",
                workspace=workspace,
                content="local workspace fact",
                backend_ref="local-ws-ref",
            )

            user_peer = f"{tenant.id}_{user.id}"
            workspace_peer = f"{tenant.id}_{workspace.id}"
            client = _client_with_conclusions(
                {
                    user_peer: [
                        _conclusion("local-user-ref", "already mirrored"),
                        _conclusion("orphan-user-ref", "x" * 300),
                    ],
                    workspace_peer: [
                        _conclusion("local-ws-ref", "mirrored workspace"),
                        _conclusion("orphan-ws-ref", None),
                    ],
                }
            )
            backend = _backend_with_client(client)

            orphans, scan_findings = backend.reconcile_external([tenant.id], None)

        assert scan_findings == []
        assert len(orphans) == 2
        by_ref = {row["backend_ref"]: row for row in orphans}
        assert set(by_ref) == {"orphan-user-ref", "orphan-ws-ref"}
        assert by_ref["orphan-user-ref"] == {
            "scope": "user",
            "scope_id": str(user.id),
            "backend_ref": "orphan-user-ref",
            "content_preview": "x" * 120,
            "severity": "warning",
            "note": (
                "honcho conclusion has no matching local "
                "mem_memory_entry row"
            ),
        }
        assert by_ref["orphan-ws-ref"] == {
            "scope": "workspace",
            "scope_id": str(workspace.id),
            "backend_ref": "orphan-ws-ref",
            "content_preview": "",
            "severity": "warning",
            "note": (
                "honcho conclusion has no matching local "
                "mem_memory_entry row"
            ),
        }
        client.peer.assert_any_call(user_peer)
        client.peer.assert_any_call(workspace_peer)
        for peer_id in (user_peer, workspace_peer):
            client.peers_by_id[peer_id].conclusions.list.assert_called_once_with(
                size=_MAX_PAGE_SIZE
            )

    def test_workspace_filter_restricts_local_rows_and_scanned_peers(self) -> None:
        with active_tenant() as tenant:
            workspace_a = make_workspace(tenant)
            workspace_b = make_workspace(tenant)
            MemoryEntry.objects.create(
                tenant=tenant,
                scope="workspace",
                workspace=workspace_a,
                content="row a",
                backend_ref="ref-ws-a",
            )
            MemoryEntry.objects.create(
                tenant=tenant,
                scope="workspace",
                workspace=workspace_b,
                content="row b",
                backend_ref="ref-ws-b",
            )

            peer_a = f"{tenant.id}_{workspace_a.id}"
            peer_b = f"{tenant.id}_{workspace_b.id}"
            client = _client_with_conclusions(
                {
                    peer_a: [
                        _conclusion("ref-ws-a", "matched local row"),
                        _conclusion("orphan-ws-a", "orphan in selected workspace"),
                        _conclusion(
                            "ref-ws-b",
                            "row of the other workspace is filtered out",
                        ),
                    ],
                    peer_b: [_conclusion("orphan-ws-b", "must not be scanned")],
                }
            )
            backend = _backend_with_client(client)

            orphans, scan_findings = backend.reconcile_external(
                [tenant.id], workspace_a.id
            )

        assert scan_findings == []
        assert {row["backend_ref"] for row in orphans} == {
            "orphan-ws-a",
            "ref-ws-b",
        }
        assert all(row["scope"] == "workspace" for row in orphans)
        assert all(row["scope_id"] == str(workspace_a.id) for row in orphans)
        assert all(row["severity"] == "warning" for row in orphans)
        client.peer.assert_called_once_with(peer_a)
        assert peer_b not in client.peers_by_id

    def test_local_rows_are_tenant_scoped_and_tenant_context_is_restored(
        self,
    ) -> None:
        with active_tenant() as tenant_a:
            user_a = make_user(tenant_a)
            MemoryEntry.objects.create(
                tenant=tenant_a,
                scope="user",
                user=user_a,
                content="fact a",
                backend_ref="local-ref-a",
            )

        tenant_b = Tenant.objects.create(
            name="Factory Tenant B",
            slug="factory-tenant-b",
            is_active=True,
        )
        user_b = make_user(tenant_b)
        MemoryEntry.unscoped.create(
            tenant_id=tenant_b.id,
            scope="user",
            user_id=user_b.id,
            content="fact b",
            backend_ref="local-ref-b",
        )

        peer_a = f"{tenant_a.id}_{user_a.id}"
        peer_b = f"{tenant_b.id}_{user_b.id}"
        client = _client_with_conclusions(
            {
                peer_a: [
                    _conclusion("local-ref-a", "mirrored a"),
                    _conclusion("orphan-a", "orphan of tenant a"),
                ],
                peer_b: [_conclusion("orphan-b", "must not be scanned")],
            }
        )
        backend = _backend_with_client(client)

        assert not TenantContext.is_set()
        orphans, scan_findings = backend.reconcile_external([tenant_a.id], None)
        assert not TenantContext.is_set()

        assert scan_findings == []
        assert [row["backend_ref"] for row in orphans] == ["orphan-a"]
        client.peer.assert_called_once_with(peer_a)
        assert peer_b not in client.peers_by_id

    def test_legacy_page_size_monkeypatch_still_bounds_the_scan(
        self, monkeypatch
    ) -> None:
        from memory import honcho_backend

        with active_tenant() as tenant:
            user = make_user(tenant)
            MemoryEntry.objects.create(
                tenant=tenant,
                scope="user",
                user=user,
                content="user row",
                backend_ref="ref-user",
            )
            peer = f"{tenant.id}_{user.id}"
            client = _client_with_conclusions(
                {peer: [_conclusion("orphan", "still listed")]}
            )
            backend = _backend_with_client(client)
            monkeypatch.setattr(honcho_backend, "_MAX_PAGE_SIZE", 7)

            orphans, scan_findings = backend.reconcile_external([tenant.id], None)

        assert scan_findings == []
        assert [row["backend_ref"] for row in orphans] == ["orphan"]
        client.peers_by_id[peer].conclusions.list.assert_called_once_with(size=7)

    def test_per_scope_list_error_becomes_warning_and_scan_continues(self) -> None:
        with active_tenant() as tenant:
            user = make_user(tenant)
            workspace = make_workspace(tenant)
            MemoryEntry.objects.create(
                tenant=tenant,
                scope="user",
                user=user,
                content="user row",
                backend_ref="ref-user",
            )
            MemoryEntry.objects.create(
                tenant=tenant,
                scope="workspace",
                workspace=workspace,
                content="workspace row",
                backend_ref="ref-ws",
            )

            user_peer = f"{tenant.id}_{user.id}"
            workspace_peer = f"{tenant.id}_{workspace.id}"
            client = _client_with_conclusions(
                {
                    workspace_peer: [
                        _conclusion("ref-ws", "matched"),
                        _conclusion("orphan-after-error", "still scanned"),
                    ],
                },
                errors_by_peer={user_peer: RuntimeError("list failed")},
            )
            backend = _backend_with_client(client)

            orphans, scan_findings = backend.reconcile_external([tenant.id], None)

        assert scan_findings == []
        error_rows = [row for row in orphans if "error" in row]
        assert error_rows == [
            {
                "scope": "user",
                "scope_id": str(user.id),
                "error": "list failed",
                "severity": "warning",
            }
        ]
        orphan_rows = [row for row in orphans if "backend_ref" in row]
        assert len(orphan_rows) == 1
        assert orphan_rows[0]["backend_ref"] == "orphan-after-error"
        assert orphan_rows[0]["severity"] == "warning"
        client.peers_by_id[user_peer].conclusions.list.assert_called_once_with(
            size=_MAX_PAGE_SIZE
        )
        client.peers_by_id[workspace_peer].conclusions.list.assert_called_once_with(
            size=_MAX_PAGE_SIZE
        )
