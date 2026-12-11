/**
 * use-architecture-create.test.tsx
 *
 * GitHub #2353: the inline create dialog used to hardcode
 * `element_type: "component"` and had no parent picker. The hook owns the
 * payload precedence (the tree's "+ child" parent must keep winning over the
 * dialog's selection) and the reset contract, so both are exercised here
 * directly instead of only through the route.
 */

import { act, renderHook } from "@testing-library/react";
import type { TFunction } from "i18next";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { architectureApi } from "../../api/architecture";
import type { ArchitectureElement } from "../../types";
import { useArchitectureCreate } from "./use-architecture-create";

vi.mock("../../api/architecture", () => ({
  architectureApi: { create: vi.fn() },
}));

vi.mock("../../api/client", () => ({
  extractApiErrorMessage: vi.fn(() => null),
}));

const t = ((key: string) => key) as unknown as TFunction;

function renderCreateHook() {
  const options = {
    workspaceId: "ws-1",
    t,
    refresh: vi.fn(),
    navigate: vi.fn(),
    validation: {
      validate: vi.fn(() => [] as readonly string[]),
      focusFirstInvalid: vi.fn(),
    },
    onError: vi.fn(),
  };
  return { ...renderHook(() => useArchitectureCreate(options)), options };
}

function createdElement(): ArchitectureElement {
  return { id: "arch-new" } as ArchitectureElement;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("useArchitectureCreate — element type and parent (GitHub #2353)", () => {
  it("starts from the pre-#2353 defaults", () => {
    const { result } = renderCreateHook();

    expect(result.current.newElementType).toBe("component");
    expect(result.current.selectedParentId).toBeNull();
    expect(result.current.parentFilter).toBe("");
  });

  it("sends the chosen element type and parent to architectureApi.create", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce(createdElement());
    const { result } = renderCreateHook();

    act(() => {
      result.current.setNewElementType("function");
      result.current.setSelectedParentId("arch-2");
      // The filter is a view concern only and must never reach the payload.
      result.current.setParentFilter("auth");
    });
    await act(async () => {
      await result.current.handleCreate(undefined, "New function", undefined);
    });

    expect(architectureApi.create).toHaveBeenCalledWith(
      expect.objectContaining({ element_type: "function", parent_id: "arch-2" })
    );
    const payload = vi.mocked(architectureApi.create).mock.calls[0]![0];
    expect(payload).not.toHaveProperty("parent_filter");
  });

  it("keeps the default payload identical: component and no parent_id", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce(createdElement());
    const { result } = renderCreateHook();

    await act(async () => {
      await result.current.handleCreate(undefined, "New element", "");
    });

    const payload = vi.mocked(architectureApi.create).mock.calls[0]![0];
    expect(payload.element_type).toBe("component");
    expect(payload.parent_id).toBeUndefined();
  });

  it("lets the tree's explicit parent win over the dialog's selection", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce(createdElement());
    const { result } = renderCreateHook();

    act(() => {
      result.current.setSelectedParentId("dialog-parent");
    });
    await act(async () => {
      // The "+ child" action passes the clicked tree node id directly.
      await result.current.handleCreate("tree-parent", "New element", "");
    });

    expect(architectureApi.create).toHaveBeenCalledWith(
      expect.objectContaining({ parent_id: "tree-parent" })
    );
  });

  it("resets type, parent and filter on cancel and on reopen", () => {
    const { result } = renderCreateHook();

    act(() => {
      result.current.openCreateForm();
      result.current.setNewElementType("module");
      result.current.setSelectedParentId("arch-2");
      result.current.setParentFilter("auth");
    });
    act(() => result.current.handleCancelCreate());

    expect(result.current.newElementType).toBe("component");
    expect(result.current.selectedParentId).toBeNull();
    expect(result.current.parentFilter).toBe("");

    act(() => {
      result.current.setNewElementType("function");
      result.current.setSelectedParentId("arch-3");
    });
    act(() => result.current.openCreateForm());

    expect(result.current.newElementType).toBe("component");
    expect(result.current.selectedParentId).toBeNull();
  });

  it("resets type, parent and filter after a successful create", async () => {
    vi.mocked(architectureApi.create).mockResolvedValueOnce(createdElement());
    const { result } = renderCreateHook();

    act(() => {
      result.current.setNewElementType("function");
      result.current.setSelectedParentId("arch-2");
      result.current.setParentFilter("auth");
    });
    await act(async () => {
      await result.current.handleCreate(undefined, "New function", "");
    });

    expect(result.current.showCreateForm).toBe(false);
    expect(result.current.newElementType).toBe("component");
    expect(result.current.selectedParentId).toBeNull();
    expect(result.current.parentFilter).toBe("");
  });

  it("keeps the values after a rejected create so the user can correct them", async () => {
    vi.mocked(architectureApi.create).mockRejectedValueOnce({
      error: { code: "VALIDATION_ERROR", message: "Validation failed." },
    });
    const { result } = renderCreateHook();

    act(() => {
      result.current.setNewElementType("function");
      result.current.setSelectedParentId("arch-2");
    });
    await act(async () => {
      await result.current.handleCreate(undefined, "New function", "");
    });

    expect(result.current.newElementType).toBe("function");
    expect(result.current.selectedParentId).toBe("arch-2");
  });
});
