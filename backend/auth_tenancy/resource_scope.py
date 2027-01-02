"""Central resource-scope classifier for the two-level authorization axis.

ADR-011 (``docs/se/ADR/ADR-011_autorisierungsachse_workspace_tenant.md``,
status ``accepted``) splits authorization into two levels:

* **Tenant** stays the isolation hull (Row-Level-Security is not touched here).
* **Workspace** is the leading axis for object authorization: the authority for
  a workspace-scoped resource is derived from the **target object**, never from
  a client-supplied ``workspace_id``.

This module is the *one* declaration point the ADR asks for (decision point 3):
every REST resource/view class declares exactly one scope — ``tenant`` or
``workspace`` — with framework/public/infrastructure classes named as explicit
``exception`` entries rather than silently defaulting. The enforcement seam in
:func:`enforce_request_scope` derives the fence from this declaration at a single
place (``RbacPermission`` / ``HasOperationPermission``), not per route.

DEFAULT-DENY semantics (decision point 3)
-----------------------------------------
* A view class that is not declared is **denied** (403) once enforcement is
  switched on — there is no fallback to the tenant-wide role union and no
  implicit ``tenant`` assumption.
* For a ``workspace``-scoped resource whose **target workspace cannot be
  resolved**, the answer is also **403** (fail-closed). A ``tenant``/``exception``
  resource needs no target workspace and is not subject to this rule.

Collection routes (ADR-013 amendment to ADR-011)
------------------------------------------------
A "detail route" names a single target object; a "collection route" (DRF
``list``/``create``) does not. They cannot be fenced the same way:

* **List / retrieve-many** carries no target object. Denying it outright (the
  pre-ADR-013 behaviour) turned every flat collection request into a 403. The
  endpoint resolves its own workspace from the URL/query and the auth layer
  scopes the caller's roles to it; when a workspace is named the seam enforces
  the caller's role in that workspace (a member of A cannot list B). When no
  workspace is named the endpoint's own filter/validation applies; the seam
  never blanket-denies a list.
* **Create / collection** resolves the target workspace **content-type
  independently** from URL kwargs, query and body (JSON, form-urlencoded and
  multipart). The **body is authoritative** over the query on a flat create
  (it is the value the serializer persists); the URL memory of a nested route
  stays first. A create that names two *different* workspaces (URL/query vs.
  body) is denied **403** as a mismatch instead of silently choosing one — this
  closes the residual in which the query scoped the caller's roles to A while
  the body wrote to B. When a target resolves and the caller holds no active
  role there, the create is denied **403** — this closes the form-encoded create
  bypass (SEC-02 review M1). When *no* target resolves the seam does not invent
  a 403: the endpoint's serializer requires a workspace (400) or its service
  resolves the workspace from the parent entity and enforces membership itself.
  These per-view trust boundaries are documented in the ADR and covered by the
  collection gate in ``rest_api/tests/test_resource_scope_coverage.py``.

Object routes stay object-derived and fail-closed, with the 404-vs-403 rule of
ADR-013: a **resolvable object in the caller's tenant** without a role is denied
(403); an object that does not resolve — missing, malformed id or belonging to
another tenant — is *not* denied here, so the tenant-scoped view answers
404/400. A foreign object therefore stays indistinguishable from a missing one
**across tenants** (no cross-tenant existence leak). Within one tenant a
member-facing 403 (no role) versus 404 (missing object) is deliberately
distinguishable; that is a documented residual, not a leak.

Feature gate (decision point 4, flipped on by ADR-013)
------------------------------------------------------
The classification/default-deny seam is gated by
``settings.AUTHZ_WORKSPACE_SCOPE_ENFORCED`` (default **True** since ADR-013):
the coverage gate in ``rest_api/tests/test_resource_scope_coverage.py`` is
green, so the seam is switched on. Operators can still set the env var to
``False`` for a rollback window, but the repository default now enforces
DEFAULT-DENY (ADR-011). The API-key workspace fence (SEC-03) is narrower — it
only affects keys that carry a non-empty ``workspace_ids`` fence — and is
enforced independently of that gate via
``settings.AUTHZ_API_KEY_WORKSPACE_FENCE_ENFORCED`` (default **True**), mirroring
the MCP dispatcher (``mcp_server.tool_registry``).

Layering note: the object→workspace lookup lives in
``application.workspace_lookup`` (the same helper the MCP dispatcher uses); it is
imported lazily so this module stays import-safe and shares exactly one fence
implementation between REST and MCP.

req_id: ADR-011, findings AUD-2026-09-222 / N2 / 240 / 035.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from typing import Any
from uuid import UUID

from .context import AuthContext
from .workspace_scope import (
    resolve_create_workspace_mismatch,
    resolve_request_workspace_id,
    workspace_exists,
)

logger = logging.getLogger(__name__)

__all__ = [
    "API_KEY_FENCE_FILTER",
    "API_KEY_NO_OWNER_ROLE_IN_FENCE_DENIAL",
    "API_KEY_NO_OWNER_ROLE_IN_WORKSPACE_DENIAL",
    "API_KEY_SCOPE_EXCEEDS_CREATOR_RIGHTS_DENIAL",
    "UNCLASSIFIED_DENIAL",
    "WORKSPACE_MEMBERSHIP_DENIAL",
    "WORKSPACE_TARGET_MISMATCH_DENIAL",
    "WORKSPACE_UNRESOLVABLE_DENIAL",
    "ResourceClassification",
    "ResourceScope",
    "api_key_fence_precheck",
    "api_key_scope_creation_denial",
    "classify_class_name",
    "classify_view",
    "enforce_request_scope",
    "fence_filtered_list_decision",
    "fenced_collection_roles",
    "fenced_rbac_denial",
    "fenced_visible_workspace_ids",
    "is_fence_filtered_list",
    "resolve_object_workspace_id",
    "resolve_target_workspace_id",
    "scope_enforcement_enabled",
    "workspace_fence_denial",
]


class ResourceScope(str, Enum):
    """Authorization scope declared for one REST resource/view class."""

    #: Tenant-wide resource: no single target workspace is required.
    TENANT = "tenant"
    #: Workspace-owned resource: authority follows the target object.
    WORKSPACE = "workspace"
    #: Named, tenant-like exception (framework, public, infra or handler-enforced).
    EXCEPTION = "exception"


@dataclass(frozen=True)
class ResourceClassification:
    """One declared resource classification.

    Attributes:
        scope: The declared :class:`ResourceScope`.
        reason: Human-readable justification, mandatory for ``exception`` and
            used to make every unusual decision reviewable.
        entity_key: Key into ``application.workspace_lookup.ENTITY_SPECS`` used
            to derive the owning workspace from the object id on detail routes.
            ``None`` when the route carries the workspace in its URL/query/body.
        id_kwargs: URL kwargs that may carry the object primary key, probed in
            order (first hit wins).
    """

    scope: ResourceScope
    reason: str = ""
    entity_key: str | None = None
    id_kwargs: tuple[str, ...] = ("pk",)
    #: Documented trust boundary for a ``workspace``-scoped route that names its
    #: target workspace in the request. When set, the seam defers the membership
    #: decision to the view/service (which enforces it, including any deliberate
    #: elevation or bootstrap branch). Empty means the seam enforces authority
    #: centrally. Only set where the central check would wrongly lock out an
    #: intended service-level branch (ADR-013 review CODE-1).
    handler_guard: str = ""


# ---------------------------------------------------------------------------
# Denial reasons (English; surfaced verbatim in the 403 envelope detail).
# ---------------------------------------------------------------------------

UNCLASSIFIED_DENIAL = (
    "Access denied: this resource is not declared in the authorization scope "
    "registry, and unclassified resources are denied by default (ADR-011)."
)
WORKSPACE_UNRESOLVABLE_DENIAL = (
    "Access denied: this workspace-scoped resource names no resolvable target "
    "workspace, so workspace authority cannot be established (ADR-011)."
)
WORKSPACE_MEMBERSHIP_DENIAL = (
    "Access denied: you hold no active role in the workspace that owns this "
    "object (ADR-011)."
)
WORKSPACE_TARGET_MISMATCH_DENIAL = (
    "Access denied: the workspace named in the URL/query does not match the "
    "workspace named in the request body. A create must name one consistent "
    "target workspace (ADR-013)."
)

#: View attribute selecting the *filtered* fence mode for a collection ``list``
#: (E1.2/E1.3): instead of denying a fenced key's workspace-less list, the view
#: filters its result to :func:`fenced_visible_workspace_ids`.
API_KEY_FENCE_FILTER = "filter"

#: RBAC denial for a fenced key whose owner holds no active role in the
#: workspace the call targets. Names the fence as the cause instead of the
#: generic "no active role permits ..." text.
API_KEY_NO_OWNER_ROLE_IN_WORKSPACE_DENIAL = (
    "RBAC denied: the API key owner holds no active role in workspace "
    "{workspace_id} (the key is workspace-scoped)."
)

#: RBAC denial for a fenced key whose owner holds no active role in *any*
#: workspace of the key's fence — the filtered list would otherwise be empty
#: for a reason the caller cannot see.
API_KEY_NO_OWNER_ROLE_IN_FENCE_DENIAL = (
    "RBAC denied: the API key owner holds no active role in any workspace of "
    "this key's scope."
)


# ---------------------------------------------------------------------------
# Central registry
# ---------------------------------------------------------------------------

#: Declared scope + object-resolution metadata per view class name.
#:
#: Keyed by *class name* (not the class object) so the registry has no import
#: side effects and the coverage gate can compare it against the URL resolver
#: without importing every module. Keep the three groups in sync with
#: ``rest_api/tests/test_resource_scope_coverage.py``; a new class that is not
#: listed here turns that gate red.
_REGISTRY: dict[str, ResourceClassification] = {}


def _declare(name: str, classification: ResourceClassification) -> None:
    _REGISTRY[name] = classification


# -- workspace-scoped: object-derived owning workspace -------------------------
# Core domain ViewSets whose objects live in a workspace; detail/action routes
# name the object by ``pk`` and derive authority from it.
for _name, _entity in {
    "ArtifactViewSet": "artifact",
    "RequirementViewSet": "requirement",
    "StakeholderNeedViewSet": "need",
    "ArchitectureElementViewSet": "architecture",
    "TestCaseViewSet": "testcase",
    "AdrViewSet": "adr",
    "RiskViewSet": "risk",
    # Issue #2329: the TestPlan strategy artifact.
    "TestPlanViewSet": "test_plan",
    "DocumentViewSet": "document",
    "WorkItemViewSet": "work_item",
    # Plan B B6-T2 (#879): a milestone is a plain workspace-scoped planning row.
    "MilestoneViewSet": "milestone",
    "GoalViewSet": "goal",
    "MainGoalViewSet": "main_goal",
    "IssueViewSet": "issue",
    "ChangeRequestViewSet": "change_request",
    "CommentViewSet": "comment",
    "DiagramViewSet": "diagram",
    "GlossaryTermViewSet": "glossary",
    "IcdViewSet": "icd",
    "TestRunViewSet": "test_run",
    "InterviewViewSet": "interview",
    "BaselineViewSet": "baseline",
    "RequirementHistoryView": "requirement",
    "CanvasStrokeView": "diagram",
    "MermaidSourceView": "diagram",
    "MermaidPreviewView": "diagram",
}.items():
    _declare(_name, ResourceClassification(ResourceScope.WORKSPACE, entity_key=_entity))

# P6: a visual group is a plain ``Group`` Artifact, so a ``pk`` route resolves
# the owning workspace from that artifact row. Create/list name the workspace in
# the body/query instead and fall back to the request workspace.
_declare(
    "GroupViewSet",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="artifact", id_kwargs=("pk",)
    ),
)

# Sub-resources that name their object with a non-``pk`` kwarg.
_declare(
    "ArtifactCommentsView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="artifact", id_kwargs=("artifact_id",)
    ),
)
_declare(
    "ArtifactMemoryView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="artifact", id_kwargs=("artifact_id",)
    ),
)
_declare(
    "ArtifactMemoryDigestView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="artifact", id_kwargs=("artifact_id",)
    ),
)
# Issue #1792 (S1): authority for a summary follows the artifact it names --
# the same rule as the artifact memory digest above.
_declare(
    "ArtifactSummaryView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="artifact", id_kwargs=("artifact_id",)
    ),
)
# Issue #2752: artifact context radar is a read-only projection over the same
# artifact; authority follows the artifact it names.
_declare(
    "ArtifactContextView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="artifact", id_kwargs=("artifact_id",)
    ),
)
# ADR-028 A1: the release cascade names its object by id (``element_id`` /
# ``requirement_id``), so the owning workspace — and with it the caller's
# authority — follows the artefact, not a client-supplied workspace.
_declare(
    "ElementReleaseImpactView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="architecture", id_kwargs=("element_id",)
    ),
)
_declare(
    "ElementReleaseView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="architecture", id_kwargs=("element_id",)
    ),
)
# GH-1804: the poll route names the same element, so authority follows the
# artefact. The task id itself is *not* an authorization input — it is checked
# against the dispatch-time ownership record in the view (tenant + element).
_declare(
    "ElementReleaseStatusView",
    ResourceClassification(
        ResourceScope.WORKSPACE, entity_key="architecture", id_kwargs=("element_id",)
    ),
)
_declare(
    "RequirementReleaseView",
    ResourceClassification(
        ResourceScope.WORKSPACE,
        entity_key="requirement",
        id_kwargs=("requirement_id",),
    ),
)
# ADR-019 WP4: accept/reject name the suggestion by id and derive the target
# workspace from the suggestion row itself, so authority follows the object —
# a caller without a role in the suggestion's workspace is denied and a foreign
# tenant's id resolves to nothing (404, no existence leak).
for _name in ("SuggestionAcceptView", "SuggestionRejectView"):
    _declare(
        _name,
        ResourceClassification(
            ResourceScope.WORKSPACE,
            entity_key="suggestion",
            id_kwargs=("suggestion_id",),
        ),
    )

# Tabellenansicht slice 3 (Task 3.3): a saved view is a plain workspace-scoped
# row, so both the detail route (``saved-views/<pk>/``) and ``.../apply/`` derive
# the caller's authority from the row itself. A view of another tenant resolves
# to nothing (404); a same-tenant private view of another user is not filtered
# here — the service answers 404 so the fence cannot become an existence oracle.
for _name in ("SavedViewDetailView", "SavedViewApplyView"):
    _declare(
        _name,
        ResourceClassification(
            ResourceScope.WORKSPACE,
            entity_key="saved_view",
            id_kwargs=("pk",),
        ),
    )

# -- workspace-scoped: workspace named in URL/query/body ------------------------
# These routes carry the workspace explicitly (``workspaces/<uuid:...>/...``),
# so ``resolve_request_workspace_id`` supplies the target. No object lookup.
_WORKSPACE_VIA_REQUEST = (
    "CsvImportView",
    "AllocationListView",
    # R3.2 (document view): the batch write names its workspace in the body
    # (``workspace_id``), and ``resolve_request_workspace_id`` prefers the body
    # for unsafe methods — so the caller's roles are scoped to the same
    # workspace the entries are checked against. An entry pointing at another
    # workspace is refused by the service (``WORKSPACE_MISMATCH``), not by a
    # second, weaker authority here.
    "ArtifactBulkUpdateView",
    # ADR-032 (plan P2): ``suggestion.capture`` names its workspace in the body
    # (``workspace_id``), and ``resolve_request_workspace_id`` prefers the body
    # for unsafe methods — so the caller's roles are scoped to the workspace the
    # message is filed into. Without this declaration ADR-011 denies the route as
    # unclassified before the handler runs. A body workspace the caller has no
    # role in is refused here; a key fence and the tenant boundary are re-checked
    # in ``CaptureService`` (defence in depth, not a second authority).
    "SuggestionCaptureView",
    # Tabellenansicht slice 1 (Task 1.6): the table read names its workspace in
    # the mandatory ``?workspace_id``; the same classification as the saved-view
    # collection below — the workspace in the query is the authority, and the
    # service binds every lookup (definition, rows, item rules) to it.
    "TableQueryView",
    # #2224: capability matrix and live validation name their workspace in the
    # query/body; the workspace is the authority and the service binds the
    # definition lookup to it. Declared here so ADR-011 does not deny them as
    # unclassified before the handler runs.
    "FilterCapabilitiesView",
    "FilterValidateView",
    "CsvExportView",
    "GenericEntityExportView",
    "SnapshotExportView",
    "SnapshotImportView",
    "SnapshotImportStatusView",
    # R1/P5: the ZIP snapshot start/status/download routes carry the workspace
    # in the URL (``workspaces/<uuid:pk>/...``); the service additionally binds
    # each export row to that workspace and the caller's tenant.
    "ZipSnapshotExportStartView",
    "ZipSnapshotExportStatusView",
    "ZipSnapshotExportDownloadView",
    "ReqifImportView",
    "ReqifExportView",
    "ReviewPolicyView",
    "ContextGraphSettingsView",
    "ContextGraphRebuildView",
    "WorkspaceContextGraphEdgesView",
    "WorkspaceObservabilitySummaryView",
    "ItemPermissionViewSet",
    "WorkspaceMembersView",
    "WorkspaceMemberRoleTransitionView",
    "WorkspaceArchitectureDecomposeView",
    "WorkspaceArchitectureDecomposeCommitView",
    "WorkspaceAttributeDefinitionView",
    "WorkspaceAttributeDefinitionExportView",
    "WorkspaceAttributeDefinitionImportView",
    "WorkspaceAttributeDefinitionResetView",
    # Feature #1260: atomic section+position move of one attribute; the target
    # workspace is carried in the URL like its four siblings above.
    "WorkspaceAttributeDefinitionReorderView",
    "WorkspaceAuditView",
    # Plan B B5-T3 (#378): the quality surface is workspace-addressed
    # (``workspaces/<uuid:workspace_id>/quality/...``); the workspace in the URL
    # is the authority, and the service re-binds every entity lookup to it.
    "QualityAssessView",
    "QualityHistoryView",
    "WorkspaceAuditRemediateView",
    "WorkspaceAuditAiReviewView",
    "WorkspaceAuditWaiverView",
    "WorkspaceBannerView",
    "WorkspaceLinkTypeListView",
    "WorkspaceLinkTypeDetailView",
    "WorkspaceLinkTypeResetView",
    "WorkspaceMemoryEntriesView",
    "WorkspaceMemorySearchView",
    "WorkspaceMemoryDigestView",
    "WorkspaceMemoryAskView",
    "WorkspaceMemoryEvidenceAskView",
    "WorkspaceMemoryWorkspaceSummariesView",
    # Plan A T-A4-5: the workspace is carried in the URL like the four memory
    # siblings above; the service additionally enforces the session-ownership
    # rule (QR-S04) before reading anything.
    "WorkspaceMemorySessionSummariesView",
    "WorkspaceMemorySettingsView",
    # Issue #1793 (S6): the persisted summary surface is workspace-addressed
    # (``workspaces/<uuid:workspace_id>/summaries/...``). The workspace in the
    # URL is the authority; the service re-binds every scope lookup to it and
    # additionally requires a write role for the manual refresh.
    "WorkspaceSummaryListView",
    "WorkspaceSummaryDetailView",
    "WorkspaceSummaryRefreshView",
    "WorkspacePermissionDefinitionView",
    "WorkspacePermissionResetView",
    "WorkspaceReviewsPendingView",
    "WorkspaceTraceabilitySuggestLinksView",
    "AttributeUsageView",
    # Issue #1257: the per-workspace tree-display configuration; the workspace
    # is carried in the URL, so the request-resolution supplies the target.
    "TreeDisplayConfigWorkspaceView",
    # Issue #1263: the per-workspace create-dialog form definition — same URL
    # shape and therefore the same request-resolution.
    "CreateFormConfigWorkspaceView",
    # Plan C T-C2-3: the per-workspace preference-value level (read/write) and
    # its effective read — the workspace is carried in the URL, so the
    # request-resolution supplies the target.
    "WorkspacePreferenceLevelView",
    "WorkspaceEffectivePreferenceView",
)
for _name in _WORKSPACE_VIA_REQUEST:
    _declare(
        _name,
        ResourceClassification(
            ResourceScope.WORKSPACE,
            reason="target workspace carried in the request URL/query/body",
        ),
    )

# Routes whose view/service deliberately owns the membership decision because it
# implements a documented elevation or bootstrap branch that a central role
# check would lock out. Each guard names the exact enforcement point; the seam
# defers to it (ADR-013 review CODE-1). Everything else in the group is enforced
# centrally against the resolved target workspace.
for _name, _guard in {
    "WorkspaceMembersView": (
        "AuthorizationService.assign_role enforces admin/tenant-admin and the "
        "SEC-05 bootstrap (roleless self-assign in an own-tenant, admin-less "
        "workspace); a central role check would lock that branch out."
    ),
}.items():
    _existing = _REGISTRY[_name]
    _declare(
        _name,
        ResourceClassification(
            ResourceScope.WORKSPACE,
            reason=_existing.reason,
            handler_guard=_guard,
        ),
    )

# Trace links connect two artifacts and have no single owning workspace row, so
# the owning workspace is derived from the source artifact's workspace (ADR-013
# refines ADR-011's "resolved by the link service"): a caller must hold a role in
# the workspace that owns the link's source end to reach it by id.
_declare(
    "TraceLinkViewSet",
    ResourceClassification(
        ResourceScope.WORKSPACE,
        reason="trace-link ownership derived from the source artifact's workspace",
        entity_key="trace_link",
    ),
)
_declare(
    "TraceabilityViewSet",
    ResourceClassification(
        ResourceScope.TENANT,
        reason="tenant-wide trace query; workspace filtering applied in-service",
    ),
)

# -- tenant-scoped resources ---------------------------------------------------
_TENANT_SCOPED = {
    # workspace / user / key administration
    "WorkspaceViewSet": "workspace discovery and lifecycle (tenant-wide)",
    "UserViewSet": "tenant user administration",
    "ApiKeyViewSet": "self-/governance-scoped API-key management",
    # self-service identity
    "MeView": "caller's own identity",
    "UserPreferenceView": "caller's own preferences",
    "UserThemePreferenceView": "caller's own theme preference",
    "NotificationPreferenceView": "caller's own notification preferences",
    "DisplayPreferenceView": "caller's own display preferences",
    # Issue #1257: the personal level of the tree-display configuration
    # (self-service, ``ctx.user_id`` is the boundary) and the tenant-wide
    # (global) level — a tenant singleton a workspace UI reads to resolve the
    # inherited value. The write side of the global level is admin-gated in the
    # service and by AdminScopeRequiredMixin.
    "TreeDisplayConfigUserView": "caller's own tree display configuration",
    "TreeDisplayConfigGlobalView": "tenant-wide tree display default",
    # Issue #1263: the personal level of the create-dialog form definition
    # (self-service, ``ctx.user_id`` is the boundary) and the tenant-wide
    # (global) level — the latter a tenant singleton, admin-gated on write.
    "CreateFormConfigUserView": "caller's own create-form configuration",
    "CreateFormConfigGlobalView": "tenant-wide create-form default",
    # Plan C T-C2-3: the personal preference-value levels (self-service,
    # ``ctx.user_id`` is the boundary), the tenant-wide (global) level and the
    # key registry — tenant singletons every member may read. The global write
    # is admin-gated in the service and by AdminScopeRequiredMixin.
    "UserPreferenceLevelView": "caller's own preference values",
    "UserEffectivePreferenceView": "caller's effective preference values",
    "GlobalPreferenceLevelView": "tenant-wide preference-value default",
    "PreferenceRegistryView": "tenant-wide preference-key registry",
    "NotificationViewSet": "caller's own notification feed",
    "MemorySelfServiceView": "caller's own user-scoped memory",
    "MemorySelfServiceSettingsView": "caller's own memory switches",
    # tenant-wide configuration / catalogs
    "LlmSettingsView": "tenant singleton LLM configuration",
    "PromptTemplateView": "tenant-wide prompt template",
    "PromptTemplateResetView": "tenant-wide prompt template reset",
    "PromptTemplateSlotListView": "tenant-wide prompt slots",
    "PromptTemplateSlotDetailView": "tenant-wide prompt slot",
    # Issue #2264: the three read-only validation stages operate on a slot and
    # write nothing; the admin role gate is in the view.
    "PromptTemplateSlotValidateView": "prompt slot validation (read-only)",
    "PromptTemplateSlotRenderPreviewView": "prompt slot render preview (read-only)",
    "PromptTemplateSlotReviewView": "prompt slot review (advisory, read-only)",
    "PromptVariableListView": "tenant-wide prompt variables",
    "PromptVariableDetailView": "tenant-wide prompt variable",
    "AttributeCatalogListView": "tenant-wide attribute catalog",
    "AttributeCatalogSearchView": "tenant-wide attribute catalog",
    "AttributeCatalogExportView": "tenant-wide attribute catalog",
    "AttributeCatalogImportView": "tenant-wide attribute catalog",
    "AttributeCatalogDetailView": "tenant-wide attribute catalog",
    "AttributeCatalogDeprecateView": "tenant-wide attribute catalog",
    "AttributeCatalogAddToDefinitionView": "tenant-wide attribute catalog",
    "AttributeDefaultsListView": "tenant-wide attribute defaults",
    "AttributeDefaultsExportView": "tenant-wide attribute defaults",
    "AttributeDefaultsImportView": "tenant-wide attribute defaults",
    "AttributeDefaultsDetailView": "tenant-wide attribute defaults",
    # Feature #1260: the global-scope reorder names an (item_type, preset) pair,
    # not a workspace — same tenant-wide resource as the four above.
    "AttributeDefaultsReorderView": "tenant-wide attribute defaults",
    "AttributeSchemaView": "tenant-wide attribute schema discovery",
    "AttributeMigrationPlanView": "tenant-wide attribute migration tooling",
    "AttributeMigrationApplyView": "tenant-wide attribute migration tooling",
    "AttributeMigrationRollbackView": "tenant-wide attribute migration tooling",
    "AttributeMigrationRunListView": "tenant-wide attribute migration tooling",
    "AttributeMigrationRunDetailView": "tenant-wide attribute migration tooling",
    "GlobalWorkflowDefinitionListView": "tenant-wide workflow defaults",
    "GlobalWorkflowDefinitionDetailView": "tenant-wide workflow defaults",
    "GlobalWorkflowInitializeView": "tenant-wide workflow defaults",
    "GlobalWorkflowStatesView": "tenant-wide workflow defaults",
    "GlobalWorkflowStateDetailView": "tenant-wide workflow defaults",
    "GlobalWorkflowTransitionsView": "tenant-wide workflow defaults",
    "GlobalWorkflowTransitionDetailView": "tenant-wide workflow defaults",
    "GlobalPermissionDefinitionView": "tenant-wide permission definition",
    "PermissionMismatchListView": "tenant-wide permission decision log",
    "EnforcementStatusView": "tenant-wide enforcement toggle",
    "EnforcementFlipView": "tenant-wide enforcement toggle",
    "LinkTypeDefaultsListView": "tenant-wide link-type catalog",
    "LinkTypeDefaultsDetailView": "tenant-wide link-type catalog",
    "WorkflowDefinitionViewSet": "tenant/workspace workflow definitions",
    # reviews queue (flat), search/metrics read-models, async status
    "ReviewsPendingView": "flat review queue; mandatory ?workspace_id",
    # #m-3: behaviour-free subclass that serves ``reviews/pending/`` so the two
    # list routes can publish distinct operationIds. Same handler, same
    # mandatory ``?workspace_id`` contract as its parent above.
    "ReviewsPendingAliasView": "flat review queue; mandatory ?workspace_id",
    # ADR-019 WP4: the flat suggestion inbox mirrors ReviewsPendingView — the
    # mandatory ?workspace_id is validated by the view (400 when absent) and the
    # auth layer scopes the caller's roles to it, so a same-tenant non-member is
    # denied by RBAC while a foreign-tenant workspace answers an empty page.
    "SuggestionListView": "flat suggestion inbox; mandatory ?workspace_id",
    # Tabellenansicht slice 3: the flat saved-view collection names its
    # workspace in the query (list) or the body (create); the view validates the
    # mandatory parameter (400 when absent) and the auth layer scopes the
    # caller's roles to it, so a same-tenant non-member is denied by RBAC. The
    # two detail routes (detail/apply) resolve authority from the view row
    # instead — see the workspace-scoped block above.
    "SavedViewCollectionView": (
        "flat saved-view collection; mandatory workspace_id in query (list) "
        "or body (create)"
    ),
    # The per-user table state is self-service *and* workspace-scoped: the row
    # is keyed by ``ctx.user_id`` (no cross-user path) while the mandatory
    # ``?workspace_id`` narrows the caller's roles like the collection above.
    "UserTableViewStateView": (
        "caller's own per-table layout state; mandatory ?workspace_id"
    ),
    "SearchViewSet": "tenant-wide search across accessible workspaces",
    "MetricsViewSet": "tenant-wide KPI read-model",
    # #1262: read-only SE-Auditor rule catalogue (global rule vocabulary, no
    # workspace or tenant-owned object behind it).
    "AuditRuleCatalogView": "tenant-wide SE-Auditor rule catalogue (read-only metadata)",
    "BundleCompressionStatusView": "async task status, tenant-owned",
    "ConsistencyStatusView": "async task status, tenant-owned",
    "TraceabilitySuggestLinksStatusView": "async task status, tenant-owned",
    # Slice 2 (Tabellenansicht): the bulk workflow transition names no workspace
    # at all — it is derived from the artifact ids in the body. The seam has
    # nothing to resolve (and denying outright would break every call), so the
    # *service* is the enforcement point: BulkUpdateService.bulk_transition
    # derives the workspace, applies the API-key fence and requires a write role
    # in it before the first transition. Pinned by
    # rest_api/tests/test_bulk_transition_view.py (403 for a viewer, and for an
    # editor of workspace B acting on A's rows).
    "ArtifactBulkTransitionView": (
        "target workspace derived in-service from the artifact ids; write role "
        "and API-key fence enforced there before the first transition"
    ),
    "scope_preview": "baseline scope preview",
    # admin / system operations
    "AdminRestoreView": "system-admin disaster recovery",
    "BackupListCreateView": "system-admin backup management",
    "SystemHealthView": "system-admin health dashboard",
    # GitHub #2210: embedding-dimension status + maintenance actions. Deployment
    # / tenant-wide admin operations with no workspace-owned object behind them
    # (align is deployment-wide DDL, reembed runs inside the caller's tenant).
    "EmbeddingStatusView": "system-admin embedding dimension status",
    "EmbeddingAlignView": "system-admin embedding column alignment",
    "EmbeddingReembedView": "system-admin embedding backfill",
    "GlobalRateLimitsView": "system-admin rate-limit defaults",
    "RateLimitsView": "system-admin rate-limit management",
    "GlobalBannerView": "system-admin global banner",
    "TenantThemeDefaultView": "tenant theme default",
    "ThemePaletteListView": "theme palette catalog",
    "ThemePaletteExportView": "theme palette catalog",
    "ThemePaletteDetailView": "theme palette catalog",
    "SystemMemorySettingsView": "system-admin memory configuration",
    "SystemMemorySettingsResetView": "system-admin memory configuration",
    "SystemArtifactVectorSettingsView": "system-admin artifact vector configuration",
    "SystemArtifactVectorSettingsResetView": "system-admin artifact vector configuration",
    "SystemMemoryWorkspaceOverviewView": "system-admin memory overview",
    "SystemMemoryWorkspaceDeleteView": "system-admin memory deletion",
    "SystemMemoryEntriesListView": "system-admin memory entries",
    "SystemMemoryProjectionView": "system-admin memory projection",
    "SystemMemoryEntriesExportView": "system-admin memory export",
    "SystemMemoryDerivationHealthView": "system-admin memory derivation health",
    "SystemMemoryDerivationRetryView": "system-admin memory derivation retry",
    "SystemArtifactVectorReconcileView": "system-admin artifact index reconcile",
    # ADR-034: git prompt libraries are tenant-owned configuration rows (no
    # workspace-owned object behind them) — the same class as the LLM/memory
    # configuration surfaces above. The views additionally require the Admin
    # role on every method and the ADMIN-tier API-key capability on mutations.
    "PromptSourceListView": "system-admin prompt library configuration",
    "PromptSourceDetailView": "system-admin prompt library configuration",
    "PromptSourceTestView": "system-admin prompt library connection test",
    "PromptSourceLibraryView": "system-admin prompt library contents",
    "PromptSourceLibraryBodyView": "system-admin prompt library contents",
    "PromptSourceLibraryImportView": "system-admin prompt library import",
    # #2224: the dialect registry is static, tenant-independent metadata (no
    # workspace-owned object behind it), so it is tenant-scoped like the theme
    # palette catalogue.
    "FilterDialectsView": "filter dialect registry (static metadata)",
    # Reaction rules (SPEC-reaction-rules 6.7): a flat surface whose rows may
    # be workspace-scoped or tenant-wide (workspace_id NULL). The service owns
    # the per-scope admin/editor gates and the API-key workspace fence, so the
    # central seam classifies the routes tenant-scoped and defers to it.
    "ReactionRuleCollectionView": "reaction rules; scope and fence enforced in service",
    "ReactionRuleValidateView": "reaction rule validation; write gate in service",
    "ReactionRuleJobsListView": "reaction jobs list; workspace scope enforced in service",
    "ReactionRuleLogView": "reaction rule protocol; readable scope enforced in service",
    "ReactionRuleRecomputeView": "workspace recompute; workspace-admin gate in service",
    "ReactionRuleCapabilitiesView": "reaction rule capabilities; workspace read gate in service",
}
for _name, _reason in _TENANT_SCOPED.items():
    _declare(_name, ResourceClassification(ResourceScope.TENANT, reason=_reason))

# -- reaction-rule object routes: owning workspace from the rule row ---------
# A workspace rule resolves its owning workspace through the rule row; a
# tenant-wide rule has workspace_id NULL and resolves to nothing, so the seam
# defers to the service-level tenant-admin/readable-workspace gate (a fenced
# key stays fail-closed on tenant-wide state via the fence precheck).
for _name in ("ReactionRuleDetailView", "ReactionRuleDryRunView"):
    _declare(
        _name,
        ResourceClassification(
            ResourceScope.WORKSPACE,
            entity_key="reaction_rule",
            id_kwargs=("rule_id",),
            reason="owning workspace derived from the named reaction rule",
        ),
    )
for _name in ("ReactionRuleJobRetryView", "ReactionRuleJobCancelView"):
    _declare(
        _name,
        ResourceClassification(
            ResourceScope.WORKSPACE,
            entity_key="reaction_job",
            id_kwargs=("job_id",),
            reason="owning workspace derived from the named reaction job",
        ),
    )

# -- named exceptions ----------------------------------------------------------
# Framework/public/infrastructure or handler-enforced resources that are
# deliberately neither tenant- nor workspace-gated at this seam.
_EXCEPTIONS = {
    # memory entries apply their own MemoryPolicy inside the service (RFC #1002),
    # the same "enforced by the handler" class the MCP dispatcher records.
    "MemoryEntryDetailView": "memory access policy enforced inside the service",
    "MemoryEntryPromoteView": "memory access policy enforced inside the service",
    # framework / infrastructure / public endpoints
    "APIRootView": "DRF router API root, no resource",
    "RedirectView": "URL format-suffix redirect",
    "SpectacularAPIView": "public OpenAPI schema",
    "SpectacularJSONAPIView": "public OpenAPI JSON schema",
    # #2358: the cached JSON schema view (ETag/304 + gzip) is the same public
    # document as SpectacularJSONAPIView, just rendered once per process.
    "CachedOpenApiJsonView": "public OpenAPI JSON schema (cached)",
    "SpectacularSwaggerView": "public Swagger UI",
    "SpectacularRedocView": "public ReDoc UI",
    "VersionView": "public version endpoint",
    "HealthView": "infrastructure health probe",
    "PublicLoginBannerView": "public login-page banner",
    "LoginView": "public credential exchange",
    "LoginMfaView": "public credential exchange (MFA completion step)",
    # Plan A T-A4-7: Honcho holds no ReqogniLoom JWT, so a delivery never carries
    # an auth context and there is no tenant/workspace target this seam could
    # resolve; the HMAC over the raw body is the credential (memory/webhooks.py).
    "HonchoWebhookView": (
        "inbound Honcho callback; HMAC signature is the credential, "
        "no auth context or tenant target"
    ),
    "MemoryProviderWebhookView": (
        "inbound provider callback; the provider's signature is the "
        "credential, no auth context or tenant target"
    ),
    # WP E3.6: self-scoped second-factor management. The target is always the
    # caller's own account (``ctx.user_id`` is the boundary), and the write
    # routes additionally refuse API-key callers; there is no workspace or
    # tenant-owned object behind any of them. ``enroll``/``confirm`` are also
    # reachable through the signed enrollment challenge, i.e. as a credential
    # exchange, which a tenant/workspace gate would lock out.
    "MfaStatusView": "self-scoped second-factor status (caller's own account)",
    "MfaEnrollView": "self-scoped second-factor enrollment (credential exchange)",
    "MfaConfirmView": "self-scoped second-factor enrollment (credential exchange)",
    "MfaRecoveryCodesRegenerateView": "self-scoped second-factor management",
    "MfaDisableView": "self-scoped second-factor management",
    "RefreshView": "public refresh-cookie exchange",
    "LogoutView": "self-scoped session teardown",
    # GitHub #1739: the target is always the caller's own account
    # (``ctx.user_id``); there is no workspace- or tenant-owned object behind
    # the route, and the view itself refuses API-key callers.
    "PasswordChangeView": "self-scoped credential change (caller's own account)",
    "McpHttpTransportView": "MCP transport; own API-key authentication",
    "McpMessagesView": "MCP transport; own API-key authentication",
    "McpSseTransportView": "MCP transport; own API-key authentication",
}
for _name, _reason in _EXCEPTIONS.items():
    _declare(_name, ResourceClassification(ResourceScope.EXCEPTION, reason=_reason))


def classify_class_name(name: str) -> ResourceClassification | None:
    """Return the declared classification for a view class name, or ``None``."""
    return _REGISTRY.get(name)


def classify_view(view: Any) -> ResourceClassification | None:
    """Return the declared classification for a view instance/class, or ``None``.

    ``None`` means *unclassified* and is treated as DEFAULT-DENY by the seam
    once enforcement is enabled.
    """
    if isinstance(view, type):
        return _REGISTRY.get(view.__name__)
    return _REGISTRY.get(type(view).__name__)


# ---------------------------------------------------------------------------
# Target-workspace resolution
# ---------------------------------------------------------------------------


def _coerce_uuid(value: Any) -> UUID | None:
    if value is None or isinstance(value, (list, dict, bool)):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _request_url_kwargs(request: Any, view: Any | None = None) -> dict[str, Any]:
    """Return the URL kwargs of the request, resilient to direct view calls.

    Routed traffic exposes them via ``resolver_match.kwargs``; DRF's
    ``initialize_request`` mirrors them into ``parser_context['kwargs']``; and
    boundary tests that invoke a handler directly set the view's own
    ``kwargs``. Merging all three is safe: for routed traffic they are the same
    values.
    """
    kwargs: dict[str, Any] = {}
    match = getattr(request, "resolver_match", None)
    match_kwargs = getattr(match, "kwargs", None)
    if isinstance(match_kwargs, dict):
        kwargs.update(match_kwargs)
    parser_context = getattr(request, "parser_context", None)
    if isinstance(parser_context, dict):
        context_kwargs = parser_context.get("kwargs")
        if isinstance(context_kwargs, dict):
            kwargs.update(context_kwargs)
    if view is not None:
        view_kwargs = getattr(view, "kwargs", None)
        if isinstance(view_kwargs, dict):
            kwargs.update(view_kwargs)
    return kwargs


def _resolve_owning_from_request(
    request: Any, classification: ResourceClassification, view: Any | None = None
) -> UUID | None:
    """Resolve the workspace owning the object named by the request's URL kwargs.

    Fail-soft: an absent/malformed id, a deleted row or a lookup error all yield
    ``None`` so the caller can fall back to the request workspace. The *deny*
    decision itself belongs to the caller.
    """
    if classification.entity_key is None:
        return None
    kwargs = _request_url_kwargs(request, view)
    from application.workspace_lookup import resolve_owning_workspace_id

    for key in classification.id_kwargs:
        value = _coerce_uuid(kwargs.get(key))
        if value is None:
            continue
        resolved = resolve_owning_workspace_id(classification.entity_key, value)
        if resolved is not None:
            return resolved
    return None


def _workspace_from_url_kwargs(request: Any, view: Any | None = None) -> UUID | None:
    """Return a workspace named by the request/view URL kwargs, if any.

    Fallback for direct handler calls where the request has no
    ``resolver_match``; routed traffic resolves this from the URL first.
    """
    kwargs = _request_url_kwargs(request, view)
    for key in ("workspace_id", "workspace_pk"):
        resolved = _coerce_uuid(kwargs.get(key))
        if resolved is not None:
            return resolved
    return None


def _view_from_request(request: Any) -> Any | None:
    """Return the view instance/class behind *request*, if resolvable.

    During DRF authentication the view is available through
    ``request.parser_context['view']``; as a fallback the resolver match's
    callback exposes ``cls`` (the ``as_view`` wrapper). Returns ``None`` when
    neither is available, which callers treat as "cannot derive object scope".
    """
    parser_context = getattr(request, "parser_context", None)
    if isinstance(parser_context, dict):
        view = parser_context.get("view")
        if view is not None:
            return view
    match = getattr(request, "resolver_match", None)
    func = getattr(match, "func", None)
    return getattr(func, "cls", None)


def resolve_object_workspace_id(request: Any) -> UUID | None:
    """Return the workspace owning the object the request names, or ``None``.

    Used by :class:`AuthTenancyAuthentication` (only when scope enforcement is
    enabled) so the *RBAC matrix itself* is evaluated against the target
    object's workspace for detail routes that carry no ``workspace`` segment —
    the object-derived half of SEC-02. Returns ``None`` for tenant/exception
    resources, unclassified views, and objects that cannot be resolved.
    """
    view = _view_from_request(request)
    if view is None:
        return None
    classification = classify_view(view)
    if classification is None or classification.scope is not ResourceScope.WORKSPACE:
        return None
    return _resolve_owning_from_request(request, classification, view)


def _resolve_target_workspaces(
    request: Any, view: Any, classification: ResourceClassification | None
) -> tuple[UUID | None, UUID | None]:
    """Return ``(owning_workspace_id, target_workspace_id)`` in one pass.

    ``owning_workspace_id`` is the workspace of the object the route names by id
    (``None`` when the route names no object, or the object does not resolve);
    ``target_workspace_id`` is the authorization target — the object's workspace
    when it resolves, else the workspace named by URL/query/body. Computing both
    here keeps the object lookup single-shot instead of resolving it again in
    the object branch (ADR-013 review CODE-3).
    """
    owning: UUID | None = None
    if classification is not None:
        owning = _resolve_owning_from_request(request, classification, view)
    target = owning
    if target is None:
        target = resolve_request_workspace_id(request)
    if target is None:
        target = _workspace_from_url_kwargs(request, view)
    return owning, target


def resolve_target_workspace_id(request: Any, view: Any) -> UUID | None:
    """Return the workspace a REST request targets, or ``None`` if unresolvable.

    Precedence (ADR-011 decision point 2 — authority from the target object):

    1. If the view declares an ``entity_key`` and the route names the object by
       id, the owning workspace is derived from that **object** first. A
       client-supplied ``workspace_id`` therefore cannot override the object's
       real workspace.
    2. Otherwise the workspace named in the URL/query/body is used
       (:func:`resolve_request_workspace_id`).
    """
    classification = classify_view(view)
    _, target = _resolve_target_workspaces(request, view, classification)
    return target


# ---------------------------------------------------------------------------
# API-key workspace fence (shared by REST and MCP — SEC-03)
# ---------------------------------------------------------------------------


def workspace_fence_denial(
    allowed_workspace_ids: Iterable[str] | None,
    target_workspace_id: Any,
) -> str | None:
    """Return why a key may not act on *target_workspace_id*, else ``None``.

    ``ApiKey.workspace_ids`` fences a key to an explicit set of workspaces. An
    empty/absent tuple means "no fence" and is always allowed. A fenced key with
    **no** resolvable target workspace is denied as well: without a target there
    is nothing to check the fence against, and the tenant-wide fallback would
    hand the key exactly the workspaces it was fenced out of. Fail closed.

    This is the single implementation used by both transports
    (``mcp_server.tool_registry._check_workspace_fence`` delegates here), so the
    fence cannot drift between REST and MCP.
    """
    allowed = tuple(allowed_workspace_ids or ())
    if not allowed:
        return None
    if target_workspace_id is not None and str(target_workspace_id) in allowed:
        return None
    return (
        "This API key is restricted to specific workspaces and may not be used "
        "for this call. Target the workspace the key was issued for, or use a "
        "key without a workspace restriction."
    )


def _fence_workspace_uuids(auth_context: AuthContext) -> tuple[UUID, ...]:
    """Return the key's fence as UUIDs, dropping malformed entries.

    ``ApiKey.workspace_ids`` is validated on write, so a malformed entry can
    only come from a drifted row; dropping it keeps the fence fail-closed
    (the workspace is simply not visible) instead of raising inside a
    permission check.
    """
    parsed: list[UUID] = []
    for value in getattr(auth_context, "api_key_workspace_ids", ()) or ():
        try:
            parsed.append(UUID(str(value)))
        except (TypeError, ValueError):
            logger.warning(
                "Ignoring malformed API-key fence workspace id %r for user=%s",
                value,
                auth_context.user_id,
            )
    return tuple(parsed)


def fenced_visible_workspace_ids(auth_context: AuthContext) -> tuple[UUID, ...]:
    """Return the workspaces a fenced key may see, in fence order.

    Intersection of three sets (E1.1):

    1. ``auth_context.api_key_workspace_ids`` — the key's own fence;
    2. the workspaces of the caller's tenant (the tenant-scoped default manager
       drops foreign UUIDs, so a fence entry can never leak a foreign
       workspace);
    3. the workspaces where the key **owner** holds a non-suspended role
       (one ``UserRole`` query over the fence). A tenant-admin owner is
       elevated exactly like :func:`_has_workspace_authority`: the role
       condition drops, so every in-tenant fence workspace stays visible.

    Only valid for a fenced key: an unfenced context has no fence to intersect
    and would silently return an empty tuple, which a caller could mistake for
    "sees nothing". The assertion makes that programming error loud.
    """
    raw = tuple(getattr(auth_context, "api_key_workspace_ids", ()) or ())
    assert raw, (
        "fenced_visible_workspace_ids() requires a fenced API-key context "
        "(api_key_workspace_ids is empty)"
    )

    allowed = _fence_workspace_uuids(auth_context)
    if not allowed:
        return ()

    from persistence.models import Workspace  # local import avoids circular dep

    tenant_workspace_ids = set(
        Workspace.objects.filter(id__in=allowed).values_list("id", flat=True)
    )
    if not tenant_workspace_ids:
        return ()
    if _is_tenant_admin(auth_context):
        return tuple(ws for ws in allowed if ws in tenant_workspace_ids)

    from .models import UserRole

    member_workspace_ids = set(
        UserRole.objects.filter(
            user_id=auth_context.user_id,
            workspace_id__in=tenant_workspace_ids,
            suspended_at__isnull=True,
        ).values_list("workspace_id", flat=True)
    )
    return tuple(ws for ws in allowed if ws in member_workspace_ids)


def fenced_collection_roles(auth_context: AuthContext) -> tuple[str, ...]:
    """Return the union of the key owner's roles over the visible fence set.

    Used by the filtered ``list`` path (E1.2) instead of
    ``auth_context.active_roles``: a workspace-less request builds the context
    with ``active_roles=()`` for a fenced key (see
    ``TenantContextService.build_auth_context``), so the collection's RBAC
    decision must be derived from the workspaces the key may actually see.

    A tenant-admin owner keeps the documented elevation and is treated as
    ``admin`` — otherwise the visible set from
    :func:`fenced_visible_workspace_ids` would be non-empty while every list
    was denied. The elevation is unconditional (ADR-013 review B1-1): a
    tenant-admin who *also* holds a lower role in a fence workspace (e.g.
    ``viewer``) would otherwise be decided with that role alone. Adding
    ``admin`` on top cannot widen the fence — the visible set is already
    intersected with it, and this set only feeds ``decide_access``.
    """
    visible = fenced_visible_workspace_ids(auth_context)
    if not visible:
        return ()

    from .models import ROLE_ADMIN, UserRole

    roles = set(
        UserRole.objects.filter(
            user_id=auth_context.user_id,
            workspace_id__in=visible,
            suspended_at__isnull=True,
        ).values_list("role", flat=True)
    )
    if _is_tenant_admin(auth_context):
        roles.add(ROLE_ADMIN)
    return tuple(sorted(roles))


def is_fence_filtered_list(view: Any) -> bool:
    """Return whether *view* filters a fenced key's collection list.

    Only an explicit ``api_key_fence_mode = API_KEY_FENCE_FILTER`` on a real
    ``list`` action opts in. Every other action keeps the fail-closed fence
    denial.
    """
    return (
        getattr(view, "api_key_fence_mode", None) == API_KEY_FENCE_FILTER
        and getattr(view, "action", None) == "list"
    )


def api_key_fence_precheck(
    request: Any, view: Any, auth_context: AuthContext
) -> str | None:
    """Run the API-key workspace fence *before* the RBAC matrix.

    Returns ``None`` when the call may proceed, else the fence denial text.
    Unfenced keys and the documented rollback switch are untouched. A filtered
    list is allowed through: it cannot name a target workspace, and its result
    is narrowed by the service instead (``WorkspaceService.list_workspaces``).
    """
    if not getattr(auth_context, "api_key_workspace_ids", ()):
        return None
    if not _api_key_fence_enabled():
        return None
    if is_fence_filtered_list(view):
        return None
    return workspace_fence_denial(
        auth_context.api_key_workspace_ids,
        resolve_target_workspace_id(request, view),
    )


def fence_filtered_list_decision(
    auth_context: AuthContext,
) -> tuple[tuple[str, ...], str | None]:
    """Return ``(roles, denial)`` for a fence-filtered collection list.

    A fenced key's list names no target workspace, so the workspace fence has
    nothing to check and the service narrows the result instead (E1.2/E1.3).
    The RBAC decision still has to be made — with the roles the key owner holds
    **inside the fence** (:func:`fenced_collection_roles`), because the
    workspace-less context deliberately carries an empty role tuple (E2.1).

    This is the one shared verdict for that decision (issue #1444). It used to
    exist twice: REST exempted the list from the fence precheck only and still
    ran the matrix on the fence-scoped roles, while the MCP dispatcher treated
    an opted-in list as exempt from *both* gates and answered 200 with an empty
    result. The same key therefore got a 403 from ``GET /api/v1/workspaces/``
    and a 200 from MCP ``workspace.list``.

    Returns:
        ``(roles, denial)`` — ``roles`` is the tuple the decision was made with
        and ``denial`` is ``None`` when the caller may list. REST keeps
        evaluating the matrix (and its shadow seam) with ``roles``; MCP answers
        ``denial`` directly, so the two doors also share the denial text.
    """
    # Local import: ``resource_scope`` is imported from the permission layer,
    # and ``auth_tenancy.services`` pulls in modules that import this one.
    from .services import AuthorizationService, Operation

    roles = fenced_collection_roles(auth_context)
    if AuthorizationService().decide_access(roles, Operation.READ).allow:
        return roles, None
    return roles, API_KEY_NO_OWNER_ROLE_IN_FENCE_DENIAL


def fenced_rbac_denial(
    request: Any,
    view: Any,
    auth_context: AuthContext,
    decision_reason: str,
) -> str:
    """Return the RBAC denial text for a fenced key, naming the real cause.

    The generic ``"RBAC denied: no active role permits ..."`` is misleading
    for a workspace-scoped key: an empty role set usually means the key owner
    holds no role in the target workspace (or in the whole fence), not that
    the operation is unsupported. Both the target-workspace and the
    whole-fence case get their own text; everything else keeps the generic
    wording.
    """
    if is_fence_filtered_list(view):
        return API_KEY_NO_OWNER_ROLE_IN_FENCE_DENIAL

    target_workspace_id = resolve_target_workspace_id(request, view)
    if target_workspace_id is None:
        target_workspace_id = getattr(auth_context, "workspace_id", None)
    if (
        target_workspace_id is not None
        and _workspace_in_active_tenant(target_workspace_id)
        and not _has_active_role_in_workspace(auth_context, target_workspace_id)
    ):
        return API_KEY_NO_OWNER_ROLE_IN_WORKSPACE_DENIAL.format(
            workspace_id=target_workspace_id
        )
    return f"RBAC denied: {decision_reason}"


# ---------------------------------------------------------------------------
# API-key scope at creation time (#1608)
# ---------------------------------------------------------------------------

#: Denial text for ``POST /api/v1/api-keys/`` when the requested capability
#: tier exceeds the creator's own effective rights.
API_KEY_SCOPE_EXCEEDS_CREATOR_RIGHTS_DENIAL = (
    "Access denied: the requested API-key scope '{scope}' would exceed your own "
    "permissions. That scope requires effective 'write' permission in at least "
    "one workspace the key addresses, and you hold none there. Request a key "
    "with scope '{read_only}' instead."
)


def api_key_scope_creation_denial(
    *,
    user_id: UUID,
    tenant_id: UUID,
    scope: str | None,
    workspace_ids: Iterable[str] | None = None,
) -> str | None:
    """Return why *user_id* may not mint a key of *scope*, else ``None`` (#1608).

    Creating a key is a deliberately self-service action (#716), so the RBAC
    matrix never answers "may this caller hand out a write capability?". The
    key's ``scope`` is a capability tier *above* the matrix, which meant a pure
    Viewer could mint an ADMIN-tier credential (legacy ``write`` == tier 2).
    This seam closes that by bounding the tier with the creator's own rights:

    * read-only scopes (``read``/``read_only``) are always allowed — every
      caller that reaches the endpoint already holds an active role in the
      tenant (the RBAC READ gate);
    * any scope above read-only requires effective ``write`` in **at least one
      addressed workspace**. Addressed means the key's own fence
      (``workspace_ids``) when one is given, and every workspace where the
      owner holds a role otherwise — a fence is the set of workspaces the key
      can act in, so rights outside it are irrelevant;
    * a tenant-admin (System-Admin) is allowed: the documented tenant-wide
      elevation, consistent with :func:`_has_workspace_authority`.

    ``scope=None`` is treated as ``write`` because that is what the service
    persists for a user key — without it, omitting the field would be a trivial
    way around the bound.

    The result is a denial **text**, not an exception: the REST view turns it
    into ``403 PERMISSION_DENIED`` and the service reuses it as defence in
    depth for the non-REST entry points (same pattern as the agent-key rules in
    ``ApiKeyCreateSerializer``). There is deliberately no silent downgrade — a
    narrower key than requested would hide the caller's real permission state.
    """
    from .services.authorization import (
        SCOPE_READ_ONLY,
        WRITE_SCOPE,
        Operation,
        required_scope_tier,
        scope_tier,
    )

    effective_scope = WRITE_SCOPE if scope is None else scope
    tier = scope_tier(effective_scope)
    if tier is None or tier < required_scope_tier(Operation.WRITE):
        # Unknown scope names are rejected by the request serializer (400) and
        # read-only tiers need no rights beyond the tenant membership the RBAC
        # gate already established.
        return None

    # The role lookups below are tenant-scoped queries. Routed traffic always
    # arrives with the tenant already activated (AuthTenancyAuthentication), but
    # direct service callers — management commands, tests, any future non-HTTP
    # entry point — may not. Activate *this* tenant for the check and restore
    # the caller's state, so the decision never silently reads another tenant
    # (which would deny a legitimate caller) or leaks a context afterwards.
    from persistence.middleware import clear_request_tenant, set_request_tenant
    from persistence.tenancy import TenantContext

    previous_tenant = TenantContext.get_tenant() if TenantContext.is_set() else None
    switched = previous_tenant != tenant_id
    if switched:
        set_request_tenant(tenant_id)
    try:
        denial = _api_key_scope_write_rights_denial(
            user_id=user_id,
            tenant_id=tenant_id,
            effective_scope=effective_scope,
            workspace_ids=workspace_ids,
            read_only_scope=SCOPE_READ_ONLY,
        )
    finally:
        if switched:
            if previous_tenant is None:
                clear_request_tenant()
            else:
                set_request_tenant(previous_tenant)

    return denial


def _api_key_scope_write_rights_denial(
    *,
    user_id: UUID,
    tenant_id: UUID,
    effective_scope: str,
    workspace_ids: Iterable[str] | None,
    read_only_scope: str,
) -> str | None:
    """Return the denial for a write-capable scope, else ``None`` (see above)."""
    from .services.authorization import AuthorizationService, Operation

    authz = AuthorizationService()
    if authz.is_tenant_admin(user_id=user_id, tenant_id=tenant_id):
        return None

    addressed: list[UUID] = [
        workspace_uuid
        for workspace_uuid in (
            _coerce_uuid(value) for value in (workspace_ids or ())
        )
        if workspace_uuid is not None
    ]
    if not addressed:
        addressed = authz.accessible_workspace_ids(
            user_id=user_id, tenant_id=tenant_id
        )

    for workspace_uuid in addressed:
        roles = authz.active_roles_for(user_id=user_id, workspace_id=workspace_uuid)
        if authz.decide_access(roles, Operation.WRITE).allow:
            return None

    return API_KEY_SCOPE_EXCEEDS_CREATOR_RIGHTS_DENIAL.format(
        scope=effective_scope, read_only=read_only_scope
    )


# ---------------------------------------------------------------------------
# Enforcement seam
# ---------------------------------------------------------------------------


def scope_enforcement_enabled() -> bool:
    """Return whether the DEFAULT-DENY resource-scope seam is switched on.

    The fallback is **True** (fail-closed), matching the documented default
    since ADR-013: a deployment that never configures the setting still gets
    the workspace boundary, and ``False`` is an explicit rollback window.
    The previous fallback of ``False`` silently opened the seam whenever the
    setting was absent (e.g. in a trimmed settings module or a direct-call
    context) instead of denying.
    """
    from django.conf import settings

    return bool(getattr(settings, "AUTHZ_WORKSPACE_SCOPE_ENFORCED", True))


def _api_key_fence_enabled() -> bool:
    from django.conf import settings

    return bool(
        getattr(settings, "AUTHZ_API_KEY_WORKSPACE_FENCE_ENFORCED", True)
    )


def _has_active_role_in_workspace(auth_context: AuthContext, workspace_id: UUID) -> bool:
    """Return whether the caller holds any non-suspended role in *workspace_id*.

    Three cases, aligned with how the auth layer builds the context:

    * The context is scoped to exactly this workspace — reuse its already
      workspace-filtered roles (no second query). Real object routes always land
      here: ``AuthTenancyAuthentication`` derives the workspace from the object
      when the URL names none (ADR-011/SEC-02).
    * The context is scoped to a *different* workspace — the client named one
      workspace while the object lives in another. That is the cross-workspace
      escalation case, so a real membership lookup in the object's workspace is
      required (a scoped role in one workspace must not authorise another).
    * The context is not workspace-scoped at all (``workspace_id`` is ``None``).
      This is the boundary/direct-call shape (a caller that bypassed
      ``AuthTenancyAuthentication`` and supplied roles directly) and the
      pre-ADR behaviour for it: trust the context's roles. For routed traffic
      this is unreachable whenever a target object resolves, because the auth
      layer scopes ``workspace_id`` to that same object workspace before the
      permission layer runs.

    Any membership lookup failure is fail-closed.
    """
    if auth_context.workspace_id is None:
        return bool(auth_context.active_roles)
    if auth_context.workspace_id == workspace_id:
        return bool(auth_context.active_roles)
    try:
        from .services import AuthorizationService

        roles = AuthorizationService().active_roles_for(
            user_id=auth_context.user_id, workspace_id=workspace_id
        )
    except Exception:  # noqa: BLE001 — fail closed on any resolution error
        logger.debug(
            "Workspace membership lookup failed for user=%s workspace=%s",
            auth_context.user_id,
            workspace_id,
        )
        return False
    return bool(roles)


def _is_tenant_admin(auth_context: AuthContext) -> bool:
    """Return whether the caller holds an active tenant-admin role.

    Fail-closed: any lookup error denies. Used only to preserve the documented
    System-Admin elevation on routes that deliberately declare no RBAC operation
    (ADR-013 review CODE-1).
    """
    tenant_id = getattr(auth_context, "tenant_id", None)
    if tenant_id is None:
        return False
    try:
        from .services import AuthorizationService

        return AuthorizationService().is_tenant_admin(
            user_id=auth_context.user_id, tenant_id=tenant_id
        )
    except Exception:  # noqa: BLE001 — fail closed on any resolution error
        logger.debug(
            "Tenant-admin lookup failed for user=%s", auth_context.user_id
        )
        return False


def _has_workspace_authority(auth_context: AuthContext, workspace_id: UUID) -> bool:
    """Return whether the caller may act on *workspace_id*.

    Authority is a workspace role **or** tenant-admin (System-Admin) elevation.
    The elevation branch keeps the documented ``required_operation=None`` routes
    (workspace members, banner, memory settings) working now that the central
    membership check is restored: a System-Admin holds no workspace-level
    ``UserRole`` but is the tenant's legitimate override. Every other caller
    without a role is denied (ADR-013 review CODE-1).
    """
    if _has_active_role_in_workspace(auth_context, workspace_id):
        return True
    return _is_tenant_admin(auth_context)


def _is_collection_action(view: Any) -> bool:
    """Return whether *view* is a DRF ``list``/``create`` collection action.

    Both the action name **and** DRF's ``detail`` flag are required: a view could
    declare an action literally named ``create`` while still being a detail
    route, and only ``detail is False`` marks a real collection route (ADR-013
    review CODE-4). Plain ``APIView`` instances carry neither attribute and so
    never touch a collection: the ``getattr(..., True)`` default keeps them out.
    """
    if getattr(view, "detail", True) is not False:
        return False
    return getattr(view, "action", None) in ("list", "create")


def _workspace_in_active_tenant(workspace_id: UUID) -> bool:
    """Return whether *workspace_id* exists in the caller's active tenant.

    Distinguishes "same tenant, no role" (403) from "another tenant" (404): the
    tenant-scoped ``Workspace`` manager reports a foreign workspace as absent, so
    a foreign object never produces a 403 that would leak its existence.

    Fail-closed: a resolution error counts as "in tenant" so the membership gate
    still decides (deny unless a real role is found), matching
    :func:`_has_active_role_in_workspace`. The error is logged as a warning so it
    is not silent (ADR-013 review CODE-2). The existence check itself is shared
    with authentication via :func:`auth_tenancy.workspace_scope.workspace_exists`
    (ADR-013 review CODE-3).
    """
    try:
        return workspace_exists(workspace_id)
    except Exception as exc:  # noqa: BLE001 — split below, fail closed by default
        # No active tenant is the boundary/direct-call shape (a caller that
        # bypassed AuthTenancyAuthentication): there is nothing to scope against,
        # so defer to the tenant-scoped view as the "not in this tenant" result
        # rather than 403 (mirrors the pre-existing behaviour and keeps a
        # hand-built AuthContext usable in permission-layer unit tests).
        from persistence.tenancy import TenantContextNotSetError

        if isinstance(exc, TenantContextNotSetError):
            return False
        logger.warning(
            "Workspace existence check failed for workspace=%s; failing closed",
            workspace_id,
        )
        return True


def _enforce_collection_scope(
    view: Any, auth_context: AuthContext, target_workspace_id: UUID | None
) -> str | None:
    """Enforce workspace authority for a DRF collection ``list``/``create``.

    ``list`` carries no single target object. When a workspace is named it is the
    authorization target and a caller without a role there is denied; when none
    is named the endpoint's own filter/validation applies, so the seam does not
    blanket-deny.

    ``create`` must resolve a target workspace when one is named (URL/query/body,
    content-type independent): a caller without a role in it is denied. When no
    target resolves the endpoint's serializer or service owns the guard (it
    requires a workspace or derives it from the parent entity and enforces
    membership), documented per view in the ADR; the seam never invents a role
    from the tenant-wide union.
    """
    action = getattr(view, "action", None)
    if action == "list" and target_workspace_id is None:
        return None

    if target_workspace_id is None:
        # create without a resolvable target: view/service guard, see ADR-013.
        return None

    if not _workspace_in_active_tenant(target_workspace_id):
        # Names a workspace outside the caller's tenant: never deny here, the
        # tenant-scoped view answers 404/400 (no cross-tenant existence leak).
        return None
    if not _has_workspace_authority(auth_context, target_workspace_id):
        return WORKSPACE_MEMBERSHIP_DENIAL
    return None


def enforce_request_scope(
    request: Any, view: Any, auth_context: AuthContext | None
) -> str | None:
    """Return a denial reason for the request, or ``None`` when it may proceed.

    Two independent gates, in order:

    1. **API-key workspace fence** (SEC-03) — active for any key carrying a
       non-empty ``workspace_ids``; unaffected for unfenced keys. A collection
       ``list`` that opted into ``API_KEY_FENCE_FILTER`` (E1.2) is exempt here:
       it names no target workspace and the service narrows its result to
       :func:`fenced_visible_workspace_ids` instead.
    2. **Resource-scope default-deny** (SEC-02/ADR-013) — only when
       ``AUTHZ_WORKSPACE_SCOPE_ENFORCED`` is on. Unclassified view classes are
       denied; workspace-scoped *object* routes are denied when the object
       resolves in the caller's tenant and the caller holds no role there;
       collection routes (list/create) are fenced against a named target but
       never blanket-denied when none is named.

    The caller (`RbacPermission` / `HasOperationPermission`) raises
    ``PermissionDenied`` (403) on a non-``None`` result.
    """
    if auth_context is None:
        return None

    # Nothing to do (and no DB lookup) for an unfenced key with enforcement off:
    # the common case must stay behaviour- and cost-neutral.
    fence_applies = _api_key_fence_enabled() and bool(
        getattr(auth_context, "api_key_workspace_ids", ())
    )
    scope_applies = scope_enforcement_enabled()
    if not fence_applies and not scope_applies:
        return None

    classification = classify_view(view)
    owning_workspace_id, target_workspace_id = _resolve_target_workspaces(
        request, view, classification
    )

    if fence_applies and not is_fence_filtered_list(view):
        # E1.2: an opted-in collection list is filtered by the service instead
        # of denied here — it names no single target workspace.
        fence_denial = workspace_fence_denial(
            auth_context.api_key_workspace_ids,
            target_workspace_id,
        )
        if fence_denial is not None:
            return fence_denial

    if not scope_applies:
        return None

    if classification is None:
        return UNCLASSIFIED_DENIAL
    if classification.scope is not ResourceScope.WORKSPACE:
        return None

    # Collection routes name no single target object (ADR-013). They are still
    # fenced against a *named* target workspace (see the helper) but never
    # blanket-denied when none is named. A create that names two different
    # workspaces (URL/query vs. body) is rejected outright: without this the
    # query value scoped the caller's roles while the body value was persisted,
    # allowing a same-tenant write into a workspace without a role (SEC-02
    # review residual). Fail closed rather than pick a winner.
    if _is_collection_action(view):
        if (
            getattr(view, "action", None) == "create"
            and resolve_create_workspace_mismatch(request)
        ):
            return WORKSPACE_TARGET_MISMATCH_DENIAL
        return _enforce_collection_scope(view, auth_context, target_workspace_id)

    # Object/mutation route: authority follows the target object.
    if classification.entity_key is not None:
        if owning_workspace_id is None:
            # No object row in this tenant (missing, malformed id, or another
            # tenant's object): never deny here. The tenant-scoped view answers
            # 404/400, so a foreign object stays indistinguishable from a
            # missing one (ADR-013 404-vs-403 rule, no cross-tenant leak).
            return None
        if not _workspace_in_active_tenant(owning_workspace_id):
            return None
        if not _has_active_role_in_workspace(auth_context, owning_workspace_id):
            return WORKSPACE_MEMBERSHIP_DENIAL
        return None

    # No object resolution available: a workspace-scoped action that lives on the
    # request workspace (import/export, workspace members, ...). It must name one
    # AND the caller must hold authority there — the central membership check
    # (workspace role or System-Admin elevation) is restored here as defence in
    # depth (ADR-013 review CODE-1). A registered ``handler_guard`` marks the few
    # routes whose service owns a deliberate elevation/bootstrap branch and is
    # deferred to; without a named workspace the answer stays fail-closed
    # (ADR-011 decision point 3).
    if target_workspace_id is None:
        return WORKSPACE_UNRESOLVABLE_DENIAL
    if classification.handler_guard:
        return None
    if not _workspace_in_active_tenant(target_workspace_id):
        return None
    if not _has_workspace_authority(auth_context, target_workspace_id):
        return WORKSPACE_MEMBERSHIP_DENIAL
    return None
