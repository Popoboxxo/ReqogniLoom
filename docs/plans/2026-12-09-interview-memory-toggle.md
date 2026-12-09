---
type: PLAN
title: "Interview-Memory-Toggle — Umsetzungsplan"
status: proposed
date: 2026-12-09
author_agent: planner
language: de
spec: "docs/specs/2026-12-08-interview-memory-toggle-design.md"
spec_id: SPEC-interview-memory-toggle
review: "docs/reviews/2026-12-09-interview-memory-toggle-spec-review.md"
branch_basis: "main-Arbeitsbaum, Spec-Stand 2026-12-08 (Rev. 3), APPROVED 2026-12-09"
pipeline_stages:
  implement: 2
---

# Interview-Memory-Toggle Implementation Plan

> Status: geplant

**Goal:** Ein sitzungsbezogener Memory-Schalter für Interviews: `InterviewSession.memory_enabled`
(nullable Boolean, `NULL` = Q1-Präferenz `interview.memory_enabled` folgen), durchgesetzt als reine
Verengung der bestehenden Injection-Policy über alle drei Scopes (`artifact`, `workspace`, `user`),
änderbar beim Start und mitten in der Session (REST + MCP), sichtbar im Ledger (`session_disabled`)
und respektiert von der Memory-Konsolidierung. Die bestehenden Opt-outs bleiben wirksam; nichts wird
erweitert.

**Architecture:** Kein neues Subsystem und keine neue MCP-Domäne. Die Durchsetzung liegt zentral in
`memory.injection_policy.resolve_injection` (ein neuer optionaler Parameter, letzter Check vor `ok`),
durchgereicht über `memory.context_builder` → `application.prompt_resolver` →
`application.ai_derivation_service`. Der Interview-Code berechnet genau einen Tri-State
(`effective_memory_enabled` → `bool | None`): `None` wird für die Injektion fail-closed zu `False`,
bleibt aber im `INTERVIEW_CHAT_TURN`-Payload `null`, damit der Projektor nicht dauerhaft die
Konsolidierung verliert. Persistenz: eine additive nullable Spalte + Migration. Präferenz: ein Q1-Key,
registriert in `ApplicationConfig.ready()`.

**Tech Stack:** Django 6.1 + DRF, PostgreSQL 16 (RLS unverändert), pytest 9; React 19 + TypeScript 5.5
(strict), Vite 8, Vitest 5; bestehende Q1-Präferenzflächen (REST/MCP), bestehender MCP-Server
(JSON-RPC 2.0). Keine neuen Abhängigkeiten.

**Spec:** `docs/specs/2026-12-08-interview-memory-toggle-design.md` (APPROVED 2026-12-09, Rev. 3;
`spec-id: SPEC-interview-memory-toggle`). Jede Task referenziert die Spec-Abschnitte (§4.1–§4.12),
Entscheidungen (D1–D10) und AC-Nummern (AC-1…AC-19). Review-Historie:
`docs/reviews/2026-12-09-interview-memory-toggle-spec-review.md` (Iteration 1 CHANGES_REQUESTED,
Iteration 2 APPROVED; die zwei Minor-Findings der Iteration 2 sind in Rev. 3 eingearbeitet und
werden in T7/T6 mitgeführt).

**Estimated effort:** Größenordnung **M–L** (Spec-Klassifikation: Kerncode M, inkl. Tests und Doku L).
Verbindliche Schätzung über `effort-estimator` — Text-Referenz, in dieser Planung nicht aufgerufen.

**Assumptions:**
- Die Migration `0162` ist bei Umsetzung noch frei (letzte bestehende Migration: `0161`). Falls ein
  anderer Branch zuerst merged, wird die nächste freie Nummer verwendet (nicht raten).
- Die `Datei:Zeile`-Belege der Spec gelten für den `main`-Stand 2026-12-08. Zeilennummern dürfen
  driften; maßgeblich sind die genannten Symbole.
- `feature-lifecycle` ist die Ziel-Pipeline; `implement` ist ihre einzige plan-driven Stage.
  `pipeline_stages: implement: 2` zeigt auf Task T2 (erster Implementierungs-Task); T1 ist der
  optionale `requirements`-Schritt und läuft vorher.
- Kein E2E-Lauf ohne explizite User-Freigabe; AC-18 bleibt bis dahin offen (T15).
- Falsch, wenn: die Interview-Slots sich vor Umsetzung ändern, die Q1-Registrierung nicht mehr in
  `AppConfig.ready()` stattfindet oder die Pipeline-Stage-IDs umbenannt werden → dann
  `pipeline_stages` und betroffene Tasks neu schneiden.

**Re-planning:** Nach jeder Phase (P0–P6) prüfen: Annahmen noch gültig? Zähler-Pins noch aktuell?
Reihenfolge noch korrekt? Der Plan wird aktualisiert, nicht eingefroren. Besonders nach T11
(Manifest/Katalogzahl) und vor T16/T17, weil dort alle Restzähler abhängen.

## Global Constraints

1. **Nur verengen, nie erweitern** (D4/§4.3): `session_memory_enabled=True` darf eine blockierende
   Policy nie überstimmen; ein bereits blockierender spezifischerer Ledger-Grund (z. B.
   `workspace_disabled`) bleibt erhalten.
2. **Fail-open für den Memory-Pfad, fail-closed nur für die Injektion** (D5): Ein Q1-Fehler kostet
   höchstens einen Turn ohne Memory (WARNING-Log), aber nie dauerhaft die Konsolidierung. `None`
   → Injektion `False`, Payload `memory_enabled: null`.
3. Bestehende Opt-outs bleiben wirksam (`memory.enabled`, `WorkspaceMemorySettings.enabled`,
   Slot-Disables). `interview.transcript_summary` bleibt HARD_OFF und bekommt kein Memory.
4. **Keine neuen MCP-Domänen und keine neuen Präferenz-Tools**; genau ein neues MCP-Tool
   `interview.set_memory`. Keine Änderung an Retrieval, Ranking, Embeddings oder Backends.
5. **Migration additiv**: nullable, ohne Default, ohne Backfill. Keine Datenmigration; Alt-Events
   ohne `memory_enabled` werden weiter konsolidiert.
6. **Zähler-Pins**: Katalog 366 → 367, Gruppe `interview` 11 → 12, `_WRITE_TOOL_PREFIXES` 198 → 199,
   MAPPED 342 → 343. Jede Fundstelle von `\b366\b` im Code-/Doku-Bestand wird bewertet, nicht blind
   ersetzt.
7. **Kein E2E-Lauf ohne explizite User-Freigabe.** Der visuelle Regressions-Impact (AC-18) bleibt
   bis zur Freigabe dokumentiert offen.
8. Branch-Policy `feat/`, Conventional Commits (Englisch, ≤ 72 Zeichen erste Zeile), Secret-Scan
   vor jedem Commit durch den Aufrufer.
9. **Offene Fragen O1–O6 werden referenziert, nicht entschieden** (siehe eigener Abschnitt).

