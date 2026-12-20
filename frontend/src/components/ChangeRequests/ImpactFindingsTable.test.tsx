/**
 * Plan S6.4 / S6.15 — ImpactFindingsTable.
 *
 * The finding row states the *effective* decision; the chain row states where it
 * came from. Three things are easy to get silently wrong and are pinned here:
 *
 *   1. a chain with no own disposition is rendered as "Effective (inherited)",
 *      a chain with one as "Override" — not the other way round;
 *   2. `inherited_from_run_id` is surfaced as "carried over from a previous
 *      run" (the id itself is audit provenance, not reader copy);
 *   3. **no raw artifact UUID reaches the DOM.** The server resolves hop
 *      metadata in one bulk lookup; when it cannot (deleted artifact) the hop
 *      says "Unknown artifact" instead of leaking an opaque id.
 */

import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, opts?: unknown): string => {
      if (typeof opts === "string") return opts;
      if (opts && typeof opts === "object") {
        const o = opts as Record<string, unknown>;
        if (typeof o.shown !== "undefined") return `${key}:${o.shown}/${o.total}`;
        if (typeof o.count === "number") return `${key}:${o.count}`;
        if (typeof o.index !== "undefined") return `${key}:${o.index}`;
      }
      return key;
    },
    i18n: { language: "de" },
  }),
}));

import type { ImpactChain, ImpactFinding } from "../../api/change-requests";
import { ImpactFindingsTable } from "./ImpactFindingsTable";

const UUID = "3f7a1c92-0000-4000-8000-000000000001";

function makeChain(over: Partial<ImpactChain> = {}): ImpactChain {
  return {
    id: "chain-row-1",
    path_hash: "hash-1",
    weight: 0.9,
    path: [
      {
        artifact_id: UUID,
        uid: "REQ-L1-007",
        title: "Export must be CSV",
        link_type: "verifies",
        direction: "incoming",
        suspect: false,
        weight: 1,
      },
    ],
    disposition: null,
    effective_disposition: "open",
    version: 1,
    inherited_from_run_id: null,
    ...over,
  };
}

function makeFinding(over: Partial<ImpactFinding> = {}): ImpactFinding {
  return {
    id: "finding-row-1",
    artifact_id: "finding-artifact-1",
    entity_id: "entity-1",
    entity_type: "TestCase",
    uid: "TC-12",
    title: "Export test",
    hop_distance: 1,
    weight: 0.9,
    severity: "blocking",
    origin: "deterministic",
    via_link_types: ["verifies"],
    chains: [makeChain()],
    disposition: "open",
    effective_disposition: "open",
    version: 1,
    gate_open: true,
    inherited_from_run_id: null,
    rationale: "",
    ...over,
  };
}

function renderTable(props: Partial<Parameters<typeof ImpactFindingsTable>[0]> = {}) {
  return render(
    <ImpactFindingsTable
      findings={[makeFinding()]}
      totalCount={1}
      truncated={false}
      canDispose={false}
      canAdopt={false}
      disposeReason="changeRequests.gate.dispose"
      adoptReason="changeRequests.gate.adopt"
      {...props}
    />
  );
}

describe("ImpactFindingsTable — severities and gating", () => {
  it("labels severity in text as well as colour", () => {
    renderTable();
    const row = screen.getByTestId("cr-impact-finding-row");
    expect(within(row).getByText("changeRequests.findings.severity.blocking")).toBeInTheDocument();
  });

  it("renders no write controls for a viewer but names the missing role", () => {
    renderTable();
    expect(screen.queryByTestId("cr-impact-finding-dispose-toggle")).toBeNull();
    expect(screen.queryByTestId("cr-impact-adopt-finding")).toBeNull();
    expect(screen.getByTestId("cr-impact-dispose-reason")).toHaveTextContent(
      "changeRequests.gate.dispose"
    );
  });

  it("offers disposition to an approver and adopt to an editor", () => {
    const { unmount } = renderTable({
      canDispose: true,
      canAdopt: true,
      disposeReason: null,
      adoptReason: null,
    });
    expect(screen.getByTestId("cr-impact-finding-dispose-toggle")).toBeEnabled();
    expect(screen.getByTestId("cr-impact-adopt-finding")).toBeEnabled();
    unmount();
  });

  it("requires a note for the dismissing dispositions before calling back", async () => {
    const user = userEvent.setup();
    const onSetFindingDisposition = vi.fn();
    renderTable({
      canDispose: true,
      disposeReason: null,
      onSetFindingDisposition,
    });

    await user.click(screen.getByTestId("cr-impact-finding-dispose-toggle"));
    await user.selectOptions(
      screen.getByTestId("cr-impact-finding-disposition-select"),
      "rejected"
    );
    await user.click(screen.getByTestId("cr-impact-finding-disposition-save"));

    expect(screen.getByTestId("cr-impact-write-validation")).toHaveTextContent(
      "changeRequests.findings.noteRequired"
    );
    expect(onSetFindingDisposition).not.toHaveBeenCalled();

    await user.type(screen.getByTestId("cr-impact-finding-note"), "not applicable");
    await user.click(screen.getByTestId("cr-impact-finding-disposition-save"));
    expect(onSetFindingDisposition).toHaveBeenCalledWith(
      expect.objectContaining({ id: "finding-row-1" }),
      "rejected",
      "not applicable"
    );
  });

  it("moves focus into the finding editor and returns it to the toggle (M-1252)", async () => {
    const user = userEvent.setup();
    renderTable({ canDispose: true, disposeReason: null });

    const toggle = screen.getByTestId("cr-impact-finding-dispose-toggle");
    await user.click(toggle);
    expect(screen.getByTestId("cr-impact-finding-disposition-select")).toHaveFocus();

    await user.click(screen.getByTestId("cr-impact-finding-disposition-cancel"));
    expect(screen.queryByTestId("cr-impact-finding-disposition-select")).toBeNull();
    expect(toggle).toHaveFocus();
  });

  it("moves focus into the chain editor and returns it to the chain toggle (M-1252)", async () => {
    const user = userEvent.setup();
    renderTable({ canDispose: true, disposeReason: null });

    await user.click(screen.getByTestId("cr-impact-chain-toggle"));
    const toggle = screen.getByTestId("cr-impact-chain-dispose-toggle");
    await user.click(toggle);
    expect(screen.getByTestId("cr-impact-chain-disposition-select")).toHaveFocus();

    await user.click(screen.getByTestId("cr-impact-chain-disposition-cancel"));
    expect(screen.queryByTestId("cr-impact-chain-disposition-select")).toBeNull();
    expect(toggle).toHaveFocus();
  });
});

