/**
 * M-662 (audit) — GraphNode keyboard semantics.
 *
 * The node used to declare role="button" + tabIndex=0 unconditionally while
 * its only keyboard handler (Enter/Space -> inline rename) exists in edit
 * mode: a read-only node was focusable but inert. While the rename input is
 * open it is an interactive child, which must not be nested inside a button
 * role either. Rendered through ReactFlow (Handles need its store context),
 * mirroring WorkflowEditorCanvas-a11y.test.tsx.
 */

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ReactFlow, ReactFlowProvider, type NodeTypes } from "@xyflow/react";

vi.mock("react-i18next", () => {
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});

import { GraphNode } from "./GraphNode";
import type { GraphFlowNode } from "./graph-layout";
import type { GraphNode as GraphNodeDomain } from "../../types";

const NODE_TYPES: NodeTypes = { graphNode: GraphNode };

const DOMAIN_NODE: GraphNodeDomain = {
  id: "n1",
  type: "box",
  label: "N1",
  position: { x: 0, y: 0 },
};

function renderNode(editMode: boolean): HTMLElement {
  const nodes: GraphFlowNode[] = [
    {
      id: DOMAIN_NODE.id,
      type: "graphNode",
      position: { x: 0, y: 0 },
      data: { node: DOMAIN_NODE, editMode, onRename: vi.fn() },
    },
  ];

  render(
    <ReactFlowProvider>
      <ReactFlow nodes={nodes} edges={[]} nodeTypes={NODE_TYPES} />
    </ReactFlowProvider>
  );

  return screen.getByTestId(`graph-node-${DOMAIN_NODE.id}`);
}

describe("GraphNode accessibility (M-662)", () => {
  it("is not a role=button tab stop while read-only, and Enter stays inert", () => {
    const node = renderNode(false);

    expect(node).not.toHaveAttribute("role", "button");
    expect(node).not.toHaveAttribute("tabindex", "0");

    fireEvent.keyDown(node, { key: "Enter" });
    expect(screen.queryByTestId(`graph-node-rename-${DOMAIN_NODE.id}`)).not.toBeInTheDocument();
  });

  it("exposes the rename action as an Enter/Space-operable button in edit mode", () => {
    const node = renderNode(true);

    expect(node).toHaveAttribute("role", "button");
    expect(node).toHaveAttribute("tabindex", "0");

    fireEvent.keyDown(node, { key: "Enter" });
    expect(screen.getByTestId(`graph-node-rename-${DOMAIN_NODE.id}`)).toBeInTheDocument();
  });

  it("drops role=button while the rename input (an interactive child) is open", () => {
    const node = renderNode(true);

    fireEvent.keyDown(node, { key: "Enter" });
    expect(screen.getByTestId(`graph-node-rename-${DOMAIN_NODE.id}`)).toBeInTheDocument();

    expect(node).not.toHaveAttribute("role", "button");
    expect(node).not.toHaveAttribute("tabindex", "0");
  });
});
