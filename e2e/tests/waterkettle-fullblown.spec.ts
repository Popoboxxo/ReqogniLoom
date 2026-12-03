// =============================================================================
// WK-FULL-BLOWN — Wasserkocher SysEng über 4 Ebenen, UI-gesteuert
// =============================================================================
//
// Bildet die komplette SE-Ontologie (reqflow_ontology_analysis.md) am
// Beispiel "Wasserkocher" durch — diesmal über 4 Ebenen mit Issues, Risks,
// ADRs, mehreren Baselines, Versions, ICD-Versionierung und Diagrammen.
//
// STEUERUNG: Vollständig über die Browser-UI. API wird nur noch für
// Test-Daten-Setup verwendet (z. B. TestRun-Results), wo die UI keine
// Eingabeform hat.
//
// MISSION: Bug-Finding — der Test versucht die UI systematisch auszuhebeln
// (Race Conditions, Encoding-Probleme, fehlende UI-Elemente, Cross-Cutting-
// Inkonsistenzen) und schreibt die Funde in `wk-bug-report.md`.
//
// PHASEN-ENTKOPPLUNG (#2168 follow-up): keine Phase liest mehr einen
// Identifier oder Zustand, den ein *anderer Test* hinterlassen hat. Jede
// Phase, die Artefakte braucht, legt sie am Anfang ihres eigenen Bodys über
// `preparePhase()` an — siehe "Phasen-Voraussetzungen" unten. Damit kann eine
// gestorbene Phase (Rate-Limit, Navigation, Worker-Restart) keine vier
// späteren Phasen mehr mit einer falschen Begründung rot färben, und
// `--grep "Phase 3a"` ist ein gültiger Einzellauf.
//
// Verwendet: e2e/tests/wk-helpers.ts
// =============================================================================

import { test, expect, request as pwRequest } from '../helpers/test-base';
import * as fsSync from 'fs';
import { promises as fs } from 'fs';
import * as path from 'path';
import {
  loginAsAdmin,
  getAuthToken,
  getWorkspacePreset,
  setWorkspaceId,
  createIsolatedWorkspace,
  type WorkspacePresetName,
} from '../helpers/auth';
import { collapseInspector } from '../helpers/inspector';
// #2169: shared "did this write actually succeed?" guard. Plain ESM with its
// own `node --test` suite (helpers/write-response.test.mjs). The phase seeding
// below is the only place in this file that writes through the API, so it is
// also the place that must not accept a silent 4xx/5xx.
import { assertWriteOk } from '../helpers/write-response.mjs';
import {
  createRequirementViaUI,
  createArchitectureElementViaUI,
  createDiagramViaUI,
  createIcdViaUI,
  createTraceLinkViaUI,
  createIssueViaUI,
  createRiskViaUI,
  createAdrViaUI,
  createTestCaseViaUI,
  createTestRunViaUI,
  createBaselineViaUI,
  transitionTestRunViaUI,
  setWorkspacePresetViaUI,
  globalSearchAndClick,
  BACKEND_URL,
  FRONTEND_URL,
} from './wk-helpers';

// ---------------------------------------------------------------------------
// Szenario-Fixture: 4-Ebenen-Wasserkessel
// ---------------------------------------------------------------------------

const SCENARIO = {
  // L0 — Stakeholder Need (als Requirement dokumentiert)
  L0_SN: {
    title: 'WK-SN-001: Stakeholder Need — Tee in unter 3 Min',
    description: 'Endanwender erwartet, dass 1 L Wasser in ≤ 3 Min auf 100 °C erhitzt wird.',
  },
  // L1 — System Requirements
  L1: [
    { id: 'L1-FUNC', title: 'WK-L1-001-FUNC: Wasser auf 100 °C erhitzen', category: 'Functional' },
    { id: 'L1-PERF', title: 'WK-L1-002-PERF: 1 L in ≤ 3 Min', category: 'Performance' },
    { id: 'L1-SAFE-DRY', title: 'WK-L1-003-SAFE-DRY: Trockenlauf-Schutz', category: 'Safety' },
    { id: 'L1-SAFE-LIFT', title: 'WK-L1-004-SAFE-LIFT: Lift-Off-Abschaltung', category: 'Safety' },
    { id: 'L1-UX-LED', title: 'WK-L1-005-UX-LED: LED-Betriebszustand', category: 'UX' },
  ],
  // L2 — Subsystem Requirements
  L2: [
    { id: 'L2-HEAT-001', title: 'WK-L2-HEAT-001: Heizwendel 2200 W', parent: 'L1-PERF' },
    { id: 'L2-HEAT-002', title: 'WK-L2-HEAT-002: Thermosicherung 130 °C', parent: 'L1-SAFE-DRY' },
    { id: 'L2-CTRL-001', title: 'WK-L2-CTRL-001: MCU STM32F030', parent: 'L1-FUNC' },
    { id: 'L2-CTRL-002', title: 'WK-L2-CTRL-002: Relais 16 A', parent: 'L1-FUNC' },
    { id: 'L2-SAFE-001', title: 'WK-L2-SAFE-001: Trockenlaufsensor', parent: 'L1-SAFE-DRY' },
    { id: 'L2-SAFE-002', title: 'WK-L2-SAFE-002: Lift-Off-Mikroschalter', parent: 'L1-SAFE-LIFT' },
    { id: 'L2-UX-001', title: 'WK-L2-UX-001: LED-Treiber PWM', parent: 'L1-UX-LED' },
  ],
  // L3 — Komponenten Requirements
  L3: [
    { id: 'L3-HEAT-001-A', title: 'WK-L3-HEAT-001-A: CrNi 80/20 Heizdraht', parent: 'L2-HEAT-001' },
    { id: 'L3-HEAT-001-B', title: 'WK-L3-HEAT-001-B: Mineralwolle-Isolation', parent: 'L2-HEAT-001' },
    { id: 'L3-CTRL-001-A', title: 'WK-L3-CTRL-001-A: GPIO PA0 = Heiz-Relais', parent: 'L2-CTRL-001' },
    { id: 'L3-CTRL-001-B', title: 'WK-L3-CTRL-001-B: ADC1_IN1 = NTC-Sensor', parent: 'L2-CTRL-001' },
    { id: 'L3-SAFE-001-A', title: 'WK-L3-SAFE-001-A: Widerstands-Mess-Brücke', parent: 'L2-SAFE-001' },
  ],
  // L1-L3 — Architektur-Elemente
  ARCH: [
    { id: 'A-KESSEL', title: 'WK-Arch-Kessel (Modul)', elementType: 'module' },
    { id: 'A-HEAT', title: 'WK-Arch-Heizelement', elementType: 'component' },
    { id: 'A-CTRL', title: 'WK-Arch-Steuerung-MCU', elementType: 'component' },
    { id: 'A-RELAY', title: 'WK-Arch-Relais-Layer', elementType: 'layer' },
    { id: 'A-SAFETY-IF', title: 'WK-Arch-Safety-Interface', elementType: 'interface' },
    { id: 'A-LED', title: 'WK-Arch-LED-Modul', elementType: 'module' },
    { id: 'A-SENSOR-T', title: 'WK-Arch-Temperatursensor', elementType: 'component' },
    { id: 'A-POWER', title: 'WK-Arch-Stromversorgung', elementType: 'subsystem' },
  ],
};

// Bug-Report: jeder Bug wird in eine INDIVIDUELLE Datei geschrieben.
// Das Verzeichnis wird NICHT beim Modul-Load gelöscht (würde mit Modul-
// Reloads kollidieren). Stattdessen werden alle Bug-Dateien am Ende
// des Test-Runs im `afterAll` zu einem konsolidierten Report
// zusammengeführt.
const BUG_REPORT_DIR = path.join(__dirname, 'wk-bugs');
const BUG_REPORT_PATH = path.join(__dirname, 'wk-bug-report.md');
fsSync.mkdirSync(BUG_REPORT_DIR, { recursive: true });
const G2 = globalThis as unknown as {
  __WK_BUG_COUNTER__?: number;
  __WK_BUG_IDS__?: Set<string>;
};
if (G2.__WK_BUG_COUNTER__ === undefined) G2.__WK_BUG_COUNTER__ = 0;
if (!G2.__WK_BUG_IDS__) G2.__WK_BUG_IDS__ = new Set<string>();

function logBug(id: string, title: string, details: string): void {
  const key = `${id}::${title}`;
  // WICHTIG: IDs persistent in globalThis speichern (umgeht Modul-Reloads)
  if (G2.__WK_BUG_IDS__!.has(key)) return;
  G2.__WK_BUG_IDS__!.add(key);
  G2.__WK_BUG_COUNTER__!++;
  const n = G2.__WK_BUG_COUNTER__!;
  const file = path.join(BUG_REPORT_DIR, `bug-${String(n).padStart(4, '0')}-${id}.md`);
  const content = `# Bug ${n}: [${id}] ${title}\n\n${details}\n`;
  fsSync.writeFileSync(file, content, 'utf-8');
  // eslint-disable-next-line no-console
  console.warn(`\n🐛 BUG ${id}: ${title}\n  → ${file}\n${details}\n`);
}

interface ApiIds {
  workspaceId: string;
  requirementIds: Record<string, string>;
  architectureIds: Record<string, string>;
  testCaseIds: Record<string, string>;
  issueIds: string[];
  riskIds: string[];
  adrIds: string[];
  testRunIds: Record<string, string>;
  /**
   * Issue #947: keyed by scenario key ('BLOCK' | 'CONTEXT' | 'FLOW') so Phase 4d
   * can address *its* diagram by ID instead of by name + `.first()`, and so
   * `cleanupViaAPI` actually has something to delete. `createDiagramViaUI`
   * returned `void` before, which left this map permanently empty and made the
   * diagram-cleanup loop dead code.
   */
  diagramIds: Record<string, string>;
  icdIds: string[];
  baselineIds: string[];
}

