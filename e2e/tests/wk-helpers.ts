// =============================================================================
// UI-Helper für Wasserkessel-SysEng-Szenario
// =============================================================================
// Stellt wiederverwendbare UI-Aktionen bereit. Jeder Helper macht eine
// konkrete UI-Interaktion und meldet, wenn die erwarteten UI-Elemente
// fehlen oder das Ergebnis leer ist (das ist Teil des Bug-Findings).
// =============================================================================

import type { Page, Locator } from '@playwright/test';
import { expect } from '@playwright/test';
import { collapseInspector } from '../helpers/inspector';
// #2169: shared "did this write actually succeed?" guard. Plain ESM with its
// own `node --test` suite (helpers/write-response.test.mjs).
import { assertWriteOk } from '../helpers/write-response.mjs';

export const BACKEND_URL = process.env.BACKEND_URL || 'http://localhost:8001';
export const FRONTEND_URL = process.env.FRONTEND_URL || 'http://localhost:5173';

/**
 * Extrahiert eine UUID aus einem `data-testid` Attribut eines Locators.
 * Erwartet ein Attribut der Form `<prefix>-<uuid>`.
 */
async function extractIdFromTestid(locator: Locator, prefix: string): Promise<string> {
  await locator.waitFor({ timeout: 8000 });
  const testId = await locator.getAttribute('data-testid');
  if (!testId || !testId.startsWith(prefix)) {
    throw new Error(`expected data-testid starting with ${prefix}, got: ${testId}`);
  }
  return testId.slice(prefix.length);
}

/**
 * Der Beschreibungs-Editor im gemeinsamen `ArtifactForm` ist ein
 * `markdown_tab_group`-Widget (`MarkdownTabGroup` → `MarkdownPreview`); dessen
 * Eingabefläche trägt selbst keinen `data-testid`, wohl aber das Widget.
 *
 * Issue #947: `page.locator('textarea').first()` war hier ein Blindflug — sobald
 * die Form ein weiteres Textfeld bekommt (rationale, custom fields, weitere
 * Widgets), füllt "das erste Textarea der Seite" stillschweigend das falsche
 * Feld und der Test prüft danach etwas anderes als er behauptet. Der gescopte
 * Locator bleibt stabil, egal wie viele Textfelder dazukommen.
 *
 * #2267: der Markdown-Editor ist ein CodeMirror-`contenteditable`
 * (`.cm-content`), kein `<textarea>` mehr. `fill()` und `press()` funktionieren
 * auf `[contenteditable]`; gelesen wird der Inhalt über `toHaveText`/`.cm-line`.
 */
function descriptionEditor(page: Page): Locator {
  return page.locator(
    '[data-testid="artifact-widget-description_editor"] .cm-content'
  );
}

/**
 * Set the whole text of a CodeMirror markdown editor (#2267).
 *
 * `fill()` on a `contenteditable` is version-sensitive; the project's proven
 * pattern (mermaid editor, waterkettle spec) is select-all + retype.
 * `keyboard.type` maps a `\n` in `text` to Enter.
 */
export async function setMarkdownEditorText(
  page: Page,
  editor: Locator,
  text: string
): Promise<void> {
  await editor.click();
  await page.keyboard.press('Control+a');
  await page.keyboard.press('Delete');
  if (text) await page.keyboard.type(text, { delay: 5 });
}

/**
 * Wählt den Link-Typ im einheitlichen CreateTraceLinkDialog (REQ-005).
 *
 * #318: Das Link-Typ-Feld ist kein natives `<select>` mehr, sondern eine
 * nicht-native Listbox. `selectOption()` greift daher nicht mehr — stattdessen
 * wird der Trigger geöffnet und die passende Option geklickt.
 *
 * Der Options-Katalog lädt asynchron und der Trigger ist bei leerer Liste
 * nicht öffenbar (`canOpen = optionCount > 0`). Deshalb erst auf die Option
 * warten, dann öffnen, dann klicken.
 */
export async function selectTraceLinkTypeViaUI(page: Page, linkType: string): Promise<void> {
  const trigger = page.locator('[data-testid="create-trace-link-type-select"]');
  const option = page.locator(`[data-testid="create-trace-link-type-option-${linkType}"]`);
  await expect(option).toBeAttached();
  await trigger.click();
  await expect(page.locator('[data-testid="create-trace-link-type-listbox"]')).toBeVisible();
  await option.click();
}

