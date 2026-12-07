/**
 * REQ-219 (#2214) — view-mode registry contract and discovery guard.
 *
 * Mirrors the ListToolbar matrix (#2222) in shape:
 *
 *  1. **Catalogue contract**: every named mode has a stable kebab-case ID, an
 *     i18n label/description present in DE *and* EN, a declared layout
 *     contract and (when implemented) a renderer. Reserved IDs are labelled
 *     but unavailable.
 *  2. **Pages-that-declare-it matrix**: every host page declares only modes the
 *     registry actually knows and offers; the page source mounts the shared
 *     `<ArtifactViewHost>`/`useViewMode` seam.
 *  3. **Discovery guard**: every component that renders `<SplitView>` is either
 *     a registered view-mode host or on the documented migration backlog with a
 *     reason — a new artifact page cannot silently bypass the registry.
 *  4. **Extensibility**: a dummy third mode registered at runtime renders
 *     through the same host/switch with no host-page change (acceptance
 *     criterion “dritter Modus ohne Änderung an RequirementEditors.tsx”).
 */

import { useMemo } from "react";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation } from "react-router-dom";
import { CalendarRange } from "lucide-react";

import "../i18n/index";
import de from "../i18n/locales/de.json";
import en from "../i18n/locales/en.json";
import {
  ArtifactViewHost,
  ViewModeSwitch,
  getAvailableViewModes,
  getViewModesForItemType,
  registerViewMode,
  resolveViewMode,
  unregisterViewMode,
  useViewMode,
} from "../components/ArtifactViews";
import { VIEW_MODE_CATALOG } from "../components/ArtifactViews/registry";
import {
  LEGACY_VIEW_MODE_ALIASES,
  MAX_VIEW_MODE_ASSIGNMENTS,
  parseViewModeAssignments,
  readCachedViewMode,
  readAssignedViewMode,
  viewModeStorageKey,
  withViewModeAssignment,
  writeCachedViewMode,
} from "../components/ArtifactViews/storage";
import type { ViewModeDescriptor } from "../components/ArtifactViews";
import type { AttributeItemType } from "../api/attribute-definitions";

// The grid mode's content is a self-fetching slice with its own suite; here it
// is only the occupant the registry mounts.
vi.mock("../components/shared/ArtifactTable", async (importActual) => {
  const actual = await importActual<typeof import("../components/shared/ArtifactTable")>();
  return {
    ...actual,
    ArtifactTableView: () => <div data-testid="artifact-table-view-stub" />,
  };
});

vi.mock("../api/preference-values", () => ({
  preferenceValuesApi: {
    effective: vi.fn().mockResolvedValue({ workspace_id: null, values: {} }),
    registry: vi.fn().mockResolvedValue({ keys: [] }),
    getLevel: vi.fn().mockResolvedValue({
      scope: "user",
      workspace_id: null,
      values: {},
    }),
    patchLevel: vi.fn().mockResolvedValue({
      scope: "user",
      workspace_id: null,
      values: {},
    }),
  },
}));

const COMPONENTS_DIR = resolve(__dirname, "..", "components");
const VIEW_MODE_FRAMEWORK_DIR = join(COMPONENTS_DIR, "ArtifactViews");

/** Every page that declares view modes via the registry (REQ-219 slice 1). */
const VIEW_MODE_PAGES = [
  {
    route: "/requirements",
    componentFile: "RequirementEditors/RequirementEditors.tsx",
    itemType: "Requirement" as AttributeItemType,
    modes: ["explorer", "grid"],
  },
] as const;

/**
 * Existing SplitView hosts that have not migrated yet (PO decision O4: rollout
 * “Requirements zuerst, dann seitenweise”). The reason is mandatory — the
 * guard below rejects a bare allow-list.
 */
