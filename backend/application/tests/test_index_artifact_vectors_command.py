"""Tests for ``manage.py index_artifact_vectors`` (T-A2-5).

The command is the only way the generic indexer is reached before PR-A19 wires
the projector, so it has to be safe by default: ``--dry-run`` must not write a
single point (or spend a single embedding call), a second run must be a no-op,
and the embedding rate limit must actually space the calls.
"""
from __future__ import annotations

import json
from io import StringIO
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from application.management.commands import index_artifact_vectors as command_module
from memory.tests.qdrant_fakes import FakeQdrantClient, FakeQdrantModels
from persistence.models import Adr, Requirement, Tenant, Workspace
from persistence.qdrant_config import (
    build_collection_alias,
    build_collection_name,
    resolve_qdrant_config,
)
from persistence.tests.factories import active_tenant, make_requirement, make_workspace


def _config():
    return resolve_qdrant_config(
        base_url="http://qdrant.test:6333",
        collection_prefix="reqlo",
        distance="cosine",
        hnsw_m=16,
        hnsw_ef_construct=64,
        quantization="int8",
    )


@pytest.fixture
def fake_client(monkeypatch) -> FakeQdrantClient:
    client = FakeQdrantClient()
    monkeypatch.setattr(
        command_module.Command, "client_factory", staticmethod(lambda config: client)
    )
    monkeypatch.setattr(command_module.Command, "models_module", FakeQdrantModels)
    monkeypatch.setattr(command_module, "resolve_artifact_qdrant_config", _config)
    return client


def _run(**options) -> dict:
    out = StringIO()
    call_command("index_artifact_vectors", stdout=out, stderr=out, **options)
    return json.loads(out.getvalue().strip().splitlines()[-1])


def _make_requirements(workspace, count: int) -> list[Requirement]:
    return [
        make_requirement(workspace, title=f"Rate limited requirement {index}")
        for index in range(count)
    ]


@pytest.mark.django_db
def test_dry_run_writes_nothing(fake_client, monkeypatch) -> None:
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        _make_requirements(workspace, 3)

        payload = _run(
            tenant=str(tenant.id),
            workspace=str(workspace.id),
            type=["Requirement"],
            dry_run=True,
        )

    assert set(payload) == {
        "tenant", "by_type", "failures", "embed_calls", "duration_s",
        "written", "resumed", "pending", "status", "failed_entities",
    }
    assert payload["tenant"] == str(tenant.id)
    assert payload["by_type"]["Requirement"] == {"upserted": 3, "skipped": 0, "failed": 0}
    assert payload["failures"] == {}
    assert payload["embed_calls"] == 3
    assert payload["status"] == "ok"
    assert payload["written"] == 3
    assert payload["pending"] == 0
    assert payload["failed_entities"] == []
    assert fake_client.collections == {}
    assert not [call for call in fake_client.calls if call[0] == "upsert"]


@pytest.mark.django_db
def test_rerun_is_noop(fake_client, monkeypatch) -> None:
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        _make_requirements(workspace, 2)
        options = {
            "tenant": str(tenant.id),
            "workspace": str(workspace.id),
            "type": ["Requirement"],
        }

        first = _run(**options)
        upserts_after_first = len(
            [call for call in fake_client.calls if call[0] == "upsert"]
        )
        second = _run(**options)

    assert first["by_type"]["Requirement"]["upserted"] == 2
    assert first["embed_calls"] == 2
    assert second["by_type"]["Requirement"] == {"upserted": 0, "skipped": 2, "failed": 0}
    assert second["embed_calls"] == 0
    assert len([call for call in fake_client.calls if call[0] == "upsert"]) == (
        upserts_after_first
    )