describe("ImpactFindingsTable — chains", () => {
  it("marks a chain without its own disposition as effective (inherited)", async () => {
    const user = userEvent.setup();
    renderTable();
    expect(screen.queryByTestId("cr-impact-chains")).toBeNull();

    const toggle = screen.getByTestId("cr-impact-chain-toggle");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await user.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const inherited = screen.getByTestId("cr-impact-chain-inherited");
    expect(inherited).toHaveTextContent("changeRequests.findings.chains.effectiveInherited");
    expect(inherited).toHaveTextContent("changeRequests.findings.disposition.open");
    expect(screen.queryByTestId("cr-impact-chain-override")).toBeNull();
  });

  it("marks a chain with its own disposition as override", async () => {
    const user = userEvent.setup();
    renderTable({
      findings: [
        makeFinding({
          disposition: "open",
          chains: [makeChain({ disposition: "accepted", effective_disposition: "accepted" })],
        }),
      ],
    });
    await user.click(screen.getByTestId("cr-impact-chain-toggle"));

    const override = screen.getByTestId("cr-impact-chain-override");
    expect(override).toHaveTextContent("changeRequests.findings.chains.override");
    expect(override).toHaveTextContent("changeRequests.findings.disposition.accepted");
    expect(screen.queryByTestId("cr-impact-chain-inherited")).toBeNull();
  });

  it("surfaces inherited_from_run_id as carried over, not as an id", async () => {
    const user = userEvent.setup();
    renderTable({
      findings: [
        makeFinding({
          inherited_from_run_id: "11111111-2222-4333-8444-555555555555",
          chains: [makeChain({ inherited_from_run_id: "11111111-2222-4333-8444-555555555555" })],
        }),
      ],
    });
    await user.click(screen.getByTestId("cr-impact-chain-toggle"));

    const region = screen.getByTestId("cr-impact-chains");
    expect(region).toHaveTextContent("changeRequests.findings.chains.inheritedFrom");
    expect(region.textContent).not.toContain("11111111-2222-4333-8444-555555555555");
  });

  it("never renders a raw artifact UUID, not even for an unresolvable hop", async () => {
    const user = userEvent.setup();
    renderTable({
      findings: [
        makeFinding({
          chains: [
            makeChain({
              path: [
                {
                  artifact_id: UUID,
                  uid: null,
                  title: null,
                  link_type: "verifies",
                  direction: "incoming",
                  suspect: false,
                  weight: 1,
                },
              ],
            }),
          ],
        }),
      ],
    });
    await user.click(screen.getByTestId("cr-impact-chain-toggle"));

    const hop = screen.getByTestId("cr-impact-hop");
    expect(hop).toHaveTextContent("changeRequests.findings.chains.unknownArtifact");
    expect(screen.getByTestId("cr-impact-chains").textContent).not.toContain(UUID);
  });

  it("keeps every multi-hop chain free of opaque ids (S6.15 bulk ink)", async () => {
    const user = userEvent.setup();
    const second = "3f7a1c92-0000-4000-8000-000000000002";
    renderTable({
      findings: [
        makeFinding({
          chains: [
            makeChain({
              path: [
                {
                  artifact_id: UUID,
                  uid: "REQ-L1-007",
                  title: "Export must be CSV",
                  link_type: "verifies",
                  direction: "incoming",
                  suspect: false,
                  weight: 1,
                },
                {
                  artifact_id: second,
                  uid: "ARCH-004",
                  title: "Export component",
                  link_type: "allocated-to",
                  direction: "outgoing",
                  suspect: false,
                  weight: 0.6,
                },
              ],
            }),
          ],
        }),
      ],
    });
    await user.click(screen.getByTestId("cr-impact-chain-toggle"));

    const hops = screen.getAllByTestId("cr-impact-hop");
    expect(hops).toHaveLength(2);
    expect(hops[0]).toHaveTextContent("REQ-L1-007");
    expect(hops[1]).toHaveTextContent("ARCH-004");
    // The server resolved uid/title in one bulk lookup; none of the ids it
    // used as a key may leak into the rendered chain.
    const uuidPattern = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;
    for (const hop of hops) {
      expect(hop.textContent ?? "").not.toMatch(uuidPattern);
    }
  });
});

describe("ImpactFindingsTable — caps", () => {
  it("names the truncation with shown/total", () => {
    renderTable({ truncated: true, totalCount: 12 });
    expect(screen.getByTestId("cr-impact-findings-truncated")).toHaveTextContent(
      "changeRequests.findings.truncated:1/12"
    );
  });

  it("renders the no-findings state when the page is empty", () => {
    renderTable({ findings: [], totalCount: 0 });
    expect(screen.getByTestId("cr-impact-state-no-findings")).toBeInTheDocument();
    expect(screen.queryByTestId("cr-impact-finding-row")).toBeNull();
  });
});
