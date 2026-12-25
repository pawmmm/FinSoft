// Adding a wallet on Sources against a synthetic installation (FINSOFT_WALLET_TEST_URL) whose syncs are queued,
// never run: a bad address is refused, a good one becomes a wallet that Wallet syncing lists, and the same
// address cannot be added twice.
import { expect, test } from "@playwright/test";

const base = process.env.FINSOFT_WALLET_TEST_URL;
test.skip(!base, "needs the synthetic wallet installation");
test.use({ baseURL: base });

test("a wallet is added on Sources by its public address", async ({ page }) => {
  await page.goto("/b/personal/sources");
  const panel = page.getByRole("region", { name: "Wallet syncing" });
  await expect(panel.getByText("No wallets yet.")).toBeVisible();
  await panel.getByRole("button", { name: "Add wallet" }).click();
  const form = panel.getByRole("form", { name: "Add wallet" });
  await expect(form.getByRole("button", { name: "Add wallet" })).toBeDisabled();
  await form.getByLabel("Whose wallet").selectOption({ label: "Me" });
  await form.getByLabel("Name").fill("Hardware wallet");
  await expect(form.getByRole("checkbox", { name: "Ethereum" })).toBeChecked();
  await form.getByRole("checkbox", { name: "Base" }).check();
  await form.getByLabel("Public address").fill("0x1234");
  await form.getByRole("button", { name: "Add wallet" }).click();
  await expect(form.getByRole("alert")).toHaveText(/not a valid ethereum address/);

  const address = "0x" + "4a".repeat(20);
  await form.getByLabel("Public address").fill(address);
  await form.getByRole("button", { name: "Add wallet" }).click();
  await expect(panel.getByRole("status")).toHaveText(/Added Hardware wallet\. Its history is syncing/);
  await expect(form).toBeHidden();
  const row = panel.locator("tbody tr", { hasText: "Hardware wallet" });
  await expect(row.locator("td").nth(1)).toHaveText("Base, Ethereum");
  await expect(row.locator("td").nth(3)).toHaveText("Daily");

  await panel.getByRole("button", { name: "Add wallet" }).click();
  await form.getByLabel("Whose wallet").selectOption({ label: "Me" });
  await form.getByRole("combobox", { name: /^Chain/ }).selectOption({ label: "Ethereum and EVM chains" });
  await form.getByLabel("Name").fill("Again");
  await form.getByLabel("Public address").fill(address.toUpperCase().replace("0X", "0x"));
  await form.getByRole("button", { name: "Add wallet" }).click();
  await expect(form.getByRole("alert")).toHaveText(/already the wallet Hardware wallet/);
  await form.getByRole("button", { name: "Cancel" }).click();
  await expect(form).toBeHidden();
});
