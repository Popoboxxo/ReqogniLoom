"""Tests for ``MemoryEntryService`` (RFC #1002 PR B §2)."""
import uuid

import pytest

from application.base import NotFoundError, ValidationError
from application.memory_entry_service import MemoryEntryService, resolve_search_min_score
from audit.models import AuditEntry
from memory.backends import (
    DEFAULT_SEARCH_MIN_SCORE,
    SEARCH_MIN_SCORE_KEY,
    MemoryAnswer,
    MemoryHealth,
)
from memory.models import MemoryEntry
from memory.policy import MemoryPermissionDenied
from persistence.models import Artifact
from persistence.tests.factories import (
    active_tenant,
    ctx_for_user,
    make_user,
    make_workspace,
)


def _service():
    return MemoryEntryService()


def _artifact(tenant, workspace):
    return Artifact.objects.create(
        tenant=tenant, workspace=workspace, artifact_type="Requirement"
    )


@pytest.fixture(autouse=True)
def _mock_embeddings(monkeypatch):
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")


@pytest.fixture(autouse=True)
def _clear_health_cache():
    """Keep the cached backend health from leaking between tests.

    ``memory_health`` caches its probe process-wide; a test that patches
    ``_probe`` to an unhealthy backend would otherwise leave that cached result
    for every later test (see ``TestDegradedEnvelope``).
    """
    from memory.health import invalidate_health_cache

    invalidate_health_cache()
    yield
    invalidate_health_cache()


@pytest.mark.django_db
class TestWrite:
    def test_writes_user_scoped_entry_with_provenance(self):
        with active_tenant() as tenant:
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user)

            view = _service().write(
                ctx, content="prefers dark mode", scope="user", change_reason="test"
            )

            assert view["scope"] == "user"
            assert view["user_id"] == str(user.id)
            assert view["workspace_id"] is None
            assert view["contributor_user_id"] == str(user.id)
            assert view["backend"] == "pgvector"
            assert view["degraded"] is False

            row = MemoryEntry.objects.get(id=view["entry_id"])
            assert row.content == "prefers dark mode"

            audit = AuditEntry.objects.filter(entity_type="MemoryEntry").first()
            assert audit is not None
            assert audit.op == "create"

    def test_user_scope_rejects_workspace_id(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant))

            with pytest.raises(ValidationError):
                _service().write(
                    ctx, content="x", scope="user", workspace_id=ws.id
                )

    def test_viewer_cannot_write_workspace_memory(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("viewer",))

            with pytest.raises(MemoryPermissionDenied):
                _service().write(ctx, content="x", scope="workspace", workspace_id=ws.id)

    def test_editor_can_write_workspace_memory(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            view = _service().write(ctx, content="team fact", scope="workspace", workspace_id=ws.id)

            assert view["workspace_id"] == str(ws.id)
            assert view["scope"] == "workspace"

    def test_editor_can_write_artifact_memory(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            artifact = _artifact(tenant, ws)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            view = _service().write(
                ctx, content="artifact fact", scope="artifact", artifact_id=artifact.id
            )

            assert view["artifact_id"] == str(artifact.id)
            assert view["workspace_id"] is None

    def test_foreign_workspace_editor_is_denied(self):
        with active_tenant() as tenant:
            home = make_workspace(tenant)
            foreign = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=home, roles=("editor",))

            with pytest.raises(MemoryPermissionDenied):
                _service().write(ctx, content="x", scope="workspace", workspace_id=foreign.id)

    def test_empty_content_is_rejected(self):
        with active_tenant() as tenant:
            ctx = ctx_for_user(tenant, make_user(tenant))
            with pytest.raises(ValidationError):
                _service().write(ctx, content="   ", scope="user")


@pytest.mark.django_db
class TestList:
    def test_lists_own_user_entries(self):
        with active_tenant() as tenant:
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user)
            service = _service()
            service.write(ctx, content="fact a", scope="user")
            service.write(ctx, content="fact b", scope="user")

            page = service.list(ctx, scope="user")

            assert page["total"] == 2
            assert {item["content"] for item in page["items"]} == {"fact a", "fact b"}
            assert page["backend"] == "pgvector"
            assert page["degraded"] is False

    def test_workspace_listing_denied_to_foreign_member(self):
        with active_tenant() as tenant:
            home = make_workspace(tenant)
            foreign = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=home, roles=("viewer",))

            with pytest.raises(MemoryPermissionDenied):
                _service().list(ctx, workspace_id=foreign.id, scope="workspace")

    def test_contributor_filter_requires_admin_or_self(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            author = make_user(tenant)
            author_ctx = ctx_for_user(tenant, author, workspace=ws, roles=("editor",))
            viewer = make_user(tenant)
            viewer_ctx = ctx_for_user(tenant, viewer, workspace=ws, roles=("viewer",))
            service = _service()
            service.write(
                author_ctx,
                content="authored",
                scope="workspace",
                workspace_id=ws.id,
            )

            # Another member may not filter by the author's contributor id …
            with pytest.raises(MemoryPermissionDenied):
                service.list(
                    viewer_ctx,
                    workspace_id=ws.id,
                    scope="workspace",
                    contributor_user_id=author.id,
                )
            # … but the author may inspect their own contributions.
            page = service.list(
                author_ctx,
                workspace_id=ws.id,
                scope="workspace",
                contributor_user_id=author.id,
            )
            assert page["total"] == 1


@pytest.mark.django_db
class TestDefaultReadScope:
    """#1248: the read default is ``workspace`` whenever a ``workspace_id`` is
    in scope, so an interview-extracted workspace fact is readable there."""

    def test_list_defaults_to_workspace_when_workspace_id_given(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=ws, roles=("editor",))
            service = _service()
            service.write(ctx, content="ws fact", scope="workspace", workspace_id=ws.id)
            service.write(ctx, content="user fact", scope="user")

            page = service.list(ctx, workspace_id=ws.id)

            assert page["total"] == 1
            assert page["items"][0]["content"] == "ws fact"

    def test_list_defaults_to_user_without_a_workspace_id(self):
        with active_tenant() as tenant:
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user)
            service = _service()
            service.write(ctx, content="user fact", scope="user")

            page = service.list(ctx)

            assert page["total"] == 1
            assert page["items"][0]["content"] == "user fact"

    def test_search_defaults_to_workspace_when_workspace_id_given(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=ws, roles=("editor",))
            service = _service()
            service.write(ctx, content="ws semantic fact", scope="workspace", workspace_id=ws.id)
            service.write(ctx, content="user semantic fact", scope="user")

            result = service.search(ctx, query="semantic fact", workspace_id=ws.id, min_score=0)

            assert result["scopes"] == ["workspace"]
            assert [item["content"] for item in result["items"]] == ["ws semantic fact"]