/**
 * Erstellt eine Anforderung über die UI. Liefert die ID der neuen Anforderung
 * (aus der URL abgeleitet, in die der Editor nach Create navigiert).
 */
export async function createRequirementViaUI(
  page: Page,
  data: { title: string; description?: string; category?: string }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/requirements`);
  await page.locator('[data-testid="create-req-btn"]').click();
  await page.locator('[data-testid="req-new-title-input"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="req-new-title-input"]').fill(data.title);
  await page.locator('[data-testid="req-new-save-btn"]').click();
  await page.waitForURL(/\/requirements\/[0-9a-f-]+/, { timeout: 12000 });

  const url = page.url();
  const match = url.match(/\/requirements\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /requirements/:id URL, got: ${url}`);
  const id = match[1];

  // #1762 (M1): the requirement detail route mounts the tabbed artifact
  // inspector as a sheet at the 1280 px E2E viewport, and the detail area it
  // covers is `inert` (spec §4.2). Everything below (description, category,
  // change reason, save) lives in that area: without this the clicks are
  // intercepted and `fill()` silently keeps the previous value.
  await page.locator('[data-testid="artifact-field-title"]').waitFor({ timeout: 8000 });
  await collapseInspector(page);

  // Optional: Description/Category im Detail-Editor ergänzen
  if (data.description) {
    const descArea = descriptionEditor(page);
    if (await descArea.count() > 0) {
      await setMarkdownEditorText(page, descArea, data.description);
      await saveRequirementDetail(page, 'E2E: set description');
    }
  }
  if (data.category) {
    // Issue #889: `Requirement.category` is a plain `CharField` with no Django
    // `choices`, so introspection still declares it as free text — but the
    // Requirement adapter now overrides exactly that attribute to the shared
    // `REQ_CATEGORIES` enum, so the editor renders an `EnumSelect` (a
    // `<select>`). `fill()` can never act on a `<select>`: it waits forever for
    // "editable" and fails with "Element is not an <input>, <textarea> or
    // [contenteditable] element". The value must be chosen with `selectOption`,
    // and stays lowercase so it keeps matching the list-filter options.
    // `element_type` below is unaffected: it was not promoted to an enum.
    const categoryControl = page.locator('[data-testid="artifact-field-category"]');
    await expect(categoryControl).toBeEnabled({ timeout: 8000 });
    await categoryControl.selectOption(data.category.toLowerCase());
    await saveRequirementDetail(page, 'E2E: set category');
  }
  return id;
}

/**
 * Speichert den Requirement-Detail-Editor und füllt vorher — falls gerendert —
 * die Change-Reason.
 *
 * Die WK-Szenarien setzen in Phase 0 das `extended`-Preset, dessen Policy jeden
 * PATCH ohne Begründung mit `400 change_reason required by workspace preset
 * policy` ablehnt. Ohne diesen Schritt lief der Save ins Leere: der Request
 * schlug fehl, `waitForLoadState('networkidle')` merkte davon nichts, und die
 * gerade gesetzte Kategorie bzw. Beschreibung war still verworfen.
 *
 * Task 25: RequirementForm's own `change-reason-input`/`save-btn` are gone —
 * the requirement editor now renders through the shared `ArtifactForm`
 * (`artifact-form-change-reason`/`artifact-form-save`). NOTE this is NOT the
 * same as `createArchitectureElementViaUI` above: that helper never opts into
 * `requiresChangeReason` (`ArchitectureArtifactForm` does not pass the prop),
 * so its own `arch-change-reason-input` id (`se-workflow.spec.ts`) matches
 * nothing today and that check silently skips — a pre-existing Task 24 gap,
 * unrelated to and not fixed by this Requirement-form migration.
 */
