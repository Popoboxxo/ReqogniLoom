# Funktionskatalog — überprüfbares Inventar aus Funktionen und Artefakten

> **Generierte Datei — nicht bearbeiten.** `docs/FEATURE_CATALOG.md` wird von
> `scripts/generate_feature_catalog.py` aus den Registries dieses Repositories
> erzeugt; `scripts/tests/test_feature_catalog_drift.py` lässt CI fehlschlagen,
> sobald Seite und Registries auseinanderlaufen. Neu erzeugen mit
> `python3 scripts/generate_feature_catalog.py --write`.
>
> Zweck: Mensch oder Agent soll für **jede** Funktion, jeden Artefakttyp,
> jeden Endpunkt und jedes Tool dieses Systems bestätigen können, dass er bzw.
> es existiert und wo er bzw. es verifiziert wird — ohne Prosa glauben zu
> müssen. Nichts hier ist geschätzt.

## 1. Wie eine Zeile geprüft wird

Jede Aussage dieser Datei ist mit einem Nachschlagen prüfbar. Zeile wählen,
dann der Spalte folgen, an der gezweifelt wird:

| Zweifel an | Prüfen gegen |
|------------|--------------|
| Entity oder Preset (§3) | `backend/workflow/item_types.py` (Preset-Schlüssel), `backend/persistence/artifact_backing.py` (Backing), `backend/rest_api/urls.py` (Collection) |
| REST-Pfad (§3, §4, §5) | §5.1 Router-Collections, §5.2 explizite `path()`-Routen, §5.3 Routen einer eingebundenen URLconf, §5.4 `@action`-Routen. Ein Pfad, der in keiner davon steht, ist weder in der URLconf noch an einem ViewSet deklariert; die Laufzeit-Autorität daneben ist das OpenAPI-Dokument (`/api/v1/schema/`) |
| MCP-Tool (§3, §6) | §6 listet jedes Tool aus `docs/agent-templates/tool-manifest.json`; ein einzelnes Tool bestätigt `grep '"name": "<prefix>.<tool>"' docs/agent-templates/tool-manifest.json` |
| UI-Route (§2, §4) | `frontend/src/components/NavigationShell/NavigationShell.tsx`; §2 teilt die Tabelle in Seitenrouten, Deep-Link-Templates und ausgeschlossene Einträge, und ein Verweis in §4 ist das **rohe** `<Route path=...>`-Template |
| Ob eine Funktion funktioniert | den `*.py`-Pointer aus der Spalte "Verifiziert durch" ausführen: `python3 -m pytest <datei>.py -q` |

Checkliste für eine neue Funktion oder einen neuen Artefakttyp:

1. In §3 (Entity) oder §4 (Funktion) verorten. **Eine fehlende Zeile ist ein
   Fehler dieser Seite, kein Beweis, dass die Funktion fehlt** — neu erzeugen
   und §8 lesen.
2. Den REST-Pfad in §5 wiederfinden — als Collection, `path()`-Route, Route
   einer eingebundenen URLconf oder `@action`-Route.
3. Die MCP-Tools in §6 wiederfinden oder feststellen, dass die Zelle `—` sagt.
   `—` heißt "diese Zeile hat keine MCP-Fähigkeit"; es heißt **nie** "nicht
   aufgezählt" — eine vorhandene, aber fehlende Oberfläche ist ein Fehler
   dieser Seite.
4. Den genannten `*.py`-Pointer ausführen; ein grüner Lauf plus Schritte 2–3
   ist der Beleg. Pointer, die nicht `*.py` sind, sind Doku oder Konfiguration
   und laufen nicht — sie tragen "(kein Test)".
5. Hat sich die Seite ändern *sollen* und tat es nicht, sind Registries und
   Datei auseinandergelaufen: `python3 scripts/generate_feature_catalog.py
   --check`.

## 2. Inventar-Kennzahlen

| Kennzahl | Wert | Abgeleitet aus |
|----------|-----:|----------------|
| Workflow-Typen mit eigenem Preset | 15 | `WORKFLOW_ITEM_TYPES` |
| Tier-getriebene Workflow-Typen | 2 | `TIER_DRIVEN_ITEM_TYPES` |
| Artefakt-gestützte Entity-Typen | 16 | `ARTIFACT_TYPE_MODELS` |
| REST-Router-Collections (kanonisch) | 31 | `rest_api/urls.py` |
| REST-Router-Registrierungen (inkl. Alt-Aliase) | 36 | `rest_api/urls.py` |
| REST-`path()`-Routen (§5.2) | 212 | `rest_api/urls.py` |
| REST-Routen aus eingebundenen URLconfs (§5.3) | 1 | `rest_api/urls.py` + eingebundene URLconf |
| ViewSet-`@action`-Decorator-Stellen | 147 | `@action(...)` in `backend/rest_api/**` |
| Materialisierte `@action`-Routen (§5.4) | 190 | Decorators × Router-Präfix |
| ... davon in einer Basisklasse deklariert | 49 | Vererbungs-Abschluss |
| ViewSets mit Action-Routen | 31 | Decorators × Router-Präfix |
| MCP-Tool-Gruppen (Präfixe) | 52 | `tool-manifest.json` |
| MCP-Tools | 385 | `tool-manifest.json` |
| UI-Seitenrouten | 38 | `NavigationShell.tsx` |
| UI-Deep-Link-Templates (mit `:param`) | 17 | `NavigationShell.tsx` |
| Aus der Seitenzählung ausgeschlossene UI-Einträge | 10 | `NavigationShell.tsx` |

Eine `@action`-Stelle ist ein Decorator; eine Stelle kann mehrere Routen
ergeben, weil jedes ViewSet, das sie erbt, eine eigene Kopie bedient. Genau
deshalb stehen beide Zahlen hier — 147 Stellen bedeuten nicht 147 Routen.

### 2.1 Die drei Routen-Körbe der Shell

Die Shell-Datei enthält mehr `<Route>`-Einträge als Seiten, deshalb sind die
Körbe einzeln aufgeführt. Nur die ersten beiden sind aufrufbare Seiten; ein
Verweis in §4 nennt immer das rohe Template aus dieser Tabelle.

**Seiten** (38): `/`, `/adrs`, `/architecture`, `/attributes`, `/audit`, `/baselines`, `/change-requests`, `/connections`, `/data-transfer`, `/diagrams`, `/documents`, `/glossary`, `/goals`, `/icds`, `/impact`, `/import`, `/inbox`, `/interviews`, `/issues`, `/memory`, `/metrics`, `/needs`, `/observability`, `/profile`, `/requirements`, `/reviews`, `/risks`, `/settings`, `/settings/link-types`, `/suggestions`, `/system-settings`, `/system-settings/link-types`, `/test-plans`, `/test-runs`, `/testcases`, `/traceability`, `/user-management`, `/workflows`

**Deep-Link-Templates** (17): `/adrs/:id`, `/architecture/:id`, `/attributes/:entityType`, `/change-requests/:id`, `/diagrams/:id`, `/diagrams/:id/canvas`, `/diagrams/:id/graph`, `/diagrams/:id/mermaid`, `/documents/:id`, `/icds/:id`, `/interviews/:id`, `/issues/:id`, `/needs/:id`, `/requirements/:id`, `/risks/:id`, `/testcases/:id`, `/workflows/:entityType`

**Ausgeschlossene Einträge** (10):

| Eintrag | Warum keine Seite |
|---------|-------------------|
| `*` | Catch-all — fängt jeden unbekannten Pfad |
| `/*` | Catch-all — fängt jeden unbekannten Pfad |
| `/dashboard` | Weiterleitung (Legacy-/Redirect-Eintrag, keine eigene Seite) |
| `/impact-analysis` | Weiterleitung (Legacy-/Redirect-Eintrag, keine eigene Seite) |
| `/login` | öffentlich (Login, ohne Authentifizierung) |
| `/prompts` | Weiterleitung (Legacy-/Redirect-Eintrag, keine eigene Seite) |
| `/se-auditor` | Weiterleitung (Legacy-/Redirect-Eintrag, keine eigene Seite) |
| `/test-cases` | Weiterleitung (Legacy-/Redirect-Eintrag, keine eigene Seite) |
| `/trace-links` | Weiterleitung (Legacy-/Redirect-Eintrag, keine eigene Seite) |
| `/workspace-settings` | Weiterleitung (Legacy-/Redirect-Eintrag, keine eigene Seite) |

### 2.2 Navigationseinträge, die nicht immer sichtbar sind

Abgeleitet aus `NAV_ITEMS` × `PRESET_VISIBILITY`
(`frontend/src/types/workspace.ts`). Ein hier fehlender Eintrag ist in jedem
Preset sichtbar und hat kein Rollen-Gate.

| Route | Sichtbar in den Presets | Rollen-Gate | Workspace-Schalter |
|-------|-------------------------|-------------|--------------------|
| `/adrs` | `extended`, `standard` | — | — |
| `/attributes` | `extended`, `minimal`, `standard` | `admin` | — |
| `/baselines` | `extended`, `standard` | — | — |
| `/change-requests` | `extended` | — | — |
| `/diagrams` | `extended`, `standard` | — | — |
| `/goals` | `extended`, `minimal`, `standard` | — | `goals_enabled` |
| `/icds` | `extended`, `standard` | — | — |
| `/import` | `extended`, `standard` | — | — |
| `/issues` | `extended`, `standard` | — | — |
| `/metrics` | `extended`, `standard` | — | — |
| `/reviews` | `extended` | — | — |
| `/risks` | `extended`, `standard` | — | — |
| `/settings` | `extended`, `minimal`, `standard` | `admin` | — |
| `/settings/link-types` | `extended`, `minimal`, `standard` | `admin` | — |
| `/system-settings` | `extended`, `minimal`, `standard` | `admin` | — |
| `/test-plans` | `extended` | — | — |
| `/testcases` | `extended`, `standard` | — | — |

## 3. Artefakt- und Entity-Typen

Eine Zeile pro workflow-geführtem oder artefakt-gestütztem Typ, plus die
übergreifenden Speicher, die weder ein Workflow-Preset noch eine
Backing-Zeile besitzen (Memory-Einträge, Qualitätsurteile, Prompt-Slots,
Präferenzwerte, Attribut-Definitionen). `Soft-Delete` ist abgeleitet: ein Typ
kann nur outdated werden, wenn er eine `Artifact`-Zeile besitzt, weil der
Outdate-Ausweg ein Flag auf dieser Zeile setzt (`workflow.services.outdate`).

| Entity | Workflow-Preset | Artefakt-gestützt | Soft-Delete | REST-Collection | MCP-Gruppe | Hinweis |
|--------|-----------------|:-----------------:|:-----------:|-----------------|------------|---------|
| **Artifact** | — | nein | n/a | `/api/v1/artifacts/` | `artifact` (15) | generische Artefakt-Zeile hinter jeder spezialisierten Tabelle |
| **Requirement** | `minimal` / `standard` / `extended` (tier-getrieben) | ja | ja | `/api/v1/requirements/` | `requirement` (18) | V-Modell-Stufe ist abgeleitet, nicht gespeichert |
| **StakeholderNeed** | `need_default` | ja | ja | `/api/v1/needs/` | `needs` (10) | zusätzlich unter einem Workspace gemountet |
| **ArchitectureElement** | `architecture_default` | ja | ja | `/api/v1/architecture/` | `architecture` (11) | Single-Root-Baum, geordnet |
| **TestCase** | `testcase_default` | ja | ja | `/api/v1/test-cases/` | `test` (16) | teilt sich die Gruppe `test` mit TestRun |
| **TestRun** | — | nein | n/a | `/api/v1/test-runs/` | `test` (16) | Vier-Phasen-Lebenszyklus, aggregierter Status |
| **TestPlan** | `test_plan_default` | ja | ja | `/api/v1/test-plans/` | `test_plan` (6) | Teststrategie nach ISTQB CTAL-TM |
| **Adr** | `adr_default` | ja | ja | `/api/v1/adrs/` | `adr` (7) | — |
| **Risk** | `risk_default` | ja | ja | `/api/v1/risks/` | `risk` (7) | — |
| **Issue** | `issue_default` | ja | ja | `/api/v1/issues/` | `issue` (6) | — |
| **Goal** | `goal_default` | ja | ja | `/api/v1/goals/` | `goal` (9) | lineage-versioniert, unveränderliche Versionen |
| **MainGoal** | `main_goal_default` | ja | ja | `/api/v1/main-goals/` | `main_goal` (6) | aggregiert freigegebene Ziele |
| **Document** | `document_default` | ja | ja | `/api/v1/documents/` | `document` (14) | Freeze beim Release-Zustand |
| **WorkItem** | `work_item_<tier>` (tier-getrieben) | ja | ja | `/api/v1/work-items/` | `work_item` (11) | zustandstragender Knoten in einem Dokument |
| **Diagram** | `diagram_default` | ja | ja | `/api/v1/diagrams/` | `diagram` (8) | unveränderliche Version pro Update |
| **Icd** | `icd_default` | ja | ja | `/api/v1/icds/` | `icd` (10) | Vertragsrevisionen + Parameter |
| **GlossaryTerm** | `glossary_term_default` | ja | ja | `/api/v1/glossary/` | `glossary` (9) | referenziert über versionsgebundene Tokens |
| **ChangeRequest** | `ccb_approval` | ja | ja | `/api/v1/change-requests/` | `change_request` (12) | CCB-Freigabe-Workflow |
| **Interview** | `interview_default` | nein | n/a | `/api/v1/interviews/` | `interview` (13) | strukturierte Elicitation-Sitzungen |
| **Milestone** | — | nein | n/a | `/api/v1/milestones/` | `milestone` (7) | geplantes Review; Hard-Delete |
| **TraceLink** | — | nein | n/a | `/api/v1/trace-links/` | `traceability` (9) | 20 eingebaute Typen, mandantenerweiterbar |
| **Baseline** | — | nein | n/a | `/api/v1/baselines/` | `baseline` (8) | Scopes document / project / global |
| **Comment** | — | nein | n/a | `/api/v1/comments/` | `comment` (4) | Artefakt-Kommentare |
| **Notification** | — | nein | n/a | `/api/v1/notifications/` | — | bewusst ohne MCP-Gegenstück |
| **Suggestion** | — | nein | n/a | `/api/v1/suggestions/` | `suggestion` (4) | durable Vorschlags-Inbox |
| **SavedView** | — | nein | n/a | `/api/v1/saved-views/` | `saved_view` (5) | gespeicherte Tabellensicht + Apply |
| **Group** | — | nein | n/a | `/api/v1/groups/` | `group` (6) | geordnete visuelle Requirement-Gruppe |
| **Workspace** | — | nein | n/a | `/api/v1/workspaces/` | `workspace` (16) | Mandanten-/Konfigurationsgrenze |
| **WorkflowDefinition** | — | nein | n/a | `/api/v1/workflows/` | — | State-Machine pro Workspace; die MCP-Gruppe `workflow_default` bearbeitet die mandantenweiten Defaults, nicht diese Zeile (§4 WF-02) |
| **ApiKey** | — | nein | n/a | `/api/v1/api-keys/` | — | Credential für REST und MCP |
| **User** | — | nein | n/a | `/api/v1/users/` | `user` (9) | Mandanten-Mitglied; Rollen pro Workspace |
| **MemoryEntry** | — | nein | n/a | `/api/v1/memory/me/` | `memory` (20) | Tier workspace/user/artifact auf pgvector; kein Workflow, kein Backing-Artefakt |
| **QualityAssessment** | — | nein | n/a | `/api/v1/workspaces/{workspace_id}/quality/assess/` | `quality` (2) | beratendes LLM-Urteil; wird von der Assess-Action geschrieben |
| **PromptTemplate** | — | nein | n/a | `/api/v1/prompt-templates/` | `prompt_template` (10) | versionierter Slot pro Mandant und Workspace |
| **PromptVariable** | — | nein | n/a | `/api/v1/prompt-variables/` | `prompt_variable` (4) | Config-/Daten-Variable der Prompt-Schicht |
| **PreferenceValue** | — | nein | n/a | `/api/v1/preference-values/registry/` | `preference` (4) | Auflösung user < workspace < global |
| **AttributeDefinition** | — | nein | n/a | `/api/v1/attribute-defaults/` | `attribute_definition` (13) | globaler Default + Workspace-Override pro Item-Typ |
| **AttributeCatalogEntry** | — | nein | n/a | `/api/v1/attribute-catalog/` | `attribute_catalog` (9) | wiederverwendbarer Attribut-Block |