@pytest.mark.django_db
class TestSearch:
    def test_searches_a_workspace(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))
            service = _service()
            service.write(ctx, content="the deployment prefers dark mode", scope="workspace", workspace_id=ws.id)

            result = service.search(
                ctx, query="dark mode", scopes=["workspace"], workspace_id=ws.id, min_score=0
            )

            assert result["scopes"] == ["workspace"]
            assert result["backend"] == "pgvector"
            assert result["degraded"] is False
            assert len(result["items"]) == 1

    def test_relevance_floor_drops_unrelated_hits_and_orders_by_score(self, monkeypatch):
        """#2261: hits carry a score, and the floor turns "top-k whatever" into
        an honest answer."""
        from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS

        dims = EMBEDDING_VECTOR_DIMENSIONS
        query_vector = [1.0, 0.0] + [0.0] * (dims - 2)
        monkeypatch.setattr(
            "memory.backends.generate_embedding", lambda text: query_vector
        )
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=ws, roles=("editor",)
            )
            MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope="workspace",
                workspace_id=ws.id,
                content="relevant fact",
                embedding=[1.0, 0.0] + [0.0] * (dims - 2),
            )
            MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope="workspace",
                workspace_id=ws.id,
                content="unrelated fact",
                embedding=[0.0, 1.0] + [0.0] * (dims - 2),
            )

            result = _service().search(
                ctx,
                query="relevant",
                scopes=["workspace"],
                workspace_id=ws.id,
                min_score=0.5,
            )

        assert [item["content"] for item in result["items"]] == ["relevant fact"]
        assert result["items"][0]["score"] == pytest.approx(1.0)
        assert result["min_score"] == 0.5

    def test_a_query_with_no_relevant_hits_returns_an_empty_list(self, monkeypatch):
        """#2261 acceptance: a term that is not in memory must not be padded
        with the nearest ten arbitrary rows."""
        from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS

        dims = EMBEDDING_VECTOR_DIMENSIONS
        monkeypatch.setattr(
            "memory.backends.generate_embedding",
            lambda text: [0.0, 0.0, 1.0] + [0.0] * (dims - 3),
        )
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=ws, roles=("editor",)
            )
            MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope="workspace",
                workspace_id=ws.id,
                content="some existing fact",
                embedding=[1.0, 0.0] + [0.0] * (dims - 2),
            )

            result = _service().search(
                ctx,
                query="KANARIENVOGEL-4711",
                scopes=["workspace"],
                workspace_id=ws.id,
                min_score=0.25,
            )

        assert result["items"] == []
        assert result["ok"] is True
        assert result["degraded"] is False

    def test_explicit_zero_min_score_keeps_the_historical_top_k_behaviour(
        self, monkeypatch
    ):
        from persistence.embedding_dimensions import EMBEDDING_VECTOR_DIMENSIONS

        dims = EMBEDDING_VECTOR_DIMENSIONS
        monkeypatch.setattr(
            "memory.backends.generate_embedding",
            lambda text: [0.0, 1.0] + [0.0] * (dims - 2),
        )
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=ws, roles=("editor",)
            )
            MemoryEntry.objects.create(
                tenant_id=tenant.id,
                scope="workspace",
                workspace_id=ws.id,
                content="orthogonal fact",
                embedding=[1.0, 0.0] + [0.0] * (dims - 2),
            )

            result = _service().search(
                ctx,
                query="anything",
                scopes=["workspace"],
                workspace_id=ws.id,
                min_score=0,
            )

        assert [item["content"] for item in result["items"]] == ["orthogonal fact"]
        assert result["items"][0]["score"] == pytest.approx(0.0, abs=1e-6)

    def test_searches_multiple_scopes(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            artifact = _artifact(tenant, ws)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=ws, roles=("editor",))
            service = _service()
            service.write(ctx, content="workspace note", scope="workspace", workspace_id=ws.id)
            service.write(ctx, content="artifact note", scope="artifact", artifact_id=artifact.id)

            result = service.search(
                ctx,
                query="note",
                scopes=["workspace", "artifact"],
                workspace_id=ws.id,
                artifact_id=artifact.id,
                min_score=0,
            )

            assert result["scopes"] == ["workspace", "artifact"]
            assert len(result["items"]) == 2

    def test_denies_a_scope_the_caller_cannot_read(self):
        with active_tenant() as tenant:
            home = make_workspace(tenant)
            foreign = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=home, roles=("viewer",))

            with pytest.raises(MemoryPermissionDenied):
                _service().search(
                    ctx, query="x", scopes=["workspace"], workspace_id=foreign.id
                )

    def test_derived_source_authorises_before_the_capability_gate(self, monkeypatch):
        """T-A4-3: an unauthorised scope is a 403, never ``unsupported``.

        The capability gate must not become an oracle: on a backend without a
        derived surface (pgvector here), ``source="derived"`` for a foreign
        workspace must still raise :class:`MemoryPermissionDenied` -- exactly
        like ``source="facts"`` -- so the answer cannot be used to probe which
        recall surfaces the deployment has.
        """
        monkeypatch.setenv("MEMORY_BACKEND", "pgvector")
        with active_tenant() as tenant:
            foreign = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), roles=())

            with pytest.raises(MemoryPermissionDenied):
                _service().search(
                    ctx,
                    query="x",
                    scopes=["workspace"],
                    workspace_id=foreign.id,
                    source="derived",
                )

    def test_rejects_a_non_string_source(self):
        """Finding #4: ``{"source": 123}`` is a validation error, not a 500.

        A non-string must be caught before ``.strip()`` so the MCP/REST layers
        answer 400/``VALIDATION_ERROR`` instead of raising ``AttributeError``
        (which no adapter maps).
        """
        with active_tenant() as tenant:
            ctx = ctx_for_user(tenant, make_user(tenant), roles=("editor",))

            with pytest.raises(ValidationError):
                _service().search(ctx, query="x", scopes=["user"], source=123)

    def test_all_scopes_error_is_reported_degraded_not_empty(self, monkeypatch):
        """F9: an all-scope backend outage must not look like an empty result.

        Every scope's ``query`` raises, so ``items`` stays empty and the
        per-item stamping never runs -- without the top-level override the
        envelope's cached health probe would report a healthy backend and the
        outage would be indistinguishable from "nothing remembered". The fake
        reports a *healthy* ``health()`` on purpose: ``degraded`` can therefore
        only become ``True`` through the per-call override, never through
        ambient backend health. ``ok=False`` keeps the envelope invariant
        ``degraded == (not ok) or health.degraded`` intact for a call that
        could not reach the backend.
        """
        from types import SimpleNamespace

        def _boom(*args, **kwargs):
            raise RuntimeError("vector store unreachable")

        fake = SimpleNamespace(
            query=_boom,
            query_source_supported=lambda source: source == "facts",
            health=lambda: MemoryHealth(ok=True, backend="fake", detail="", degraded=False),
        )
        monkeypatch.setattr(
            "application.memory_entry_service.get_memory_backend", lambda: fake
        )
        # The cached health probe must read the *same* healthy fake; otherwise
        # the assertion would ride on ambient backend health, not on the fix.
        monkeypatch.setattr("memory.health.get_memory_backend", lambda: fake)
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            result = _service().search(
                ctx, query="dark mode", scopes=["workspace"], workspace_id=ws.id
            )

            assert result["items"] == []
            assert result["ok"] is False
            assert result["degraded"] is True
            assert result["detail"] == "search_backend_error:RuntimeError"
            assert "vector store unreachable" not in result["detail"]

    def test_partial_scope_failure_is_reported_degraded(self, monkeypatch):
        """F9: a single failing scope must surface at the top level even when
        another scope succeeds (returning no hits) -- the failure is not lost.

        As above, the fake's ``health()`` is healthy so the ``degraded``/
        ``ok`` assertions discriminate the per-call override from the cached
        health envelope.
        """
        from types import SimpleNamespace

        def _query(tenant_id, scope, scope_id, query, *, top_k, source="facts"):
            if scope == "artifact":
                raise RuntimeError("artifact scope unreachable")
            return []

        fake = SimpleNamespace(
            query=_query,
            query_source_supported=lambda source: source == "facts",
            health=lambda: MemoryHealth(ok=True, backend="fake", detail="", degraded=False),
        )
        monkeypatch.setattr(
            "application.memory_entry_service.get_memory_backend", lambda: fake
        )
        monkeypatch.setattr("memory.health.get_memory_backend", lambda: fake)
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            artifact = _artifact(tenant, ws)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            result = _service().search(
                ctx,
                query="note",
                scopes=["workspace", "artifact"],
                workspace_id=ws.id,
                artifact_id=artifact.id,
            )

            assert result["ok"] is False
            assert result["degraded"] is True
            assert result["detail"] == "search_backend_error:RuntimeError"
            assert "artifact scope unreachable" not in result["detail"]