const SPLITVIEW_MIGRATION_BACKLOG: ReadonlyArray<{
  componentFile: string;
  reason: string;
}> = [
  {
    componentFile: "AdrEditors/AdrEditors.tsx",
    reason: "REQ-219 slice 2 backlog: ADR page migrates after the Requirements pilot.",
  },
  {
    componentFile: "ArchitectureEditors/ArchitectureEditors.tsx",
    reason: "REQ-219 slice 2 backlog: architecture tree migrates after the Requirements pilot.",
  },
  {
    componentFile: "BaselinesView/BaselinesView.tsx",
    reason: "REQ-219 slice 2 backlog: baselines are a comparison surface, not an artifact list.",
  },
  {
    componentFile: "DiagramView/DiagramView.tsx",
    reason: "REQ-219 slice 2 backlog: diagrams keep their own gallery/canvas presentation.",
  },
  {
    componentFile: "Documents/Documents.tsx",
    reason: "REQ-219 slice 2 backlog: documents migrate with the reading-view work.",
  },
  {
    componentFile: "GlossaryView/GlossaryView.tsx",
    reason: "REQ-219 slice 2 backlog: glossary terms migrate after the Requirements pilot.",
  },
  {
    componentFile: "Goals/GoalsPage.tsx",
    reason: "REQ-219 slice 2 backlog: goals keep the lineage tree until then.",
  },
  {
    componentFile: "IcdView/IcdView.tsx",
    reason: "REQ-219 slice 2 backlog: ICD pages migrate after the Requirements pilot.",
  },
  {
    componentFile: "InterviewEditors/InterviewEditors.tsx",
    reason: "REQ-219 slice 2 backlog: interviews are a conversation surface with their own modes.",
  },
  {
    componentFile: "IssueEditors/IssueEditors.tsx",
    reason: "REQ-219 slice 2 backlog: issues migrate after the Requirements pilot.",
  },
  {
    componentFile: "NeedsEditors/NeedsEditors.tsx",
    reason: "REQ-219 slice 2 backlog: stakeholder needs migrate after the Requirements pilot.",
  },
  {
    componentFile: "Reviews/ReviewsView.tsx",
    reason: "REQ-219 slice 2 backlog: review queue is a work queue, not an artifact list.",
  },
  {
    componentFile: "RiskEditors/RiskEditors.tsx",
    reason: "REQ-219 slice 2 backlog: risks migrate after the Requirements pilot.",
  },
  {
    componentFile: "TestCaseEditors/TestCaseEditors.tsx",
    reason: "REQ-219 slice 2 backlog: test cases migrate after the Requirements pilot.",
  },
  {
    componentFile: "TestRuns/TestRunsList.tsx",
    reason: "REQ-219 slice 2 backlog: test runs are a result list, not an artifact list.",
  },
  {
    componentFile: "TraceabilityView/TraceabilityView.tsx",
    reason: "REQ-219 slice 2 backlog: traceability is its own analysis surface.",
  },
];

function collectSourceFiles(dir: string, out: string[] = []): string[] {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      collectSourceFiles(full, out);
    } else if (/\.(tsx|ts)$/.test(entry) && !/\.test\.(tsx|ts)$/.test(entry)) {
      out.push(full);
    }
  }
  return out;
}

function relComponentPath(file: string): string {
  return relative(COMPONENTS_DIR, file).split("\\").join("/");
}

/** Comments must not count as a `<SplitView>` render (TraceSpineFooter says so). */
function stripComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
}

function flattenKeys(value: unknown, prefix = ""): string[] {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    return [prefix];
  }
  return Object.entries(value as Record<string, unknown>).flatMap(([key, child]) =>
    flattenKeys(child, prefix ? `${prefix}.${key}` : key)
  );
}

const DE_KEYS = new Set(flattenKeys(de));
const EN_KEYS = new Set(flattenKeys(en));

const KEBAB_ID = /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/;