Fußnote zu `GlossaryTerm`: Die Spalte `artifact` ist nullable, und
`workflow.services._set_lifecycle_status` ist bei NULL ein stiller No-Op.
Ein Glossarbegriff ohne Backing-Artefakt behält deshalb einen Zustand, den
kein Soft-Delete verschieben kann; "Soft-Delete = ja" gilt für die Begriffe,
die mit einem Backing angelegt wurden.

## 4. Funktionsbereiche

Nach Domäne gruppiert. `REST` nennt nur Pfade, die dieses Modul in §5
auflösen kann — URLconf-Einträge und `@action`-Routen gleichermaßen. `—`
heißt, die Zeile hat **keine REST-Fähigkeit** (MCP-only, UI-only oder
service-intern); es heißt nicht "nicht aufgezählt". "Verifiziert durch"
nennt die Dateien, die die Zeile belegen, und markiert die Nicht-`*.py`-
Dateien mit "(kein Test)".

### A1 · Anforderungen & Needs

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `RQ-01` | **Requirement-Lebenszyklus & Versionierung** | CRUD, Workflow-Zustand, optimistisches Sperren, Feld-Diff, Revisionshistorie und der Release-Übergang für Requirements. | `/api/v1/requirements/`, `/api/v1/requirements/{pk}/history/`, `/api/v1/requirements/{pk}/diff/`, `/api/v1/requirements/{pk}/versions/`, `/api/v1/requirements/{pk}/transitions/`, `/api/v1/requirements/{pk}/workflow-history/`, `/api/v1/requirements/{requirement_id}/release/` | `requirement` (18) | `/requirements` | `backend/rest_api/tests/test_requirement_viewset_rest.py`, `backend/application/tests/test_requirement_service.py`, `backend/mcp_server/tests/test_requirements_tool_group_dispatch.py` |
| `RQ-02` | **Requirement-Hierarchie & KI-Zerlegung** | Eltern-/Kind-Kaskade mit abgeleiteter V-Modell-Stufe, dazu Zerlegungs-Entwürfe für die nächste Ebene, ihr Accept-Schritt, die Ableitung auf ein Kind und der workspaceweite Konsistenz-Check. | `/api/v1/requirements/`, `/api/v1/requirements/{pk}/decompose-next-level/`, `/api/v1/requirements/{pk}/decompose-next-level/accept/`, `/api/v1/requirements/{pk}/derive/`, `/api/v1/consistency-status/{task_id}/` | `requirement` (18), `ai_derivation` (6) | `/requirements` | `backend/rest_api/tests/test_requirement_decompose_accept_1368.py`, `backend/rest_api/tests/test_requirement_level_readonly_1086.py`, `backend/application/tests/test_decompose_parent_coupling.py` |
| `RQ-03` | **Stakeholder-Needs & Ableitung** | Need-CRUD und die Ableitung von System-Requirements aus einem Need, inklusive Accept-Schritt und Validierungs-Coverage-Report. | `/api/v1/needs/`, `/api/v1/workspaces/{workspace_pk}/needs/`, `/api/v1/needs/{pk}/derive-requirements/`, `/api/v1/needs/{pk}/derive-requirements/accept/`, `/api/v1/needs/validation-coverage/` | `needs` (10) | `/needs` | `backend/rest_api/tests/test_stakeholder_need_viewset_rest.py`, `backend/rest_api/tests/test_need_derive_requirements_accept_1095.py`, `backend/mcp_server/tests/test_needs_tool_group_dispatch.py` |
| `RQ-04` | **Requirement-Bundle-Export** | Alle Requirements, die einem Architektur-Teilbaum zugeordnet sind, optional LLM-komprimiert. Query-Parameter: `depth`, `filter_mode`, `fields`, `output_format` (das MCP-Pendant nennt ihn `format`), `mode=compressed`, `async`; ein komprimierter Lauf antwortet mit einer Task-ID für die Polling-Route. | `/api/v1/architecture/{element_id}/requirement-bundle/`, `/api/v1/attribute-schema/`, `/api/v1/bundle-compression-status/{task_id}/` | `requirement_bundle` (3) | — | `backend/rest_api/tests/test_requirement_bundle_export.py`, `backend/application/tests/test_requirement_bundle_service.py`, `backend/mcp_server/tests/test_requirement_bundle_tool_group.py` |
| `RQ-05` | **Requirement-Gruppierung & Allocation** | Geordnete visuelle Gruppen und der flache Requirement-/Allocation-Read, den die Allocation-Ansichten nutzen, inklusive Akzeptanzkriterien. | `/api/v1/groups/`, `/api/v1/allocations/`, `/api/v1/requirements/{pk}/allocation/`, `/api/v1/requirements/{pk}/acceptance-criteria/`, `/api/v1/requirements/{pk}/acceptance-criteria/(?P<index>\d+)/` | `group` (6), `allocation` (1) | `/requirements` | `backend/rest_api/tests/test_groups_api.py`, `backend/rest_api/tests/test_allocation_bulk.py`, `backend/mcp_server/tests/test_group_allocation_tools.py` |

### A2 · Architektur & MBSE

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `AR-01` | **Architektur-Element-Baum** | Single-Root-Baum mit Umhängen, Feld-Diff, Versionsliste, Allocation-Coverage und der Release-Kaskade nach ADR-028. | `/api/v1/architecture/`, `/api/v1/architecture/{pk}/diff/`, `/api/v1/architecture/{pk}/versions/`, `/api/v1/architecture/{pk}/allocation-coverage/`, `/api/v1/architecture/{element_id}/release/`, `/api/v1/architecture/{element_id}/release-impact/`, `/api/v1/architecture/{element_id}/release-status/{task_id}/` | `architecture` (11) | `/architecture` | `backend/rest_api/tests/test_architecture_element_viewset_rest.py`, `backend/persistence/tests/test_architecture_element_hierarchy.py`, `backend/mcp_server/tests/test_architecture_tool_group_dispatch.py` |
| `AR-02` | **Architektur-Zerlegungs-Copilot** | Gestufte KI-Zerlegungs-Entwürfe (Kinder + abgeleitete Requirements) und der Alles-oder-nichts-Commit. | `/api/v1/workspaces/{workspace_id}/architecture/decompose/`, `/api/v1/workspaces/{workspace_id}/architecture/decompose/commit/` | `architecture` (11) | `/architecture` | `backend/rest_api/tests/test_architecture_decompose_caps.py`, `backend/application/tests/test_architecture_decompose.py`, `backend/mcp_server/tests/test_architecture_decompose_tool.py` |
| `AR-03` | **Interface Control Documents** | ICD-Vertragsrevisionen mit Richtung, Vor-/Nachbedingungen, Invarianten und strukturierten Parametern; Ähnlichkeitssuche und Workflow-Übergänge. | `/api/v1/icds/`, `/api/v1/icds/{pk}/parameters/`, `/api/v1/icds/{pk}/parameters/(?P<parameter_id>[0-9a-fA-F-]{36})/`, `/api/v1/icds/{pk}/similar/`, `/api/v1/icds/{pk}/diff/`, `/api/v1/icds/{pk}/versions/` | `icd` (10) | `/icds` | `backend/rest_api/tests/test_icd_views.py`, `backend/icd/tests/test_icd_parameter_service.py`, `backend/mcp_server/tests/test_icd_tools.py` |
| `AR-04` | **Diagramme** | Unveränderliche Diagramm-Versionen für block/flow/context/canvas/mermaid/node-graph, inklusive Canvas-Striche, Mermaid-Quelle/-Vorschau und Versions-Diff. | `/api/v1/diagrams/`, `/api/v1/diagrams/{pk}/canvas-strokes/`, `/api/v1/diagrams/{pk}/mermaid-source/`, `/api/v1/diagrams/{pk}/mermaid-preview/`, `/api/v1/diagrams/{pk}/diff/`, `/api/v1/diagrams/{pk}/versions/` | `diagram` (8) | `/diagrams`, `/diagrams/:id/canvas`, `/diagrams/:id/mermaid`, `/diagrams/:id/graph` | `backend/rest_api/tests/test_diagram_crud_views.py`, `backend/diagram/tests/test_node_graph_renderer.py`, `backend/mcp_server/tests/test_diagram_tool_group.py` |

### A3 · Traceability

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `TR-01` | **Trace-Links & Link-Typ-Katalog** | Links anlegen/löschen über einen Katalog mit 20 eingebauten Typen, Workspace-Overrides und Prüfung erlaubter Paare. | `/api/v1/trace-links/`, `/api/v1/link-type-defaults/`, `/api/v1/workspaces/{workspace_id}/link-type-definitions/` | `traceability` (9), `link_type` (6) | `/traceability` | `backend/rest_api/tests/test_tracelink_crud_rest.py`, `backend/link_types/tests/test_catalog.py`, `backend/mcp_server/tests/test_link_type_tool_group.py` |
| `TR-02` | **Traceability-Graph, Coverage & VCRM** | Graph-Abfragen über TraceLinks: `impact`, `path`, `cycles` und `resolve`; dazu der Requirement→Test-Coverage-Report über `requirements/coverage-report/`. Die Validierungs-Coverage liegt unter `needs/validation-coverage/` (§4 RQ-03). **Nur die VCRM-Matrix ist MCP-only** (`traceability.vcrm`, begründet in `backend/mcp_server/tests/entity_surface_matrix.MCP_ONLY_BY_DESIGN`); der REST-Namensraum `/traceability/` hat Actions, aber kein list/retrieve. | `/api/v1/traceability/impact/`, `/api/v1/traceability/path/`, `/api/v1/traceability/cycles/`, `/api/v1/traceability/resolve/`, `/api/v1/requirements/coverage-report/` | `traceability` (9), `context` (4) | `/traceability`, `/connections`, `/impact` | `backend/traceability/tests/test_coverage_calculator.py`, `backend/traceability/tests/test_vcrm_report_generator.py`, `backend/mcp_server/tests/test_traceability_query_links_1098.py` |
| `TR-03` | **Gerankte Link-Vorschläge** | Macht aus SE-Auditor-Findings zu fehlenden Links gerankte, persistierte Vorschläge, die ein Mensch annimmt oder ablehnt. | `/api/v1/workspaces/{workspace_id}/traceability/suggest-links/`, `/api/v1/traceability/suggest-links-status/{task_id}/` | `traceability` (9), `suggestion` (4) | — | `backend/application/tests/test_traceability_suggest_service.py`, `backend/mcp_server/tests/test_suggest_links_async_1197.py` |
| `TR-04` | **Artefakt-Baum, Suche & Bulk-Schreiben** | Generischer Artefakt-Zugriff: Baum, Move, Baseline-Mitgliedschaft, serverseitige Tabellenabfrage, gefiltertes Bulk-Edit und Bulk-Transition. | `/api/v1/artifacts/`, `/api/v1/artifacts/bulk-update/`, `/api/v1/artifacts/bulk-transition/`, `/api/v1/artifacts/table/`, `/api/v1/artifacts/{pk}/move/`, `/api/v1/artifacts/{pk}/baseline-membership/`, `/api/v1/filters/dialects/`, `/api/v1/filters/capabilities/`, `/api/v1/filters/validate/` | `artifact` (15) | — | `backend/rest_api/tests/test_artifact_viewset_rest.py`, `backend/rest_api/tests/test_bulk_transition_view.py`, `backend/mcp_server/tests/test_artifact_lifecycle_tools.py` |

### A4 · Testen

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `TE-01` | **Testfall-Verwaltung** | TestCase-CRUD mit Given/When/Then-Schritten, Szenario-Art, KI-Origin-Review-Flag, Requirement-Verknüpfung, Versions-Diff und Review-Schalter. | `/api/v1/test-cases/`, `/api/v1/test-cases/{pk}/review/`, `/api/v1/test-cases/{pk}/diff/`, `/api/v1/test-cases/{pk}/versions/` | `test` (16) | `/testcases` | `backend/application/tests/test_test_service.py`, `backend/rest_api/tests/test_testcase_status_lowercase_453.py`, `backend/mcp_server/tests/test_test_case_tool_group_dispatch.py` |
| `TE-02` | **Testlauf-Ausführung** | Testläufe mit Ergebniszeilen pro Testfall, Bulk-Ergebnisreporting, abgeleitetem Aggregat-Status und den close-/complete-Übergängen. | `/api/v1/test-runs/`, `/api/v1/test-runs/{pk}/results/`, `/api/v1/test-runs/{pk}/results/bulk/`, `/api/v1/test-runs/{pk}/complete/`, `/api/v1/test-runs/{pk}/close/` | `test` (16) | `/test-runs` | `backend/test_runs/tests/test_results_endpoint.py`, `backend/rest_api/tests/test_test_run_lifecycle_403.py`, `backend/application/tests/test_test_run_service.py` |
| `TE-03` | **Testpläne** | Teststrategie-Artefakt (ISTQB CTAL-TM) mit eigenem Workflow-Preset und REST-/MCP-Oberfläche. | `/api/v1/test-plans/` | `test_plan` (6) | — | `backend/rest_api/tests/test_test_plan_views.py`, `backend/application/tests/test_test_plan_service.py`, `backend/mcp_server/tests/test_test_plan_tool_group.py` |