@pytest.mark.django_db
class TestGetForgetDeleteScope:
    def test_get_returns_full_provenance(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))
            service = _service()
            view = service.write(ctx, content="fact", scope="workspace", workspace_id=ws.id)

            fetched = service.get(ctx, entry_id=view["entry_id"])

            assert fetched["entry_id"] == view["entry_id"]
            assert fetched["content"] == "fact"
            assert fetched["contributor_user_id"] == view["contributor_user_id"]

    def test_get_unknown_entry_raises_not_found(self):
        with active_tenant() as tenant:
            ctx = ctx_for_user(tenant, make_user(tenant))
            with pytest.raises(NotFoundError):
                _service().get(ctx, entry_id=str(uuid.uuid4()))

    def test_forget_by_owner_succeeds_and_audits(self):
        with active_tenant() as tenant:
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user)
            service = _service()
            view = service.write(ctx, content="fact", scope="user")

            service.forget(ctx, entry_id=view["entry_id"], change_reason="gdpr")

            assert MemoryEntry.objects.filter(id=view["entry_id"]).count() == 0
            audit = AuditEntry.objects.filter(entity_type="MemoryEntry", op="delete").first()
            assert audit is not None
            assert "gdpr" in (audit.change_reason or "")

    def test_forget_by_non_owner_denied(self):
        with active_tenant() as tenant:
            owner = make_user(tenant)
            other = make_user(tenant)
            owner_ctx = ctx_for_user(tenant, owner)
            other_ctx = ctx_for_user(tenant, other)
            service = _service()
            view = service.write(owner_ctx, content="fact", scope="user")

            with pytest.raises(MemoryPermissionDenied):
                service.forget(other_ctx, entry_id=view["entry_id"])

    def test_forget_accepts_an_external_backend_ref(self):
        """``memory.forget`` with a honcho-style nanoid resolves via backend_ref."""
        with active_tenant() as tenant:
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user)
            entry = MemoryEntry.objects.create(
                tenant=tenant,
                scope=MemoryEntry.SCOPE_USER,
                user=user,
                content="mirrored honcho fact",
                backend_ref="abc123nanoid0000000000",
            )

            _service().forget(ctx, entry_id="abc123nanoid0000000000")

            assert MemoryEntry.objects.filter(id=entry.id).count() == 0

    def test_delete_scope_purges_and_returns_count(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("admin",))
            service = _service()
            service.write(ctx, content="a", scope="workspace", workspace_id=ws.id)
            service.write(ctx, content="b", scope="workspace", workspace_id=ws.id)

            removed = service.delete_scope(ctx, scope="workspace", workspace_id=ws.id)

            assert removed == 2
            assert MemoryEntry.objects.filter(scope=MemoryEntry.SCOPE_WORKSPACE, workspace_id=ws.id).count() == 0

    def test_delete_scope_denied_to_editor(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))
            with pytest.raises(MemoryPermissionDenied):
                _service().delete_scope(ctx, scope="workspace", workspace_id=ws.id)