describe("view-mode registry contract (#2214)", () => {
  it("declares stable kebab-case IDs and a layout contract for every mode", () => {
    for (const [catalogId, mode] of Object.entries(VIEW_MODE_CATALOG)) {
      expect(mode.id, `catalogue key ${catalogId} must equal descriptor id`).toBe(catalogId);
      expect(mode.id).toMatch(KEBAB_ID);
      expect(["split", "full"]).toContain(mode.layout);
      expect(["pane", "overlay", "none"]).toContain(mode.selection);
      expect(["host", "mode", "both"]).toContain(mode.toolbar);
      expect(typeof mode.icon).toBe("object");
    }
  });

  it("every implemented mode has a renderer; reserved modes are unavailable", () => {
    for (const mode of Object.values(VIEW_MODE_CATALOG)) {
      if (mode.implemented) {
        expect(typeof mode.render, `${mode.id} must render`).toBe("function");
        expect(mode.isAvailable?.({ itemType: "Requirement" }) ?? true).toBe(true);
      } else {
        expect(mode.render, `${mode.id} is reserved and must not render`).toBeUndefined();
        expect(mode.isAvailable?.({ itemType: "Requirement" })).toBe(false);
      }
    }
  });

  it("has DE/EN labels and descriptions for every catalogue entry", () => {
    for (const mode of Object.values(VIEW_MODE_CATALOG)) {
      expect(DE_KEYS, `${mode.id} label missing in de`).toContain(mode.labelKey);
      expect(EN_KEYS, `${mode.id} label missing in en`).toContain(mode.labelKey);
      if (mode.descriptionKey) {
        expect(DE_KEYS).toContain(mode.descriptionKey);
        expect(EN_KEYS).toContain(mode.descriptionKey);
      }
    }
    expect(DE_KEYS).toContain("viewModes.switchLabel");
    expect(EN_KEYS).toContain("viewModes.switchLabel");
    expect(DE_KEYS).toContain("viewModes.overlayTitle");
    expect(EN_KEYS).toContain("viewModes.overlayTitle");
  });

  it("unknown or unavailable IDs fall back to the default mode", () => {
    const available = getAvailableViewModes(getViewModesForItemType("Requirement"), {
      itemType: "Requirement",
    });
    expect(resolveViewMode("does-not-exist", available).id).toBe("explorer");
    expect(resolveViewMode(null, available).id).toBe("explorer");
    // Reserved IDs are not offered, so they resolve to the default too.
    expect(resolveViewMode("board", available).id).toBe("explorer");
  });
});

describe("view-mode pages matrix (#2214)", () => {
  it("declares only registered, implemented modes", () => {
    for (const page of VIEW_MODE_PAGES) {
      const registered = getViewModesForItemType(page.itemType);
      for (const id of page.modes) {
        const descriptor = registered.find((mode) => mode.id === id);
        expect(descriptor, `${page.route} declares unregistered mode ${id}`).toBeDefined();
        expect(descriptor!.implemented).toBe(true);
        expect(typeof descriptor!.render).toBe("function");
      }
    }
  });

  it("every host page mounts the registry seam", () => {
    for (const page of VIEW_MODE_PAGES) {
      const source = readFileSync(join(COMPONENTS_DIR, page.componentFile), "utf8");
      expect(source, `${page.route} must mount <ArtifactViewHost>`).toContain("<ArtifactViewHost");
      expect(source, `${page.route} must resolve its modes from the registry`).toContain(
        "getViewModesForItemType"
      );
      expect(source, `${page.route} must use useViewMode`).toContain("useViewMode(");
    }
  });

  it("no SplitView host bypasses the registry unregistered", () => {
    const frameworkFiles = new Set(
      collectSourceFiles(VIEW_MODE_FRAMEWORK_DIR).map(relComponentPath)
    );
    const registeredHosts = new Set<string>(VIEW_MODE_PAGES.map((page) => page.componentFile));
    const backlog = new Map(
      SPLITVIEW_MIGRATION_BACKLOG.map((entry) => [entry.componentFile, entry.reason])
    );

    // The backlog is a documented deviation register, never a bare allow-list.
    for (const [componentFile, reason] of backlog) {
      expect(
        registeredHosts.has(componentFile),
        `${componentFile} is both registered and backlogged`
      ).toBe(false);
      expect(reason.trim().length, `${componentFile} needs a substantive reason`).toBeGreaterThan(
        20
      );
    }

    const splitViewHosts = collectSourceFiles(COMPONENTS_DIR)
      .filter((file) => {
        const rel = relComponentPath(file);
        if (frameworkFiles.has(rel)) return false;
        return /<SplitView\b/.test(stripComments(readFileSync(file, "utf8")));
      })
      .map(relComponentPath)
      .filter((rel) => rel !== "SplitView/SplitView.tsx");

    const unregistered = splitViewHosts.filter(
      (rel) => !registeredHosts.has(rel) && !backlog.has(rel)
    );
    expect(
      unregistered,
      `register in VIEW_MODE_PAGES or the migration backlog: ${unregistered.join(", ")}`
    ).toEqual([]);
  });

  it("no unregistered consumer imports the registry host/hook", () => {
    const registeredHosts = new Set<string>(VIEW_MODE_PAGES.map((page) => page.componentFile));
    const consumers = collectSourceFiles(COMPONENTS_DIR)
      .map((file) => ({ rel: relComponentPath(file), source: readFileSync(file, "utf8") }))
      .filter(
        ({ rel, source }) =>
          !rel.startsWith("ArtifactViews/") &&
          !registeredHosts.has(rel) &&
          /from\s+["'][^"']*ArtifactViews["']/.test(source)
      )
      .map(({ rel }) => rel);
    expect(consumers, `register these pages in VIEW_MODE_PAGES: ${consumers.join(", ")}`).toEqual(
      []
    );
  });

  it("no page imports the deprecated legacy toggle (alias shim only)", () => {
    // `RequirementViewToggle.tsx` survives only as the documented compatibility
    // shim for pre-#2214 test ids/storage helpers. A page importing it would
    // bypass the registry — only the shim itself may name it.
    const legacyConsumers = collectSourceFiles(COMPONENTS_DIR)
      .map((file) => ({ rel: relComponentPath(file), source: readFileSync(file, "utf8") }))
      .filter(
        ({ rel, source }) =>
          rel !== "RequirementEditors/RequirementViewToggle.tsx" &&
          /from\s+["'][^"']*RequirementViewToggle["']/.test(source)
      )
      .map(({ rel }) => rel);
    expect(
      legacyConsumers,
      `use the ArtifactViews registry instead: ${legacyConsumers.join(", ")}`
    ).toEqual([]);
  });
});

