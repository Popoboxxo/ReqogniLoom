# ReqFlow — Codebase-Übersicht (IST-Zustand)

> **Zweck:** Code-genaues Inventar der `backend/`- und `frontend/`-Bereiche (exportierte API, Module, Flows) als Nachschlagewerk für Mitwirkende und Agenten. Kein Wunschzustand, kein Architektur-Entwurf — nur was im Repository steht.
> **Stand:** `1.9.0-beta.18` (Beta-Ziel; Code-Stand des vermessenen Checkouts: `1.9.0-beta.18`)
> **Letzte Aktualisierung:** 2026-12-29
> **Datenquelle:** eigener Checkout von `main` (Basis `6952ab165`), Dateien und Manifeste direkt gelesen (u. a. `docs/agent-templates/tool-manifest.json`, `.github/workflows/ci.yml`, `backend/application/*`, `backend/workflow/item_types.py`, `frontend/src/components/*`); die generierte Funktions- und Artefakt-Inventur steht in [`FEATURE_CATALOG.md`](FEATURE_CATALOG.md); Testzahlen sind Dateizahlen, keine Testergebnisse; Snapshot-Import-Rolle gegen `backend/application/workspace_snapshot_service.py` und `backend/application/tests/test_workspace_snapshot_service.py` geprüft
> **Validierung:** keine vollständigen Testläufe in diesem Durchgang — der `manage.py check`-Stand und die pytest-/Playwright-Ergebnisse gehören in den Release-Report, nicht in dieses Inventar. Gelaufen sind nur die Host-Drift-Guards `scripts/tests/test_doc_number_drift.py` und `scripts/tests/test_feature_catalog_drift.py` (grün)

---

## Übersicht

ReqFlow ist ein Requirements-Management-Tool mit AI- und Systems-Engineering-Support. Die Implementierung folgt einer SE-Kaskade (L0 → L1 → L2 → L3 → L4) mit 20 Django-Apps (`REQFLOW_APPS`) auf dem Backend, einer React-SPA im Frontend, und einer PostgreSQL-Datenbank mit Tenant-Isolation.

**SE-Kaskade:** 9 L1-REQs aus dem v2-Backlog in SE-Phasen 1–6 vollständig zerlegt (15 L2-REQs, 11 Komponenten). 6 REQs als leaf terminiert (Pipeline B), 3 als continue (Pipeline C — ReqIF, Comments, RAG).

**Architektur-Schichten:**
- **Layer 0 (Foundation):** Persistierung, Auth/Tenancy, Konfiguration, Audit
- **Layer 1 (Domain Services):** LLM-Adapter, Traceability, Workflow, Baseline, Diagram, ICD
- **Layer 2 (Orchestration):** `application/*_service.py`-Fassade (108 Services, Single Entry Point)
- **Layer 3 (Interfaces):** REST API + MCP Server (380 Tools, 52 Tool-Gruppen-Präfixe — gemessen gegen `docs/agent-templates/tool-manifest.json`, siehe [api/MCP-SURFACE.md](api/MCP-SURFACE.md) für die Messmethode; zuletzt erweitert um `interview.transitions`/`interview.transition`, #2592)
- **Layer 4 (Frontend):** React-SPA
- **Cross-Cutting:** SeMetrics (Read Model), ResilienceOrchestrator

**Weiterführende Architektur-Dokumente:**
- [Backend Data Model](architecture/BACKEND_DATAMODEL_DESIGN.md)
- [Design Tree View L0-L4 Hierarchy](architecture/DESIGN_TREE_VIEW_L0_L4_HIERARCHY.md)
- [UI Style Guide](architecture/UI_STYLE_GUIDE.md)
- [Feature Catalog](FEATURE_CATALOG.md) — generierte, drift-geprüfte Inventur aller Artefakt-Typen, Funktionsbereiche, REST-Routen, MCP-Tools und UI-Routen

---

## Backend-App-Struktur

### Layer 0: Foundation

#### `persistence/` (ARCH-L1-010)
**Modell:** ORM-Zentrum für alle L1-Entitäten; Tenant-Isolation via Row-Level Security + Custom Manager.

**Exportierte API:**
- `TenantScopedModel` — Base-Klasse mit automatischem `tenant_id`-Injection
- `AuditableModel` — Adds `created_at`, `updated_at`, `created_by`, `updated_by`
- `TenantContext` — Thread-Local Tenant-State
- `TenantContextNotSetError` — Error bei fehlendem Context
- `TenantManager.create()` — Injiziert `tenant_id` aus `TenantContext`
- `atomic_transaction()` — Decorator für DB-Transaktionen

**Zentrale Modelle (alle in `models.py`):**
```python
# Multi-Tenancy
Tenant(id, name, created_at)
User(tenant, email, role, is_active, password_hash)  # password_hash hinzugefügt Wave 7
Role(tenant, name, permissions)

# Core
Workspace(tenant, name, preset)
Artifact(workspace, artifact_type, state, ...)
Requirement(artifact, unique_id, title, description, status, ...)
ArchitectureElement(artifact, level, type_name, ...)
TestCase(artifact, ...)

# Lifecycle & Baseline
WorkflowDefinition(workspace, name, states, transitions)
WorkflowState(artifact, workflow_def, current_state)
Baseline(workspace, name, scope, created_at, created_by)
BaselineItem(baseline, artifact, artifact_version)

# Traceability
TraceLink(source_artifact, target_artifact, link_type)  # 15 Typen: parent-child, derives-from, etc. (backend/traceability/types.py LinkType)

# Audit
AuditLogEntry(tenant, entity_type, entity_id, operation, old_value, new_value, ...)
```

**Test-Coverage:** 1042 Tests (persistence-Anteil: ~150 Unit + Integration-Tests)

---

#### `auth_tenancy/` (ARCH-L1-011)
**Modell:** Authentifizierung (Bearer JWT + API-Key), Autorisierung (RBAC), Tenant-Context-Management.

**Exportierte API:**
```python
from auth_tenancy.rest import AuthTenancyAuthentication, HasOperationPermission
# request.auth_context -> auth_tenancy.context.AuthContext

from auth_tenancy.services import AuthenticationService, AuthorizationService, Operation
from auth_tenancy.context import AuthContext, AuthMethod
```

**Komponenten:**
- `rest.py` — `AuthTenancyAuthentication` (DRF BaseAuthentication): validiert Bearer JWT oder API-Key,
  aktiviert Tenant-Context, baut immutables `AuthContext`; `HasOperationPermission` (DRF BasePermission)
- `services/authentication.py` — `AuthenticationService`: JWT-Validierung, API-Key-Lifecycle
- `services/authorization.py` — `AuthorizationService`: RBAC-Matrix (admin/editor/viewer/approver)
- `services/password_authentication.py` — Login-Flow: Credentials → JWT-Minting
- `jwt_tokens.py` — HS256 Bearer-Token-Codec

**Rollen-Auflösung (REQ-126):**
- Bearer-Token: `claims.roles` aus JWT-Claims. Sind diese leer (neuer User / Rolle nach Login vergeben),
  folgt ein DB-Fallback via `UserRole`-Tabelle — identisch dem API-Key-Pfad.
- API-Key: Claims tragen immer `roles=()` → immer DB-Lookup aus `UserRole`.
- DB-Fallback erfolgt nach Tenant-Aktivierung (tenant-scoped Query via TenantManager).

**Passwort-Login:**
- `POST /api/v1/auth/login/` → JWT + httpOnly-Cookie `reqflow_access` (REQ-052)
- Der `token` im Response-Body ist seit #696 **deprecated** (nur für E2E-/API-Tooling;
  die SPA nutzt ausschließlich das Cookie). Per `AUTH_LOGIN_INCLUDE_BODY_TOKEN=False`
  (Default `True` = unverändertes Verhalten) lässt er sich abschalten; solange er
  ausgeliefert wird, trägt die Response den Header `Deprecation: true` (RFC 9745).
- `manage.py seed_demo` erstellt Admin-Account

**Test-Coverage:** 115+ Tests (auth, RBAC, tenant-isolation, JWT, Rollen-Resolution)

---

#### `presets/` (ARCH-L1-008)
**Modell:** Configurable Rigor — Konfiguriert pro Workspace Feldvalidierung, Sichtbarkeit, Workflows.

**Exportierte API:**
```python
from presets.services import (
    get_preset,                   # PresetInstance für workspace_id
    is_feature_enabled,           # Check ob Feature aktiv (z.B. "approval_workflows")
    get_terminology,              # Lokalisierte Artefakt-Bezeichnungen
    get_rigor_level,              # "minimal", "standard", "extended"
)
from presets.registry import PRESET_REGISTRY
from presets.terminology import TERMINOLOGY_PROFILES
```

**Komponenten:**
- `PresetRegistry` — 3 vordefinierte Presets (Minimal, Standard, Extended)
- `TerminologyProfile` — Lokalisierte Labels pro Zielgruppe (Agile vs. SE)
- `ConfigurableRigorGate` — Middleware/Decorator für Runtime-Validierung

**Presets:**
```python
{
    "minimal": {"approval_required": False, "baseline_scopes": ["document"], ...},
    "standard": {"approval_required": False, "baseline_scopes": ["document", "project"], ...},
    "extended": {"approval_required": True, "baseline_scopes": ["document", "project", "global"], ...}
}
```

---

#### `audit/` (ARCH-L1-012)
**Modell:** Operation-Level Audit Trail (Write-Once Log).

**Exportierte API:**
```python
from audit.services import (
    log_write,                    # log_write(entity_type, entity_id, operation, old_value, new_value, ...)
    query,                        # query(entity_type, entity_id, workspace_id)
)
from audit.writer import AuditWriter
from audit.events import AuditEvent
```

**Komponenten:**
- `AuditLogEntry` Model — Append-Only Persistence
- `AuditWriter` Service — Operation-Level Logging
- `AuditQuery` — Filtered Retrieval (entity, time-range, operation)
- DB-Trigger (Postgres) — Append-Only Enforcement

**Test-Coverage:** 9+ Tests

---

### Layer 1: Domain Services

#### `llm_adapter/` (ARCH-L1-009)
**Modell:** Pluggable LLM-Provider-Abstraktionen für Validation, Decomposition, Generation, Consistency-Checks.

**Exportierte API:**
```python
from llm_adapter.services import (
    validate_artifact,           # LlmCapabilityInterface.VALIDATE → CompletenessScore, Issues
    decompose_requirement,       # LlmCapabilityInterface.DECOMPOSE → List[ChildRequirement]
    check_consistency,           # LlmCapabilityInterface.CONSISTENCY → Bool, Issues
    generate_description,        # LlmCapabilityInterface.GENERATE → String (draft)
)
```

**Komponenten:**
- `LlmCapabilityInterface` — Enum der 4 Capabilities
- `LlmProviderAdapter` (ABC) — Basis für Claude, OpenAI, Ollama
- `GracefulDegradation` — Fallback wenn `LLM_PROVIDER` nicht konfiguriert
- Provider-Impls: `AnthropicAdapter`, `OpenAiAdapter`, `OllamaAdapter`

**Test-Coverage:** 55 Tests grün (Provider-Mocks)

