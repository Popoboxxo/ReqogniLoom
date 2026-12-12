"""
ARCH-L1-004 ApplicationService — Public service facade.

leaf_id : ApplicationService Foundation (Step 1 of 3)
req_id  : REQ-L2-AS-001 through REQ-L2-AS-025, REQ-L2-AS-029

This module is the ONLY public import surface for downstream systems
(rest_api, mcp_server).  ADR-01: Single Entry Point.

Step-1 components (this file):
  COMP-AS-001  ArtifactService
  COMP-AS-002  RequirementService
  COMP-AS-003  ArchitectureService
  COMP-AS-004  TestService
  COMP-AS-005  TraceLinkService
  COMP-AS-012  PresetPolicyService
  COMP-AS-016  DomainEventBus

Extension pattern for Steps 2+3 (DO NOT modify this file):
  1. Create application/services_step2.py (or services_step3.py).
  2. Define your service class (subclass ServiceBase if writing).
  3. At the bottom of that file add:

       from application.service_registry import _registry
       _registry["MyNewService"] = MyNewService

     OR simply import and re-export in a thin wrapper:

       # services_step2.py
       from application.baseline_facade import BaselineFacade      # noqa: F401
       from application.workflow_facade import WorkflowFacade       # noqa: F401
       __all__ = ["BaselineFacade", "WorkflowFacade"]

  4. Downstream consumers then import from application.services_step2
     OR from application.services after adding a re-export line (see below).

Files NOT to modify when adding new services:
  - application/base.py          (ServiceBase contract)
  - application/event_bus.py     (DomainEventBus)
  - application/models.py        (Outbox/DLQ models)
  - application/services.py      (this file — except the __all__ extension)

Import paths for downstream consumers:

    from application.services import (
        ArtifactService,
        RequirementService,
        ArchitectureService,
        TestService,
        TraceLinkService,
        PresetPolicyService,
        DomainEventBus,
        get_event_bus,
        poll_and_dispatch,
        # Exceptions
        PermissionDeniedError,
        NotFoundError,
        ValidationError,
        OptimisticLockError,
        LlmNotConfiguredError,
        # Event type
        DomainEvent,
    )

Architecture:
  docs/se/L1/Gesamtsystem/L2/ApplicationServiceSystem/
    L2_ApplicationServiceSystem_Architecture.md
"""
from __future__ import annotations

# COMP-AS-003
from application.architecture_service import ArchitectureService  # noqa: F401

# ---------------------------------------------------------------------------
# Step-1 components — re-exported as the public facade
# ---------------------------------------------------------------------------
# COMP-AS-001
from application.artifact_service import ArtifactService, TreeNodeDTO  # noqa: F401

# Shared exceptions
from application.base import (  # noqa: F401
    BaselineGateBlockedError,
    LlmNotConfiguredError,
    NotFoundError,
    OptimisticLockError,
    PermissionDeniedError,
    ProducerContextRequiredError,
    ServiceBase,
    ValidationError,
)

# COMP-AS-016
from application.event_bus import (  # noqa: F401
    DomainEvent,
    DomainEventBus,
    get_event_bus,
    poll_and_dispatch,
)

# COMP-AS-012
from application.preset_policy_service import (  # noqa: F401
    PresetPolicyService,
    get_preset_policy_service,
)

# COMP-AS-002
from application.requirement_service import (  # noqa: F401
    DecompositionResultDTO,
    PgVectorUnavailableError,
    RequirementDTO,
    RequirementService,
    SimilarRequirementDTO,
)

# COMP-AS-004
from application.test_service import TestService  # noqa: F401

# COMP-AS-005
from application.trace_link_service import (  # noqa: F401
    MANUAL_LINK_TYPES,
    VALID_LINK_TYPES,
    TraceLinkService,
)