## File Structure

**Create (Backend):**
- `backend/application/interview_memory.py` — Präferenz-Key, Registrierung, `effective_memory_enabled`.
- `backend/application/tests/test_interview_memory_toggle.py` — zentrale Feature-Tests (Abschnitte A–D, fortlaufend erweitert).
- `backend/persistence/migrations/0162_interview_session_memory_enabled.py` — `AddField`, nullable, kein Backfill.
- `backend/persistence/tests/test_interview_session_memory_enabled.py` — Spalten-Default/Nullable.

**Create (Doku):**
- `docs/plans/evidence/2026-12-09-interview-memory-toggle-verification.md` — AC-Matrix und Testnachweise (T18).

**Modify (Backend):**
- `backend/application/apps.py` — Registrierung in `ApplicationConfig.ready()`.
- `backend/persistence/models.py` — `InterviewSession.memory_enabled`.
- `backend/memory/injection_policy.py` — `session_memory_enabled` + Ledger-Grund `session_disabled`.
- `backend/memory/context_builder.py` — Parameter durchreichen.
- `backend/application/prompt_resolver.py` — `_auto_memory_context`/`resolve_and_render`.
- `backend/application/ai_derivation_service.py` — `_resolve_and_render`-Fassade.
- `backend/application/interview_session_service.py` — `start`, `set_memory_enabled`, `get_state`, `_memory_state_fields`.
- `backend/application/interview_service.py` — Chat-Turn single/multi, Payload.
- `backend/application/interview_multi_protocol.py` — `get_multi_protocol_prompt`.
- `backend/application/interview_grounding_service.py` — `_rank_candidates_with_ai`.
- `backend/memory/projector.py` — Konsolidierung nur bei explizitem `False` unterdrücken.
- `backend/rest_api/interview_views.py` — Serializer, `create()`, Action `memory`, `_session_to_dict`.
- `backend/mcp_server/tools/interview.py` — Start-Schema, `interview.set_memory`, `_session_to_dict`.
- `backend/mcp_server/tool_registry.py` — `GROUP_SPECS` (`write_tools`).

**Modify (Backend-Tests):**
- `backend/application/tests/test_interview_service_split_contracts.py`
- `backend/application/tests/test_prompt_resolver.py`
- `backend/memory/tests/test_injection_policy.py`
- `backend/memory/tests/test_injection_ledger.py`
- `backend/memory/tests/test_context_builder.py`
- `backend/memory/tests/test_projector.py`
- `backend/memory/tests/test_build_memory_context_callers.py` (AST-Gate)
- `backend/rest_api/tests/test_interview_views.py`
- `backend/rest_api/tests/test_preference_value_views.py`
- `backend/rest_api/tests/test_openapi_contract_snapshot.py` (+ regenerierte Fixture)
- `backend/mcp_server/tests/test_interview_tool_group.py`
- `backend/mcp_server/tests/test_tool_registry_policy_consolidation.py`
- `backend/mcp_server/tests/entity_surface_matrix.py`
- `backend/mcp_server/tests/test_summary_tools.py`
- `backend/mcp_server/tests/test_artifact_lifecycle_tools.py`
- `backend/mcp_server/tests/test_artifact_summary_tool.py`
- `backend/mcp_server/tests/test_tool_naming_and_descriptions.py`
- `backend/mcp_server/tests/test_tool_manifest_drift.py`
- `backend/mcp_server/tests/test_bulk_transition_tool.py`
- `backend/mcp_server/tests/test_saved_view_tools.py`
- `backend/mcp_server/tests/test_tool_schemas_explicit_production.py`
- `backend/mcp_server/tests/test_artifact_bulk_update_tool.py`

**Modify (Frontend):**
- `frontend/src/api/interviews.ts`, `frontend/src/api/interviews.test.ts`
- `frontend/src/components/InterviewEditors/InterviewEditors.tsx`, `.../InterviewEditors.test.tsx`
- `frontend/src/components/InterviewWidget/InterviewChatPane.tsx`, `.../InterviewChatPane.test.tsx`
- `frontend/src/components/shared/PreferenceLevelSection/PreferenceLevelSection.test.tsx`
- `frontend/src/i18n/locales/de.json`, `frontend/src/i18n/locales/en.json`

**Modify (Doku/Config, generiert bzw. Zähler):**
- `docs/agent-templates/tool-manifest.json` (generiert via `export_tool_manifest`)
- `docs/api/MCP-SURFACE.md`, `docs/CODEBASE_OVERVIEW.md`, `README.md`
- `clients/registry.yaml` → generierte `docs/clients/antigravity.md`, `antigravity.de.md`, `hermes.md`, `hermes.de.md`
- `AGENTS.md`, `CLAUDE.md`, `.meta-config/project.yaml`
- `docs/plans/index.md` (Index-Eintrag dieses Plans)
- `e2e/tests/visual-regression.spec.ts` + Snapshot (nur T15, nach Freigabe)

## Task-Übersicht

