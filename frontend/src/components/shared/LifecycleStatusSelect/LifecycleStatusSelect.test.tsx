import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { LifecycleStatusSelect } from "./LifecycleStatusSelect";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
}));

describe("LifecycleStatusSelect (#2223)", () => {
  it("renders the three lifecycle values as one axis", () => {
    render(
      <LifecycleStatusSelect
        value="active"
        onChange={() => undefined}
        testIdPrefix="req-list"
      />,
    );
    const select = screen.getByTestId("req-list-lifecycle");
    expect(select).toHaveValue("active");
    expect(
      Array.from((select as HTMLSelectElement).options).map((o) => o.value),
    ).toEqual(["active", "all", "outdated"]);
  });

  it("reports a change", async () => {
    const onChange = vi.fn();
    render(
      <LifecycleStatusSelect
        value="active"
        onChange={onChange}
        testIdPrefix="req-list"
      />,
    );
    await userEvent.selectOptions(
      screen.getByTestId("req-list-lifecycle"),
      "outdated",
    );
    expect(onChange).toHaveBeenCalledWith("outdated");
  });
});
