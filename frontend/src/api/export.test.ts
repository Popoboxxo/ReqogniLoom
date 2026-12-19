/**
 * Export API — browser-download helper.
 *
 * The anchor has to be attached when it is clicked, and the object URL has to
 * survive the click (the browser reads the blob asynchronously): revoking it
 * synchronously can cancel the download. Both are pinned here.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { exportApi } from "./export";

const WS = "11111111-1111-1111-1111-111111111111";
const createObjectURL = vi.fn(() => "blob:mock-url");
const revokeObjectURL = vi.fn();

beforeEach(() => {
  createObjectURL.mockClear();
  revokeObjectURL.mockClear();
  Object.defineProperty(URL, "createObjectURL", {
    value: createObjectURL,
    configurable: true,
    writable: true,
  });
  Object.defineProperty(URL, "revokeObjectURL", {
    value: revokeObjectURL,
    configurable: true,
    writable: true,
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function okResponse(blob: Blob, headers: Record<string, string> = {}): Response {
  return new Response(blob, { status: 200, headers });
}

describe("exportApi downloads", () => {
  it("attaches the anchor before clicking and revokes the URL only afterwards", async () => {
    const fetchMock = vi.fn().mockResolvedValue(okResponse(new Blob(["a,b"])));
    vi.stubGlobal("fetch", fetchMock);

    let attachedAtClick: boolean | null = null;
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      attachedAtClick = document.body.contains(this);
    });

    await exportApi.downloadCsv(WS, "Requirement");

    expect(fetchMock).toHaveBeenCalledWith(
      `/api/v1/workspaces/${WS}/export/csv/?entity_type=Requirement`,
      expect.objectContaining({ method: "GET", credentials: "same-origin" })
    );
    expect(attachedAtClick).toBe(true);
    expect(document.querySelector("a[download]")).toBeNull();
    // A synchronous revoke would race the browser's asynchronous blob read.
    expect(revokeObjectURL).not.toHaveBeenCalled();
    await vi.waitFor(() => expect(revokeObjectURL).toHaveBeenCalledWith("blob:mock-url"));
  });

  it("uses the server-provided ReqIF filename", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        okResponse(new Blob(["<reqif/>"]), {
          "Content-Disposition": 'attachment; filename="ws-slug.reqif"',
        })
      )
    );

    let filename: string | null = null;
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      filename = this.download;
    });

    await exportApi.downloadReqif(WS);

    expect(filename).toBe("ws-slug.reqif");
  });
});