@pytest.mark.django_db
class TestPromote:
    def test_promotes_user_entry_into_workspace(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=ws, roles=("editor",))
            service = _service()
            original = service.write(ctx, content="worth sharing", scope="user")

            promoted = service.promote(
                ctx, entry_id=original["entry_id"], workspace_id=ws.id
            )

            assert promoted["scope"] == "workspace"
            assert promoted["workspace_id"] == str(ws.id)
            assert promoted["content"] == "worth sharing"

            original_row = MemoryEntry.objects.get(id=original["entry_id"])
            assert str(original_row.superseded_by_id) == promoted["entry_id"]

            # RFC #1002 F6 item 5: a promotion must be visible in the target
            # scope's digest, otherwise the promoted fact is only reachable
            # through a paged listing -- which is the read the digest exists to
            # replace. The user-scoped original is superseded, so it must not be
            # what makes this assertion pass.
            digest = service.digest(ctx, workspace_id=ws.id)
            assert "worth sharing" in digest.text
            assert digest.backend == "pgvector"
            assert digest.degraded is False

    def test_workspace_digest_degrades_cleanly_on_an_unreachable_honcho(self, monkeypatch):
        """Same post-promote read as above, but with the honcho backend: text
        equality is not assertable (the engine is the source of truth there), so
        the contract under test is the degradation one -- ``digest()`` never
        raises, ``degraded`` is a real bool, and the promoted fact is still
        visible thanks to the local mirror (F9: degraded, not blank).
        """
        from unittest import mock

        from memory.honcho_backend import HonchoMemoryBackend

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user, workspace=ws, roles=("editor",))
            service = _service()
            original = service.write(ctx, content="worth sharing", scope="user")
            service.promote(ctx, entry_id=original["entry_id"], workspace_id=ws.id)

            honcho = HonchoMemoryBackend()
            client = mock.MagicMock()
            client.peer.return_value.context.side_effect = RuntimeError(
                "engine unreachable"
            )
            client.peer.return_value.conclusions.list.side_effect = RuntimeError(
                "engine unreachable"
            )
            honcho._client = client
            monkeypatch.setattr(
                "application.memory_entry_service.get_memory_backend", lambda: honcho
            )

            digest = service.digest(ctx, workspace_id=ws.id)

            assert digest.backend == "honcho"
            assert isinstance(digest.degraded, bool)
            assert digest.degraded is True
            assert "worth sharing" in digest.text

    def test_non_owner_cannot_promote(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            owner = make_user(tenant)
            other = make_user(tenant)
            owner_ctx = ctx_for_user(tenant, owner, workspace=ws, roles=("editor",))
            other_ctx = ctx_for_user(tenant, other, workspace=ws, roles=("editor",))
            service = _service()
            original = service.write(owner_ctx, content="private", scope="user")

            with pytest.raises(MemoryPermissionDenied):
                service.promote(other_ctx, entry_id=original["entry_id"], workspace_id=ws.id)

    def test_missing_target_workspace_is_validation_error(self):
        with active_tenant() as tenant:
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user)
            service = _service()
            original = service.write(ctx, content="private", scope="user")

            with pytest.raises(ValidationError):
                service.promote(ctx, entry_id=original["entry_id"])