### A5 · Baselines & Änderungskontrolle

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `BL-01` | **Baselines, Tags & Diff** | Unveränderliche Snapshots in drei Scopes, struktureller Vergleich (`baselines/diff/`), die Operator-Scope-Vorschau aus der eingebundenen URLconf, eine additive Rollback-Vorschau und Tag-Pflege. | `/api/v1/baselines/`, `/api/v1/baselines/diff/`, `/api/v1/baselines/scope-preview/`, `/api/v1/baselines/{pk}/rollback-preview/`, `/api/v1/baselines/{pk}/tags/`, `/api/v1/workspaces/{workspace_pk}/baselines/` | `baseline` (8) | `/baselines` | `backend/rest_api/tests/test_baseline_views.py`, `backend/baseline/tests/test_diff_value_based_398.py`, `backend/mcp_server/tests/test_baseline_tool_group.py` |
| `BL-02` | **Baseline-Gates & Einzel-Finding-Waiver** | Blockierende SE-Auditor-Findings verhindern eine Baseline, sofern sie nicht einzeln mit schriftlicher Begründung gewaivt werden; der Purge-Pfad löscht eine Baseline, der Rollback-Request leitet eine Wiederherstellung durch das CCB. | `/api/v1/baselines/`, `/api/v1/baselines/{pk}/purge/`, `/api/v1/baselines/{pk}/rollback-request/`, `/api/v1/baselines/{pk}/rollback/`, `/api/v1/audit/rules/` | `baseline` (8), `audit` (6) | `/baselines` | `backend/application/tests/test_baseline_gate_waivers_821.py`, `backend/rest_api/tests/test_baseline_audit_gate_override_513.py` |
| `CC-01` | **Change Requests & Impact-Analyse** | CCB-artige Änderungskontrolle mit Change-Set, Graph-Walk-Impact-Analyse (`analyze-impact/`), Approver-Impact-Context und den Dispositions pro Finding. | `/api/v1/change-requests/`, `/api/v1/change-requests/{pk}/analyze-impact/`, `/api/v1/change-requests/{pk}/impact-context/`, `/api/v1/change-requests/{pk}/impact-findings/`, `/api/v1/change-requests/{pk}/impact-runs/(?P<run_id>[^/.]+)/`, `/api/v1/change-requests/{pk}/transition/`, `/api/v1/change-requests/{pk}/transitions/` | `change_request` (12) | `/change-requests/:id` | `backend/rest_api/tests/test_change_request_api.py`, `backend/application/tests/test_change_impact_service.py`, `backend/mcp_server/tests/test_change_request_analyze_impact_tool.py` |
| `CC-02` | **Review-Meilensteine** | Geplante formale Reviews (SRR/PDR/CDR/TRR/ORR) mit optionaler Baseline-Bindung (`bind-baseline/`), eingefrorenem Audit-Snapshot (`record-audit/`) und Hard-Delete. | `/api/v1/milestones/`, `/api/v1/milestones/{pk}/bind-baseline/`, `/api/v1/milestones/{pk}/record-audit/` | `milestone` (7) | `/baselines` | `backend/rest_api/tests/test_milestone_views_879.py`, `backend/mcp_server/tests/test_milestone_tool_group_879.py` |

### A6 · Governance & Review

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `GV-01` | **Pending-Review-Queue** | Einträge, die einen Sprung vor einem menschlichen Freigabe-Gate stehen, plus die Entscheidungen approve/reject/request-changes. | `/api/v1/reviews/`, `/api/v1/reviews/pending/`, `/api/v1/workspaces/{workspace_id}/reviews/pending/` | `review` (4) | `/reviews` | `backend/rest_api/tests/test_review_pending_1089.py`, `backend/mcp_server/tests/test_review_tool_group.py` |
| `GV-02` | **Vorschlags-Inbox** | Durable offene Vorschläge aus Capture- oder KI-Läufen; ein Mensch nimmt jeden an oder lehnt ihn ab. Wird innerhalb der Reviews-Seite gerendert. | `/api/v1/suggestions/`, `/api/v1/suggestions/capture/`, `/api/v1/suggestions/{suggestion_id}/accept/`, `/api/v1/suggestions/{suggestion_id}/reject/` | `suggestion` (4) | `/reviews` | `backend/rest_api/tests/test_suggestion_views.py`, `backend/mcp_server/tests/test_suggestion_tool_group.py` |
| `GV-03` | **Beratende Qualitätsbewertung** | LLM-Qualitätsurteil für Requirement/Adr/TestCase/Risk plus die Bewertungshistorie. | `/api/v1/workspaces/{workspace_id}/quality/assess/`, `/api/v1/workspaces/{workspace_id}/quality/{entity_type}/{entity_id}/` | `quality` (2) | — | `backend/rest_api/tests/test_quality_views_378.py`, `backend/application/tests/test_quality_service_378.py`, `backend/mcp_server/tests/test_quality_tool_group_378.py` |
| `GV-04` | **SE-Auditor: Regeln, Lauf & Waiver** | Regelkatalog, Audit-Lauf pro Workspace, automatische Remediation, KI-Refactoring-Pakete und Waiver. | `/api/v1/audit/rules/`, `/api/v1/workspaces/{workspace_id}/audit/`, `/api/v1/workspaces/{workspace_id}/audit/remediate/`, `/api/v1/workspaces/{workspace_id}/audit/ai-review/`, `/api/v1/workspaces/{workspace_id}/audit/waivers/` | `audit` (6) | `/audit` | `backend/rest_api/tests/test_audit_rules_and_filters_1262.py`, `backend/rest_api/tests/test_audit_waivers_569_rest.py`, `backend/mcp_server/tests/test_audit_tool_group.py` |
| `GV-05` | **Audit-Log & Event-Dead-Letter-Queue** | Abfrage des Audit-Trails auf Operationsebene und Replay fehlgeschlagener Domain-Events (MCP-only-Oberfläche). | — | `audit` (6), `events` (2) | — | `backend/audit/tests/test_writer.py`, `backend/application/tests/test_audit_service.py`, `backend/mcp_server/tests/test_audit_tool_group.py` |
| `GV-06` | **RBAC, Item-Permissions & Durchsetzung** | Vier Workspace-Rollen, Item-Regeln read/write/none, mandantenweite Defaults und das Mismatch-Log. | `/api/v1/workspaces/{workspace_id}/permissions/`, `/api/v1/permission-defaults/`, `/api/v1/permission-defaults/enforcement/`, `/api/v1/permission-defaults/enforcement/flip/`, `/api/v1/workspaces/{workspace_id}/permission-definition/`, `/api/v1/workspaces/{workspace_id}/permission-definition/reset/`, `/api/v1/permission-mismatches/` | `permissions` (4) | — | `backend/auth_tenancy/tests/test_item_permission_rest.py`, `backend/rest_api/tests/test_rbac_role_auth_matrix.py`, `backend/mcp_server/tests/test_permissions_tool_group.py` |

### A7 · Workflow & Konfiguration

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `WF-01` | **Workflow-Definitionen & Übergänge** | State-Machines pro Workspace (Zustände und Übergänge), Liste erlaubter Übergänge, gegatete Übergänge und der Outdate-/Reactivate-Ausweg für jede workflow-geführte Entity. | `/api/v1/workflows/`, `/api/v1/workflows/definition/`, `/api/v1/workflows/definition/states/`, `/api/v1/workflows/definition/states/(?P<state_id>[^/]+)/`, `/api/v1/workflows/definition/transitions/`, `/api/v1/workflows/definition/transitions/(?P<transition_id>[^/]+)/`, `/api/v1/workflows/definition/initialize/`, `/api/v1/workflows/definition/reset/`, `/api/v1/requirements/{pk}/transitions/`, `/api/v1/requirements/{pk}/reactivate/` | `artifact` (15) | `/workflows` | `backend/rest_api/tests/test_workflow_definition_views_rest.py`, `backend/workflow/tests/test_available_transitions.py`, `backend/workflow/tests/test_outdate_reactivate.py` |
| `WF-02` | **Globale Workflow-Defaults** | Mandantenweite Default-Graphen (Zustände, Übergänge, Gates), die nicht angepasste Workspaces erben. | `/api/v1/workflow-defaults/` | `workflow_default` (9) | `/workflows` | `backend/rest_api/tests/test_global_default_smoke.py`, `backend/workflow/tests/test_global_definition_store_atomicity.py`, `backend/mcp_server/tests/test_workflow_default_tool_group.py` |
| `WF-03` | **Attribut-Definitionen & Katalog** | Attribut-Schema pro Typ (globale Defaults, Workspace-Overrides), der wiederverwendbare Katalog und die Schema-Erkundung. | `/api/v1/attribute-catalog/`, `/api/v1/attribute-defaults/`, `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/`, `/api/v1/attribute-schema/` | `attribute_catalog` (9), `attribute_definition` (13) | `/attributes` | `backend/rest_api/tests/test_attribute_catalog_views.py`, `backend/rest_api/tests/test_attribute_definition_views.py`, `backend/mcp_server/tests/test_attribute_definition_tools.py` |
| `WF-04` | **Attributwert-Migration (AWMS)** | Deklarative Migrationspläne: Dry-Run, Apply mit Vorher-Bildern und Rollback auf einen früheren Lauf. | `/api/v1/attribute-migration/plan/`, `/api/v1/attribute-migration/apply/`, `/api/v1/attribute-migration/runs/`, `/api/v1/attribute-migration/runs/{run_id}/rollback/` | `attribute_migration` (6) | — | `backend/rest_api/tests/test_attribute_migration_views.py`, `backend/attribute_definitions/tests/test_migration_plans.py`, `backend/mcp_server/tests/test_attribute_migration_tools.py` |
| `WF-05` | **Create-Form- & Tree-Display-Konfiguration** | Feldauswahl für Anlege-Dialog und Navigationsbaum pro Typ auf drei Ebenen (user / workspace / global). | `/api/v1/users/me/create-form-config/`, `/api/v1/system/create-form-config/`, `/api/v1/workspaces/{workspace_id}/create-form-config/`, `/api/v1/users/me/tree-display-config/`, `/api/v1/system/tree-display-config/`, `/api/v1/workspaces/{workspace_id}/tree-display-config/` | `create_form_definition` (4), `tree_display_config` (2) | — | `backend/rest_api/tests/test_create_form_config_views.py`, `backend/rest_api/tests/test_tree_display_config_views.py`, `backend/mcp_server/tests/test_create_form_config_tool_group.py` |
| `WF-06` | **Gespeicherte Sichten & Tabellenzustand** | Benannte, wieder ausführbare Tabellensichten (privat oder workspaceweit) plus das eigene Tabellen-Layout des Aufrufers. | `/api/v1/saved-views/`, `/api/v1/saved-views/{pk}/`, `/api/v1/saved-views/{pk}/apply/`, `/api/v1/users/me/table-view-state/`, `/api/v1/artifacts/table/` | `saved_view` (5) | — | `backend/rest_api/tests/test_saved_view_views.py`, `backend/application/tests/test_table_query_service.py`, `backend/mcp_server/tests/test_saved_view_tools.py` |
| `WF-07` | **Präferenzwerte** | Registry bekannter Präferenz-Schlüssel mit Auflösung user < workspace < global auf drei Ebenen. | `/api/v1/preference-values/registry/`, `/api/v1/users/me/preference-values/`, `/api/v1/users/me/preference-values/effective/`, `/api/v1/workspaces/{workspace_id}/preference-values/`, `/api/v1/workspaces/{workspace_id}/preference-values/effective/`, `/api/v1/system/preference-values/`, `/api/v1/users/me/preferences/` | `preference` (4) | `/profile` | `backend/rest_api/tests/test_preference_value_views.py`, `backend/mcp_server/tests/test_preference_tool_group.py` |
| `WF-08` | **Reaktionsregeln** | Admin-konfigurierte Regeln auf Attributänderungen/Statuswechsel (set_value, warn, block, add_comment, recompute_linked) mit Probelauf, Job-Steuerung, Regelprotokoll und Nachrechnen. REST ist die volle Verwaltung; MCP v1 liest nur (reaction_rule.*). | `/api/v1/reaction-rules/`, `/api/v1/reaction-rules/{rule_id}/`, `/api/v1/reaction-rules/validate/`, `/api/v1/reaction-rules/{rule_id}/dry-run/`, `/api/v1/reaction-rules/jobs/`, `/api/v1/reaction-rules/jobs/{job_id}/retry/`, `/api/v1/reaction-rules/jobs/{job_id}/cancel/`, `/api/v1/reaction-rules/log/`, `/api/v1/reaction-rules/recompute/`, `/api/v1/reaction-rules/capabilities/` | `reaction_rule` (2) | — | `backend/rest_api/tests/test_reaction_rule_api.py`, `backend/mcp_server/tests/test_reaction_rule_tool_group.py`, `backend/application/tests/test_reaction_rule_service.py` |

