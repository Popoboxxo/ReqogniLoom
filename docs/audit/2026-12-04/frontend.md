# frontend — Audit 2026-12-04

## Scope & Methode

- **Worktree:** `.tmp/wt-audit`, Baseline `main` `a274309a`. Read-only, keine Änderungen.
- **Geprüft:** `frontend/src/{queries,api,context,hooks,i18n,types,config}` vollständig im Querlesen; `components/` gezielt auf die Hotspots `WorkspaceTree/workspace-tree.tsx`, `Reviews/ReviewsView.tsx`, `BaselinesView`, `canvas/CanvasEditor.tsx`, `shared/ArtifactForm/useArtifactFormState.ts`, `ChangeRequests/ChangeRequestDetailView.tsx`, `AttributeEditor/AttributeEditorPage.tsx`, `RequirementEditors`, `ConnectionView` (trees-default-notice), `shared/Toast`, `shared/Dialog/use-focus-trap.ts`, `GlobalSearch`, `NavigationShell`.
- **Methode:** Zwei-Pass (Recall → Adversary). Jeder Kandidat wurde am Quelltext bzw. am Backend-Gegenstück (Serializer/Model/View) gegengeprüft; Kandidaten ohne harte Evidenz wurden verworfen (u. a. vermutete Baselines-Detail-Leaks, `tiersQuery`-Silent-Failure, `InspectorShell`-Tab-Speicherung).
- **Vergleichsaudit:** `docs/audit/2026-11-16-deep-dive-findings.md` (FE/UI/PERF/R2-FE) gegengeprüft — siehe „Status" je Finding.

## Findings

### AUD-2026-12-04-FE-01 — Attribut-Editor: ungeschützter `load()`-Race, anschließender blinder Voll-PUT kann Workspace-Definition überschreiben
- Severity: high
- Confidence: high
- Area: `frontend/src/components/AttributeEditor/AttributeEditorPage.tsx`
- Evidence:
  - `AttributeEditorPage.tsx:225-257` — `load()` ruft `getGlobal`/`getWorkspace` und schreibt danach ohne Guard in den State; `:259-261` `useEffect(() => { void load(); }, [load])` **ohne Cleanup**.
  - `load` hängt an `activeWorkspace?.id`, `itemType`, `preset`, `isGlobal` (`:257`) → ein Workspace- **oder** Typ-Wechsel startet einen zweiten Request, während der erste weiterläuft.
  - `applyDefinition` (`:195-223`) setzt **beides**: `attributes` und `loaded` — ein verspäteter Response hinterlässt also konsistent den *fremden* Stand, `isDirty` bleibt `false`.
  - `:434-448` `putWorkspace(activeWorkspace.id, itemType, attributes, …)` — **ohne `version`/Precondition**. Gegenprobe Backend: `rest_api/attribute_definition_views.py:425-447` ruft `update_workspace(...)` ohne Versionsprüfung (nur der Reorder-Route nimmt `version`, `:150-177`).
- Impact: Admin wechselt bei offener Seite `/attributes/:entityType` den Workspace (Sidebar-Switcher, Route ohne `key`: `NavigationShell.tsx:263-266`). Kommt die A-Antwort nach der B-Antwort an, zeigt der Editor A's Definition als B's Stand; der nächste Klick auf „Speichern" schreibt A's Attribut-/Sektions-/Flow-Definition vollständig über B — Verlust der B-Konfiguration, keine Konflikterkennung. Derselbe Pfad existiert für einen schnellen `itemType`-Wechsel. Die Autoren behandeln `(itemType, preset, isGlobal)` an anderer Stelle bereits als View-Identität (`:351-357`) — der Netzwerkpfad fehlt.
- Recommendation: `let cancelled = false` + `return () => { cancelled = true; }` in beiden Effekten und **jeden** `applyDefinition`-Aufruf aus `load` gaten; zusätzlich `<AttributeEditorPage key={`${activeWorkspace?.id}:${itemType}`} />` in der Route bzw. `version` als `If-Match`/Body-Feld an die PUT-Route geben (Backend-Parität zum Reorder-Pfad).
- Effort: S (Frontend-Guard) / M (Version-Precondition end-to-end)
- Status: open

