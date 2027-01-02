"""
ARCH-L1-002 RestApiAdapter — URL routing (COMP-RA-001 + COMP-RA-005).

leaf_id : COMP-RA-001 (router wiring)
req_id  : REQ-L2-RA-001 (CRUD endpoints), REQ-L2-RA-002 (OpenAPI schema)
          REQ-L3-RA001-001 (CRUD routing for all 7 entities)

Registers:
  /api/v1/artifacts/          ArtifactViewSet
  /api/v1/requirements/       RequirementViewSet
  /api/v1/architecture/       ArchitectureElementViewSet
  /api/v1/test-cases/         TestCaseViewSet (canonical kebab-case, #1177)
  /api/v1/testcases/          TestCaseViewSet (legacy un-hyphenated alias, #1177)
  /api/v1/tracelinks/         TraceLinkViewSet (legacy path, kept for compat)
  /api/v1/trace-links/        TraceLinkViewSet (kebab-case alias, fix #233)
  /api/v1/reviews/            pending-review queue collection root (#1177, #1089)
  /api/v1/reviews/pending/    pending-review queue (flat, ?workspace_id=)
  /api/v1/baselines/          BaselineViewSet  (preset-gated)
  /api/v1/workspaces/{id}/baselines/  BaselineViewSet list/create, workspace-scoped (issue #49)
  /api/v1/workflows/          WorkflowDefinitionViewSet
  /api/v1/workspaces/         WorkspaceViewSet (list + retrieve, REQ-L1-017)
  /api/v1/adrs/               AdrViewSet (REQ-L1-029)
  /api/v1/adrs/derive-from-decision/  AdrViewSet.derive_from_decision (#1358 REST parity)
  /api/v1/risks/              RiskViewSet (REQ-L1-029)
  /api/v1/documents/          DocumentViewSet (Plan F F2-T5, ADR-026)
  /api/v1/test-plans/         TestPlanViewSet (issue #2329, ISTQB CTAL-TM)
  /api/v1/milestones/         MilestoneViewSet (Plan B B6-T2, #879)
  /api/v1/work-items/         WorkItemViewSet (Plan F F3-T5, #1374)
  /api/v1/architecture/{pk}/derive-risks/  ArchitectureElementViewSet.derive_risks (#1358)
  /api/v1/glossary/derive/    GlossaryTermViewSet.derive (#1358 REST parity)
  /api/v1/goals/               GoalViewSet (REQ-L2-TE-020)
  /api/v1/main-goals/          MainGoalViewSet (REQ-L2-TE-020)
  /api/v1/issues/             IssueViewSet (REQ-L1-029)
  /api/v1/admin/backups/      BackupListCreateView (REQ-L1-046)
  /api/v1/admin/restore/      AdminRestoreView   (REQ-L1-046)
  /api/v1/admin/health/       SystemHealthView   (system health dashboard)
  /api/v1/users/me/preferences/ UserPreferenceView (REQ-L1-027)
  /api/v1/users/me/display-preferences/ DisplayPreferenceView (Issue #1096)

Schema endpoints (served at project-level via drf-spectacular):
  /api/v1/schema/             SpectacularAPIView
  /api/v1/schema/swagger-ui/  SpectacularSwaggerView

Reference: docs/se/L1/Gesamtsystem/L2/RestApiAdapterSystem/
  L2_RestApiAdapterSystem_Architecture.md
"""
from __future__ import annotations

from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework.routers import DefaultRouter

from admin_ops.banner_rest import GlobalBannerView, PublicLoginBannerView, WorkspaceBannerView
from admin_ops.artifact_vector_rest import (
    SystemArtifactVectorReconcileView,
    SystemArtifactVectorSettingsResetView,
    SystemArtifactVectorSettingsView,
)
from admin_ops.embedding_rest import (
    EmbeddingAlignView,
    EmbeddingReembedView,
    EmbeddingStatusView,
)
from admin_ops.health_rest import SystemHealthView
from admin_ops.rate_limit_rest import GlobalRateLimitsView, RateLimitsView
from admin_ops.rest import AdminRestoreView, BackupListCreateView
from admin_ops.theme_rest import (
    TenantThemeDefaultView,
    ThemePaletteDetailView,
    ThemePaletteExportView,
    ThemePaletteListView,
    UserThemePreferenceView,
)
from auth_tenancy.rest_item_permission import ItemPermissionViewSet
from auth_tenancy.rest_workspace_members import (
    WorkspaceMemberRoleTransitionView,
    WorkspaceMembersView,
)
from baseline.urls import urlpatterns as baseline_urlpatterns
from memory.memory_rest import (
    ArtifactMemoryDigestView,
    ArtifactMemoryView,
    HonchoWebhookView,
    MemoryEntryDetailView,
    MemoryProviderWebhookView,
    MemoryEntryPromoteView,
    MemorySelfServiceSettingsView,
    MemorySelfServiceView,
    SystemMemoryDerivationHealthView,
    SystemMemoryDerivationRetryView,
    SystemMemoryEntriesExportView,
    SystemMemoryEntriesListView,
    SystemMemoryProjectionView,
    SystemMemorySettingsResetView,
    SystemMemorySettingsView,
    SystemMemoryWorkspaceDeleteView,
    SystemMemoryWorkspaceOverviewView,
    WorkspaceMemoryAskView,
    WorkspaceMemoryEvidenceAskView,
    WorkspaceMemoryWorkspaceSummariesView,
    WorkspaceMemoryDigestView,
    WorkspaceMemoryEntriesView,
    WorkspaceMemorySearchView,
    WorkspaceMemorySessionSummariesView,
    WorkspaceMemorySettingsView,
)
from rest_api.api_key_views import ApiKeyViewSet
from rest_api.summary_views import (
    ArtifactSummaryView,
    WorkspaceSummaryDetailView,
    WorkspaceSummaryListView,
    WorkspaceSummaryRefreshView,
)
from rest_api.reaction_rule_views import (
    ReactionRuleCapabilitiesView,
    ReactionRuleCollectionView,
    ReactionRuleDetailView,
    ReactionRuleDryRunView,
    ReactionRuleJobCancelView,
    ReactionRuleJobRetryView,
    ReactionRuleJobsListView,
    ReactionRuleLogView,
    ReactionRuleRecomputeView,
    ReactionRuleValidateView,
)
from rest_api.release_views import (
    ElementReleaseImpactView,
    ElementReleaseStatusView,
    ElementReleaseView,
    RequirementReleaseView,
)
from rest_api.architecture_decompose_views import (
    WorkspaceArchitectureDecomposeCommitView,
    WorkspaceArchitectureDecomposeView,
)
from rest_api.attribute_catalog_views import (
    AttributeCatalogAddToDefinitionView,
    AttributeCatalogDeprecateView,
    AttributeCatalogDetailView,
    AttributeCatalogExportView,
    AttributeCatalogImportView,
    AttributeCatalogListView,
    AttributeCatalogSearchView,
)
from rest_api.attribute_definition_views import (
    AttributeDefaultsDetailView,
    AttributeDefaultsExportView,
    AttributeDefaultsImportView,
    AttributeDefaultsListView,
    AttributeDefaultsReorderView,
    AttributeUsageView,
    WorkspaceAttributeDefinitionExportView,
    WorkspaceAttributeDefinitionImportView,
    WorkspaceAttributeDefinitionReorderView,
    WorkspaceAttributeDefinitionResetView,
    WorkspaceAttributeDefinitionView,
)
from rest_api.attribute_migration_views import (
    AttributeMigrationApplyView,
    AttributeMigrationPlanView,
    AttributeMigrationRollbackView,
    AttributeMigrationRunDetailView,
    AttributeMigrationRunListView,
)
from rest_api.audit_views import (
    AuditRuleCatalogView,
    WorkspaceAuditAiReviewView,
    WorkspaceAuditRemediateView,
    WorkspaceAuditView,
    WorkspaceAuditWaiverView,
)
from rest_api.auth_views import (
    LoginMfaView,
    LoginView,
    LogoutView,
    MeView,
    PasswordChangeView,
    RefreshView,
)
from rest_api.collaboration_views import (
    ArtifactCommentsView,
    CommentViewSet,
    NotificationViewSet,
)
from rest_api.create_form_config_views import (
    CreateFormConfigGlobalView,
    CreateFormConfigUserView,
    CreateFormConfigWorkspaceView,
)
from rest_api.diagram_canvas_views import (
    CanvasStrokeView,
    MermaidPreviewView,
    MermaidSourceView,
)
from rest_api.diagram_views import DiagramViewSet
from rest_api.display_preference_views import DisplayPreferenceView
from rest_api.global_default_views import (
    EnforcementFlipView,
    EnforcementStatusView,
    GlobalPermissionDefinitionView,
    GlobalWorkflowDefinitionDetailView,
    GlobalWorkflowDefinitionListView,
    GlobalWorkflowInitializeView,
    GlobalWorkflowStateDetailView,
    GlobalWorkflowStatesView,
    GlobalWorkflowTransitionDetailView,
    GlobalWorkflowTransitionsView,
    PermissionMismatchListView,
    WorkspacePermissionDefinitionView,
    WorkspacePermissionResetView,
)
from rest_api.icd_views import IcdViewSet
from rest_api.interview_views import InterviewViewSet
from rest_api.link_type_views import (
    LinkTypeDefaultsDetailView,
    LinkTypeDefaultsListView,
    WorkspaceLinkTypeDetailView,
    WorkspaceLinkTypeListView,
    WorkspaceLinkTypeResetView,
)
from rest_api.metrics_views import MetricsViewSet
from rest_api.mfa_views import (
    MfaConfirmView,
    MfaDisableView,
    MfaEnrollView,
    MfaRecoveryCodesRegenerateView,
    MfaStatusView,
)
from rest_api.notification_preference_views import NotificationPreferenceView
from rest_api.preference_value_views import (
    GlobalPreferenceLevelView,
    PreferenceRegistryView,
    UserEffectivePreferenceView,
    UserPreferenceLevelView,
    WorkspaceEffectivePreferenceView,
    WorkspacePreferenceLevelView,
)
from rest_api.preference_views import UserPreferenceView
from rest_api.prompt_validation_views import (
    PromptTemplateSlotRenderPreviewView,
    PromptTemplateSlotReviewView,
    PromptTemplateSlotValidateView,
)
from rest_api.prompt_source_views import (
    PromptSourceDetailView,
    PromptSourceLibraryBodyView,
    PromptSourceLibraryImportView,
    PromptSourceLibraryView,
    PromptSourceListView,
    PromptSourceTestView,
)
from rest_api.prompt_variable_views import (
    PromptVariableDetailView,
    PromptVariableListView,
)
from rest_api.quality_views import QualityAssessView, QualityHistoryView