@pytest.mark.django_db
def test_rate_limit_respected(fake_client, monkeypatch) -> None:
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    now = [0.0]
    sleeps: list[float] = []

    def _fake_clock() -> float:
        return now[0]

    def _fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(command_module, "_monotonic", _fake_clock)
    monkeypatch.setattr(command_module, "_sleep", _fake_sleep)

    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        _make_requirements(workspace, 3)

        payload = _run(
            tenant=str(tenant.id),
            workspace=str(workspace.id),
            type=["Requirement"],
            max_embeds_per_minute=60,
        )

    assert payload["embed_calls"] == 3
    assert len(sleeps) == 2
    assert all(seconds == pytest.approx(1.0) for seconds in sleeps)
    assert now[0] == pytest.approx(2.0)


@pytest.mark.django_db
def test_dry_run_and_recreate_are_mutually_exclusive(fake_client) -> None:
    with active_tenant() as tenant, pytest.raises(CommandError, match="dry-run"):
        _run(tenant=str(tenant.id), dry_run=True, recreate=True)


@pytest.mark.django_db
def test_unknown_type_is_rejected(fake_client) -> None:
    with active_tenant() as tenant, pytest.raises(CommandError, match="Unknown"):
        _run(tenant=str(tenant.id), type=["NoSuchType"])


@pytest.mark.django_db
def test_recreate_requires_tenant(fake_client) -> None:
    """``--recreate`` must never sweep every tenant's collection."""
    with active_tenant(), pytest.raises(CommandError, match="--recreate requires --tenant"):
        _run(recreate=True)


@pytest.mark.django_db
def test_malformed_tenant_and_workspace_are_command_errors(fake_client, monkeypatch) -> None:
    """A malformed UUID must fail before the Qdrant client is even constructed."""
    built: list[object] = []

    def _spy(config):
        built.append(config)
        raise AssertionError("client_factory must not run before the UUIDs are validated")

    monkeypatch.setattr(command_module.Command, "client_factory", staticmethod(_spy))

    with active_tenant(), pytest.raises(CommandError, match="--tenant must be a UUID"):
        _run(tenant="not-a-uuid")
    with active_tenant(), pytest.raises(CommandError, match="--workspace must be a UUID"):
        _run(workspace="not-a-uuid")
    assert built == []


@pytest.mark.django_db
def test_recreate_drops_and_rebuilds_the_collection(fake_client, monkeypatch) -> None:
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        _make_requirements(workspace, 2)
        options = {
            "tenant": str(tenant.id),
            "workspace": str(workspace.id),
            "type": ["Requirement"],
        }

        assert _run(**options)["by_type"]["Requirement"]["upserted"] == 2
        collection = build_collection_name(
            "reqlo", tenant.id, workspace_id=workspace.id, scope="workspace",
            artifacts=True, version=2,
        )
        alias = build_collection_alias(
            "reqlo", tenant.id, workspace_id=workspace.id, scope="workspace"
        )
        assert alias in fake_client.aliases

        payload = _run(**options, recreate=True)

    assert payload["by_type"]["Requirement"]["upserted"] == 2
    assert any(call[0] == "delete_collection" for call in fake_client.calls)
    assert fake_client.aliases[alias] == collection
    assert len(fake_client.collections[collection]) == 2


@pytest.mark.django_db
def test_recreate_with_an_out_of_scope_workspace_is_a_command_error(fake_client) -> None:
    """A destructive run must not report "rebuilt" for a workspace it never saw.

    Unknown id and another tenant's workspace both leave the filter empty; the
    old behaviour was an all-zero JSON line and exit 0, i.e. a silent no-op on
    ``--recreate``.
    """
    with active_tenant() as tenant:
        foreign = Tenant.objects.create(
            name="Foreign Tenant", slug=f"foreign-{uuid4().hex[:8]}", is_active=True
        )
        foreign_workspace = Workspace.unscoped.create(tenant_id=foreign.id, name="WS-foreign")
        for workspace_id in (uuid4(), foreign_workspace.id):
            out = StringIO()
            with pytest.raises(
                CommandError, match=f"No workspace {workspace_id} in tenant {tenant.id}"
            ):
                call_command(
                    "index_artifact_vectors",
                    stdout=out,
                    stderr=out,
                    tenant=str(tenant.id),
                    workspace=str(workspace_id),
                    type=["Requirement"],
                    recreate=True,
                )
            assert out.getvalue() == ""


