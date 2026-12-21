# Systemaudit — UI & Dialoge (2026-12-20)

Read-only-Audit gegen HEAD; erstellt durch `ui-reviewer` (Bericht inline geliefert, hier persistiert).
34 `Dialog`-Call-Sites, 0 hand-rolled Modals, 0 `window.confirm`. Kein BLOCKER; 1 HIGH, 5 MEDIUM, 10 LOW.

## Befunde

### F-01 [HIGH] `closeOnBackdropClick={false}` schützt nicht vor Escape und ×-Button — In-Flight-Mutationen verlieren Dialog und Fehlermeldung
`frontend/src/components/shared/Dialog/Dialog.tsx:85-88`, `:112-117` (`useFocusTrap({ onEscape: onClose })`), `:203-222` (`onClick={onClose}`), `:126-129` (Swipe an `closeOnBackdropClick` gekoppelt).
Das Flag gatet nur den Backdrop-Klick; Escape und × rufen `onClose` unbedingt. Betroffen: `AttributeImportDialog.tsx:52/54`, `AttributeCatalogDialog.tsx:121/123`, `AttributeCreateDialog.tsx:117/119`, `Memory/AddMemoryFactDialog.tsx:104`, `Goals/GoalFormDialog.tsx:107`, `shared/EditorPageShell.tsx:172/182/191`.
**Impact:** Beim Attribut-Import (überschreibt Definitionen bei `overwrite`) läuft der Request nach Escape weiter; `setError` landet auf der unmounteten Komponente — keine Rückmeldung, im Zweifel erneuter Import.
**Fix:** Ein `dismissible`-Schalter, der Escape, Close-Button, Backdrop und Swipe gatet; 6 Call-Sites migrieren. `verified: ja`

### F-02 [MEDIUM] `/architecture/:id` mit unbekannter/fremder ID ersetzt die ganze Seite durch ein rohes Fehler-Panel
`ArchitectureEditors/ArchitectureEditors.tsx:307-316` (`if (error) return …`), `useArchitectureData.ts:89` (kein `notFound`).
Schwester-Editoren machen es korrekt: `RequirementEditors.tsx:423/786`, `RiskEditors.tsx:163/297`, `IssueEditors.tsx:163/303`, `TestCaseEditors.tsx:314/502`, `AdrEditors.tsx:202/386`.
**Impact:** Lesezeichen auf ein gelöschtes Element tilgt Liste/Toolbar/Navigation.
**Fix:** `notFound` im Hook + `ArtifactNotFound` wie in `useAdrData`. `verified: ja`

### F-03 [MEDIUM] `/needs/:id` mit unbekannter ID → komplett leeres Detail-Pane
`NeedsEditors/NeedsEditors.tsx:524` (`detail={need ? … : null}`), `useNeedData.ts:68-76` (kein `notFound`).
**Impact:** Stiller Leerzustand ohne Fehler-/Ladeunterscheidung.
**Fix:** `notFound` + `ArtifactNotFound`/EmptyState. `verified: ja`

### F-04 [MEDIUM] `/icds/:id` — Detail-Ladefehler wird bei gesetzter Route-ID gar nicht gerendert
`IcdView/IcdView.tsx:307` (`if (error && !routeId)`), `:497-531` (kein Fehlerzweig für `routeId && !selectedDetail`).
**Fix:** dritter Zweig `routeId && error` → Fehler-/Not-Found-Panel mit Retry + Back-Link. `verified: ja`

### F-05 [MEDIUM] `InterviewArtifactPane` ist hartkodiertes Englisch in einer DE-default-UI
`InterviewWidget/InterviewArtifactPane.tsx:66` (`aria-label="Possibly related artifacts"`), `:68`, `:83` (`Formalize`), `:91`, `:52-56` (rohe Backend-Message statt `toUserErrorMessage`).
**Fix:** vier Keys unter `interview.artifact.*`, Fehler über `toUserErrorMessage`. `verified: ja`

### F-06 [MEDIUM] `SignatureDialog`: Pflichtfelder ohne Feld-Fehlervertrag
`Reviews/SignatureDialog.tsx:76-83`, `:149-162` (kein `required`/`aria-required`/`aria-invalid`/`aria-describedby`), `:166-169` (handgeschriebener `*`), `:182-186` (nur Dialog-Alert).
**Impact:** Screenreader bekommt keine Feldmarkierung/ Beschreibung; Projektmuster `FormField`/`useRequiredValidation` existiert (`RequirementDeleteDialog.tsx:75-98`).
**Fix:** beide Felder auf `FormField` + `RequiredMark`. `verified: ja`