### A8 · KI, Memory & Prompts

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `AI-01` | **KI-Ableitung** | LLM-Entwürfe als REST-Endpunkte: Needs→Requirements (mit Accept), Requirement-Zerlegung (mit Accept), Architektur-Vorschlag, Testfall-Ableitung, Risiken aus einem Architektur-Element, ADRs aus Freitext und Glossarbegriffe aus dem Workspace. | `/api/v1/needs/{pk}/derive-requirements/`, `/api/v1/needs/{pk}/derive-requirements/accept/`, `/api/v1/requirements/{pk}/decompose-next-level/`, `/api/v1/requirements/{pk}/decompose-next-level/accept/`, `/api/v1/requirements/{pk}/suggest-architecture/`, `/api/v1/requirements/{pk}/derive-testcase/`, `/api/v1/architecture/{pk}/derive-risks/`, `/api/v1/adrs/derive-from-decision/`, `/api/v1/glossary/derive/` | `ai_derivation` (6) | `/requirements`, `/needs`, `/architecture` | `backend/rest_api/tests/test_ai_derivation_rest_parity_1358.py`, `backend/application/tests/test_ai_derivation_service.py`, `backend/mcp_server/tests/test_ai_derivation_tool_group.py` |
| `AI-02` | **KI-Zusammenfassungen** | Zusammenfassung eines Artefakts auf Abruf, Roster pro Typ und Workspace, manueller Refresh und Degradations-Report. | `/api/v1/artifacts/{artifact_id}/summary/`, `/api/v1/workspaces/{workspace_id}/summaries/`, `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/`, `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/refresh/` | `summary` (2) | — | `backend/rest_api/tests/test_artifact_summary_1792.py`, `backend/application/tests/test_artifact_summary_service.py`, `backend/mcp_server/tests/test_summary_tools.py` |
| `AI-03` | **Langzeit-Memory** | Memory-Tiers für Workspace/User/Artefakt auf pgvector, semantische Suche, Digest, Ask und DSGVO-Export/Löschung. | `/api/v1/memory/me/`, `/api/v1/workspaces/{workspace_id}/memory/entries/`, `/api/v1/workspaces/{workspace_id}/memory/search/`, `/api/v1/workspaces/{workspace_id}/memory/digest/`, `/api/v1/workspaces/{workspace_id}/memory/ask/`, `/api/v1/artifacts/{artifact_id}/memory/`, `/api/v1/system/memory/entries/`, `/api/v1/system/memory/projection/`, `/api/v1/system/memory/workspaces/` | `memory` (20) | `/memory` | `backend/memory/tests/test_memory_rest.py`, `backend/application/tests/test_memory_settings_service.py`, `backend/mcp_server/tests/test_memory_tool_group.py` |
| `AI-04` | **Prompt-Templates & Variablen** | Versionierte Prompt-Slots mit Workspace-Overrides, ein Variablen-Katalog und die drei Offline-Validierungsstufen. | `/api/v1/prompt-templates/`, `/api/v1/prompt-templates/slots/`, `/api/v1/prompt-templates/slots/{name}/validate/`, `/api/v1/prompt-templates/slots/{name}/render-preview/`, `/api/v1/prompt-templates/slots/{name}/review/`, `/api/v1/prompt-variables/`, `/api/v1/prompt-variables/{name}/` | `prompt_template` (10), `prompt_variable` (4) | `/settings` | `backend/rest_api/tests/test_prompt_template_slots.py`, `backend/rest_api/tests/test_prompt_validation_2264.py`, `backend/mcp_server/tests/test_prompt_template_tool_group.py` |
| `AI-05` | **LLM-, Review-Policy- & Context-Graph-Einstellungen** | Mandantenweite LLM-Einstellungen, KI-Review-Policy pro Workspace, der abgeleitete Context Graph und die Admin-Embedding-Pflege. | `/api/v1/llm-settings/`, `/api/v1/workspaces/{workspace_id}/review-policy/`, `/api/v1/workspaces/{workspace_id}/context-graph-settings/`, `/api/v1/workspaces/{workspace_id}/context-graph-settings/rebuild/`, `/api/v1/system/artifact-vector-settings/` | — | `/settings` | `backend/rest_api/tests/test_review_policy_views.py`, `backend/rest_api/tests/test_context_graph_settings_views.py`, `backend/llm_adapter/tests/test_provider_contracts.py` |

### A9 · Dokumente & Zusammenarbeit

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `DC-01` | **Dokumente & Leseansicht** | Markdown-Dokument-Artefakt mit nummerierten Kapiteln, Edit-Locks pro Feld, Freeze beim Release, Leseansicht, Versions-Diff und die Projection-Sichtung (adopt / confirm-projection). | `/api/v1/documents/`, `/api/v1/documents/{pk}/view/`, `/api/v1/documents/{pk}/diff/`, `/api/v1/documents/{pk}/versions/`, `/api/v1/documents/{pk}/projection/`, `/api/v1/documents/{pk}/adopt/`, `/api/v1/documents/{pk}/confirm-projection/`, `/api/v1/documents/projection-status/` | `document` (14) | `/documents` | `backend/rest_api/tests/test_document_views.py`, `backend/application/tests/test_document_service.py`, `backend/mcp_server/tests/test_document_tool_group.py` |
| `DC-02` | **Work Items** | Fortschrittstragende Knoten in einem Dokument mit Resume-Hinweisen, Blocked-Grund, tier-getriebenem Workflow und Diff-/Versions-Read. Werden innerhalb der Leseansicht eines Dokuments gerendert. | `/api/v1/work-items/`, `/api/v1/work-items/resume/`, `/api/v1/work-items/{pk}/transition/`, `/api/v1/work-items/{pk}/diff/`, `/api/v1/work-items/{pk}/versions/` | `work_item` (11) | `/documents/:id` | `backend/rest_api/tests/test_work_item_views.py`, `backend/application/tests/test_work_item_service.py`, `backend/mcp_server/tests/test_work_item_tool_group.py` |
| `DC-03` | **Kommentare & Notifications** | Kommentar-Threads an Artefakten plus der eigene Notification-Feed und die Zustellpräferenzen. | `/api/v1/comments/`, `/api/v1/artifacts/{artifact_id}/comments/`, `/api/v1/comments/{pk}/resolve/`, `/api/v1/notifications/`, `/api/v1/users/me/notification-preferences/` | `comment` (4) | — | `backend/rest_api/tests/test_comment_endpoints.py`, `backend/rest_api/tests/test_notification_endpoints.py`, `backend/mcp_server/tests/test_comment_tool_group.py` |

### A10 · Suche & Discovery

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `SR-01` | **Hybride Artefakt-Suche** | Lexikalische, Volltext- und Embedding-Suche über alle Artefakttypen, RRF-fusioniert, mit absolutem Relevanz-Score. Die Oberfläche ist das Such-Overlay der Shell, keine eigene Seite. | `/api/v1/search/` | `artifact` (15) | `GlobalSearch` (`frontend/src/components/NavigationShell/SidebarNavigation.tsx`) | `backend/rest_api/tests/test_search_views.py`, `backend/application/tests/test_search_service.py`, `backend/application/tests/test_search_semantic_fusion.py` |

### A11 · Glossar & Terminologie

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `GL-01` | **Glossarbegriffe & Referenzen** | Begriffskatalog mit versionsgebundenen Referenz-Tokens (resolve / insert / upgrade-to-head) und der LLM-Ableitung von Begriffen aus einem Workspace. | `/api/v1/glossary/`, `/api/v1/glossary/references/resolve/`, `/api/v1/glossary/references/insert/`, `/api/v1/glossary/references/upgrade-to-head/`, `/api/v1/glossary/{pk}/diff/`, `/api/v1/glossary/derive/` | `glossary` (9) | `/glossary` | `backend/rest_api/tests/test_glossary_references_1266.py`, `backend/application/tests/test_glossary_service.py`, `backend/mcp_server/tests/test_glossary_reference_tools.py` |

### A12 · Ziele & Strategie

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `GO-01` | **Goals & MainGoal** | Lineage-versionierte Ziele und das Aggregat der freigegebenen Ziele (MainGoal), inklusive current-/generate-Read und dem Approve-Gate. | `/api/v1/goals/`, `/api/v1/goals/{pk}/outdate/`, `/api/v1/goals/{pk}/reactivate/`, `/api/v1/main-goals/`, `/api/v1/main-goals/current/`, `/api/v1/main-goals/generate/`, `/api/v1/main-goals/{pk}/approve/` | `goal` (9), `main_goal` (6) | `/goals` | `backend/rest_api/tests/test_goal_views_rest.py`, `backend/rest_api/tests/test_main_goal_views.py`, `backend/mcp_server/tests/test_goal_tools.py` |

### A13 · Entscheidungs- & Issue-Records

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `RC-01` | **ADRs** | Architecture Decision Records mit Supersede-Verknüpfung, derive-from-decision, den Workflow-Zuständen und dem Diff-/Versions-Read. | `/api/v1/adrs/`, `/api/v1/adrs/{pk}/supersede/`, `/api/v1/adrs/{pk}/diff/`, `/api/v1/adrs/{pk}/versions/`, `/api/v1/adrs/derive-from-decision/` | `adr` (7) | `/adrs` | `backend/rest_api/tests/test_adr_viewset_rest.py`, `backend/application/tests/test_adr_service.py`, `backend/mcp_server/tests/test_entity_surface_parity.py` |
| `RC-02` | **Risiken** | Risikoregister mit Eintrittswahrscheinlichkeit/Auswirkung, Mitigationsstrategie und Trace-Links auf das Bedrohte. | `/api/v1/risks/` | `risk` (7) | `/risks` | `backend/rest_api/tests/test_risk_issue_change_request_views_rest.py`, `backend/application/tests/test_risk_service.py`, `backend/mcp_server/tests/test_entity_surface_parity.py` |
| `RC-03` | **Issues** | Verfolgte Defekte/Verbesserungen mit Schweregrad, Tags, Assignees und einer kleingeschriebenen Workflow-Vokabel. | `/api/v1/issues/` | `issue` (6) | `/issues` | `backend/rest_api/tests/test_issue_tags.py`, `backend/application/tests/test_issue_service.py`, `backend/mcp_server/tests/test_entity_surface_parity.py` |

### A14 · Interview-gestützte Elicitation

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `IV-01` | **Interviews** | Geführte Elicitation-Sitzungen (einzel- oder mehrartefaktig), Zug um Zug gesteuert: answer, chat, state, grounding, propose, set_target, formalize und abandon. | `/api/v1/interviews/`, `/api/v1/interviews/{pk}/answer/`, `/api/v1/interviews/{pk}/chat/`, `/api/v1/interviews/{pk}/state/`, `/api/v1/interviews/{pk}/grounding/`, `/api/v1/interviews/{pk}/propose/`, `/api/v1/interviews/{pk}/set_target/`, `/api/v1/interviews/{pk}/formalize/`, `/api/v1/interviews/{pk}/abandon/`, `/api/v1/interviews/by-artifact/(?P<artifact_id>[^/.]+)/` | `interview` (13) | `/interviews`, `/interviews/:id` | `backend/rest_api/tests/test_interview_views.py`, `backend/application/tests/test_interview_service.py`, `backend/mcp_server/tests/test_interview_tool_group.py` |

### A15 · Import & Export

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `IX-01` | **CSV-Bulk-Import & -Export** | Workspace-bezogener CSV-Import/Export für die übertragbaren Artefakttypen mit strikter Wertesemantik. | `/api/v1/workspaces/{pk}/import/csv/`, `/api/v1/workspaces/{pk}/export/csv/` | — | `/import` | `backend/rest_api/tests/test_csv_import.py`, `backend/rest_api/tests/test_csv_export.py`, `backend/application/tests/test_import_service.py` |
| `IX-02` | **ReqIF-1.2-Import & -Export** | Requirements-Austausch-Roundtrip inklusive Requirements, Testfällen und ICDs. | `/api/v1/workspaces/{pk}/export/reqif/`, `/api/v1/workspaces/{pk}/import/reqif/` | — | `/data-transfer` | `backend/rest_api/tests/test_reqif_import.py`, `backend/rest_api/tests/test_reqif_export.py`, `backend/application/tests/test_reqif_export_service.py` |
| `IX-03` | **Snapshots & generischer Export** | Vollständiger Workspace-Snapshot-Export/-Import, ZIP-Export auf Abruf mit Polling und Export pro Entity. | `/api/v1/workspaces/{pk}/export/snapshot/`, `/api/v1/workspaces/{pk}/import/snapshot/`, `/api/v1/workspaces/{pk}/export/entity/`, `/api/v1/workspaces/{pk}/export/snapshot/zip/`, `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/status/`, `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/download/` | — | `/data-transfer` | `backend/rest_api/tests/test_snapshot_endpoints.py`, `backend/rest_api/tests/test_generic_export.py`, `backend/application/tests/test_workspace_snapshot_service.py` |

### A16 · Administration & Betrieb

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `OP-01` | **Backups & Restore** | Admin-only Backup/Restore auf Artefaktebene mit Captcha-Bestätigung und Audit-Eintrag. | `/api/v1/admin/backups/`, `/api/v1/admin/restore/` | `admin` (3) | `/system-settings` | `backend/admin_ops/tests/test_rest.py`, `backend/admin_ops/tests/test_checked_restore_p7.py`, `backend/mcp_server/tests/test_admin_tool_group.py` |
| `OP-02` | **System-Health, Banner, Themes & Rate-Limits** | Infra-Snapshot, globale/Workspace-Banner, Theme-Paletten und zur Laufzeit konfigurierbare Throttles. | `/api/v1/admin/health/`, `/api/v1/admin/rate-limits/`, `/api/v1/admin/rate-limits/global/`, `/api/v1/admin/banners/global/`, `/api/v1/workspaces/{workspace_id}/banner/`, `/api/v1/admin/theme-palettes/`, `/api/v1/users/me/theme-preference/`, `/api/v1/system/theme-default/` | — | `/system-settings` | `backend/admin_ops/tests/test_health_rest.py`, `backend/admin_ops/tests/test_banner_rest.py`, `backend/admin_ops/tests/test_theme_palette_rest.py` |
| `OP-03` | **Nutzer, Workspaces & Mitglieder** | Mandantenweiter Nutzer-Lebenszyklus, Tenant-Admin-Grants, Workspace-Lebenszyklus und Rollen-Suspend/Reactivate, dazu die Workspace-Governance-Reads und die Lifecycle-Actions (`overview/`, `tree/`, `tiers/`, `locks/`, `preset/`, `clone/`, `close/`, `reactivate/`). | `/api/v1/users/`, `/api/v1/users/{pk}/activate/`, `/api/v1/users/{pk}/deactivate/`, `/api/v1/users/{pk}/tenant-admin/`, `/api/v1/workspaces/`, `/api/v1/workspaces/overview/`, `/api/v1/workspaces/{pk}/tree/`, `/api/v1/workspaces/{pk}/tiers/`, `/api/v1/workspaces/{pk}/locks/`, `/api/v1/workspaces/{pk}/preset/`, `/api/v1/workspaces/{pk}/clone/`, `/api/v1/workspaces/{pk}/close/`, `/api/v1/workspaces/{pk}/reactivate/`, `/api/v1/workspaces/{workspace_id}/members/`, `/api/v1/workspaces/{workspace_id}/members/{user_id}/suspend/`, `/api/v1/workspaces/{workspace_id}/members/{user_id}/reactivate/` | `user` (9), `workspace` (16) | `/user-management`, `/settings` | `backend/rest_api/tests/test_user_management_views.py`, `backend/auth_tenancy/tests/test_workspace_members_mutations.py`, `backend/mcp_server/tests/test_users_tool_group.py` |
| `OP-04` | **SE-Metriken** | Registrierter Metrik-Katalog und die gecachte Berechnung pro Workspace mit Volatilitäts-Zeitfenster. | `/api/v1/metrics/`, `/api/v1/metrics/catalog/` | `metrics` (2) | `/metrics` | `backend/rest_api/tests/test_metrics_views.py`, `backend/se_metrics/tests/test_registry_1265.py`, `backend/mcp_server/tests/test_metrics_tool_group.py` |
| `OP-05` | **PDF-Report & Allocation-View** | Serverseitig gerenderter PDF-Report für einen Workspace (`?layout=requirement_document|traceability_matrix`, reportlab) und die flache Allocation-View, aus der die Verbindungs-Ansicht ihre Karten baut. Der PDF-Export wird von der Web-UI nicht aufgerufen — die UI-Spalte nennt deshalb nur die Verbindungs-Ansicht. | `/api/v1/workspaces/{pk}/reports/pdf/`, `/api/v1/workspaces/{pk}/allocation-view/` | — | `/connections` | `backend/rest_api/tests/test_pdf_report_endpoint.py`, `backend/application/tests/test_allocation_view.py`, `backend/rest_api/tests/test_page_size_semantics_2361.py` |