### AUD-2026-12-04-FE-02 — Reviews: Bulk-Auswahl + Batch-Begründung überleben den Workspace-Wechsel
- Severity: medium
- Confidence: high
- Area: `frontend/src/components/Reviews/ReviewsView.tsx`
- Evidence:
  - `ReviewsView.tsx:424` `const [selectedIds, setSelectedIds] = useState<readonly string[]>([])`, `:433` `bulkReason`.
  - Reset nur bei Filter-/Typ-/Modus-Wechsel: `:521-532` `useEffect(..., [search, selectedArtifactType, listMode])` — **`activeWorkspace` fehlt**.
  - Bulk-Leiste bleibt sichtbar mit altem Zähler und ist klickbar: `:902-936` (`runReviewBulk("approve")` mit `selectedIds.length`).
  - Die Transition-API ist **nicht** workspace-parametrisiert: `api/workflow-transitions.ts:230-231` `/{resource}/{id}/transitions/`; serverseitig wird der Workspace aus dem Item aufgelöst (`backend/rest_api/mixins/workflow_transitions.py:447`).
  - Route ohne `key`: `NavigationShell.tsx:200` `<Route path="/reviews" element={<ReviewsView />} />`.
- Impact: Reviewer wählt in Workspace A Zeilen aus, wechselt nach B (Queue lädt neu, Auswahl bleibt), sieht „Approve (3)" und löst damit Transition-POSTs auf die Items aus A aus — mit A's Workflow-Graph. Die IDs sind zwar bewusst gewählt, aber die Oberfläche suggeriert eine Aktion in B. `bulkReason` wandert zusätzlich als `change_reason` in die Fremd-Workspace-Items (Kommentar `:524-529` verlangt explizit das Gegenteil).
- Recommendation: Workspace in die Reset-Dependencies aufnehmen (oder `<ReviewsView key={activeWorkspace.id} />` in der Route); zusätzlich `selectedIds` gegen die geladenen `items` filtern, bevor `runReviewBulk` startet.
- Effort: S
- Status: open

### AUD-2026-12-04-FE-03 — Change-Request-Detail: fehlender Stale-Response-Guard bei `:id`-Wechsel
- Severity: medium
- Confidence: high
- Area: `frontend/src/components/ChangeRequests/ChangeRequestDetailView.tsx`
- Evidence:
  - `:168-209` `load()` → `Promise.all([get(id), getImpactContext(id)])`, danach `setState({kind:"ready", …})` ohne Cancellation.
  - `:211-213` `useEffect(() => { void load(); }, [load])` — **kein Cleanup**; `load` hängt an `id` (`:209`), also startet jede Navigation CR-A → CR-B einen zweiten Lauf, der erste darf weiter schreiben.
  - Gleiches Muster für `loadTransitions` (`:215-235`).
  - Route: `NavigationShell.tsx:201` `/change-requests/:id` — gleicher Elementtyp, kein `key`, Instanz bleibt beim ID-Wechsel bestehen.
- Impact: Bei langsamer erster Antwort überschreibt A's Antwort B's Zustand: URL/Detailkopf zeigen B, Summary/Findings/Stats und die Transitions-Liste stammen von A. Ein Klick auf „Transition" postet dann auf `id` = B mit A's Ziel-State und A's `transitions.version` (`:272-277`). Der Revisions-Precondition (CR-08) fängt das meist als 409 ab — bei zufällig gleicher Revision wird die falsche Transition aber tatsächlich ausgeführt; in jedem Fall sieht ein Approver fremde Impact-Daten unter der falschen CR.
- Recommendation: `cancelled`-Flag + Cleanup in beiden Effekten (Projektstandard, z. B. `ArtifactDiff.tsx:289`), oder die View über `key={id}` remounten. Zusätzlich `expected_version` immer mitsenden (ist bereits so) und bei 409 die Seite neu laden statt nur zu melden.
- Effort: S
- Status: open