describe("view-mode storage (#2214)", () => {
  afterEach(() => {
    window.localStorage.clear();
  });

  it("maps the legacy list/table values onto named modes", () => {
    expect(LEGACY_VIEW_MODE_ALIASES.list).toBe("explorer");
    expect(LEGACY_VIEW_MODE_ALIASES.table).toBe("grid");
    window.localStorage.setItem("reqogniLoom.requirements.viewMode", "table");
    expect(readCachedViewMode("Requirement")).toBe("grid");
  });

  it("stores the ID (not an index) under the per-type key", () => {
    writeCachedViewMode("Requirement", "grid");
    expect(window.localStorage.getItem(viewModeStorageKey("Requirement"))).toBe("grid");
    expect(readCachedViewMode("Requirement")).toBe("grid");
  });

  it("round-trips per user × workspace × artifact-type assignments", () => {
    let assignments: string[] = [];
    assignments = withViewModeAssignment(assignments, "Requirement", "ws-1", "grid");
    assignments = withViewModeAssignment(assignments, "Risk", "ws-1", "explorer");
    assignments = withViewModeAssignment(assignments, "Requirement", "ws-2", "explorer");

    expect(parseViewModeAssignments(assignments).size).toBe(3);
    expect(readAssignedViewMode(assignments, "Requirement", "ws-1")).toBe("grid");
    expect(readAssignedViewMode(assignments, "Requirement", "ws-2")).toBe("explorer");
    expect(readAssignedViewMode(assignments, "Risk", "ws-1")).toBe("explorer");

    // Re-assignment replaces, it does not duplicate.
    const replaced = withViewModeAssignment(assignments, "Requirement", "ws-1", "explorer");
    expect(parseViewModeAssignments(replaced).size).toBe(3);
    expect(readAssignedViewMode(replaced, "Requirement", "ws-1")).toBe("explorer");
  });

  it("ignores malformed entries and caps the list", () => {
    expect(parseViewModeAssignments("nonsense").size).toBe(0);
    expect(parseViewModeAssignments(["", "no-separator", "=value"]).size).toBe(0);

    let assignments: string[] = [];
    for (let index = 0; index < MAX_VIEW_MODE_ASSIGNMENTS + 5; index += 1) {
      assignments = withViewModeAssignment(assignments, "Requirement", `ws-${index}`, "grid");
    }
    expect(assignments).toHaveLength(MAX_VIEW_MODE_ASSIGNMENTS);
    expect(readAssignedViewMode(assignments, "Requirement", "ws-0")).toBeNull();
  });
});