# ---------------------------------------------------------------------------
# Service registry (neutral module — no back-import into this facade)
# ---------------------------------------------------------------------------
# The registry now lives in application.service_registry so the Step-2/3/4
# shims never have to import this facade. Re-exporting the same object here
# preserves the historic ``from application.services import _registry``
# surface, including the Step-1-first insertion order.

from application.service_registry import _registry  # noqa: F401,E402

# ---------------------------------------------------------------------------
# Public surface declaration
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Step-2 re-export (COMP-AS-006..011) — DO NOT modify above this line
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# COMP-AS-019 — ArtifactDiffService (REQ-L2-AS-032, REQ-L1-040)
# ---------------------------------------------------------------------------
from application.artifact_diff_service import ArtifactDiffService  # noqa: F401,E402

# ---------------------------------------------------------------------------
# Datenmodell-Konsolidierung Phase 5 — ArtifactVersionService (spec §6, D-4)
# ---------------------------------------------------------------------------
from application.artifact_version_service import ArtifactVersionService  # noqa: F401,E402

# ---------------------------------------------------------------------------
# Menschen-im-System — collaboration: comments + notifications (§4/§5)
# ---------------------------------------------------------------------------
from application.comment_service import CommentService  # noqa: F401,E402

# ---------------------------------------------------------------------------
# COMP-AS-022 — EffectivePermissionService (ADR-01, issue #722)
# ---------------------------------------------------------------------------
from application.effective_permission_service import (  # noqa: F401,E402
    EffectivePermission,
    EffectivePermissionService,
)

# ---------------------------------------------------------------------------
# COMP-AS-020 Semantic Glossary
# ---------------------------------------------------------------------------
from application.glossary_service import GlossaryService, GlossaryTermDTO  # noqa: F401,E402
from application.notification_service import NotificationService  # noqa: F401,E402

# ---------------------------------------------------------------------------
# COMP-AS-008 ReqIF 1.2 export (REQ-146)
# ---------------------------------------------------------------------------
from application.reqif_export_service import ReqifExportService  # noqa: F401,E402

# ---------------------------------------------------------------------------
# COMP-AS-008b ReqIF 1.2 import (REQ-147)
# ---------------------------------------------------------------------------
from application.reqif_import_service import (  # noqa: F401,E402
    ReqifEntityReport,
    ReqifImportResult,
    ReqifImportService,
    ReqifParseError,
)
from application.services_step2 import (  # noqa: F401,E402
    BaselineFacade,
    BaselineTagValidationError,
    ExportResult,
    ExportService,
    ImportResult,
    ImportRowError,
    ImportService,
    QueryParser,
    SUBSCRIBED_EVENT_TYPES,
    SearchHit,
    SearchResult,
    SearchService,
    WebhookDispatcher,
    WorkflowFacade,
    WorkspaceService,
    get_webhook_dispatcher,
)

# ---------------------------------------------------------------------------
# Step-3 re-export (COMP-AS-013..015) — DO NOT modify above this line
# ---------------------------------------------------------------------------
from application.services_step3 import (  # noqa: F401,E402
    AdrDTO,
    AdrService,
    IssueDTO,
    IssueService,
    RiskDTO,
    RiskService,
)

# ---------------------------------------------------------------------------
# Step-4 re-export (COMP-AS-017..018) — DO NOT modify above this line
# ---------------------------------------------------------------------------
from application.services_step4 import (  # noqa: F401,E402
    ChangeRequestDTO,
    ChangeRequestService,
    ChangeRequestValidator,
    TestRunService,
    VALID_RESULT_STATUSES,
)

# ---------------------------------------------------------------------------
# ADR-019 — generic proposal lifecycle facade (WP2)
# ---------------------------------------------------------------------------
from application.suggestion_service import SuggestionService  # noqa: F401,E402

# ---------------------------------------------------------------------------
# ADR-032 — capture path ("text in, suggestions out", plan P2/P3)
# ---------------------------------------------------------------------------
from application.capture_service import CaptureService  # noqa: F401,E402

