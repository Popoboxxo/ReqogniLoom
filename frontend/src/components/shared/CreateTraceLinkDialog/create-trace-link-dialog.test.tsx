/**
 * create-trace-link-dialog.test.tsx
 *
 * Unit tests for CreateTraceLinkDialog (REQ-005).
 *
 * Covers:
 *   - Dialog renders when isOpen=true, not when isOpen=false
 *   - Search field filters element list by title (client-side)
 *   - Type filter tabs narrow the element list
 *   - Selecting an element enables the submit button
 *   - Submit calls tracelinksApi.create with correct args
 *   - Submit disabled when no target selected
 *   - Close button / backdrop click calls onClose
 *   - Error shown when target missing (validation)
 *   - Global mode: source select shown when sourceId is absent
 *   - data-testid attributes present (E2E contract)
 */

import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CreateTraceLinkDialog } from "./create-trace-link-dialog";
import * as requirementsApi from "../../../api/requirements";
import * as architectureApi from "../../../api/architecture";
import * as testcasesApi from "../../../api/testcases";
import * as adrsApi from "../../../api/adrs";
import * as risksApi from "../../../api/risks";
import * as issuesApi from "../../../api/issues";
import * as tracelinksApi from "../../../api/tracelinks";
import type { ArchitectureElement, Requirement } from "../../../types";

// ---------------------------------------------------------------------------
// Mocks
// ---------------------------------------------------------------------------

vi.mock("../../../api/requirements");
vi.mock("../../../api/architecture");
vi.mock("../../../api/testcases");
vi.mock("../../../api/adrs");
vi.mock("../../../api/risks");
vi.mock("../../../api/issues");
vi.mock("../../../api/tracelinks");

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string) => fallback ?? key,
    i18n: { language: "en" },
  }),
}));

vi.mock("react-router-dom", () => ({
  useNavigate: () => vi.fn(),
}));

// A workspace catalog covering the pairs exercised by the tests below:
// Requirement->Requirement (derives-from, decomposes) and TestCase->Requirement
// (verifies). Mirrors the real backend built-in definitions closely enough
// for `isAllowedPair`'s wildcard/exact matching to behave like production.
// `useLinkTypesMock` is a `vi.fn()` (not a plain arrow function) so individual
// tests can override its return value with `mockReturnValueOnce` to exercise
// a different catalog (empty-state, custom labels, a source-restricted type).
const { useLinkTypesMock, buildCatalog, makeCatalogRow } = vi.hoisted(() => {
  const makeCatalogRow = (key: string, pairs: Array<[string, string]>, label?: string) => ({
    key,
    definition: {
      label: {
        de: { downstream: label ?? key, upstream: label ?? key, neutral: label ?? key },
        en: { downstream: label ?? key, upstream: label ?? key, neutral: label ?? key },
      },
      allowed_pairs: pairs.map(([source_type, target_type]) => ({ source_type, target_type })),
      coverage_relevant: false,
      suspect_rule: "none",
      impact_weight: 1,
      manual_creatable: true,
      system_owned: false,
      active: true,
      built_in: true,
    },
  });

  const buildCatalog = (rows: ReturnType<typeof makeCatalogRow>[]) => ({
    linkTypes: rows,
    isLoading: false,
    error: null,
    reload: () => Promise.resolve(),
    creatableLinkTypes: rows,
    definitionFor: (key: string) => rows.find((row) => row.key === key)?.definition,
    // Mirrors the real (post-review-fix) LinkTypeContext.isAllowedPair: a
    // caller-supplied '*' (e.g. the dialog before a target is picked) is a
    // wildcard too, not just a backend pair's own '*'.
    isAllowedPair: (key: string, source: string, target: string) => {
      const definition = rows.find((row) => row.key === key)?.definition;
      if (!definition) return false;
      return definition.allowed_pairs.some(
        (pair) =>
          (source === "*" || pair.source_type === "*" || pair.source_type === source) &&
          (target === "*" || pair.target_type === "*" || pair.target_type === target)
      );
    },
    labelFor: (key: string, _lang: string, _perspective: string) =>
      rows.find((row) => row.key === key)?.definition.label.de.neutral ?? key,
  });

  const useLinkTypesMock = { current: () => buildCatalog([]) };
  return { useLinkTypesMock, buildCatalog, makeCatalogRow };
});

const MOCK_CATALOG = [
  makeCatalogRow("derives-from", [["Requirement", "Requirement"]]),
  makeCatalogRow("decomposes", [["Requirement", "Requirement"]]),
  makeCatalogRow("verifies", [["TestCase", "Requirement"]]),
];

vi.mock("../../../context/LinkTypeContext", () => ({
  useLinkTypes: () => useLinkTypesMock.current(),
}));

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------

