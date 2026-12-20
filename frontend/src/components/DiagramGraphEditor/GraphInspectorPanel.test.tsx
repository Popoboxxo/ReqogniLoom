/**
 * GH-353 Task 8 — GraphInspectorPanel: node/edge property editing and the
 * artifact-ref picker (Task 8 brief: "search/select against the known
 * artifact types from Task 1's table").
 */
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

vi.mock("react-i18next", () => {
  const t = (key: string, fallbackOrOptions?: string | Record<string, unknown>): string =>
    typeof fallbackOrOptions === "string" ? fallbackOrOptions : key;
  return { useTranslation: () => ({ t }) };
});

import { GraphInspectorPanel } from "./GraphInspectorPanel";
import type { GraphFlowEdge, GraphFlowNode } from "./graph-layout";
import type { GraphNode } from "../../types";

function makeFlowNode(node: GraphNode): GraphFlowNode {
  return {
    id: node.id,
    type: "graphNode",
    position: node.position,
    data: { node },
  };
}

const EDGES: GraphFlowEdge[] = [];

describe("GraphInspectorPanel — artifact-ref picker", () => {
  it("defaults the entity-type select to the first known artifact type when no ref is set", () => {
    const node: GraphNode = { id: "n1", type: "box", label: "N1", position: { x: 0, y: 0 } };
    render(
      <GraphInspectorPanel
        nodes={[makeFlowNode(node)]}
        edges={EDGES}
        selection={{ kind: "node", id: "n1" }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={vi.fn()}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    expect(screen.getByTestId("graph-inspector-artifact-entity-type")).toHaveValue("Requirement");
    expect(screen.getByTestId("graph-inspector-artifact-id")).toHaveValue("");
    // No ref yet -> the "unlinked" hint shows, not the clear button.
    expect(screen.queryByTestId("graph-inspector-artifact-clear")).not.toBeInTheDocument();
  });

  it("picking an entity type and typing a complete id patches the node's artifact_ref", () => {
    const node: GraphNode = { id: "n1", type: "box", label: "N1", position: { x: 0, y: 0 } };
    const onUpdateNode = vi.fn();
    render(
      <GraphInspectorPanel
        nodes={[makeFlowNode(node)]}
        edges={EDGES}
        selection={{ kind: "node", id: "n1" }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={onUpdateNode}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    // I3 (final review) + M-933: with no id typed yet, picking an entity type
    // must NOT emit anything at all — neither a save-blocking `{ id: "" }` nor
    // an `artifact_ref: undefined` that would drop an existing link.
    fireEvent.change(screen.getByTestId("graph-inspector-artifact-entity-type"), {
      target: { value: "ArchitectureElement" },
    });
    expect(onUpdateNode).not.toHaveBeenCalled();

    fireEvent.change(screen.getByTestId("graph-inspector-artifact-id"), {
      target: { value: "3fa85f64-5717-4562-b3fc-2c963f66afa6" },
    });
    expect(onUpdateNode).toHaveBeenLastCalledWith("n1", {
      artifact_ref: {
        entity_type: "ArchitectureElement",
        id: "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      },
    });
  });

  it("I3 (final review) + M-933: typing a partial/invalid id never emits anything, and preserves what was typed in the field", () => {
    const node: GraphNode = { id: "n1", type: "box", label: "N1", position: { x: 0, y: 0 } };
    const onUpdateNode = vi.fn();
    render(
      <GraphInspectorPanel
        nodes={[makeFlowNode(node)]}
        edges={EDGES}
        selection={{ kind: "node", id: "n1" }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={onUpdateNode}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    fireEvent.change(screen.getByTestId("graph-inspector-artifact-id"), {
      target: { value: "3fa85f64-not-a-full-uuid" },
    });

    // M-933: an invalid/partial id must never be committed (neither as a
    // partial ref, which validate_node_graph rejects, nor as `undefined`,
    // which would silently drop the existing link).
    expect(onUpdateNode).not.toHaveBeenCalled();
    // The input itself must still show exactly what the user typed.
    expect(screen.getByTestId("graph-inspector-artifact-id")).toHaveValue(
      "3fa85f64-not-a-full-uuid"
    );
  });

  it("M-933: editing the id of an existing ref never clears the link before a complete UUID is typed", () => {
    const node: GraphNode = {
      id: "n1",
      type: "box",
      label: "N1",
      position: { x: 0, y: 0 },
      artifact_ref: { entity_type: "Risk", id: "3fa85f64-5717-4562-b3fc-2c963f66afa6" },
    };
    const onUpdateNode = vi.fn();
    render(
      <GraphInspectorPanel
        nodes={[makeFlowNode(node)]}
        edges={EDGES}
        selection={{ kind: "node", id: "n1" }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={onUpdateNode}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    const idInput = screen.getByTestId("graph-inspector-artifact-id");
    // Backspace down to a partial id, keystroke by keystroke.
    const full = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
    for (let len = full.length - 1; len > 0; len -= 1) {
      fireEvent.change(idInput, { target: { value: full.slice(0, len) } });
    }

    expect(onUpdateNode).not.toHaveBeenCalled();
  });

  it("I2 (final review): the entity-type picker never offers GlossaryTerm — it has no backing Artifact and can never resolve", () => {
    const node: GraphNode = { id: "n1", type: "box", label: "N1", position: { x: 0, y: 0 } };
    render(
      <GraphInspectorPanel
        nodes={[makeFlowNode(node)]}
        edges={EDGES}
        selection={{ kind: "node", id: "n1" }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={vi.fn()}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    const options = Array.from(
      screen.getByTestId("graph-inspector-artifact-entity-type").querySelectorAll("option")
    ).map((o) => o.getAttribute("value"));
    expect(options).not.toContain("GlossaryTerm");
  });

  it("shows the clear button once a ref is set, and clearing removes it", () => {
    const node: GraphNode = {
      id: "n1",
      type: "box",
      label: "N1",
      position: { x: 0, y: 0 },
      artifact_ref: { entity_type: "Risk", id: "3fa85f64-5717-4562-b3fc-2c963f66afa6" },
    };
    const onUpdateNode = vi.fn();
    render(
      <GraphInspectorPanel
        nodes={[makeFlowNode(node)]}
        edges={EDGES}
        selection={{ kind: "node", id: "n1" }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={onUpdateNode}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    expect(screen.getByTestId("graph-inspector-artifact-entity-type")).toHaveValue("Risk");
    const clearBtn = screen.getByTestId("graph-inspector-artifact-clear");
    fireEvent.click(clearBtn);
    expect(onUpdateNode).toHaveBeenCalledWith("n1", { artifact_ref: undefined });
  });

  it("disables the picker fields outside edit mode", () => {
    const node: GraphNode = { id: "n1", type: "box", label: "N1", position: { x: 0, y: 0 } };
    render(
      <GraphInspectorPanel
        nodes={[makeFlowNode(node)]}
        edges={EDGES}
        selection={{ kind: "node", id: "n1" }}
        onSelect={vi.fn()}
        editMode={false}
        onUpdateNode={vi.fn()}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    expect(screen.getByTestId("graph-inspector-artifact-entity-type")).toBeDisabled();
    expect(screen.getByTestId("graph-inspector-artifact-id")).toBeDisabled();
  });

  it("shows the empty prompt when nothing is selected", () => {
    render(
      <GraphInspectorPanel
        nodes={[]}
        edges={EDGES}
        selection={{ kind: "none" }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={vi.fn()}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );

    expect(screen.queryByTestId("graph-inspector-artifact-entity-type")).not.toBeInTheDocument();
  });
});

describe("GraphInspectorPanel — group hierarchy guards", () => {
  const GROUP_A: GraphNode = {
    id: "g1",
    type: "group",
    label: "Group A",
    position: { x: 0, y: 0 },
  };
  const GROUP_B: GraphNode = {
    id: "g2",
    type: "group",
    label: "Group B",
    position: { x: 0, y: 0 },
    parent_id: "g1",
  };
  const GROUP_C: GraphNode = {
    id: "g3",
    type: "group",
    label: "Group C",
    position: { x: 0, y: 0 },
    parent_id: "g2",
  };

  function renderPanel(nodes: GraphNode[], selectedId: string, onUpdateNode = vi.fn()) {
    render(
      <GraphInspectorPanel
        nodes={nodes.map(makeFlowNode)}
        edges={EDGES}
        selection={{ kind: "node", id: selectedId }}
        onSelect={vi.fn()}
        editMode
        onUpdateNode={onUpdateNode}
        onUpdateEdge={vi.fn()}
        onDeleteNode={vi.fn()}
        onDeleteEdge={vi.fn()}
      />
    );
    return onUpdateNode;
  }

  it("M-928: changing a group's type away from group clears its children's parent_id", () => {
    const child: GraphNode = {
      id: "c1",
      type: "box",
      label: "Child",
      position: { x: 0, y: 0 },
      parent_id: "g1",
    };
    const onUpdateNode = renderPanel([GROUP_A, child], "g1");

    fireEvent.change(screen.getByTestId("graph-inspector-node-type"), {
      target: { value: "box" },
    });

    expect(onUpdateNode).toHaveBeenCalledWith("g1", { type: "box" });
    // The dangling reference would be rejected by the backend validator on
    // every save; it has to be cleared in the same edit.
    expect(onUpdateNode).toHaveBeenCalledWith("c1", { parent_id: null });
  });

  it("M-928: changing the type to group leaves children untouched", () => {
    const child: GraphNode = {
      id: "c1",
      type: "box",
      label: "Child",
      position: { x: 0, y: 0 },
      parent_id: "g1",
    };
    const onUpdateNode = renderPanel([GROUP_A, child], "g1");

    fireEvent.change(screen.getByTestId("graph-inspector-node-type"), {
      target: { value: "group" },
    });

    expect(onUpdateNode).toHaveBeenCalledTimes(1);
    expect(onUpdateNode).toHaveBeenCalledWith("g1", { type: "group" });
  });

  it("M-929: the parent select excludes the node itself and all its descendants", () => {
    const unrelated: GraphNode = {
      id: "g4",
      type: "group",
      label: "Group D",
      position: { x: 0, y: 0 },
    };
    renderPanel([GROUP_A, GROUP_B, GROUP_C, unrelated], "g1");

    const options = Array.from(
      screen.getByTestId("graph-inspector-node-parent").querySelectorAll("option")
    ).map((o) => o.getAttribute("value"));

    // "" is the explicit "no parent" option; g2/g3 would close a cycle.
    expect(options).toEqual(["", "g4"]);
  });

  it("M-929: an ancestor stays an allowed parent (only descendants are excluded)", () => {
    renderPanel([GROUP_A, GROUP_B, GROUP_C], "g3");

    const options = Array.from(
      screen.getByTestId("graph-inspector-node-parent").querySelectorAll("option")
    ).map((o) => o.getAttribute("value"));

    expect(options).toEqual(["", "g1", "g2"]);
  });
});