| # | Task | Agent | Depends on | Akzeptanzkriterium (messbar) |
|---|---|---|---|---|
| T1 | REQ-ID-Vergabe (optional, O4) | `requirements` | — | REQ-IDs vergeben und in `docs/REQUIREMENTS.md` eingetragen, oder O4 begründet offen dokumentiert |
| T2 | Präferenz-Key + `effective_memory_enabled` | `developer` | — | Q1-Key registriert (AC-1), `effective_memory_enabled` liefert `bool \| None` inkl. Exception→`None` |
| T3 | Modellfeld + Migration | `developer` | — | `InterviewSession.memory_enabled` nullable, Default `None`, keine Backfill-Änderung (AC-4, AC-12) |
| T4 | Policy + Context-Builder + Ledger | `developer` | — | `session_disabled` trotz sonst erlaubender Policy; spezifischere Gründe gewinnen; `True`/`None` unverändert (AC-6…AC-8) |
| T5 | Resolver + AiDerivationService-Fassade | `developer` | T4 | `session_memory_enabled` ist explizites Keyword (nicht in `data_kwargs`) und erreicht den Context-Builder |
| T6 | Session-Service (start/set/get_state) | `developer` | T2, T3 | Start persistiert `None/true/false`; `set_memory_enabled` validiert Status/Typ; State zeigt beide Felder in beiden Zweigen (AC-4, AC-5, AC-9…AC-11, AC-19) |
| T7 | Chat/Multi/Grounding + Payload + AST-Gate | `developer` | T5, T6 | Alle drei Consumer reichen `narrowing` durch; Payload `false`/`null` korrekt; AST-Gate grün (AC-5, AC-7, AC-8, AC-13, AC-19) |
| T8 | Memory-Projektor | `developer` | T7 (Payload-Vertrag) | Nur explizites `False` unterdrückt; `null`/fehlend/`true` konsolidieren (AC-13, AC-19) |
| T9 | REST-Fassade + OpenAPI | `developer` | T6 | Start mit/ohne Feld, State-Keys, `POST …/memory/` mit Erfolg/400/404/`null`, Summary-Feld (AC-2, AC-9, AC-11) |
| T10 | MCP-Toolgruppe | `developer` | T6, T9 | `interview.set_memory` (11→12), Start-Schema, Audit, Parity-Zeile, Write-Prefix-Pin 198→199 (AC-3, AC-9, AC-11, AC-14) |
| T11 | Manifest + Tool-Zähler-Pins | `developer` | T10 | Manifest 367 Tools / interview 12; Drift-Gate und alle 366er-Pins grün (AC-14, R4) |
| T12 | Frontend API + i18n | `frontend-component-engineer` | T9 | `start` sendet nur bei `!== undefined`; `setMemory` POST; alle neuen Keys in DE/EN |
| T13 | Start-Dialog + PreferenceLevelSection | `frontend-component-engineer` | T12 | Unberührt → kein Body-Feld; Klick → explizit; generischer Checkbox-Eintrag sichtbar (AC-15, AC-17) |
| T14 | Chat-Pane-Toggle | `frontend-component-engineer` | T12 | Toggle/Reset nur `in_progress`, `policyHint` per `aria-describedby`, Fehlerzeile, Write-Disable (AC-16, AC-17) |
| T15 | E2E-Impact / visuelle Regression | `e2e-tester` | T13, T14 · **User-Freigabe** | `route-interviews-*` bewusst aktualisiert oder begründet unverändert; betroffene Specs grün (AC-18) |
| T16 | Doku-Zähler + Client-Docs | `documenter` | T11 | `MCP-SURFACE`, `CODEBASE_OVERVIEW`, Client-Docs und `README` nennen 367; Client-Docs aus der Registry gerendert |
| T17 | AGENTS/CLAUDE/`.meta-config`-Zähler | `agent-meta-manager` | T11 | 367 Tools / 50 Gruppen / interview 12 in den agent-meta-verwalteten Stellen, keine Block-Drift |
| T18 | Abschluss-Gate (DoD + AC-Matrix) | `validator` | T1–T17 (T15 bedingt) | `make test-backend`, `make test-frontend`, ESLint, `manage.py check`, `makemigrations --check` grün; AC-1…AC-19 belegt oder begründet offen |

**Parallel-Gruppen (keine Dateiüberlappung):**
- **P1:** T2 ∥ T3 ∥ T4 (verschiedene Module/Testdateien).
- **P2:** T5 ∥ T6 (T5: Resolver-Dateien; T6: Session-Service + zentrale Feature-Testdatei).
- **P3:** T7 ∥ T8 (T7: Interview-Services + AST-Gate; T8: Projektor).
- **P4:** T9 (REST) → T10 (MCP) → T11 (Manifest/Pins): strikt sequenziell, weil Zähler und Manifest voneinander abhängen.
- **P5:** T12 → (T13 ∥ T14).
- **P6:** T16 ∥ T17 nach T11.

---

### Task T1: REQ-ID-Vergabe (optional, O4)

**Files:**
- Modify: `docs/REQUIREMENTS.md` (neue REQ-IDs, falls vergeben)
- Modify: ggf. SE-Zelle unter `docs/se/...` (nur wenn der User eine SE-Ablage verlangt)

**Interfaces:**
- Consumes: `spec-id: SPEC-interview-memory-toggle`, Spec §„Nicht-Ziele“ (keine REQ-ID-Vergabe durch Planner).
- Produces: REQ-IDs, die T18 und spätere Commits referenzieren können — **nicht geraten**.

- [ ] Step 1: O4 mit dem User/Orchestrator klären: IDs jetzt vergeben oder bewusst offen lassen?
- [ ] Step 2: Bei Vergabe die IDs nach Projektkonvention (`REQ-L0-*`…`REQ-L3-*`, siehe `docs/se/traceability-matrix.md`) anlegen und in `docs/REQUIREMENTS.md` eintragen.
- [ ] Step 3: Verifikation: `grep` der neuen IDs in `docs/REQUIREMENTS.md`; keine Dopplung.
- [ ] Step 4: Commit `docs(requirements): assign REQ ids for interview memory toggle` (nur bei Vergabe).

> Ohne User-Entscheidung bleibt T1 offen; alle übrigen Tasks sind davon unabhängig. T18 dokumentiert
> dann „O4 offen“.

---

### Task T2: Präferenz-Key + `effective_memory_enabled` (§4.1, AC-1…AC-3, AC-19-Helfer)

**Files:**
- Create: `backend/application/interview_memory.py` (Implementierung)
- Modify: `backend/application/apps.py` (`ApplicationConfig.ready()` → Registrierung)
- Create: `backend/application/tests/test_interview_memory_toggle.py` (Abschnitt A „Präferenz“; wird von T6/T7 weiter genutzt)
- Modify: `backend/rest_api/tests/test_preference_value_views.py` (AC-1 Registry-Read, AC-2 REST-Lese-/Schreibpfad)

**Interfaces:**
- Consumes: `PreferenceKey`, `register_preference_key`, `get_preference_key` (`application.preference_registry`); `resolve_for` (`application.preference_service`); `PREFERENCE_SCOPE_GLOBAL/WORKSPACE/USER` (`auth_tenancy.models`); `InterviewSession` (`persistence.models`); `persistence.errors.ValidationError`.
- Produces: `INTERVIEW_MEMORY_ENABLED_KEY: Final[str] = "interview.memory_enabled"`; `register_interview_memory_preference_keys() -> None` (idempotent, Muster `memory/apps.py:258-262`); `effective_memory_enabled(ctx: AuthContext, session: InterviewSession) -> bool | None`.

- [ ] Step 1 (Test, fail): In `test_interview_memory_toggle.py` prüfen, dass `preference.registry` (REST `GET /api/v1/preference-values/registry/` bzw. direkt `get_preference_key`) den Key mit `value_type="bool"`, `default=True`, `levels == {global, workspace, user}`, `mode="override"`, `ui_editor="checkbox"` enthält; ein zweiter Aufruf von `register_interview_memory_preference_keys()` löst **kein** `ImproperlyConfigured` aus (AC-1). In `test_preference_value_views.py` den Registry-Read ergänzen: `levels` wird als `["global","user","workspace"]` serialisiert; `PATCH /api/v1/users/me/preference-values/` mit `false` ist 200, `GET …/effective/` meldet `{"value": false, "source": "user"}`, `"no"` ist 400 (AC-2). AC-3 wird über die bestehenden `preference.*`-MCP-Tests belegt (kein neues Tool, D10).
- [ ] Step 2 (Test, fail): `effective_memory_enabled`:
  - `session.memory_enabled is True/False` → exakt dieser Wert (Session gewinnt gegen jede Präferenz; D1 „Default, keine Obergrenze“);
  - sonst `resolve_for(...)` → `bool(value)` mit Präzedenz `user > workspace > global > Default(true)`;
  - `resolve_for` wirft (monkeypatch) → Rückgabe `None` **und** WARNING im Log (`caplog`), niemals `False` als gespeicherten Wert (D5, AC-19).