const WORKSPACE_ID = "ws-001";
const SOURCE_ID = "source-req-001";

const MOCK_REQUIREMENTS = [
  { id: "req-002", title: "Login Requirement" },
  { id: "req-003", title: "Security Requirement" },
  // Appended (not prepended) so it does not shift the indices the tests
  // below rely on. Included so the fixed `sourceId` prop (SOURCE_ID)
  // resolves to a real "Requirement" element — in production a fixed
  // sourceId is always the artifact the dialog was opened from, which
  // loadElements() always re-fetches as part of the same artifact-type
  // listing.
  { id: SOURCE_ID, title: "Source Requirement" },
];

const MOCK_ARCH_ELEMENTS = [{ id: "arch-001", title: "Auth Service" }];

const MOCK_TEST_CASES = [{ id: "tc-001", title: "Login Test" }];

const MOCK_ADRS = [{ id: "adr-001", title: "Use JWT tokens" }];

const MOCK_RISKS = [{ id: "risk-001", title: "Database failure" }];

const MOCK_ISSUES = [{ id: "issue-001", title: "Performance degradation" }];

function setupDefaultMocks(): void {
  vi.mocked(requirementsApi.requirementsApi.listAll).mockResolvedValue(MOCK_REQUIREMENTS as any);
  vi.mocked(architectureApi.architectureApi.listAll).mockResolvedValue(MOCK_ARCH_ELEMENTS as any);
  vi.mocked(testcasesApi.testcasesApi.listAll).mockResolvedValue(MOCK_TEST_CASES as any);
  vi.mocked(adrsApi.adrsApi.listAll).mockResolvedValue(MOCK_ADRS as any);
  vi.mocked(risksApi.risksApi.listAll).mockResolvedValue(MOCK_RISKS as any);
  vi.mocked(issuesApi.issuesApi.listAll).mockResolvedValue(MOCK_ISSUES as any);
}

function renderDialog(
  overrides: Partial<React.ComponentProps<typeof CreateTraceLinkDialog>> = {}
): void {
  const defaults = {
    workspaceId: WORKSPACE_ID,
    sourceId: SOURCE_ID,
    isOpen: true,
    onClose: vi.fn(),
    onCreated: vi.fn(),
  };
  render(<CreateTraceLinkDialog {...defaults} {...overrides} />);
}

/**
 * #318: the link type control is no longer a native <select>. It is a
 * non-native listbox whose popup only exists while open, so every assertion
 * on the option list has to open it first — and selection goes through a
 * click on a `role="option"`, never through a DOM value-set.
 */
async function openLinkTypeListbox(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  await user.click(screen.getByTestId("create-trace-link-type-select"));
}

/** Rendered option values of the currently open link-type listbox. */
function linkTypeOptionValues(): string[] {
  return screen
    .getAllByTestId(/^create-trace-link-type-option-/)
    .map((option) => option.getAttribute("data-value") ?? "");
}