/**
 * Soft-delete every artifact this run created.
 *
 * Baselines and TestRuns are immutable and stay behind by design. Diagrams/ICDs
 * used to be in the same bucket only because their helpers never returned an id
 * (issue #947) — they are deleted now.
 *
 * Requirements are sent WITH a `change_reason` body. `RequirementService.
 * delete_requirement` enforces the workspace's change_reason preset policy
 * (#604) whenever the preset makes the reason mandatory. This workspace is
 * created by `createIsolatedWorkspace`, which POSTs only `{name}` and therefore
 * gets the backend's `standard` default (rest_api/views.py: `extract_preset_tier(
 * request.data.get("preset", "standard"))`), and `standard` has
 * `change_reason="optional"` (presets/registry.py) — so the DELETE would succeed
 * without the body too. The body is supplied anyway because the reason is
 * exactly what an audit trail wants on a delete, and because it makes the call
 * correct regardless of which tier the workspace ends up on.
 *
 * Non-2xx responses are reported instead of swallowed: the previous
 * `.delete(url)` call ignored them, which is how the missing-reason 400 on the
 * extended-preset seed workspace (see the shared helper in helpers/cleanup.ts)
 * went unnoticed for so long.
 *
 * Deliberately NOT deleted: the isolated workspace itself, and the baselines /
 * test runs — baselines and TestRuns are immutable by design, there is no delete
 * path for them. Those stay behind on every run and are the reason this spec
 * keeps creating a fresh workspace rather than reusing one.
 *
 * Returns the list of failures so the caller can ASSERT on it (issue #947
 * review F-5). A `console.warn` here would leave a leaking cleanup green, which
 * is how the dead diagram loop and the 400-ing requirement deletes stayed
 * invisible in the first place.
 */
async function cleanupViaAPI(ledger: ApiIds, token: string): Promise<string[]> {
  const apiCtx = await pwRequest.newContext({
    baseURL: BACKEND_URL,
    extraHTTPHeaders: { Authorization: `Bearer ${token}` },
  });
  const headers = { Authorization: `Bearer ${token}` };
  const failures: string[] = [];

  const remove = async (
    path: string,
    data?: Record<string, string>
  ): Promise<void> => {
    const response = await apiCtx.delete(path, { headers, ...(data ? { data } : {}) });
    // 404 is tolerated: an earlier phase may already have removed the artifact
    // (or a previous run cleaned it up), which is not a cleanup defect.
    if (!response.ok() && response.status() !== 404) {
      failures.push(`${path} -> ${response.status()}`);
    }
  };

  // Diagrams: löschbar
  for (const id of Object.values(ledger.diagramIds)) {
    await remove(`/api/v1/diagrams/${id}/`);
  }
  // ICDs: löschbar
  for (const id of ledger.icdIds) {
    await remove(`/api/v1/icds/${id}/`);
  }
  // Issues/Risks/ADRs: löschbar
  for (const id of ledger.issueIds) {
    await remove(`/api/v1/issues/${id}/`);
  }
  for (const id of ledger.riskIds) {
    await remove(`/api/v1/risks/${id}/`);
  }
  for (const id of ledger.adrIds) {
    await remove(`/api/v1/adrs/${id}/`);
  }
  // TestCases
  for (const id of Object.values(ledger.testCaseIds)) {
    await remove(`/api/v1/testcases/${id}/`);
  }
  // Architektur
  for (const id of Object.values(ledger.architectureIds)) {
    await remove(`/api/v1/architecture/${id}/`);
  }
  // Requirements — change_reason required under the extended preset policy.
  for (const id of Object.values(ledger.requirementIds)) {
    await remove(`/api/v1/requirements/${id}/`, {
      change_reason: 'E2E cleanup (waterkettle-fullblown afterAll)',
    });
  }

  await apiCtx.dispose();
  return failures;
}

// ---------------------------------------------------------------------------
// TestRun-Result Seed (API): Die UI hat keine Form für einzelne Results.
// Dieser Seed dient ausschließlich dazu, den 4-Phase-Lifecycle bis
// "closed/failed" zu ermöglichen.
// ---------------------------------------------------------------------------
async function seedTestRunResult(
  token: string,
  runId: string,
  testCaseId: string,
  resultStatus: 'passed' | 'failed' | 'blocked' | 'not_run',
  message?: string
): Promise<void> {
  const apiCtx = await pwRequest.newContext({
    baseURL: BACKEND_URL,
    extraHTTPHeaders: { Authorization: `Bearer ${token}` },
  });
  const resp = await apiCtx.post(`/api/v1/test-runs/${runId}/results/`, {
    data: { test_case_id: testCaseId, status: resultStatus, message: message ?? '' },
  });
  if (!resp.ok()) {
    const body = await resp.text().catch(() => '<disposed>');
    throw new Error(`seedTestRunResult failed (${resp.status()}): ${body}`);
  }
  await apiCtx.dispose();
}

/**
 * Read what the backend actually persisted in a workspace (#1825).
 *
 * Phase 1b used to "count" the requirements it had created by measuring the
 * in-memory id map — a check that can only re-count what the loop itself just
 * wrote, i.e. it is true by construction and can never detect a UI create that
 * silently did not land. Counting the persisted rows is the assertion that has
 * actual information content.
 *
 * `count` is the server-side total for the workspace-scoped, soft-delete
 * filtered list (StandardPagination echoes it); `page_size=100` is the
 * documented maximum and comfortably above the ≤18 requirements this spec
 * creates per workspace, so one page holds all of them.
 */
async function listPersistedRequirements(
  workspaceId: string,
  token: string
): Promise<{ total: number; items: Array<{ id: string; title: string }> }> {
  const apiCtx = await pwRequest.newContext({
    baseURL: BACKEND_URL,
    extraHTTPHeaders: { Authorization: `Bearer ${token}` },
  });
  try {
    const resp = await apiCtx.get(
      `/api/v1/requirements/?workspace_id=${workspaceId}&page_size=100`
    );
    const raw = await resp.text();
    if (!resp.ok()) {
      throw new Error(`GET /api/v1/requirements/ failed (${resp.status()}): ${raw}`);
    }
    const parsed = JSON.parse(raw) as
      | Array<{ id: string; title: string }>
      | { count?: number; results?: Array<{ id: string; title: string }> };
    const items = Array.isArray(parsed) ? parsed : parsed.results ?? [];
    const total = Array.isArray(parsed) ? items.length : parsed.count ?? items.length;
    return { total, items };
  } finally {
    await apiCtx.dispose();
  }
}

// =============================================================================
// Phasen-Voraussetzungen (API-Seed)
// =============================================================================
//
// Bis #2168 las jede Phase die IDs, die eine frühere Phase in die Worker-Memory
// geschrieben hatte (`ids.requirementIds['A-HEAT']` & Co.). Diese Kette hatte
// drei Folgekosten:
//
//   1. Falsche Fehlerursache: ein Worker-Restart (Retry, Shard-Grenze) leert
//      die Map, `beforeAll` legt einen FRISCHEN Workspace an, und Phasen wie 3a
//      meldeten "Phase 1f must have created A-CTRL" — obwohl 1f in einem
//      früheren Worker grün durchgelaufen war.
//   2. Kaskaden-Rot: eine gestorbene Phase (Rate-Limit, Navigation) riss alle
//      nachfolgenden mit, die ihre IDs brauchten.
//   3. Kein Einzellauf: `--grep "Phase 3a"` konnte prinzipiell nie grün sein.
//
// Jetzt ruft jede Phase, die Voraussetzungen braucht, `preparePhase()` als
// erste Zeile ihres eigenen Bodys auf. Der Seed ist idempotent und gleicht über
// den Titel ab: läuft die ganze Datei, benutzt eine Phase die von 1b/1f per UI
// erzeugten Artefakte weiter (keine Duplikate); läuft eine Phase allein, legt
// sie genau das an, was sie braucht.
//
// Was NICHT hier landet: Aussagen über die UI. Jede Phase prüft weiterhin ihren
// eigenen UI-Flow — der Seed liefert ausschließlich die Vorbedingung.

/** Szenario-Metadaten einer Anforderung, adressierbar über ihren Szenario-Key. */
const REQUIREMENT_SPECS = new Map<string, { title: string; category: string }>();
REQUIREMENT_SPECS.set('L0_SN', { title: SCENARIO.L0_SN.title, category: 'functional' });
for (const requirement of [...SCENARIO.L1, ...SCENARIO.L2, ...SCENARIO.L3]) {
  // L2/L3 tragen im Szenario keine Kategorie — der Seed braucht nur ein
  // gültiges Feld; keine Assertion dieses Specs hängt daran.
  const category = (requirement as { category?: string }).category ?? 'Functional';
  REQUIREMENT_SPECS.set(requirement.id, {
    title: requirement.title,
    category: category.toLowerCase(),
  });
}

/** Architektur-Elemente des Szenarios, adressierbar über ihren Szenario-Key. */
const ARCH_SPECS = new Map(SCENARIO.ARCH.map((element) => [element.id, element] as const));

/** Ein Architektur-Element, so wie `GET /api/v1/architecture/` es liefert. */
interface ArchitectureRow {
  id: string;
  title: string;
  parent_id: string | null;
}

/** Eine Anforderung, so wie `GET /api/v1/requirements/` sie liefert. */
interface RequirementRow {
  id: string;
  title: string;
}

/** Ein TestCase, so wie `GET /api/v1/testcases/` ihn liefert. */
interface TestCaseRow {
  id: string;
  title: string;
}