- [ ] Step 3: `make test-backend` gezielt auf `backend/application/tests/test_interview_memory_toggle.py --reuse-db` → rot.
- [ ] Step 4: `interview_memory.py` implementieren; in `apps.py:ready()` `register_interview_memory_preference_keys()` neben den bestehenden Registrierungen aufrufen.
- [ ] Step 5: Derselbe Test → grün. Zusätzlich `backend/application/tests/test_prompt_variables_registry.py` bzw. Registry-Tests grün (keine Doppelregistrierung).
- [ ] Step 6: Commit `feat(interview): register interview.memory_enabled preference and effective resolver`.

---

### Task T3: Modellfeld + Migration (§4.2, AC-4, AC-12)

**Files:**
- Modify: `backend/persistence/models.py` (`InterviewSession`, nach `transcript_summary`)
- Create: `backend/persistence/migrations/0162_interview_session_memory_enabled.py`
- Create: `backend/persistence/tests/test_interview_session_memory_enabled.py`

**Interfaces:**
- Produces: `InterviewSession.memory_enabled: bool | None` (nullable, `blank=True`, `default=None`).
- Consumes: nichts (additive Spalte).

- [ ] Step 1 (Test, fail): In `test_interview_session_memory_enabled.py` prüfen: Feld ist nullable, `default is None`, eine neu erzeugte Session hat `None` (kein impliziter `True`-Default), und die Migration enthält keine `RunPython`-/Backfill-Operation.
- [ ] Step 2: `python backend/manage.py makemigrations persistence` im Dev-Stack; erzeugte Datei auf `0162_interview_session_memory_enabled.py` prüfen (Nummer gegen `main` verifizieren, nicht raten).
- [ ] Step 3: `python backend/manage.py migrate` (Test-/Dev-DB) und `migrate --check`/`makemigrations --check` → keine offenen Änderungen.
- [ ] Step 4: Test → grün; bestehende Persistence-Tests grün.
- [ ] Step 5: Commit `feat(interview): add nullable memory_enabled field to InterviewSession`.

---

### Task T4: Injection-Policy + Context-Builder + Ledger (§4.3, §4.4, AC-6…AC-8)

**Files:**
- Modify: `backend/memory/injection_policy.py` (`InjectionReason`, `resolve_injection`)
- Modify: `backend/memory/context_builder.py` (`build_memory_context_result`, `build_memory_context`)
- Modify: `backend/memory/tests/test_injection_policy.py`
- Modify: `backend/memory/tests/test_injection_ledger.py`
- Modify: `backend/memory/tests/test_context_builder.py`

**Interfaces:**
- Consumes: bestehende `InjectionDecision`, `RENDER_SCOPES`, `_workspace_enabled`, `levels_for`/`resolve_for`.
- Produces: `resolve_injection(..., session_memory_enabled: bool | None = None) -> InjectionDecision` mit `InjectionReason` inkl. `"session_disabled"`; `build_memory_context_result(..., session_memory_enabled=...)`; `build_memory_context(..., session_memory_enabled=...)`.

- [ ] Step 1 (Test, fail): `session_memory_enabled=False` → `InjectionDecision(inject=False, scopes=(), reason="session_disabled")` trotz sonst erlaubender Policy (Workspace enabled, kein User-Opt-out, Slot nicht disabled) (AC-8, D4).
- [ ] Step 2 (Test, fail): Invariante „nur verengen“: `session_memory_enabled=True` ändert nichts; bei bereits blockierender Policy bleibt der spezifische Grund (`workspace_disabled`, `user_opted_out`, …); `session_memory_enabled=False` greift auch bei `memory.allow_user_opt_out=false`; `True` + User-Opt-out erweitert keinen Scope (kein `user`-Scope) (AC-6).
- [ ] Step 3 (Test, fail): Context-Builder reicht den Wert weiter und ruft `MemoryBackend.query` für keinen Scope auf; `memory_context == ""`; Ledger `suppressed == [{"slot": "interview.chat_turn", "reason": "session_disabled"}]`, `scopes == []`, `count == 0` (AC-7, AC-8). Zusätzlich `None`/`True` → unverändertes Verhalten.
- [ ] Step 4: Tests rot.
- [ ] Step 5: In `resolve_injection` den Check als **letzten** vor dem `ok`-Return einfügen (nach `user_slot_disabled`, vor der Scope-Berechnung); in `context_builder` den Parameter durchreichen; Ledger-Grund ergänzen (keine zweite Policy-Auswertung).
- [ ] Step 6: Tests grün; bestehende Memory-Tests `backend/memory/tests/test_policy.py`, `test_context_builder.py`, `test_injection_policy_rls_s02.py` unverändert grün.
- [ ] Step 7: Commit `feat(memory): narrow injection policy with session memory switch`.

---

### Task T5: Prompt-Resolver + AiDerivationService-Fassade (§4.5, §4.6)

**Files:**
- Modify: `backend/application/prompt_resolver.py` (`_auto_memory_context`, `resolve_and_render`)
- Modify: `backend/application/ai_derivation_service.py` (`AiDerivationService._resolve_and_render`)
- Modify: `backend/application/tests/test_prompt_resolver.py` (neue Fälle)

**Interfaces:**
- Consumes: `build_memory_context_result(..., session_memory_enabled=...)` aus T4.
- Produces: `resolve_and_render(..., session_memory_enabled: bool | None = None)`; `_auto_memory_context(..., session_memory_enabled=...)`; `AiDerivationService._resolve_and_render(..., session_memory_enabled=...)` (alle drei reichen weiter).

- [ ] Step 1 (Test, fail): `resolve_and_render(..., session_memory_enabled=False)` erreicht `build_memory_context_result` mit `session_memory_enabled=False` (monkeypatch/`unittest.mock`); der Parameter erscheint **nicht** als Template-Wert in `data_kwargs` (explizites Keyword); Default `None` lässt bestehende Aufrufer unverändert (R5).
- [ ] Step 2: `AiDerivationService._resolve_and_render` reicht denselben Wert durch.
- [ ] Step 3: Tests rot.
- [ ] Step 4: Signaturen implementieren (nur durchreichen, keine neue Logik).
- [ ] Step 5: Tests grün; bestehende Resolver-Tests (`test_prompt_resolver_consumers.py`, `test_prompt_render_regression.py`) unverändert grün.
- [ ] Step 6: Commit `feat(prompt): thread session memory switch through resolver facade`.

---

### Task T6: Session-Service (§4.7, AC-4, AC-5, AC-9…AC-11, AC-19)

**Files:**
- Modify: `backend/application/interview_session_service.py` (`InterviewSessionMixin`)
- Modify: `backend/application/tests/test_interview_memory_toggle.py` (Abschnitt B „Session“)
- Modify: `backend/application/tests/test_interview_service_split_contracts.py` (`EXPECTED_METHODS`)