### AUD-2026-12-04-FE-04 — 404-Detailzustand nur bei Requirements umgesetzt; fünf Editor-Routen zeigen „nichts ausgewählt" und verschlucken den Fehler
- Severity: medium
- Confidence: high
- Area: `AdrEditors`, `RiskEditors`, `IssueEditors`, `TestCaseEditors`, `InterviewEditors`
- Evidence:
  - Requirement hat den G5.2-Fix: `RequirementEditors.tsx:832` `<ArtifactNotFound backTo="/requirements" />`, Test `RequirementEditors.not-found.test.tsx:1-10` beschreibt exakt den Defekt („a 404 fell through to the generic editor error banner … the placeholder made a 404 look like 'nothing selected yet'").
  - ADR: `AdrEditors.tsx:194` `if (error && items.length === 0) {` → Banner **nur** bei leerer Liste; bei gefüllter Liste greift `:345-349` `{t('adrs.selectAdr')}`. `detailQuery.error` ist aber gesetzt (`useAdrData.ts:77-83`).
  - Identisches Muster: `RiskEditors.tsx:156` + `:252-253`; `IssueEditors.tsx:156` + `:253-254`; `TestCaseEditors.tsx:264` + `:423`; `InterviewEditors.tsx:109`.
- Impact: Ein gelöschter/fremder/stale Deep-Link (`/adrs/<uuid>`) zeigt die Liste plus „ADR auswählen" — der Nutzer hält den Datensatz für nicht vorhanden und der 404 bleibt unsichtbar (kein Retry, keine Erklärung). Genau die Klasse, die für Requirements als #1405/R1-06 geschlossen wurde; die anderen Typen sind nicht nachgezogen.
- Recommendation: `ArtifactNotFound` in allen Detail-Routen verwenden, sobald `detailQuery.error` 404 ist (Status über `getApiErrorMeta`), und den Listen-Banner auf `listQuery.error` beschränken.
- Effort: S
- Status: regression (G5.2 nur teilweise ausgerollt)

### AUD-2026-12-04-FE-05 — Canvas-Autosave: überlappende Saves, kein Flush beim Verlassen
- Severity: medium
- Confidence: medium
- Area: `frontend/src/components/canvas/CanvasEditor.tsx`
- Evidence:
  - `:1184-1190` `setInterval(() => { void performAutoSave(); }, AUTO_SAVE_INTERVAL_MS)`, `AUTO_SAVE_INTERVAL_MS = 5000` (`:54`).
  - `:441-484` `performAutoSave` prüft nur `!canvas || !isDirty`; **kein In-Flight-Guard**, obwohl `setSaveStatus("saving")` existiert. Ein Save > 5 s (großer `canvas.toJSON`, langsames Netz) startet einen zweiten POST mit demselben/älteren Snapshot.
  - Kein `beforeunload`/Unmount-Flush: `beforeunload` existiert nur in `PermissionMatrixEditor.tsx:81` und `DiagramGraphEditorPage` (Test `DiagramGraphEditorPage.test.tsx:352`), nicht hier.
- Impact: Zwei parallele `saveCanvasStrokes`-POSTs erzeugen zwei immutabile Versionen; die zuletzt eintreffende Antwort kann die ältere Zeichnung festschreiben (Lost Update auf dem Canvas-Dokument). Beim Verlassen/Reload innerhalb des 5-s-Fensters oder nach einem fehlgeschlagenen Save (`setSaveStatus("error")`, `:480-483`) gehen Striche ohne Warnung verloren.
- Recommendation: `savingRef`-Guard wie in `useArtifactFormState.ts:293` (setzen vor dem await, prüfen am Anfang von `performAutoSave`) und `beforeunload` bei `isDirty` registrieren (Muster `PermissionMatrixEditor.tsx:70-82`).
- Effort: S
- Status: open

### AUD-2026-12-04-FE-06 — Interview-Dock fängt Escape im Document-Capture ab und schluckt Escape der inneren Steuerelemente
- Severity: medium
- Confidence: high
- Area: `frontend/src/components/InterviewWidget/InterviewWidget.tsx`
- Evidence:
  - `:107-134` — bei `open` registriert der Widget `document.addEventListener("keydown", handleKeyDown, true)`; der Handler (`:110-116`) reagiert auf **jedes** Escape: `preventDefault(); stopPropagation(); setOpenPersisted(false); toggleRef.current?.focus();`
  - Es fehlt die Nesting-/Target-Prüfung, die das gemeinsame Primitive hat: `use-focus-trap.ts:176-186` (`const activeDialog = document.activeElement?.closest?.('[role="dialog"]'); if (activeDialog && activeDialog !== container) return;`).
  - Betroffene innere Handler: `ArtifactTable/InlineCellEditor.tsx:123-128` (React-`onKeyDown`, Bubble) — Escape bricht das Inline-Editieren ab; `ColumnFilterPopover.tsx:64`.
  - Der Kommentar `:103-106` behauptet die umgekehrte Präzedenz („the innermost overlay handles the key and stops it"), der Code ist die äußerste Capture-Instanz.
- Impact: Bei offenem Dock (persistiert in localStorage, `:89-91`) schließt Escape in einem Inline-Editor/einer Filter-Popover/Autocomplete nicht mehr das Steuerelement, sondern das Interview-Panel und zieht den Fokus auf den Dock-Toggle. Reproduzierbar, solange das Panel offen ist.
- Recommendation: Vor dem Schließen `event.target`/`activeElement` prüfen (`closest('[role="dialog"],[role="listbox"],input,textarea,select,[contenteditable]')` → `return`), oder den Dock ebenfalls auf `useFocusTrap` umstellen und ihm damit die vorhandene Präzedenzlogik geben.
- Effort: S
- Status: open

### AUD-2026-12-04-FE-07 — Sidebar: Effect ohne Dependency-Array registriert Scroll-/Resize-Listener bei jedem Render neu
- Severity: low
- Confidence: high
- Area: `frontend/src/components/NavigationShell/SidebarNavigation.tsx`
- Evidence: `:287-297`
  ```tsx
  React.useEffect(() => {
    updateScrollHint();
    const el = navScrollRef.current;
    if (!el) return;
    el.addEventListener("scroll", updateScrollHint);
    window.addEventListener("resize", updateScrollHint);
    return () => { el.removeEventListener(...); window.removeEventListener(...); };
  });
  ```
  Kein Dependency-Array → Cleanup+Neu-Registrierung nach jedem Render der immer gemounteten Sidebar.
- Impact: Kein Leak (Cleanup läuft), aber permanente Churn auf einer Hot-Surface; bei jedem `setShowScrollHint`-Render werden zwei DOM-Listener ab- und angebunden.
- Recommendation: `}, [updateScrollHint]);` (das Callback ist `useCallback`-stabil, `:280-285`).
- Effort: S
- Status: open

### AUD-2026-12-04-FE-08 — Interview-Transkript: Index-Keys und hardcodierter englischer Fehlertext (R2F-004 weiter offen)
- Severity: low
- Confidence: high
- Area: `frontend/src/components/InterviewWidget/InterviewChatPane.tsx`
- Evidence:
  - `:194-201` `interview.transcript.map((msg, i) => <p key={i} …>)`; der Kommentar `:181-187` dokumentiert, dass ältere Turns aus dem Sliding-Window **herausfallen** → Index-Keys rebinden DOM-Knoten und die `aria-live`-Log-Einträge beim Verschieben des Fensters. Im Vor-Audit als R2F-004 gemeldet, unverändert.
  - `:166` `setError(err instanceof Error ? err.message : "Failed to create artifacts.")` — englischer Literal-Fallback außerhalb von `t()`; der i18n-Parity-Scan sieht nur `t("…")`-Aufrufe und erfasst das nicht.
- Impact: Falsche Announcements im Transkript bei Fenster-Rotation; deutsche UI zeigt englischen Fehler.
- Recommendation: Stabile `id`/`timestamp` im Transcript-Payload und `key={msg.id ?? `${msg.role}-${index}`}`; Fallback über `t("errors.generic")` (wie `:164`).
- Effort: S
- Status: open (R2F-004)

### AUD-2026-12-04-FE-09 — i18n-Ratchet misst nur Anzahlen; 1223 Inline-Defaults mit hartem Deadline-Klippenrand 2027-06-30
- Severity: low
- Confidence: high
- Area: `frontend/src/test/i18n-parity.test.ts`
- Evidence:
  - `:323-353` Der Missing-Key-Guard vergleicht `missing.length` gegen `MISSING_KEY_BASELINE` (19) — eine **Menge** wäre nötig: ein neuer fehlender Key bei gleichzeitig gefixtem alten hält den Count konstant und passiert CI unbemerkt.
  - `:294-298` `INLINE_DEFAULT_BASELINE = 1223`, `INLINE_DEFAULT_TARGET = 0`, `INLINE_DEFAULT_DEADLINE = "2027-06-30"`; `:368-376` erzwingt am Deadline-Tag hart `<= 0`.
  - Der Scanner ist dokumentiert blind für dynamische Keys (`:94-99`, `:120-128`).
- Impact: (a) Regressionsschutz für fehlende Übersetzungen ist umgehbar; (b) in ~7 Monaten wird die Suite rot, wenn nicht ~1223 `t(key, "literal")`-Defaults abgebaut werden — ein Release-Risiko, das heute niemanden blockiert und deshalb leicht verdrängt wird.
- Recommendation: Missing-Key-Set statt Count whitelisten (Set-Diff mit `toEqual([])` gegen eine explizite Liste); den Inline-Default-Abbau in Tranchen mit Zwischenzielen terminieren oder Deadline bewusst neu setzen.
- Effort: S (Set-Ratchet) / L (1223 Defaults)
- Status: open

### AUD-2026-12-04-FE-10 — Kein Error-Boundary über dem Provider-Baum
- Severity: low
- Confidence: high
- Area: `frontend/src/index.tsx`, `frontend/src/App.tsx`
- Evidence: `index.tsx:47-51` rendert `<App />` direkt in `createRoot`; `App.tsx:177-183` stapelt `QueryClientProvider → BrowserRouter → AppInner` ohne Boundary. Die einzigen Boundaries sitzen **innerhalb** der Shell (`NavigationShell.tsx:174`, `:184`). `PreferencesHydrator`/`LinkTypeProvider`/`WorkspaceProvider` liegen außerhalb.
- Impact: Ein Render-Fehler in einem Provider oder in `PreferencesHydrator` blankt die komplette App ohne Recovery-UI; der Route-Boundary hilft dort nicht. (Die frühere `PRESET_VISIBILITY[preset]`-Crash-Quelle ist mit `isWorkspacePreset` entschärft, `WorkspaceContext.tsx:73-115` — das Risiko bleibt aber strukturell.)
- Recommendation: Eine schmale `<ErrorBoundary>`-Instanz direkt unter `QueryClientProvider` (über `BrowserRouter`) mit minimalem Fallback ohne i18n-Abhängigkeit.
- Effort: S
- Status: open (im Vor-Audit nur als Coverage-Gap notiert)

### AUD-2026-12-04-FE-11 — `VerificationMethod`-Union driftet vom Backend (5. Wert „Demonstration" fehlt)
- Severity: low
- Confidence: high
- Area: `frontend/src/types/requirement.ts`
- Evidence: `types/requirement.ts:24` `export type VerificationMethod = 'Test' | 'Review' | 'Analysis' | 'Inspection';` — Backend: `persistence/models.py:355-359` enthält zusätzlich `DEMONSTRATION = "Demonstration"`; das Feld ist ein freies `CharField(choices=…)` (`:1896-1902`), und der MCP-Vertrag nennt ausdrücklich fünf Werte (`requirement_create`-Beschreibung, `models.py:3025-3026`).
- Impact: Ein per API/MCP angelegtes Requirement mit `verification_method="Demonstration"` liegt außerhalb des deklarierten Typs. Heute nur ein Typ-Lüge (keine exhaustive `switch`-Stelle: einzige Referenzen sind `:24` und `:111`), aber jeder künftige exhaustive Switch/Validator, der auf der Union aufbaut, verwirft den Wert still.
- Recommendation: Union um `'Demonstration'` erweitern und mit einem Contract-Test gegen `VerificationMethod.choices` pinnen (Muster: `api/testcases.ts:47-59` dokumentiert denselben Abgleich für `TestCaseType`).
- Effort: S
- Status: open

## Cross-Domain

- `backend`: `update_workspace` nimmt keine Version/If-Match (FE-01) — serverseitige Precondition wäre der eigentliche Fix; `_resolve_workflow_target` erlaubt Item-Zugriff ohne Workspace-Parameter (FE-02) — bewusst, aber die Frontend-Surface muss es respektieren.
- `a11y`: FE-06 ist ein Keyboard-Interop-Defekt; WCAG-Einordnung (2.1.1/2.4.3) gehört zu `accessibility-specialist`.
- `code-reviewer`: CCN-Hotspots (`workspace-tree.tsx` ~1700 Zeilen, `ChangeRequestDetailView` 96, `useArtifactFormState` 87) sind als Maintainability-Thema dort zu bewerten; ich habe sie nur auf State-/Race-Korrektheit geprüft.
- `e2e-tester`: FE-02, FE-03, FE-06 sind mit je einem gezielten Test reproduzierbar (Workspace-Wechsel bei Auswahl, CR-A→B-Navigation mit verzögerter Antwort, Escape im Inline-Editor bei offenem Dock).
- `docs-se`: `docs/audit/2026-11-16`-Status: FE-001/002/003/004/005/007, R2F-003/005/006/008, UI-009 und PERF-007 sind **behoben**; R2F-004 offen (FE-08).

## Coverage & Grenzen

- **Behoben bestätigt** (Gegenprüfung am Code, nicht nur Kommentar): `queryClient.ts:28-38` (Status-basierter Retry statt Auth-Code), `WorkspaceContext.tsx:359-374` (FE-002-Guard + `applyLoadedWorkspaces`), `App.tsx:69-88` (`csrf.httpWarning` via `t()`), `i18n/index.ts:34-50` (`missingKeyHandler`, dev-gated), `pwa/register.ts:31-41` und `useInstallPrompt.ts:62-74` (try/finally), `AllocationTreesRenderer`/`EmphasisTreeRow` (memo + `useCallback`), `pwa-config.ts:72-81` + `vite.config.ts:78-82` (PERF-007-Größenfilter), `WorkspaceContext.tsx:73-115` (R2F-005), `NavigationShell.tsx:174/184` (R2F-008), `useArtifactFormState.ts:319-342` (Entity-Reset).
- **Nicht geprüft / bewusst ausgelassen:** kein `npm test`/`tsc`/`eslint` und kein Bundle-Report (kein Shell-Zugriff in diesem Read-only-Kontext; CI auf `main` wird als grün angenommen). Keine Laufzeit-/Browser-Verifikation — alle Race-Findings sind statisch belegt, nicht gemessen.
- **Nicht systematisch geprüft:** vollständige `data-testid`-Abdeckung (kein automatisierter Gate im Repo gefunden — die AGENTS-Konvention „testid auf allen interaktiven Elementen" ist ungetestet), alle 46 Komponentenbereiche, WCAG-Tiefe, Backend-Contract-Flächen außer `VerificationMethod`/`RequirementTransitions`.
- **Bewusst verworfen (Evidenz zu schwach):** Baselines-Detail-Query ohne Workspace im Key (`useBaselinesData.ts:218`), `tiersQuery`-Fehler ohne UI (`ConnectionView.tsx:116-121,428`), `InspectorShell`-Tab-Storage pro Entity, `useWorkspaceLocks` ohne Refetch nach Statuswechsel.