@pytest.mark.django_db
def test_one_collection_ensure_per_workspace_across_types(fake_client, monkeypatch) -> None:
    """The per-tenant indexer keeps ``_ensured``: one ensure, not one per type.

    ``create_collection`` cannot see the difference -- ``ensure_artifact_collection``
    only creates when the collection is missing, so a fresh indexer per entity
    type creates it once too. ``get_collection`` runs on BOTH the create and the
    reuse path, exactly once per ensure, so it is the call that distinguishes
    "ensured once" from "ensured once per type".
    """
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        _make_requirements(workspace, 1)
        Adr.objects.create(tenant=tenant, workspace_id=workspace.id, title="A decision")

        payload = _run(
            tenant=str(tenant.id),
            workspace=str(workspace.id),
            type=["Requirement", "Adr"],
        )

    assert payload["by_type"]["Requirement"]["upserted"] == 1
    assert payload["by_type"]["Adr"]["upserted"] == 1
    assert len([call for call in fake_client.calls if call[0] == "get_collection"]) == 1


@pytest.mark.django_db
def test_failed_entities_exit_non_zero_but_still_report(fake_client, monkeypatch) -> None:
    """Rows that cannot be indexed must fail the run, not just count up.

    Two entity types fail for the same reason: ``by_type`` stays per type while
    the top-level ``failures`` aggregates the reason across types.
    """
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    out = StringIO()
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        make_requirement(workspace, title="")
        Adr.objects.create(tenant=tenant, workspace_id=workspace.id, title="")

        with pytest.raises(CommandError, match="indexing failed for 2 entities"):
            call_command(
                "index_artifact_vectors",
                stdout=out,
                stderr=out,
                tenant=str(tenant.id),
                workspace=str(workspace.id),
                type=["Requirement", "Adr"],
            )

    payload = json.loads(out.getvalue().strip().splitlines()[-1])
    assert payload["by_type"]["Requirement"]["failed"] == 1
    assert payload["by_type"]["Adr"]["failed"] == 1
    assert payload["failures"] == {"empty_text": 2}


# ---------------------------------------------------------------------------
# Issue #2231: retry, resume and partial-result semantics
# ---------------------------------------------------------------------------


def _response_handling_exception(message: str = "connection reset") -> BaseException:
    """The qdrant-client exception class behind 574/577 failures in #2231."""
    exceptions = pytest.importorskip("qdrant_client.http.exceptions")
    return exceptions.ResponseHandlingException(ConnectionResetError(message))


class _FlakyUpsertClient(FakeQdrantClient):
    """Fake Qdrant whose ``upsert`` fails for selected entity ids.

    Every attempt raises, so the test proves both that retries happen and that
    the final failure still names the entity (instead of only bumping a counter).
    """

    def __init__(self, fail_ids: set[str] | None = None) -> None:
        super().__init__()
        self.fail_ids = set(fail_ids or ())
        self.upsert_attempts: list[str] = []

    def upsert(self, *, collection_name: str, points: list, wait: bool = False) -> None:
        for point in points:
            if str(point.id) in self.fail_ids:
                self.upsert_attempts.append(str(point.id))
                raise _response_handling_exception()
        return super().upsert(collection_name=collection_name, points=points, wait=wait)


def _install_client(monkeypatch, client: FakeQdrantClient) -> FakeQdrantClient:
    monkeypatch.setattr(
        command_module.Command, "client_factory", staticmethod(lambda config: client)
    )
    monkeypatch.setattr(command_module.Command, "models_module", FakeQdrantModels)
    monkeypatch.setattr(command_module, "resolve_artifact_qdrant_config", _config)
    return client


