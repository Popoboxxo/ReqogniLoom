import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

import { handleTablistKeyDown } from "./tablistKeyboardNav";

function Harness({
  ids,
  activeId,
  onChange,
  vertical = false,
}: {
  ids: string[];
  activeId: string;
  onChange: (id: string) => void;
  vertical?: boolean;
}): JSX.Element {
  return (
    <div
      role="tablist"
      aria-orientation={vertical ? "vertical" : undefined}
      onKeyDown={(e) => handleTablistKeyDown(e, ids, activeId, onChange)}
    >
      {ids.map((id) => (
        <button key={id} type="button" role="tab">
          {id}
        </button>
      ))}
    </div>
  );
}

describe("handleTablistKeyDown", () => {
  it("moves to the next tab on ArrowRight", () => {
    const onChange = vi.fn();
    render(<Harness ids={["a", "b"]} activeId="a" onChange={onChange} />);

    fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });
    expect(onChange).toHaveBeenCalledWith("b");
  });

  it("M-1297: does not preventDefault when the key cannot move (single tab)", () => {
    const onChange = vi.fn();
    render(<Harness ids={["a"]} activeId="a" onChange={onChange} />);

    const event = fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowRight" });
    expect(onChange).not.toHaveBeenCalled();
    expect(event).toBe(true);
  });

  it("supports vertical tablists with ArrowUp/ArrowDown", () => {
    const onChange = vi.fn();
    render(<Harness ids={["a", "b"]} activeId="a" onChange={onChange} vertical />);

    fireEvent.keyDown(screen.getByRole("tablist"), { key: "ArrowDown" });
    expect(onChange).toHaveBeenCalledWith("b");
  });
});
