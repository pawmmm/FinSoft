// Invoices and bills against a synthetic installation (FINSOFT_DOCUMENTS_TEST_URL, scripts/documents_test_server.py):
// open and overdue, paid (collapsed), void, and a bill; a document opens to its lines and payments.
import { expect, test } from "@playwright/test";

const base = process.env.FINSOFT_DOCUMENTS_TEST_URL;
test.skip(!base, "needs the synthetic documents installation");
test.use({ baseURL: base });

test("invoices show what is owed, what is paid and what was voided", async ({ page }) => {
  await page.goto("/b/acme/invoices");
  await expect(page.getByRole("heading", { name: "Invoices", level: 1 })).toBeVisible();
  const open = page.locator("section", { has: page.getByRole("heading", { name: /Not paid/ }) });
  await expect(open.getByText("$288.30 owed to this book")).toBeVisible();
  const row = open.getByRole("row", { name: /T-1/ });
  await expect(row.getByText("overdue")).toBeVisible();
  await row.getByRole("button", { name: "T-1" }).click();
  await expect(page.getByRole("cell", { name: "Service revenue", exact: true })).toBeVisible();
  await expect(page.getByText("Not paid yet: no entry in the books.")).toBeVisible();
  await expect(page.getByRole("region", { name: "Paid", exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Void", exact: true })).toBeVisible();
});

test("bills are their own page and the book switcher keeps it", async ({ page }) => {
  await page.goto("/b/acme/bills");
  await expect(page.getByRole("heading", { name: "Bills", level: 1 })).toBeVisible();
  await expect(page.getByRole("button", { name: "S-9" })).toBeVisible();
  await expect(page.getByText("$1,200.00 owed by this book")).toBeVisible();
  await page.getByRole("link", { name: "Invoices" }).click();
  await expect(page).toHaveURL(/\/b\/acme\/invoices$/);
  await page.goto("/b/personal/bills");
  await expect(page.getByText(/No bills yet/)).toBeVisible();
});