@pytest.fixture
def no_retry_sleep(monkeypatch) -> list[float]:
    """Record backoff delays instead of waiting them out."""
    from resilience import retry as retry_module

    delays: list[float] = []
    monkeypatch.setattr(retry_module, "_sleep", delays.append)
    return delays


def _run_expecting_failure(**options) -> tuple[dict, CommandError | None, str]:
    out = StringIO()
    error: CommandError | None = None
    try:
        call_command("index_artifact_vectors", stdout=out, stderr=out, **options)
    except CommandError as exc:
        error = exc
    text = out.getvalue()
    payload = json.loads(text.strip().splitlines()[-1]) if text.strip() else {}
    return payload, error, text


@pytest.mark.django_db
def test_transient_embedding_failure_is_retried_then_written(
    fake_client, monkeypatch, no_retry_sleep
) -> None:
    """Two ``ResponseHandlingException`` then success: the entity is NOT lost."""
    from llm_adapter import embedding_service

    attempts: list[str] = []

    def flaky_embedding(text: str) -> list[float]:
        attempts.append(text)
        if len(attempts) <= 2:
            raise _response_handling_exception()
        return [0.1] * 8

    monkeypatch.setattr(embedding_service, "generate_embedding", flaky_embedding)

    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        make_requirement(workspace, title="Needs a retry")

        payload = _run(
            tenant=str(tenant.id),
            workspace=str(workspace.id),
            type=["Requirement"],
            max_embeds_per_minute=0,
        )

    assert payload["by_type"]["Requirement"] == {"upserted": 1, "skipped": 0, "failed": 0}
    assert payload["status"] == "ok"
    assert payload["failed_entities"] == []
    assert len(attempts) == 3          # first attempt + 2 successful retries
    assert len(no_retry_sleep) == 2    # one backoff per retry


@pytest.mark.django_db
def test_embedding_unavailable_stays_a_distinct_failure_class(
    fake_client, monkeypatch, no_retry_sleep
) -> None:
    """A provider that keeps answering ``None`` is retried, then reported by name."""
    from llm_adapter import embedding_service

    attempts: list[str] = []
    monkeypatch.setattr(
        embedding_service,
        "generate_embedding",
        lambda text: attempts.append(text) or None,
    )

    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        requirement = make_requirement(workspace, title="Provider is silent")

        payload, error, _text = _run_expecting_failure(
            tenant=str(tenant.id),
            workspace=str(workspace.id),
            type=["Requirement"],
            max_embeds_per_minute=0,
        )

    assert error is not None
    assert error.returncode == 2
    assert payload["failures"] == {"embedding_unavailable": 1}
    assert payload["status"] == "partial"
    assert payload["failed_entities"] == [{
        "entity_type": "Requirement",
        "entity_id": str(requirement.id),
        "reason": "embedding_unavailable",
    }]
    assert len(attempts) == 4  # 1 attempt + default 3 retries


@pytest.mark.django_db
def test_partial_failure_reports_ids_and_exits_two(tmp_path, monkeypatch,
                                                   no_retry_sleep) -> None:
    """Successful writes are kept, the failed id is named, exit code is 2."""
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        requirements = _make_requirements(workspace, 3)
        broken = requirements[1]
        client = _install_client(monkeypatch, _FlakyUpsertClient({str(broken.id)}))
        report_path = tmp_path / "report.json"

        payload, error, _text = _run_expecting_failure(
            tenant=str(tenant.id),
            workspace=str(workspace.id),
            type=["Requirement"],
            max_embeds_per_minute=0,
            report=str(report_path),
        )

        collection = build_collection_name(
            "reqlo", tenant.id, workspace_id=workspace.id, scope="workspace",
            artifacts=True, version=2,
        )

    assert error is not None
    assert error.returncode == 2                 # partial result is never exit 0
    assert "indexing failed for 1 entities" in str(error)
    assert payload["status"] == "partial"
    assert payload["written"] == 2               # the two good rows stayed written
    assert payload["pending"] == 1
    assert payload["failed_entities"] == [{
        "entity_type": "Requirement",
        "entity_id": str(broken.id),
        "reason": "ResponseHandlingException",
    }]
    assert len(client.collections[collection]) == 2

    document = json.loads(report_path.read_text(encoding="utf-8"))
    assert document["status"] == "partial"
    assert document["totals"]["pending"] == 1
    assert document["failed_entities"] == [{
        "tenant": str(tenant.id),
        "entity_type": "Requirement",
        "entity_id": str(broken.id),
        "reason": "ResponseHandlingException",
    }]