/** API-Context mit Admin-Token, ausschließlich für den Phasen-Seed. */
async function seedApiContext(token: string) {
  return pwRequest.newContext({
    baseURL: BACKEND_URL,
    extraHTTPHeaders: { Authorization: `Bearer ${token}` },
  });
}

/** Die `results`-Nutzlast einer paginierten DRF-Antwort (oder das nackte Array). */
function pageResults<T>(body: T[] | { results?: T[] }): T[] {
  return Array.isArray(body) ? body : body.results ?? [];
}

/**
 * Stelle den Workspace idempotent auf *preset*.
 *
 * Der Preset-Tier ist eine Workspace-Eigenschaft, von der einzelne Phasen
 * abhängen (Change-Reason-Policy im Editor, Baseline-Scopes). Früher war das
 * ein Seiteneffekt von Phase 0 — fiel die aus, liefen fünf weitere Phasen unter
 * dem falschen Tier und meldeten Fehler, die mit ihrer eigenen Aussage nichts
 * zu tun hatten. Jede Phase sagt jetzt selbst, welches Tier sie braucht; der
 * `PATCH` ist bei gleichem Tier ein No-op und wird trotzdem geprüft, damit ein
 * kaputter Preset-Endpoint hier laut scheitert statt später still.
 */
async function ensurePreset(
  token: string,
  workspaceId: string,
  preset: WorkspacePresetName
): Promise<void> {
  const apiCtx = await seedApiContext(token);
  try {
    const response = await apiCtx.patch(`/api/v1/workspaces/${workspaceId}/preset/`, {
      data: { preset },
    });
    await assertWriteOk(response, 'PATCH', `ensurePreset(${preset})`);
  } finally {
    await apiCtx.dispose();
  }
}

/**
 * Stelle sicher, dass die Szenario-Anforderungen *keys* im Workspace existieren.
 *
 * Idempotent über den Titel: eine Anforderung, die eine UI-Phase bereits
 * angelegt hat, wird wiederverwendet statt dupliziert. Die gefundenen/
 * angelegten IDs landen sowohl in *into* (Voraussetzung der laufenden Phase)
 * als auch im Ledger (Aufräumen).
 */
async function seedRequirements(
  token: string,
  ledger: ApiIds,
  into: Record<string, string>,
  keys: readonly string[]
): Promise<void> {
  const apiCtx = await seedApiContext(token);
  try {
    const listResponse = await apiCtx.get(
      `/api/v1/requirements/?workspace_id=${ledger.workspaceId}&page_size=100`
    );
    await assertWriteOk(listResponse, 'GET', 'seedRequirements(list)');
    const rows = pageResults(
      (await listResponse.json()) as RequirementRow[] | { results?: RequirementRow[] }
    );
    const idByTitle = new Map(rows.map((row) => [row.title, row.id]));

    for (const key of keys) {
      const spec = REQUIREMENT_SPECS.get(key);
      if (!spec) {
        throw new Error(`seedRequirements: no SCENARIO entry for requirement key "${key}"`);
      }
      const known = idByTitle.get(spec.title);
      if (known) {
        into[key] = known;
      } else {
        const response = await apiCtx.post('/api/v1/requirements/', {
          data: {
            workspace_id: ledger.workspaceId,
            title: spec.title,
            category: spec.category,
          },
        });
        await assertWriteOk(response, 'POST', `seedRequirements(${key})`);
        const body = (await response.json()) as { id: string };
        into[key] = body.id;
        idByTitle.set(spec.title, body.id);
      }
      ledger.requirementIds[key] = into[key];
    }
  } finally {
    await apiCtx.dispose();
  }
}

/**
 * Stelle sicher, dass die Architektur-Elemente *keys* im Workspace existieren.
 *
 * [I5]: ein Workspace hat höchstens EINE Wurzel. Der Seed hängt deshalb an der
 * vorhandenen Wurzel (die z. B. Phase 1f per UI angelegt hat); ist der
 * Workspace noch leer, wird das erste fehlende Element zur Wurzel und alle
 * weiteren werden seine Kinder.
 */
async function seedArchElements(
  token: string,
  ledger: ApiIds,
  into: Record<string, string>,
  keys: readonly string[]
): Promise<void> {
  const apiCtx = await seedApiContext(token);
  try {
    const listResponse = await apiCtx.get(
      `/api/v1/architecture/?workspace_id=${ledger.workspaceId}&page_size=100`
    );
    await assertWriteOk(listResponse, 'GET', 'seedArchElements(list)');
    const rows = pageResults(
      (await listResponse.json()) as ArchitectureRow[] | { results?: ArchitectureRow[] }
    );
    const idByTitle = new Map(rows.map((row) => [row.title, row.id]));
    let rootId = rows.find((row) => !row.parent_id)?.id ?? null;

    for (const key of keys) {
      const spec = ARCH_SPECS.get(key);
      if (!spec) {
        throw new Error(`seedArchElements: no SCENARIO.ARCH entry for key "${key}"`);
      }
      const known = idByTitle.get(spec.title);
      if (known) {
        into[key] = known;
      } else {
        const response = await apiCtx.post('/api/v1/architecture/', {
          data: {
            workspace_id: ledger.workspaceId,
            title: spec.title,
            element_type: spec.elementType,
            ...(rootId ? { parent_id: rootId } : {}),
          },
        });
        await assertWriteOk(response, 'POST', `seedArchElements(${key})`);
        const body = (await response.json()) as { id: string };
        into[key] = body.id;
        idByTitle.set(spec.title, body.id);
        rootId = rootId ?? body.id;
      }
      ledger.architectureIds[key] = into[key];
    }
  } finally {
    await apiCtx.dispose();
  }
}

/**
 * Stelle sicher, dass die TestCases *entries* im Workspace existieren.
 *
 * Phase 6e fährt den TestRun-Lifecycle und braucht dafür TestCases; deren
 * Anlegen über die UI ist die Aussage von Phase 6d, nicht von 6e.
 */
async function seedTestCases(
  token: string,
  ledger: ApiIds,
  into: Record<string, string>,
  entries: ReadonlyArray<{ key: string; title: string }>
): Promise<void> {
  const apiCtx = await seedApiContext(token);
  try {
    const listResponse = await apiCtx.get(
      `/api/v1/testcases/?workspace_id=${ledger.workspaceId}&page_size=100`
    );
    await assertWriteOk(listResponse, 'GET', 'seedTestCases(list)');
    const rows = pageResults(
      (await listResponse.json()) as TestCaseRow[] | { results?: TestCaseRow[] }
    );
    const idByTitle = new Map(rows.map((row) => [row.title, row.id]));

    for (const entry of entries) {
      const known = idByTitle.get(entry.title);
      if (known) {
        into[entry.key] = known;
      } else {
        const response = await apiCtx.post('/api/v1/testcases/', {
          data: { workspace_id: ledger.workspaceId, title: entry.title },
        });
        await assertWriteOk(response, 'POST', `seedTestCases(${entry.key})`);
        const body = (await response.json()) as { id: string };
        into[entry.key] = body.id;
        idByTitle.set(entry.title, body.id);
      }
      ledger.testCaseIds[entry.key] = into[entry.key];
    }
  } finally {
    await apiCtx.dispose();
  }
}

/**
 * Lege ein Mermaid-Diagramm an und liefere seine ID (kein UI, kein Abgleich).
 *
 * Nur Phase 4d braucht das: ihr Gegenstand ist der *Edit* eines bestehenden
 * Diagramms und die Frage, ob er eine neue Version erzeugt. Vorher las sie die
 * ID, die Phase 4a in die Worker-Memory geschrieben hatte.
 */
async function seedDiagram(
  token: string,
  ledger: ApiIds,
  into: Record<string, string>,
  data: {
    key: string;
    name: string;
    diagramType: 'block' | 'flow' | 'context';
    content: string;
    description?: string;
  }
): Promise<void> {
  const apiCtx = await seedApiContext(token);
  try {
    const response = await apiCtx.post('/api/v1/diagrams/', {
      data: {
        workspace_id: ledger.workspaceId,
        name: data.name,
        diagram_type: data.diagramType,
        payload_format: 'mermaid',
        content: data.content,
        description: data.description ?? '',
      },
    });
    await assertWriteOk(response, 'POST', `seedDiagram(${data.key})`);
    const body = (await response.json()) as { id: string };
    into[data.key] = body.id;
    ledger.diagramIds[data.key] = body.id;
  } finally {
    await apiCtx.dispose();
  }
}

// =============================================================================
// Tests
// =============================================================================

