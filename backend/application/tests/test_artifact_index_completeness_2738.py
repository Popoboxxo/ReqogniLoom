"""Focused tests for artifact index completeness/reconcile (#2738)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from application.artifact_index_completeness import (
    REASON_BACKEND_UNAVAILABLE,
    REASON_INDEX_INCOMPLETE,
    REASON_NEVER_MEASURED,
    REASON_NOT_APPLICABLE,
    IndexCompleteness,
    admin_index_completeness,
    measure_completeness,
    search_index_signal,
    unknown_search_index_signal,
)
from application.artifact_index_reconcile import reconcile_index


class _FakeInspector:
    def __init__(
        self,
        *,
        exists: bool = True,
        points_count: int | None = 0,
        sparse_ready: bool | None = True,
        points: list[tuple[str, dict]] | None = None,
    ) -> None:
        self._exists = exists
        self._points_count = points_count
        self._sparse_ready = sparse_ready
        self._points = points or []

    def collection_exists(self, tenant_id, workspace_id):
        return self._exists

    def points_count_metadata(self, tenant_id, workspace_id):
        return self._points_count

    def sparse_ready(self, tenant_id, workspace_id):
        return self._sparse_ready

    def collection_overview(self, tenant_id, workspace_id):
        return {
            "exists": self._exists,
            "points_count": self._points_count,
            "sparse_ready": self._sparse_ready,
        }

    def iter_points(self, tenant_id, workspace_id, *, batch_size=512):
        return list(self._points)


class CompletenessContractTests(SimpleTestCase):
    def test_pgvector_is_explicitly_not_applicable(self):
        plugin = SimpleNamespace(
            name="pgvector",
            capabilities=SimpleNamespace(indexing_required=False),
        )
        with patch(
            "application.artifact_index_completeness._active_backend",
            return_value=("pgvector", plugin),
        ):
            report = measure_completeness().to_dict()

        self.assertIsNone(report["complete"])
        self.assertFalse(report["applicable"])
        self.assertFalse(report["supported"])
        self.assertEqual(report["partial_reason"], REASON_NOT_APPLICABLE)
        self.assertIsNone(report["indexed_count"])
        self.assertIsNone(report["total_count"])

    def test_unknown_backend_reports_unsupported(self):
        with patch(
            "application.artifact_index_completeness._active_backend",
            return_value=("mystery", None),
        ):
            report = measure_completeness().to_dict()

        self.assertIsNone(report["complete"])
        self.assertFalse(report["applicable"])
        self.assertEqual(report["partial_reason"], "unknown_backend")

    def test_admin_snapshot_uses_recorded_status_without_probe(self):
        plugin = SimpleNamespace(
            name="qdrant",
            capabilities=SimpleNamespace(indexing_required=True),
        )
        recorded = {
            "completeness": {
                "backend": "qdrant",
                "applicable": True,
                "complete": False,
                "indexed_count": 64,
                "total_count": 296,
                "missing_count": 232,
                "partial_reason": REASON_INDEX_INCOMPLETE,
            }
        }
        with (
            patch(
                "application.artifact_index_completeness._active_backend",
                return_value=("qdrant", plugin),
            ),
            patch(
                "application.artifact_index_completeness.load_status",
                return_value=recorded,
            ),
            patch("application.artifact_index_completeness.measure_completeness") as measure,
        ):
            report = admin_index_completeness(live=False)

        self.assertFalse(report["complete"])
        self.assertEqual(report["missing_count"], 232)
        measure.assert_not_called()

    def test_admin_never_measured_for_qdrant(self):
        plugin = SimpleNamespace(
            name="qdrant",
            capabilities=SimpleNamespace(indexing_required=True),
        )
        with (
            patch(
                "application.artifact_index_completeness._active_backend",
                return_value=("qdrant", plugin),
            ),
            patch("application.artifact_index_completeness.load_status", return_value=None),
            patch("application.artifact_index_completeness.load_probe", return_value=None),
        ):
            report = admin_index_completeness(live=False)

        self.assertIsNone(report["complete"])
        self.assertEqual(report["partial_reason"], REASON_NEVER_MEASURED)

    def test_search_signal_pgvector_neutral(self):
        payload = search_index_signal(
            served_backend="pgvector",
            tenant_id=None,
            workspace_id=None,
            request_partial=False,
            request_degraded=False,
            request_degraded_reason="",
        )
        self.assertFalse(payload["partial_index"])
        self.assertTrue(payload["index_complete"])
        self.assertIsNone(payload["sparse_ready"])
        self.assertFalse(payload["degraded"])
        self.assertFalse(payload["index_coverage"]["applicable"])

    def test_search_signal_qdrant_partial_probe(self):
        probe = {
            "backend": "qdrant",
            "applicable": True,
            "complete": False,
            "sparse_ready": True,
            "indexed_count": 64,
            "total_count": 296,
            "missing_count": 232,
            "partial_reason": REASON_INDEX_INCOMPLETE,
            "reasons": [REASON_INDEX_INCOMPLETE],
        }
        with patch(
            "application.artifact_index_completeness._search_probe",
            return_value=probe,
        ):
            payload = search_index_signal(
                served_backend="qdrant",
                tenant_id="t1",
                workspace_id="w1",
            )

        self.assertTrue(payload["partial_index"])
        self.assertFalse(payload["index_complete"])
        self.assertEqual(payload["sparse_ready"], "true")
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["degraded_reason"], "partial_index")
        self.assertEqual(payload["index_coverage"]["missing_count"], 232)

    def test_search_signal_qdrant_probe_unavailable(self):
        with patch(
            "application.artifact_index_completeness._search_probe",
            return_value=None,
        ):
            payload = search_index_signal(served_backend="qdrant", tenant_id="t1")

        self.assertIsNone(payload["partial_index"])
        self.assertIsNone(payload["index_complete"])
        self.assertEqual(payload["sparse_ready"], "unknown")
        self.assertEqual(
            payload["index_coverage"]["partial_reason"], REASON_BACKEND_UNAVAILABLE
        )


class ReconcileServiceTests(SimpleTestCase):
    def test_unsupported_backend_returns_explicit_noop(self):
        plugin = SimpleNamespace(
            name="pgvector",
            capabilities=SimpleNamespace(indexing_required=False),
        )
        with (
            patch(
                "application.artifact_index_reconcile.resolve_artifact_vector_backend_name",
                return_value="pgvector",
            ),
            patch(
                "application.artifact_index_reconcile.get_vector_backend_plugin",
                return_value=plugin,
            ),
        ):
            report = reconcile_index()

        self.assertEqual(report["status"], "unsupported")
        self.assertFalse(report["completeness"]["applicable"])
        self.assertEqual(
            report["completeness"]["partial_reason"], REASON_NOT_APPLICABLE
        )

    def test_unknown_backend_reports_failed_unsupported(self):
        with (
            patch(
                "application.artifact_index_reconcile.resolve_artifact_vector_backend_name",
                return_value="mystery",
            ),
            patch(
                "application.artifact_index_reconcile.get_vector_backend_plugin",
                return_value=None,
            ),
        ):
            report = reconcile_index()

        self.assertEqual(report["status"], "unsupported")
        self.assertEqual(report["error"], "unknown_backend")
        self.assertIsNone(report["completeness"]["complete"])

    def test_lock_prevents_overlapping_run(self):
        plugin = SimpleNamespace(
            name="qdrant",
            capabilities=SimpleNamespace(indexing_required=True),
        )
        with (
            patch(
                "application.artifact_index_reconcile.resolve_artifact_vector_backend_name",
                return_value="qdrant",
            ),
            patch(
                "application.artifact_index_reconcile.get_vector_backend_plugin",
                return_value=plugin,
            ),
            patch("application.artifact_index_reconcile.acquire_lock", return_value=False),
            patch(
                "application.artifact_index_reconcile.measure_completeness",
                return_value=IndexCompleteness(
                    backend="qdrant",
                    supported=True,
                    applicable=True,
                    complete=False,
                    exact=False,
                    indexed_count=1,
                    total_count=2,
                    missing_count=1,
                    partial_reason=REASON_INDEX_INCOMPLETE,
                ),
            ),
        ):
            report = reconcile_index()

        self.assertEqual(report["status"], "locked")
        self.assertIn("lock", report["error"])

    def test_dry_run_does_not_acquire_lock_and_reports_dry_run(self):
        plugin = SimpleNamespace(
            name="qdrant",
            capabilities=SimpleNamespace(indexing_required=True),
        )
        inspector = _FakeInspector(exists=True, points_count=1, sparse_ready=True)
        indexer = SimpleNamespace(index_entity=MagicMock(return_value="upserted"))

        with (
            patch(
                "application.artifact_index_reconcile.resolve_artifact_vector_backend_name",
                return_value="qdrant",
            ),
            patch(
                "application.artifact_index_reconcile.get_vector_backend_plugin",
                return_value=plugin,
            ),
            patch("application.artifact_index_reconcile.acquire_lock") as acquire,
            patch(
                "application.artifact_index_reconcile._build_inspector",
                return_value=inspector,
            ),
            patch(
                "application.artifact_index_reconcile._build_indexer",
                return_value=indexer,
            ),
            patch(
                "application.artifact_index_reconcile._resolve_tenants",
                return_value=[],
            ),
            patch(
                "application.artifact_index_reconcile.measure_completeness",
                return_value=IndexCompleteness(
                    backend="qdrant",
                    supported=True,
                    applicable=True,
                    complete=True,
                    exact=True,
                    indexed_count=0,
                    total_count=0,
                    missing_count=0,
                ),
            ),
        ):
            report = reconcile_index(dry_run=True)

        self.assertEqual(report["status"], "dry_run")
        acquire.assert_not_called()
        indexer.index_entity.assert_not_called()

    def test_dry_run_does_not_store_status_or_audit(self):
        plugin = SimpleNamespace(
            name="qdrant",
            capabilities=SimpleNamespace(indexing_required=True),
        )
        inspector = _FakeInspector(exists=True, points_count=1, sparse_ready=True)
        indexer = SimpleNamespace(index_entity=MagicMock(return_value="upserted"))

        with (
            patch(
                "application.artifact_index_reconcile.resolve_artifact_vector_backend_name",
                return_value="qdrant",
            ),
            patch(
                "application.artifact_index_reconcile.get_vector_backend_plugin",
                return_value=plugin,
            ),
            patch("application.artifact_index_reconcile.store_status") as store_status,
            patch("application.artifact_index_reconcile._audit_run") as audit_run,
            patch(
                "application.artifact_index_reconcile._build_inspector",
                return_value=inspector,
            ),
            patch(
                "application.artifact_index_reconcile._build_indexer",
                return_value=indexer,
            ),
            patch(
                "application.artifact_index_reconcile._resolve_tenants",
                return_value=["tenant-1"],
            ),
            patch(
                "application.artifact_index_reconcile._resolve_workspaces",
                return_value=["ws-1"],
            ),
            patch(
                "application.artifact_index_reconcile._request_tenant_scope",
            ) as tenant_scope,
            patch(
                "application.artifact_index_reconcile._reconcile_workspace",
                return_value={
                    "workspace_id": "ws-1",
                    "scanned": 1,
                    "pending": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "missing_before": 0,
                    "drift_before": 0,
                    "extra_before": 0,
                    "processed_ids": [],
                    "_processed": 0,
                    "_truncated": False,
                },
            ),
            patch(
                "application.artifact_index_reconcile.measure_completeness",
                return_value=IndexCompleteness(
                    backend="qdrant",
                    supported=True,
                    applicable=True,
                    complete=True,
                    exact=True,
                    indexed_count=1,
                    total_count=1,
                    missing_count=0,
                ),
            ),
        ):
            tenant_scope.return_value.__enter__.return_value = None
            tenant_scope.return_value.__exit__.return_value = False
            report = reconcile_index(dry_run=True, tenant_id="tenant-1")

        self.assertEqual(report["status"], "dry_run")
        store_status.assert_not_called()
        audit_run.assert_not_called()
        # report is still useful
        self.assertEqual(report["completeness"]["backend"], "qdrant")
        self.assertIsNone(report["completeness"].get("last_reconcile_at"))
        self.assertIsNone(report["completeness"].get("last_reconcile_status"))

    def test_normal_run_stores_status_and_audit(self):
        plugin = SimpleNamespace(
            name="qdrant",
            capabilities=SimpleNamespace(indexing_required=True),
        )
        inspector = _FakeInspector(exists=True, points_count=1, sparse_ready=True)
        indexer = SimpleNamespace(index_entity=MagicMock(return_value="upserted"))

        with (
            patch(
                "application.artifact_index_reconcile.resolve_artifact_vector_backend_name",
                return_value="qdrant",
            ),
            patch(
                "application.artifact_index_reconcile.get_vector_backend_plugin",
                return_value=plugin,
            ),
            patch("application.artifact_index_reconcile.acquire_lock", return_value=True),
            patch("application.artifact_index_reconcile.release_lock") as release_lock,
            patch("application.artifact_index_reconcile.store_status") as store_status,
            patch("application.artifact_index_reconcile._audit_run") as audit_run,
            patch(
                "application.artifact_index_reconcile._build_inspector",
                return_value=inspector,
            ),
            patch(
                "application.artifact_index_reconcile._build_indexer",
                return_value=indexer,
            ),
            patch(
                "application.artifact_index_reconcile._resolve_tenants",
                return_value=["tenant-1"],
            ),
            patch(
                "application.artifact_index_reconcile._resolve_workspaces",
                return_value=["ws-1"],
            ),
            patch(
                "application.artifact_index_reconcile._request_tenant_scope",
            ) as tenant_scope,
            patch(
                "application.artifact_index_reconcile._reconcile_workspace",
                return_value={
                    "workspace_id": "ws-1",
                    "scanned": 1,
                    "pending": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "missing_before": 0,
                    "drift_before": 0,
                    "extra_before": 0,
                    "processed_ids": [],
                    "_processed": 0,
                    "_truncated": False,
                },
            ),
            patch(
                "application.artifact_index_reconcile.measure_completeness",
                return_value=IndexCompleteness(
                    backend="qdrant",
                    supported=True,
                    applicable=True,
                    complete=True,
                    exact=True,
                    indexed_count=1,
                    total_count=1,
                    missing_count=0,
                ),
            ),
        ):
            tenant_scope.return_value.__enter__.return_value = None
            tenant_scope.return_value.__exit__.return_value = False
            report = reconcile_index(tenant_id="tenant-1", workspace_id="ws-1")

        self.assertEqual(report["status"], "complete")
        self.assertTrue(store_status.called)
        audit_run.assert_called_once()
        release_lock.assert_called_once()
        self.assertIsNotNone(report["completeness"]["last_reconcile_at"])
        self.assertEqual(report["completeness"]["last_reconcile_status"], "complete")


class UnknownSearchIndexSignalTests(SimpleTestCase):
    def test_unknown_search_index_signal_shape_is_complete(self):
        payload = unknown_search_index_signal(
            served_backend="qdrant",
            request_degraded=True,
            request_degraded_reason="cross_type_query_failed",
        )

        self.assertIsNone(payload["partial_index"])
        self.assertIsNone(payload["index_complete"])
        self.assertEqual(payload["sparse_ready"], "unknown")
        self.assertTrue(payload["degraded"])
        self.assertEqual(payload["degraded_reason"], "cross_type_query_failed")
        self.assertEqual(
            payload["index_coverage"],
            {
                "backend": "qdrant",
                "applicable": True,
                "complete": None,
                "partial_reason": REASON_BACKEND_UNAVAILABLE,
            },
        )

    def test_unknown_search_index_signal_pgvector_shape(self):
        payload = unknown_search_index_signal(served_backend="pgvector")

        self.assertIsNone(payload["partial_index"])
        self.assertIsNone(payload["index_complete"])
        self.assertEqual(payload["sparse_ready"], "unknown")
        self.assertFalse(payload["degraded"])
        self.assertEqual(payload["degraded_reason"], "")
        self.assertEqual(
            payload["index_coverage"],
            {"backend": "pgvector", "applicable": False, "complete": None},
        )