async function saveRequirementDetail(page: Page, reason: string): Promise<void> {
  // #1762 (M1): at the 1280×720 E2E viewport the tabbed inspector opens as a
  // *sheet* over the detail pane and makes that pane `inert` (WCAG 2.2
  // SC 2.4.11). Inert is not a visual state, so `isVisible()` below stayed
  // true — and `fill()` on the change-reason input then waited out the whole
  // 120 s test timeout ("waiting for element to be visible, enabled and
  // editable") instead of failing on the real cause. Collapse to the rail
  // first; the helper is idempotent and a no-op on wide viewports.
  await collapseInspector(page);
  const reasonInput = page.locator('[data-testid="artifact-form-change-reason"]');
  if (await reasonInput.isVisible({ timeout: 2000 }).catch(() => false)) {
    await reasonInput.fill(reason);
  }

  // #2169: the save used to be fire-and-forget — the click was followed by
  // `networkidle`, which proves nothing about the answer. A PATCH rejected with
  // 429 (the Waterkettle flow exceeds the per-user rate limit) or 400 (change
  // reason policy) was therefore dropped silently: the description/category the
  // caller had just filled in was never persisted and the failure surfaced much
  // later as an unrelated assertion. Wait for the actual PATCH and assert it
  // was accepted, so the failing status is named right here.
  const [response] = await Promise.all([
    page.waitForResponse(
      (r) =>
        r.request().method() === 'PATCH' &&
        /^\/api\/v1\/requirements\/[^/]+\/?$/.test(new URL(r.url()).pathname),
      { timeout: 15000 }
    ),
    page.locator('[data-testid="artifact-form-save"]').click(),
  ]);
  await assertWriteOk(response, 'PATCH', 'saveRequirementDetail');
  await page.waitForLoadState('networkidle');
}

/**
 * Erstellt ein Architektur-Element über die UI.
 */
export async function createArchitectureElementViaUI(
  page: Page,
  data: { title: string; elementType: string; description?: string },
  parentId?: string
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/architecture`);
  if (parentId) {
    // [I5]: a workspace may have at most one root ArchitectureElement — every
    // element after the first must be attached under an existing one via the
    // tree's per-node "Add child" button (arch-tree uses WorkspaceTree,
    // testIdPrefix="arch-tree" — no context menu, plain button click).
    await page.locator(`[data-testid="arch-tree-add-child-${parentId}"]`).click();
  } else {
    await page.locator('[data-testid="create-arch-btn"]').click();
    // "+ New" only opens an inline quick-create form (title input + Save);
    // the full editor only renders after Save navigates to the detail route.
    await page.locator('[data-testid="arch-new-title-input"]').waitFor({ timeout: 8000 });
    await page.locator('[data-testid="arch-new-title-input"]').fill(data.title);
    await page.locator('[data-testid="arch-new-save-btn"]').click();
  }
  await page.waitForURL(/\/architecture\/[0-9a-f-]+/, { timeout: 12000 });

  const url = page.url();
  const match = url.match(/\/architecture\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /architecture/:id URL, got: ${url}`);
  const id = match[1];

  await page.locator('[data-testid="artifact-field-title"]').waitFor({ timeout: 8000 });
  // #1762 (M3): the architecture detail route mounts the same tabbed
  // `InspectorShell` as the requirement route (M1). At the 1280 px E2E
  // viewport it opens as a *sheet* over the detail pane and brackets that pane
  // with `inert` (spec §4.2); everything below (title, element_type,
  // description, save) lives in that pane, so without this the `fill()` calls
  // silently keep their old values and the save click is intercepted.
  // `collapseInspector()` is idempotent and a no-op on wide viewports.
  await collapseInspector(page);
  if (parentId) {
    // "Add Child" creates the element with a default title — set the real one.
    await page.locator('[data-testid="artifact-field-title"]').fill(data.title);
  }
  // REQ-006/D5: artifact-field-element_type is a free-text input, not a
  // <select>, since backend element types are workspace-defined (Task 24:
  // no longer has autocomplete suggestions after the ArtifactForm migration).
  await page.locator('[data-testid="artifact-field-element_type"]').fill(data.elementType);
  if (data.description) {
    const descArea = descriptionEditor(page);
    if (await descArea.count() > 0) {
      await setMarkdownEditorText(page, descArea, data.description);
    }
  }
  await page.locator('[data-testid="artifact-form-save"]').click();
  await page.waitForLoadState('networkidle');
  return id;
}

/**
 * Erstellt einen TraceLink im Requirement-Editor.
 */