### A17 · Authentifizierung & Mandanten

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `AU-01` | **Login, MFA & Session** | Cookie-JWT-Login (zweistufig mit TOTP), Silent-Refresh, Logout, Passwortwechsel und MFA-Einrichtung. | `/api/v1/auth/login/`, `/api/v1/auth/login/mfa/`, `/api/v1/auth/logout/`, `/api/v1/auth/refresh/`, `/api/v1/auth/me/`, `/api/v1/auth/password/change/`, `/api/v1/auth/mfa/status/`, `/api/v1/auth/mfa/totp/enroll/`, `/api/v1/auth/mfa/totp/confirm/`, `/api/v1/auth/mfa/disable/`, `/api/v1/auth/mfa/recovery-codes/regenerate/` | — | `/profile` | `backend/rest_api/tests/test_auth_login.py`, `backend/rest_api/tests/test_mfa_views_1308.py`, `backend/rest_api/tests/test_auth_refresh.py` |
| `AU-02` | **API-Keys** | API-Keys pro Agent mit Workspace-Fence, granularen Scopes und Tool-Gruppen-Kuration. | `/api/v1/api-keys/` | — | `/user-management` | `backend/auth_tenancy/tests/test_api_key_rest.py`, `backend/rest_api/tests/test_api_key_tool_groups_rest.py`, `backend/auth_tenancy/tests/test_api_key_granular_scopes_865.py` |
| `AU-03` | **Mandantentrennung & Row-Level-Security** | Thread-lokaler Tenant-Context mit RLS auf jeder mandantengebundenen Tabelle und die Auflösung der zugänglichen Workspaces. | `/api/v1/workspaces/` | — | — | `backend/persistence/tests/test_rls_coverage.py`, `backend/auth_tenancy/tests/test_tenant_context.py`, `backend/persistence/tests/test_tenant_isolation.py` |

### A18 · Clients & Integrationen

| ID | Funktion | Was sie tut | REST | MCP-Gruppe | UI-Route | Verifiziert durch |
|----|----------|-------------|------|------------|----------|-------------------|
| `CI-01` | **MCP-Transporte & Tool-Katalog** | Streamable-HTTP- und SSE-Transport, stdio-Bridge, Protokoll-Aushandlung und der Tool-Gruppen-Katalog. | — | `tool` (1) | — | `backend/mcp_server/tests/test_mcp_canonical_route_1292.py`, `backend/mcp_server/tests/test_streamable_http_session.py`, `backend/mcp_server/tests/test_introspection_tool_group.py` |
| `CI-02` | **Client-Installer** | Eine Seite pro unterstütztem MCP-Client, gerendert aus einer Registry, damit die Konfigurationsartefakte nicht auseinanderlaufen. | — | — | — | `clients/registry.yaml` (kein Test), `scripts/clients/render.py`, `scripts/tests/test_client_plugin_parity.py` |
| `CL-01` | **Android-Client** | Nativer Kotlin/Jetpack-Compose-Zweitclient auf derselben `/api/v1/`-Oberfläche: Quick Capture in die Vorschlags-Inbox, Mehrartefakt-Interviews mit Offline-Turn-Queue, Suche und eine Android-Automotive-Oberfläche. | — | — | — | `android/README.md` (kein Test), `.github/workflows/android.yml` (kein Test), `android/settings.gradle.kts` (kein Test) |

## 5. Vollständiges REST-Routen-Inventar

Vier abgeleitete Quellen: die Router-Registrierungen (§5.1), die expliziten
`path()`-Routen (§5.2), die Muster der in den REST-Namensraum eingebundenen
URLconfs (§5.3) und die `@action`-Decorators der ViewSets (§5.4). Jede Route
unten hängt unter `/api/v1/`.

### 5.1 Router-Collections

Die Spalte `list`/`retrieve` ist aus den View-Klassen gelesen: eine
registrierte Collection bietet nicht automatisch einen Listen-Endpunkt.

| Collection | ViewSet | Art | `list` / `retrieve` |
|------------|---------|-----|---------------------|
| `/api/v1/adrs/` | `AdrViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/api-keys/` | `ApiKeyViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/architecture/` | `ArchitectureElementViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/artifacts/` | `ArtifactViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/baselines/` | `BaselineViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/change-requests/` | `ChangeRequestViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/comments/` | `CommentViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/diagrams/` | `DiagramViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/documents/` | `DocumentViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/glossary/` | `GlossaryTermViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/goals/` | `GoalViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/groups/` | `GroupViewSet` | Collection | `list` |
| `/api/v1/icds/` | `IcdViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/interviews/` | `InterviewViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/issues/` | `IssueViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/main-goals/` | `MainGoalViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/metrics/` | `MetricsViewSet` | Collection | `list` |
| `/api/v1/milestones/` | `MilestoneViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/needs/` | `StakeholderNeedViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/notifications/` | `NotificationViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/requirements/` | `RequirementViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/risks/` | `RiskViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/search/` | `SearchViewSet` | Collection | `list` |
| `/api/v1/test-cases/` | `TestCaseViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/test-plans/` | `TestPlanViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/test-runs/` | `TestRunViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/trace-links/` | `TraceLinkViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/traceability/` | `TraceabilityViewSet` | Collection | *nur Actions* |
| `/api/v1/work-items/` | `WorkItemViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/workflows/` | `WorkflowDefinitionViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/workspaces/` | `WorkspaceViewSet` | Collection | `list`, `retrieve` |
| `/api/v1/changerequests/` | `ChangeRequestViewSet` | Alt-Alias | `list`, `retrieve` |
| `/api/v1/maingoals/` | `MainGoalViewSet` | Alt-Alias | `list`, `retrieve` |
| `/api/v1/testcases/` | `TestCaseViewSet` | Alt-Alias | `list`, `retrieve` |
| `/api/v1/testruns/` | `TestRunViewSet` | Alt-Alias | `list`, `retrieve` |
| `/api/v1/tracelinks/` | `TraceLinkViewSet` | Alt-Alias | `list`, `retrieve` |

### 5.2 Explizit deklarierte Routen