**Interfaces:**
- Consumes: `effective_memory_enabled` (T2), `InterviewSession.memory_enabled` (T3).
- Produces: `start(..., memory_enabled: bool | None = None)`; `set_memory_enabled(ctx, session_id, memory_enabled) -> dict[str, Any]`; `get_state` mit `memory_enabled` + `memory_enabled_effective` in beiden Zweigen; `_memory_state_fields(ctx, session) -> dict[str, Any]`.

- [ ] Step 1 (Test, fail): `start` persistiert `None`, `True`, `False` in **beiden** Session-Kinds (`_start_multi_session`, `_start_single_session`); `"yes"` → `ValidationError` (AC-4, AC-5, AC-11).
- [ ] Step 2 (Test, fail): `set_memory_enabled`:
  - Erfolg setzt Wert, bumpt `version` und liefert `get_state` (inkl. `id`-Normalisierung erst in der REST-Fassade);
  - `null` setzt zurück;
  - nicht-bool/nicht-null → `ValidationError`;
  - Status ≠ `in_progress` → `ValidationError` und Wert unverändert (AC-9, AC-10);
  - unbekannte Session → `NotFoundError` (Muster `set_target`).
- [ ] Step 3 (Test, fail): `get_state` liefert beide Felder in beiden Zweigen; `_memory_state_fields` in allen vier inline gebauten State-Shapes (get_state single/multi, `_generate_multi_chat_turn`, REST `_started_session_state`, MCP `_started_session_state`); bei `effective_memory_enabled → None` ist `memory_enabled_effective is False`, `memory_enabled` bleibt `None` (AC-19).
- [ ] Step 4: `EXPECTED_METHODS` um `set_memory_enabled` und `_memory_state_fields` erweitern → Contract-Test rot.
- [ ] Step 5: Implementieren (`F("version") + 1`, `update_fields=["memory_enabled", "modified_at", "version"]`, `refresh_from_db(fields=["version"])`).
- [ ] Step 6: Alle Tests grün (`test_interview_service_split_contracts.py`, `test_interview_memory_toggle.py`).
- [ ] Step 7: Commit `feat(interview): add per-session memory switch to interview session service`.

---

### Task T7: Chat/Multi/Grounding-Consumer + Payload + AST-Gate (§4.8, AC-5, AC-7, AC-8, AC-13, AC-19)

**Files:**
- Modify: `backend/application/interview_service.py` (`_chat_turn_prompt`, `generate_chat_turn`, `_generate_multi_chat_turn`, beide `INTERVIEW_CHAT_TURN`-Payloads)
- Modify: `backend/application/interview_multi_protocol.py` (`get_multi_protocol_prompt`)
- Modify: `backend/application/interview_grounding_service.py` (`_rank_candidates_with_ai`)
- Modify: `backend/application/tests/test_interview_memory_toggle.py` (Abschnitt C „Consumer“)
- Modify: `backend/memory/tests/test_build_memory_context_callers.py` (AST-Gate)

**Interfaces:**
- Consumes: `effective_memory_enabled` (T2), `_memory_state_fields` (T6), `build_memory_context(..., session_memory_enabled=)` (T4), `resolve_and_render(..., session_memory_enabled=)`/`AiDerivationService._resolve_and_render(...)` (T5).
- Produces: Tri-State-Vertrag `flag = effective_memory_enabled(ctx, session)`; `narrowing = False if flag is None else flag`; `_chat_turn_prompt(..., session_memory_enabled: bool | None = None)`; `get_multi_protocol_prompt(..., session_memory_enabled=...)`; Payload-Feld `memory_enabled: bool | null`.

- [ ] Step 1 (Test, fail): `_chat_turn_prompt` erhält `narrowing`; `get_multi_protocol_prompt` erhält `narrowing`; `_rank_candidates_with_ai` ruft `_resolve_and_render(..., session_memory_enabled=narrowing)` (Grounding übergibt **nicht** den rohen `None`-Tri-State; Review-Iteration-2-F1).
- [ ] Step 2 (Test, fail): Bei nicht auflösbarer Präferenz (`resolve_for` wirft) kommt in allen drei Pfaden `False` (nicht `None`) an.
- [ ] Step 3 (Test, fail): `INTERVIEW_CHAT_TURN`-Payload (single + multi) trägt `memory_enabled=False` bei explizit aus und `memory_enabled=None` (JSON `null`) bei nicht auflösbarer Präferenz; bei `True` `true` (D5/D6, AC-19).
- [ ] Step 4: AST-Gate erweitern: jeder `build_memory_context*`-Aufruf mit `slot_name="interview.*"` muss `session_memory_enabled` übergeben → rot, solange T7 nicht umgesetzt ist.
- [ ] Step 5: Tests rot.
- [ ] Step 6: Implementieren: `flag` einmal pro Turn berechnen, `narrowing` an die Injektion, `flag` unverändert ins Payload; `get_multi_protocol_prompt` und `_rank_candidates_with_ai` durchreichen.
- [ ] Step 7: Tests grün; `backend/application/tests/test_interview_multi_chat.py`, `test_interview_service.py`, `test_interview_multi_protocol.py` unverändert grün.
- [ ] Step 8: Commit `feat(interview): pass session memory switch to every memory consumer`.

---

### Task T8: Memory-Projektor (§4.9, AC-13, AC-19)

**Files:**
- Modify: `backend/memory/projector.py` (`MemoryProjector.handle_event`)
- Modify: `backend/memory/tests/test_projector.py`

**Interfaces:**
- Consumes: `INTERVIEW_CHAT_TURN`-Payload mit optionalem `memory_enabled` (T7).
- Produces: Konsolidierungs-Skip nur bei `payload.get("memory_enabled") is False`.

- [ ] Step 1 (Test, fail): Payload `memory_enabled=False` → kein `consolidate_interaction_task` enqueued, kein Dedup-Marker nötig.
- [ ] Step 2 (Test, fail): `memory_enabled=None`, fehlender Key (Alt-Event) und `True` → Verhalten unverändert (Task wird enqueued, sofern Text/tenant_id/user_id vorhanden).
- [ ] Step 3: Tests rot.
- [ ] Step 4: Early Return **nach** Dedup-Check und Payload-Read, **vor** Interaction-Text-Aufbau und jedem Settings-/Tenant-Lookup einfügen.
- [ ] Step 5: Tests grün (`test_projector.py`, `test_projector_rls_tenant_resolution.py`).
- [ ] Step 6: Commit `feat(memory): skip consolidation for sessions with memory disabled`.

---

### Task T9: REST-Fassade + OpenAPI (§4.10, AC-2, AC-9, AC-11)

**Files:**
- Modify: `backend/rest_api/interview_views.py` (Serializer, `create()`, Action `memory`, `_session_to_dict`)
- Modify: `backend/rest_api/tests/test_interview_views.py`
- Modify: `backend/rest_api/tests/test_openapi_contract_snapshot.py` + regenerierte OpenAPI-Fixture