@pytest.mark.django_db
class TestDigest:
    """RFC #1002 F6: ``digest()`` is a READ and must be gated like one.

    A digest renders the same facts ``list``/``search`` would return, so a
    caller with no role in the owning workspace must not be able to read it --
    and, because authorization runs before the backend call, a denied caller
    must not even trigger an external request.
    """

    def test_workspace_digest_contains_written_facts(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))
            service = _service()
            service.write(ctx, content="prefers dark mode", scope="workspace", workspace_id=ws.id)

            digest = service.digest(ctx, workspace_id=ws.id)

            assert "prefers dark mode" in digest.text
            assert digest.backend == "pgvector"
            assert digest.degraded is False
            # AP-B5.1 (#1155): pgvector never derives -- the digest must say so
            # explicitly instead of leaving the deriver's state unstated.
            assert digest.derivation_status == "unsupported"
            assert digest.derived_count is None

    def test_workspace_digest_requires_a_role_in_the_workspace(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant))

            with pytest.raises(MemoryPermissionDenied):
                _service().digest(ctx, workspace_id=ws.id)

    def test_artifact_digest_resolves_the_artifact_scope(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))
            artifact = _artifact(tenant, ws)
            service = _service()
            service.write(ctx, content="artifact fact", scope="artifact", artifact_id=artifact.id)

            digest = service.digest(ctx, workspace_id=None, artifact_id=artifact.id)

            assert "artifact fact" in digest.text
            assert digest.degraded is False

    def test_artifact_digest_denied_without_a_role_in_the_owning_workspace(self):
        with active_tenant() as tenant:
            owning_ws = make_workspace(tenant)
            artifact = _artifact(tenant, owning_ws)
            outsider_ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=make_workspace(tenant), roles=("editor",)
            )

            with pytest.raises(MemoryPermissionDenied):
                _service().digest(outsider_ctx, workspace_id=None, artifact_id=artifact.id)

    def test_missing_target_is_a_validation_error(self):
        with active_tenant() as tenant:
            ctx = ctx_for_user(tenant, make_user(tenant))

            with pytest.raises(ValidationError):
                _service().digest(ctx, workspace_id=None)