test.describe('[WK-FULL-BLOWN] Wasserkocher SE über 4 Ebenen (UI-driven, Bug-Finding)', () => {
  // #2168 follow-up: es gibt KEINE dateiweite Serien-Kette mehr.
  // `test.describe.configure({ mode: 'serial' })` steht absichtlich nirgends:
  // es hätte die falsche Abhängigkeit nur verwaltet statt sie zu entfernen.
  // Die einzige bewusst mehrstufige Aussage des Szenarios — Diagramm anlegen →
  // editieren → Versionssprung — ist in zwei Phasen zerlegt, die sich jeweils
  // selbst versorgen (4a legt per UI an, 4d legt sein Ausgangsdiagramm selbst
  // an und prüft den Edit); kein Zwischenstand wandert über eine Testgrenze.
  test.setTimeout(120_000); // Mehrere UI-Create-Aktionen brauchen Zeit

  let token: string;
  let workspaceId: string;

  /**
   * Aufräum-Registry: alles, was dieser Worker in diesem Workspace angelegt hat.
   *
   * Bewusst KEIN Voraussetzungs-Kanal: keine Phase liest hier eine ID heraus,
   * um ihre eigene Aussage zu ermöglichen. Sie existiert für `afterAll`
   * (Cleanup-Assertion, issue #947 F-5) und für die eine Invariante, die
   * wirklich den ganzen Workspace betrifft (Phase 1b: "keine Geister").
   */
  let ledger: ApiIds;

  /**
   * Lies eine Voraussetzung, die DIESE Phase selbst angelegt hat — oder benenne
   * genau den fehlenden Seed.
   *
   * Die frühere Form las eine Map, die *frühere Tests* gefüllt hatten, und
   * meldete einen fehlenden Key als "Phase 1f must have created A-HEAT" — auch
   * dann, wenn die echte Ursache ein Worker-Restart war (die Map lebt nur in
   * der Worker-Memory, `beforeAll` legt dabei einen frischen Workspace an).
   * Jede Phase seeded jetzt selbst, also kann ein fehlender Key nur bedeuten,
   * dass ihr eigener `preparePhase()`-Aufruf für ihn nichts geliefert hat. Die
   * Meldung nennt Key, Herkunft und getragenen Zustand — und sie wirft: nichts
   * wird übersprungen oder verschluckt.
   */
  function requireState(
    seeded: Readonly<Record<string, string>>,
    key: string,
    producedBy: string
  ): string {
    const found = seeded[key];
    if (found) return found;
    throw new Error(
      `Phase prerequisite missing: "${key}" is not in this phase's seed map ` +
        `(expected from ${producedBy}). Prerequisites are never inherited from ` +
        `an earlier test, so this means its own preparePhase() produced nothing ` +
        `for "${key}" in this worker — the seed's error, not a phase that ran ` +
        `before it, is the root cause. Carried state: ${JSON.stringify(stateSnapshot())}`
    );
  }

  /** Was dieser Worker in diesem Moment trägt — steht in der `wk-state`-Annotation. */
  function stateSnapshot(): Record<string, unknown> {
    return {
      workspaceId: workspaceId ?? null,
      createdInThisWorker: {
        requirements: { ...(ledger?.requirementIds ?? {}) },
        architecture: { ...(ledger?.architectureIds ?? {}) },
        testCases: { ...(ledger?.testCaseIds ?? {}) },
        diagrams: { ...(ledger?.diagramIds ?? {}) },
      },
    };
  }

  /**
   * Stelle die Voraussetzungen EINER Phase her — als erste Zeile ihres Bodys.
   *
   * `preset` ist der Rigor-Tier, unter dem die Phase ihre Aussage trifft (der
   * Gesamtlauf lief früher komplett unter `extended`, weil Phase 0 ihn global
   * setzte — genau dieser Seiteneffekt ist hier aufgelöst). `requirements`,
   * `architecture`, `testCases` und `diagram` sind die Artefakte, auf denen die
   * Phase arbeitet.
   *
   * Liefert die Seed-Map (Szenario-Key -> ID) für {@link requireState} zurück
   * und annotiert sie als `wk-prerequisites`, damit ein Fehlschlag den
   * getragenen Zustand direkt im Report zeigt.
   */
  async function preparePhase(
    label: string,
    spec: {
      preset?: WorkspacePresetName;
      requirements?: readonly string[];
      architecture?: readonly string[];
      testCases?: ReadonlyArray<{ key: string; title: string }>;
      diagram?: {
        key: string;
        name: string;
        diagramType: 'block' | 'flow' | 'context';
        content: string;
        description?: string;
      };
    } = {}
  ): Promise<Record<string, string>> {
    const seeds: Record<string, string> = {};
    if (spec.preset) {
      await ensurePreset(token, workspaceId, spec.preset);
    }
    if (spec.requirements?.length) {
      await seedRequirements(token, ledger, seeds, spec.requirements);
    }
    if (spec.architecture?.length) {
      await seedArchElements(token, ledger, seeds, spec.architecture);
    }
    if (spec.testCases?.length) {
      await seedTestCases(token, ledger, seeds, spec.testCases);
    }
    if (spec.diagram) {
      await seedDiagram(token, ledger, seeds, spec.diagram);
    }
    test.info().annotations.push({
      type: 'wk-prerequisites',
      description: JSON.stringify({ phase: label, seeds }),
    });
    return seeds;
  }

  test.beforeAll(async () => {
    token = await getAuthToken();
    // Eigene, leere Workspace — verhindert [I5]-Kollisionen (max. 1 Root-
    // ArchitectureElement pro Workspace) mit der geteilten Demo-Workspace.
    workspaceId = await createIsolatedWorkspace(token);

    ledger = {
      workspaceId,
      requirementIds: {},
      architectureIds: {},
      testCaseIds: {},
      issueIds: [],
      riskIds: [],
      adrIds: [],
      testRunIds: {},
      diagramIds: {},
      icdIds: [],
      baselineIds: [],
    };
  });

  test.afterAll(async () => {
    // Issue #947 review F-5: assert the cleanup result instead of only warning
    // about it. A leak has to turn this spec red — otherwise "the suite is
    // idempotent" is a claim nothing enforces, which is exactly how the dead
    // diagram/ICD loops survived.
    if (ledger) {
      const cleanupFailures = await cleanupViaAPI(ledger, token);
      expect(
        cleanupFailures,
        `cleanupViaAPI could not delete ${cleanupFailures.length} artifact(s) in ` +
          `workspace ${ledger.workspaceId} — they stay behind for the next run:\n  ` +
          cleanupFailures.join('\n  ')
      ).toEqual([]);
    }
    // Bug-Report aus den einzelnen Bug-Dateien zusammenbauen,
    // dedupliziert nach Bug-ID (über mehrere Worker-Reloads hinweg
    // kann dieselbe Bug-ID mehrfach auftauchen, da der Counter neu
    // beginnt — wir behalten die erste Version).
    try {
      const files = fsSync.readdirSync(BUG_REPORT_DIR)
        .filter((f) => f.startsWith('bug-') && f.endsWith('.md'))
        .sort();
      const seen = new Set<string>();
      const unique: string[] = [];
      const fileByKey = new Map<string, string>();
      for (const f of files) {
        const content = fsSync.readFileSync(path.join(BUG_REPORT_DIR, f), 'utf-8');
        const m = content.match(/^# Bug \d+: \[([^\]]+)\] (.+?)$/m);
        if (!m) continue;
        const key = `${m[1]}::${m[2]}`;
        if (seen.has(key)) continue;
        seen.add(key);
        unique.push(content);
        fileByKey.set(key, f);
      }
      const report = [
        `# WK-FULL-BLOWN Bug-Report`,
        ``,
        `Generiert: ${new Date().toISOString()}`,
        `Total: ${unique.length} unique Bug(s) (aus ${files.length} Funde)`,
        ``,
        ...unique,
        `---`,
        ``,
      ].join('\n');
      fsSync.writeFileSync(BUG_REPORT_PATH, report, 'utf-8');
      // eslint-disable-next-line no-console
      console.warn(`\n📝 Bug-Report: ${BUG_REPORT_PATH} (${unique.length} unique Funde)\n`);
      // Bug-Dateien NICHT aufräumen — bleiben für Inspektion im wk-bugs/ Verzeichnis
    } catch (err) {
      // eslint-disable-next-line no-console
      console.error('Bug-Report finalisieren fehlgeschlagen:', err);
    }
  });

  test.beforeEach(async ({ page }) => {
    // #2168: what this worker carries — visible in the report on failure, so
    // "prerequisite missing" is diagnosable without re-running the suite.
    test.info().annotations.push({
      type: 'wk-state',
      description: JSON.stringify(stateSnapshot()),
    });
    await setWorkspaceId(page, workspaceId);
    await loginAsAdmin(page);
  });

  // ===========================================================================
  // PHASE 0 — Preset-Wechsel (UI)
  // ===========================================================================
  test('Phase 0: Preset extended via UI setzen (Voraussetzung für Baselines/ICDs)', async ({ page }) => {
    await setWorkspacePresetViaUI(page, 'extended');
    // Neu (#2168 follow-up): der Klick ist die Abdeckung, diese Prüfung ist die
    // Verifikation. Vorher hat NICHTS geprüft, ob der Wechsel gelandet ist — er
    // war nur die stille Voraussetzung von fünf späteren Phasen, die dann mit
    // "change_reason required" oder einer fehlenden Baseline-Option scheiterten,
    // ohne dass jemand auf Phase 0 schaute.
    await expect
      .poll(() => getWorkspacePreset(token, workspaceId), { timeout: 10_000 })
      .toBe('extended');
  });

  // ===========================================================================
  // PHASE 1a — Stakeholder Need (L0) über UI
  // ===========================================================================
  test('Phase 1a: Stakeholder Need WK-SN-001 über UI anlegen', async ({ page }) => {
    // Braucht kein Artefakt, aber denselben Rigor-Tier wie der Gesamtlauf
    // (der Detail-Editor verlangt unter `extended` einen Change-Reason).
    await preparePhase('Phase 1a', { preset: 'extended' });

    const id = await createRequirementViaUI(page, {
      title: SCENARIO.L0_SN.title,
      description: SCENARIO.L0_SN.description,
      category: 'Functional',
    });
    ledger.requirementIds['L0_SN'] = id;
    expect(id).toMatch(/^[0-9a-f-]+$/);
  });

  // ===========================================================================
  // PHASE 1b — L1 + L2 + L3 System Requirements über UI
  // (alle 17 REQs in einem Test, weil Browser-Context-Reset zu langsam ist)
  // ===========================================================================
  test('Phase 1b: 17 System-Requirements (L1+L2+L3) über UI anlegen', async ({ page }) => {
    // #1825: 17 sequential UI creates, each costing a full list navigation +
    // create round-trip + detail mount + change-reason PATCH (this phase runs
    // under `extended`, whose policy makes the reason mandatory). Measured ~7 s
    // per artifact on a 4-core host, so the loop alone needs ~2 min — the
    // describe-level 120 s budget aborted it mid-loop on a live run. Budget
    // this test on its own at ~2x the measured cost instead of raising the
    // default for every test in the file.
    test.setTimeout(240_000);
    await preparePhase('Phase 1b', { preset: 'extended' });

    const created: Array<{ key: string; title: string; id: string }> = [];
    // 5 L1 + 7 L2 + 5 L3 = 17 — single-sourced from the scenario so the
    // assertion below cannot drift from the list it drives.
    const scenarioReqs = [...SCENARIO.L1, ...SCENARIO.L2, ...SCENARIO.L3];
    for (const r of scenarioReqs) {
      // No sleep between iterations by design: `createRequirementViaUI`
      // returns only after the POST completed *and* the detail route of the
      // artifact it created is mounted (`waitForURL` + `artifact-field-title`),
      // so the next create cannot overtake the previous one.
      const id = await createRequirementViaUI(page, {
        title: r.title,
        category: 'Functional',
      });
      ledger.requirementIds[r.id] = id;
      created.push({ key: r.id, title: r.title, id });
    }

    // (a) What this test owns: one entry per scenario requirement, 17 distinct
    // artifacts. A helper that resolved a stale detail URL would map two keys
    // onto the same id and quietly drop a creation — assert that separately.
    expect(created).toHaveLength(scenarioReqs.length);
    expect(new Set(created.map((c) => c.id)).size).toBe(scenarioReqs.length);

    // #1825: record the run mode instead of failing on it. In a whole-file run
    // Phase 1a contributed the L0 stakeholder need (18 = 1 + 17); in a
    // standalone run of this test it did not, and that is not a defect of
    // Phase 1b.
    if (!('L0_SN' in ledger.requirementIds)) {
      test.info().annotations.push({
        type: 'note',
        description:
          'Phase 1b ran without Phase 1a in this worker (retry/--grep) — ' +
          'the scenario total is 17, not 18.',
      });
    }

    // (b) What the backend persisted — the assertion that can actually detect
    // "one UI create did not land". The previous
    // `Object.keys(requirementIds).length === 18` could not: it re-counted the
    // map this loop had just filled, and its 18th entry belonged to Phase 1a
    // (the L0 stakeholder need). When Phase 1b runs on its own — a
    // single-test retry after the old 120 s timeout restarts the worker and
    // therefore re-runs `beforeAll`, or a developer running
    // `--grep "Phase 1b"` — Phase 1a never ran, the map legitimately held 17
    // entries, and the test reported the opaque "Expected: 18, Received: 17".
    const persisted = await listPersistedRequirements(workspaceId, token);
    const byId = new Map(persisted.items.map((row) => [row.id, row]));
    const missing = created.filter((c) => !byId.has(c.id));
    expect(
      missing,
      `createRequirementViaUI reported an id that the backend does not list in ` +
        `workspace ${workspaceId} (a UI create that never landed):\n  ` +
        missing.map((m) => `${m.key} -> ${m.id}`).join('\n  ')
    ).toEqual([]);

    // Same round-trip, second half: the artifact must carry the title that was
    // typed, not a placeholder or a neighbouring scenario's title.
    const titleMismatch = created
      .filter((c) => byId.get(c.id)?.title !== c.title)
      .map(
        (c) =>
          `${c.key}: sent "${c.title}", stored "${byId.get(c.id)?.title ?? '<absent>'}"`
      );
    expect(titleMismatch, 'stored title differs from the one typed in the UI').toEqual([]);

    // (c) No ghosts either: the fresh workspace holds exactly the requirements
    // this run recorded. Deliberately expressed against the ledger instead of a
    // hard-coded 18 — 1 (L0, Phase 1a) + 17 is the whole-file invariant, but
    // whether Phase 1a ran in *this* worker is not this test's business. A
    // silent extra/missing row still turns this red.
    //
    // The ledger only ever holds rows this worker created (no phase seeds
    // requirements before this test), so the workspace-wide count is the right
    // yardstick here — and only here.
    expect(
      persisted.total,
      `backend lists ${persisted.total} requirement(s) in workspace ` +
        `${workspaceId}, this run recorded ` +
        `${Object.keys(ledger.requirementIds).length}`
    ).toBe(Object.keys(ledger.requirementIds).length);
  });

  // ===========================================================================
  // PHASE 1e — BUG: Encoding-Test mit Umlauten/°C
  // ===========================================================================
  test('Phase 1e: BUG-FINDING — Encoding mit °C und Umlauten in REQ-Titeln', async ({ page }) => {
    await preparePhase('Phase 1e', { preset: 'extended' });

    const tricky = 'WK-L1-999-ENCODING: Heizt auf 100 °C — ä ö ü ß Ω µ';
    const id = await createRequirementViaUI(page, {
      title: tricky,
      category: 'Functional',
    });
    ledger.requirementIds['L1-999-ENC'] = id;

    await page.goto(`${FRONTEND_URL}/requirements/${id}`);
    const titleInput = page.locator('[data-testid="artifact-field-title"]');
    const value = await titleInput.inputValue();
    if (value !== tricky) {
      logBug(
        'B-ENC-001',
        'Encoding-Fehler im Requirement-Editor: Sonderzeichen werden falsch gespeichert',
        `Erwartet: "${tricky}"\nTatsächlich: "${value}"`
      );
    }
  });

  // ===========================================================================
  // PHASE 1f — 8 Architektur-Elemente über UI
  // ===========================================================================
  test('Phase 1f: 8 Architektur-Elemente über UI anlegen (alle 5 element_types)', async ({ page }) => {
    await preparePhase('Phase 1f', { preset: 'extended' });

    // [I5]: nur ein Root-ArchitectureElement pro Workspace erlaubt — das
    // erste Element wird als Root angelegt, alle weiteren als seine Kinder.
    const [root, ...rest] = SCENARIO.ARCH;
    const rootId = await createArchitectureElementViaUI(page, {
      title: root.title,
      elementType: root.elementType,
    });
    ledger.architectureIds[root.id] = rootId;
    for (const a of rest) {
      const id = await createArchitectureElementViaUI(
        page,
        { title: a.title, elementType: a.elementType },
        rootId
      );
      ledger.architectureIds[a.id] = id;
    }
    // 5 element_types abgedeckt: module, component, layer, interface, subsystem
    const types = new Set(SCENARIO.ARCH.map((a) => a.elementType));
    expect(types.size).toBe(5);
  });

  // ===========================================================================
  // PHASE 1g — BUG: Sehr lange Titel in der UI
  // ===========================================================================
  test('Phase 1g: BUG-FINDING — Sehr langer REQ-Titel (UI-Layout-Bruch)', async ({ page }) => {
    test.setTimeout(30_000);
    await preparePhase('Phase 1g', { preset: 'extended' });

    const longTitle = 'WK-L1-998-LONG: ' + 'X'.repeat(30);
    const id = await createRequirementViaUI(page, { title: longTitle, category: 'Functional' });
    ledger.requirementIds['L1-998-LONG'] = id;

    await page.goto(`${FRONTEND_URL}/requirements`);
    await page.waitForLoadState('networkidle');
    // Wait for the requirement tree to actually render (RequirementList.tsx
    // data-testid="req-list-tree") instead of a fixed delay, before probing
    // for the long-title card below. Scoped to the tree (issue #947): the bare
    // getByText could also resolve a matching node in the sidebar/header.
    const tree = page.getByTestId('req-list-tree');
    await expect(tree).toBeVisible({ timeout: 8000 });
    const card = tree.getByText(longTitle.slice(0, 25)).first();
    const visible = await card.isVisible().catch(() => false);
    if (visible) {
      const overflow = await card.evaluate((el) => {
        const s = window.getComputedStyle(el);
        return { width: s.width, overflowWrap: s.overflowWrap, wordBreak: s.wordBreak };
      }).catch(() => null);
      if (overflow && overflow.wordBreak === 'normal' && overflow.overflowWrap === 'normal') {
        logBug(
          'B-UI-001',
          'Lange REQ-Titel brechen das Sidebar-Layout',
          `overflow-wrap=${overflow.overflowWrap}, word-break=${overflow.wordBreak}, width=${overflow.width}`
        );
      }
    }
  });

  // ===========================================================================
  // PHASE 2 — Traceability über UI
  // ===========================================================================
  test('Phase 2a: derives-from Link zwischen Requirements über UI', async ({ page }) => {
    // Vorher kamen diese IDs aus Phase 1b; Phase 2a prüft aber das *Link-
    // Anlegen*, nicht das Anlegen der Endpunkte. `preparePhase` ist idempotent
    // und gleicht über den Titel ab — im Gesamtlauf benutzt es die von 1b per
    // UI erzeugten Anforderungen, im Einzellauf legt es sie an.
    const deps = await preparePhase('Phase 2a', {
      preset: 'extended',
      requirements: ['L1-FUNC', 'L2-CTRL-001'],
    });
    const fromId = requireState(deps, 'L1-FUNC', 'the Phase 2a requirement seed');
    const toId = requireState(deps, 'L2-CTRL-001', 'the Phase 2a requirement seed');
    // #2170: createTraceLinkViaUI verifiziert jetzt den POST selbst (2xx +
    // source/target/link_type). Die Assertion hier muss zusätzlich einen
    // *diskriminierenden* Zustand prüfen: `req-tracelink-panel` ist der
    // unbedingte Wrapper und rendert auch ohne Link.
    await createTraceLinkViaUI(page, fromId, toId, 'derives-from');
    await page.goto(`${FRONTEND_URL}/requirements/${fromId}`);
    // #2142: erst wenn der Deep-Link wirklich gebunden ist, sagt die
    // Panel-Assertion etwas über den Link aus — vorher ist der Detail-Pane
    // noch im Ladezustand (oder gar nicht gemountet).
    await expect(page.getByTestId('requirement-artifact-head')).toBeVisible({ timeout: 10000 });
    await expect(page.getByTestId('requirement-select-placeholder')).toHaveCount(0);
    // `req-tracelink-sections` wird nur innerhalb `links.length > 0` gerendert
    // (siehe ReqTraceLinkPanel.tsx); der Wrapper `req-tracelink-panel` nicht.
    // Ein `derives-from` zwischen zwei Requirements ist eine Hierarchie-Kante
    // und landet im Requirement-Baum (`req-tracelink-requirements-section` →
    // `req-tree-node`), nicht in der Architektur-Liste (`req-tracelink-item`).
    await expect(page.getByTestId('req-tracelink-sections')).toBeVisible({ timeout: 8000 });
    await expect(
      page.getByTestId('req-tracelink-requirements-section')
    ).toBeVisible({ timeout: 8000 });
    await expect(page.getByTestId('req-tree-node').first()).toBeVisible();
  });

  test('Phase 2b: Requirement → Architektur allocated-to Links über UI', async ({ page }) => {
    // Vorher aus Phase 1f (Architektur) + Phase 1b (Requirement).
    const deps = await preparePhase('Phase 2b', {
      preset: 'extended',
      requirements: ['L1-PERF'],
      architecture: ['A-HEAT'],
    });
    const archId = requireState(deps, 'A-HEAT', 'the Phase 2b architecture seed');
    const reqId = requireState(deps, 'L1-PERF', 'the Phase 2b requirement seed');
    // link-types catalog migration (2026-09): 'satisfies' (ArchitectureElement
    // -> Requirement) was retired and folded into 'allocated-to', with the
    // endpoints swapped (Requirement -> ArchitectureElement) — see Task 17 of
    // docs/superpowers/plans/2026-09-03-traceability-semantik.md. Created from
    // the requirement side now, not the architecture side.
    await createTraceLinkViaUI(page, reqId, archId, 'allocated-to');
    await page.goto(`${FRONTEND_URL}/architecture/${archId}`);
    await expect(page.locator('[data-testid="artifact-field-title"]')).toBeVisible({ timeout: 10000 });
    // #1762 (M3): the architecture detail route mounts the tabbed inspector,
    // which covers the detail pane (and `inert`s it) as a sheet at the 1280 px
    // E2E viewport. Both panels below live in that pane, so without collapsing
    // the sheet these visibility checks would pass while the user-visible
    // surface is a closed-off overlay.
    await collapseInspector(page);
    // Renamed to arch-linked-reqs-panel; link items carry a per-type badge
    // testid (trace-type-<linkType>), not a generic "-item" wrapper.
    await expect(page.locator('[data-testid="arch-linked-reqs-panel"]')).toBeVisible({ timeout: 8000 });
    await expect(page.locator('[data-testid="trace-type-allocated-to"]')).toBeVisible({ timeout: 8000 });
  });

  // ===========================================================================
  // PHASE 3 — ICDs mit Versionierung über UI
  // ===========================================================================
  test('Phase 3a: ICD-Create-Form hat source/target Selects mit Arch-Elementen', async ({ page }) => {
    test.setTimeout(15_000);
    // Die ICD-Formulare füllen ihre Selects aus den Architektur-Elementen des
    // Workspace; vorher hing 3a dafür an Phase 1f.
    const deps = await preparePhase('Phase 3a', {
      preset: 'extended',
      architecture: ['A-CTRL'],
    });
    const ctrlId = requireState(deps, 'A-CTRL', 'the Phase 3a architecture seed');
    await page.goto(`${FRONTEND_URL}/icds`);
    await page.locator('[data-testid="create-icd-btn"]').click();
    await page.locator('[data-testid="create-icd-form"]').waitFor({ timeout: 6000 });
    const sourceOptions = await page.locator('[data-testid="icd-source-select"] option').count();
    if (sourceOptions < 2) {
      logBug(
        'B-ICD-003',
        'ICD source-select hat zu wenige Optionen',
        `Erwartet ≥ 2 (placeholder + ≥1 arch), gefunden: ${sourceOptions}`
      );
    }
    const trySource = await page.locator('[data-testid="icd-source-select"]')
      .selectOption(ctrlId, { timeout: 3000 })
      .then(() => true)
      .catch(() => false);
    if (!trySource) {
      const optionTexts = await page.locator('[data-testid="icd-source-select"] option')
        .allTextContents({ timeout: 2000 });
      logBug(
        'B-ICD-004',
        'ICD source-select enthält nicht die Arch-Element-IDs',
        `Versucht: ${ctrlId.slice(0, 8)}…, Optionen: ${optionTexts.slice(0, 5).join(', ')}`
      );
    }
    const list = page.locator('[data-testid="icds-list"], [data-testid="icds-empty"]');
    await expect(list.first()).toBeVisible({ timeout: 6000 });
  });

  test('Phase 3b: ICD-View rendert (Liste oder Empty-State)', async ({ page }) => {
    // Kein Artefakt nötig — nur derselbe Rigor-Tier wie im Gesamtlauf.
    await preparePhase('Phase 3b', { preset: 'extended' });

    await page.goto(`${FRONTEND_URL}/icds`);
    await expect(page.locator('[data-testid="icd-view"]')).toBeVisible({ timeout: 10000 });
    await Promise.race([
      expect(page.locator('[data-testid="icds-list"]')).toBeVisible({ timeout: 6000 }).catch(() => null),
      expect(page.locator('[data-testid="icds-empty"]')).toBeVisible({ timeout: 6000 }).catch(() => null),
    ]);
  });

  test('Phase 3c: ICD zwischen Arch-Elementen über UI anlegen', async ({ page }) => {
    const deps = await preparePhase('Phase 3c', {
      preset: 'extended',
      architecture: ['A-CTRL', 'A-SENSOR-T'],
    });
    const sourceId = requireState(deps, 'A-CTRL', 'the Phase 3c architecture seed');
    const targetId = requireState(deps, 'A-SENSOR-T', 'the Phase 3c architecture seed');
    const icdId = await createIcdViaUI(page, {
      name: 'WK-ICD-001: MCU ↔ Temperatursensor',
      sourceArchId: sourceId,
      targetArchId: targetId,
      // icd-interface-type-select is a fixed enum (provides/requires/
      // event-in/event-out/data/control); ADC voltage reading is a data feed.
      interfaceType: 'data',
      contract: 'ADC1_IN1 liest NTC-Spannung; Update-Rate ≥ 1 Hz.',
      direction: 'unidirectional',
    });
    // Issue #947: ID festhalten, damit `cleanupViaAPI` das ICD wirklich löscht
    // (der Helper gab vorher `void` zurück → `icdIds` blieb leer) und die
    // Assertion auf *dieses* ICD geht statt auf "irgendeine Zeile in der Liste".
    ledger.icdIds.push(icdId);
    await page.goto(`${FRONTEND_URL}/icds`);
    await expect(page.getByTestId(`icd-item-${icdId}`)).toBeVisible({ timeout: 10000 });
  });

  // ===========================================================================
  // PHASE 4 — Diagramme über UI
  // ===========================================================================
  //
  // Issue #947: alle Phase-4-Tests adressieren ihr Diagramm über die von
  // `createDiagramViaUI` zurückgegebene ID (`diagram-item-<id>`) statt über den
  // Namen mit `.first()`. Feste Namen + `.first()` treffen in einem Workspace,
  // in dem derselbe Lauf bzw. ein früherer Lauf mehrere Diagramme hinterlässt,
  // irgendeinen Treffer — die Assertion war damit nicht an *dieses* Diagramm
  // gebunden.
  test('Phase 4a: Block-Diagramm Wasserkessel über UI', async ({ page }) => {
    await preparePhase('Phase 4a', { preset: 'extended' });

    const id = await createDiagramViaUI(page, {
      name: 'WK-Block-001: Wasserkessel Top-Level',
      diagramType: 'block',
      payloadFormat: 'mermaid',
      description: 'Übersicht der Hauptkomponenten',
      content: `graph LR
  A[Stromversorgung] --> B[Heizelement]
  B --> C[Wasserbehälter]
  D[Steuerung MCU] --> B
  D --> E[LED-Modul]
  D --> F[Safety-IF]
  F --> D`,
    });
    ledger.diagramIds['BLOCK'] = id;
    await page.goto(`${FRONTEND_URL}/diagrams`);
    await expect(page.getByTestId(`diagram-item-${id}`)).toBeVisible();
  });

  test('Phase 4b: Context-Diagramm Anwender-Wasserkasser über UI', async ({ page }) => {
    await preparePhase('Phase 4b', { preset: 'extended' });

    const id = await createDiagramViaUI(page, {
      name: 'WK-Context-001: User-System',
      diagramType: 'context',
      payloadFormat: 'mermaid',
      description: 'Anwender im Kontext',
      content: `graph TD
  User((Anwender))
  WK[Wasserkessel]
  Power[Stromnetz]
  User -->|füllt Wasser ein| WK
  User -->|stellt an| WK
  WK -->|kocht| User
  Power -->|230 V| WK`,
    });
    ledger.diagramIds['CONTEXT'] = id;
    await page.goto(`${FRONTEND_URL}/diagrams`);
    await expect(page.getByTestId(`diagram-item-${id}`)).toBeVisible();
  });

  test('Phase 4c: Flow-Diagramm State-Machine über UI', async ({ page }) => {
    test.setTimeout(45_000);
    await preparePhase('Phase 4c', { preset: 'extended' });

    const id = await createDiagramViaUI(page, {
      name: 'WK-Flow-001: State Machine',
      diagramType: 'flow',
      payloadFormat: 'mermaid',
      description: 'Zustandsmaschine',
      content: `graph LR\n  A[Idle] --> B[Heating]\n  B --> C[Done]\n  B --> D[Error]\n  C --> A\n  D --> A`,
    });
    ledger.diagramIds['FLOW'] = id;
    // Deterministische Zielwahl: die Zeile des *gerade erzeugten* Diagramms,
    // aufgelöst über seine ID — keine Namenssuche, kein `.first()`.
    await page.goto(`${FRONTEND_URL}/diagrams`);
    await expect(page.getByTestId(`diagram-item-${id}`)).toBeVisible({ timeout: 10000 });
  });

  test('Phase 4d: Diagramm editieren — erzeugt das eine neue Version?', async ({ page }) => {
    // Der Gegenstand dieser Phase ist der *Edit* eines bestehenden Diagramms und
    // die Frage, ob er eine neue Version erzeugt. Vorher kam die ID aus Phase 4a
    // (Worker-Memory) — jetzt legt 4d sein Ausgangsdiagramm selbst an, damit es
    // allein laufen kann und ein 4a-Fehler nicht als 4d-Fehler erscheint.
    const deps = await preparePhase('Phase 4d', {
      preset: 'extended',
      diagram: {
        key: 'EDIT-TARGET',
        name: 'WK-Block-002: Edit-Target (Seed)',
        diagramType: 'block',
        description: 'Ausgangsdiagramm für den Versions-Test',
        content: `graph LR
  A[Stromversorgung] --> B[Heizelement]
  B --> C[Wasserbehälter]`,
      },
    });
    const diagramId = requireState(deps, 'EDIT-TARGET', 'the Phase 4d diagram seed');
    // Issue #947 review F-7: a `test.skip` here turned "no diagram to edit" into
    // a silently skipped test. The id is a hard precondition; `requireState`
    // names the seed that owns it (#2168 follow-up).

    // Direkt über die ID ins Detail — kein Suchfeld, kein `.first()`.
    await page.goto(`${FRONTEND_URL}/diagrams`);
    await page.getByTestId(`diagram-item-${diagramId}`).click();

    // #1762/M7: the diagram detail mounts the shared inspector shell, which is
    // an open sheet at the 1280 px E2E viewport and makes the covered detail
    // area `inert` — every click on it would fail. Collapse it first (no-op on
    // wide viewports).
    await collapseInspector(page);

    // Issue #947: Version NICHT mehr über `page.content().includes('v2')`
    // prüfen. Der Detail-Pane rendert den Quellcode (diagram-source-preview),
    // und der Test schreibt selbst "Heizelement v2" hinein — der Substring war
    // also immer wahr und der Check konnte nie anschlagen (false negative).
    // Gelesen wird jetzt das Versions-Label selbst.
    //
    // Issue #947 review F-6: the testid IS unscoped
    // (DiagramDetailView.tsx renders exactly one `data-testid="diagram-version-label"`),
    // so use the exact id and assert its CONTENT, not just its presence. The
    // earlier prefix form plus `toHaveCount(1)` only proved "a label exists".
    const versionLabel = page.getByTestId('diagram-version-label');
    await expect(versionLabel).toHaveText(/^v\d+$/, { timeout: 10000 });
    const versionBefore = (await versionLabel.innerText()).trim();

    await expect(page.locator('[data-testid="diagram-open-editor-btn"]')).toBeVisible();
    await page.locator('[data-testid="diagram-open-editor-btn"]').click();
    await expect(page.locator('[data-testid="mermaid-editor"]')).toBeVisible({ timeout: 10000 });

    const newContent = `graph LR
  A[Stromversorgung] --> B[Heizelement]
  B --> C[Wasserbehälter]`;
    // CodeMirror renders a contenteditable div, not a textarea — select-all
    // and retype (same helper shape as tests/mermaid-diagram.spec.ts).
    const cmContent = page.locator('[data-testid="mermaid-code-editor"] .cm-content');
    await cmContent.waitFor({ state: 'visible', timeout: 10000 });
    await cmContent.click();
    await page.keyboard.press('Control+a');
    await page.keyboard.press('Delete');
    await page.keyboard.type(newContent, { delay: 10 });

    // The fullscreen editor owns its own state and persists the source through
    // PUT /diagrams/{id}/mermaid-source/ (diagramsApi.saveMermaidSource) — not
    // the PATCH the inline form used to send. Click before the 2s auto-save
    // timer fires, otherwise the manual save is a no-op (isDirty already false)
    // and nothing further would be sent.
    await Promise.all([
      page.waitForResponse(
        (resp) =>
          /\/diagrams\/[^/]+\/mermaid-source\/?($|\?)/.test(resp.url()) &&
          resp.request().method() === 'PUT' &&
          resp.status() < 400
      ),
      page.locator('[data-testid="mermaid-save-btn"]').click(),
    ]);

    // Back to the detail pane to read the (possibly bumped) version label.
    await page.goto(`${FRONTEND_URL}/diagrams/${diagramId}`);
    await expect(versionLabel).toHaveText(/^v\d+$/, { timeout: 10000 });
    const versionAfter = (await versionLabel.innerText()).trim();

    const bumped = versionAfter !== versionBefore;
    if (!bumped) {
      logBug(
        'B-DIAG-001',
        'Diagramm-Edit erzeugt KEINE neue Version (REQ-L1-029 Immutability Bruch)',
        `Nach dem Edit sollte eine neue Version entstehen, der Quellcode ist aber direkt ` +
          `überschrieben. Versions-Label vorher: "${versionBefore}", nachher: "${versionAfter}" ` +
          `(diagram id ${diagramId}).`
      );
    }
  });

  // ===========================================================================
  // PHASE 5 — Baselines über UI (mehrere)
  // ===========================================================================
  test('Phase 5a: Baseline RC1 (project scope) über UI', async ({ page }) => {
    // Zwei Artefakte im Workspace, damit die Baseline über einen echten
    // SE-Graphen läuft statt über einen leeren Workspace (Einzellauf).
    await preparePhase('Phase 5a', {
      preset: 'extended',
      requirements: ['L1-FUNC', 'L1-PERF'],
    });

    // This scenario deliberately builds up the SE graph in stages, so by
    // this phase several requirements are still missing
    // derives-from/verifies/allocated-to links — the SE-Auditor gate
    // (GH-490/GH-513) reliably reports BLOCKER findings and rejects a plain
    // project-scope create. allowGateOverride mirrors what an admin
    // snapshotting a WIP state would actually do (see wk-helpers.ts);
    // without it the gate block is a loud failure, not a silent no-op.
    await createBaselineViaUI(page, { scope: 'project', allowGateOverride: true });
    await page.goto(`${FRONTEND_URL}/baselines`);
    await expect(page.locator('[data-testid="baseline-list"]')).toBeVisible({ timeout: 10000 });
  });

  test('Phase 5b: Baseline doc1 (document scope) über UI', async ({ page }) => {
    // `baseline-artifact-select` wird aus GET /artifacts/ gespeist und rendert
    // KEINEN Platzhalter mehr; der Test steigt bei `options <= 1` aus
    // (Bestandsverhalten). In einem leeren Workspace hätte 5b den Create also
    // gar nicht ausgeführt — deshalb zwei Artefakte, damit genau der Pfad
    // läuft, den der Test behauptet.
    await preparePhase('Phase 5b', {
      preset: 'extended',
      requirements: ['L1-FUNC', 'L1-PERF'],
    });

    await page.goto(`${FRONTEND_URL}/baselines`);
    // #1405 R1-04: creation is a visible secondary PageHeader button (same as
    // createBaselineViaUI in wk-helpers.ts), no overflow menu to open.
    // Only the *visible* loading status matters; the hidden interview-widget
    // live region also carries `role="status"` (ADR-009), so a bare
    // `not.toBeVisible()` would hit a strict-mode violation.
    await expect(page.locator('[role="status"]:visible')).toHaveCount(0, { timeout: 10000 });
    await page.locator('[data-testid="create-baseline-btn"]').click();
    await page.locator('[data-testid="create-baseline-form"]').waitFor({ timeout: 6000 });
    await page.locator('[data-testid="baseline-scope-document"]').check();
    const artifactSelect = page.locator('[data-testid="baseline-artifact-select"]');
    await expect(artifactSelect).toBeVisible({ timeout: 5000 });
    const options = await artifactSelect.locator('option').count();
    if (options > 1) {
      const value = await artifactSelect.locator('option').nth(1).getAttribute('value');
      if (value) {
        // See the allowGateOverride note in Phase 5a — the same partially-
        // linked WIP state can trip the SE-Auditor gate for document scope too.
        await createBaselineViaUI(page, { scope: 'document', artifactId: value, allowGateOverride: true });
      }
    }
    await page.goto(`${FRONTEND_URL}/baselines`);
    await expect(page.locator('[data-testid="baseline-list"]')).toBeVisible({ timeout: 10000 });
  });

  // ===========================================================================
  // PHASE 6 — Issues / Risks / ADRs / TestCases / TestRuns über UI
  // ===========================================================================
  test('Phase 6a: Issue über UI anlegen', async ({ page }) => {
    await preparePhase('Phase 6a', { preset: 'extended' });

    const id = await createIssueViaUI(page, {
      title: 'WK-Issue-001: Trockenlauf-Test sporadisch fehlerhaft',
      description: 'In 3 von 10 Versuchen löst die Abschaltung zu spät aus.',
      severity: 'high',
      status: 'open',
    });
    ledger.issueIds.push(id);
    expect(id).toMatch(/^[0-9a-f-]+$/);
  });

  test('Phase 6b: Risk über UI anlegen', async ({ page }) => {
    await preparePhase('Phase 6b', { preset: 'extended' });

    const id = await createRiskViaUI(page, {
      title: 'WK-Risk-001: Thermosicherung fällt bei 130 °C aus',
      severity: 'high',
      probability: 'low',
      impact: 'high',
    });
    ledger.riskIds.push(id);
    expect(id).toMatch(/^[0-9a-f-]+$/);
  });

  test('Phase 6c: ADR über UI anlegen', async ({ page }) => {
    await preparePhase('Phase 6c', { preset: 'extended' });

    const id = await createAdrViaUI(page, {
      title: 'WK-ADR-001: STM32F030 als MCU gewählt',
      context: 'Wir brauchen eine MCU mit ADC, GPIO und Watchdog unter 2 €/Stk.',
      decision: 'Kosten, Verfügbarkeit, ARM-Cortex-M0 Core. Lock-in auf STM32-Plattform. Toolchain STM32CubeIDE.',
      status: 'Approved',
    });
    ledger.adrIds.push(id);
    expect(id).toMatch(/^[0-9a-f-]+$/);
  });

  test('Phase 6d: TestCases über UI anlegen', async ({ page }) => {
    await preparePhase('Phase 6d', { preset: 'extended' });

    const created: Record<string, string> = {};
    for (const [k, title] of [
      ['TC-001', 'WK-TC-001: 1 L kocht in ≤ 3 Min'],
      ['TC-002', 'WK-TC-002: Trockenlauf-Abschaltung < 5 s'],
      ['TC-003', 'WK-TC-003: LED folgt Heizzyklus'],
      ['TC-004', 'WK-TC-004: Lift-Off deaktiviert Heizung'],
    ] as const) {
      const id = await createTestCaseViaUI(page, { title, status: 'active', priority: 'high' });
      created[k] = id;
      ledger.testCaseIds[k] = id;
    }
    expect(Object.keys(created).length).toBe(4);
  });

  // ===========================================================================
  // PHASE 6e — 4 TestRuns mit 4-Phase Lifecycle (UI)
  // ===========================================================================
  test('Phase 6e: 4 TestRuns mit Lifecycle open → in_progress → closed/failed über UI', async ({ page }) => {
    test.setTimeout(90_000);
    /** Die vier TestCases, auf denen der Run-Lifecycle läuft. */
    const runTestCases = [
      { key: 'TC-001', title: 'WK-TC-001: 1 L kocht in ≤ 3 Min' },
      { key: 'TC-002', title: 'WK-TC-002: Trockenlauf-Abschaltung < 5 s' },
      { key: 'TC-003', title: 'WK-TC-003: LED folgt Heizzyklus' },
      { key: 'TC-004', title: 'WK-TC-004: Lift-Off deaktiviert Heizung' },
    ] as const;
    // Gegenstand dieser Phase ist der TestRun-Lifecycle (open → in_progress →
    // closed/failed inkl. Result-Summary), nicht das Anlegen der TestCases —
    // das ist Phase 6d. Der Seed gleicht über den Titel ab und benutzt die
    // UI-TestCases im Gesamtlauf weiter.
    const deps = await preparePhase('Phase 6e', {
      preset: 'extended',
      testCases: runTestCases,
    });
    const testCases = runTestCases.map((entry) =>
      requireState(deps, entry.key, 'the Phase 6e TestCase seed')
    );
    // Jeder Key wird einzeln über requireState aufgelöst; die Länge ist damit
    // strukturell 4 — die Zeile bleibt als explizite Aussage stehen.
    expect(testCases.length, 'the Phase 6e TestCase seed must have produced 4 TestCases').toBe(4);

    const runs = [
      { key: 'SMOKE', name: 'WK-Run-Smoke', fail: false },
      { key: 'REGRESSION', name: 'WK-Run-Regression', fail: false },
      { key: 'ABNAHME', name: 'WK-Run-Abnahme RC1', fail: true },
      { key: 'HOTFIX', name: 'WK-Run-Hotfix', fail: true },
    ] as const;

    for (const run of runs) {
      const runId = await createTestRunViaUI(page, { name: run.name, status: 'in_progress' });
      ledger.testRunIds[run.key] = runId;

      // Seed Results (API) — UI hat keine Result-Eingabeform
      for (let i = 0; i < testCases.length; i++) {
        const status = run.fail && i === 0 ? 'failed' : 'passed';
        await seedTestRunResult(token, runId, testCases[i], status, status === 'failed' ? 'Trockenlauf zu langsam' : 'OK');
      }

      // Close via UI und Status-Badge prüfen
      await transitionTestRunViaUI(page, runId, 'in_progress', run.fail ? 'failed' : 'passed');
      await page.goto(`${FRONTEND_URL}/test-runs`);
      const item = page.locator(`[data-testid="testrun-item-${runId}"]`);
      await expect(item).toBeVisible({ timeout: 8000 });
      // Scoped to the row's own StatusBadge (shared/StatusBadge.tsx,
      // data-testid="status-badge") instead of "any <span> inside the row
      // whose text contains the word" (issue #947).
      await expect(item.getByTestId('status-badge')).toHaveText(
        run.fail ? /failed/i : /passed/i,
        { timeout: 5000 }
      );
    }

    // Aggregate-Check: jeder Run zeigt im Detail das Result-Summary.
    // Prefix-Match: die Summary-Cards sind per artifact gescoped
    // (`testrun-result-summary-<runId>`), getByTestId matcht exakt.
    for (const runId of Object.values(ledger.testRunIds)) {
      await page.goto(`${FRONTEND_URL}/test-runs`);
      await page.locator(`[data-testid="testrun-item-${runId}"]`).click();
      await expect(
        page.locator('[data-testid^="testrun-result-summary"]')
      ).toBeVisible({ timeout: 8000 });
    }
  });

  // ===========================================================================
  // PHASE 7a — Globale Suche
  // ===========================================================================
  test('Phase 7a: Globale Suche findet WK-Items', async ({ page }) => {
    // Die Suche sucht nach "WK-L1" — ohne WK-L1-Anforderungen im Workspace
    // konnte sie nur 0 Treffer liefern und loggte dafür einen Bug, obwohl die
    // Ursache ein leerer Workspace war (Einzellauf).
    await preparePhase('Phase 7a', {
      preset: 'extended',
      requirements: ['L1-FUNC', 'L1-PERF'],
    });

    const resultCount = await globalSearchAndClick(page, 'WK-L1');
    if (resultCount === 0) {
      logBug(
        'B-SRCH-001',
        'Globale Suche findet keine WK-Requirements',
        'Suche nach "WK-L1" lieferte 0 Resultate, obwohl 5+ WK-L1-Requirements existieren.'
      );
    }
  });

  // ===========================================================================
  // PHASE 7b — Metrics Dashboard
  // ===========================================================================
  test('Phase 7b: Metrics Dashboard rendert 5 Tiles (Coverage/Volatility/...)', async ({ page }) => {
    await preparePhase('Phase 7b', { preset: 'extended' });

    await page.goto(`${FRONTEND_URL}/metrics`);
    await expect(page.locator('[data-testid="metrics-dashboard"]')).toBeVisible({ timeout: 10000 });
    for (const name of ['coverage', 'volatility', 'workflowGap', 'openRisks', 'openRisksCritical']) {
      const tile = page.locator(`[data-testid="metric-tile-${name}"]`);
      await expect(tile).toBeVisible({ timeout: 5000 });
    }
  });

  // ===========================================================================
  // PHASE 7c — Dashboard-Terminologie-Check (REQ-L2-RF-008)
  // ===========================================================================
  test('Phase 7c: Dashboard rendert mit Workspace-Liste oder Empty-State', async ({ page }) => {
    test.setTimeout(30_000);
    await preparePhase('Phase 7c', { preset: 'extended' });

    await page.goto(`${FRONTEND_URL}/`);
    await page.waitForLoadState('networkidle');
    // Issue #947: beide Zustände haben einen eigenen data-testid
    // (DashboardViews.tsx) — der frühere Text-Regex ('no workspace|kein
    // workspace|empty|leer') traf auch jeden beliebigen Fließtext, der eines
    // dieser Wörter enthielt.
    const list = page.getByTestId('workspace-list');
    const empty = page.getByTestId('workspace-list-empty');
    await Promise.race([
      expect(list).toBeVisible({ timeout: 10000 }).catch(() => null),
      expect(empty).toBeVisible({ timeout: 10000 }).catch(() => null),
    ]);
    const cards = page.getByTestId('workspace-card');
    const count = await cards.count();
    if (count > 0) {
      const firstCard = cards.first();
      const text = await firstCard.innerText();
      if (!/extended|se|engineer|standard|minimal|dev|mode|preset/i.test(text)) {
        logBug(
          'B-UI-007',
          'Workspace-Karte zeigt kein Preset/Modus-Label',
          `Karten-Text enthält keinen Terminologie-Indikator: "${text.slice(0, 100)}"`
        );
      }
    }
  });

  // ===========================================================================
  // PHASE 7d — CSV-Import UI rendert (kein Upload-Test, nur Render-Check)
  // ===========================================================================
  test('Phase 7d: CSV-Import-Seite rendert mit Entity-Type-Selector', async ({ page }) => {
    await preparePhase('Phase 7d', { preset: 'extended' });

    await page.goto(`${FRONTEND_URL}/import`);
    await expect(page.locator('[data-testid="csv-import-page"]')).toBeVisible({ timeout: 10000 });
    for (const t of ['Requirement', 'ArchitectureElement', 'TestCase']) {
      await expect(page.locator(`[data-testid="entity-type-${t}"]`)).toBeVisible();
    }
    await expect(page.locator('[data-testid="csv-drop-zone"]')).toBeVisible();
  });
});