| Route | Handler |
|-------|---------|
| `/api/v1/admin/backups/` | `BackupListCreateView` |
| `/api/v1/admin/banners/global/` | `GlobalBannerView` |
| `/api/v1/admin/embeddings/align/` | `EmbeddingAlignView` |
| `/api/v1/admin/embeddings/reembed/` | `EmbeddingReembedView` |
| `/api/v1/admin/embeddings/status/` | `EmbeddingStatusView` |
| `/api/v1/admin/health/` | `SystemHealthView` |
| `/api/v1/admin/rate-limits/` | `RateLimitsView` |
| `/api/v1/admin/rate-limits/global/` | `GlobalRateLimitsView` |
| `/api/v1/admin/restore/` | `AdminRestoreView` |
| `/api/v1/admin/theme-palettes/` | `ThemePaletteListView` |
| `/api/v1/admin/theme-palettes/{key}/` | `ThemePaletteDetailView` |
| `/api/v1/admin/theme-palettes/{key}/export/` | `ThemePaletteExportView` |
| `/api/v1/allocations/` | `AllocationListView` |
| `/api/v1/architecture/{element_id}/release-impact/` | `ElementReleaseImpactView` |
| `/api/v1/architecture/{element_id}/release-status/{task_id}/` | `ElementReleaseStatusView` |
| `/api/v1/architecture/{element_id}/release/` | `ElementReleaseView` |
| `/api/v1/artifacts/{artifact_id}/comments/` | `ArtifactCommentsView` |
| `/api/v1/artifacts/{artifact_id}/context/` | `ArtifactContextView` |
| `/api/v1/artifacts/{artifact_id}/memory/` | `ArtifactMemoryView` |
| `/api/v1/artifacts/{artifact_id}/memory/digest/` | `ArtifactMemoryDigestView` |
| `/api/v1/artifacts/{artifact_id}/summary/` | `ArtifactSummaryView` |
| `/api/v1/artifacts/bulk-transition/` | `ArtifactBulkTransitionView` |
| `/api/v1/artifacts/bulk-update/` | `ArtifactBulkUpdateView` |
| `/api/v1/artifacts/table/` | `TableQueryView` |
| `/api/v1/attribute-catalog/` | `AttributeCatalogListView` |
| `/api/v1/attribute-catalog/{entry_id}/` | `AttributeCatalogDetailView` |
| `/api/v1/attribute-catalog/{entry_id}/add-to-definition/` | `AttributeCatalogAddToDefinitionView` |
| `/api/v1/attribute-catalog/{entry_id}/deprecate/` | `AttributeCatalogDeprecateView` |
| `/api/v1/attribute-catalog/export/` | `AttributeCatalogExportView` |
| `/api/v1/attribute-catalog/import/` | `AttributeCatalogImportView` |
| `/api/v1/attribute-catalog/search/` | `AttributeCatalogSearchView` |
| `/api/v1/attribute-defaults/` | `AttributeDefaultsListView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/` | `AttributeDefaultsDetailView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/export/` | `AttributeDefaultsExportView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/import/` | `AttributeDefaultsImportView` |
| `/api/v1/attribute-defaults/{item_type}/{preset}/reorder/` | `AttributeDefaultsReorderView` |
| `/api/v1/attribute-migration/` | `AttributeMigrationApplyView` |
| `/api/v1/attribute-migration/apply/` | `AttributeMigrationApplyView` |
| `/api/v1/attribute-migration/plan/` | `AttributeMigrationPlanView` |
| `/api/v1/attribute-migration/runs/` | `AttributeMigrationRunListView` |
| `/api/v1/attribute-migration/runs/{run_id}/` | `AttributeMigrationRunDetailView` |
| `/api/v1/attribute-migration/runs/{run_id}/rollback/` | `AttributeMigrationRollbackView` |
| `/api/v1/attribute-schema/` | `AttributeSchemaView` |
| `/api/v1/audit/rules/` | `AuditRuleCatalogView` |
| `/api/v1/auth/login/` | `LoginView` |
| `/api/v1/auth/login/mfa/` | `LoginMfaView` |
| `/api/v1/auth/logout/` | `LogoutView` |
| `/api/v1/auth/me/` | `MeView` |
| `/api/v1/auth/mfa/disable/` | `MfaDisableView` |
| `/api/v1/auth/mfa/recovery-codes/regenerate/` | `MfaRecoveryCodesRegenerateView` |
| `/api/v1/auth/mfa/status/` | `MfaStatusView` |
| `/api/v1/auth/mfa/totp/confirm/` | `MfaConfirmView` |
| `/api/v1/auth/mfa/totp/enroll/` | `MfaEnrollView` |
| `/api/v1/auth/password/change/` | `PasswordChangeView` |
| `/api/v1/auth/refresh/` | `RefreshView` |
| `/api/v1/bundle-compression-status/{task_id}/` | `BundleCompressionStatusView` |
| `/api/v1/consistency-status/{task_id}/` | `ConsistencyStatusView` |
| `/api/v1/diagrams/{pk}/canvas-strokes/` | `CanvasStrokeView` |
| `/api/v1/diagrams/{pk}/mermaid-preview/` | `MermaidPreviewView` |
| `/api/v1/diagrams/{pk}/mermaid-source/` | `MermaidSourceView` |
| `/api/v1/filters/capabilities/` | `FilterCapabilitiesView` |
| `/api/v1/filters/dialects/` | `FilterDialectsView` |
| `/api/v1/filters/validate/` | `FilterValidateView` |
| `/api/v1/link-type-defaults/` | `LinkTypeDefaultsListView` |
| `/api/v1/link-type-defaults/{key}/` | `LinkTypeDefaultsDetailView` |
| `/api/v1/llm-settings/` | `LlmSettingsView` |
| `/api/v1/memory/entries/{entry_id}/` | `MemoryEntryDetailView` |
| `/api/v1/memory/entries/{entry_id}/promote/` | `MemoryEntryPromoteView` |
| `/api/v1/memory/me/` | `MemorySelfServiceView` |
| `/api/v1/memory/me/settings/` | `MemorySelfServiceSettingsView` |
| `/api/v1/memory/webhooks/{provider}/` | `MemoryProviderWebhookView` |
| `/api/v1/memory/webhooks/honcho/` | `HonchoWebhookView` |
| `/api/v1/permission-defaults/` | `GlobalPermissionDefinitionView` |
| `/api/v1/permission-defaults/enforcement/` | `EnforcementStatusView` |
| `/api/v1/permission-defaults/enforcement/flip/` | `EnforcementFlipView` |
| `/api/v1/permission-mismatches/` | `PermissionMismatchListView` |
| `/api/v1/preference-values/registry/` | `PreferenceRegistryView` |
| `/api/v1/prompt-templates/` | `PromptTemplateView` |
| `/api/v1/prompt-templates/reset/` | `PromptTemplateResetView` |
| `/api/v1/prompt-templates/slots/` | `PromptTemplateSlotListView` |
| `/api/v1/prompt-templates/slots/{name}/` | `PromptTemplateSlotDetailView` |
| `/api/v1/prompt-templates/slots/{name}/render-preview/` | `PromptTemplateSlotRenderPreviewView` |
| `/api/v1/prompt-templates/slots/{name}/review/` | `PromptTemplateSlotReviewView` |
| `/api/v1/prompt-templates/slots/{name}/validate/` | `PromptTemplateSlotValidateView` |
| `/api/v1/prompt-variables/` | `PromptVariableListView` |
| `/api/v1/prompt-variables/{name}/` | `PromptVariableDetailView` |
| `/api/v1/public/banners/login/` | `PublicLoginBannerView` |
| `/api/v1/reaction-rules/` | `ReactionRuleCollectionView` |
| `/api/v1/reaction-rules/{rule_id}/` | `ReactionRuleDetailView` |
| `/api/v1/reaction-rules/{rule_id}/dry-run/` | `ReactionRuleDryRunView` |
| `/api/v1/reaction-rules/capabilities/` | `ReactionRuleCapabilitiesView` |
| `/api/v1/reaction-rules/jobs/` | `ReactionRuleJobsListView` |
| `/api/v1/reaction-rules/jobs/{job_id}/cancel/` | `ReactionRuleJobCancelView` |
| `/api/v1/reaction-rules/jobs/{job_id}/retry/` | `ReactionRuleJobRetryView` |
| `/api/v1/reaction-rules/log/` | `ReactionRuleLogView` |
| `/api/v1/reaction-rules/recompute/` | `ReactionRuleRecomputeView` |
| `/api/v1/reaction-rules/validate/` | `ReactionRuleValidateView` |
| `/api/v1/requirements/{pk}/history/` | `RequirementHistoryView` |
| `/api/v1/requirements/{requirement_id}/release/` | `RequirementReleaseView` |
| `/api/v1/reviews/` | `ReviewsPendingView` |
| `/api/v1/reviews/pending/` | `ReviewsPendingAliasView` |
| `/api/v1/saved-views/` | `SavedViewCollectionView` |
| `/api/v1/saved-views/{pk}/` | `SavedViewDetailView` |
| `/api/v1/saved-views/{pk}/apply/` | `SavedViewApplyView` |
| `/api/v1/schema/` | `SpectacularAPIView` |
| `/api/v1/schema/swagger-ui/` | `SpectacularSwaggerView` |
| `/api/v1/suggestions/` | `SuggestionListView` |
| `/api/v1/suggestions/{suggestion_id}/accept/` | `SuggestionAcceptView` |
| `/api/v1/suggestions/{suggestion_id}/reject/` | `SuggestionRejectView` |
| `/api/v1/suggestions/capture/` | `SuggestionCaptureView` |
| `/api/v1/system/artifact-vector-settings/` | `SystemArtifactVectorSettingsView` |
| `/api/v1/system/artifact-vector-settings/reconcile/` | `SystemArtifactVectorReconcileView` |
| `/api/v1/system/artifact-vector-settings/reset/` | `SystemArtifactVectorSettingsResetView` |
| `/api/v1/system/create-form-config/` | `CreateFormConfigGlobalView` |
| `/api/v1/system/memory-settings/` | `SystemMemorySettingsView` |
| `/api/v1/system/memory-settings/reset/` | `SystemMemorySettingsResetView` |
| `/api/v1/system/memory/entries/` | `SystemMemoryEntriesListView` |
| `/api/v1/system/memory/entries/export/` | `SystemMemoryEntriesExportView` |
| `/api/v1/system/memory/health/` | `SystemMemoryDerivationHealthView` |
| `/api/v1/system/memory/health/retry/` | `SystemMemoryDerivationRetryView` |
| `/api/v1/system/memory/projection/` | `SystemMemoryProjectionView` |
| `/api/v1/system/memory/workspaces/` | `SystemMemoryWorkspaceOverviewView` |
| `/api/v1/system/memory/workspaces/{workspace_id}/` | `SystemMemoryWorkspaceDeleteView` |
| `/api/v1/system/preference-values/` | `GlobalPreferenceLevelView` |
| `/api/v1/system/prompt-sources/` | `PromptSourceListView` |
| `/api/v1/system/prompt-sources/{source_id}/` | `PromptSourceDetailView` |
| `/api/v1/system/prompt-sources/{source_id}/prompts/` | `PromptSourceLibraryView` |
| `/api/v1/system/prompt-sources/{source_id}/prompts/{slot_name}/` | `PromptSourceLibraryBodyView` |
| `/api/v1/system/prompt-sources/{source_id}/prompts/{slot_name}/import/` | `PromptSourceLibraryImportView` |
| `/api/v1/system/prompt-sources/{source_id}/test/` | `PromptSourceTestView` |
| `/api/v1/system/theme-default/` | `TenantThemeDefaultView` |
| `/api/v1/system/tree-display-config/` | `TreeDisplayConfigGlobalView` |
| `/api/v1/traceability/suggest-links-status/{task_id}/` | `TraceabilitySuggestLinksStatusView` |
| `/api/v1/users/` | `UserViewSet` |
| `/api/v1/users/{pk}/activate/` | `UserViewSet` |
| `/api/v1/users/{pk}/deactivate/` | `UserViewSet` |
| `/api/v1/users/{pk}/tenant-admin/` | `UserViewSet` |
| `/api/v1/users/me/create-form-config/` | `CreateFormConfigUserView` |
| `/api/v1/users/me/display-preferences/` | `DisplayPreferenceView` |
| `/api/v1/users/me/notification-preferences/` | `NotificationPreferenceView` |
| `/api/v1/users/me/preference-values/` | `UserPreferenceLevelView` |
| `/api/v1/users/me/preference-values/effective/` | `UserEffectivePreferenceView` |
| `/api/v1/users/me/preferences/` | `UserPreferenceView` |
| `/api/v1/users/me/table-view-state/` | `UserTableViewStateView` |
| `/api/v1/users/me/theme-preference/` | `UserThemePreferenceView` |
| `/api/v1/users/me/tree-display-config/` | `TreeDisplayConfigUserView` |
| `/api/v1/workflow-defaults/` | `GlobalWorkflowDefinitionListView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/` | `GlobalWorkflowDefinitionDetailView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/initialize/` | `GlobalWorkflowInitializeView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/states/` | `GlobalWorkflowStatesView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/states/{state_id}/` | `GlobalWorkflowStateDetailView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/transitions/` | `GlobalWorkflowTransitionsView` |
| `/api/v1/workflow-defaults/{item_type}/{preset}/transitions/{transition_id}/` | `GlobalWorkflowTransitionDetailView` |
| `/api/v1/workspaces/{pk}/export/csv/` | `CsvExportView` |
| `/api/v1/workspaces/{pk}/export/entity/` | `GenericEntityExportView` |
| `/api/v1/workspaces/{pk}/export/reqif/` | `ReqifExportView` |
| `/api/v1/workspaces/{pk}/export/snapshot/` | `SnapshotExportView` |
| `/api/v1/workspaces/{pk}/export/snapshot/zip/` | `ZipSnapshotExportStartView` |
| `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/download/` | `ZipSnapshotExportDownloadView` |
| `/api/v1/workspaces/{pk}/export/snapshot/zip/{export_id}/status/` | `ZipSnapshotExportStatusView` |
| `/api/v1/workspaces/{pk}/import/csv/` | `CsvImportView` |
| `/api/v1/workspaces/{pk}/import/reqif/` | `ReqifImportView` |
| `/api/v1/workspaces/{pk}/import/snapshot/` | `SnapshotImportView` |
| `/api/v1/workspaces/{pk}/import/snapshot/{task_id}/status/` | `SnapshotImportStatusView` |
| `/api/v1/workspaces/{workspace_id}/architecture/decompose/` | `WorkspaceArchitectureDecomposeView` |
| `/api/v1/workspaces/{workspace_id}/architecture/decompose/commit/` | `WorkspaceArchitectureDecomposeCommitView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/` | `WorkspaceAttributeDefinitionView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/export/` | `WorkspaceAttributeDefinitionExportView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/import/` | `WorkspaceAttributeDefinitionImportView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/reorder/` | `WorkspaceAttributeDefinitionReorderView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/reset/` | `WorkspaceAttributeDefinitionResetView` |
| `/api/v1/workspaces/{workspace_id}/attribute-definitions/{item_type}/usage/` | `AttributeUsageView` |
| `/api/v1/workspaces/{workspace_id}/audit/` | `WorkspaceAuditView` |
| `/api/v1/workspaces/{workspace_id}/audit/ai-review/` | `WorkspaceAuditAiReviewView` |
| `/api/v1/workspaces/{workspace_id}/audit/remediate/` | `WorkspaceAuditRemediateView` |
| `/api/v1/workspaces/{workspace_id}/audit/waivers/` | `WorkspaceAuditWaiverView` |
| `/api/v1/workspaces/{workspace_id}/banner/` | `WorkspaceBannerView` |
| `/api/v1/workspaces/{workspace_id}/context-graph-settings/` | `ContextGraphSettingsView` |
| `/api/v1/workspaces/{workspace_id}/context-graph-settings/rebuild/` | `ContextGraphRebuildView` |
| `/api/v1/workspaces/{workspace_id}/context-graph/edges/` | `WorkspaceContextGraphEdgesView` |
| `/api/v1/workspaces/{workspace_id}/create-form-config/` | `CreateFormConfigWorkspaceView` |
| `/api/v1/workspaces/{workspace_id}/link-type-definitions/` | `WorkspaceLinkTypeListView` |
| `/api/v1/workspaces/{workspace_id}/link-type-definitions/{key}/` | `WorkspaceLinkTypeDetailView` |
| `/api/v1/workspaces/{workspace_id}/link-type-definitions/{key}/reset/` | `WorkspaceLinkTypeResetView` |
| `/api/v1/workspaces/{workspace_id}/members/` | `WorkspaceMembersView` |
| `/api/v1/workspaces/{workspace_id}/members/{user_id}/reactivate/` | `WorkspaceMemberRoleTransitionView` |
| `/api/v1/workspaces/{workspace_id}/members/{user_id}/suspend/` | `WorkspaceMemberRoleTransitionView` |
| `/api/v1/workspaces/{workspace_id}/memory-settings/` | `WorkspaceMemorySettingsView` |
| `/api/v1/workspaces/{workspace_id}/memory/ask/` | `WorkspaceMemoryAskView` |
| `/api/v1/workspaces/{workspace_id}/memory/digest/` | `WorkspaceMemoryDigestView` |
| `/api/v1/workspaces/{workspace_id}/memory/entries/` | `WorkspaceMemoryEntriesView` |
| `/api/v1/workspaces/{workspace_id}/memory/evidence-ask/` | `WorkspaceMemoryEvidenceAskView` |
| `/api/v1/workspaces/{workspace_id}/memory/search/` | `WorkspaceMemorySearchView` |
| `/api/v1/workspaces/{workspace_id}/memory/sessions/{session_id}/summaries/` | `WorkspaceMemorySessionSummariesView` |
| `/api/v1/workspaces/{workspace_id}/memory/workspace-summaries/` | `WorkspaceMemoryWorkspaceSummariesView` |
| `/api/v1/workspaces/{workspace_id}/observability/` | `WorkspaceObservabilitySummaryView` |
| `/api/v1/workspaces/{workspace_id}/permission-definition/` | `WorkspacePermissionDefinitionView` |
| `/api/v1/workspaces/{workspace_id}/permission-definition/reset/` | `WorkspacePermissionResetView` |
| `/api/v1/workspaces/{workspace_id}/permissions/` | `ItemPermissionViewSet` |
| `/api/v1/workspaces/{workspace_id}/preference-values/` | `WorkspacePreferenceLevelView` |
| `/api/v1/workspaces/{workspace_id}/preference-values/effective/` | `WorkspaceEffectivePreferenceView` |
| `/api/v1/workspaces/{workspace_id}/quality/{entity_type}/{entity_id}/` | `QualityHistoryView` |
| `/api/v1/workspaces/{workspace_id}/quality/assess/` | `QualityAssessView` |
| `/api/v1/workspaces/{workspace_id}/review-policy/` | `ReviewPolicyView` |
| `/api/v1/workspaces/{workspace_id}/reviews/pending/` | `WorkspaceReviewsPendingView` |
| `/api/v1/workspaces/{workspace_id}/summaries/` | `WorkspaceSummaryListView` |
| `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/` | `WorkspaceSummaryDetailView` |
| `/api/v1/workspaces/{workspace_id}/summaries/{artifact_type}/refresh/` | `WorkspaceSummaryRefreshView` |
| `/api/v1/workspaces/{workspace_id}/traceability/suggest-links/` | `WorkspaceTraceabilitySuggestLinksView` |
| `/api/v1/workspaces/{workspace_id}/tree-display-config/` | `TreeDisplayConfigWorkspaceView` |
| `/api/v1/workspaces/{workspace_pk}/baselines/` | `BaselineViewSet` |
| `/api/v1/workspaces/{workspace_pk}/needs/` | `StakeholderNeedViewSet` |

### 5.3 Eingebundene URLconfs

`include()` hängt eine zweite URLconf unter dasselbe Präfix; ihre Muster sind
eigene Routen und wären sonst unsichtbar. Der Router-Mount
`path("", include(router.urls))` steht nicht hier — dessen Routen sind §5.1.

- `/api/v1/baselines/` → `baseline.urls`:
  - `/api/v1/baselines/scope-preview/`

### 5.4 ViewSet-`@action`-Routen

Aus den Decorators abgeleitet: `detail=True` schiebt `{pk}/` ein, das
`url_path` wird zum letzten Segment, und ein ViewSet, das eine Action erbt,
bedient eine eigene Kopie. "Deklariert in" nennt die Klasse, die den
Decorator trägt — eine geerbte Route ist daran erkennbar. Eine mit *(Regex)*
markierte Route behält einen regulären Ausdruck im Pfad.

Fähigkeiten, die ein Agent hier nicht übersehen darf (mit ihrer Zeile in §4):
Requirement-Bundle-Export (`RQ-04`), Zerlegung und Ableitung (`RQ-02`,
`AI-01`), Change-Impact-Analyse (`CC-01`), Workflow-Übergänge (`WF-01`),
Testlauf-Ergebnisse (`TE-02`), Interview-Steuerung (`IV-01`),
ADR-Supersede (`RC-01`), Glossar-Referenz-Tokens (`GL-01`), Diff und
Versionen (`RQ-01`, `AR-01`, `TE-01`, `DC-01`) sowie PDF-Report und
Allocation-View (`OP-05`).