**Interfaces:**
- Consumes: `InterviewService().start(..., memory_enabled=...)`, `set_memory_enabled(...)`, `get_state(...)` (T6); `_state_dict`/`_started_session_state` (bestehend).
- Produces: `InterviewStartRequestSerializer.memory_enabled`; `InterviewStateSerializer.memory_enabled` + `memory_enabled_effective`; `InterviewSessionSummarySerializer.memory_enabled`; `InterviewMemoryRequestSerializer`; `POST /api/v1/interviews/{id}/memory/`.

- [ ] Step 1 (Test, fail): Start mit Feld `true/false/null` und ohne Feld; State-Antwort enthält beide Keys; Summary enthält den Rohwert (AC-4/AC-5/AC-12 auf REST-Ebene).
- [ ] Step 2 (Test, fail): Neue Action:
  - Erfolg `{"memory_enabled": false}` → 200 + State mit `id` statt `session_id`;
  - `null` → 200 (Reset, **nicht** wie „fehlt“ behandeln);
  - fehlender Key → 400;
  - `"yes"` → 400;
  - beendete Session → 400;
  - unbekannte Session → 404;
  - ungültige `pk` → 400.
- [ ] Step 3: Tests rot.
- [ ] Step 4: Serializer + `create()`-Weiterreichung + `@action(detail=True, methods=["post"], url_path="memory")` implementieren; `_session_to_dict` um `memory_enabled` ergänzen. Kein Audit im REST-Pfad (D3/F6: Audit nur über den MCP-Handler).
- [ ] Step 5: Tests grün; dann `python backend/manage.py regenerate_openapi_fixtures` und `backend/rest_api/tests/test_openapi_contract_snapshot.py` grün.
- [ ] Step 6: Commit `feat(api): expose interview memory switch on REST facade`.

---

### Task T10: MCP-Toolgruppe (§4.11, AC-3, AC-9, AC-11, AC-14)

**Files:**
- Modify: `backend/mcp_server/tools/interview.py` (Start-Schema/-Handler, `interview.set_memory`, `_session_to_dict`)
- Modify: `backend/mcp_server/tool_registry.py` (`GROUP_SPECS`, `:845-862`)
- Modify: `backend/mcp_server/tests/test_interview_tool_group.py`
- Modify: `backend/mcp_server/tests/test_tool_registry_policy_consolidation.py`
- Modify: `backend/mcp_server/tests/entity_surface_matrix.py` (`:1275-1285`)

**Interfaces:**
- Consumes: `InterviewService().start(..., memory_enabled=...)`, `set_memory_enabled(...)` (T6); REST-Zwilling `POST /api/v1/interviews/{id}/memory/` (T9).
- Produces: `interview.start`-Schema-Feld `memory_enabled` (`["boolean","null"]`); MCP-Tool `interview.set_memory`; `_GroupSpec.write_tools`-Eintrag; Parity-Zeile `interview.set_memory: (("POST", "/api/v1/interviews/{id}/memory/"),)`.

- [ ] Step 1 (Test, fail): `interview.start`-Schema enthält `memory_enabled`; `_handle_start` reicht `params.get("memory_enabled")` weiter.
- [ ] Step 2 (Test, fail): `interview.set_memory`:
  - Erfolg → `ToolResult.ok(state)` mit `memory_enabled`/`memory_enabled_effective`;
  - fehlender Parameter → `VALIDATION_ERROR` (`"Required parameter 'memory_enabled' is missing."`);
  - ungültige Session → `NOT_FOUND`; beendete Session/ungültiger Typ → `VALIDATION_ERROR`;
  - `write_mcp_audit(ctx=auth_context, operation="update", entity_type="InterviewSession", entity_id=session_id, tool_name="interview.set_memory", api_key=api_key)` wird aufgerufen (mock-Assertion).
- [ ] Step 3: `_session_to_dict` enthält `memory_enabled` (roh).
- [ ] Step 4: Tests rot.
- [ ] Step 5: Implementieren (`_TOOL_MAP`, `_TOOL_SCHEMAS`, `_handle_set_memory`, `require_uuid`).
- [ ] Step 6: `GROUP_SPECS` um `interview.set_memory` in `write_tools` ergänzen; Parity-Matrix-Zeile setzen; in `test_tool_registry_policy_consolidation.py` den Write-Prefix-Pin **198 → 199** anpassen (Read-Pin 113 bleibt).
- [ ] Step 7: `test_interview_tool_group.py`, `test_tool_registry_policy_consolidation.py`, `test_entity_surface_parity.py`, `test_rest_write_surface_parity.py` grün.
- [ ] Step 8: Commit `feat(mcp): add interview.set_memory tool and session switch to start schema`.

---

### Task T11: Manifest-Regeneration + Tool-Zähler-Pins (§4.11, AC-14, R4)

**Files:**
- Modify: `docs/agent-templates/tool-manifest.json` (generiert)
- Modify: `backend/mcp_server/tests/test_summary_tools.py`
- Modify: `backend/mcp_server/tests/test_artifact_lifecycle_tools.py`
- Modify: `backend/mcp_server/tests/test_artifact_summary_tool.py`
- Modify: `backend/mcp_server/tests/test_tool_naming_and_descriptions.py`
- Modify: `backend/mcp_server/tests/test_tool_manifest_drift.py`
- Modify: `backend/mcp_server/tests/test_bulk_transition_tool.py`
- Modify: `backend/mcp_server/tests/test_saved_view_tools.py`
- Modify: `backend/mcp_server/tests/test_tool_schemas_explicit_production.py`
- Modify: `backend/mcp_server/tests/test_artifact_bulk_update_tool.py`

**Interfaces:**
- Consumes: neue Tool-Oberfläche aus T10.
- Produces: konsistentes Manifest (`tool_count: 367`, Gruppe `interview`: 12) und grüne Zähler-Pins.

- [ ] Step 1: `python backend/manage.py export_tool_manifest` ausführen; Diff prüfen: genau `interview.set_memory` neu, Gesamtzahl 367, Gruppe `interview` 12.
- [ ] Step 2: Pflicht-Grep `grep -rn '\b366\b' backend/mcp_server/tests docs` ausführen und **jede** Zeile bewerten: Zähler anpassen oder als historischen Stand markieren. Konkrete Pins (Spec §7): `test_summary_tools.py:279`, `test_artifact_lifecycle_tools.py:46`, `test_artifact_summary_tool.py:241`, `test_tool_naming_and_descriptions.py:94`, `test_tool_manifest_drift.py:322`, `test_bulk_transition_tool.py:45`, `test_saved_view_tools.py:119,137`, `test_tool_schemas_explicit_production.py:111-113`, `test_artifact_bulk_update_tool.py:39`.
- [ ] Step 3: Fokussierte Tests rot (vor Pin-Anpassung), dann Pins auf 367 aktualisieren.
- [ ] Step 4: `backend/mcp_server/tests/test_tool_manifest_drift.py` und alle oben genannten Testdateien grün.
- [ ] Step 5: Commit `chore(mcp): regenerate tool manifest for interview.set_memory (367 tools)`.

---