export async function createTraceLinkViaUI(
  page: Page,
  sourceReqId: string,
  targetReqId: string,
  linkType: string
): Promise<void> {
  await page.goto(`${FRONTEND_URL}/requirements/${sourceReqId}`);
  await page.locator('[data-testid="artifact-field-title"]').waitFor({ timeout: 12000 });
  // #1762 (M1): the trace-link panel is inside the detail area the inspector's
  // sheet makes `inert` at the 1280 px E2E viewport.
  await collapseInspector(page);
  const panel = page.locator('[data-testid="req-tracelink-panel"]');
  await expect(panel).toBeVisible({ timeout: 8000 });
  // Issue #926: requirements now use the unified CreateTraceLinkDialog
  // (REQ-005) instead of the legacy inline form — same modal as every other
  // artifact type, not a native <select> hidden behind the create button.
  await page.locator('[data-testid="req-tracelink-create-btn"]').click();
  await page.locator('[data-testid="create-trace-link-dialog"]').waitFor({ timeout: 8000 });
  const target = page.locator(`[data-testid="create-trace-link-target-element-${targetReqId}"]`);
  await target.waitFor({ timeout: 10000 });
  await target.click();
  await selectTraceLinkTypeViaUI(page, linkType);
  // #2170: der Klick allein beweist nichts. Ein deaktivierter oder
  // fehlschlagender Submit lässt den Dialog offen, und die bisherige
  // Nachfolge-Assertion prüfte nur den unbedingt gerenderten Panel-Wrapper —
  // der Test war also grün, ohne dass je ein Link entstand. Auf den echten
  // Write warten und ihn gegen genau diese Kante prüfen.
  const writeResponse = page.waitForResponse(
    (response) =>
      response.url().includes('/api/v1/tracelinks/') &&
      response.request().method() === 'POST',
    { timeout: 10000 }
  );
  await page.locator('[data-testid="create-trace-link-submit"]').click();
  const response = await writeResponse;
  await assertWriteOk(response, 'POST', `createTraceLinkViaUI(${linkType})`);
  // ID spaces differ (see queries/requirements.ts `fetchRequirementDetail`,
  // #414): the dialog submits Requirement/Architecture **entity** ids (the ids
  // in the URL and in `*-target-element-<id>`), while the TraceLink response
  // exposes **Artifact** ids. So assert the submitted edge on the request body
  // and only the shape/type on the response — asserting response ids against
  // entity ids would compare two different id spaces.
  const sent = response.request().postDataJSON() as {
    source_id?: string;
    target_id?: string;
    link_type?: string;
  } | null;
  expect(
    sent?.source_id,
    `createTraceLinkViaUI(${linkType}): POST body source_id differs`
  ).toBe(sourceReqId);
  expect(
    sent?.target_id,
    `createTraceLinkViaUI(${linkType}): POST body target_id differs`
  ).toBe(targetReqId);
  expect(
    sent?.link_type,
    `createTraceLinkViaUI(${linkType}): POST body link_type differs`
  ).toBe(linkType);
  const created = (await response.json()) as {
    source_id?: string;
    target_id?: string;
    link_type?: string;
  };
  expect(
    created.link_type,
    `createTraceLinkViaUI(${linkType}): response link_type differs`
  ).toBe(linkType);
  expect(
    created.source_id,
    `createTraceLinkViaUI(${linkType}): response has no source artifact id`
  ).toBeTruthy();
  expect(
    created.target_id,
    `createTraceLinkViaUI(${linkType}): response has no target artifact id`
  ).toBeTruthy();
  expect(
    created.source_id,
    `createTraceLinkViaUI(${linkType}): response endpoints are identical`
  ).not.toBe(created.target_id);
  await page.waitForLoadState('networkidle');
}

/**
 * Erstellt einen TraceLink aus dem Architecture-Editor heraus.
 */
export async function createArchTraceLinkViaUI(
  page: Page,
  sourceArchId: string,
  targetReqId: string,
  linkType: string
): Promise<void> {
  await page.goto(`${FRONTEND_URL}/architecture/${sourceArchId}`);
  await page.locator('[data-testid="artifact-field-title"]').waitFor({ timeout: 12000 });
  // #1762 (M3): the linked-requirements panel and the unified trace-link dialog
  // trigger below live in the detail pane the inspector's sheet covers (and
  // `inert`s) at the 1280 px E2E viewport — collapse to the rail first.
  await collapseInspector(page);
  const panel = page.locator('[data-testid="arch-linked-reqs-panel"]');
  await expect(panel).toBeVisible({ timeout: 8000 });
  // The architecture side uses the unified CreateTraceLinkDialog (REQ-005),
  // not an inline form. With a fixed sourceId (this element), the dialog has
  // no source-select — only a searchable target picker and link-type select.
  await page.locator('[data-testid="trace-link-panel-open-dialog"]').click();
  await page.locator('[data-testid="create-trace-link-dialog"]').waitFor({ timeout: 8000 });
  await page.locator(`[data-testid="create-trace-link-target-element-${targetReqId}"]`).waitFor({ timeout: 8000 });
  await page.locator(`[data-testid="create-trace-link-target-element-${targetReqId}"]`).click();
  await selectTraceLinkTypeViaUI(page, linkType);
  await page.locator('[data-testid="create-trace-link-submit"]').click();
  await page.waitForLoadState('networkidle');
}

