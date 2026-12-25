// Questions and lots against a synthetic installation (FINSOFT_FEED_TEST_URL): two open questions and
// one transfer posted by rule. Answers post entries; the lot expander changes how lots were identified.
import { expect, test } from "@playwright/test";

const base = process.env.FINSOFT_FEED_TEST_URL;
test.skip(!base, "needs the synthetic feed installation");
test.use({ baseURL: base });

test("answering questions posts entries; lots can be re-identified", async ({ page }) => {
  await page.goto("/questions");
  await expect(page.getByRole("link", { name: /Questions\s*2/ })).toBeVisible();
  const payment = page.getByRole("region", { name: /sent 0\.1 ETH/ });
  await expect(payment.getByRole("heading", { name: "Sent to an address FinSoft does not know" })).toBeVisible();
  await payment.getByLabel("A payment").check();
  await payment.getByRole("combobox", { name: "Category" }).selectOption({ value: "new" });
  await payment.getByLabel("New category", { exact: true }).fill("Software");
  await payment.getByLabel("Always treat this address this way").check();
  await payment.getByRole("button", { name: "Save answer" }).click();
  await expect(payment).toHaveCount(0);

  const token = page.getByRole("region", { name: /received 100000000/ });
  await token.getByLabel("Keep this token").check();
  await token.getByLabel("Symbol").fill("USDC");
  await token.getByRole("button", { name: "Save answer" }).click();
  await expect(token.getByRole("alert")).toContainText("decimals");
  await token.getByLabel("Decimals (if FinSoft asks)").fill("6");
  await token.getByRole("button", { name: "Save answer" }).click();
  const receipt = page.getByRole("region", { name: /received 100 / });
  await expect(receipt.getByRole("heading", { name: "Received from an address FinSoft does not know" })).toBeVisible();
  await receipt.getByLabel("Income").check();
  await receipt.getByRole("button", { name: "Save answer" }).click();
  await expect(page.getByText("Nothing to answer", { exact: true })).toBeVisible();
  await page.getByRole("tab", { name: "Answered" }).click();
  await expect(page.locator(".q-card")).toHaveCount(2);      // the token question became the receipt question

  await page.goto("/b/personal/accounts/w1/register");
  const toggle = page.getByRole("button", { name: /Lots used on Apr 1, 2026/ }).first();
  await toggle.click();
  const panel = page.locator(".lot-panel");
  await expect(panel).toContainText("payment");
  await expect(panel).toContainText("Jan 1, 2026");
  await panel.getByLabel("Identify lots by").selectOption("fifo");
  await panel.getByRole("button", { name: "Use these lots" }).click();     // posted again: the panel stays open on it
  await expect(page.locator(".lot-panel")).toContainText("Jan 1, 2021");
  await expect(page.locator(".lot-panel")).toContainText("first in, first out");
});