---

#### `traceability/` (ARCH-L1-007)
**Modell:** Traceability-Queries und Link-Management über alle Artefakt-Typen.

**Exportierte API:**
```python
from traceability.services import (
    query,                        # query(source_id, link_type="TRACE_TO") → List[TraceLink]
    coverage,                     # coverage(requirement_id, workspace_id) → Coverage%
    create_trace_link,            # create_trace_link(source, target, link_type)
    collect_trace_graph,          # collect_trace_graph(root_artifact_id) → NetworkX Graph
)
```

**Link-Typen (15, siehe `backend/traceability/types.py:LinkType`):**
- parent-child, derives-from, satisfies, verifies, implements, refines, documents, realizes,
  traces, copy-of, allocated-to, uses-term, decides, decomposes, diagram-ref
- Kein dedizierter `conflicts-with`/`supersedes`-Typ (siehe `traceability/audit/rules/coverage_consistency.py`:
  die Regeln `CONS-P9`/`CONS-P10`, die das prüfen würden, sind deshalb bewusst als `deferred`
  markiert, nicht implementiert)

**Komponenten:**
- `TraceLink` Model (in persistence)
- `TraceabilityQueryService` — Graph-Traversal
- `TraceLinkValidator` — Bidirektionale Konsistenz
- Coverage-Aggregator — Prozentuale Abdeckung

**Test-Coverage:** 13+ Tests

---

#### `traceability/pdf_report_generator.py` (COMP-TE-004, REQ-L1-023)
**Modell:** PDF-Report-Generator für Requirement-Dokumente und Traceability-Matrizen.

**Exportierte API:**
```python
from traceability.pdf_report_generator import (
    generate_pdf_report,            # generate_pdf_report(workspace_id, layout, ctx) → bytes
)
```

**Layouts:**
- `requirement_document` — Formatiertes Anforderungsdokument mit Metadaten
- `traceability_matrix` — Traceability-Matrix mit Link-Typen und Coverage

**Test-Coverage:** 10+ Tests (Integration + PDF-Validierung)

---

#### `workflow/` (ARCH-L1-005)
**Modell:** Konfigurierbare State Machines pro Workspace über WorkflowDefinition.

**Exportierte API:**
```python
from workflow.services import (
    transition,                   # transition(item_id, target_state, change_reason, ctx, *, workspace_id, …) → TransitionResult
    initialize_workflow_states,   # initialize_workflow_states(item_ids, item_type, workspace_id, ctx) → list[WorkflowItemState]
    get_available_transitions,    # get_available_transitions(item_id, item_type, workspace_id) → AvailableTransitions
    initialize_definition,        # initialize_definition(workspace_id, item_type, tenant_id=None) → WorkflowDefinitionDTO
)
```

**Komponenten:**
- `WorkflowDefinition` Model — Konfigurierbar pro Workspace
- `WorkflowState` Model — Artifact-Zustands-Tracking
- `StateTransitionValidator` — Validiert erlaubte Übergänge
- Hooks für ApprovalService, NotificationService (Stubs in v1)

**Default-Preset-Auflösung:** `workflow/item_types.py` registriert **15 feste Entity-Presets** (u. a. `Document` → `document_default`, `TestPlan` → `test_plan_default`) und die **zwei tierabhängigen Typen** (`Requirement`, `WorkItem`). `workflow.services.initialize_definition(...)` nutzt `resolve_default_preset(...)`: Der Workspace-Tier kommt aus `WorkspacePresetConfig.active_tier`, fällt über `Workspace.preset` auf `standard` zurück und wird für `WorkItem` auf `work_item_<tier>` (`minimal|standard|extended`) abgebildet. Das Provisioning in `application/workspace_provisioning.py` liest dieselbe Registrierung.

**Presets beeinflussen:** Ob Approval bei bestimmten Übergängen erforderlich ist

**Test-Coverage:** 9+ Tests

---

#### `baseline/` (ARCH-L1-006)
**Modell:** Snapshot-basierte Baselines auf 3 Scopes (Document, Project, Global).

**Exportierte API:**
```python
from baseline.services import (
    build,                        # build(workspace_id, scope, include_artifacts=[...]) → Baseline
    diff,                         # diff(baseline1_id, baseline2_id) → Diff
    get,                          # get(baseline_id) → Baseline + Items
    list_baselines,               # list_baselines(workspace_id, scope="project") → List[Baseline]
    get_item_at_baseline,         # get_item_at_baseline(artifact_id, baseline_id) → Version-Snapshot
)
```

**Komponenten:**
- `Baseline` Model — Name, Scope, Created-Metadata
- `BaselineItem` Model — Artifact-Version-Snapshot (JSON-Stored)
- `BaselineBuilder` — Snapshot-Sammlung
- `BaselineComparator` — Diff-Engine

**Test-Coverage:** 9+ Tests

---

#### `diagram/` (ARCH-L1-013)
**Modell:** Diagramm-Rendering (SysML, UML, Architektur-Visualisierung), Free-Hand Canvas (COMP-DS-006), Mermaid Live Preview (COMP-DS-007).

**Exportierte API:**
```python
from diagram.services import (
    render_architecture_diagram,  # render(element_id, format="svg") → SVG-String
    render_requirement_tree,      # render(requirement_id) → Tree-Visualisierung
    get_supported_formats,        # ["svg", "png", "puml"]
    # Canvas (COMP-DS-006, REQ-L1-056)
    canvas_auto_save,             # Auto-Save canvas stroke data (IF-L1-058)
    get_canvas_diagram,           # Retrieve canvas + SVG export (IF-L1-060)
    # Mermaid (COMP-DS-007, REQ-L1-057)
    update_mermaid_source,        # Update Mermaid source (IF-L1-059)
    get_mermaid_preview,          # Live preview data (IF-L1-061)
    validate_mermaid_source,      # Validate Mermaid syntax
)
```

**Komponenten:**
- `DiagramRenderer` (ABC) → SVG, PNG, PlantUML-Impls
- `ArchitectureVisualizer` — L1/L2 Element-Layouts
- `TraceGraphVisualizer` — Network-Graph-Rendering
- `CanvasEditor` (COMP-DS-006) — Free-Hand Canvas, JSON stroke data primary format, SVG derived
- `MermaidLiveRenderer` (COMP-DS-007) — Mermaid source validation, persistence, render hints for 5 types (flowchart, sequenceDiagram, classDiagram, stateDiagram, erDiagram)
- `DiagramValidator` (COMP-DS-002) — Type-specific payload validation including canvas strokes and Mermaid source

**Test-Coverage:** 73 Tests grün (42 existing + 31 canvas/mermaid)

---