### Task T12: Frontend API + i18n (§4.12)

**Files:**
- Modify: `frontend/src/api/interviews.ts`, `frontend/src/api/interviews.test.ts`
- Modify: `frontend/src/i18n/locales/de.json`, `frontend/src/i18n/locales/en.json`

**Interfaces:**
- Consumes: REST-Vertrag aus T9 (`POST /interviews/{id}/memory/`, State-Keys).
- Produces: `InterviewState.memory_enabled?: boolean | null`, `memory_enabled_effective?: boolean`; `InterviewSummary.memory_enabled?: boolean | null`; `start(workspaceId, artifactType, sessionKind?, memoryEnabled?)`; `setMemory(id, memoryEnabled)`; i18n-Keys `interview.memory.*` und der literale Registry-Key `"interview.memory_enabled"` unter `preferences.key`.

- [ ] Step 1 (Test, fail): `start` ohne viertes Argument → Body unverändert (bestehende Body-Pins bleiben grün); mit `true`/`false` → Feld im Body; mit `null` → reiner Pass-through des API-Vertrags (nur dokumentiert, nicht vom Start-Dialog erzeugt).
- [ ] Step 2 (Test, fail): `setMemory` ruft `POST /interviews/{id}/memory/` mit `{ memory_enabled: value }` (true/false/null).
- [ ] Step 3: Tests rot.
- [ ] Step 4: Typen + Methoden implementieren; i18n-Keys in DE/EN anlegen (Tabelle Spec §4.12): `preferences.key."interview.memory_enabled"`, `interview.memory.title`, `.startLabel`, `.inherited`, `.sessionValue`, `.reset`, `.policyHint`.
- [ ] Step 5: Tests grün; i18n-Paritätstest (`npm test` im Frontend) grün.
- [ ] Step 6: Commit `feat(ui): add interview memory API client and i18n keys`.

---

### Task T13: Start-Dialog-Checkbox + PreferenceLevelSection (§4.12, AC-15, AC-17)

**Files:**
- Modify: `frontend/src/components/InterviewEditors/InterviewEditors.tsx`
- Modify: `frontend/src/components/InterviewEditors/InterviewEditors.test.tsx`
- Modify: `frontend/src/components/shared/PreferenceLevelSection/PreferenceLevelSection.test.tsx`

**Interfaces:**
- Consumes: `interviewsApi.start(..., memoryEnabled)` (T12); `usePreferenceValue<boolean>("interview.memory_enabled", true)` (`frontend/src/queries/preferences.ts:100`).
- Produces: Checkbox `data-testid="interview-memory-start-toggle"` mit Label `interview.memory.startLabel`; lokaler Zustand `memoryChoice: boolean | null | undefined` (Startwert `undefined` = „unberührt“).

- [ ] Step 1 (Test, fail): Start-Dialog rendert die Checkbox mit der effektiven Präferenz als Vorbelegung.
- [ ] Step 2 (Test, fail): `memoryChoice === undefined` → `interviewsApi.start` ohne `memory_enabled`; Klick → expliziter Wert im vierten Argument; `null` ist **nicht** der Unberührt-Wert (Review-Iteration-2-F2).
- [ ] Step 3 (Test, fail): `PreferenceLevelSection` rendert für den neuen Registry-Key einen Checkbox-Eintrag (Fixture um `interview.memory_enabled` erweitern).
- [ ] Step 4: Tests rot.
- [ ] Step 5: Implementieren (`handleStart` nimmt `memoryChoice` mit; Auto-Start über `?start=` bleibt `undefined`).
- [ ] Step 6: Frontend-Tests grün; `npm run lint` und `npm run typecheck` grün.
- [ ] Step 7: Commit `feat(ui): add memory checkbox to interview start dialog`.

---

### Task T14: Chat-Pane-Toggle (§4.12, AC-16, AC-17)

**Files:**
- Modify: `frontend/src/components/InterviewWidget/InterviewChatPane.tsx`
- Modify: `frontend/src/components/InterviewWidget/InterviewChatPane.test.tsx`

**Interfaces:**
- Consumes: `interviewsApi.setMemory` (T12), `InterviewState.memory_enabled`/`memory_enabled_effective`, `onStateChange`.
- Produces: Toggle `data-testid="interview-memory-toggle"`, Quellen-Hinweis `interview-memory-source`, Policy-Hinweis `interview-memory-policy-hint` (`aria-describedby`), Reset `interview-memory-reset`.

- [ ] Step 1 (Test, fail): Bei `status === "in_progress"`, `memory_enabled=null`, `memory_enabled_effective=false`: Toggle zeigt „aus“, Quellen-Hinweis `interview.memory.inherited`, Policy-Text per `aria-describedby` gebunden, kein Reset-Button.
- [ ] Step 2 (Test, fail): Umschalten ruft `setMemory(id, next)` und danach `onStateChange(state)`; Reset erscheint bei explizitem Session-Wert und ruft `setMemory(id, null)`; Fehler landet in der bestehenden `role="alert"`-Zeile; die Zeile ist während des Writes deaktiviert.
- [ ] Step 3 (Test, fail): Status-Guard: bei `completed`/`abandoned` werden Toggle und Reset gar nicht gerendert (AC-16, Review-Iteration-1-F10).
- [ ] Step 4: Tests rot.
- [ ] Step 5: Kompakte Zeile über der Eingabezeile implementieren (nur `in_progress`); `npm run lint`/`npm run typecheck` beachten.
- [ ] Step 6: Tests grün.
- [ ] Step 7: Commit `feat(ui): add memory toggle to interview chat pane`.

---

### Task T15: E2E-Impact / visuelle Regression (AC-18) — **nur nach expliziter User-Freigabe**

**Files:**
- Modify: `e2e/tests/visual-regression.spec.ts` + betroffene Snapshot-Dateien (`route-interviews-*`)
- ggf. Modify: weitere Interview-E2E-Specs mit Start-Dialog/Pane-Bezug

**Interfaces:**
- Consumes: fertige Frontend-Flächen aus T13/T14.
- Produces: aktualisierter visueller Snapshot oder begründete „unverändert“-Entscheidung.

- [ ] Step 1: **User-Freigabe** für den E2E-Lauf einholen (sonst Task stoppen und in T18 als offen dokumentieren).
- [ ] Step 2: Geseedeten Stack starten; betroffene Interview-Specs laufen lassen (`make test-e2e-sharded` bzw. gezielter Playwright-Lauf).
- [ ] Step 3: Bei Bildänderung Snapshot bewusst neu erzeugen und die Änderung im Commit begründen; bei keiner Änderung nichts committen.
- [ ] Step 4: Betroffene Specs grün.
- [ ] Step 5: Commit `test(e2e): refresh interview visual snapshots` (nur bei Änderung).

---

### Task T16: Doku-Zähler + Client-Docs

