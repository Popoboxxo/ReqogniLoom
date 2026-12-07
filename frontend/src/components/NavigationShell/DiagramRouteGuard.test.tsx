/**
 * Issue #2299 — <DiagramRouteGuard> (canvas / graph route seam).
 *
 * Both fullscreen diagram routes are guarded here: CanvasEditor has no
 * not-found path of its own, and the graph page shares `diagramKeys.detail`
 * with this guard (so it costs no extra GET). The guard must turn an expected
 * 404 into the page-level state — the screen has no other <h1> — and leave
 * every other outcome to the editor.
 */

import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: "de" },
  }),
}));

vi.mock("../../api/diagrams", () => ({
  diagramsApi: { get: vi.fn() },
}));

import { diagramsApi } from "../../api/diagrams";
import { ApiRequestError } from "../../api/errors";
import { DiagramRouteGuard } from "./DiagramRouteGuard";

const get = diagramsApi.get as ReturnType<typeof vi.fn>;

function renderGuard(): ReturnType<typeof render> {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>
        <DiagramRouteGuard diagramId="missing-id">
          <div data-testid="editor-mounted" />
        </DiagramRouteGuard>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("<DiagramRouteGuard> (issue #2299)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("test_2299_navigation_shell_diagram_wrapper_unknown_id_renders_h1", async () => {
    get.mockRejectedValue(new ApiRequestError({ status: 404, code: "NOT_FOUND" }));

    const { container } = renderGuard();

    expect(
      await screen.findByTestId("artifact-not-found-page"),
    ).toBeInTheDocument();
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(
      screen.getByRole("heading", { level: 1, name: "artifactNotFound.title" }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("artifact-not-found-back")).toHaveAttribute(
      "href",
      "/diagrams",
    );
    // The editor must not mount behind the not-found state.
    expect(screen.queryByTestId("editor-mounted")).toBeNull();
  });

  it("mounts the editor when the diagram resolves", async () => {
    get.mockResolvedValue({ id: "missing-id" });

    renderGuard();

    await waitFor(() => expect(get).toHaveBeenCalledWith("missing-id"));
    expect(screen.getByTestId("editor-mounted")).toBeInTheDocument();
    expect(screen.queryByTestId("artifact-not-found-page")).toBeNull();
  });
});
