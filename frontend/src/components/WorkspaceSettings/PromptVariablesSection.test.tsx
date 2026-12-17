/**
 * Regression suite for the draft handling of PromptVariablesSection (H-118).
 *
 * A global-scope write cannot trust the mutation response (its state resolver
 * skips the workspace lookup), so the section refetches the catalog. That
 * reload used to clear the whole draft map and silently discarded every other
 * unsaved edit; these tests pin the narrowed behaviour: only the written
 * variable's draft is dropped.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { PromptVariableState } from "../../api/prompt-variables";
import { PromptVariablesSection } from "./PromptVariablesSection";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: unknown) => (typeof fallback === "string" ? fallback : key),
  }),
}));

const list = vi.fn();
const save = vi.fn();
const clear = vi.fn();
vi.mock("../../api/prompt-variables", () => ({
  promptVariablesApi: {
    list: (...args: unknown[]) => list(...args),
    save: (...args: unknown[]) => save(...args),
    clear: (...args: unknown[]) => clear(...args),
  },
}));

function variable(name: string, overrides: Partial<PromptVariableState> = {}): PromptVariableState {
  return {
    name,
    kind: "config",
    var_type: "int",
    description: `desc ${name}`,
    factory_default: 5,
    global_value: null,
    global_version: null,
    workspace_value: null,
    workspace_version: null,
    has_workspace_override: false,
    effective_value: 5,
    effective_scope: "factory",
    is_editable: true,
    ...overrides,
  };
}

const VARIABLES: PromptVariableState[] = [variable("max_breadth"), variable("other_var")];

describe("PromptVariablesSection draft handling (H-118)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    list.mockResolvedValue({
      variables: VARIABLES,
      count: VARIABLES.length,
      workspace_id: null,
    });
    save.mockImplementation(async (name: string, value: unknown) =>
      variable(name, {
        global_value: value,
        global_version: 1,
        effective_value: value,
        effective_scope: "global",
      })
    );
    clear.mockImplementation(async (name: string) => variable(name));
  });

  it("keeps unrelated unsaved drafts when a global-scope save reloads the catalog", async () => {
    const user = userEvent.setup();
    render(<PromptVariablesSection scope="global" />);

    const savedInput = await screen.findByTestId("prompt-variable-max_breadth-input");
    const otherInput = screen.getByTestId("prompt-variable-other_var-input");

    await user.clear(savedInput);
    await user.type(savedInput, "9");
    await user.clear(otherInput);
    await user.type(otherInput, "42");

    await user.click(screen.getByTestId("prompt-variable-max_breadth-save"));

    expect(save).toHaveBeenCalledWith("max_breadth", 9, null);
    // The global-scope write refetches for the accurate combined state ...
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    // ... the written variable's draft is gone, so the server value shows ...
    await waitFor(() =>
      expect(screen.getByTestId("prompt-variable-max_breadth-input")).toHaveValue("5")
    );
    // ... but the unrelated, unsaved draft survives the reload.
    expect(screen.getByTestId("prompt-variable-other_var-input")).toHaveValue("42");
  });
});