# ---------------------------------------------------------------------------
# Plan F F4.4 — additive baseline rollback (ADR-025)
# ---------------------------------------------------------------------------
from application.baseline_rollback_service import (  # noqa: F401,E402
    BaselineRollbackService,
    RollbackResult,
)

# ---------------------------------------------------------------------------
# Issue #2329 — TestPlan (ISTQB CTAL-TM test strategy artifact)
# ---------------------------------------------------------------------------
from application.test_plan_service import (  # noqa: F401,E402
    TEST_PLAN_ITEM_TYPE,
    TestPlanService,
)

__all__ = [
    # Step-1 services
    "ArtifactService",
    "RequirementService",
    "ArchitectureService",
    "TestService",
    "TraceLinkService",
    "PresetPolicyService",
    # COMP-AS-016
    "DomainEventBus",
    "DomainEvent",
    "get_event_bus",
    "poll_and_dispatch",
    # DTOs
    "TreeNodeDTO",
    "RequirementDTO",
    "DecompositionResultDTO",
    "SimilarRequirementDTO",
    # Exceptions
    "PermissionDeniedError",
    "NotFoundError",
    "ValidationError",
    "BaselineGateBlockedError",
    "OptimisticLockError",
    "LlmNotConfiguredError",
    "PgVectorUnavailableError",
    # Base (for Steps 2+3 inheritance)
    "ServiceBase",
    # Registry (for extension)
    "_registry",
    # Constants
    "VALID_LINK_TYPES",
    "MANUAL_LINK_TYPES",
    # Helpers
    "get_preset_policy_service",
    # Step-2 services (COMP-AS-006..011)
    "BaselineFacade",
    "BaselineTagValidationError",
    "WorkflowFacade",
    "ExportService",
    "ExportResult",
    "ImportService",
    "ImportResult",
    "ImportRowError",
    "SearchService",
    "SearchResult",
    "SearchHit",
    "QueryParser",
    "WebhookDispatcher",
    "SUBSCRIBED_EVENT_TYPES",
    "get_webhook_dispatcher",
    # Step-3 services (COMP-AS-013..015)
    "AdrService",
    "AdrDTO",
    "RiskService",
    "RiskDTO",
    "IssueService",
    "IssueDTO",
    # Step-4 services (COMP-AS-017..018, COMP-AS-021)
    "TestRunService",
    "VALID_RESULT_STATUSES",
    "ChangeRequestService",
    "ChangeRequestDTO",
    "ChangeRequestValidator",
    # Issue #2329 — TestPlan (ISTQB CTAL-TM)
    "TestPlanService",
    "TEST_PLAN_ITEM_TYPE",
    # COMP-AS-019 (REQ-L2-AS-032, REQ-L1-040)
    "ArtifactDiffService",
    # COMP-AS-020 Semantic Glossary
    "GlossaryService",
    "GlossaryTermDTO",
    # COMP-AS-008 ReqIF 1.2 export (REQ-146)
    "ReqifExportService",
    # COMP-AS-008b ReqIF 1.2 import (REQ-147)
    "ReqifImportService",
    "ReqifImportResult",
    "ReqifParseError",
    "ReqifEntityReport",
    # Datenmodell-Konsolidierung Phase 5 — ArtifactVersionService
    "ArtifactVersionService",
    # Menschen-im-System — collaboration (§4/§5)
    "CommentService",
    "NotificationService",
    # COMP-AS-022 — effective permission resolution (ADR-01, #722)
    "EffectivePermissionService",
    "EffectivePermission",
    # ADR-019 — generic proposal lifecycle (WP2)
    "SuggestionService",
    "ProducerContextRequiredError",
    # ADR-032 — capture path (plan P2/P3)
    "CaptureService",
    # Plan F F4.4 — additive baseline rollback (ADR-025)
    "BaselineRollbackService",
    "RollbackResult",
]