**Files:**
- Modify: `docs/api/MCP-SURFACE.md` (u. a. `:26`, `:79`, `:138`, `:164`, `:539`: 366→367, interview 11→12, „342 MAPPED“→343)
- Modify: `docs/CODEBASE_OVERVIEW.md` (`:21`, `:685`, `:1250`)
- Modify: `clients/registry.yaml` (366→367 in den expected-/tool_result-Strings)
- Modify (generiert): `docs/clients/antigravity.md`, `docs/clients/antigravity.de.md`, `docs/clients/hermes.md`, `docs/clients/hermes.de.md`
- Modify: `README.md`

**Interfaces:**
- Consumes: finaler Stand aus T11 (Manifest 367).
- Produces: konsistente Doku; `python3 scripts/clients/render.py` erzeugt die Client-Docs aus der Registry.

- [ ] Step 1: `clients/registry.yaml` auf 367 aktualisieren.
- [ ] Step 2: `python3 scripts/clients/render.py` ausführen; Diff der generierten Client-Docs prüfen.
- [ ] Step 3: `MCP-SURFACE.md` (Kopf, Historie-Zeile, Gruppen-Tabelle `interview` 12, MAPPED-Zahl), `CODEBASE_OVERVIEW.md` und `README.md` nachziehen.
- [ ] Step 4: Verifikation: `grep -rn '\b366\b' docs/api/MCP-SURFACE.md docs/CODEBASE_OVERVIEW.md README.md clients/registry.yaml docs/clients` → jede verbleibende Zeile ist bewusst historisch.
- [ ] Step 5: Markdown-/Doku-Tests (`pytest docs/agent-templates dist -q` bzw. `scripts/clients/test_render.py`) grün.
- [ ] Step 6: Commit `docs: update tool counters for interview.set_memory`.

---

### Task T17: AGENTS/CLAUDE/`.meta-config`-Zähler

**Files:**
- Modify: `AGENTS.md`, `CLAUDE.md`, `.meta-config/project.yaml`

**Interfaces:**
- Consumes: finaler Stand aus T11 (367 Tools, 50 Gruppen, interview 12).
- Produces: konsistente agent-meta-verwaltete Zähler ohne Block-Drift.

- [ ] Step 1: `367 Tools` / `interview` 12 / Gruppen 50 in den agent-meta-verwalteten Stellen nachziehen (keine manuellen Änderungen an generierten Blöcken außerhalb der Zähler).
- [ ] Step 2: Verifikation: `grep -n '366' AGENTS.md CLAUDE.md .meta-config/project.yaml` → keine Treffer mehr; `git diff` zeigt nur Zähleränderungen.
- [ ] Step 3: Commit `chore(meta): bump tool counters to 367`.

---

### Task T18: Abschluss-Gate (DoD + AC-Matrix)

**Files:**
- Create: `docs/plans/evidence/2026-12-09-interview-memory-toggle-verification.md`
- Modify: `docs/plans/2026-12-09-interview-memory-toggle.md` (Status/Checkboxen)

**Interfaces:**
- Consumes: T1–T17.
- Produces: AC-1…AC-19-Matrix mit Beleg (Testdatei/Testname), DoD-Check, Liste der offenen Punkte (O1–O6, T15 falls nicht freigegeben).

- [ ] Step 1: `make test-backend` (voll) und `make test-frontend` (voll) ausführen; Ergebnis dokumentieren.
- [ ] Step 2: `python backend/manage.py check`, `python backend/manage.py makemigrations --check`, `npm run lint`, `npm run typecheck` ausführen.
- [ ] Step 3: AC-Matrix AC-1…AC-19 füllen: je AC → Spec-§, Testdatei/Testname, Status (`belegt` / `offen` mit Grund). E2E (AC-18) ohne Freigabe als `offen (User-Freigabe ausstehend)` markieren.
- [ ] Step 4: Offene Fragen O1–O6 erneut referenzieren (nichts entschieden, was dem User gehört).
- [ ] Step 5: Verdikt (grün/teilweise/rot) in die Evidence-Datei und den Plan schreiben.
- [ ] Step 6: Commit `docs(plan): record interview memory toggle verification`.

---

## Offene Fragen (vor/bei Umsetzung klären, nicht im Plan entschieden)

| # | Frage | Relevanz für den Plan | Entscheider |
|---|---|---|---|
| **O1** | Sollen explizite `memory.write`/`memory.remember_interaction`-Aufrufe in derselben Session unterbunden werden? Die Spec sagt **nein** (kein Session-Bezug der Tools). | Kein Task ändert die Memory-Schreib-Tools; T8 betrifft nur die Projektor-Konsolidierung. | User (Bestätigung), ggf. Folge-Spec |
| **O2** | Generischer „Darstellung“-Präferenzabschnitt (D8) oder `MemorySection`? | T13 testet den generischen `PreferenceLevelSection`-Pfad; ein Umzug wäre eine reine Frontend-Änderung. | User / UI-Owner |
| **O3** | Soll `memory_enabled_effective` die **volle** Policy abbilden? Die Spec sagt **nein**. | T14-Copy darf nicht „Memory wird injiziert“ versprechen; `policyHint` ist deshalb Pflicht. | User |
| **O4** | REQ-ID-Vergabe. | T1 (optional), T18 dokumentiert den Stand. | `requirements` + User |
| **O5** | Effektivwert in `interview.list`/`interview.get`? Bewusst nur roh (N+1). | T9/T10 ergänzen nur den Rohwert. | User |
| **O6** | Default für Alt-Sessions? Bewusst `NULL` → Präferenz (Default `true`). | T3 Backfill-frei, AC-12. | bereits beantwortet (Rückwärtskompatibilität) |

## Self-Review

- **Rollen-Mapping:** T1 `requirements`, T2–T11 `developer`, T12–T14 `frontend-component-engineer`, T15 `e2e-tester`, T16 `documenter`, T17 `agent-meta-manager`, T18 `validator` — jede Task genau eine existierende Rolle, kein `orchestrator`-Rückweg.
- **Messbarkeit:** Jede Task nennt konkrete Testdateien/Assertions und AC-Nummern; kein „funktioniert korrekt“.
- **Files/Interfaces:** Für jede Task vollständig (Consumes/Produces); Parallel-Gruppen P1–P6 ohne Dateiüberlappung. Die einzige bewusst geteilte Datei (`test_interview_memory_toggle.py`) wird nur sequenziell (T2 → T6 → T7) beschrieben.
- **`pipeline_stages`:** `implement: 2` deckt die einzige plan-driven Stage der `feature-lifecycle` ab (T2 = erster Implementierungs-Task; T1 ist der optionale `requirements`-Schritt davor).
- **Spec-Treue:** Alle Verträge aus §4.1–§4.12 sind auf Tasks abgebildet; die Review-Iteration-2-Punkte F1 (Grounding `narrowing`) und F2 (AC-19 unter §4.7) sind in T7 bzw. T6 explizit.
- **Bewusste Lücken:** AC-18 (E2E) bleibt bis zur User-Freigabe offen; O1–O6 werden nicht entschieden; die Migrationsnummer 0162 wird zur Umsetzungszeit gegen `main` geprüft.
