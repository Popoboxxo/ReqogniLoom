/**
 * #2222 — list-toolbar slot contract guard.
 *
 * Two layers:
 *
 *  1. Static matrix guard (source level, no rendering): every one of the 16
 *     list pages imports and renders the shared <ListToolbar>; every other
 *     consumer of the toolbar is on the explicit allow-list; every optional
 *     slot omission carries a registered deviation.
 *  2. Component contract (rendering level): the shared toolbar exposes
 *     `data-testid="list-toolbar"` plus one `data-slot` per occupied slot, in
 *     the fixed documented order, and the lifecycle toggle is rendered INSIDE
 *     the toolbar.
 *
 * A new list page that hand-rolls its own toolbar (or a new <ListToolbar>
 * consumer that is not registered here) fails this suite.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { render, screen, within } from "@testing-library/react";
import "../i18n/index";

import {
  LIST_PAGES,
  NON_LIST_TOOLBAR_CONSUMERS,
  OPTIONAL_AXES,
  REQUIRED_SLOTS,
  TOOLBAR_SLOTS,
  type ToolbarSlot,
} from "./fixtures/listToolbarMatrix";
import { ListToolbar } from "../components/shared/ListToolbar";

const COMPONENTS_DIR = resolve(__dirname, "..", "components");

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
  return file
    .slice(COMPONENTS_DIR.length + 1)
    .split("\\")
    .join("/");
}

describe("list-toolbar matrix (#2222)", () => {
  it("registers exactly the 16 list pages", () => {
    expect(LIST_PAGES).toHaveLength(16);
    expect(new Set(LIST_PAGES.map((p) => p.route)).size).toBe(16);
  });

  it.each(LIST_PAGES)("$route renders the shared <ListToolbar>", (page) => {
    const file = join(COMPONENTS_DIR, page.componentFile);
    const source = readFileSync(file, "utf8");
    expect(source).toContain("<ListToolbar");
    expect(source).toMatch(/from ["'][^"']*ListToolbar["']/);
  });

  it("every declared slot is a known slot, in contract order", () => {
    for (const page of LIST_PAGES) {
      for (const slot of page.slots) {
        expect(TOOLBAR_SLOTS, `${page.route} declares unknown slot ${slot}`).toContain(slot);
      }
      const indices = page.slots
        .filter((s) => s !== "filters")
        .map((s) => TOOLBAR_SLOTS.indexOf(s));
      expect(indices, `${page.route} slots are out of order`).toEqual(
        [...indices].sort((a, b) => a - b)
      );
      expect(new Set(page.slots).size, `${page.route} has duplicate slots`).toBe(page.slots.length);
    }
  });

  it("required slots are present or explicitly deviated", () => {
    for (const page of LIST_PAGES) {
      for (const slot of REQUIRED_SLOTS) {
        const present = page.slots.includes(slot);
        const deviated = page.deviation.some((d) => d.slot === slot);
        expect(present || deviated, `${page.route} is missing required slot ${slot}`).toBe(true);
      }
    }
  });

  it("a missing optional axis is only allowed through the deviation register", () => {
    for (const page of LIST_PAGES) {
      for (const axis of OPTIONAL_AXES) {
        if (page.slots.includes(axis)) continue;
        const deviation = page.deviation.find((d) => d.slot === axis);
        expect(deviation, `${page.route}: ${axis} absent without a deviation entry`).toBeDefined();
        expect(
          deviation!.reason.length,
          `${page.route}: ${axis} deviation needs a reason`
        ).toBeGreaterThan(20);
      }
      // No deviation may contradict a slot the page actually renders.
      for (const deviation of page.deviation) {
        expect(
          page.slots,
          `${page.route}: deviation ${deviation.slot} contradicts a rendered slot`
        ).not.toContain(deviation.slot);
      }
    }
  });

  it("no unregistered <ListToolbar> consumer bypasses the matrix", () => {
    const registered = new Set<string>([
      ...LIST_PAGES.map((p) => p.componentFile),
      ...NON_LIST_TOOLBAR_CONSUMERS,
      "shared/ListToolbar.tsx",
    ]);
    const importers = collectSourceFiles(COMPONENTS_DIR)
      .filter((file) => /from ["'][^"']*ListToolbar["']/.test(readFileSync(file, "utf8")))
      .map(relComponentPath);
    const unregistered = importers.filter((file) => !registered.has(file));
    expect(
      unregistered,
      `register in fixtures/listToolbarMatrix.ts: ${unregistered.join(", ")}`
    ).toEqual([]);
  });
});

describe("ListToolbar slot contract (#2222)", () => {
  function renderFullToolbar(): HTMLElement {
    render(
      <ListToolbar
        testIdPrefix="contract"
        leading={<span>Leading</span>}
        searchValue=""
        onSearchChange={() => undefined}
        searchPlaceholder="Search"
        filters={[
          {
            id: "status",
            allLabel: "All statuses",
            value: "",
            options: [{ value: "draft", label: "Draft" }],
            onChange: () => undefined,
          },
        ]}
        sortValue="default"
        sortOptions={[{ value: "default", label: "Default" }]}
        onSortChange={() => undefined}
        sortLabel="Sort by"
        viewMode={<span>View</span>}
        lifecycle={<span data-testid="lifecycle-node">Show outdated</span>}
        countLabel="12 von 48"
        primaryAction={{ label: "New", onClick: () => undefined }}
      />
    );
    return screen.getByTestId("list-toolbar");
  }

  it("declares the stable root testid and the fixed slot order", () => {
    const toolbar = renderFullToolbar();
    expect(toolbar).toBeInTheDocument();

    const order = Array.from(toolbar.querySelectorAll("[data-slot]"))
      .map((el) => el.getAttribute("data-slot"))
      .filter((slot): slot is ToolbarSlot =>
        (TOOLBAR_SLOTS as readonly string[]).includes(slot ?? "")
      );
    const expected = TOOLBAR_SLOTS.filter((slot) => order.includes(slot));
    expect(order).toEqual(expected);
  });

  it("renders the lifecycle toggle inside the toolbar, not above it", () => {
    const toolbar = renderFullToolbar();
    const lifecycle = toolbar.querySelector('[data-slot="lifecycle"]');
    expect(lifecycle).not.toBeNull();
    expect(within(lifecycle as HTMLElement).getByTestId("lifecycle-node")).toBeInTheDocument();
  });

  it("renders exactly one count slot", () => {
    const toolbar = renderFullToolbar();
    expect(toolbar.querySelectorAll('[data-slot="count"]')).toHaveLength(1);
  });

  it("keeps the per-page control testids stable", () => {
    renderFullToolbar();
    expect(screen.getByTestId("contract-search-input")).toBeInTheDocument();
    expect(screen.getByTestId("contract-filter-status")).toBeInTheDocument();
    expect(screen.getByTestId("contract-sort-select")).toBeInTheDocument();
    expect(screen.getByTestId("contract-count")).toHaveTextContent("12 von 48");
  });

  it("renders secondary actions as an overflow menu (absorbed at ≤1024px)", () => {
    const css = readFileSync(join(COMPONENTS_DIR, "shared", "ListToolbar.module.css"), "utf8");
    // The narrow-width rule hides the inline secondary actions and reveals
    // the overflow trigger — that is the "overflow menu absorbs actions"
    // contract. Assert both halves of the rule exist.
    expect(css).toMatch(/@media\s*\(max-width:\s*1024px\)/);
    expect(css).toMatch(/\.secondaryInline\s*\{[^}]*display:\s*none/);
    expect(css).toMatch(/\.overflowTrigger\s*\{[^}]*display:\s*inline-flex/);
  });

  it("cannot overflow horizontally: the main row wraps and its children may shrink", () => {
    const css = readFileSync(join(COMPONENTS_DIR, "shared", "ListToolbar.module.css"), "utf8");
    const rule = (selector: string): string => {
      const match = css.match(new RegExp(`\\${selector}\\s*\\{([^}]*)\\}`));
      expect(match, `missing rule ${selector}`).not.toBeNull();
      return match![1];
    };
    expect(rule(".mainRow")).toMatch(/flex-wrap:\s*wrap/);
    expect(rule(".controls")).toMatch(/min-width:\s*0/);
    expect(rule(".searchInput")).toMatch(/min-width:\s*0/);
    expect(rule(".filtersGroup")).toMatch(/flex-wrap:\s*wrap/);
  });
});