from rest_api.observability_views import (
    ArtifactContextView,
    WorkspaceContextGraphEdgesView,
    WorkspaceObservabilitySummaryView,
)
from rest_api.review_views import (
    ReviewsPendingAliasView,
    ReviewsPendingView,
    WorkspaceReviewsPendingView,
)
from rest_api.settings_views import (
    ContextGraphRebuildView,
    ContextGraphSettingsView,
    LlmSettingsView,
    PromptTemplateResetView,
    PromptTemplateSlotDetailView,
    PromptTemplateSlotListView,
    PromptTemplateView,
    ReviewPolicyView,
)
from rest_api.saved_view_views import (
    SavedViewApplyView,
    SavedViewCollectionView,
    SavedViewDetailView,
    UserTableViewStateView,
)
from rest_api.suggestion_views import (
    SuggestionAcceptView,
    SuggestionCaptureView,
    SuggestionListView,
    SuggestionRejectView,
)
from rest_api.filter_views import (
    FilterCapabilitiesView,
    FilterDialectsView,
    FilterValidateView,
)
from rest_api.traceability_suggest_views import (
    TraceabilitySuggestLinksStatusView,
    WorkspaceTraceabilitySuggestLinksView,
)
from rest_api.tree_display_config_views import (
    TreeDisplayConfigGlobalView,
    TreeDisplayConfigUserView,
    TreeDisplayConfigWorkspaceView,
)
from rest_api.user_management_views import UserViewSet
from rest_api.table_views import TableQueryView
from rest_api.views import (
    AdrViewSet,
    AllocationListView,
    ArchitectureElementViewSet,
    ArtifactBulkTransitionView,
    ArtifactBulkUpdateView,
    ArtifactViewSet,
    AttributeSchemaView,
    BaselineViewSet,
    BundleCompressionStatusView,
    ChangeRequestViewSet,
    ConsistencyStatusView,
    CsvExportView,
    GenericEntityExportView,
    SnapshotExportView,
    SnapshotImportView,
    SnapshotImportStatusView,
    ZipSnapshotExportDownloadView,
    ZipSnapshotExportStartView,
    ZipSnapshotExportStatusView,
    CsvImportView,
    DocumentViewSet,
    GlossaryTermViewSet,
    GoalViewSet,
    GroupViewSet,
    IssueViewSet,
    MainGoalViewSet,
    MilestoneViewSet,
    ReqifExportView,
    ReqifImportView,
    RequirementHistoryView,
    RequirementViewSet,
    RiskViewSet,
    TestPlanViewSet,
    SearchViewSet,
    StakeholderNeedViewSet,
    TestCaseViewSet,
    TestRunViewSet,
    TraceabilityViewSet,
    TraceLinkViewSet,
    WorkflowDefinitionViewSet,
    WorkItemViewSet,
    WorkspaceViewSet,
)

# ---------------------------------------------------------------------------
# DRF DefaultRouter — registers all 7 entity ViewSets (REQ-L3-RA001-001)
# ---------------------------------------------------------------------------

router = DefaultRouter(trailing_slash=True)
router.register(r"artifacts", ArtifactViewSet, basename="artifact")
router.register(r"requirements", RequirementViewSet, basename="requirement")
router.register(r"needs", StakeholderNeedViewSet, basename="need")
router.register(r"architecture", ArchitectureElementViewSet, basename="architecture")
router.register(r"testcases", TestCaseViewSet, basename="testcase")
# fix #1177 (B4): kebab-case is the canonical multi-word spelling (see the
# trace-links alias below and main-goals/change-requests/test-runs). Register
# the canonical "test-cases" too; "testcases" stays for backward compatibility
# (frontend/src/api/testcases.ts and the rest of the legacy spellings).
router.register(r"test-cases", TestCaseViewSet, basename="test-case")
router.register(r"tracelinks", TraceLinkViewSet, basename="tracelink")
# fix #233: "tracelinks" predates the kebab-case convention used by every
# other multi-word route (main-goals, change-requests, test-runs, ...) and
# POST /api/v1/trace-links/ 404ed with an HTML page instead of a JSON error.
# Register the same ViewSet under the conventional path too; "tracelinks" is
# kept for backward compatibility (frontend/src/api/tracelinks.ts and docs
# reference it extensively).
router.register(r"trace-links", TraceLinkViewSet, basename="trace-link")
router.register(r"groups", GroupViewSet, basename="group")
router.register(r"traceability", TraceabilityViewSet, basename="traceability")
router.register(r"baselines", BaselineViewSet, basename="baseline")
router.register(r"workflows", WorkflowDefinitionViewSet, basename="workflow")
router.register(r"workspaces", WorkspaceViewSet, basename="workspace")
router.register(r"adrs", AdrViewSet, basename="adr")
router.register(r"risks", RiskViewSet, basename="risk")
# Issue #2329: the TestPlan test-strategy artifact (ISTQB CTAL-TM).
router.register(r"test-plans", TestPlanViewSet, basename="test-plan")
# Plan F F2-T5 (PR-F18a): the Document artifact REST surface (ADR-026).
router.register(r"documents", DocumentViewSet, basename="document")
# Plan B B6-T2 (#879): planned review milestones (no Artifact backing).
router.register(r"milestones", MilestoneViewSet, basename="milestone")
# Plan F F3-T5 (PR-F24b): the WorkItem artifact REST surface (#1374).
router.register(r"work-items", WorkItemViewSet, basename="work-item")
router.register(r"goals", GoalViewSet, basename="goal")
router.register(r"main-goals", MainGoalViewSet, basename="main-goal")
# #1177 alias: the un-hyphenated legacy spelling stays reachable alongside the
# canonical "main-goals" so no existing client breaks.
router.register(r"maingoals", MainGoalViewSet, basename="maingoal")
router.register(r"issues", IssueViewSet, basename="issue")
router.register(r"change-requests", ChangeRequestViewSet, basename="change-request")
# #1177 alias: canonical "change-requests" plus the legacy un-hyphenated form.
router.register(r"changerequests", ChangeRequestViewSet, basename="changerequest")
router.register(r"test-runs", TestRunViewSet, basename="test-run")
# #1177 alias: canonical "test-runs" plus the legacy un-hyphenated form.
router.register(r"testruns", TestRunViewSet, basename="testrun")
router.register(r"search", SearchViewSet, basename="search")
router.register(r"api-keys", ApiKeyViewSet, basename="api-key")
router.register(r"diagrams", DiagramViewSet, basename="diagram")
router.register(r"icds", IcdViewSet, basename="icd")
router.register(r"metrics", MetricsViewSet, basename="metrics")
router.register(r"glossary", GlossaryTermViewSet, basename="glossary")
router.register(r"interviews", InterviewViewSet, basename="interview")
# Comments (Menschen-im-System spec §4) — detail actions resolve/ and the
# default destroy; list/create hang off the artifact-nested route below.
router.register(r"comments", CommentViewSet, basename="comment")
# Notifications (Menschen-im-System spec §5) — the caller's own feed; no MCP
# counterpart by design.
router.register(r"notifications", NotificationViewSet, basename="notification")