### F-07 [LOW] Workflow-Editor: Cancel-Button umgeht `preventClose`
`WorkflowEditor/StateDialog.tsx:51` vs. `:58`; `TransitionDialog.tsx:88` vs. `:95`.
**Fix:** `disabled={busy}` auf Cancel. `verified: ja`

### F-08 [LOW] `AddMemoryFactDialog`: Felder bleiben während des Speicherns editierbar
`Memory/AddMemoryFactDialog.tsx:104`, `:131-140`, `:147-176`, `:124`.
**Fix:** `disabled={isSaving}` auf allen Controls, Close guarden. `verified: ja`

### F-09 [LOW] Hartkodierter Platzhalter im Test-Run-Create-Dialog
`TestRuns/TestRunsList.tsx:304` (`placeholder="Test run name"`), sonst vollständig i18n't.
**Fix:** `t("testRuns.namePlaceholder", …)`. `verified: ja`

### F-10 [LOW] Busy-Zustand ersetzt das Label durch „…"
`AdminDialog/SystemHealthDialog.tsx:196`, `Memory/AddMemoryFactDialog.tsx:124`.
**Impact:** Screenreader liest nur „…", kein `aria-busy`.
**Fix:** Label behalten + `aria-busy`. `verified: ja`

### F-11 [LOW] Pflicht-Begründungsfelder: nur disabled Confirm, kein `aria-invalid`/Inline-Fehler
`Goals/ArchiveConfirmDialog.tsx:114-134`, `:99`; `shared/ArtifactForm/ArtifactFormActions.tsx:186-204`.
**Fix:** `FormField` mit `hint`/`error`, `aria-invalid`. `verified: ja`

### F-12 [LOW] `SystemHealthDialog.load()` ohne Cancellation
`AdminDialog/SystemHealthDialog.tsx:114-131` (kein cancelled-Flag/Request-Id), Effekt bei jedem Öffnen.
**Fix:** `cancelled`-Muster/`AbortController`. `verified: ja`

### F-13 [LOW] `StateDialog`: leerer Name → deaktivierter Submit ohne Begründung
`WorkflowEditor/StateDialog.tsx:38`, `:67`.
**Fix:** „erklären statt deaktivieren" (`FormField hint`), wie `GoalFormDialog.tsx:127-129`. `verified: ja`

### F-14 [LOW] ICD-Create-Dialog: Cancel-Button ohne `data-testid`
`IcdView/IcdView.tsx:487-493` vs. Submit `:476`.
**Fix:** `data-testid="create-icd-cancel"`. `verified: ja`

### F-15 [LOW] `role="alert"` auf Container inkl. Retry-Button
`ArchitectureEditors.tsx:309-314`, `NeedsEditors.tsx:284-289`, `TestRunsList.tsx:436-447`.
**Fix:** `role="alert"` auf den Text beschränken. `verified: ja`

### F-16 [LOW] `TransitionDialog`: `allowed_roles` als Freitext ohne Validierungs-Feedback
`WorkflowEditor/TransitionDialog.tsx:163-176`, `:199-203`, `:71-74`.
**Fix:** Token-Chips/Mehrfachauswahl gegen die Rollen-Enum, `aria-invalid`. `verified: ja`

## Gesund (verifiziert)
1. Eine Modal-Primitive, konsequent: alle 34 Call-Sites nutzen `<Dialog>`; `use-focus-trap.ts:172-182` behandelt Escape in der Capture-Phase, respektiert verschachtelte Dialoge, restauriert Fokus mit `<main>`-Fallback und Re-Assert per rAF.
2. Destruktive Aktionen vereinheitlicht: kein `window.confirm`; `ConfirmDialog` als einzige Löschbestätigung; `useRequirementDelete.ts:67-82` schließt nur nach bestätigtem 2xx.
3. Transport-Schicht erzeugt keine Doppel-Submits: `queries/queryClient.ts:45-47` (`mutations: retry: false`), 4xx außer 408/429 nie retried.
4. Listen-Zustände sind die Regel: loading/empty/no-match/error+retry überall; kein `onClick` auf `div`/`span`/`li`/`tr`.
5. Regressionsnetze: `design-system-ratchet.test.ts`, `ui-ratchet.test.ts`, `i18n-parity.test.ts` + per-View-i18n-Tests.

## Top 5 Prioritäten
1. F-01 — `Dialog`-Dismissibility an einer Stelle (`dismissible`), dann 6 Call-Sites migrieren.
2. F-02/F-03/F-04 — `notFound`-Kontrakt für `/architecture/:id`, `/needs/:id`, `/icds/:id` nachziehen.
3. F-06 — `SignatureDialog` auf `FormField`/`useRequiredValidation` heben.
4. F-05 — `InterviewArtifactPane` i18n-fähig machen.
5. F-07/F-11/F-13 — „Erklären statt deaktivieren" und Close-Guards vereinheitlichen.