/**
 * Erstellt ein Diagramm über die UI und liefert dessen ID zurück.
 *
 * Issue #947: der Helper gab vorher `void` zurück, `ids.diagramIds` blieb damit
 * dauerhaft leer und die Diagramm-Loops in `cleanupViaAPI` waren toter Code —
 * jeder Lauf hinterließ seine Diagramme im Workspace. Die ID kommt aus der
 * Route, auf die das Create-Formular nach dem Save navigiert
 * (`DiagramView.tsx`: `navigate(\`/diagrams/${newId}\`)`), also aus derselben
 * verlässlichen Quelle wie bei `createRequirementViaUI`.
 */
export async function createDiagramViaUI(
  page: Page,
  data: {
    name: string;
    diagramType: 'block' | 'flow' | 'context';
    payloadFormat: 'mermaid' | 'plantuml' | 'json';
    content: string;
    description?: string;
  }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/diagrams`);
  await page.locator('[data-testid="create-diagram-btn"]').click();
  await page.locator('[data-testid="diagram-name-input"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="diagram-name-input"]').fill(data.name);
  await page.locator('[data-testid="diagram-type-select"]').selectOption(data.diagramType);
  await page.locator('[data-testid="diagram-format-select"]').selectOption(data.payloadFormat);
  await page.locator('[data-testid="diagram-source-textarea"]').fill(data.content);
  if (data.description) {
    await page.locator('[data-testid="diagram-description-input"]').fill(data.description);
  }
  await page.locator('[data-testid="diagram-save-btn"]').click();
  await page.waitForURL(/\/diagrams\/[0-9a-f-]+/, { timeout: 12000 });

  const match = page.url().match(/\/diagrams\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /diagrams/:id URL, got: ${page.url()}`);
  await page.waitForLoadState('networkidle');
  return match[1];
}

/**
 * Erstellt ein ICD über die UI und liefert dessen ID zurück.
 *
 * Issue #947: wie {@link createDiagramViaUI} — der Helper gab `void` zurück,
 * wodurch `ids.icdIds` leer blieb und `cleanupViaAPI` kein ICD aufräumte.
 * IcdView navigiert nach dem Create auf `/icds/{id}` (IcdView.tsx:189), die ID
 * steht also in der Route.
 */
export async function createIcdViaUI(
  page: Page,
  data: {
    name: string;
    sourceArchId: string;
    targetArchId: string;
    interfaceType: string;
    contract: string;
    direction?: 'unidirectional' | 'bidirectional';
  }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/icds`);
  await page.locator('[data-testid="create-icd-btn"]').click();
  await page.locator('[data-testid="icd-name-input"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="icd-name-input"]').fill(data.name);
  await page.locator('[data-testid="icd-source-select"]').selectOption(data.sourceArchId);
  await page.locator('[data-testid="icd-target-select"]').selectOption(data.targetArchId);
  if (data.direction) {
    await page.locator('[data-testid="icd-direction-select"]').selectOption(data.direction);
  }
  // icd-interface-type-select is a fixed-enum <select> (provides/requires/
  // event-in/event-out/data/control), not free text.
  await page.locator('[data-testid="icd-interface-type-select"]').selectOption(data.interfaceType);
  await page.locator('[data-testid="icd-contract-textarea"]').fill(data.contract);
  await page.locator('[data-testid="create-icd-submit"]').click();
  await page.waitForURL(/\/icds\/[0-9a-f-]+/, { timeout: 12000 });

  const match = page.url().match(/\/icds\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /icds/:id URL, got: ${page.url()}`);
  await page.waitForLoadState('networkidle');
  return match[1];
}

/**
 * Setzt das Workspace-Preset über die UI.
 */