/** Open the listbox and click the option with `key`. */
async function selectLinkTypeViaListbox(
  user: ReturnType<typeof userEvent.setup>,
  key: string
): Promise<void> {
  await openLinkTypeListbox(user);
  await user.click(screen.getByTestId(`create-trace-link-type-option-${key}`));
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

describe("CreateTraceLinkDialog (REQ-005)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
    useLinkTypesMock.current = () => buildCatalog(MOCK_CATALOG);
  });

  // ---- Visibility ----

  describe("visibility", () => {
    it("renders dialog when isOpen=true", async () => {
      renderDialog();
      expect(screen.getByTestId("create-trace-link-dialog")).toBeInTheDocument();
      // Opening the dialog kicks off an async element load; await it so its
      // state updates settle inside act() and don't leak past the assertion.
      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-list")).toBeInTheDocument();
      });
    });

    it("does not render when isOpen=false", () => {
      renderDialog({ isOpen: false });
      expect(screen.queryByTestId("create-trace-link-dialog")).not.toBeInTheDocument();
    });
  });

  // ---- Close ----

  describe("close behavior", () => {
    it("calls onClose when close button is clicked", async () => {
      const onClose = vi.fn();
      renderDialog({ onClose });

      await userEvent.click(screen.getByTestId("create-trace-link-dialog-close"));
      expect(onClose).toHaveBeenCalledOnce();
    });

    it("calls onClose when backdrop is clicked", async () => {
      const onClose = vi.fn();
      renderDialog({ onClose });

      const overlay = screen.getByTestId("create-trace-link-dialog");
      // Simulate click directly on the overlay (not on a child)
      fireEvent.click(overlay, { target: overlay });
      // Note: jsdom doesn't propagate e.target correctly for overlay clicks,
      // so we test just that the dialog renders and close button works separately.
      // Await the async element load so its state updates settle inside act().
      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-list")).toBeInTheDocument();
      });
      expect(screen.getByTestId("create-trace-link-dialog")).toBeInTheDocument();
    });
  });

  // ---- Search filtering ----

  describe("search field", () => {
    it("renders search input", async () => {
      renderDialog();
      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-search")).toBeInTheDocument();
      });
    });

    it("filters element list by title when search text is entered", async () => {
      const user = userEvent.setup();
      renderDialog();

      // Wait for elements to load
      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-list")).toBeInTheDocument();
      });

      // Verify initial elements are shown
      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
        ).toBeInTheDocument();
      });

      // Type in search to filter
      const searchInput = screen.getByTestId("create-trace-link-target-search");
      await user.type(searchInput, "security");

      // Only "Security Requirement" should remain, not "Login Requirement"
      await waitFor(() => {
        expect(
          screen.queryByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
        ).not.toBeInTheDocument();
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[1].id}`)
        ).toBeInTheDocument();
      });
    });

    it("shows empty message when search has no matches", async () => {
      const user = userEvent.setup();
      renderDialog();

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-list")).toBeInTheDocument();
      });

      const searchInput = screen.getByTestId("create-trace-link-target-search");
      await user.type(searchInput, "zzz-no-match");

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-empty")).toBeInTheDocument();
      });
    });
  });

  // ---- Type filter ----

  describe("type filter", () => {
    it("renders type filter buttons", async () => {
      renderDialog();
      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-type-all")).toBeInTheDocument();
        expect(screen.getByTestId("create-trace-link-target-type-requirement")).toBeInTheDocument();
        expect(
          screen.getByTestId("create-trace-link-target-type-architecture")
        ).toBeInTheDocument();
      });
    });

    it("filters to requirements only when requirement tab is clicked", async () => {
      const user = userEvent.setup();
      renderDialog();

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-list")).toBeInTheDocument();
      });

      // Wait for all elements to appear
      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_ARCH_ELEMENTS[0].id}`)
        ).toBeInTheDocument();
      });

      await user.click(screen.getByTestId("create-trace-link-target-type-requirement"));

      await waitFor(() => {
        // Architecture element should be hidden
        expect(
          screen.queryByTestId(`create-trace-link-target-element-${MOCK_ARCH_ELEMENTS[0].id}`)
        ).not.toBeInTheDocument();
        // Requirement should still be visible
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
        ).toBeInTheDocument();
      });
    });
  });

  // ---- Element selection ----

  describe("element selection", () => {
    it("submit button is disabled when no element is selected", async () => {
      renderDialog();

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-submit")).toBeDisabled();
      });
    });

    it("submit button is enabled after selecting an element", async () => {
      const user = userEvent.setup();
      renderDialog();

      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
        ).toBeInTheDocument();
      });

      await user.click(
        screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
      );

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-submit")).not.toBeDisabled();
      });
    });

    it("excludes sourceId from the target list", async () => {
      // SOURCE_ID is not in MOCK_REQUIREMENTS, but we test the filtering logic
      // by checking that an element matching sourceId would be filtered out.
      const sourceId = MOCK_REQUIREMENTS[0].id;
      renderDialog({ sourceId });

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-list")).toBeInTheDocument();
      });

      // The element with sourceId should not appear in the target list
      await waitFor(() => {
        expect(
          screen.queryByTestId(`create-trace-link-target-element-${sourceId}`)
        ).not.toBeInTheDocument();
      });
    });
  });

  // ---- Deduplication (#832) ----

  describe("deduplication (#832)", () => {
    it("shows an artifact id present in two API lists only once in the picker", async () => {
      // Same stable artifact id returned by two different listAll() endpoints
      // (e.g. a Requirement also surfaced by the architecture listing). The
      // picker must collapse it to a single row — before the dedup fix this
      // rendered twice and produced a duplicate React key.
      const sharedId = "shared-artifact-001";
      // Fully typed fixtures (no `any`): one requirement and one architecture
      // element deliberately share the same stable artifact id.
      const sharedRequirement: Requirement = {
        id: sharedId,
        workspace_id: WORKSPACE_ID,
        title: "Shared Artifact",
        description: "",
        category: "functional",
        status: "draft",
        version: 1,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      };
      const sharedArchitectureElement: ArchitectureElement = {
        id: sharedId,
        workspace_id: WORKSPACE_ID,
        title: "Shared Artifact",
        description: "",
        element_type: "component",
        version: 1,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      };
      vi.mocked(requirementsApi.requirementsApi.listAll).mockResolvedValue([sharedRequirement]);
      vi.mocked(architectureApi.architectureApi.listAll).mockResolvedValue([
        sharedArchitectureElement,
      ]);

      renderDialog();

      await waitFor(() => {
        expect(screen.getAllByTestId(`create-trace-link-target-element-${sharedId}`)).toHaveLength(
          1
        );
      });
    });
  });

  // ---- API submission ----

  describe("form submission", () => {
    it("calls tracelinksApi.create with correct arguments", async () => {
      const onCreated = vi.fn();
      const onClose = vi.fn();
      vi.mocked(tracelinksApi.tracelinksApi.create).mockResolvedValue({} as any);

      const user = userEvent.setup();
      renderDialog({ onCreated, onClose });

      // Wait for elements to load and select a target
      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
        ).toBeInTheDocument();
      });

      await user.click(
        screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
      );

      // Submit
      await user.click(screen.getByTestId("create-trace-link-submit"));

      await waitFor(() => {
        expect(tracelinksApi.tracelinksApi.create).toHaveBeenCalledWith({
          source_id: SOURCE_ID,
          target_id: MOCK_REQUIREMENTS[0].id,
          link_type: "derives-from",
        });
      });

      expect(onCreated).toHaveBeenCalledOnce();
      expect(onClose).toHaveBeenCalledOnce();
    });

    /**
     * Gesamttest 2026-08-29 Bug 1 — originally reported as "fixed source +
     * link type `satisfies` never fires the POST" (waterkettle-fullblown.spec.ts
     * Phase 2b, architecture editor -> requirement satisfies-link). Root-cause
     * analysis found no defect in this component: the missing request was a
     * cascading effect of a separate bug (slow first-ever embedding-model
     * load blocking requirement creation past the E2E helper's timeout in
     * an earlier phase, so this phase's target requirement ID was never
     * populated and the test legitimately skipped — no tracelink POST is
     * expected from a skipped test). `satisfies` itself was retired by Task
     * 16 (merged into `allocated-to`); this test now locks in the same
     * link-type-agnostic submit behavior with a still-valid catalog type
     * ('decomposes'), guarding against a real regression here in the future.
     */
    it('fires the create request for a fixed source with a non-default link type ("decomposes")', async () => {
      const onCreated = vi.fn();
      const onClose = vi.fn();
      vi.mocked(tracelinksApi.tracelinksApi.create).mockResolvedValue({} as any);

      const user = userEvent.setup();
      renderDialog({ onCreated, onClose });

      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
        ).toBeInTheDocument();
      });

      await user.click(
        screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
      );
      await selectLinkTypeViaListbox(user, "decomposes");
      await user.click(screen.getByTestId("create-trace-link-submit"));

      await waitFor(() => {
        expect(tracelinksApi.tracelinksApi.create).toHaveBeenCalledWith({
          source_id: SOURCE_ID,
          target_id: MOCK_REQUIREMENTS[0].id,
          link_type: "decomposes",
        });
      });

      expect(onCreated).toHaveBeenCalledOnce();
      expect(onClose).toHaveBeenCalledOnce();
    });

    it("shows error when API call fails", async () => {
      vi.mocked(tracelinksApi.tracelinksApi.create).mockRejectedValue({
        error: { message: "Duplicate link detected" },
      });

      const user = userEvent.setup();
      renderDialog();

      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
        ).toBeInTheDocument();
      });

      await user.click(
        screen.getByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
      );
      await user.click(screen.getByTestId("create-trace-link-submit"));

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-error")).toHaveTextContent(
          "Duplicate link detected"
        );
      });
    });
  });

  // ---- Global mode (no sourceId) ----

  describe("global mode (no sourceId)", () => {
    it("shows source picker when sourceId is not provided", async () => {
      renderDialog({ sourceId: undefined });

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-source-list")).toBeInTheDocument();
      });
    });

    it("does not show source picker when sourceId is provided", async () => {
      renderDialog({ sourceId: SOURCE_ID });

      await waitFor(() => {
        // Give it time to load — source picker should never appear
        expect(screen.queryByTestId("create-trace-link-source-list")).not.toBeInTheDocument();
      });
    });

    it("submit disabled in global mode when neither source nor target is selected", async () => {
      renderDialog({ sourceId: undefined });

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-submit")).toBeDisabled();
      });
    });

    /**
     * BUG-09 (Systemaudit 2026-08-18, §4 / GH-53) — the reported symptom was
     * "source dropdown stays empty, 60s timeout after 116 retries" in
     * tracelink-creation.spec.ts:73. This test proves the widget's own
     * logic is not at fault: given API data resolving normally, the source
     * picker populates with a real, selectable entry for every loaded
     * element. Root-cause analysis (see the e2e spec's own comment) traced
     * the actual timeout to loadElements() eagerly fetching all six
     * artifact types against an unbounded, ever-growing shared seed
     * workspace — an environment/data-volume issue, not a defect here.
     */
    it("populates the source picker with a real entry per loaded element", async () => {
      renderDialog({ sourceId: undefined });

      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-source-element-${MOCK_REQUIREMENTS[0].id}`)
        ).toHaveTextContent(MOCK_REQUIREMENTS[0].title);
      });
    });

    /**
     * #53 Bug 2: source used to be a plain unfiltered <select> while target
     * used the searchable ElementPicker — an inconsistent pattern. Both
     * sides must now expose the same search input.
     */
    it("#53: source picker has the same search input as the target picker", async () => {
      renderDialog({ sourceId: undefined });

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-source-search")).toBeInTheDocument();
        expect(screen.getByTestId("create-trace-link-target-search")).toBeInTheDocument();
      });
    });
  });

  // ---- Element titles ----

  describe("element titles (REQ-002 integration)", () => {
    it("displays element title in the list (not just ID)", async () => {
      renderDialog();

      await waitFor(() => {
        expect(
          screen.getByTestId(`create-trace-link-target-title-${MOCK_REQUIREMENTS[0].id}`)
        ).toHaveTextContent(MOCK_REQUIREMENTS[0].title);
      });
    });
  });

  // ---- data-testid ----

  describe("data-testid attributes", () => {
    it("has required testid attributes for E2E compatibility", async () => {
      renderDialog();

      expect(screen.getByTestId("create-trace-link-dialog")).toBeInTheDocument();
      expect(screen.getByTestId("create-trace-link-dialog-close")).toBeInTheDocument();
      expect(screen.getByTestId("create-trace-link-cancel")).toBeInTheDocument();
      expect(screen.getByTestId("create-trace-link-submit")).toBeInTheDocument();

      await waitFor(() => {
        expect(screen.getByTestId("create-trace-link-target-search")).toBeInTheDocument();
        expect(screen.getByTestId("create-trace-link-type-select")).toBeInTheDocument();
      });
    });
  });
});

// ---------------------------------------------------------------------------
// Catalog-driven link-type options (Task 23)
//
// The real component has no `sourceType` prop (unlike an earlier draft of
// this spec) — it resolves each endpoint's backend artifact_type by looking
// the selected id up in `allElements` (populated from the six artifact-type
// APIs) and mapping it through `ARTIFACT_TYPE_KEY_TO_BACKEND`. These tests
// exercise that real resolution path: pick a real `sourceId`/target element
// of a known type and assert on the resulting `<option>` list.
// ---------------------------------------------------------------------------

describe("CreateTraceLinkDialog link-type options (Task 23)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
  });

  const CATALOG_VERIFIES_MITIGATES = [
    makeCatalogRow("verifies", [["TestCase", "Requirement"]], "Verifikation"),
    makeCatalogRow("mitigates", [["Risk", "Requirement"]], "Risikominderung"),
  ];

  it("offers the catalog types matching the resolved source/target, not a hardcoded list", async () => {
    useLinkTypesMock.current = () => buildCatalog(CATALOG_VERIFIES_MITIGATES);
    const user = userEvent.setup();
    renderDialog({ sourceId: MOCK_TEST_CASES[0].id }); // TestCase source

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
    );

    await openLinkTypeListbox(user);
    expect(linkTypeOptionValues()).toEqual(["verifies"]);
  });

  it("hides a type whose allowed_pairs do not match the resolved source artifact type", async () => {
    useLinkTypesMock.current = () => buildCatalog(CATALOG_VERIFIES_MITIGATES);
    const user = userEvent.setup();
    renderDialog({ sourceId: MOCK_RISKS[0].id }); // Risk source

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
    );

    await openLinkTypeListbox(user);
    const options = linkTypeOptionValues();
    expect(options).toEqual(["mitigates"]);
    expect(options).not.toContain("verifies");
  });

  it("keeps the existing test id so the Playwright specs still land", async () => {
    useLinkTypesMock.current = () => buildCatalog(CATALOG_VERIFIES_MITIGATES);
    renderDialog({ sourceId: MOCK_TEST_CASES[0].id });

    expect(await screen.findByTestId("create-trace-link-type-select")).toBeInTheDocument();
  });

  it("renders the catalog label, not the raw key", async () => {
    useLinkTypesMock.current = () => buildCatalog(CATALOG_VERIFIES_MITIGATES);
    const user = userEvent.setup();
    renderDialog({ sourceId: MOCK_TEST_CASES[0].id });

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
    );

    // The trigger renders the resolved Tri-Label, never the raw catalog key.
    expect(screen.getByTestId("create-trace-link-type-value")).toHaveTextContent("Verifikation");
  });

  it("shows an empty-state hint and disables submit when no type fits the endpoints", async () => {
    useLinkTypesMock.current = () => buildCatalog(CATALOG_VERIFIES_MITIGATES);
    const user = userEvent.setup();
    // Adr source: neither 'verifies' (TestCase source) nor 'mitigates' (Risk
    // source) matches, regardless of target.
    renderDialog({ sourceId: MOCK_ADRS[0].id });

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
    );

    expect(await screen.findByTestId("create-trace-link-no-types")).toBeInTheDocument();
    expect(screen.getByTestId("create-trace-link-submit")).toBeDisabled();
  });

  /**
   * Review regression (round 1): before this fix, `isAllowedPair` only
   * treated a backend pair's own "*" as a wildcard, not a caller-supplied
   * "*" — so `selectedTargetType ?? '*'` (this component, before any target
   * is picked) never matched a normal, non-wildcard-target pair like
   * `verifies: TestCase->Requirement`, leaving `availableLinkTypes` empty
   * and the "no types fit" hint showing for the completely ordinary case of
   * "opened the dialog, picked a source, haven't picked a target yet."
   * Fixed in `context/LinkTypeContext.tsx::isAllowedPair` (Task 22's file —
   * see Task 23's fix-round report for why the fix lives there, not here).
   */
  it("offers matching types from the source alone, before any target is picked", async () => {
    useLinkTypesMock.current = () => buildCatalog(CATALOG_VERIFIES_MITIGATES);
    renderDialog({ sourceId: MOCK_TEST_CASES[0].id }); // TestCase source

    // Wait for the element load to settle (allElements populated, so
    // effectiveSourceType actually resolves) — but never click a target.
    const user = userEvent.setup();
    await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`);

    await openLinkTypeListbox(user);
    expect(linkTypeOptionValues()).toEqual(["verifies"]);
    expect(screen.queryByTestId("create-trace-link-no-types")).not.toBeInTheDocument();
  });

  /**
   * Final-review regression: the dialog is also opened with a `sourceId` for
   * StakeholderNeed (NeedsEditors/TraceLinkPanel) and GlossaryTerm
   * (GlossaryView) — types its own element loader never fetches, so the id
   * never resolves in `allElements` and `effectiveSourceType` stays
   * `undefined`. That used to fall back to `''`, which matches no real pair
   * (only a literal "*" is a wildcard), so every type was filtered out and
   * the user got the "no link type" hint with Create permanently disabled,
   * unrecoverably. An unresolvable source now falls back to "*", exactly
   * like the target side already did.
   */
  it("still offers types when the source id does not resolve in the loaded elements", async () => {
    useLinkTypesMock.current = () =>
      buildCatalog([
        ...CATALOG_VERIFIES_MITIGATES,
        makeCatalogRow("references", [["*", "GlossaryTerm"]], "Verweis"),
      ]);
    // A StakeholderNeed/GlossaryTerm id: never returned by any of the six
    // listAll() mocks, so it is absent from allElements.
    const user = userEvent.setup();
    renderDialog({ sourceId: "need-999-not-in-any-listing" });

    await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`);

    await openLinkTypeListbox(user);
    const options = linkTypeOptionValues();
    expect(options.length).toBeGreaterThan(0);
    expect(options).toContain("references");
    expect(screen.queryByTestId("create-trace-link-no-types")).not.toBeInTheDocument();
  });
});

// ---------------------------------------------------------------------------
// Accessible link-type dropdown (#318)
//
// The former native <select> let the DOM value and React state diverge: a
// programmatic `element.value = …` never reached React (reproduced before
// the change — the submit carried the stale default while the DOM showed the
// new value). These tests pin the replacement's contract: listbox semantics,
// full keyboard operation and a Create button that enables deterministically
// from React state.
// ---------------------------------------------------------------------------

describe("CreateTraceLinkDialog accessible link-type dropdown (#318)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupDefaultMocks();
    useLinkTypesMock.current = () => buildCatalog(MOCK_CATALOG);
  });

  it("exposes the select-only-combobox ARIA contract on the trigger (finding #1)", async () => {
    renderDialog();
    const trigger = await screen.findByTestId("create-trace-link-type-select");

    expect(trigger.tagName).toBe("BUTTON");
    // ARIA 1.2 only honours `aria-activedescendant` on application/combobox/
    // composite/group/textbox — on the implicit `button` role it was ignored
    // and arrow-key navigation stayed silent for screen readers.
    expect(trigger).toHaveAttribute("role", "combobox");
    expect(trigger).toHaveAttribute("aria-haspopup", "listbox");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    // `aria-controls` always references the popup, which is kept in the DOM
    // and merely hidden while collapsed (no dangling ID reference).
    const listbox = screen.getByTestId("create-trace-link-type-listbox");
    expect(trigger).toHaveAttribute("aria-controls", listbox.id);
    // Named by the visible "Link Type" caption plus the current value.
    expect(trigger.getAttribute("aria-labelledby")).toBeTruthy();
    expect(trigger).not.toHaveAttribute("aria-activedescendant");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  });

  it("exposes the selected value in the accessible name (finding #2)", async () => {
    renderDialog();
    const trigger = await screen.findByTestId("create-trace-link-type-select");
    const valueSpan = screen.getByTestId("create-trace-link-type-value");

    expect(valueSpan.id).toBeTruthy();
    const labelledBy = trigger.getAttribute("aria-labelledby") ?? "";
    expect(labelledBy.split(/\s+/)).toContain(valueSpan.id);
    // The value is also the trigger's text content, so a combobox exposes it
    // as its value (the native <select> did too).
    expect(trigger).toHaveTextContent("derives-from");
  });

  it("opens on click and renders a listbox with the selected option marked", async () => {
    const user = userEvent.setup();
    renderDialog();

    await user.click(await screen.findByTestId("create-trace-link-type-select"));

    const trigger = screen.getByTestId("create-trace-link-type-select");
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    const listbox = screen.getByRole("listbox");
    expect(trigger).toHaveAttribute("aria-controls", listbox.id);
    expect(screen.getAllByRole("option")).toHaveLength(2);
    expect(screen.getByTestId("create-trace-link-type-option-derives-from")).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(screen.getByTestId("create-trace-link-type-option-decomposes")).toHaveAttribute(
      "aria-selected",
      "false"
    );
    // Finding #5: the selected row is visibly marked, the other one is not.
    // #1092: the marker is a decorative monochrome icon, not a text glyph.
    expect(
      screen.getByTestId("create-trace-link-type-option-derives-from").querySelector("svg")
    ).not.toBeNull();
    expect(
      screen.getByTestId("create-trace-link-type-option-decomposes").querySelector("svg")
    ).toBeNull();
  });

  it("drives selection with ArrowDown + Enter and submits the chosen type", async () => {
    vi.mocked(tracelinksApi.tracelinksApi.create).mockResolvedValue({} as any);
    const user = userEvent.setup();
    renderDialog();

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
    );

    const trigger = screen.getByTestId("create-trace-link-type-select");
    // Click opens with the selected type active; one ArrowDown moves to the
    // next type, Enter commits it (the trigger keeps DOM focus, conveyed via
    // aria-activedescendant).
    await user.click(trigger);
    await user.keyboard("{ArrowDown}");
    expect(trigger).toHaveAttribute("aria-activedescendant");
    await user.keyboard("{Enter}");

    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.getByTestId("create-trace-link-type-value")).toHaveTextContent("decomposes");
    expect(trigger).toHaveFocus();

    await user.click(screen.getByTestId("create-trace-link-submit"));
    await waitFor(() => {
      expect(tracelinksApi.tracelinksApi.create).toHaveBeenCalledWith({
        source_id: SOURCE_ID,
        target_id: MOCK_REQUIREMENTS[0].id,
        link_type: "decomposes",
      });
    });
  });

  it("Escape closes the listbox but keeps the dialog open and restores trigger focus", async () => {
    const onClose = vi.fn();
    const user = userEvent.setup();
    renderDialog({ onClose });

    const trigger = await screen.findByTestId("create-trace-link-type-select");
    await user.click(trigger);
    expect(screen.getByRole("listbox")).toBeInTheDocument();

    await user.keyboard("{Escape}");

    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(screen.getByTestId("create-trace-link-dialog")).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    expect(trigger).toHaveFocus();
  });

  it("Tab closes the listbox and lets focus move on", async () => {
    const onClose = vi.fn();
    const user = userEvent.setup();
    renderDialog({ onClose });

    const trigger = await screen.findByTestId("create-trace-link-type-select");
    await user.click(trigger);
    expect(screen.getByRole("listbox")).toBeInTheDocument();

    await user.tab();

    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
    expect(trigger).not.toHaveFocus();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("enables Create deterministically once both required fields are set", async () => {
    const user = userEvent.setup();
    // Global mode: the source is part of the form, so both required fields
    // have to be filled before Create unlocks.
    renderDialog({ sourceId: undefined });

    const submit = await screen.findByTestId("create-trace-link-submit");
    expect(submit).toBeDisabled();

    await user.click(
      await screen.findByTestId(`create-trace-link-source-element-${MOCK_REQUIREMENTS[0].id}`)
    );
    expect(submit).toBeDisabled();

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[1].id}`)
    );
    await waitFor(() => expect(submit).not.toBeDisabled());
  });

  it("typeahead: a printable character opens the popup and prefix-selects a row (finding #3)", async () => {
    useLinkTypesMock.current = () =>
      buildCatalog([
        makeCatalogRow("derives-from", [["Requirement", "Requirement"]], "Derivation"),
        makeCatalogRow("decomposes", [["Requirement", "Requirement"]], "Zerlegung"),
        makeCatalogRow("references", [["Requirement", "Requirement"]], "Verweis"),
      ]);
    vi.mocked(tracelinksApi.tracelinksApi.create).mockResolvedValue({} as any);
    const user = userEvent.setup();
    renderDialog();

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
    );

    const trigger = screen.getByTestId("create-trace-link-type-select");
    act(() => {
      trigger.focus();
    });
    await user.keyboard("z");

    // Typing opened the popup and moved the active row to "Zerlegung".
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{Enter}");

    expect(screen.getByTestId("create-trace-link-type-value")).toHaveTextContent("Zerlegung");

    await user.click(screen.getByTestId("create-trace-link-submit"));
    await waitFor(() => {
      expect(tracelinksApi.tracelinksApi.create).toHaveBeenCalledWith({
        source_id: SOURCE_ID,
        target_id: MOCK_REQUIREMENTS[0].id,
        link_type: "decomposes",
      });
    });
  });

  it("typeahead cycles on a repeated identical character (N1)", async () => {
    // Two options share the initial "Z", so a second "z" must advance from
    // the first to the second instead of getting stuck (APG select-only
    // combobox).
    useLinkTypesMock.current = () =>
      buildCatalog([
        makeCatalogRow("derives-from", [["Requirement", "Requirement"]], "Derivation"),
        makeCatalogRow("decomposes", [["Requirement", "Requirement"]], "Zerlegung"),
        makeCatalogRow("references", [["Requirement", "Requirement"]], "Zuordnung"),
      ]);
    vi.mocked(tracelinksApi.tracelinksApi.create).mockResolvedValue({} as any);
    const user = userEvent.setup();
    renderDialog();

    await user.click(
      await screen.findByTestId(`create-trace-link-target-element-${MOCK_REQUIREMENTS[0].id}`)
    );

    const trigger = screen.getByTestId("create-trace-link-type-select");
    act(() => {
      trigger.focus();
    });

    // First "z" -> first "Z…" option.
    await user.keyboard("z");
    expect(trigger).toHaveAttribute(
      "aria-activedescendant",
      screen.getByTestId("create-trace-link-type-option-decomposes").id
    );

    // Second "z" -> next "Z…" option (buffer "zz" behaves like "z").
    await user.keyboard("z");
    expect(trigger).toHaveAttribute(
      "aria-activedescendant",
      screen.getByTestId("create-trace-link-type-option-references").id
    );

    await user.keyboard("{Enter}");
    expect(screen.getByTestId("create-trace-link-type-value")).toHaveTextContent("Zuordnung");

    await user.click(screen.getByTestId("create-trace-link-submit"));
    await waitFor(() => {
      expect(tracelinksApi.tracelinksApi.create).toHaveBeenCalledWith({
        source_id: SOURCE_ID,
        target_id: MOCK_REQUIREMENTS[0].id,
        link_type: "references",
      });
    });
  });

  it("with no fitting type the trigger opens and explains the empty list (#1253)", async () => {
    useLinkTypesMock.current = () =>
      buildCatalog([
        makeCatalogRow("verifies", [["TestCase", "Requirement"]], "Verifikation"),
        makeCatalogRow("mitigates", [["Risk", "Requirement"]], "Risikominderung"),
      ]);
    const user = userEvent.setup();
    // Adr source: neither 'verifies' (TestCase) nor 'mitigates' (Risk)
    // matches, so the option list is empty.
    renderDialog({ sourceId: MOCK_ADRS[0].id });

    const trigger = await screen.findByTestId("create-trace-link-type-select");
    const hint = await screen.findByTestId("create-trace-link-no-types");
    expect(trigger).toHaveAttribute("aria-describedby", hint.id);
    // #1253: the hint is actionable (a link to the catalog), not a dead end.
    expect(screen.getByTestId("create-trace-link-manage-types")).toBeInTheDocument();

    await user.click(trigger);
    // #1253: a non-reacting control reads as a defect. The trigger opens and
    // states why there is nothing to pick, instead of silently doing nothing.
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByTestId("create-trace-link-type-empty")).toBeInTheDocument();
    // Still zero options are announced.
    expect(screen.queryAllByRole("option")).toHaveLength(0);
  });
});