@pytest.mark.django_db
def test_resume_skips_already_indexed_entities(tmp_path, monkeypatch,
                                               no_retry_sleep) -> None:
    """A second run with --resume only processes the entities that failed."""
    checkpoint = tmp_path / "checkpoint.json"
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        requirements = _make_requirements(workspace, 3)
        broken = requirements[1]
        client = _install_client(monkeypatch, _FlakyUpsertClient({str(broken.id)}))
        options = {
            "tenant": str(tenant.id),
            "workspace": str(workspace.id),
            "type": ["Requirement"],
            "max_embeds_per_minute": 0,
            "checkpoint": str(checkpoint),
        }

        first, first_error, _ = _run_expecting_failure(**options)
        assert first_error is not None
        assert first["written"] == 2
        assert first["resumed"] == 0

        # The provider recovers; the interrupted run is resumed.
        client.fail_ids.clear()
        second, second_error, _ = _run_expecting_failure(**options, resume=True)

        collection = build_collection_name(
            "reqlo", tenant.id, workspace_id=workspace.id, scope="workspace",
            artifacts=True, version=2,
        )

    assert second_error is None
    assert second["status"] == "ok"
    assert second["resumed"] == 2                                # A and C skipped
    assert second["by_type"]["Requirement"] == {"upserted": 1, "skipped": 0, "failed": 0}
    assert second["embed_calls"] == 1                            # only the open one
    assert second["failed_entities"] == []
    assert len(client.collections[collection]) == 3


@pytest.mark.django_db
def test_partial_failure_exits_with_code_two_through_manage_py(fake_client,
                                                               monkeypatch) -> None:
    """The process exit code -- not just the exception -- is 2 on partial failure."""
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    # ``run_from_argv`` closes all DB connections in its ``finally``; under
    # pytest-django that would tear the test's transaction out from under the
    # teardown. The exit-code path is unaffected by keeping the connections open.
    from django.db import connections

    monkeypatch.setattr(connections, "close_all", lambda: None)
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        make_requirement(workspace, title="")  # empty_text: cannot be indexed

        with pytest.raises(SystemExit) as exit_info:
            command_module.Command().run_from_argv([
                "manage.py", "index_artifact_vectors",
                "--tenant", str(tenant.id),
                "--workspace", str(workspace.id),
                "--type", "Requirement",
            ])

    assert exit_info.value.code == 2


@pytest.mark.django_db
def test_resume_requires_a_checkpoint(fake_client) -> None:
    with active_tenant(), pytest.raises(CommandError, match="--resume requires --checkpoint"):
        _run(resume=True)


@pytest.mark.django_db
def test_resume_refuses_a_checkpoint_of_another_scope(tmp_path, fake_client,
                                                      monkeypatch) -> None:
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    checkpoint = tmp_path / "checkpoint.json"
    with active_tenant() as tenant:
        workspace = make_workspace(tenant)
        make_requirement(workspace, title="Scoped requirement")
        _run(
            tenant=str(tenant.id),
            workspace=str(workspace.id),
            type=["Requirement"],
            checkpoint=str(checkpoint),
        )

        with pytest.raises(CommandError, match="was written for workspace"):
            _run(
                tenant=str(tenant.id),
                workspace=str(workspace.id),
                type=["Adr"],
                checkpoint=str(checkpoint),
                resume=True,
            )