export async function setWorkspacePresetViaUI(
  page: Page,
  preset: 'minimal' | 'standard' | 'extended'
): Promise<void> {
  await page.goto(`${FRONTEND_URL}/workspace-settings`);
  await page.locator('[data-testid="preset-selector"]').waitFor({ timeout: 10000 });
  await page.locator(`[data-testid="preset-option-${preset}"]`).click();
  await page.waitForLoadState('networkidle');
}

/**
 * Sucht nach Text in der globalen Suche und klickt auf das erste Resultat.
 */
export async function globalSearchAndClick(
  page: Page,
  query: string
): Promise<number> {
  await page.goto(`${FRONTEND_URL}/`);
  await page.locator('[data-testid="global-search"]').click();
  // fill() triggers the 300ms-debounced handleSearchChange
  // (SidebarNavigation.tsx), which then GETs /search/. Wait for that
  // response instead of a fixed delay so the result count below reflects
  // the actually-loaded results.
  const responsePromise = page.waitForResponse(
    (resp) => resp.url().includes('/search/') && resp.request().method() === 'GET'
  );
  await page.locator('[data-testid="global-search"]').fill(query);
  await responsePromise;
  const results = page.locator('[data-testid="global-search-result"]');
  return await results.count();
}

// ---------------------------------------------------------------------------
// Neue UI-Helper für Issues, Risks, ADRs, TestCases, TestRuns, Baselines
// ---------------------------------------------------------------------------

/**
 * Erstellt ein Issue über die UI und liefert die neue ID zurück.
 */
export async function createIssueViaUI(
  page: Page,
  data: { title: string; description?: string; severity?: string; status?: string }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/issues`);
  await page.locator('[data-testid="create-issue-btn"]').click();
  // "+ New" only opens an inline quick-create form (title input + Save);
  // the full editor navigates to /issues/:id afterwards. The detail form's
  // description/severity/status fields have no data-testid, so they can't
  // be set here without further UI-testability changes.
  await page.locator('[data-testid="issue-new-title-input"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="issue-new-title-input"]').fill(data.title);
  await page.locator('[data-testid="issue-new-save-btn"]').click();
  await page.waitForURL(/\/issues\/[0-9a-f-]+/, { timeout: 12000 });

  const url = page.url();
  const match = url.match(/\/issues\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /issues/:id URL, got: ${url}`);
  return match[1];
}

/**
 * Erstellt ein Risk über die UI und liefert die neue ID zurück.
 */
export async function createRiskViaUI(
  page: Page,
  data: { title: string; description?: string; severity?: string; probability?: string; impact?: string }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/risks`);
  await page.locator('[data-testid="create-risk-btn"]').click();
  // Same inline quick-create-form pattern as Issues; detail-view
  // description/severity/probability/impact fields have no data-testid.
  await page.locator('[data-testid="risk-new-title-input"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="risk-new-title-input"]').fill(data.title);
  await page.locator('[data-testid="risk-new-save-btn"]').click();
  await page.waitForURL(/\/risks\/[0-9a-f-]+/, { timeout: 12000 });

  const url = page.url();
  const match = url.match(/\/risks\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /risks/:id URL, got: ${url}`);
  return match[1];
}

/**
 * Erstellt einen ADR über die UI und liefert die neue ID zurück.
 */
export async function createAdrViaUI(
  page: Page,
  data: { title: string; context?: string; decision?: string; status?: string }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/adrs`);
  await page.locator('[data-testid="create-adr-btn"]').click();
  // Same inline quick-create-form pattern as Issues/Risks; detail-view
  // context/decision/status fields have no data-testid.
  await page.locator('[data-testid="adr-new-title-input"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="adr-new-title-input"]').fill(data.title);
  await page.locator('[data-testid="adr-new-save-btn"]').click();
  await page.waitForURL(/\/adrs\/[0-9a-f-]+/, { timeout: 12000 });

  const url = page.url();
  const match = url.match(/\/adrs\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /adrs/:id URL, got: ${url}`);
  return match[1];
}

/**
 * Erstellt einen TestCase über die UI und liefert die neue ID zurück.
 */