# ---------------------------------------------------------------------------
# URL patterns
# /api/v1/ is the mount point (defined in reqogniloom/urls.py)
# Schema endpoints bypass auth (REQ-L3-RA005-001 AC, REQ-L3-RA003-001 AC)
# ---------------------------------------------------------------------------

urlpatterns = [
    # Password login (REQ-L1-010) — public token exchange + authenticated bootstrap.
    # auth/login/ is PUBLIC (AllowAny, no auth); auth/me/ is authenticated via the httpOnly access cookie.
    path("auth/login/", LoginView.as_view(), name="api-v1-auth-login"),
    # Second step of the two-step login (#1308, WP E3.4) — public, same
    # throttles as `auth/login/`; exchanges the signed challenge + TOTP/recovery
    # code for the session cookies.
    path(
        "auth/login/mfa/",
        LoginMfaView.as_view(),
        name="api-v1-auth-login-mfa",
    ),
    # Logout (REQ-052) — clears the httpOnly access cookie; requires auth + CSRF.
    path("auth/logout/", LogoutView.as_view(), name="api-v1-auth-logout"),
    # Self-service password change (#1739) — verifies the current password,
    # applies the configured validators to the new one, and revokes every other
    # refresh family. The calling session stays valid.
    path(
        "auth/password/change/",
        PasswordChangeView.as_view(),
        name="api-v1-auth-password-change",
    ),
    # Second-factor management (#1308, Plan E / WP E3.6) — self-scoped to the
    # calling account. Writes are interactive-session only (an API key gets 403
    # MFA_REQUIRES_INTERACTIVE_SESSION); enroll/confirm also accept the signed
    # purpose=enroll challenge via the X-MFA-Challenge header.
    path(
        "auth/mfa/status/",
        MfaStatusView.as_view(),
        name="api-v1-auth-mfa-status",
    ),
    path(
        "auth/mfa/totp/enroll/",
        MfaEnrollView.as_view(),
        name="api-v1-auth-mfa-enroll",
    ),
    path(
        "auth/mfa/totp/confirm/",
        MfaConfirmView.as_view(),
        name="api-v1-auth-mfa-confirm",
    ),
    path(
        "auth/mfa/recovery-codes/regenerate/",
        MfaRecoveryCodesRegenerateView.as_view(),
        name="api-v1-auth-mfa-recovery-codes-regenerate",
    ),
    path(
        "auth/mfa/disable/",
        MfaDisableView.as_view(),
        name="api-v1-auth-mfa-disable",
    ),
    # Silent token refresh (GitHub #135) — public, identity via the refresh
    # cookie only; mints a new access cookie so a mid-session expiry does not
    # hard-log the user out.
    path("auth/refresh/", RefreshView.as_view(), name="api-v1-auth-refresh"),
    path("auth/me/", MeView.as_view(), name="api-v1-auth-me"),
    # System & Workspace Banners — public login-page banner (unauthenticated).
    path(
        "public/banners/login/",
        PublicLoginBannerView.as_view(),
        name="public-banner-login",
    ),
    # Baseline scope-preview + other custom baseline views (REQ-011) — must precede
    # router.urls to avoid being swallowed by the router's baselines/<pk>/ pattern.
    path("baselines/", include(baseline_urlpatterns)),
    # Requirement audit-trail (REQ-L0-011) — must precede router.urls to avoid
    # being swallowed by the router's requirements/<pk>/ catch-all pattern.
    path(
        "requirements/<uuid:pk>/history/",
        RequirementHistoryView.as_view(),
        name="requirement-history",
    ),
    # CSV bulk import (REQ-L0-013, REQ-L2-AS-014) — workspace-scoped.
    path(
        "workspaces/<uuid:pk>/import/csv/",
        CsvImportView.as_view(),
        name="workspace-csv-import",
    ),
    # CSV export (REQ-L3-EXP-002, C7 frontend-feedback Cluster C) — workspace-scoped.
    path(
        "workspaces/<uuid:pk>/export/csv/",
        CsvExportView.as_view(),
        name="workspace-csv-export",
    ),
    # ReqIF 1.2 export (REQ-146, COMP-AS-008) — workspace-scoped.
    path(
        "workspaces/<uuid:pk>/export/reqif/",
        ReqifExportView.as_view(),
        name="workspace-reqif-export",
    ),
    # P2: generic export for every artifact-transfer entity and format.
    path(
        "workspaces/<uuid:pk>/export/entity/",
        GenericEntityExportView.as_view(),
        name="workspace-generic-export",
    ),
    # P5/P6: full workspace snapshot export/import (new or existing target).
    path(
        "workspaces/<uuid:pk>/export/snapshot/",
        SnapshotExportView.as_view(),
        name="workspace-snapshot-export",
    ),
    path(
        "workspaces/<uuid:pk>/import/snapshot/",
        SnapshotImportView.as_view(),
        name="workspace-snapshot-import",
    ),
    path(
        "workspaces/<uuid:pk>/import/snapshot/<str:task_id>/status/",
        SnapshotImportStatusView.as_view(),
        name="workspace-snapshot-import-status",
    ),
    # R1/P5: async ZIP full-snapshot export (start / poll / download).
    path(
        "workspaces/<uuid:pk>/export/snapshot/zip/",
        ZipSnapshotExportStartView.as_view(),
        name="workspace-snapshot-zip-export-start",
    ),
    path(
        "workspaces/<uuid:pk>/export/snapshot/zip/<uuid:export_id>/status/",
        ZipSnapshotExportStatusView.as_view(),
        name="workspace-snapshot-zip-export-status",
    ),
    path(
        "workspaces/<uuid:pk>/export/snapshot/zip/<uuid:export_id>/download/",
        ZipSnapshotExportDownloadView.as_view(),
        name="workspace-snapshot-zip-export-download",
    ),
    # ReqIF 1.2 import (REQ-147, COMP-AS-008b) — workspace-scoped.
    path(
        "workspaces/<uuid:pk>/import/reqif/",
        ReqifImportView.as_view(),
        name="workspace-reqif-import",
    ),
    # Needs routing by workspace
    path(
        "workspaces/<uuid:workspace_pk>/needs/",
        StakeholderNeedViewSet.as_view({"get": "list", "post": "create"}),
        name="workspace-needs",
    ),
    # Baselines routing by workspace (issue #49) — mirrors the Needs pattern
    # above. The flat "baselines/" route (registered via the router) is kept
    # for backward compatibility (frontend/MCP callers use ?workspace_id=).
    path(
        "workspaces/<uuid:workspace_pk>/baselines/",
        BaselineViewSet.as_view({"get": "list", "post": "create"}),
        name="workspace-baselines",
    ),
    # ItemPermission CRUD (REQ-L1-039, COMP-AT-005) — workspace-scoped, admin-only.
    path(
        "workspaces/<uuid:workspace_id>/permissions/",
        ItemPermissionViewSet.as_view(),
        name="workspace-item-permissions",
    ),
    # Workspace member directory (REQ-014, COMP-AT-002) — feeds the Item-Permission
    # user picker; readable by any active member of the workspace.
    path(
        "workspaces/<uuid:workspace_id>/members/",
        WorkspaceMembersView.as_view(),
        name="workspace-members",
    ),
    # Workspace member role suspend/reactivate (multi-user management design
    # spec) — admin-guarded soft-suspend / reversal of a single role.
    path(
        "workspaces/<uuid:workspace_id>/members/<uuid:user_id>/suspend/",
        WorkspaceMemberRoleTransitionView.as_view(),
        {"action": "suspend"},
        name="workspace-member-suspend",
    ),
    path(
        "workspaces/<uuid:workspace_id>/members/<uuid:user_id>/reactivate/",
        WorkspaceMemberRoleTransitionView.as_view(),
        {"action": "reactivate"},
        name="workspace-member-reactivate",
    ),
    # Multi-user management (multi-user management design spec) — tenant-admin-guarded
    # user lifecycle CRUD + activation + tenant-admin role grant/revoke.
    path(
        "users/",
        UserViewSet.as_view({"get": "list", "post": "create"}),
        name="user-list-create",
    ),
    path(
        "users/<uuid:pk>/activate/",
        UserViewSet.as_view({"post": "activate"}),
        name="user-activate",
    ),
    path(
        "users/<uuid:pk>/deactivate/",
        UserViewSet.as_view({"post": "deactivate"}),
        name="user-deactivate",
    ),
    path(
        "users/<uuid:pk>/tenant-admin/",
        UserViewSet.as_view({"post": "tenant_admin", "delete": "tenant_admin"}),
        name="user-tenant-admin",
    ),
    # Disaster Recovery (REQ-L1-046) — admin-only.
    # /admin/backups/  -> GET list, POST create
    # /admin/restore/  -> POST restore (captcha "RESTORE")
    path(
        "admin/backups/",
        BackupListCreateView.as_view(),
        name="admin-backups",
    ),
    path(
        "admin/restore/",
        AdminRestoreView.as_view(),
        name="admin-restore",
    ),
    # System health dashboard — admin-only, non-blocking infra snapshot.
    # /admin/health/  -> GET components status + recent audit-log entries
    path(
        "admin/health/",
        SystemHealthView.as_view(),
        name="admin-health",
    ),
    # Embedding dimension maintenance (GitHub #2210) — admin-only; the align
    # apply additionally requires a Django superuser (deployment-wide DDL) and
    # every apply needs an explicit confirmation token.
    # /admin/embeddings/status/   -> GET provider vs. actual column widths
    # /admin/embeddings/align/    -> POST dry-run plan | apply (superuser)
    # /admin/embeddings/reembed/  -> POST dry-run counts | apply next batch
    path(
        "admin/embeddings/status/",
        EmbeddingStatusView.as_view(),
        name="admin-embeddings-status",
    ),
    path(
        "admin/embeddings/align/",
        EmbeddingAlignView.as_view(),
        name="admin-embeddings-align",
    ),
    path(
        "admin/embeddings/reembed/",
        EmbeddingReembedView.as_view(),
        name="admin-embeddings-reembed",
    ),
    # Runtime-configurable rate limits (GitHub #944).
    # /admin/rate-limits/global/ -> deployment-wide default; System-Admin only.
    # NOTE: registered before the tenant-scoped route so the more specific
    # path is unambiguously matched first.
    path(
        "admin/rate-limits/global/",
        GlobalRateLimitsView.as_view(),
        name="admin-rate-limits-global",
    ),
    # /admin/rate-limits/ -> GET admin/approver, PUT/DELETE System-Admin only
    # (#1597, ENT-B7-1: a viewer must not read the tenant's ceiling policy).
    path(
        "admin/rate-limits/",
        RateLimitsView.as_view(),
        name="admin-rate-limits",
    ),
    # System & Workspace Banners.
    # /admin/banners/global/  -> GET/PUT, System-Admin only
    path(
        "admin/banners/global/",
        GlobalBannerView.as_view(),
        name="admin-banner-global",
    ),
    path(
        "workspaces/<uuid:workspace_id>/banner/",
        WorkspaceBannerView.as_view(),
        name="workspace-banner",
    ),
    # Theme Presets.
    # /admin/theme-palettes/  -> GET any user; POST (import) System-Admin only
    path(
        "admin/theme-palettes/",
        ThemePaletteListView.as_view(),
        name="theme-palette-list",
    ),
    # /admin/theme-palettes/<key>/export/  -> GET any user
    # NOTE: export/ must precede the detail route so it is not shadowed.
    path(
        "admin/theme-palettes/<str:key>/export/",
        ThemePaletteExportView.as_view(),
        name="theme-palette-export",
    ),
    # /admin/theme-palettes/<key>/  -> DELETE System-Admin; system rows 403
    path(
        "admin/theme-palettes/<str:key>/",
        ThemePaletteDetailView.as_view(),
        name="theme-palette-detail",
    ),
    # User workspace preferences (REQ-L1-027) — per-user visibility overrides.
    path(
        "users/me/preferences/",
        UserPreferenceView.as_view(),
        name="user-preferences",
    ),
    # Tabellenansicht slice 3: named table views (workspace-scoped, authority
    # from the view row) and the caller's own per-table layout state.
    path(
        "saved-views/",
        SavedViewCollectionView.as_view(),
        name="saved-view-list",
    ),
    path(
        "saved-views/<uuid:pk>/apply/",
        SavedViewApplyView.as_view(),
        name="saved-view-apply",
    ),
    path(
        "saved-views/<uuid:pk>/",
        SavedViewDetailView.as_view(),
        name="saved-view-detail",
    ),
    path(
        "users/me/table-view-state/",
        UserTableViewStateView.as_view(),
        name="user-table-view-state",
    ),
    # Notification delivery preferences (OD-1, 2026-09-15) — the caller's own
    # opt-out switches over the four notification triggers. Same self-service
    # shape as users/me/preferences/ directly above.
    path(
        "users/me/notification-preferences/",
        NotificationPreferenceView.as_view(),
        name="user-notification-preferences",
    ),
    # Display preferences (Issue #1096) — the caller's own UI display flags
    # (readable-id visibility). Same self-service shape as the two routes
    # directly above.
    path(
        "users/me/display-preferences/",
        DisplayPreferenceView.as_view(),
        name="user-display-preferences",
    ),
    # Tree-display configuration (Issue #1257) — the personal level of the
    # navigation tree's configurable field selection. Same self-service shape as
    # the display-preferences route directly above.
    path(
        "users/me/tree-display-config/",
        TreeDisplayConfigUserView.as_view(),
        name="user-tree-display-config",
    ),
    # Tree-display configuration (Issue #1257) — the tenant-wide default
    # (global) level. Read: any member; write: admin (service-enforced) plus the
    # ADMIN-tier API-key capability (AdminScopeRequiredMixin).
    # P2: flat requirement/allocation list.
    path("allocations/", AllocationListView.as_view(), name="allocations"),
    path(
        "system/tree-display-config/",
        TreeDisplayConfigGlobalView.as_view(),
        name="system-tree-display-config",
    ),
    # Tree-display configuration (Issue #1257) — the per-workspace level. The
    # URL carries workspace_id, so the auth layer scopes active_roles to it and
    # the service re-asserts WORKSPACE_CONFIG (workspace admin, ENT-C3 = B).
    path(
        "workspaces/<uuid:workspace_id>/tree-display-config/",
        TreeDisplayConfigWorkspaceView.as_view(),
        name="workspace-tree-display-config",
    ),
    # Create-dialog form definition (Issue #1263) — the personal level of the
    # "new artifact" dialog's configurable field selection (which fields are
    # visible, order, required, default). Same self-service shape as the
    # tree-display routes directly above.
    path(
        "users/me/create-form-config/",
        CreateFormConfigUserView.as_view(),
        name="user-create-form-config",
    ),
    # Create-dialog form definition (Issue #1263) — the tenant-wide default
    # (global) level. Read: any member; write: admin (service-enforced) plus the
    # ADMIN-tier API-key capability (AdminScopeRequiredMixin).
    path(
        "system/create-form-config/",
        CreateFormConfigGlobalView.as_view(),
        name="system-create-form-config",
    ),
    # Create-dialog form definition (Issue #1263) — the per-workspace level. The
    # URL carries workspace_id, so the auth layer scopes active_roles to it and
    # the service re-asserts WORKSPACE_CONFIG (workspace admin, ENT-C3 = B).
    path(
        "workspaces/<uuid:workspace_id>/create-form-config/",
        CreateFormConfigWorkspaceView.as_view(),
        name="workspace-create-form-config",
    ),
    # ---------------------------------------------------------------------
    # Three-level preference values (Plan C, T-C2-3) — one self-contained
    # block, sorted by path. The registry lists every known key; the two
    # "effective" reads resolve user > workspace > global > default; the three
    # level routes read/write ONE level (``null`` resets a key). Workspace
    # reads need READ, workspace writes WORKSPACE_CONFIG (ENT-C3 = B), the
    # global write the admin role plus the ADMIN-tier API-key capability.
    # ---------------------------------------------------------------------
    path(
        "preference-values/registry/",
        PreferenceRegistryView.as_view(),
        name="preference-values-registry",
    ),
    path(
        "system/preference-values/",
        GlobalPreferenceLevelView.as_view(),
        name="system-preference-values",
    ),
    # The ``effective/`` routes sit before their level sibling so the more
    # specific path is unambiguous in the resolver listing.
    path(
        "users/me/preference-values/effective/",
        UserEffectivePreferenceView.as_view(),
        name="user-preference-values-effective",
    ),
    path(
        "users/me/preference-values/",
        UserPreferenceLevelView.as_view(),
        name="user-preference-values",
    ),
    path(
        "workspaces/<uuid:workspace_id>/preference-values/effective/",
        WorkspaceEffectivePreferenceView.as_view(),
        name="workspace-preference-values-effective",
    ),
    path(
        "workspaces/<uuid:workspace_id>/preference-values/",
        WorkspacePreferenceLevelView.as_view(),
        name="workspace-preference-values",
    ),
    # Theme Presets — the caller's own theme choice (GET/PUT).
    # NOTE: must precede any other users/me/ pattern that could shadow it.
    path(
        "users/me/theme-preference/",
        UserThemePreferenceView.as_view(),
        name="user-theme-preference",
    ),
    # Theme Presets — tenant-wide default (GET any user; PUT System-Admin).
    path(
        "system/theme-default/",
        TenantThemeDefaultView.as_view(),
        name="tenant-theme-default",
    ),
    # LLM configuration (REQ-L2-LLM-001) — tenant-scoped singleton, admin-only.
    path(
        "llm-settings/",
        LlmSettingsView.as_view(),
        name="llm-settings",
    ),
    # LLM prompt templates (REQ-L2-PT-001) — tenant-scoped singleton, admin-only.
    # reset/ must precede the singleton route so it is not shadowed.
    path(
        "prompt-templates/reset/",
        PromptTemplateResetView.as_view(),
        name="prompt-templates-reset",
    ),
    # Slot API (issue #119) — all 7 slots + per-workspace overrides. Must
    # precede the singleton route for the same shadowing reason as reset/.
    path(
        "prompt-templates/slots/",
        PromptTemplateSlotListView.as_view(),
        name="prompt-template-slots",
    ),
    # Prompt validation (issue #2264) — read-only stages 1-3 on one slot. These
    # must precede the plain detail route so the extra path segment is matched
    # by the specific view instead of falling through.
    path(
        "prompt-templates/slots/<str:name>/validate/",
        PromptTemplateSlotValidateView.as_view(),
        name="prompt-template-slot-validate",
    ),
    path(
        "prompt-templates/slots/<str:name>/render-preview/",
        PromptTemplateSlotRenderPreviewView.as_view(),
        name="prompt-template-slot-render-preview",
    ),
    path(
        "prompt-templates/slots/<str:name>/review/",
        PromptTemplateSlotReviewView.as_view(),
        name="prompt-template-slot-review",
    ),
    path(
        "prompt-templates/slots/<str:name>/",
        PromptTemplateSlotDetailView.as_view(),
        name="prompt-template-slot-detail",
    ),
    path(
        "prompt-templates/",
        PromptTemplateView.as_view(),
        name="prompt-templates",
    ),
    # Prompt variable catalog (spec §3.1) — admin-only, same scope semantics
    # as the prompt-template slot API above.
    path(
        "prompt-variables/",
        PromptVariableListView.as_view(),
        name="prompt-variables",
    ),
    path(
        "prompt-variables/<str:name>/",
        PromptVariableDetailView.as_view(),
        name="prompt-variable-detail",
    ),
    # Per-workspace AI-derivation review policy (Phase 5, REQ-L2-RV-001) —
    # admin-only, mirrors the workspace-scoped permission-definition pattern.
    path(
        "workspaces/<uuid:workspace_id>/review-policy/",
        ReviewPolicyView.as_view(),
        name="workspace-review-policy",
    ),
    # Workspace Context Graph — per-workspace settings toggle (Issue #377,
    # Task 9) — admin-only, mirrors the review-policy route above.
    path(
        "workspaces/<uuid:workspace_id>/context-graph-settings/",
        ContextGraphSettingsView.as_view(),
        name="workspace-context-graph-settings",
    ),
    path(
        "workspaces/<uuid:workspace_id>/context-graph-settings/rebuild/",
        ContextGraphRebuildView.as_view(),
        name="workspace-context-graph-rebuild",
    ),
    path(
        "workspaces/<uuid:workspace_id>/context-graph/edges/",
        WorkspaceContextGraphEdgesView.as_view(),
        name="workspace-context-graph-edges",
    ),
    path(
        "workspaces/<uuid:workspace_id>/observability/",
        WorkspaceObservabilitySummaryView.as_view(),
        name="workspace-observability-summary",
    ),
    # AI Long-Term Memory — per-workspace settings toggle (Task 11). GET: any
    # workspace member. PUT: editor or admin (workspace-scoped).
    path(
        "workspaces/<uuid:workspace_id>/memory-settings/",
        WorkspaceMemorySettingsView.as_view(),
        name="workspace-memory-settings",
    ),
    # AI Long-Term Memory — active env configuration visibility (Task 11).
    # System-Admin only, mirrors system/theme-default/.
    path(
        "system/memory-settings/",
        SystemMemorySettingsView.as_view(),
        name="system-memory-settings",
    ),
    path(
        "system/memory-settings/reset/",
        SystemMemorySettingsResetView.as_view(),
        name="system-memory-settings-reset",
    ),
    # Git prompt libraries — tenant-scoped, admin-managed prompt sources
    # (issue #2265 follow-up). Admin role on every method; mutations
    # additionally require the ADMIN-tier API-key capability. The
    # PROMPT_SOURCE_* environment configuration stays the fallback for a tenant
    # without an enabled row.
    path(
        "system/prompt-sources/",
        PromptSourceListView.as_view(),
        name="system-prompt-sources",
    ),
    path(
        "system/prompt-sources/<uuid:source_id>/",
        PromptSourceDetailView.as_view(),
        name="system-prompt-source-detail",
    ),
    path(
        "system/prompt-sources/<uuid:source_id>/test/",
        PromptSourceTestView.as_view(),
        name="system-prompt-source-test",
    ),
    path(
        "system/prompt-sources/<uuid:source_id>/prompts/",
        PromptSourceLibraryView.as_view(),
        name="system-prompt-source-prompts",
    ),
    path(
        "system/prompt-sources/<uuid:source_id>/prompts/<str:slot_name>/",
        PromptSourceLibraryBodyView.as_view(),
        name="system-prompt-source-prompt-detail",
    ),
    path(
        "system/prompt-sources/<uuid:source_id>/prompts/<str:slot_name>/import/",
        PromptSourceLibraryImportView.as_view(),
        name="system-prompt-source-prompt-import",
    ),
    # Artifact vector store — Admin-UI configuration (ADR-020 extension).
    # GET: System-Admin. PUT/reset: Django superuser (deployment-global row).
    path(
        "system/artifact-vector-settings/",
        SystemArtifactVectorSettingsView.as_view(),
        name="system-artifact-vector-settings",
    ),
    path(
        "system/artifact-vector-settings/reset/",
        SystemArtifactVectorSettingsResetView.as_view(),
        name="system-artifact-vector-settings-reset",
    ),
    path(
        "system/artifact-vector-settings/reconcile/",
        SystemArtifactVectorReconcileView.as_view(),
        name="system-artifact-vector-settings-reconcile",
    ),
    # AI Long-Term Memory — System-Admin derivation/index health (issue #2735/#2751).
    path(
        "system/memory/health/",
        SystemMemoryDerivationHealthView.as_view(),
        name="system-memory-health",
    ),
    path(
        "system/memory/health/retry/",
        SystemMemoryDerivationRetryView.as_view(),
        name="system-memory-derivation-retry",
    ),
    # AI Long-Term Memory — System-Admin workspace overview + delete
    # (Memory Admin UI Phase 1, spec 2026-08-26).
    path(
        "system/memory/workspaces/",
        SystemMemoryWorkspaceOverviewView.as_view(),
        name="system-memory-workspace-overview",
    ),
    path(
        "system/memory/workspaces/<uuid:workspace_id>/",
        SystemMemoryWorkspaceDeleteView.as_view(),
        name="system-memory-workspace-delete",
    ),
    # AI Long-Term Memory — System-Admin visualization: entry list +
    # PCA/cluster projection (Memory Admin UI Phase 5, spec 2026-08-26).
    path(
        "system/memory/entries/",
        SystemMemoryEntriesListView.as_view(),
        name="system-memory-entries",
    ),
    path(
        "system/memory/projection/",
        SystemMemoryProjectionView.as_view(),
        name="system-memory-projection",
    ),
    # AI Long-Term Memory — user self-service (Memory Admin UI Phase 4,
    # spec 2026-08-26). Any authenticated user, own user-scoped memory only.
    path(
        "memory/me/",
        MemorySelfServiceView.as_view(),
        name="memory-self-service",
    ),
    # Plan A T-A1-4: the caller's OWN memory switches (Q1 user level).
    path(
        "memory/me/settings/",
        MemorySelfServiceSettingsView.as_view(),
        name="memory-self-service-settings",
    ),
    # Plan A T-A4-7: inbound Honcho webhook. The ONLY memory route without a
    # JWT — a Honcho delivery carries X-Honcho-Signature (hex HMAC-SHA256 of
    # the raw body under HONCHO_WEBHOOK_SECRET) and no ReqogniLoom credential.
    # 204 = signature valid + memory caches dropped, 503 = webhooks disabled
    # (no secret configured), 401 = missing/wrong signature. Placed in the
    # ``memory/`` prefix (not ``workspaces/<id>/``) on purpose: the receiver is
    # deployment-global and must not be reachable under a tenant path.
    path(
        "memory/webhooks/honcho/",
        HonchoWebhookView.as_view(),
        name="memory-webhooks-honcho",
    ),
    # Provider-neutral receiver: any registered backend that declares
    # capabilities.webhooks and implements verify_webhook gets its own segment
    # without a new URL/route. Honcho keeps the exact path above (same shared
    # receiver behind it).
    path(
        "memory/webhooks/<str:provider>/",
        MemoryProviderWebhookView.as_view(),
        name="memory-webhooks-provider",
    ),
    # RFC #1002 PR B: workspace-scoped memory listing/create + semantic search.
    path(
        "workspaces/<uuid:workspace_id>/memory/entries/",
        WorkspaceMemoryEntriesView.as_view(),
        name="workspace-memory-entries",
    ),
    path(
        "workspaces/<uuid:workspace_id>/memory/search/",
        WorkspaceMemorySearchView.as_view(),
        name="workspace-memory-search",
    ),
    # RFC #1002 F6: consolidated digest of one memory scope (read-only).
    path(
        "workspaces/<uuid:workspace_id>/memory/digest/",
        WorkspaceMemoryDigestView.as_view(),
        name="workspace-memory-digest",
    ),
    # Plan A T-A4-5: the engine's summaries of ONE session. Read-only; the
    # session must belong to this workspace's peer or the caller's own user
    # peer, otherwise 404 (QR-S04).
    path(
        "workspaces/<uuid:workspace_id>/memory/sessions/<str:session_id>/summaries/",
        WorkspaceMemorySessionSummariesView.as_view(),
        name="workspace-memory-session-summaries",
    ),
    # AP-B5.2 (#1155 Aspekt 1): natural-language Q&A over one memory scope --
    # REST mirror of the WRITE-gated MCP ``memory.ask`` tool, delegating to
    # the same ``MemoryEntryService.ask``.
    path(
        "workspaces/<uuid:workspace_id>/memory/ask/",
        WorkspaceMemoryAskView.as_view(),
        name="workspace-memory-ask",
    ),
    path(
        "workspaces/<uuid:workspace_id>/memory/evidence-ask/",
        WorkspaceMemoryEvidenceAskView.as_view(),
        name="workspace-memory-evidence-ask",
    ),
    path(
        "workspaces/<uuid:workspace_id>/memory/workspace-summaries/",
        WorkspaceMemoryWorkspaceSummariesView.as_view(),
        name="workspace-memory-workspace-summaries",
    ),
    # RFC #1002 PR B: global entry detail/forget + promote, artifact memory,
    # and the DSGVO export. Literal sub-paths precede the ``<str:entry_id>``
    # detail route (they cannot collide: ``str`` never matches a slash).
    path(
        "memory/entries/<str:entry_id>/promote/",
        MemoryEntryPromoteView.as_view(),
        name="memory-entry-promote",
    ),
    path(
        "memory/entries/<str:entry_id>/",
        MemoryEntryDetailView.as_view(),
        name="memory-entry-detail",
    ),
    path(
        "artifacts/<uuid:artifact_id>/memory/",
        ArtifactMemoryView.as_view(),
        name="artifact-memory",
    ),
    path(
        "artifacts/<uuid:artifact_id>/memory/digest/",
        ArtifactMemoryDigestView.as_view(),
        name="artifact-memory-digest",
    ),
    path(
        "artifacts/<uuid:artifact_id>/context/",
        ArtifactContextView.as_view(),
        name="artifact-context",
    ),
    path(
        "system/memory/entries/export/",
        SystemMemoryEntriesExportView.as_view(),
        name="system-memory-entries-export",
    ),
    # -- Central attribute catalog (WS5 #942, spec section 8) — tenant-wide
    # template library. Literal sub-paths precede the ``<uuid:entry_id>``
    # detail route (they cannot collide: the converter only matches a UUID).
    path(
        "attribute-catalog/",
        AttributeCatalogListView.as_view(),
        name="attribute-catalog-list",
    ),
    path(
        "attribute-catalog/search/",
        AttributeCatalogSearchView.as_view(),
        name="attribute-catalog-search",
    ),
    path(
        "attribute-catalog/export/",
        AttributeCatalogExportView.as_view(),
        name="attribute-catalog-export",
    ),
    path(
        "attribute-catalog/import/",
        AttributeCatalogImportView.as_view(),
        name="attribute-catalog-import",
    ),
    path(
        "attribute-catalog/<uuid:entry_id>/deprecate/",
        AttributeCatalogDeprecateView.as_view(),
        name="attribute-catalog-deprecate",
    ),
    path(
        "attribute-catalog/<uuid:entry_id>/add-to-definition/",
        AttributeCatalogAddToDefinitionView.as_view(),
        name="attribute-catalog-add-to-definition",
    ),
    path(
        "attribute-catalog/<uuid:entry_id>/",
        AttributeCatalogDetailView.as_view(),
        name="attribute-catalog-detail",
    ),
    # -- AWMS value migrations (WS7 #940, spec section 7) — tenant-wide admin
    # tooling. `plan/` previews (dry run), `apply/` executes; the run resource
    # is read-only plus one rollback action.
    path(
        "attribute-migration/plan/",
        AttributeMigrationPlanView.as_view(),
        name="attribute-migration-plan",
    ),
    path(
        "attribute-migration/apply/",
        AttributeMigrationApplyView.as_view(),
        name="attribute-migration-apply",
    ),
    path(
        "attribute-migration/runs/",
        AttributeMigrationRunListView.as_view(),
        name="attribute-migration-run-list",
    ),
    path(
        "attribute-migration/runs/<uuid:run_id>/rollback/",
        AttributeMigrationRollbackView.as_view(),
        name="attribute-migration-rollback",
    ),
    path(
        "attribute-migration/runs/<uuid:run_id>/",
        AttributeMigrationRunDetailView.as_view(),
        name="attribute-migration-run-detail",
    ),
    path(
        "attribute-migration/",
        AttributeMigrationApplyView.as_view(),
        name="attribute-migration-apply-alias",
    ),
    # -- Attribute definitions (spec section 5) — tenant-wide global defaults
    # plus per-workspace materialized overrides. The reset route precedes the
    # detail route so the two stay visually adjacent (they do not actually
    # compete: different path depth).
    path(
        "attribute-defaults/",
        AttributeDefaultsListView.as_view(),
        name="attribute-defaults-list",
    ),
    path(
        "attribute-defaults/<str:item_type>/<str:preset>/export/",
        AttributeDefaultsExportView.as_view(),
        name="attribute-defaults-export",
    ),
    path(
        "attribute-defaults/<str:item_type>/<str:preset>/import/",
        AttributeDefaultsImportView.as_view(),
        name="attribute-defaults-import",
    ),
    # Feature #1260: atomic section+position move of one attribute. Precedes the
    # {item_type}/{preset}/ detail route, like export/ and import/ above.
    path(
        "attribute-defaults/<str:item_type>/<str:preset>/reorder/",
        AttributeDefaultsReorderView.as_view(),
        name="attribute-defaults-reorder",
    ),
    path(
        "attribute-defaults/<str:item_type>/<str:preset>/",
        AttributeDefaultsDetailView.as_view(),
        name="attribute-defaults-detail",
    ),
    path(
        "workspaces/<uuid:workspace_id>/attribute-definitions/<str:item_type>/reset/",
        WorkspaceAttributeDefinitionResetView.as_view(),
        name="workspace-attribute-definition-reset",
    ),
    path(
        "workspaces/<uuid:workspace_id>/attribute-definitions/<str:item_type>/usage/",
        AttributeUsageView.as_view(),
        name="workspace-attribute-definition-usage",
    ),
    path(
        "workspaces/<uuid:workspace_id>/attribute-definitions/<str:item_type>/export/",
        WorkspaceAttributeDefinitionExportView.as_view(),
        name="workspace-attribute-definition-export",
    ),
    path(
        "workspaces/<uuid:workspace_id>/attribute-definitions/<str:item_type>/import/",
        WorkspaceAttributeDefinitionImportView.as_view(),
        name="workspace-attribute-definition-import",
    ),
    # Feature #1260: workspace-scoped sibling of attribute-defaults-reorder.
    path(
        "workspaces/<uuid:workspace_id>/attribute-definitions/<str:item_type>/reorder/",
        WorkspaceAttributeDefinitionReorderView.as_view(),
        name="workspace-attribute-definition-reorder",
    ),
    path(
        "workspaces/<uuid:workspace_id>/attribute-definitions/<str:item_type>/",
        WorkspaceAttributeDefinitionView.as_view(),
        name="workspace-attribute-definition",
    ),
    # -- Global workflow defaults (REQ-178) — tenant-wide, per item_type+preset.
    # More specific sub-paths precede the {item_type}/{preset}/ detail route.
    path(
        "workflow-defaults/",
        GlobalWorkflowDefinitionListView.as_view(),
        name="workflow-defaults-list",
    ),
    path(
        "workflow-defaults/<str:item_type>/<str:preset>/initialize/",
        GlobalWorkflowInitializeView.as_view(),
        name="workflow-defaults-initialize",
    ),
    path(
        "workflow-defaults/<str:item_type>/<str:preset>/states/<str:state_id>/",
        GlobalWorkflowStateDetailView.as_view(),
        name="workflow-defaults-state-detail",
    ),
    path(
        "workflow-defaults/<str:item_type>/<str:preset>/states/",
        GlobalWorkflowStatesView.as_view(),
        name="workflow-defaults-states",
    ),
    path(
        "workflow-defaults/<str:item_type>/<str:preset>/transitions/<str:transition_id>/",
        GlobalWorkflowTransitionDetailView.as_view(),
        name="workflow-defaults-transition-detail",
    ),
    path(
        "workflow-defaults/<str:item_type>/<str:preset>/transitions/",
        GlobalWorkflowTransitionsView.as_view(),
        name="workflow-defaults-transitions",
    ),
    path(
        "workflow-defaults/<str:item_type>/<str:preset>/",
        GlobalWorkflowDefinitionDetailView.as_view(),
        name="workflow-defaults-detail",
    ),
    # -- Global permission definition (REQ-181/186/187) — tenant singleton.
    # enforcement sub-routes precede the singleton route so they are not shadowed.
    path(
        "permission-defaults/enforcement/flip/",
        EnforcementFlipView.as_view(),
        name="permission-defaults-enforcement-flip",
    ),
    path(
        "permission-defaults/enforcement/",
        EnforcementStatusView.as_view(),
        name="permission-defaults-enforcement",
    ),
    path(
        "permission-defaults/",
        GlobalPermissionDefinitionView.as_view(),
        name="permission-defaults",
    ),
    # -- Workspace permission definition (REQ-182/183) — matrix override + reset.
    path(
        "workspaces/<uuid:workspace_id>/permission-definition/reset/",
        WorkspacePermissionResetView.as_view(),
        name="workspace-permission-definition-reset",
    ),
    path(
        "workspaces/<uuid:workspace_id>/permission-definition/",
        WorkspacePermissionDefinitionView.as_view(),
        name="workspace-permission-definition",
    ),
    # -- Permission decision mismatch log (REQ-187) — read-only, append-only.
    path(
        "permission-mismatches/",
        PermissionMismatchListView.as_view(),
        name="permission-mismatches",
    ),
    # -- Link-type catalog (Task 19/20) — tenant-wide defaults + workspace
    # overrides. reset/ precedes <str:key>/ so it is not shadowed.
    path(
        "link-type-defaults/",
        LinkTypeDefaultsListView.as_view(),
        name="link-type-defaults-list",
    ),
    path(
        "link-type-defaults/<str:key>/",
        LinkTypeDefaultsDetailView.as_view(),
        name="link-type-defaults-detail",
    ),
    # <uuid:> deliberately, not <str:>: the lenient converter lets a non-UUID
    # reach the view and 500 in the service instead of 404-ing at the router.
    path(
        "workspaces/<uuid:workspace_id>/link-type-definitions/",
        WorkspaceLinkTypeListView.as_view(),
        name="workspace-link-types-list",
    ),
    path(
        "workspaces/<uuid:workspace_id>/link-type-definitions/<str:key>/reset/",
        WorkspaceLinkTypeResetView.as_view(),
        name="workspace-link-types-reset",
    ),
    path(
        "workspaces/<uuid:workspace_id>/link-type-definitions/<str:key>/",
        WorkspaceLinkTypeDetailView.as_view(),
        name="workspace-link-types-detail",
    ),
    # SE-Auditor rule catalogue (#1262) — top-level, read-only metadata for
    # every registered audit rule. Not workspace-scoped: the rule vocabulary is
    # global, and the Auditor UI renders it before any workspace run.
    path(
        "audit/rules/",
        AuditRuleCatalogView.as_view(),
        name="audit-rules",
    ),
    # SE-Auditor (SysEng 2.0 Phase 3) — workspace-scoped audit dashboard.
    # remediate/ and ai-review/ must precede the audit/ run route so neither
    # is shadowed.
    path(
        "workspaces/<uuid:workspace_id>/audit/remediate/",
        WorkspaceAuditRemediateView.as_view(),
        name="workspace-audit-remediate",
    ),
    # SysEng 2.0 N8 (audit.ai_review, Phase 4b) — LLM refactoring packages.
    path(
        "workspaces/<uuid:workspace_id>/audit/ai-review/",
        WorkspaceAuditAiReviewView.as_view(),
        name="workspace-audit-ai-review",
    ),
    # #569: standalone per-finding suppressions (waivers). Must precede the
    # bare audit/ run route so the specific path is never shadowed.
    path(
        "workspaces/<uuid:workspace_id>/audit/waivers/",
        WorkspaceAuditWaiverView.as_view(),
        name="workspace-audit-waivers",
    ),
    path(
        "workspaces/<uuid:workspace_id>/audit/",
        WorkspaceAuditView.as_view(),
        name="workspace-audit",
    ),
    # Issue #1793 (S6) — the persisted per-scope AI summaries. Three routes over
    # one Layer-2 facade; read-only except the manual refresh. ``refresh/`` and
    # the detail route cannot shadow each other (3 vs 2 segments after
    # ``summaries/``).
    path(
        "workspaces/<uuid:workspace_id>/summaries/",
        WorkspaceSummaryListView.as_view(),
        name="workspace-summaries",
    ),
    path(
        "workspaces/<uuid:workspace_id>/summaries/<str:artifact_type>/refresh/",
        WorkspaceSummaryRefreshView.as_view(),
        name="workspace-summary-refresh",
    ),
    path(
        "workspaces/<uuid:workspace_id>/summaries/<str:artifact_type>/",
        WorkspaceSummaryDetailView.as_view(),
        name="workspace-summary-detail",
    ),
    # Plan B B5-T3 (#378) — advisory quality assessment of ONE artifact.
    # ``assess/`` is listed before the history route only for readability; the
    # two cannot shadow each other (2 vs 3 segments after ``quality/``).
    path(
        "workspaces/<uuid:workspace_id>/quality/assess/",
        QualityAssessView.as_view(),
        name="workspace-quality-assess",
    ),
    path(
        "workspaces/<uuid:workspace_id>/quality/<str:entity_type>/<uuid:entity_id>/",
        QualityHistoryView.as_view(),
        name="workspace-quality-history",
    ),
    # SysEng 2.0 N3 (traceability.suggest_links, Phase 4b, first stage) —
    # rank plausible link targets for SE-Auditor findings; no pgvector.
    path(
        "workspaces/<uuid:workspace_id>/traceability/suggest-links/",
        WorkspaceTraceabilitySuggestLinksView.as_view(),
        name="workspace-traceability-suggest-links",
    ),
    # #1197: poll a suggest-links Celery dispatch (?async=true). Flat route
    # matching bundle-compression-status/ and consistency-status/.
    path(
        "traceability/suggest-links-status/<str:task_id>/",
        TraceabilitySuggestLinksStatusView.as_view(),
        name="api-v1-traceability-suggest-links-status",
    ),
    # SysEng 2.0 N1 (architecture.decompose) — Draft-Staging copilot.
    # commit/ must precede the generate route so it is not shadowed.
    path(
        "workspaces/<uuid:workspace_id>/architecture/decompose/commit/",
        WorkspaceArchitectureDecomposeCommitView.as_view(),
        name="workspace-architecture-decompose-commit",
    ),
    path(
        "workspaces/<uuid:workspace_id>/architecture/decompose/",
        WorkspaceArchitectureDecomposeView.as_view(),
        name="workspace-architecture-decompose",
    ),
    # Canvas strokes (REQ-L1-056, IF-L1-058/060) — diagram sub-resource.
    path(
        "diagrams/<uuid:pk>/canvas-strokes/",
        CanvasStrokeView.as_view(),
        name="diagram-canvas-strokes",
    ),
    # Mermaid source (REQ-L1-057, IF-L1-059) — diagram sub-resource.
    path(
        "diagrams/<uuid:pk>/mermaid-source/",
        MermaidSourceView.as_view(),
        name="diagram-mermaid-source",
    ),
    # Mermaid preview (REQ-L1-057, IF-L1-061) — diagram sub-resource.
    path(
        "diagrams/<uuid:pk>/mermaid-preview/",
        MermaidPreviewView.as_view(),
        name="diagram-mermaid-preview",
    ),
    # Attribute schema discovery (Requirement Bundle Export, Plan 1 Task 5) —
    # lists known attribute names + visibility per entity type.
    path(
        "attribute-schema/",
        AttributeSchemaView.as_view(),
        name="api-v1-attribute-schema",
    ),
    # Bundle compression async polling (Requirement Bundle Export, Plan 2
    # Task 4) — status of a requirement-bundle/?mode=compressed&async=true
    # Celery dispatch.
    path(
        "bundle-compression-status/<str:task_id>/",
        BundleCompressionStatusView.as_view(),
        name="api-v1-bundle-compression-status",
    ),
    # Consistency-check async polling (GH-796) — status of a
    # requirement.check_consistency Celery dispatch.
    path(
        "consistency-status/<str:task_id>/",
        ConsistencyStatusView.as_view(),
        name="api-v1-consistency-status",
    ),
    # Pending-review queue (issue #1089) — the REST half of the MCP
    # `review.list_pending` tool, which existed while both of these routes
    # 404'd. One service (`application.review_queue_service.ReviewQueueService`),
    # two transports; the flat route follows the `?workspace_id=` convention
    # every other unscoped list endpoint in this API uses, the nested one the
    # workspace-scoped convention. Approving/rejecting stays on the existing
    # `POST /<entity>/<pk>/transitions/` action — see review_views' docstring.
    # Collection root (#1177): the SPA renders a review queue, yet GET
    # /api/v1/reviews/ 404'd while only /reviews/pending/ existed. The root is
    # the same handler as pending/ (same ReviewQueueService, same workspace
    # scoping/permissions, same StandardPagination envelope) — one data source,
    # two paths, so a generic client can list the collection at its natural URL.
    path(
        "reviews/",
        ReviewsPendingView.as_view(),
        name="api-v1-reviews",
    ),
    path(
        "reviews/pending/",
        # Behaviour-free subclass of ReviewsPendingView: same handler, its own
        # `reviews_pending_list` operationId (both routes are list operations;
        # the shared `get` cannot carry two decorations).
        ReviewsPendingAliasView.as_view(),
        name="api-v1-reviews-pending",
    ),
    path(
        "workspaces/<uuid:workspace_id>/reviews/pending/",
        WorkspaceReviewsPendingView.as_view(),
        name="workspace-reviews-pending",
    ),
    # Generic suggestion inbox (ADR-019 WP4) — the REST half of the MCP
    # `suggestion.*` tool group (WP3), both a thin adapter over the Layer-2
    # `application.suggestion_service.SuggestionService`. Accept/reject delegate
    # to the existing per-kind domain path (for `trace_link` the M2 confirm/
    # discard) and then stamp the durable receipt; no state transition is
    # reimplemented here. Error taxonomy (review finding 003-01):
    # AgentSelfConfirmError -> 403, ProducerContextRequiredError -> 409.
    path(
        "suggestions/",
        SuggestionListView.as_view(),
        name="api-v1-suggestions",
    ),
    # ADR-032 (plan P2): the capture endpoint, REST twin of the MCP
    # `suggestion.capture` tool. Placed before the `<uuid:...>` detail routes for
    # the same collection-route reason as `artifacts/bulk-update/` below:
    # `suggestions/capture/` would otherwise never be reachable (the uuid
    # converter would reject it, but the ordering keeps the intent explicit).
    path(
        "suggestions/capture/",
        SuggestionCaptureView.as_view(),
        name="api-v1-suggestion-capture",
    ),
    path(
        "suggestions/<uuid:suggestion_id>/accept/",
        SuggestionAcceptView.as_view(),
        name="api-v1-suggestion-accept",
    ),
    path(
        "suggestions/<uuid:suggestion_id>/reject/",
        SuggestionRejectView.as_view(),
        name="api-v1-suggestion-reject",
    ),
    # Artifact comments (Menschen-im-System spec §4) — nested sub-resource,
    # must precede router.urls so the artifacts/<pk>/ detail route cannot
    # shadow it.
    path(
        "artifacts/<uuid:artifact_id>/comments/",
        ArtifactCommentsView.as_view(),
        name="api-v1-artifact-comments",
    ),
    # R3.2 (document view): the batch write of the editable document/table view.
    # A plain collection route — placed before router.urls for the same reason as
    # the comments route above: ``artifacts/<pk>/`` matches any non-slash
    # segment, so ``bulk-update`` would be read as a detail pk afterwards.
    path(
        "artifacts/bulk-update/",
        ArtifactBulkUpdateView.as_view(),
        name="api-v1-artifact-bulk-update",
    ),
    # Slice 1 of the Tabellenansicht plan: the server-side table read. Same
    # collection-route form and ordering reason as bulk-update — ``table`` would
    # otherwise be read as an artifacts/<pk> detail.
    path(
        "artifacts/table/",
        TableQueryView.as_view(),
        name="api-v1-artifact-table",
    ),
    # #2224: the exchangeable filter-language surface — dialect registry,
    # capability matrix and live validation. Plain collection routes on the
    # ``filters/`` namespace.
    path(
        "filters/dialects/",
        FilterDialectsView.as_view(),
        name="api-v1-filter-dialects",
    ),
    path(
        "filters/capabilities/",
        FilterCapabilitiesView.as_view(),
        name="api-v1-filter-capabilities",
    ),
    path(
        "filters/validate/",
        FilterValidateView.as_view(),
        name="api-v1-filter-validate",
    ),
    # Slice 2 of the Tabellenansicht plan: the bulk workflow transition of the
    # table view (same collection-route form and ordering reason as bulk-update).
    path(
        "artifacts/bulk-transition/",
        ArtifactBulkTransitionView.as_view(),
        name="api-v1-artifact-bulk-transition",
    ),
    # Issue #1792 (S1): on-demand AI summary of one artifact plus its visible
    # trace neighbours. Same nested-route form as the memory digest above and
    # likewise placed before router.urls.
    path(
        "artifacts/<uuid:artifact_id>/summary/",
        ArtifactSummaryView.as_view(),
        name="api-v1-artifact-summary",
    ),
    # Release cascade (ADR-028 A1) — the workflow transition into the
    # ``freeze_on_enter`` state is the only lock. These routes must precede
    # router.urls so the ``architecture/<pk>/`` and ``requirements/<pk>/``
    # detail patterns cannot shadow them.
    path(
        "architecture/<uuid:element_id>/release-impact/",
        ElementReleaseImpactView.as_view(),
        name="api-v1-element-release-impact",
    ),
    path(
        "architecture/<uuid:element_id>/release/",
        ElementReleaseView.as_view(),
        name="api-v1-element-release",
    ),
    # Poll for a release queued by the 202 answer above (GH-1804). Must precede
    # router.urls for the same reason as the release route itself.
    path(
        "architecture/<uuid:element_id>/release-status/<str:task_id>/",
        ElementReleaseStatusView.as_view(),
        name="api-v1-element-release-status",
    ),
    path(
        "requirements/<uuid:requirement_id>/release/",
        RequirementReleaseView.as_view(),
        name="api-v1-requirement-release",
    ),
    # Reaction rules (SPEC-reaction-rules 6.7)
    path(
        "reaction-rules/",
        ReactionRuleCollectionView.as_view(),
        name="api-v1-reaction-rules",
    ),
    path(
        "reaction-rules/validate/",
        ReactionRuleValidateView.as_view(),
        name="api-v1-reaction-rules-validate",
    ),
    path(
        "reaction-rules/jobs/",
        ReactionRuleJobsListView.as_view(),
        name="api-v1-reaction-rules-jobs",
    ),
    path(
        "reaction-rules/jobs/<uuid:job_id>/retry/",
        ReactionRuleJobRetryView.as_view(),
        name="api-v1-reaction-rule-job-retry",
    ),
    path(
        "reaction-rules/jobs/<uuid:job_id>/cancel/",
        ReactionRuleJobCancelView.as_view(),
        name="api-v1-reaction-rule-job-cancel",
    ),
    path(
        "reaction-rules/log/",
        ReactionRuleLogView.as_view(),
        name="api-v1-reaction-rules-log",
    ),
    path(
        "reaction-rules/recompute/",
        ReactionRuleRecomputeView.as_view(),
        name="api-v1-reaction-rules-recompute",
    ),
    path(
        "reaction-rules/capabilities/",
        ReactionRuleCapabilitiesView.as_view(),
        name="api-v1-reaction-rules-capabilities",
    ),
    path(
        "reaction-rules/<uuid:rule_id>/",
        ReactionRuleDetailView.as_view(),
        name="api-v1-reaction-rule-detail",
    ),
    path(
        "reaction-rules/<uuid:rule_id>/dry-run/",
        ReactionRuleDryRunView.as_view(),
        name="api-v1-reaction-rule-dry-run",
    ),
    # CRUD endpoints — all 7 domain entities
    path("", include(router.urls)),
    # OpenAPI schema — accessible without auth (REQ-L2-RA-002, REQ-L3-RA005-001)
    path(
        "schema/",
        SpectacularAPIView.as_view(),
        name="api-v1-schema",
    ),
    # Swagger UI — accessible without auth (REQ-L2-RA-002, REQ-L3-RA005-002)
    path(
        "schema/swagger-ui/",
        SpectacularSwaggerView.as_view(url_name="api-v1-schema"),
        name="api-v1-swagger-ui",
    ),
]
