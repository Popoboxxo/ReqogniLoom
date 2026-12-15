// API-key issuance UI (#2501, #2502-follow-up): the workspace fence is an
// explicit scope choice, not a checkbox wall, and a *global* agent key can be
// created and revoked end to end.
//
// The second test needs an admin account below the active-key limit
// (MAX_ACTIVE_API_KEYS_PER_USER); it creates and revokes its own key.
import { expect, test } from "@playwright/test";

import { loginAsAdmin } from "../helpers/auth";

test.describe("API key issuance", () => {
  test("global is the default scope and the workspace picker is opt-in", async ({
    page,
  }) => {
    await loginAsAdmin(page);
    await page.goto("/profile");

    await expect(page.getByTestId("api-keys-section")).toBeVisible();
    await expect(page.getByTestId("api-key-scope-global")).toBeChecked();
    await expect(page.getByTestId("api-key-workspace-list")).toHaveCount(0);

    await page.getByTestId("api-key-scope-selected").check();
    await expect(page.getByTestId("api-key-workspace-filter")).toBeVisible();
    await expect(page.getByTestId("api-key-workspace-list")).toBeVisible();

    // Back to global: the (potentially huge) checkbox list disappears again.
    await page.getByTestId("api-key-scope-global").check();
    await expect(page.getByTestId("api-key-workspace-list")).toHaveCount(0);
  });

  test("a global agent key is created and revoked", async ({ page }) => {
    const name = `e2e-global-agent-${Date.now()}`;
    await loginAsAdmin(page);
    await page.goto("/profile");

    await page.getByTestId("api-key-name-input").fill(name);
    await page.getByTestId("api-key-principal-select").selectOption("agent");
    await page.getByTestId("api-key-scope-select").selectOption("author");
    await page.getByTestId("api-key-expires-input").fill("2099-01-01T00:00");
    // No workspace selected: the global scope is the point of this test.
    await expect(page.getByTestId("api-key-scope-global")).toBeChecked();
    await page.getByTestId("api-key-create-btn").click();

    await expect(page.getByTestId("api-key-plaintext-box")).toBeVisible();

    const row = page
      .locator('[data-testid^="api-key-row-"]')
      .filter({ hasText: name });
    await expect(row).toBeVisible();
    await expect(row.getByTestId(/api-key-workspaces-/)).toContainText(
      "Global",
    );

    await row.locator('[data-testid^="api-key-revoke-"]').click();
    await page.getByTestId("api-key-revoke-confirm-confirm").click();
    await expect(row).toHaveCount(0);
  });
});