#### `memory/` (ARCH-L1-017)
**Modell:** AI Long-Term Memory Storage mit pluggable Backends (pgvector/HNSW, Honcho), konsolidiertem Digest (RFC #1002 F6) und 2D-PCA-Visualisierung für Clustering.

**Exportierte API (Memory Models + Backends + Digest + Projector):**
```python
from memory.models import (
    MemoryEntry,                  # Unified fact store (Scopes user/workspace/artifact), Tabelle mem_memory_entry
    WorkspaceMemorySettings,      # Per-workspace enable/disable toggle
    SystemMemorySettings,         # System-wide override (Django superuser only)
)
from memory.backends import (
    MemoryBackend,                # ABC für pluggable Backends
    PgvectorMemoryBackend,        # Default: PostgreSQL pgvector + HNSW
    MemoryHealth,                 # {ok, backend, detail, degraded}
    MemoryDigest,                 # {text, generated_at, backend, degraded, derivation_status, derived_count} (RFC #1002 F6 / AP-B5.1)
)
from memory.honcho_backend import HonchoMemoryBackend
from memory.health import envelope, health_view   # {backend, ok, detail, degraded, digest_available, derivation_status}
from memory.projector import MemoryProjector      # PCA 2D projection + clustering
```

**Komponenten:**
- `models.py` — `MemoryEntry` (Tabelle `mem_memory_entry`; Scopes `user`/`workspace`/`artifact`, Embeddings + HNSW-Index, `superseded_by`-FK), `WorkspaceMemorySettings`, `SystemMemorySettings`
- `backends.py` — `MemoryBackend` (ABC) + `PgvectorMemoryBackend` (Default) + `MemoryDigest`/`MemoryHealth`; Registry via `register_memory_backend()`/`get_memory_backend()`
- `honcho_backend.py` — `HonchoMemoryBackend`: optionales externes Backend; führt einen lokalen Mirror in `mem_memory_entry` (`backend_ref` = Honcho-Conclusion-id)
- `health.py` — Response-Envelope (`envelope()`/`health_view()`) mit `{backend, ok, detail, degraded, digest_available, derivation_status}` (F9/F6/AP-B5.1). Scope-loses `derivation_status` (`ok|none|failed|unsupported|unknown`): pgvector `unsupported`, honcho `unknown` (Per-Scope-Wahrheit nur im Digest)
- `policy.py` — `MemoryPolicy` (Scope-/Rollen-Matrix); `ratelimit.py` — Write-Rate-Limit
- `context_builder.py` — Baut Speicherkontext aus Live-Daten
- `projector.py` — PCA-2D-Projektion + Ähnlichkeits-Clustering (HNSW-nah)
- `tasks.py` — Async Consolidation/Embedding Tasks (Celery)
- `memory_rest.py` — REST-Adapter (siehe Layer 3)

**Backend-Vertrag (RFC #1002):** Zwei Methodengenerationen auf `MemoryBackend` — die ursprüngliche Fassade (`upsert`/`query`/`list_recent`/`forget`/`health_check`) und die kanonische Store-API (`write`/`list_entries`/`count`/`delete_entry`/`delete_scope`/`health`/`digest`). Beide sind abstrakt; die alten Methoden delegieren an die neuen.

**Digest (`digest`, RFC #1002 F6 / Phase 3):**
- `MemoryDigest(text, generated_at, backend, degraded, derivation_status, derived_count)`; `MemoryBackend.digest(tenant_id, scope, scope_id)` ist der einzige Read, der „was erinnert dieser Scope gerade?“ in einem begrenzten, prompt-tauglichen String beantwortet. `derivation_status` (AP-B5.1) ist `ok|none|failed|unsupported|unknown` und beschreibt den **Deriver** (nicht den Read); `derived_count` ist die exakte Anzahl abgeleiteter Conclusions, wenn das Backend sie exakt begrenzen kann, sonst `null` (nie ein erfundener Zählerstand); pgvector liefert immer `unsupported`/`null`.
- `PgvectorMemoryBackend.digest()` rendert deterministisch die neuesten `_DIGEST_MAX_FACTS` = 20 lebenden Fakten (`-created_at, -id`); kein Embedding nötig, Rows mit NULL-Embedding werden mitgerendert.
- `HonchoMemoryBackend.digest()` liest zuerst das abgeleitete Artefakt der Engine (ein `peer.context`-Aufruf, peer-level: representation, sonst peer card — bewusst nicht session-skopiert), dann die Conclusion-Liste (`list_recent`), zuletzt den lokalen Mirror (`list_entries`, ohne Netzwerk).
- **`degraded`-Semantik:** ein Fehler des Backends/Netzwerks setzt `degraded=True`; ein leerer, aber gesunder Scope ist `degraded=False` (F9: „down“ ist nicht „leer“). `digest()` wirft nie — ein Fehler degradiert in das Flag. Nur ein Fehler der letzten Fallback-Stufe liefert einen leeren Text.
- Der Digest-Text ist deterministisch (identischer Zustand → identische Bytes) und trägt bewusst keinen Zeitstempel; `generated_at` steht separat.

**Honcho als Engine (F6):** `HonchoMemoryBackend.write()` legt neben der Conclusion zusätzlich eine stabile Session pro Scope (`s_<peer id>`) an und hängt eine Message mit Provenienz-/Rollen-Metadaten an, damit Honchos Deriver Representations/Cards/Summaries bildet. Der Session-/Message-Pfad ist **fail-open** (Warnung + weiter); der Conclusion-Write und seine `RuntimeError`-Guard bleiben unverändert. Reasoning, Peer-Card, Summary und Dream werden per Scope über `SessionConfiguration` und pro Tenant über `WorkspaceConfiguration` aktiviert (konservatives Get-Modify-Set, pro Backend-Instanz memoized, fail-open). Die LLM-Modell-Pinnung der Honcho-Module kann nicht vom Client aus erfolgen — sie gehört in die Honcho-Server-Deployment-Konfiguration (siehe `deploy/docker-compose.yml`, `.env.example`, `deploy/README.md`).

**Endpoints (siehe REST-API-Sektion):**
- `GET/PUT /api/v1/workspaces/{id}/memory-settings/` — Per-Workspace Toggle
- `GET/PUT /api/v1/system/memory-settings/` — System-Admin Override
- `POST /api/v1/system/memory-settings/reset/` — Reset Overrides
- `GET /api/v1/system/memory/workspaces/` — Workspace-Übersicht
- `DELETE /api/v1/system/memory/workspaces/{id}/` — Workspace-Memory Löschen
- `GET /api/v1/system/memory/entries/` — Live Entries List + Full-Text Filter
- `GET /api/v1/system/memory/projection/` — 2D PCA Projection + Clustering
- `GET/DELETE /api/v1/memory/me/` — User Self-Service
- `GET /api/v1/workspaces/{id}/memory/digest/` — Konsolidierter Workspace-Digest (F6)
- `GET /api/v1/artifacts/{id}/memory/digest/` — Konsolidierter Artifact-Digest (F6)

**Modell-Besonderheiten:**
- `MemoryEntry` speichert Embeddings (Default 384D, pgvector) + `superseded_by`-FK für Consolidation-Historie ohne zu löschen; die früheren getrennten Tabellen `mem_workspace_memory`/`mem_user_tenant_memory` wurden durch die unified Table ersetzt (Migration `0006_drop_legacy_memory_tables`)
- `WorkspaceMemorySettings` folgt der "missing row = default state" Konvention (wie `LlmSettings`, `WorkspaceContextSettings`)
- `SystemMemorySettings` ist eine Deployment-globale Row (Cross-Tenant), nur für Django Superuser editierbar

**Test-Coverage:** 50+ Tests (Models, Backends, Digest, Projector, Consolidation, RLS)

---

#### `icd/` (ARCH-L1-014)
**Modell:** Interface Control Document Management (Versionierung + Breaking-Change-Detection).

**Exportierte API:**
```python
from icd.services import (
    get_icd_versions,            # get_icd_versions(workspace_id) → List[IcdVersion]
    create_icd_version,          # create_icd_version(workspace_id, interfaces=[...], version="1.0")
    detect_breaking_changes,     # detect_breaking_changes(old_version, new_version) → List[Change]
)
```

**Komponenten:**
- `IcdVersion` Model — Immutable Interface-Definitionen
- `InterfaceChange` — Breaking/Non-Breaking Classification
- `IcdValidator` — Konsistenzprüfung

**Test-Coverage:** 12 Tests grün

---

### Layer 2: Orchestration

#### `application/` (ARCH-L1-004)
**Modell:** Domain-Fassade pro Fachbereich (ADR-01: Layer 2 ist die einzige Domain-Fassade). Es gibt **kein** `application/services/`-Paket und **keine** Klasse `ApplicationService` — jede Domäne exportiert einen eigenen `*_service.py`-Service (108 Dateien, siehe `scripts/generate_doc_counts.py`). REST (Layer 3) und MCP (Layer 3) rufen ausschließlich diese Services auf, nie Layer 1 direkt.

**Import-Muster (real):**
```python
from application.artifact_service import ArtifactService
from application.requirement_service import RequirementService
from application.change_request_service import ChangeRequestService
```

**Komponenten (Auszug aus `backend/application/`) — 108 `*_service.py` insgesamt über alle Apps, Tests ausgenommen (Messbasis: `scripts/generate_doc_counts.py`)
- `artifact_service.py` — `ArtifactService`
- `requirement_service.py` — `RequirementService`
- `architecture_service.py` — `ArchitectureService`
- `testcase_service.py` — `TestCaseService`
- `traceability_service.py` — `TraceabilityService` (delegiert zu Layer-1-Service)
- `baseline_service.py` — `BaselineService` (delegiert zu Layer-1-Service)
- `workflow_service.py` — `WorkflowService` (delegiert)
- `validation_service.py` — `ValidationService` (delegiert zu LlmAdapter)
- `decomposition_service.py` — `DecompositionService`
- `consistency_service.py` — `ConsistencyService`
- `audit_service.py` — `AuditService` (delegiert zu audit Layer-0)
- `authorization_service.py` — `AuthorizationService` (delegiert zu auth_tenancy)
- `configuration_service.py` — `ConfigurationService` (delegiert zu presets)
- `metrics_service.py` — `MetricsService`
- `risk_service.py` — `RiskService` (neu Wave 7)
- `issue_service.py` — `IssueService` (neu Wave 7)
- `import_service.py` — `ImportService` (COMP-AS-009, v1.1 CSV-Bulk-Import)
- `test_run_service.py` — `TestRunService` (COMP-AS-017, v1.1 Test-Run-Protokollierung)
- `artifact_diff_service.py` — `ArtifactDiffService` (COMP-AS-019, v1.1 Feld-Level-Diff)
- `memory_admin_service.py` — `MemoryAdminService` (v1.2, Memory Admin UI Phasen 1+5: Workspace-Übersicht, Löschen, Visualisierung)
- `memory_settings_service.py` — `MemorySettingsService` (v1.2, Memory Admin UI Phase 3: System-Settings-Override)
- `workspace_snapshot_service.py` — `WorkspaceSnapshotService`: versionierter Snapshot-Export/-Import (`export_snapshot`/`import_snapshot`, Checksum-Prüfung, ID-Remap) für bestehende oder neu angelegte Workspaces (`new_workspace_name`); legt beim Import in einen neuen Workspace die `admin`-`UserRole` des importierenden Nutzers aktiv an (kein 403 nach dem Import; Test `test_snapshot_import_into_new_workspace_grants_active_admin_role`)

**Signature (Beispiel):**
```python
class ArtifactService:
    def create(self, workspace_id: str, artifact_type: str, data: dict) -> Artifact: ...
    def read(self, artifact_id: str) -> Artifact: ...
    def update(self, artifact_id: str, data: dict) -> Artifact: ...
    def delete(self, artifact_id: str) -> None: ...
    def list(self, workspace_id: str, filters={}) -> List[Artifact]: ...
    def search(self, workspace_id: str, query: str) -> List[Artifact]: ...

class RiskService:
    def query_risks_by_severity(self, workspace_id: str, severity: str, ctx: TenantContext) -> List[Risk]: ...
```

**Extension-Punkte (steps):**
- `services_step2.py` — Zusätzliche Services (wird beim Init leer erzeugt)
- `services_step3.py` — Weitere Erweiterungen (wird beim Init leer erzeugt)

**Test-Coverage:** 165 Tests grün (131 Core + 34 neue v1.1 Tests für ImportService, TestRunService, ArtifactDiffService)

---

#### `application/` — Dokumentansicht, Editier-Policy und Bulk-Update (R1–R7, ADR-026)

Vier Module ergänzen die Service-Schicht für die bearbeitbare Dokumentansicht
(`docs/features/document-reading-view.md`). Sie ändern das Domänenmodell **nicht**:
es gibt weiterhin genau ein `Document`-Artefakt, die Sicht ist eine Lese-/Schreibfläche
darauf (ADR-026, Nachtrag 2026-11-15).

- **`markdown_chapters.py`** — `split_chapters(markdown, *, max_level=MAX_CHAPTER_LEVEL)`
  bzw. `Chapter`: Kapitel sind reine Textverarbeitung der Markdown-Überschriften des
  `body` (ATX und Setext bis Ebene `###`; `####` und tiefer bleibt Fließtext,
  Überschriften in fenced Code-Blöcken zählen nicht). Hierarchische Nummerierung
  (`1`, `1.1`, `1.1.1`), stabiler Anker je Kapitel; Text vor der ersten Überschrift
  wird ein führendes Level-0-Kapitel, ein leerer Body genau ein leeres. Kein
  Kapitel-Modell, keine Persistenz.
- **`document_reading_service.py`** — `DocumentReadingService` +
  `DocumentViewResult` / `DocumentProjectionInfo`: **der einzige Layer-2-Einstieg**
  für die Sicht. Liest Kopf (Identität, Inhaltsfelder, `version`, Workflow-Status,
  Freeze-Buchhaltung), die Kapitel, die Markdown-Fassung (`to_markdown()`) und je
  Feld das Schreiburteil. Schreibt nie.
- **`document_edit_policy.py`** — `resolve_field_permissions(...)`, `EDITABLE_FIELDS_V1`:
  das Urteil je Feld in fester Reihenfolge (erster Treffer gewinnt) —
  `PERMISSION` (RBAC/Item-Permission) → `REPO_EXTERNAL` (`owner_mode = repo_external`,
  bis `adopt` nie beschreibbar) → `FIELD_FROZEN` (`FROZEN_FIELDS` aus
  `document_service.py`: `title, description, body, kind`; `doc_date` und
  `custom_fields` bleiben schreibbar). Rechte sind einschränkend, nie erweiternd.
- **`bulk_update_service.py`** — `BulkUpdateService.apply(...)`: **der einzige neue
  Schreibpfad** dieser Beta. Ein Aufruf, viele Artefakte, **alles oder nichts**
  (eine Transaktion, max. `MAX_ENTRIES = 100` Einträge). Jeder Eintrag läuft durch
  den Dienst **seines Typs** (explizite Dispatch-Tabelle `Document` →
  `DocumentService.update_document`, `Requirement` → `RequirementService.update_requirement`),
  nie durch einen generischen `ArtifactService`-Update. Vorab geprüft wird nur, was
  ein Einzeldienst nicht prüfen kann: Form/Größe der Liste, Existenz + Workspace +
  bekannter Typ, und ob die Feldnamen im Update-Vertrag des Typs vorkommen. Freeze,
  Change-Reason, Syntax und Optimistic Lock bleiben allein Sache der typisierten
  Dienste. Vertrag: `BulkEntry(artifact_id, expected_version, fields)` →
  `BulkUpdateResult(updated[], errors[])`; Fehlercodes sind die der Transports
  (`NOT_FOUND`, `WORKSPACE_MISMATCH`, `UNSUPPORTED_ARTIFACT_TYPE`, `UNKNOWN_FIELD`,
  `CONFLICT`, `FIELD_FROZEN`, `WORKFLOW_FROZEN`, `PERMISSION_DENIED`,
  `VALIDATION_ERROR`).

**Kein zweiter Schreibpfad für Inhalte:** ein einzelnes Feld geht weiterhin über
`DocumentService.update_document` (REST `PATCH /api/v1/documents/{id}/` mit
`If-Match`), der Sammelmodus über `BulkUpdateService` (REST `PATCH
/api/v1/artifacts/bulk-update/`, MCP `artifact.bulk_update`).

---

### Layer 3: Interface Adapters

#### `rest_api/` (ARCH-L1-002)
**Modell:** Django REST Framework ViewSets + Serializers gegen die `application/*_service.py`-Fassade. OpenAPI über `drf-spectacular`.

**Exportierte API (31 ViewSets / 36 Router-Registrierungen):**
```python
# In rest_api/views/
class ArtifactViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/artifacts/
    # GET/PUT/DELETE /api/v1/artifacts/{id}/
    
class RequirementViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/requirements/
    # GET/PUT/DELETE /api/v1/requirements/{id}/
    # @action: GET /api/v1/requirements/{id}/diff/?from_version=0&to_version=2
    # @action: GET /api/v1/requirements/{id}/versions/

class ArchitectureViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/architecture/
    # GET/PUT/DELETE /api/v1/architecture/{id}/
    # @action: GET /api/v1/architecture/{id}/diff/?from_version=0&to_version=2
    # @action: GET /api/v1/architecture/{id}/versions/

class TestCaseViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/testcases/
    # GET/PUT/DELETE /api/v1/testcases/{id}/
    # @action: GET /api/v1/testcases/{id}/diff/?from_version=0&to_version=2

class TraceLinkViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/tracelinks/
    # GET/PUT/DELETE /api/v1/tracelinks/{id}/

class BaselineViewSet(viewsets.ViewSet):
    # GET /api/v1/baselines/?workspace={id}
    # POST /api/v1/baselines/ (create)
    # GET /api/v1/baselines/{id}/diff/?baseline2={id}

class WorkflowDefinitionViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/workflows/

class WorkspaceViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/workspaces/
    # PATCH /api/v1/workspaces/{id}/
    # @action: PATCH /api/v1/workspaces/{id}/preset/
    # @action: GET /api/v1/workspaces/{id}/reports/pdf/?layout=...

class AdrViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/adrs/

class RiskViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/risks/

class IssueViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/issues/

class TestRunViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/test-runs/
    # GET /api/v1/test-runs/{id}/
    # POST /api/v1/test-runs/{id}/results/bulk/

class SearchViewSet(viewsets.ViewSet):
    # GET /api/v1/search/?q=...&workspace_id=...

class ApiKeyViewSet(viewsets.ViewSet):
    # GET    /api/v1/api-keys/          — list keys (metadata only)
    # POST   /api/v1/api-keys/          — create key (plaintext returned ONCE)
    # DELETE /api/v1/api-keys/<pk>/     — revoke key

class CsvImportView(APIView):
    # POST /api/v1/workspaces/{pk}/import/csv/

class RequirementHistoryView(APIView):
    # GET /api/v1/requirements/{pk}/history/

# Canvas/Mermaid sub-resource views (IF-L1-058..061, REQ-L1-056/057)
class CanvasStrokeView(APIView):
    # GET  /api/v1/diagrams/{id}/canvas-strokes/ — retrieve stroke data + SVG
    # POST /api/v1/diagrams/{id}/canvas-strokes/ — append strokes (auto-save)
    # PUT  /api/v1/diagrams/{id}/canvas-strokes/ — replace all strokes

class MermaidSourceView(APIView):
    # GET /api/v1/diagrams/{id}/mermaid-source/ — get Mermaid source code
    # PUT /api/v1/diagrams/{id}/mermaid-source/ — update Mermaid source

class MermaidPreviewView(APIView):
    # GET /api/v1/diagrams/{id}/mermaid-preview/ — rendered preview data

# Memory Management (v1.2, Memory Admin UI Phasen 1–5)
class WorkspaceMemorySettingsView(APIView):
    # GET  /api/v1/workspaces/{id}/memory-settings/ — view settings (any workspace member)
    # PUT  /api/v1/workspaces/{id}/memory-settings/ — toggle enabled (editor/admin)

class SystemMemorySettingsView(APIView):
    # GET /api/v1/system/memory-settings/  — effective config (System-Admin; env fallback)
    # PUT /api/v1/system/memory-settings/  — override (Django superuser only)

class SystemMemorySettingsResetView(APIView):
    # POST /api/v1/system/memory-settings/reset/ — clear all overrides (Django superuser only)

class SystemMemoryWorkspacesListView(APIView):
    # GET /api/v1/system/memory/workspaces/ — Workspace-Übersicht (System-Admin)

class SystemMemoryWorkspacesDeleteView(APIView):
    # DELETE /api/v1/system/memory/workspaces/{id}/ — Löschen (System-Admin)

class SystemMemoryEntriesListView(APIView):
    # GET /api/v1/system/memory/entries/ — Paginated List + Full-Text-Filter (System-Admin, Phase 5)

class SystemMemoryProjectionView(APIView):
    # GET /api/v1/system/memory/projection/ — 2D PCA + Clustering (System-Admin, Phase 5)

class MemorySelfServiceView(APIView):
    # GET    /api/v1/memory/me/ — User's own user-scoped MemoryEntry (any authenticated user, Phase 4)
    # DELETE /api/v1/memory/me/ — Delete (any authenticated user, Phase 4)

class WorkspaceMemoryDigestView(APIView):
    # GET /api/v1/workspaces/{id}/memory/digest/ — konsolidierter Workspace-Digest (RFC #1002 F6, read-only)

class ArtifactMemoryDigestView(APIView):
    # GET /api/v1/artifacts/{id}/memory/digest/ — konsolidierter Artifact-Digest (RFC #1002 F6, read-only)

# Dokumentansicht (R1/R7.1, ADR-026) — Leseobjekt, kein neues Modell
class DocumentViewSet(viewsets.ModelViewSet):
    # GET   /api/v1/documents/{id}/            — Document-Kopf + ETag: "<version>"
    # POST  /api/v1/documents/                 — create (201 + ETag)
    # PATCH /api/v1/documents/{id}/            — ein Feld, If-Match → 412/409 FIELD_FROZEN
    # @action GET /api/v1/documents/{id}/view/ — Kapitel-Leseobjekt (R1)
    #        `?format=markdown` → text/markdown, gleiche Kapitel, gleiches ETag/403/404 (R7.1)

# Test-Strategie-Artefakt (Issue #2329, ISTQB CTAL-TM) — eigener Workflow `test_plan_default`
class TestPlanViewSet(viewsets.ModelViewSet):
    # GET/POST /api/v1/test-plans/
    # GET/PATCH/DELETE /api/v1/test-plans/{id}/
    # MCP-Zwilling: die Gruppe `test_plan` (6 Tools)

# Sammel-Schreibpfad (R3, ADR-026) — PATCH, nicht Teil des ArtifactViewSet-Routers
class ArtifactBulkUpdateView(APIView):
    # PATCH /api/v1/artifacts/bulk-update/
    #   Body {workspace_id, entries: [{artifact_id, expected_version, fields}]}, 1..100
    #   Alles oder nichts; 409 + errors[] (index, artifact_id, code, message, field?)
```

**Auth-Endpoints:**
```python
POST /api/v1/auth/login              # email + password → httpOnly access cookie (reqogniloom_access)
GET  /api/v1/auth/me                 # Current user details via httpOnly access cookie (GET, CSRF-safe)
POST /api/v1/auth/logout             # clears httpOnly access + refresh cookies; requires auth + CSRF
POST /api/v1/auth/refresh/           # PUBLIC: refresh cookie → new access cookie (single-flight silent refresh)
```
Kein Token im Gerätespeicher: der httpOnly-Cookie `reqogniloom_access` wird vom Browser automatisch mitgesendet, unsichere Methoden tragen `X-CSRFToken` aus dem `csrftoken`-Cookie; bei 401 folgt ein single-flight Silent-Refresh über `/auth/refresh/` mit einmaligem Retry. Logout löscht SW-Caches, behält Registrierung (PWA-Install bleibt erhalten).

**Komponenten:**
- `views.py` — 31 ViewSets / 36 Router-Registrierungen (alle CRUD-Operationen)
- `api_key_views.py` — ApiKeyViewSet (Key-Lifecycle: list/create/revoke)
- `auth_views.py` — LoginView, MeView
- `diagram_views.py` — DiagramViewSet
- `diagram_canvas_views.py` — CanvasStrokeView, MermaidSourceView, MermaidPreviewView (IF-L1-058..061)
- `serializers_diagram.py` — Canvas/Mermaid DRF Serializers
- `icd_views.py` — IcdViewSet
- `metrics_views.py` — MetricsViewSet
- `serializers/` — DRF Serializers mit Validation
- `permissions/` — DRF Permission-Klassen (TenantPermission, AdminOnlyPermission)
- `pagination/` — LimitOffsetPagination (default 50, max 500)
- `filters/` — SearchFilter, OrderingFilter
- `openapi.py` — OpenAPI Schema-Generierung (drf-spectacular)

**Settings Integration:**
- `DEFAULT_AUTHENTICATION_CLASSES` → TokenAuthentication
- `DEFAULT_PERMISSION_CLASSES` → TenantPermission
- `AUTO_SCHEMA_CLASS` → drf-spectacular (OpenAPI 3.0)

**Test-Coverage:** 30+ Tests (Endpoint-Integration + PDF-Report + CSV-Import)

---

#### `mcp_server/` (ARCH-L1-003)
**Modell:** MCP-Server (JSON-RPC 2.0) mit Tool-Gruppen, direkt gegen die `application/*_service.py`-Fassade (ADR-01). **380 Tools in 52 Gruppen-Präfixen** (+2 seit der `1.9.0-beta.18`-Messung: `interview.transitions`/`interview.transition`, #2592) (gemessen 2026-12-12 gegen `docs/agent-templates/tool-manifest.json`, zuletzt Stand `1.9.0-beta.18`; zuletzt erweitert um die drei `saved_view.*`-Schreib-Tools (`saved_view.create`, `saved_view.update`, `saved_view.delete` — die MCP-Zwillinge von `POST /api/v1/saved-views/`, `PATCH`/`DELETE /api/v1/saved-views/{id}/`; Owner oder Workspace-Admin, stale `expected_version` → 409, fremder Workspace → 404, kein neues Präfix; 333 -> 336), danach um die 22 Wave-2-Write-Tools der #2233-REST⇄MCP-Parität (`document.confirm_projection` — aus dem READ-klassifizierten `document.projection_status` herausgelöst —, `icd.outdate`/`icd.reactivate`/`icd.parameter_create`/`update`/`delete`, `test.run_update`, `comment.delete`, `milestone.delete`, `memory.entry_update`, `adr.supersede`, `prompt_template.reset`/`slot_delete`, `requirement.release`, `architecture.release`, `traceability.bulk_create_link`/`delete_link`, `diagram.canvas_strokes`, `artifact.create`/`update`/`delete`; alle mit REST-Zwilling, kein neues Präfix; 336 -> 358), danach um die acht Wave-3-Tools der [#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214)-REST⇄MCP-Parität (sechs `workspace.*`-Konfigurations-Writes — `workspace.update`, `workspace.set_preset`, `workspace.set_tiers`, `workspace.set_review_policy`, `workspace.context_graph_settings`, `workspace.rebuild_context_graph`, alle ADMIN-Tier — und die beiden Accept-Hälften der KI-Vorschauen `needs.accept_derived_requirements` / `requirement.accept_decomposition`; die 26 offenen Write-Operationen der Wave 2 sind damit vollständig klassifiziert, kein neues Präfix; 358 -> 366), davor um die drei `glossary.reference_*`-Tools (`glossary.reference_resolve`, `glossary.reference_insert`, `glossary.reference_upgrade_to_head` — die MCP-Zwillinge der REST-Aktionen `POST /api/v1/glossary/references/resolve/`, `.../insert/` und `.../upgrade-to-head/`: zwei Reads (nur SELECTs) und ein Write (TraceLink), kein neues Präfix; 330 -> 333), davor um `change_request.adopt_finding`, den MCP-Zwilling des REST-Adopt-Pfads `POST .../impact-findings/{finding_id}/adopt/` ([#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214), Editor+, kein Human-Session-Gate, AC-27; 329 -> 330, kein neues Präfix), davor um `audit.remediate`, den MCP-Zwilling des REST-Adopt-Pfads `POST .../audit/remediate/` ([#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233)-Follow-up, 328 -> 329, kein neues Präfix), davor um die `workspace.create`/`workspace.clone`-Twins (326 -> 328, keine neuen Präfixe), davor um die fünf generischen `artifact.*`-Lifecycle-Tools ([#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233): `artifact.transitions`, `artifact.transition`, `artifact.history`, `artifact.versions`, `artifact.diff` — vier Reads plus ein Write-Tool, keine neuen Präfixe), davor um die drei read-only `prompt_template`-Validierungsstufen ([#2264](https://github.com/Popoboxxo/ReqogniLoom/issues/2264), 318 -> 321), davor um die `saved_view`-Gruppe (`saved_view.list`/`saved_view.apply`, Tabellenansicht Slice 3), davor um die Introspektions-Gruppe `tool` (`tool.list_groups`) aus MCP-Modernisierung Phase D, davor `artifact.bulk_transition` ([#1872](https://github.com/Popoboxxo/ReqogniLoom/issues/1872), Write-Tool der Tabellenansicht) und `artifact.bulk_update` als Write-Tool der Dokumentansicht (keine neuen Präfixe), davor die Summary-Gruppe `summary` (`summary.get`/`summary.refresh`, #1793), davor `allocation.query`, die `group`-Gruppe, `milestone`, `work_item`, `document` und die Statistik-Gruppe `metrics`; siehe `docs/api/MCP-SURFACE.md`. Die vollständige, generierte Tool-Liste inkl. `inputSchema` steht in `docs/agent-templates/tool-manifest.json`.)

> **Zahlen nicht aus diesem Dokument übernehmen.** Die Werkzeuganzahl ändert sich mit jedem neuen Tool; maßgeblich sind `tool-manifest.json` und die Messmethode in [`docs/api/MCP-SURFACE.md` §1](api/MCP-SURFACE.md#1-catalogue-size) (`tools/list` per `curl` oder offline `manage.py export_tool_manifest`). Die Aufzählung im Absatz oben endet bei 366 Tools / 50 Präfixen (Stand des letzten dortigen Nachtrags); seither sind 9 Tools und ein Präfix hinzugekommen. Die vollständige, nach Präfix gruppierte Liste steht in [`docs/FEATURE_CATALOG.md`](FEATURE_CATALOG.md) §6. Die früheren Angaben in diesem Dokument (143, 171, 172, 212, 215) waren Kopien ohne Nachmessung; die CI-Guards `test_tool_manifest_drift.py`, `test_entity_surface_parity.py` und `scripts/tests/test_feature_catalog_drift.py` verhindern inzwischen, dass eine Zahl still veraltet.

**Exportierte API (Kern-Gruppen, Auszug):**

**Group 1: Requirements (18 Tools)**
```
requirement.create        # workspace_id, title, … → Requirement
requirement.get           # id → Requirement
requirement.query         # workspace_id, filters → List[Requirement]
requirement.update        # id, data, expected_version → updated Requirement
requirement.outdate       # id, reason → soft-deleted Requirement
requirement.reactivate    # id → restored Requirement
requirement.decompose     # requirement_id, workspace_id → decomposition draft
requirement.derive        # parent_requirement_id → derived Requirement
requirement.validate      # requirement_id → validation report
requirement.check_consistency / .check_consistency_status
```

**Group 2: Architecture (11 Tools)**
```
architecture.create          # workspace_id, title, element_type, … → Element
architecture.get             # id → Element
architecture.query           # workspace_id, parent_id → List[Element]
architecture.update          # id, data, expected_version → updated Element
architecture.link            # arch_id, target_id, link_type → TraceLink
architecture.decompose       # element_id → decomposition proposal (preview)
architecture.decompose_commit
architecture.outdate / architecture.reactivate
```

**Group 3: Tests (16 Tools, TestCase *and* TestRun)**
```
test.get / test.query / test.create / test.update    # TestCase CRUD
test.link                    # test_id, req_id → 'verifies' TraceLink
test.mark_reviewed           # test_case_id, reviewed → in-content review flag
test.outdate / test.reactivate
test.derive_from_requirement # mode="preview" | "write" (AI draft, #424 provenance)
# --- TestRun: the 4-phase execution record (REQ-L2-AS-030) ---
test.run_create              # workspace_id, name, ci_job_id?, test_case_ids?
test.run_list                # workspace_id, status?, limit? → runs, newest first (#1080)
test.run_get                 # run_id → run + per-TestCase result rows
test.run_report_results      # run_id, results[] → recorded rows (upserted)
test.run_complete            # run_id → finalized run (aggregate status + finished_at)
```

**Group 4: Traceability (9 Tools)**
```
traceability.create_link      # source_id, target_id, link_type → TraceLink ID
traceability.query           # artifact_id, direction="both" → List[TraceLink]
traceability.suggest_links   # artifact_id → link-type suggestions
traceability.coverage        # workspace_id → coverage summary
traceability.vcrm            # workspace_id, format=json|csv → VCRM matrix (MCP-only)
```

**Group 5: Memory (16 Tools)**
```
memory.query            # Semantic search over workspace or user-tenant memory
memory.list             # List recent memory entries (workspace or user-tenant scoped)
memory.get              # One entry by id (RFC #1002 PR B)
memory.write            # Create an entry explicitly (scope=workspace|user|artifact)
memory.forget           # Delete a memory entry (ownership/admin-gated)
memory.digest           # Consolidated digest of one scope (RFC #1002 F6, read-only)
memory.ask              # Natural-language answer from one scope (REQ-192, write-gated: LLM call)
```

**Komponenten:**
- `tool_registry.py` — Registry, Rollen-/Scope-Gate, Tool-Gruppen-Registrierung
- `api_key_policy.py` — per-Key-Policy (`scope` als Grenze, `tool_groups` als Manifest-Kuration; liest über `auth_tenancy.services.authentication.load_api_key_policy_row`)
- `tools/` — ein Modul pro Tool-Gruppe (jede Gruppe eine `BaseToolGroup`-Subklasse, siehe `tools/base.py`)
- `tools/resources.py` / `tools/prompts.py` — MCP-Capabilities `resources/*` und `prompts/*` als interne Pseudo-Tools (`resource.*`, `prompt.*`) mit leerem `get_tool_schemas()`, dadurch unsichtbar in `tools/list`
- `protocol_handler.py` — JSON-RPC 2.0 Dispatch (`initialize`, `tools/list`, `tools/call`, `resources/*`, `prompts/*`), Revisions-Negotiation
- `views.py` / `urls.py` — HTTP- und SSE-Transport (`Mcp-Session-Id`, SSE-Antwort auf POST, `DELETE`)
- `sse_pubsub.py` — SSE-Bus und Session-Key-Bindung
- `workspace_scope.py` — Workspace-Scoping des Read-Gates

**Test-Coverage:** siehe [`docs/api/MCP-SURFACE.md`](api/MCP-SURFACE.md) und `backend/mcp_server/tests/`

---

### Cross-Cutting: Analytics & Resilience

#### `se_metrics/` (ARCH-L1-015)
**Modell:** Read-Model über audit, traceability, workflow, application für KPI-Aggregation.

**Exportierte API:**
```python
from se_metrics.services import (
    get_requirement_coverage,     # workspace_id → Coverage%
    get_defect_trend,            # workspace_id, days=30 → Trend
    get_risk_metrics,            # workspace_id → {high: n, medium: m, low: l}
    get_approval_cycle_time,     # workspace_id → avg_days
    query_metrics,               # workspace_id, metric_keys → MetricsSnapshot
)
```

**Komponenten:**
- `aggregators/` — Coverage, Defect, Risk, ApprovalCycle Aggregators
- `cache/` — Redis-Cache (optional, Celery-async in v2)
- `models.py` — MetricsSnapshot, TrendPoint (ggf. nur temporary cache)

**Test-Coverage:** 69 Tests grün

---

#### `resilience/` (ARCH-L1-016)
**Modell:** Cross-Cutting Retry/Circuit-Breaker/Timeout-Orchestrierung.

**Exportierte API:**
```python
from resilience.services import (
    with_retry,                   # Decorator: retry(max_attempts=3, backoff_factor=2)
    with_circuit_breaker,         # Decorator: circuit_breaker(failure_threshold=5)
    with_timeout,                 # Decorator: timeout(seconds=30)
)
```

**Komponenten:**
- `decorators/` — Retry, CircuitBreaker, Timeout Decorators
- `models.py` — CircuitBreakerState, RetryPolicy (persistent state)
- `exceptions/` — CircuitBreakerOpen, TimeoutError

**Test-Coverage:** 31 Tests grün

---

### Layer 4: Frontend

#### `frontend/` (ARCH-L1-001)
**Stack:** React 19 + TypeScript + Vitest + react-i18next

**Struktur:**
```
frontend/
  src/
    index.tsx                     # React Entry-Point (ReactDOM.render)
    App.tsx                       # Root Component
      api/
      client.ts                   # Fetch-Client: httpOnly-Cookie + CSRF, Single-Flight-Refresh
      requirements.ts             # API-Wrapper für Requirements
      architecture.ts             # API-Wrapper für Architecture
      artifacts.ts                # API-Wrapper für Artifacts
      tracelinks.ts               # API-Wrapper für Traceability
      workspaces.ts               # API-Wrapper für Workspace-CRUD
      diagrams.ts                 # API-Wrapper für Diagramme + Canvas-Strokes + Mermaid-Source/Preview
      index.ts                    # Re-exports
    components/
      DashboardViews/             # Dashboard-Container
        useDashboardData.ts        # Custom Hook für Dashboard-Daten
      RequirementEditors/         # Requirement-CRUD
        useRequirementData.ts      # Custom Hook
        useRequirementGroups.ts    # Gruppen als Pseudo-Ordner + Mitgliedschaften (eine Quelle für Liste und Dialoge)
        GroupManager.tsx           # Gruppenverwaltung (nur editor) im Dialog
        AddToGroupDialog.tsx       # Zeilenaktion „Zu Gruppe hinzufügen" (Dialog, ein Requirement, optional neue Gruppe)
      ArchitectureEditors/        # Architecture-CRUD
        useArchitectureData.ts     # Custom Hook
      ArtifactDiff/               # Visueller Artefakt-Diff (side-by-side + unified)
        ArtifactDiff.tsx
      CsvImport/                  # CSV-Bulk-Import UI
        CsvImport.tsx
      TestRuns/                   # Test-Run-Ansicht mit Ergebnisliste
        TestRuns.tsx
      Documents/                  # Dokument-Artefakt + explizite Lese-/Inline-Bearbeitungsansicht (ADR-026, Route /documents und /documents/:id in NavigationShell)
        Documents.tsx             # Liste + Detail (SplitView); Start im Lese- und Wechsel in den Bearbeitungsmodus
        DocumentReadingView.tsx   # Leseobjekt mit `presentationMode: read|edit`; Kopf, Felder, Kapitel, Speicherleiste
        DocumentReadingChapters.tsx # Kapitel + Inhaltsverzeichnis (Anker kommen aus dem Backend)
        DocumentFieldEditor.tsx   # Inline-Editor je Feld (nur wenn `fields[].editable`)
        DocumentSaveBar.tsx       # Speichern: sofort (ein Feld) oder gesammelt (ein Stapel)
        useDocumentDrafts.ts      # Entwürfe + zwei Speichermodi (immediate/batch), 412/409-Mapping
        Documents.module.css      # enthält den `@media print`-Block der Sicht
      WorkflowEditor/             # Workflow-Management für Workspace und globale Defaults
        WorkflowEditorPage.tsx    # /workflows/:entityType; Link zu System Settings → Workflow Defaults
        constants.ts              # Document: document_default; WorkItem: work_item_<tier>; typabhängige Preset-Auswahl
      ConnectionView/             # Verbindungsansicht, fünf Modi (Default "trees", Route /connections)
        AllocationTreesRenderer.tsx # Zwei-Baum-Modus: Requirements links, Architektur rechts, Kanten dazwischen
        useAllocationSelection.ts   # Zeilenauswahl und gesperrte Zeilen (eine Wahrheit für die Seite)
        allocation-trees.ts         # Baumaufbau + Allokationskanten, reine Funktionen
        edge-geometry.ts            # Messung → SVG-Pfade der Kanten (nur gemountete Zeilen)
      DiagramView/                  # Diagram-CRUD + Traceability-Sidebar
      canvas/                       # Free-Hand Canvas Editor (Fabric.js v6)
        CanvasEditor.tsx
        CanvasEditor.test.tsx
      mermaid/                      # Mermaid Code-Editor + Live-Preview
        MermaidEditor.tsx
        MermaidEditor.test.tsx
      AdrList/                    # ADR-Liste (Architecture Decision Records)
        AdrList.tsx
      RiskList/                   # Risiko-Liste
        RiskList.tsx
      IssueList/                  # Issue-Liste
        IssueList.tsx
      BaselinesView/              # Baseline-Verwaltung und Diff-Viewer
      TraceabilityView/           # Trace-Link-Visualisierung
      NavigationShell/            # Sidebar, Workspace-Switcher, globale Suche
        BannerStack.tsx            # Rendert globales System-Banner + Workspace-Banner (session-scoped Dismiss)
      shared/WorkspaceTree/       # Gemeinsamer Baum (Requirements/Architektur/Verbindungsansicht)
        tree-drag.ts               # `classifyTreeDrop`: ein Drop-Ziel wird an genau einer Stelle klassifiziert (Elternwechsel, Umsortieren, Gruppenordner)
      WorkspaceSettings/          # Workspace-Settings (Preset, Terminologie, Sprache)
        WorkspaceBannerSection.tsx # Workspace-Banner-Verwaltung (Workspace-Admin oder System-Admin)
    context/
      index.ts                    # React Context (Auth, Tenant, Presets, Workspace)
    types/
      index.ts                    # TypeScript Interfaces (Artifact, Requirement, etc.)
    i18n/
      index.ts                    # i18next Config (DE/EN)
      locales/de.json             # Deutsche Übersetzungen
      locales/en.json             # Englische Übersetzungen
    test/
      setup.ts                    # Vitest Setup
    styles/
      tokens.css                  # CSS Custom Properties (Design Tokens)
      global.css                  # Global Styles
      components/
        CanvasEditor.module.css   # Canvas Editor Styles
        MermaidEditor.module.css  # Mermaid Editor Styles
  package.json                    # Dependencies (React, Vite, react-i18next, Fabric.js, mermaid.js, CodeMirror 6, etc.)
  vitest.config.ts                # Vitest Config
```

**Key Components (18 hauptsächliche):**
1. `DashboardViews` — Übersichts-Dashboards (Requirements, Architecture, Tests)
2. `RequirementEditors` — Requirement-Create/Edit/Delete Forms
3. `ArchitectureEditors` — Architecture-Element-Editor
4. `TraceabilityView` — Trace-Link-Visualisierung und Create-Formular
5. `BaselinesView` — Baseline-Verwaltung und Diff-Viewer
6. `NavigationShell` — Sidebar mit Workspace-Switcher, globaler Suche; inkl. `BannerStack` (System-/Workspace-Banner-Anzeige, v1.7.0)
7. `WorkspaceSettings` — Workspace-Settings (Preset, Terminologie, Sprache); inkl. `WorkspaceBannerSection` (Workspace-Banner-Verwaltung, v1.7.0)
8. `ArtifactDiff` — Visueller Artefakt-Diff (side-by-side + unified, Feld-Highlighting)
9. `CsvImport` — CSV-Bulk-Import UI
10. `TestRuns` — Test-Run-Ansicht mit Ergebnisliste
11. `AdrList` — ADR-Liste (Architecture Decision Records)
12. `RiskList` — Risiko-Liste
13. `IssueList` — Issue-Liste
14. `canvas/CanvasEditor` — Free-Hand Canvas Editor (Fabric.js v6, REQ-L1-056)
15. `mermaid/MermaidEditor` — Mermaid Code-Editor mit Live-Preview (CodeMirror 6 + mermaid.js, REQ-L1-057)
16. `Documents/DocumentReadingView` — Dokumentansicht mit explizitem `read|edit`-Modus: `read` rendert Kapitel statisch, `edit` aktiviert Inline-Editoren und Speicherleiste; Kapitel aus `GET /documents/{id}/view/`, Feldsperren aus dem Urteil des Backends (`docs/features/document-reading-view.md`)
17. `ConnectionView` — Verbindungsansicht mit fünf Modi; Default `trees` rendert `AllocationTreesRenderer` (zwei Bäume, Kanten-Overlay, Filterleiste mit „Weitere Filter"-Popover, Kantenschalter `ui.connection_view.show_edges`, `docs/features/connection-view-trees.md`)
18. `WorkflowEditor/WorkflowEditorPage` — Workspace- und Global-Workflow-Management inkl. `Document` (`document_default`), `WorkItem` (`work_item_<tier>`), typabhängiger Preset-Auswahl und Link zu System Settings → Workflow Defaults

**Hooks:**
- `useDashboardData()` — Fetch via `api/requirements`, caching
- `useRequirementData(id)` — Load single requirement
- `useArchitectureData(id)` — Load architecture element
- `useAuthContext()` — Auth-State (Token, CurrentUser, Tenant)
- `useWorkspaceContext()` — Workspace-State, Preset, Terminologie
- `useAllocationSelection(requirements)` — Auswahl-/Sperr-Zustand der Verbindungsansicht (eine Wahrheit für beide Bäume)
- `useDocumentDrafts(reading, …)` — ungespeicherte Feld-Entwürfe der Dokumentansicht, zwei Speichermodi: `saveField` (ein `PATCH /documents/{id}/` mit `If-Match`) und `saveAll` (ein `PATCH /artifacts/bulk-update/`), Status `clean|dirty|saving|conflict|error`

**Präferenz-Schreibpfad:** Nutzer-Präferenzen (u. a. `ui.connection_view.show_edges`, `ui.connection_view.filters_expanded`, `ui.connection_view.saved_views`) laufen über `api/preference-values.ts` und werden per `PATCH` mit `keepalive: true` (`api/client.ts`) geschrieben, damit ein Reload den Klick nicht verliert; Schreibvorgänge serialisiert `api/preference-write-queue.ts` (Last-Click-Wins). Kein Client-Speicher-Fallback.

**i18n:** DE/EN via react-i18next (Übersetzungen in `locales/de.json`, `locales/en.json`)

**Test-Coverage:** 467 Frontend-Testdateien (`*.test.ts`/`*.test.tsx` unter `frontend/src/`, Dateizahl gemessen 2026-12-03); Vitest für Unit-Tests; 105 E2E-Spec-Dateien unter `e2e/tests/` (Playwright/Chromium, 4 CI-Shards)

---

## Konfigurations-Referenzen

### settings.py (Key-Variablen)

```python
# Database
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME', 'reqflow'),
        'USER': os.getenv('DB_USER', 'postgres'),
        'PASSWORD': os.getenv('DB_PASSWORD', ''),
        'HOST': os.getenv('DB_HOST', 'localhost'),
        'PORT': os.getenv('DB_PORT', '5432'),
    }
}

# Installed Apps (17 + Django standard; +1 v1.2)
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'rest_framework',
    'drf_spectacular',
    'persistence',
    'auth_tenancy',
    'presets',
    'audit',
    'llm_adapter',
    'traceability',
    'workflow',
    'baseline',
    'memory',  # v1.2: AI Long-Term Memory
    'application',
    'rest_api',
    'mcp_server',
    'diagram',
    'icd',
    'se_metrics',
    'resilience',
]

# Authentication
AUTHENTICATION_BACKENDS = [
    'django.contrib.auth.backends.ModelBackend',
]
AUTH_JWT_SECRET = os.getenv('AUTH_JWT_SECRET', 'dev-secret-key')
AUTH_JWT_ALGORITHM = 'HS256'
AUTH_JWT_EXPIRY = 3600  # 1 hour
DEMO_ADMIN_PASSWORD = os.getenv('DEMO_ADMIN_PASSWORD', 'admin12345')

# DRF Config
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.TokenAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'auth_tenancy.rest.TenantPermission',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.LimitOffsetPagination',
    'PAGE_SIZE': 50,
    'MAX_PAGE_SIZE': 500,
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
}

# LLM Config
LLM_PROVIDER = os.getenv('LLM_PROVIDER', 'anthropic')  # 'anthropic', 'openai', 'ollama', 'none'
LLM_API_KEY = os.getenv('LLM_API_KEY', '')
ANTHROPIC_API_KEY = os.getenv('ANTHROPIC_API_KEY', '')

# Celery (optional, async in v2)
CELERY_BROKER_URL = os.getenv('CELERY_BROKER_URL', 'redis://localhost:6379')
CELERY_RESULT_BACKEND = os.getenv('CELERY_RESULT_BACKEND', 'redis://localhost:6379')

# Middleware
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'persistence.middleware.TenantMiddleware',  # Tenant-ID aus Header injizieren
    'auth_tenancy.middleware.AuthenticationMiddleware',  # JWT validieren
]
```

---

## Build- und Test-Kommandos

### Dev-Stack starten
```bash
docker-compose up
# Backend auf http://localhost:8000
# Frontend auf http://localhost:5173
# PostgreSQL auf localhost:5432
# Redis auf localhost:6379 (optional)
```

### Migrationen
```bash
docker-compose exec backend python manage.py migrate
docker-compose exec backend python manage.py makemigrations
```

Der `bootstrap_admin` Management-Command läuft automatisch bei `docker-compose up` (nach Migrationen, via dedizierter `bootstrap`-Service in docker-compose.yml).
Dieser erstellt einen Admin-User basierend auf SYSTEM_ADMIN_*-Umgebungsvariablen (oder mit Defaults: admin/admin@demo.local, falls nicht gesetzt).

### Demo-Daten (optional)
```bash
# Erstellt Beispiel-Artefakte (Requirements, Architecture, Tests)
docker-compose exec backend python manage.py seed_demo
# Idempotent; überspringt bereits vorhandene Artefakte
```

### Tests
```bash
# Alle Backend-Tests (1200 Testdateien, `test_*.py` unter backend/, Dateizahl gemessen 2026-12-01)
docker-compose exec backend pytest

# Isolierter Test-Stack (verbindlicher Weg, siehe README/.meta-config)
make test-backend
make test-frontend

# Nach Änderungen (Auto-Test im CI)
docker-compose exec backend pytest -v --cov=backend --cov-report=html

# Unit-Tests einer App
docker-compose exec backend pytest backend/persistence/tests/

# Frontend-Tests
docker-compose exec frontend npm test
```

### Django Shell
```bash
docker-compose exec backend python manage.py shell
# from persistence.models import Tenant, User
# t = Tenant.objects.first()
```

### API-Docs
```
http://localhost:8000/api/schema/swagger-ui/   # OpenAPI 3.0
http://localhost:8000/api/schema/redoc/        # ReDoc
```

### Passwort-Login (neu)
```bash
# 1. Admin-User ist automatisch erstellt (via bootstrap_admin)
# Standardwerte (falls nicht in .env überschrieben):
#   - Username: admin
#   - Email: admin@demo.local
#   - Password: muss via SYSTEM_ADMIN_PASSWORD in .env gesetzt sein

# 2. Login
curl -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"admin", "password":"<SYSTEM_ADMIN_PASSWORD>"}'

# Response: {"access_token": "eyJ...", "user": {...}}

# 3. Use token
curl http://localhost:8000/api/v1/artifacts/ \
  -H "Authorization: Bearer eyJ..."
```

---

## Architektur-Highlights

### ADR-01: Single Entry Point
Alle höheren Schichten (REST, MCP) greifen ausschließlich auf die `*_service.py`-Fassade in `application/` zu. Es gibt kein `application/services/`-Paket, keine `ApplicationService`-Sammelklasse, keine REST→MCP-Verkettung und keine direkten Layer-1-Aufrufe.

### ADR-03: Tenant-Isolation
- Row-Level Security in PostgreSQL
- `TenantContext` Thread-Local Singleton
- `TenantManager.create()` Injection
- Automatische `tenant_id`-Filterung in allen Queries

### ADR-05: Credential Authentication (Wave 7)
- Komponente `COMP-AT-004: CredentialAuthenticationService`
- Passwort-Hash in `persistence.User.password_hash`
- `POST /api/v1/auth/login` generiert JWT Token
- Disjunkt von `COMP-AT-001: TokenConsumption` (JWT-Validierung)

---

## Deployment & Operations

Alle Deployment-Beispiele leben unter `deploy/` (nicht im Repo-Root — jeder direkte `docker compose`-Aufruf braucht `--project-directory .`, siehe `deploy/README.md`, auch KI-Agenten-lesbar):

| Option | Datei | Beschreibung |
|--------|-------|-------------|
| **Full-Stack** | `deploy/docker-compose.yml` | postgres, postgres-backup, redis, backend, migrate, celery, celery-beat, frontend + optionales Honcho-Memory-Backend hinter `profiles: ["honcho"]`. Standardwahl. |
| **Minimal** | `deploy/docker-compose.minimal.yml` | Nur postgres, redis, backend, migrate, frontend — kein Celery/Backup/Honcho. |
| **Dev-Hot-Reload** | `deploy/docker-compose.override.yml` | Overlay, via `make up` automatisch mitgemergt. |
| **Kubernetes (geplant v2)** | — | Nicht dokumentiert; siehe Feature-Backlog. |

Ehemals separate `deployment/`-Verzeichnisse (GHCR-Pull-Varianten, Unraid Community-Applications-Template) wurden am 2026-09-01 entfernt und in `deploy/` konsolidiert — siehe `docs/UMSETZUNGSPLAN_DOCKER-COMPOSE-2026-08-31.md`. `deploy/docker-compose.yml` pullt standardmäßig bereits fertige GHCR-Images (kein lokaler Build nötig); `BACKEND_PORT`/`FRONTEND_PORT` sind per `.env` überschreibbar für Mehrfach-Instanzen auf einem Host.

Das optionale Honcho-Memory-Backend (`profiles: ["honcho"]`) pinnt alle aktiven Honcho-Engine-Module (Deriver, Peer-Card, Summary, Dream, Dialectic) auf den projekteigenen `opencode_go`-Provider (das deployment-weite `LLM_MODEL` auf `https://opencode.ai/zen/go/v1`, wiederverwendet `LLM_API_KEY`; kein eingebauter Modell-Fallback) und setzt `DERIVER_ENABLED`/`PEER_CARD_ENABLED`/`SUMMARY_ENABLED`/`DREAM_ENABLED` explizit. Grund: Honchos eingebaute Modul-Defaults zeigen auf `transport=openai, model=gpt-5.4-mini`, aber der Container hält nur einen opencode_go-Key — ein nicht gepinntes Modul scheitert serverseitig und unsichtbar für ReqogniLooms UI (RFC #1002 F6). Details: `deploy/README.md`, `.env.example`.

**Für Produktionsumgebungen:** Siehe die jeweilige Deployment-Option oben. Alle Optionen unterstützen die vollständige Feature-Set (Multi-Tenancy, RBAC, LLM-Integration, API-Keys, MCP-Server).

### CI/Pipelines (Stand 1.9.0-beta.18)

**GitHub Actions ist die einzige Pipeline.** Eine `.woodpecker.yml` existiert im
Repository nicht (mehr); die einzigen CI-Definitionen liegen unter
`.github/workflows/`.

`ci.yml` (Trigger `push`/`pull_request`) fährt dreizehn Jobs:

| Job | Inhalt |
|-----|--------|
| `lint` | ESLint + TypeScript-Typecheck (Frontend) |
| `backend-test` | pytest in vier Matrix-Sets — `set-1-core` (application, persistence), `set-2-api` (REST/auth/presets/reqogniloom), `set-3-mcp` (mcp_server), `set-4-features` (Cross-Cutting inkl. root `tests/`); je Set `ruff`, Django-Checks und Migration-Check |
| `requirements-drift-check` | Security-kritische Versions-Floors in `backend/requirements.txt` |
| `agent-templates-test` | `docs/agent-templates`, `dist`, Repository-Skripte; Compose-/`.env.example`-Konsistenz, Version-Carrier |
| `hermes-plugin-test` | Suite des Hermes-Agent-Plugins |
| `hermes-reqogniloom-plugin-test` | NPM-Paket `integrations/hermes-plugin/reqogniloom`: `npm ci`, Vitest-Suite, Vite-Build inkl. `verify-build` |
| `frontend-test` | Vitest |
| `dependency-audit` | „Dependency Audit (npm + pip-audit)" — siehe unten |
| `prompt-regression` | promptfoo-Regression (LLM-frei) |
| `workflow-lint` | actionlint über alle Workflows |
| `restore-smoke` | atomarer Restore-Smoke (ADR-012) |
| `nginx-headers-smoke` | Security-Header der nginx-Konfiguration inkl. Negativfall |
| `secret-scan` | gitleaks 8.30.1 (Working Tree, volle Historie, PR-Diff) |

**Dependency-Audit:** eigener Job `dependency-audit` („Dependency Audit (npm +
pip-audit)", `permissions: contents: read`, `timeout-minutes: 15`). Die Scans
laufen **nicht** mehr in `backend-test`/`frontend-test`; dort stehen nur noch
Kommentare, die auf den Job verweisen (DEP-AUDIT-01, Issue #153).

- **Frontend:** `npm audit --audit-level=high` liest ausschließlich
  `frontend/package-lock.json` (kein `npm ci`, damit kein Install-Lifecycle-Skript
  einer transitiven Abhängigkeit im Registry-Job läuft). Critical/high setzen den
  Exit-Code auf 1, moderate und darunter auf 0 — der JSON-Report landet trotzdem
  in der Job-Summary.
- **Backend:** `PIP_AUDIT_VERSION: '2.10.1'` gepinnt; pip-audit wird in ein
  Wegwerf-venv installiert (nie in das auditierte Environment) und läuft als
  `pip-audit -r requirements.txt --strict --timeout 60 -f json`. `--strict` macht
  eine nicht auflösbare Abhängigkeit zum Fehler (fail-closed); jede Finding blockiert,
  ein moderate/low-only-Advisory wird explizit per `--ignore-vuln <ID>` mit
  Einzeiler-Begründung gewaivt, nie per `|| true`.
- Beide JSON-Reports (`npm-audit.json`, `pip-audit.json`) werden als Artefakt
  `dependency-audit-reports` hochgeladen, auch wenn das Gate rot ist.

Getrennte Workflows: `playwright.yml` (4 Shards), `docker-publish.yml` (GHCR),
`version-drift-check.yml`, `pages.yml`, `client-smoke.yml`/`client-artifacts-check.yml`,
`publish-*.yml`.

---

## MCP Server Reference

### Authentication

### API Key Header (preferred)

```
X-API-Key: reqlo_<40 alphanumeric characters>
```

### API Key in Body (fallback, for stdio)

Include `params.api_key` in the JSON-RPC request body alongside the tool name and arguments.

### Creating an API Key

```bash
# Obtain a JWT session token
TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login/ \
  -H "Content-Type: application/json" \
  -d '{"username":"alice","password":"•••"}' | jq -r .access)

# Create a new API key
curl -X POST http://localhost:8000/api/v1/api-keys/ \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"claude-desktop"}'
# Response: {"id":7, "key":"reqlo_<40 chars, returned once, store it now>", ...}
```

**The plaintext key is returned exactly once.** Store it in a password manager or environment variable immediately.

### Revoking a Key

```bash
curl -X DELETE http://localhost:8000/api/v1/api-keys/7/ \
  -H "Authorization: Bearer $TOKEN"
```

Returns `204 No Content`. The key is immediately invalidated.

### Key Behaviour

- Keys **inherit the creator's role and workspace scope** at creation time. Creating a key as Admin gives it full Admin scope; there is no separate key-role system.
- Rotation workflow: create a new key → switch clients to use the new key → revoke the old one.
- The `reqlo_` prefix is intentional so secrets-scanners (truffleHog, Gitleaks, etc.) can detect leaked keys in source code.


### Tool Reference

> **Auszug, nicht die Referenz.** Der MCP-Server bietet **380 Tools in 52 Gruppen-Präfixen** (+2 seit der `1.9.0-beta.18`-Messung: `interview.transitions`/`interview.transition`, #2592) (gemessen 2026-12-12, Stand `1.9.0-beta.18`; zuletzt erweitert um die drei `saved_view.*`-Schreib-Tools (`saved_view.create`, `saved_view.update`, `saved_view.delete` — die MCP-Zwillinge von `POST /api/v1/saved-views/`, `PATCH`/`DELETE /api/v1/saved-views/{id}/`; Owner oder Workspace-Admin, stale `expected_version` → 409, fremder Workspace → 404, kein neues Präfix; 333 -> 336), danach um die 22 Wave-2-Write-Tools der #2233-REST⇄MCP-Parität (`document.confirm_projection` — aus dem READ-klassifizierten `document.projection_status` herausgelöst —, `icd.outdate`/`icd.reactivate`/`icd.parameter_create`/`update`/`delete`, `test.run_update`, `comment.delete`, `milestone.delete`, `memory.entry_update`, `adr.supersede`, `prompt_template.reset`/`slot_delete`, `requirement.release`, `architecture.release`, `traceability.bulk_create_link`/`delete_link`, `diagram.canvas_strokes`, `artifact.create`/`update`/`delete`; alle mit REST-Zwilling, kein neues Präfix; 336 -> 358), danach um die acht Wave-3-Tools der [#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214)-REST⇄MCP-Parität (sechs `workspace.*`-Konfigurations-Writes — `workspace.update`, `workspace.set_preset`, `workspace.set_tiers`, `workspace.set_review_policy`, `workspace.context_graph_settings`, `workspace.rebuild_context_graph`, alle ADMIN-Tier — und die beiden Accept-Hälften der KI-Vorschauen `needs.accept_derived_requirements` / `requirement.accept_decomposition`; die 26 offenen Write-Operationen der Wave 2 sind damit vollständig klassifiziert, kein neues Präfix; 358 -> 366), davor um die drei `glossary.reference_*`-Tools (`glossary.reference_resolve`, `glossary.reference_insert`, `glossary.reference_upgrade_to_head` — die MCP-Zwillinge der REST-Aktionen `POST /api/v1/glossary/references/resolve/`, `.../insert/` und `.../upgrade-to-head/`: zwei Reads (nur SELECTs) und ein Write (TraceLink), kein neues Präfix; 330 -> 333), davor um `change_request.adopt_finding`, den MCP-Zwilling des REST-Adopt-Pfads `POST .../impact-findings/{finding_id}/adopt/` ([#2214](https://github.com/Popoboxxo/ReqogniLoom/issues/2214), Editor+, kein Human-Session-Gate, AC-27; 329 -> 330, kein neues Präfix), davor um `audit.remediate` ([#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233)-Follow-up, 328 -> 329, kein neues Präfix), davor um die `workspace.create`/`workspace.clone`-Twins (326 -> 328, keine neuen Präfixe), davor um die fünf generischen `artifact.*`-Lifecycle-Tools ([#2233](https://github.com/Popoboxxo/ReqogniLoom/issues/2233): `artifact.transitions`, `artifact.transition`, `artifact.history`, `artifact.versions`, `artifact.diff` — vier Reads plus ein Write-Tool, keine neuen Präfixe), davor um die drei read-only `prompt_template`-Validierungsstufen ([#2264](https://github.com/Popoboxxo/ReqogniLoom/issues/2264), 318 -> 321), davor um die `saved_view`-Gruppe (`saved_view.list`/`saved_view.apply`, Tabellenansicht Slice 3) und die Introspektions-Gruppe `tool` (`tool.list_groups`, MCP-Modernisierung Phase D) und `artifact.bulk_transition` ([#1872](https://github.com/Popoboxxo/ReqogniLoom/issues/1872)) und `artifact.bulk_update` als Write-Tools der Dokument-/Tabellenansicht (keine neuen Präfixe), davor die Summary-Gruppe `summary` (`summary.get`/`summary.refresh`, #1793), davor `allocation.query`, `group`, `milestone`, `work_item`, `document` und `metrics`). Die vollständige, generierte Liste mit `inputSchema` steht in [`docs/agent-templates/tool-manifest.json`](agent-templates/tool-manifest.json); die lesbare Referenz samt Methoden zum Nachmessen der Zahlen ist [`docs/api/MCP-SURFACE.md`](api/MCP-SURFACE.md). Die früher hier genannten „12 tool groups" waren ein längst überholter Stand.
>
> Tools werden als `<prefix>.<tool_name>` aufgerufen, z. B. `requirement.query` oder `test.run_create`.

####1 `requirement.*` — Requirements Management

Read, create, update, decompose, and validate requirements.

**Tools:** `get`, `query`, `create`, `update`, `decompose`, `validate`

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "requirement.get",
      "arguments": {"workspace_id": 1, "requirement_id": 42}
    }
  }'
```

**Role required:** Member

---

####2 `architecture.*` — Architecture Elements

Read, create, update, and link architecture artifacts (system components, subsystems, interfaces).

**Tools:** `get`, `query`, `create`, `update`, `link`

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "architecture.query",
      "arguments": {"workspace_id": 1, "parent_id": 10}
    }
  }'
```

**Role required:** Member

---

####3 `test.*` — Test Management (TestCase *and* TestRun)

Read, create, link, execute test runs, and report results. One group covers two
entities; the TestRun tools use a `run_` infix rather than a separate
`test_run` prefix.

**Tools (TestCase):** `get`, `query`, `create`, `update`, `link`,
`mark_reviewed`, `outdate`, `reactivate`, `derive_from_requirement`
**Tools (TestRun):** `run_create`, `run_list`, `run_get`,
`run_report_results`, `run_complete`

**Example:**
```bash
# List the workspace's test runs (the #1080 gap: no tool could *find* a run).
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "test.run_list",
      "arguments": {"workspace_id": "<uuid>", "status": "in_progress"}
    }
  }'
```

**Role required:** read → Member; writes → Editor

---

####4 `traceability.*` — Cross-Cutting Traceability

Cross-cutting queries across requirements, architecture, and tests. Search artifacts and retrieve full workspace traceability trees.

**Tools:** `query`, `query_links`, `suggest_links`, `suggest_links_status`, `create_link`, `coverage`, `vcrm`

> `traceability.vcrm` (Verification Cross Reference Matrix) and `traceability.coverage` have **no REST route** — a full-text search of the generated OpenAPI schema for `vcrm` returns nothing. See [`docs/api/MCP-SURFACE.md` §6](api/MCP-SURFACE.md).

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "traceability.artifact.search",
      "arguments": {"workspace_id": 1, "q": "safety"}
    }
  }'
```

**Role required:** Member

---

####5 `artifact.*` — Artifact Tree, Comments & Batch Write

Retrieve the full artifact tree and comments for a workspace; write several artifacts in one transaction.

**Tools:** `get_tree`, `get_comments`, `bulk_update`

`artifact.bulk_update` is the MCP twin of `PATCH /api/v1/artifacts/bulk-update/`:
1–100 entries `{artifact_id, expected_version, fields}`, all or nothing, writable
types `Document` and `Requirement`. A refused entry rolls the whole batch back and
answers `CONFLICT` with `errors[]` (`index`, `artifact_id`, `code`, `message`,
optional `field`).

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "artifact.get_tree",
      "arguments": {"workspace_id": 1, "root_id": null}
    }
  }'
```

**Role required:** Member

---

####6 `workspace.*` — Workspace Lifecycle Management (Admin)

Close, reactivate, and delete workspaces. These are destructive or state-changing operations on the workspace itself.

**Tools:** `get_context`, `close`, `reactivate`, `delete`

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "workspace.close",
      "arguments": {"workspace_id": 1}
    }
  }'
```

**Role required:** Admin

---

####7 `permissions.*` — RBAC Rule Management (Admin)

Set, list, revoke, and check RBAC permission rules.

**Tools:** `set_rule`, `list`, `revoke`, `check`

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "permissions.check",
      "arguments": {"workspace_id": 1, "user_id": 5, "permission": "workspace.close"}
    }
  }'
```

**Role required:** Admin

---

####8 `admin.*` — Backup & Restore (Admin)

Create and list backups; restore a workspace from a backup.

**Tools:** `backup_create`, `backup_list`, `restore`

**Restore requires** the `X-Captcha: RESTORE` header in addition to the Admin role.

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "admin.backup_create",
      "arguments": {"workspace_id": 1}
    }
  }'
```

**Role required:** Admin (+ `X-Captcha: RESTORE` for restore)

---

####9 `audit.*` — Audit Log Query

Query the audit log with filters for actor, operation, and time range. Results are **tenant-wide within the caller's own tenant** (`AuditEntry` is tenant-scoped); the `workspace_id` parameter is validated for format only and does **not** filter.

**Tools:** `query` (filters: `actor`, `operation`, `start_time`, `end_time`, `limit`; `workspace_id` reserved/validated-only)

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "audit.query",
      "arguments": {"limit": 20}
    }
  }'
```

**Authorization:** Requires **both** the `admin` workspace role **and** an **ADMIN-tier API key**. The role gate alone is not sufficient — an AUTHOR-tier key is denied even when its owner holds the admin role (same governance-tier rule as `audit.waivers`). Without a key scope (Bearer session), the admin role is sufficient.

---

####10 `events.*` — Dead-Letter Queue Management

Inspect and replay failed events from the dead-letter queue (DLQ).

**Tools:** `dlq_list`, `dlq_replay`

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "events.dlq_list",
      "arguments": {"workspace_id": 1, "limit": 10}
    }
  }'
```

**Role required:** Member

---

####11 `user.*` — User & Role Management (Admin)

Create, list, assign roles, and deactivate users.

**Tools:** `create`, `assign_role`, `list`, `deactivate`

**Example:**
```bash
curl -X POST http://localhost:8000/mcp/ \
  -H "Content-Type: application/json" \
  -H "X-API-Key: reqlo_..." \
  -d '{
    "jsonrpc": "2.0", "id": 1,
    "method": "tools/call",
    "params": {
      "name": "user.list",
      "arguments": {"workspace_id": 1}
    }
  }'
```

**Role required:** Admin

---