@pytest.mark.django_db
class TestAsk:
    """REQ-192: ``ask()`` is a READ and must be gated like one.

    Scope resolution and authorisation mirror ``digest`` -- an answer exposes the
    same facts -- and the scope check runs before the backend call. On the
    pgvector test backend the answer degrades (no dialectic engine), which is
    exactly the contract: the permission/scope plumbing still has to hold.
    """

    def test_workspace_ask_returns_a_degraded_answer_on_pgvector(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            answer = _service().ask(ctx, query="what do we know?", workspace_id=ws.id)

            assert isinstance(answer, MemoryAnswer)
            assert answer.backend == "pgvector"
            assert answer.degraded is True

    def test_ask_limit_comes_from_backend_capabilities(self, monkeypatch):
        """T-A0b-2: the bound is the backend's, not a service literal."""
        from memory.backends import (
            MEMORY_BACKEND_REGISTRY,
            MemoryBackend,
            MemoryCapabilities,
        )

        class _TinyAskBackend(MemoryBackend):
            capabilities = MemoryCapabilities(max_ask_query_chars=50)

        monkeypatch.setitem(MEMORY_BACKEND_REGISTRY, "tiny-ask", _TinyAskBackend)
        monkeypatch.setenv("MEMORY_BACKEND", "tiny-ask")

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            with pytest.raises(
                ValidationError,
                match="at most 50 characters for backend tiny-ask",
            ):
                _service().ask(ctx, query="x" * 51, workspace_id=ws.id)

    def test_workspace_ask_requires_a_role_in_the_workspace(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant))

            with pytest.raises(MemoryPermissionDenied):
                _service().ask(ctx, query="secret?", workspace_id=ws.id)

    def test_artifact_ask_resolves_the_artifact_scope(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))
            artifact = _artifact(tenant, ws)

            answer = _service().ask(
                ctx, query="artifact question?", workspace_id=None, artifact_id=artifact.id
            )

            assert isinstance(answer, MemoryAnswer)

    def test_artifact_ask_denied_without_a_role_in_the_owning_workspace(self):
        with active_tenant() as tenant:
            owning_ws = make_workspace(tenant)
            artifact = _artifact(tenant, owning_ws)
            outsider_ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=make_workspace(tenant), roles=("editor",)
            )

            with pytest.raises(MemoryPermissionDenied):
                _service().ask(
                    outsider_ctx, query="?", workspace_id=None, artifact_id=artifact.id
                )

    def test_empty_query_is_a_validation_error(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            with pytest.raises(ValidationError):
                _service().ask(ctx, query="   ", workspace_id=ws.id)

    def test_unknown_reasoning_level_is_a_validation_error(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            with pytest.raises(ValidationError):
                _service().ask(
                    ctx, query="q", workspace_id=ws.id, reasoning_level="turbo"
                )

    def test_missing_target_is_a_validation_error(self):
        with active_tenant() as tenant:
            ctx = ctx_for_user(tenant, make_user(tenant))

            with pytest.raises(ValidationError):
                _service().ask(ctx, query="q", workspace_id=None)

    def test_query_over_the_length_bound_is_a_validation_error(self):
        """F4: Honcho rejects ``len(query) > 10000`` with HTTP 422, which used to
        collapse into the same ``degraded=True`` as an outage. The service now
        rejects it up front with a clear ValidationError (and no backend call).
        """
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(tenant, make_user(tenant), workspace=ws, roles=("editor",))

            with pytest.raises(ValidationError):
                _service().ask(
                    ctx, query="x" * 10001, workspace_id=ws.id
                )

            # The exact bound is accepted (degraded on pgvector, but not a
            # validation error).
            answer = _service().ask(ctx, query="x" * 10000, workspace_id=ws.id)
            assert answer.backend == "pgvector"

    def test_ask_never_returns_another_tenants_answer(self):
        """F2/F6: a caller in tenant B must not get tenant A's memory.

        Tenant A writes workspace-scoped memory; tenant B's ctx then asks
        against tenant A's workspace_id. The role lookup for that workspace
        resolves to no role in B (``UserRole`` is tenant/RLS-scoped), so the
        scope check denies before any backend call -- the cross-tenant answer is
        never produced.
        """
        with active_tenant() as tenant_a:
            ws_a = make_workspace(tenant_a)
            ctx_a = ctx_for_user(
                tenant_a, make_user(tenant_a), workspace=ws_a, roles=("editor",)
            )
            _service().write(
                ctx_a, content="tenant A secret", scope="workspace", workspace_id=ws_a.id
            )

        with active_tenant() as tenant_b:
            ctx_b = ctx_for_user(tenant_b, make_user(tenant_b))

            with pytest.raises(MemoryPermissionDenied):
                _service().ask(ctx_b, query="what is the secret?", workspace_id=ws_a.id)


@pytest.mark.django_db
class TestDegradedEnvelope:
    def test_health_envelope_reports_digest_availability(self):
        """RFC #1002 F6: the envelope tells a client whether the active backend
        implements ``digest`` so it can hide/disable that surface instead of
        discovering the capability by calling it. The pre-existing keys must
        stay untouched -- REST, MCP and the admin health row all read this very
        dict.
        """
        with active_tenant() as tenant:
            # Side effect only: the health envelope is per-tenant, the
            # created user is not inspected below.
            ctx_for_user(tenant, make_user(tenant))

            envelope = _service().health()

            assert envelope["digest_available"] is True
            assert {"backend", "ok", "detail", "degraded"} <= set(envelope)

    def test_health_envelope_reports_ask_availability(self):
        """REQ-192: the envelope advertises whether the active backend can really
        answer a natural-language question. Every backend implements ``ask``
        (the ABC is abstract), but pgvector has no dialectic engine and degrades
        by design, so the capability probe reports ``False`` -- letting a client
        hide the surface instead of always seeing ``degraded=True``.
        """
        with active_tenant():
            envelope = _service().health()

            assert envelope["ask_available"] is False

    def test_health_envelope_reports_derivation_status(self):
        """AP-B5.1 (#1155): the envelope carries the scope-less derivation
        capability. pgvector has no deriver at all, so the honest answer is
        ``unsupported`` -- a client can tell "will never derive" apart from
        "could not determine" without probing a scope. The per-scope truth
        (``ok``/``none``/``failed``) travels on the digest, not here.
        """
        with active_tenant():
            envelope = _service().health()

            assert envelope["derivation_status"] == "unsupported"

    def test_derivation_probe_normalises_rogue_backend_values(self, monkeypatch):
        """The envelope vocabulary must not drift through a third-party
        backend: any ``derivation_status`` outside ``VALID_DERIVATION_STATUSES``
        normalises to ``unknown`` (and a valid value passes through)."""
        from types import SimpleNamespace

        from memory.health import _probe_derivation_status

        monkeypatch.setattr(
            "memory.health.get_memory_backend",
            lambda: SimpleNamespace(derivation_status="banana"),
        )
        assert _probe_derivation_status() == "unknown"

        monkeypatch.setattr(
            "memory.health.get_memory_backend",
            lambda: SimpleNamespace(derivation_status="unsupported"),
        )
        assert _probe_derivation_status() == "unsupported"

        monkeypatch.setattr(
            "memory.health.get_memory_backend",
            lambda: (_ for _ in ()).throw(RuntimeError("no backend")),
        )
        assert _probe_derivation_status() == "unknown"

    def test_unhealthy_backend_marks_reads_and_writes_degraded(self, monkeypatch):
        monkeypatch.setattr(
            "memory.health._probe",
            lambda: MemoryHealth(ok=False, backend="pgvector", detail="boom", degraded=True),
        )
        from memory.health import invalidate_health_cache

        invalidate_health_cache()

        with active_tenant() as tenant:
            user = make_user(tenant)
            ctx = ctx_for_user(tenant, user)
            service = _service()

            page = service.list(ctx, scope="user")
            # F9: an empty read while the backend is down is distinguishable
            # from "nothing remembered".
            assert page["items"] == []
            assert page["degraded"] is True

            view = service.write(ctx, content="still accepted locally", scope="user")
            assert view["degraded"] is True


@pytest.mark.django_db
class TestSearchMinScoreResolution:
    """#2261: the floor is a workspace/tenant setting with a sane default."""

    def test_default_floor_is_used_when_no_preference_is_set(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=ws, roles=("admin",)
            )

            assert (
                resolve_search_min_score(ctx, workspace_id=ws.id)
                == DEFAULT_SEARCH_MIN_SCORE
            )

    def test_workspace_preference_overrides_the_default(self):
        from application.preference_service import PreferenceService

        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=ws, roles=("admin",)
            )
            PreferenceService().set_level(
                ctx,
                scope="workspace",
                workspace_id=ws.id,
                values={SEARCH_MIN_SCORE_KEY: "0.4"},
            )

            assert resolve_search_min_score(
                ctx, workspace_id=ws.id
            ) == pytest.approx(0.4)
            # An explicit caller value still wins over the stored default.
            assert resolve_search_min_score(
                ctx, workspace_id=ws.id, min_score="0.1"
            ) == pytest.approx(0.1)

    def test_an_out_of_range_explicit_floor_is_rejected(self):
        with active_tenant() as tenant:
            ws = make_workspace(tenant)
            ctx = ctx_for_user(
                tenant, make_user(tenant), workspace=ws, roles=("admin",)
            )

            with pytest.raises(ValidationError):
                resolve_search_min_score(ctx, workspace_id=ws.id, min_score=1.5)