// ---------------------------------------------------------------------------
// Extensibility: a third mode registered at runtime, rendered by the same host
// ---------------------------------------------------------------------------

const DUMMY_MODE: ViewModeDescriptor = {
  id: "timeline-dummy",
  labelKey: "viewModes.timeline.label",
  descriptionKey: "viewModes.timeline.description",
  icon: CalendarRange,
  layout: "full",
  selection: "overlay",
  toolbar: "mode",
  capabilities: { filters: true },
  implemented: true,
  render: () => <div data-testid="dummy-mode-content" />,
};

function LocationProbe(): JSX.Element {
  const location = useLocation();
  return <span data-testid="location-search">{location.search}</span>;
}

function RegistryHarness({ itemType }: { itemType: AttributeItemType }): JSX.Element {
  const modes = useMemo(() => getViewModesForItemType(itemType), [itemType]);
  const view = useViewMode({ itemType, modes });
  return (
    <>
      <ViewModeSwitch
        modes={view.availableModes}
        activeId={view.activeModeId}
        onSelect={view.selectMode}
      />
      <LocationProbe />
      <ArtifactViewHost
        itemType={itemType}
        mode={view.activeMode}
        list={<p data-testid="list-slot" />}
        detail={<p data-testid="detail-slot" />}
        onCloseOverlay={() => undefined}
      />
    </>
  );
}

function renderHarness(initialEntry = "/requirements"): ReturnType<typeof render> {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <RegistryHarness itemType="Requirement" />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe("view-mode host renders every registered mode (#2214)", () => {
  afterEach(() => {
    unregisterViewMode("Requirement", DUMMY_MODE.id);
  });

  it.each(["explorer", "grid"] as const)("renders the %s mode", (modeId) => {
    renderHarness(`/requirements?view=${modeId}`);

    if (modeId === "explorer") {
      expect(screen.getByTestId("list-slot")).toBeInTheDocument();
      expect(screen.getByTestId("splitview-detail")).toBeInTheDocument();
      expect(
        within(screen.getByTestId("splitview-detail")).getByTestId("detail-slot")
      ).toBeInTheDocument();
    } else {
      const panel = screen.getByTestId("view-mode-panel-grid");
      expect(within(panel).getByTestId("artifact-table-view-stub")).toBeInTheDocument();
      expect(screen.queryByTestId("splitview-detail")).not.toBeInTheDocument();
      // The overlay is the mode's selection surface.
      expect(screen.getByTestId("view-mode-overlay")).toBeInTheDocument();
      expect(
        within(screen.getByTestId("view-mode-overlay")).getByTestId("detail-slot")
      ).toBeInTheDocument();
    }
  });

  it("offers only available modes (reserved IDs stay hidden)", () => {
    renderHarness();
    const toggle = screen.getByTestId("view-mode-switch");
    expect(within(toggle).getByTestId("view-mode-explorer")).toBeInTheDocument();
    expect(within(toggle).getByTestId("view-mode-grid")).toBeInTheDocument();
    for (const reserved of ["board", "matrix", "timeline", "graph", "gallery"]) {
      expect(within(toggle).queryByTestId(`view-mode-${reserved}`)).not.toBeInTheDocument();
    }
  });

  it("a third mode registered at runtime renders with no host change", async () => {
    const user = userEvent.setup();
    registerViewMode("Requirement", DUMMY_MODE);

    renderHarness();

    const toggle = screen.getByTestId("view-mode-switch");
    const dummyButton = within(toggle).getByTestId("view-mode-timeline-dummy");
    expect(dummyButton).toHaveAttribute("aria-pressed", "false");

    await user.click(dummyButton);

    expect(dummyButton).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("view-mode-panel-timeline-dummy")).toBeInTheDocument();
    expect(screen.getByTestId("dummy-mode-content")).toBeInTheDocument();
    // URL (?view=<id>) and the device cache both carry the named ID.
    expect(screen.getByTestId("location-search").textContent).toContain("view=timeline-dummy");
    expect(window.localStorage.getItem(viewModeStorageKey("Requirement"))).toBe("timeline-dummy");
  });
});
