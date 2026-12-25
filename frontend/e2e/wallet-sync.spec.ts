// The Wallet syncing panel lists the synced wallets with how often each is checked.
import { expect, test } from "@playwright/test";

test("sources list wallet syncing with a setting per wallet", async ({ page }) => {
  await page.goto("/sources");
  const panel = page.getByRole("region", { name: "Wallet syncing" });
  await expect(panel).toBeVisible();
  await page.waitForLoadState("networkidle");
  const rows = panel.locator("tbody tr");
  test.skip((await rows.count()) === 0, "no synced wallets in this installation");
  const setting = rows.first().getByRole("combobox");
  await expect(setting.locator("option")).toHaveText(["Automatic", "Daily", "Weekly (low activity)", "Off (no longer used)"]);
  await expect(rows.first().locator("td").nth(3)).toHaveText(/Daily|Weekly|Not synced/);
});