export async function createTestCaseViaUI(
  page: Page,
  data: { title: string; description?: string; status?: string; priority?: string }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/testcases`);
  await page.locator('[data-testid="create-tc-btn"]').click();
  // Same inline quick-create-form pattern as Issues/Risks/ADRs; detail-view
  // description/status/priority fields have no data-testid.
  await page.locator('[data-testid="tc-new-title-input"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="tc-new-title-input"]').fill(data.title);
  await page.locator('[data-testid="tc-new-save-btn"]').click();
  await page.waitForURL(/\/testcases\/[0-9a-f-]+/, { timeout: 12000 });

  const url = page.url();
  const match = url.match(/\/testcases\/([0-9a-f-]+)/);
  if (!match) throw new Error(`expected /testcases/:id URL, got: ${url}`);
  return match[1];
}

/**
 * Erstellt einen TestRun über die UI und liefert die neue ID zurück.
 */
export async function createTestRunViaUI(
  page: Page,
  data: { name: string; status?: string }
): Promise<string> {
  await page.goto(`${FRONTEND_URL}/test-runs`);
  await page.locator('[data-testid="testrun-create-btn"]').click();
  await page.locator('[data-testid="testrun-create-form"]').waitFor({ timeout: 8000 });
  await page.locator('[data-testid="testrun-name-input"]').fill(data.name);
  // No status select exists in the create form (TestRunsList.tsx) — a new
  // TestRun is always created server-side with status='in_progress'; use
  // transitionTestRunViaUI afterwards to reach closed/failed.
  await page.locator('[data-testid="testrun-create-submit-btn"]').click();
  // Suche das gerade erstellte Item anhand des Namens (robust gegen alte Runs)
  const item = page.locator('[data-testid^="testrun-item-"]').filter({ hasText: data.name }).first();
  await item.waitFor({ timeout: 8000 });
  return extractIdFromTestid(item, 'testrun-item-');
}

/**
 * Schließt einen TestRun über die UI.
 *
 * GH-690: seit der Backend-Auto-Completion (GH-584, `_recompute_status`)
 * ist ein TestRun bereits terminal (passed/failed/partial), sobald alle
 * Ergebnisse gemeldet wurden — der Close-Button rendert dann gar nicht
 * mehr (`TestRunDetailEditor.tsx`, nur bei `status === "in_progress"`
 * sichtbar). Blindes `waitFor` auf den Button lief daher nach Seed aller
 * Results in ein 8s-Timeout. Der Button wird jetzt nur noch erwartet,
 * wenn er tatsächlich erscheint; ist der Run bereits terminal, wird die
 * manuelle Close-Interaktion übersprungen.
 */
export async function transitionTestRunViaUI(
  page: Page,
  runId: string,
  _fromStatus: string,
  toStatus: string
): Promise<void> {
  await page.goto(`${FRONTEND_URL}/test-runs`);
  const item = page.locator(`[data-testid="testrun-item-${runId}"]`);
  await item.waitFor({ timeout: 8000 });
  await item.click();
  const closeBtn = page.locator('[data-testid="testrun-close-btn"]');
  const alreadyTerminal = !(await closeBtn
    .waitFor({ timeout: 8000, state: 'visible' })
    .then(() => true)
    .catch(() => false));
  if (
    !alreadyTerminal &&
    (toStatus === 'closed' || toStatus === 'failed' || toStatus === 'passed' || toStatus === 'partial')
  ) {
    // Two-step inline confirmation replaced the window.confirm dialog.
    await closeBtn.click();
    await page.locator('[data-testid="testrun-confirm-close-btn"]').click();
    await expect(closeBtn).toHaveCount(0, { timeout: 8000 });
  }
  await page.waitForLoadState('networkidle');
}

/**
 * Creates a baseline via the UI.
 *
 * BUG-03 (SYSTEMAUDIT_2026-08-18 §4): in a realistic, partially-incomplete SE
 * graph (which this bug-finding scenario deliberately builds up in stages),
 * the SE-Auditor gate (GH-490/GH-513) rejects a `project`-scope baseline
 * create with HTTP 400 `SE_AUDITOR_BLOCKED` as soon as individual
 * requirements are still missing `derives-from`/`verifies`/`allocated-to`
 * links — exactly the state this scenario is in between phases. That is
 * intended governance behaviour (BaselinesView shows a waiver panel with a
 * justification field for it), but this helper used to check success via
 * the wrong selector (`tbody tr` — the list is a `<ul><li>`, not a table)
 * and swallowed every failure in a `.catch(() => null)`. A blocked create
 * therefore looked identical to a successful one — the list stayed empty
 * without the test noticing (the real assertion in the calling test file
 * then failed separately, later, with no apparent connection).
 *
 * Fix: after submit, explicitly check for the waiver panel and fail loudly
 * (instead of swallowing) if neither the form closes nor the baseline shows
 * up. The waiver itself is opt-in (`allowGateOverride`) — silently waiving
 * a governance gate on every call would make it impossible to tell "gate
 * passed cleanly" from "gate blocked and we clicked through it" (review
 * finding F-4). Callers that expect a clean pass (no BLOCKER findings) get
 * a hard failure with the blocked rule ids instead; callers that
 * deliberately accept a WIP snapshot must opt in and get the waived rule
 * ids logged so the override is visible in the test log, not silently
 * absorbed.
 */
export async function createBaselineViaUI(
  page: Page,
  data: {
    scope: 'project' | 'document' | 'global';
    artifactId?: string;
    /**
     * Opt-in: if the SE-Auditor gate blocks the plain create, fill in the
     * waiver justification and resubmit (the documented GH-513 admin
     * override path) instead of failing. Defaults to false so a blocked
     * gate is a loud test failure by default, not a silent waiver.
     */
    allowGateOverride?: boolean;
  }
): Promise<void> {
  await page.goto(`${FRONTEND_URL}/baselines`);
  await page.waitForLoadState('networkidle');
  // #1405 R1-04: baseline creation is a visible secondary PageHeader button,
  // not an overflow action — no "..." menu to open first.
  await page.locator('[data-testid="create-baseline-btn"]').click();
  await page.locator('[data-testid="create-baseline-form"]').waitFor({ timeout: 8000 });
  await page.locator(`[data-testid="baseline-scope-${data.scope}"]`).check();
  if (data.scope === 'document' && data.artifactId) {
    await page.locator('[data-testid="baseline-artifact-select"]').selectOption(data.artifactId);
  }
  const submit = page.locator('[data-testid="baseline-submit-btn"]');
  await expect(submit).toBeEnabled({ timeout: 5000 });
  await submit.click();
  await page.waitForLoadState('networkidle');

  // The SE-Auditor gate may have rejected the plain create.
  //
  // `.isVisible()` alone does not poll/wait — it is a single, immediate DOM
  // check — so a plain `if (await panel.isVisible())` can race the React
  // re-render that follows the create response (networkidle only tracks
  // in-flight network requests, not render completion). `.waitFor()` is
  // Playwright's polling primitive; a `false` result here means the panel
  // genuinely never appeared within the window, not that the check ran too
  // early.
  const form = page.locator('[data-testid="create-baseline-form"]');
  const overridePanel = form.locator('[data-testid="baseline-override-panel"]');
  const overrideAppeared = await overridePanel
    .waitFor({ state: 'visible', timeout: 4000 })
    .then(() => true)
    .catch(() => false);

  if (overrideAppeared) {
    // The blocked-findings message (BaselinesView.tsx renders it as
    // role="alert" inside the create form) names every rule id that
    // tripped the gate — surface it in the test log either way, so a
    // blocked gate is never silent, whether or not we're allowed to waive it.
    const blockedMessage = await form.locator('[role="alert"]').first().innerText().catch(() => '(message unavailable)');

    if (!data.allowGateOverride) {
      throw new Error(
        `createBaselineViaUI: SE-Auditor gate blocked the create and allowGateOverride was not set. ` +
          `Blocked findings: ${blockedMessage}`
      );
    }

    // eslint-disable-next-line no-console
    console.log(`[createBaselineViaUI] SE-Auditor gate blocked (waiving via allowGateOverride): ${blockedMessage}`);

    await page
      .locator('[data-testid="baseline-override-reason"]')
      .fill('Bug-finding scenario snapshot; upstream links land in a later phase.');
    const overrideSubmit = page.locator('[data-testid="baseline-override-submit-btn"]');
    await expect(overrideSubmit).toBeEnabled({ timeout: 5000 });
    await overrideSubmit.click();
    await page.waitForLoadState('networkidle');
  }

  // Success indicator: the create form closes (BaselinesView.tsx only calls
  // setShowForm(false) on a successful create — the SE-Auditor-blocked path
  // keeps the form open with createError/gateBlocked set). Fail loudly
  // instead of silently continuing, so a genuine regression surfaces here
  // rather than as an unrelated, delayed assertion failure in the caller.
  await expect(form).toBeHidden({ timeout: 8000 });
}
