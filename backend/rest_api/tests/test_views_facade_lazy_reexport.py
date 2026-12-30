"""Surface contract for the ``rest_api.views`` PEP 562 lazy re-export facade.

``rest_api.views`` stays the compatibility facade for the split view modules
(``views_common``, ``views_entity_core``, ``views_trace_baseline``,
``views_governance``, ``views_io``, ``views_catalog``).  Instead of eagerly
importing every module with static ``from .views_* import (...)`` blocks it
resolves the historical namespace on first access via module-level
``__getattr__`` and keeps it discoverable via ``__dir__``.  These tests pin:

* the unchanged ``__all__`` list (content, order, type);
* the complete legacy namespace (every importable/public name from before the
  lazy switch still resolves, including private test helpers);
* that every lazy name resolves to the same object as the split module that
  owns it, with a one-to-one name-to-module map;
* the PEP 562 protocol itself (lazy import call, AttributeError for unknown
  names, caching, ``dir()``, star-import, ``mock.patch`` resolve/restore);
* that the facade no longer statically imports the split modules.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from rest_api import views

_EXPECTED_ALL: list[str] = [
    "GroupViewSet",
    "AllocationListView",
    "AdrViewSet",
    "ArchitectureElementViewSet",
    "ArtifactDiffService",
    "ArtifactViewSet",
    "BaselineViewSet",
    "CsvExportView",
    "CsvImportView",
    "DocumentViewSet",
    "IssueViewSet",
    "ReqifExportView",
    "RequirementViewSet",
    "RiskViewSet",
    "TestPlanViewSet",
    "SearchViewSet",
    "StakeholderNeedViewSet",
    "TestCaseViewSet",
    "TraceLinkViewSet",
    "TraceabilityViewSet",
    "WorkflowDefinitionViewSet",
    "WorkspaceViewSet",
]
_EXPECTED_SPLIT_MODULES = {
    "views_common",
    "views_entity_core",
    "views_trace_baseline",
    "views_governance",
    "views_io",
    "views_catalog",
}
_EXPECTED_LAZY_COUNT = 122

#: Sorted snapshot of every module-level binding the pre-lazy facade exposed
#: (imports + ``logger`` + ``__all__``), extracted from the previous static
#: re-export implementation.  It intentionally includes private helpers such as
#: ``_service_error_response`` and ``_dto_from_orm`` that callers and tests
#: import from ``rest_api.views``.
_LEGACY_SURFACE_NAMES: tuple[str, ...] = (
    "APIException", "APIView", "AdoptionHashMismatchError", "AdrSerializer",
    "AdrService", "AdrViewSet", "AgentSelfConfirmError", "AllocationConflictError",
    "AllocationListResponseSerializer", "AllocationListView", "AnchorsPresentError",
    "Any", "ArchitectureAllocationCoverageSerializer", "ArchitectureElementSerializer",
    "ArchitectureElementViewSet", "ArchitectureService", "ArtifactAttributeGateway",
    "ArtifactBulkTransitionView", "ArtifactBulkUpdateView", "ArtifactDiffService",
    "ArtifactSerializer", "ArtifactService", "ArtifactViewSet",
    "AttributeSchemaEntrySerializer", "AttributeSchemaView", "AttributeValues",
    "AuditLogQuery", "AuditQueryFilters", "BaseContentNegotiation",
    "BaseEntityViewSet", "BaselineDiffSerializer", "BaselineFacade",
    "BaselineGateBlockedError", "BaselineImmutabilityError",
    "BaselineRollbackApplyRequestSerializer", "BaselineRollbackPreviewSerializer",
    "BaselineRollbackRequestResponseSerializer", "BaselineRollbackRequestSerializer",
    "BaselineRollbackResultSerializer", "BaselineRollbackService",
    "BaselineSerializer", "BaselineSummarySerializer", "BaselineTagValidationError",
    "BaselineTagsRequestSerializer", "BaselineTagsResponseSerializer",
    "BaselineViewSet", "BulkEntry", "BulkTransitionRequestSerializer",
    "BulkTransitionResponseSerializer", "BulkUpdateRequestSerializer",
    "BulkUpdateResponseSerializer", "BulkUpdateService",
    "BundleCompressionStatusSerializer", "BundleCompressionStatusView",
    "BundleDepthExceededError", "Callable", "ChangeRequestDTO",
    "ChangeRequestSerializer", "ChangeRequestService", "ChangeRequestViewSet",
    "ConsistencyStatusSerializer", "ConsistencyStatusView",
    "CrossTenantWorkspaceError", "CsvExportView", "CsvImportReportSerializer",
    "CsvImportView", "DocumentGateFailedError", "DocumentReadingSerializer",
    "DocumentReadingService", "DocumentSerializer", "DocumentService",
    "DocumentViewSet", "ETagMixin", "ErrorResponseSerializer", "ExportService",
    "FieldFrozenError", "FreeTextSanitizationMixin", "GenericEntityExportView",
    "GlossaryService", "GlossaryTermSerializer", "GlossaryTermViewSet",
    "GoalSerializer", "GoalService", "GoalViewSet", "GroupCreateRequestSerializer",
    "GroupListResponseSerializer", "GroupMemberAddRequestSerializer",
    "GroupMemberMoveRequestSerializer", "GroupMemberRemoveRequestSerializer",
    "GroupMembersResponseSerializer", "GroupMoveMemberResponseSerializer",
    "GroupSerializer", "GroupViewSet", "Http404", "HttpResponse",
    "IdempotencyConflict", "IfMatchMismatch", "ImpactNodeSerializer", "ImportService",
    "InvalidIfMatch", "IssueSerializer", "IssueService", "IssueViewSet",
    "JSONRenderer", "LlmProviderTimeoutError", "LlmProviderUnavailableError",
    "LlmResponseError", "LlmTokenLimitExceededError", "MAX_BULK_ENTRIES",
    "MAX_BULK_TRANSITION_IDS", "MainGoalSerializer", "MainGoalService",
    "MainGoalViewSet", "MalformedUuidInPath", "Mapping",
    "MilestoneBindBaselineSerializer", "MilestoneRecordAuditSerializer",
    "MilestoneSerializer", "MilestoneService", "MilestoneViewSet",
    "NeedValidationCoverageResponseSerializer", "NotFound", "NotFoundError",
    "ObjectDoesNotExist", "OpenApiParameter", "OpenApiRequest", "OpenApiResponse",
    "OpenApiTypes", "OptimisticLockError", "PermissionDeniedError",
    "PgVectorUnavailableError", "PresetError", "PresetGateMixin",
    "ProducerContextRequiredError", "ProtectedError", "QuerySet",
    "ROUTE_NOT_FOUND_MESSAGE", "ReleaseStateError", "ReleaseTooLargeError",
    "ReqLoAutoSchema", "ReqifExportService", "ReqifExportView", "ReqifImportResult",
    "ReqifImportService", "ReqifImportView", "ReqifParseError", "Request",
    "RequirementBundleQueryService", "RequirementHistoryResponseSerializer",
    "RequirementHistoryView", "RequirementSerializer", "RequirementService",
    "RequirementUpdate", "RequirementViewSet", "ResolvedArtifactSerializer",
    "Response", "RiskSerializer", "RiskService", "RiskViewSet",
    "RollbackAlreadyAppliedError", "RollbackConflictError", "RollbackEmptyError",
    "RollbackError", "RollbackForbiddenError", "RollbackNotApprovedError",
    "RollbackPlanStaleError", "RollbackTooLargeError", "SearchService",
    "SearchViewSet", "SimilarRequirementSerializer", "SimilarTraceLinkSerializer",
    "SnapshotExportView", "SnapshotImportStatusView", "SnapshotImportView", "StakeholderNeedSerializer",
    "StakeholderNeedViewSet", "StandardPagination", "SuppressionExpiredError",
    "TestCaseSerializer", "TestCaseViewSet", "TestPlanViewSet",
    "TestRunResultBulkSerializer", "TestRunResultSerializer", "TestRunSerializer",
    "TestRunService", "TestRunViewSet", "TestService", "TraceLinkPagination",
    "TraceLinkSerializer", "TraceLinkService", "TraceLinkViewSet",
    "TracePathSerializer", "TraceabilityViewSet", "UUID", "UnknownDetailRoute",
    "ValidationError", "WaiverFindingNotBlockingError", "WaiverReasonPolicyViolation",
    "WorkItemSerializer", "WorkItemService", "WorkItemViewSet",
    "WorkflowDefinitionSerializer", "WorkflowDefinitionViewSet", "WorkflowFacade",
    "WorkflowFrozenError", "WorkflowTransitionsMixin", "WorkspaceSerializer",
    "WorkspaceService", "WorkspaceViewSet", "ZipSnapshotExportDownloadView",
    "ZipSnapshotExportStartView", "ZipSnapshotExportStatusView",
    "_BASELINE_DETAIL_404", "_BASELINE_TAG_PARAMETER",
    "_BASELINE_WORKSPACE_ID_PARAMETER", "_BaselineAutoSchema", "_DERIVATION_MODES",
    "_DERIVATION_POLICIES", "_ETAG_RESPONSE_HEADER", "_EXC_TO_CODE", "_EXC_TO_HTTP",
    "_FALSE_TOKENS", "_IF_MATCH_PARAMETER", "_JsonOnlyContentNegotiation",
    "_MESSAGE_NOT_SURFACEABLE", "_PRECONDITION_FAILED_RESPONSE",
    "_SOFT_DELETE_CHANGE_REASON_PARAMETER", "_SYSTEM_FIELD_NAMES",
    "_SearchHitSerializer", "_SearchResponseSerializer", "_TRUE_TOKENS",
    "_VIEW_FORMAT_MARKDOWN", "_WORKSPACE_LOCKS_RESPONSE", "_WORK_ITEM_RESUME_RESPONSE",
    "_WORK_ITEM_TRANSITION_REQUEST", "_WORK_ITEM_TRANSITION_RESPONSE", "__all__",
    "_abort_import_idempotency", "_adr_to_dict", "_apply_import_deprecation_headers",
    "_apply_list_query_limit", "_apply_list_query_ordering",
    "_apply_list_query_params", "_apply_list_query_search", "_apply_list_query_source",
    "_apply_list_query_status", "_arch_to_dict", "_artifact_custom_fields",
    "_artifact_to_dict", "_baseline_drift_summary", "_baseline_to_dict",
    "_begin_import_idempotency", "_build_baseline_diff_items",
    "_caller_may_read_workspace", "_coerce_bool", "_collect_artifact_names",
    "_cr_to_dict", "_document_to_dict", "_dto_from_orm", "_enrich_tracelink_titles",
    "_finalize_import_idempotency", "_goal_to_dict", "_idempotency_conflict_response",
    "_issue_to_dict", "_main_goal_to_dict", "_milestone_to_dict", "_need_to_dict",
    "_parse_derivation_mode_policy", "_query_flag", "_resolve_artifact_titles",
    "_resolve_baseline_diff_ids", "_resolve_change_reason", "_resolve_goal_statuses",
    "_result_summary", "_risk_to_dict", "_rollback_plan_to_dict",
    "_rollback_result_to_dict", "_service_error_response", "_service_warnings",
    "_special_route_if_match_error", "_test_run_result_to_dict", "_test_run_to_dict",
    "_test_to_dict", "_tracelink_to_dict", "_with_request_id", "_work_item_to_dict",
    "_workspace_of_artifact", "_workspace_to_dict", "abort_idempotency_key", "action",
    "annotations", "artifact_system_fields", "begin_idempotency_key",
    "build_error_response", "compute_fingerprint", "default_decomposition_link_type",
    "default_trace_link_type", "describe_attribute_schema", "detect_lang",
    "extend_schema", "extract_preset_tier", "finalize_idempotency_success",
    "format_bundle_csv", "format_bundle_json", "format_bundle_markdown",
    "get_auth_context", "inline_serializer", "list_schema", "logger", "logging",
    "parse_bool_param", "parse_change_reason", "parse_include_deleted",
    "parse_int_param", "parse_uuid_param", "parse_workspace_id",
    "reject_unknown_fields", "reject_unknown_query_params", "require_non_empty_param",
    "serializers", "settings", "soft_delete_schema", "status", "sunset_header_value",
    "timezone", "transport_field_names", "uuid", "viewsets", "wraps",
)


def test_all_is_unchanged_in_content_order_and_type() -> None:
    assert type(views.__all__) is list
    assert views.__all__ == _EXPECTED_ALL


def test_legacy_surface_names_all_resolve() -> None:
    missing: list[str] = []
    for name in _LEGACY_SURFACE_NAMES:
        try:
            getattr(views, name)
        except AttributeError:
            missing.append(name)
    assert not missing, f"legacy rest_api.views names no longer resolve: {missing}"


def test_lazy_export_groups_cover_legacy_names_one_to_one() -> None:
    groups = views._LAZY_EXPORT_GROUPS
    assert set(groups) == _EXPECTED_SPLIT_MODULES
    flat = [name for names in groups.values() for name in names]
    assert len(flat) == _EXPECTED_LAZY_COUNT
    assert len(flat) == len(set(flat)), "a lazy name appears in more than one group"
    assert set(flat) <= set(_LEGACY_SURFACE_NAMES)
    assert views._LAZY_REEXPORTS == {
        name: module for module, names in groups.items() for name in names
    }


def test_lazy_names_resolve_to_the_declared_split_module_object() -> None:
    for module_name, names in views._LAZY_EXPORT_GROUPS.items():
        module = importlib.import_module(f"rest_api.{module_name}")
        for name in names:
            assert getattr(views, name) is getattr(module, name), (
                f"rest_api.views.{name} does not resolve to "
                f"rest_api.{module_name}.{name}"
            )


def test_getattr_imports_owning_module_once_and_caches_result() -> None:
    name = "GroupViewSet"
    module_name = views._LAZY_REEXPORTS[name]
    views.__dict__.pop(name, None)
    calls: list[tuple[str, str | None]] = []
    real_import_module = importlib.import_module

    def tracking_import_module(target: str, package: str | None = None) -> object:
        calls.append((target, package))
        return real_import_module(target, package)

    fake_importlib = SimpleNamespace(import_module=tracking_import_module)
    with mock.patch.object(views, "_importlib", fake_importlib):
        value = getattr(views, name)

    assert calls == [(f".{module_name}", views.__package__)]
    assert value is getattr(
        importlib.import_module(f"rest_api.{module_name}"), name
    )
    assert views.__dict__[name] is value


def test_unknown_attribute_raises_attribute_error() -> None:
    missing_name = "_not_a_view"
    with pytest.raises(AttributeError, match=f"no attribute {missing_name!r}"):
        getattr(views, missing_name)


def test_dir_exposes_full_legacy_surface() -> None:
    entries = dir(views)
    assert entries == sorted(set(entries))
    missing = [name for name in _LEGACY_SURFACE_NAMES if name not in entries]
    assert not missing, f"names missing from dir(rest_api.views): {missing}"
    assert {"__getattr__", "__dir__"} <= set(entries)


def test_star_import_exposes_all() -> None:
    namespace: dict[str, object] = {}
    exec("from rest_api.views import *", namespace)  # noqa: S102 - intentional gate
    for name in _EXPECTED_ALL:
        assert namespace[name] is getattr(views, name)


def test_mock_patch_resolves_and_restores_lazy_attribute() -> None:
    name = "GroupViewSet"
    original = getattr(views, name)
    views.__dict__.pop(name, None)
    with mock.patch(f"rest_api.views.{name}") as patched:
        assert patched is not original
        assert getattr(views, name) is patched
    assert getattr(views, name) is original


def test_facade_has_no_unconditional_split_imports_and_defines_pep562_hooks() -> None:
    source = Path(views.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    static_split_imports = [
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.level == 1
        and node.module is not None
        and node.module.startswith("views_")
    ]
    assert static_split_imports == []
    top_level_functions = {
        node.name for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    assert {"__getattr__", "__dir__"} <= top_level_functions