| Route | ViewSet | HTTP | Deklariert in |
|-------|---------|------|---------------|
| `/api/v1/adrs/derive-from-decision/` | `AdrViewSet` | `post` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/diff/` | `AdrViewSet` | `get` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/reactivate/` | `AdrViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/adrs/{pk}/supersede/` | `AdrViewSet` | `post` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/transitions/` | `AdrViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/adrs/{pk}/versions/` | `AdrViewSet` | `get` | `AdrViewSet` |
| `/api/v1/adrs/{pk}/workflow-history/` | `AdrViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/api-keys/purge-revoked/` | `ApiKeyViewSet` | `post` | `ApiKeyViewSet` |
| `/api/v1/architecture/{pk}/allocation-coverage/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/derive-risks/` | `ArchitectureElementViewSet` | `post` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/diff/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/reactivate/` | `ArchitectureElementViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/architecture/{pk}/requirement-bundle/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/transitions/` | `ArchitectureElementViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/architecture/{pk}/versions/` | `ArchitectureElementViewSet` | `get` | `ArchitectureElementViewSet` |
| `/api/v1/architecture/{pk}/workflow-history/` | `ArchitectureElementViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/artifacts/{pk}/baseline-membership/` | `ArtifactViewSet` | `get` | `ArtifactViewSet` |
| `/api/v1/artifacts/{pk}/move/` | `ArtifactViewSet` | `post` | `ArtifactViewSet` |
| `/api/v1/baselines/diff/` | `BaselineViewSet` | `get` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/purge/` | `BaselineViewSet` | `delete` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/rollback-preview/` | `BaselineViewSet` | `get` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/rollback-request/` | `BaselineViewSet` | `post` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/rollback/` | `BaselineViewSet` | `post` | `BaselineViewSet` |
| `/api/v1/baselines/{pk}/tags/` | `BaselineViewSet` | `put` | `BaselineViewSet` |
| `/api/v1/change-requests/{pk}/analyze-impact/` | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-chains/(?P<chain_id>[^/.]+)/` *(Regex)* | `ChangeRequestViewSet` | `patch` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-context/` | `ChangeRequestViewSet` | `get` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-findings/` | `ChangeRequestViewSet` | `get` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-findings/(?P<finding_id>[^/.]+)/` *(Regex)* | `ChangeRequestViewSet` | `patch` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-findings/(?P<finding_id>[^/.]+)/adopt/` *(Regex)* | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/impact-runs/(?P<run_id>[^/.]+)/` *(Regex)* | `ChangeRequestViewSet` | `get` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/reactivate/` | `ChangeRequestViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/change-requests/{pk}/transition/` | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/transitions/` | `ChangeRequestViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/change-requests/{pk}/waive-truncated-impact/` | `ChangeRequestViewSet` | `post` | `ChangeRequestViewSet` |
| `/api/v1/change-requests/{pk}/workflow-history/` | `ChangeRequestViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/comments/{pk}/resolve/` | `CommentViewSet` | `post` | `CommentViewSet` |
| `/api/v1/diagrams/{pk}/diff/` | `DiagramViewSet` | `get` | `DiagramViewSet` |
| `/api/v1/diagrams/{pk}/reactivate/` | `DiagramViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/diagrams/{pk}/transitions/` | `DiagramViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/diagrams/{pk}/versions/` | `DiagramViewSet` | `get` | `DiagramViewSet` |
| `/api/v1/diagrams/{pk}/workflow-history/` | `DiagramViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/documents/projection-status/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/adopt/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/confirm-projection/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/diff/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/projection/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/reactivate/` | `DocumentViewSet` | `post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/transitions/` | `DocumentViewSet` | `get,post` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/versions/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/view/` | `DocumentViewSet` | `get` | `DocumentViewSet` |
| `/api/v1/documents/{pk}/workflow-history/` | `DocumentViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/glossary/derive/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/references/insert/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/references/resolve/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/references/upgrade-to-head/` | `GlossaryTermViewSet` | `post` | `GlossaryTermViewSet` |
| `/api/v1/glossary/{pk}/diff/` | `GlossaryTermViewSet` | `get` | `GlossaryTermViewSet` |
| `/api/v1/glossary/{pk}/reactivate/` | `GlossaryTermViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/glossary/{pk}/transitions/` | `GlossaryTermViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/glossary/{pk}/versions/` | `GlossaryTermViewSet` | `get` | `GlossaryTermViewSet` |
| `/api/v1/glossary/{pk}/workflow-history/` | `GlossaryTermViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/goals/{pk}/diff/` | `GoalViewSet` | `get` | `GoalViewSet` |
| `/api/v1/goals/{pk}/outdate/` | `GoalViewSet` | `post` | `GoalViewSet` |
| `/api/v1/goals/{pk}/reactivate/` | `GoalViewSet` | `post` | `GoalViewSet` |
| `/api/v1/goals/{pk}/transitions/` | `GoalViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/goals/{pk}/versions/` | `GoalViewSet` | `get` | `GoalViewSet` |
| `/api/v1/goals/{pk}/workflow-history/` | `GoalViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/groups/{pk}/members/` | `GroupViewSet` | `get,post` | `GroupViewSet` |
| `/api/v1/groups/{pk}/members/move/` | `GroupViewSet` | `post` | `GroupViewSet` |
| `/api/v1/groups/{pk}/members/remove/` | `GroupViewSet` | `post` | `GroupViewSet` |
| `/api/v1/icds/{pk}/diff/` | `IcdViewSet` | `get` | `IcdViewSet` |
| `/api/v1/icds/{pk}/parameters/` | `IcdViewSet` | `get,post` | `IcdViewSet` |
| `/api/v1/icds/{pk}/parameters/(?P<parameter_id>[0-9a-fA-F-]{36})/` *(Regex)* | `IcdViewSet` | `patch,delete` | `IcdViewSet` |
| `/api/v1/icds/{pk}/reactivate/` | `IcdViewSet` | `post` | `IcdViewSet` |
| `/api/v1/icds/{pk}/similar/` | `IcdViewSet` | `get` | `IcdViewSet` |
| `/api/v1/icds/{pk}/transitions/` | `IcdViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/icds/{pk}/versions/` | `IcdViewSet` | `get` | `IcdViewSet` |
| `/api/v1/icds/{pk}/workflow-history/` | `IcdViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/interviews/by-artifact/(?P<artifact_id>[^/.]+)/` *(Regex)* | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/abandon/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/answer/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/chat/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/formalize/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/grounding/` | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/propose/` | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/reactivate/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/set_target/` | `InterviewViewSet` | `post` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/state/` | `InterviewViewSet` | `get` | `InterviewViewSet` |
| `/api/v1/interviews/{pk}/transitions/` | `InterviewViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/interviews/{pk}/workflow-history/` | `InterviewViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/issues/{pk}/diff/` | `IssueViewSet` | `get` | `IssueViewSet` |
| `/api/v1/issues/{pk}/reactivate/` | `IssueViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/issues/{pk}/transitions/` | `IssueViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/issues/{pk}/versions/` | `IssueViewSet` | `get` | `IssueViewSet` |
| `/api/v1/issues/{pk}/workflow-history/` | `IssueViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/main-goals/current/` | `MainGoalViewSet` | `get` | `MainGoalViewSet` |
| `/api/v1/main-goals/generate/` | `MainGoalViewSet` | `post` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/approve/` | `MainGoalViewSet` | `post` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/diff/` | `MainGoalViewSet` | `get` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/reactivate/` | `MainGoalViewSet` | `post` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/transitions/` | `MainGoalViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/main-goals/{pk}/versions/` | `MainGoalViewSet` | `get` | `MainGoalViewSet` |
| `/api/v1/main-goals/{pk}/workflow-history/` | `MainGoalViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/metrics/catalog/` | `MetricsViewSet` | `get` | `MetricsViewSet` |
| `/api/v1/milestones/{pk}/bind-baseline/` | `MilestoneViewSet` | `post` | `MilestoneViewSet` |
| `/api/v1/milestones/{pk}/record-audit/` | `MilestoneViewSet` | `post` | `MilestoneViewSet` |
| `/api/v1/needs/validation-coverage/` | `StakeholderNeedViewSet` | `get` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/derive-requirements/` | `StakeholderNeedViewSet` | `post` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/derive-requirements/accept/` | `StakeholderNeedViewSet` | `post` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/derive/` | `StakeholderNeedViewSet` | `post` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/diff/` | `StakeholderNeedViewSet` | `get` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/reactivate/` | `StakeholderNeedViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/needs/{pk}/transitions/` | `StakeholderNeedViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/needs/{pk}/versions/` | `StakeholderNeedViewSet` | `get` | `StakeholderNeedViewSet` |
| `/api/v1/needs/{pk}/workflow-history/` | `StakeholderNeedViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/notifications/mark-all-read/` | `NotificationViewSet` | `post` | `NotificationViewSet` |
| `/api/v1/notifications/{pk}/read/` | `NotificationViewSet` | `post` | `NotificationViewSet` |
| `/api/v1/requirements/coverage-report/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/similar/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/acceptance-criteria/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/acceptance-criteria/(?P<index>\d+)/` *(Regex)* | `RequirementViewSet` | `get,patch` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/allocation/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/decompose-next-level/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/decompose-next-level/accept/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/derive-testcase/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/derive/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/diff/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/reactivate/` | `RequirementViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/requirements/{pk}/suggest-architecture/` | `RequirementViewSet` | `post` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/transitions/` | `RequirementViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/requirements/{pk}/versions/` | `RequirementViewSet` | `get` | `RequirementViewSet` |
| `/api/v1/requirements/{pk}/workflow-history/` | `RequirementViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/risks/{pk}/diff/` | `RiskViewSet` | `get` | `RiskViewSet` |
| `/api/v1/risks/{pk}/reactivate/` | `RiskViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/risks/{pk}/reset-override/` | `RiskViewSet` | `post` | `RiskViewSet` |
| `/api/v1/risks/{pk}/transitions/` | `RiskViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/risks/{pk}/versions/` | `RiskViewSet` | `get` | `RiskViewSet` |
| `/api/v1/risks/{pk}/workflow-history/` | `RiskViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/search/saved/` | `SearchViewSet` | `get,post` | `SearchViewSet` |
| `/api/v1/search/saved/(?P<saved_id>[^/]+)/` *(Regex)* | `SearchViewSet` | `get,delete` | `SearchViewSet` |
| `/api/v1/search/similar/` | `SearchViewSet` | `post` | `SearchViewSet` |
| `/api/v1/test-cases/{pk}/diff/` | `TestCaseViewSet` | `get` | `TestCaseViewSet` |
| `/api/v1/test-cases/{pk}/reactivate/` | `TestCaseViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-cases/{pk}/review/` | `TestCaseViewSet` | `post` | `TestCaseViewSet` |
| `/api/v1/test-cases/{pk}/transitions/` | `TestCaseViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-cases/{pk}/versions/` | `TestCaseViewSet` | `get` | `TestCaseViewSet` |
| `/api/v1/test-cases/{pk}/workflow-history/` | `TestCaseViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/test-plans/{pk}/reactivate/` | `TestPlanViewSet` | `post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-plans/{pk}/transitions/` | `TestPlanViewSet` | `get,post` | `WorkflowTransitionsMixin` |
| `/api/v1/test-plans/{pk}/workflow-history/` | `TestPlanViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/test-runs/{pk}/close/` | `TestRunViewSet` | `post` | `TestRunViewSet` |
| `/api/v1/test-runs/{pk}/complete/` | `TestRunViewSet` | `post` | `TestRunViewSet` |
| `/api/v1/test-runs/{pk}/results/` | `TestRunViewSet` | `get,post` | `TestRunViewSet` |
| `/api/v1/test-runs/{pk}/results/bulk/` | `TestRunViewSet` | `post` | `TestRunViewSet` |
| `/api/v1/trace-links/bulk/` | `TraceLinkViewSet` | `post` | `TraceLinkViewSet` |
| `/api/v1/trace-links/cycles/` | `TraceLinkViewSet` | `get` | `_TraceGraphReadMixin` |
| `/api/v1/trace-links/impact/` | `TraceLinkViewSet` | `get` | `_TraceGraphReadMixin` |
| `/api/v1/trace-links/path/` | `TraceLinkViewSet` | `get` | `_TraceGraphReadMixin` |
| `/api/v1/trace-links/similar/` | `TraceLinkViewSet` | `get` | `TraceLinkViewSet` |
| `/api/v1/trace-links/{pk}/confirm/` | `TraceLinkViewSet` | `post` | `TraceLinkViewSet` |
| `/api/v1/trace-links/{pk}/discard/` | `TraceLinkViewSet` | `post` | `TraceLinkViewSet` |
| `/api/v1/traceability/cycles/` | `TraceabilityViewSet` | `get` | `_TraceGraphReadMixin` |
| `/api/v1/traceability/impact/` | `TraceabilityViewSet` | `get` | `_TraceGraphReadMixin` |
| `/api/v1/traceability/path/` | `TraceabilityViewSet` | `get` | `_TraceGraphReadMixin` |
| `/api/v1/traceability/resolve/` | `TraceabilityViewSet` | `get` | `TraceabilityViewSet` |
| `/api/v1/work-items/resume/` | `WorkItemViewSet` | `get` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/diff/` | `WorkItemViewSet` | `get` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/reactivate/` | `WorkItemViewSet` | `post` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/transition/` | `WorkItemViewSet` | `post` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/transitions/` | `WorkItemViewSet` | `get,post` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/versions/` | `WorkItemViewSet` | `get` | `WorkItemViewSet` |
| `/api/v1/work-items/{pk}/workflow-history/` | `WorkItemViewSet` | `get` | `WorkflowTransitionsMixin` |
| `/api/v1/workflows/definition/` | `WorkflowDefinitionViewSet` | `get` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/initialize/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/reset/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/states/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/states/(?P<state_id>[^/]+)/` *(Regex)* | `WorkflowDefinitionViewSet` | `patch,delete` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/transitions/` | `WorkflowDefinitionViewSet` | `post` | `WorkflowDefinitionViewSet` |
| `/api/v1/workflows/definition/transitions/(?P<transition_id>[^/]+)/` *(Regex)* | `WorkflowDefinitionViewSet` | `patch,delete` | `WorkflowDefinitionViewSet` |
| `/api/v1/workspaces/overview/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/allocation-view/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/clone/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/close/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/delete/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/locks/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/preset/` | `WorkspaceViewSet` | `patch` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/reactivate/` | `WorkspaceViewSet` | `post` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/reports/pdf/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/tiers/` | `WorkspaceViewSet` | `get,put` | `WorkspaceViewSet` |
| `/api/v1/workspaces/{pk}/tree/` | `WorkspaceViewSet` | `get` | `WorkspaceViewSet` |

## 6. Vollständiges MCP-Tool-Inventar

Jedes Tool aus `docs/agent-templates/tool-manifest.json`, gruppiert nach dem
Präfix vor dem ersten Punkt. Aufgerufen wird `<prefix>.<tool>`.

| Gruppe | Tools | Namen |
|--------|------:|-------|
| `admin` | 3 | `admin.backup_create`, `admin.backup_list`, `admin.restore` |
| `adr` | 7 | `adr.create`, `adr.outdate`, `adr.query`, `adr.reactivate`, `adr.read`, `adr.supersede`, `adr.update` |
| `ai_derivation` | 6 | `ai_derivation.decompose_requirement_next_level`, `ai_derivation.derive_adr_from_decision`, `ai_derivation.derive_glossary_from_workspace`, `ai_derivation.derive_requirements_from_need`, `ai_derivation.derive_risks_from_architecture`, `ai_derivation.suggest_architecture_for_requirement` |
| `allocation` | 1 | `allocation.query` |
| `architecture` | 11 | `architecture.create`, `architecture.decompose`, `architecture.decompose_commit`, `architecture.delete`, `architecture.get`, `architecture.link`, `architecture.outdate`, `architecture.query`, `architecture.reactivate`, `architecture.release`, `architecture.update` |
| `artifact` | 15 | `artifact.bulk_transition`, `artifact.bulk_update`, `artifact.create`, `artifact.delete`, `artifact.diff`, `artifact.find_similar`, `artifact.get_tree`, `artifact.history`, `artifact.move`, `artifact.search`, `artifact.summary`, `artifact.transition`, `artifact.transitions`, `artifact.update`, `artifact.versions` |
| `attribute_catalog` | 9 | `attribute_catalog.add_to_definition`, `attribute_catalog.create`, `attribute_catalog.deprecate`, `attribute_catalog.export`, `attribute_catalog.import`, `attribute_catalog.list`, `attribute_catalog.reorder`, `attribute_catalog.search`, `attribute_catalog.update` |
| `attribute_definition` | 13 | `attribute_definition.count_usages`, `attribute_definition.create`, `attribute_definition.create_workspace`, `attribute_definition.delete`, `attribute_definition.delete_workspace`, `attribute_definition.export`, `attribute_definition.export_workspace`, `attribute_definition.get`, `attribute_definition.import`, `attribute_definition.import_workspace`, `attribute_definition.list`, `attribute_definition.reset`, `attribute_definition.update` |
| `attribute_migration` | 6 | `attribute_migration.apply`, `attribute_migration.dry_run`, `attribute_migration.get_run`, `attribute_migration.list_runs`, `attribute_migration.plan`, `attribute_migration.rollback` |
| `audit` | 6 | `audit.ai_review`, `audit.query`, `audit.remediate`, `audit.se_audit`, `audit.waive_finding`, `audit.waivers` |
| `baseline` | 8 | `baseline.compare`, `baseline.create`, `baseline.get`, `baseline.list`, `baseline.rollback_apply`, `baseline.rollback_preview`, `baseline.rollback_request`, `baseline.set_tags` |
| `change_request` | 12 | `change_request.adopt_finding`, `change_request.analyze_impact`, `change_request.create`, `change_request.impact_context`, `change_request.impact_findings`, `change_request.impact_run`, `change_request.outdate`, `change_request.query`, `change_request.reactivate`, `change_request.read`, `change_request.submit_for_review`, `change_request.update` |
| `comment` | 4 | `comment.create`, `comment.delete`, `comment.list`, `comment.resolve` |
| `context` | 4 | `context.change_impact`, `context.query`, `context.related`, `context.test_coverage` |
| `create_form_definition` | 4 | `create_form_definition.export`, `create_form_definition.get`, `create_form_definition.import`, `create_form_definition.set` |
| `diagram` | 8 | `diagram.canvas_strokes`, `diagram.create`, `diagram.delete`, `diagram.get`, `diagram.outdate`, `diagram.query`, `diagram.reactivate`, `diagram.update` |
| `document` | 14 | `document.adopt`, `document.confirm_projection`, `document.create`, `document.delete`, `document.diff`, `document.outdate`, `document.project`, `document.projection_status`, `document.query`, `document.reactivate`, `document.read`, `document.transition`, `document.update`, `document.versions` |
| `events` | 2 | `events.dlq_list`, `events.dlq_replay` |
| `glossary` | 9 | `glossary.create`, `glossary.outdate`, `glossary.query`, `glossary.reactivate`, `glossary.read`, `glossary.reference_insert`, `glossary.reference_resolve`, `glossary.reference_upgrade_to_head`, `glossary.update` |
| `goal` | 9 | `goal.create`, `goal.create_version`, `goal.list_versions`, `goal.outdate`, `goal.query`, `goal.reactivate`, `goal.read`, `goal.transition`, `goal.update` |
| `group` | 6 | `group.add_member`, `group.create`, `group.list`, `group.members`, `group.move_member`, `group.remove_member` |
| `icd` | 10 | `icd.create`, `icd.delete`, `icd.outdate`, `icd.parameter_create`, `icd.parameter_delete`, `icd.parameter_update`, `icd.query`, `icd.reactivate`, `icd.read`, `icd.update` |
| `interview` | 13 | `interview.abandon`, `interview.answer`, `interview.chat`, `interview.formalize`, `interview.get`, `interview.get_state`, `interview.grounding_context`, `interview.list`, `interview.propose`, `interview.set_target`, `interview.start`, `interview.transition`, `interview.transitions` |
| `issue` | 6 | `issue.create`, `issue.outdate`, `issue.query`, `issue.reactivate`, `issue.read`, `issue.update` |
| `link_type` | 6 | `link_type.create`, `link_type.delete`, `link_type.get`, `link_type.list`, `link_type.reset`, `link_type.update` |
| `main_goal` | 6 | `main_goal.approve`, `main_goal.create_manual`, `main_goal.generate`, `main_goal.list_versions`, `main_goal.query`, `main_goal.read` |
| `memory` | 20 | `memory.ask`, `memory.delete_workspace`, `memory.derivation_health`, `memory.digest`, `memory.entry_update`, `memory.evidence_ask`, `memory.export`, `memory.forget`, `memory.get`, `memory.list`, `memory.overview`, `memory.projection`, `memory.promote`, `memory.query`, `memory.reconcile_artifact_index`, `memory.remember_interaction`, `memory.retry_derivation`, `memory.session_summaries`, `memory.settings`, `memory.write` |
| `metrics` | 2 | `metrics.catalog`, `metrics.get` |
| `milestone` | 7 | `milestone.bind_baseline`, `milestone.create`, `milestone.delete`, `milestone.get`, `milestone.list`, `milestone.record_audit`, `milestone.update` |
| `needs` | 10 | `needs.accept_derived_requirements`, `needs.create`, `needs.delete`, `needs.derive_requirements`, `needs.get_traces`, `needs.outdate`, `needs.query`, `needs.reactivate`, `needs.read`, `needs.update` |
| `permissions` | 4 | `permissions.check`, `permissions.list`, `permissions.revoke`, `permissions.set_rule` |
| `preference` | 4 | `preference.get`, `preference.registry`, `preference.set`, `preference.set_default` |
| `prompt_template` | 10 | `prompt_template.create`, `prompt_template.delete`, `prompt_template.get`, `prompt_template.list`, `prompt_template.render_preview`, `prompt_template.reset`, `prompt_template.review`, `prompt_template.slot_delete`, `prompt_template.update`, `prompt_template.validate` |
| `prompt_variable` | 4 | `prompt_variable.clear`, `prompt_variable.get`, `prompt_variable.list`, `prompt_variable.set` |
| `quality` | 2 | `quality.assess`, `quality.query` |
| `reaction_rule` | 2 | `reaction_rule.get`, `reaction_rule.list` |
| `requirement` | 18 | `requirement.accept_decomposition`, `requirement.acceptance_criteria.check`, `requirement.acceptance_criteria.get`, `requirement.acceptance_criteria.set`, `requirement.check_consistency`, `requirement.check_consistency_status`, `requirement.create`, `requirement.decompose`, `requirement.delete`, `requirement.derive`, `requirement.get`, `requirement.outdate`, `requirement.query`, `requirement.reactivate`, `requirement.release`, `requirement.suggest_level`, `requirement.update`, `requirement.validate` |
| `requirement_bundle` | 3 | `requirement_bundle.attribute_schema`, `requirement_bundle.compression_status`, `requirement_bundle.export` |
| `review` | 4 | `review.approve`, `review.list_pending`, `review.reject`, `review.request_changes` |
| `risk` | 7 | `risk.create`, `risk.outdate`, `risk.query`, `risk.reactivate`, `risk.read`, `risk.reset_override`, `risk.update` |
| `saved_view` | 5 | `saved_view.apply`, `saved_view.create`, `saved_view.delete`, `saved_view.list`, `saved_view.update` |
| `suggestion` | 4 | `suggestion.accept`, `suggestion.capture`, `suggestion.list`, `suggestion.reject` |
| `summary` | 2 | `summary.get`, `summary.refresh` |
| `test` | 16 | `test.create`, `test.delete`, `test.derive_from_requirement`, `test.get`, `test.link`, `test.mark_reviewed`, `test.outdate`, `test.query`, `test.reactivate`, `test.run_complete`, `test.run_create`, `test.run_get`, `test.run_list`, `test.run_report_results`, `test.run_update`, `test.update` |
| `test_plan` | 6 | `test_plan.create`, `test_plan.outdate`, `test_plan.query`, `test_plan.reactivate`, `test_plan.read`, `test_plan.update` |
| `tool` | 1 | `tool.list_groups` |
| `traceability` | 9 | `traceability.bulk_create_link`, `traceability.coverage`, `traceability.create_link`, `traceability.delete_link`, `traceability.query`, `traceability.query_links`, `traceability.suggest_links`, `traceability.suggest_links_status`, `traceability.vcrm` |
| `tree_display_config` | 2 | `tree_display_config.get`, `tree_display_config.set` |
| `user` | 9 | `user.activate`, `user.assign_role`, `user.assign_tenant_admin`, `user.create`, `user.deactivate`, `user.list`, `user.reactivate_role`, `user.revoke_tenant_admin`, `user.suspend_role` |
| `work_item` | 11 | `work_item.checkpoint`, `work_item.create`, `work_item.delete`, `work_item.outdate`, `work_item.query`, `work_item.reactivate`, `work_item.read`, `work_item.resume`, `work_item.set_progress`, `work_item.transition`, `work_item.update` |
| `workflow_default` | 9 | `workflow_default.add_state`, `workflow_default.add_transition`, `workflow_default.delete_state`, `workflow_default.delete_transition`, `workflow_default.get`, `workflow_default.initialize`, `workflow_default.list`, `workflow_default.update_state`, `workflow_default.update_transition` |
| `workspace` | 16 | `workspace.clone`, `workspace.close`, `workspace.context_graph_settings`, `workspace.create`, `workspace.delete`, `workspace.get_context`, `workspace.get_preferences`, `workspace.list`, `workspace.llm_system_prompt`, `workspace.reactivate`, `workspace.rebuild_context_graph`, `workspace.resolve_references`, `workspace.set_preset`, `workspace.set_review_policy`, `workspace.set_tiers`, `workspace.update` |

## 7. Service- und Transport-Endpunkte

Oberste URLconf (`backend/reqogniloom/urls.py`) — alles, was nicht zur
`/api/v1/`-REST-Oberfläche gehört. Eine `re_path`-Zeile ist eine
Regex-Route: `re_path ^api/v1/` ist der JSON-404 für nicht belegte API-Pfade,
weshalb er in der URLconf zuletzt stehen muss.

| Endpunkt | Handler |
|----------|---------|
| `/admin/` | `admin.site.urls` |
| `/api/openapi.json` | `CachedOpenApiJsonView` |
| `/api/schema` | `SpectacularAPIView` |
| `/api/schema/` | `SpectacularAPIView` |
| `/api/schema/redoc/` | `SpectacularRedocView` |
| `/api/schema/swagger-ui/` | `SpectacularSwaggerView` |
| `/api/v1/` | `include(rest_api.urls)` |
| `/api/v1/mcp/` | `include(mcp_server.urls)` |
| `/api/v1/version/` | `VersionView` |
| `/health` | `HealthAliasView` |
| `/health/` | `HealthAliasView` |
| `/health/live` | `HealthLivenessView` |
| `/health/live/` | `HealthLivenessView` |
| `/health/ready` | `HealthReadinessView` |
| `/health/ready/` | `HealthReadinessView` |
| `/mcp/` | `include(mcp_server.urls)` |
| `/openapi.json` | `CachedOpenApiJsonView` |
| `re_path ^api/v1/` | `api_not_found` |

## 8. Bekannte Lücken

Festgehalten, damit eine fehlende Zeile nie für eine fehlende Funktion
gehalten wird.

1. **`@action`-Routen werden statisch aufgezählt, mit Grenzen.** §5.4
   materialisiert 190 Routen aus 147 Decorator-Stellen, davon 49 in einer Basisklasse
   deklariert. Die Vererbung wird nur über die Klassen von
   `backend/rest_api` aufgelöst; eine aus einem anderen Paket geerbte Action
   fehlte. Ein `url_path`, der selbst einen regulären Ausdruck enthält, behält
   sein rohes Muster. Laufzeit-Autorität bleibt das generierte OpenAPI-
   Dokument: `GET /api/v1/schema/` (oder `/openapi.json`), offline auch über
   `manage.py spectacular`.
2. **Die Gruppe `test` deckt zwei Entities ab.** `TestCase`-Tools heißen
   `test.*`; `TestRun`-Tools nutzen ein `run_`-Infix (`test.run_create`,
   `test.run_report_results`, ...). Beide Zeilen verweisen auf dasselbe Präfix.
3. **Suche liegt in der Gruppe `artifact`.** Es gibt kein Präfix `search.*`;
   das Tool heißt `artifact.search`.
4. **REST-only-Oberflächen.** Import/Export, Authentifizierung, Notifications
   und die meisten Admin-Operationen haben bewusst kein MCP-Gegenstück; ihre
   Zeilen zeigen `—` in der MCP-Spalte statt einer Vermutung.
5. **`/api/v1/mcp/` ist ein veralteter Alias.** Der kanonische MCP-Pfad ist
   `/mcp/`; der Alias antwortet mit `Deprecation`-/`Sunset`-Headern.
6. **Die Routen-Körbe sind nicht die ganze UI.** `/login` ist eine öffentliche
   Route derselben Shell-Datei (aus der Seitenzählung ausgeschlossen), `/*` ist
   der authentifizierte Rahmen um die Routentabelle, und eine Komponente, die
   die Shell ohne eigene URL rendert (das globale Such-Overlay), steht in §4
   als `Symbol` (`Datei`) statt als Route.
7. **Ein Test-Pointer ist kein Testergebnis.** §4 nennt die Datei, die eine
   Zeile abdeckt; sie behauptet nicht, dass die Suite gerade grün ist. Ein
   Pointer, der nicht `*.py` ist, kann gar nicht laufen und trägt
   "(kein Test)".
