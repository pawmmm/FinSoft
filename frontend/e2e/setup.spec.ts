// First-time set-up against synthetic installations with no books (scripts/setup_test_server.py): a name alone is enough
// (FINSOFT_SETUP_SHORT_TEST_URL), and every question answered yes (FINSOFT_SETUP_TEST_URL) gives a personal and a company
// book, keys and a wallet. Keys here are made up; the test installations keep them in memory.
import { expect, test } from "@playwright/test";

const base = process.env.FINSOFT_SETUP_TEST_URL;
const short = process.env.FINSOFT_SETUP_SHORT_TEST_URL;
test.skip(!base || !short, "needs the installations that are not set up");

test("a name is enough", async ({ page }) => {
  await page.goto(`${short}/b/another-book/accounts`); // any address leads to set-up first
  await expect(page.getByRole("heading", { name: "Set up your books" })).toBeVisible();
  const create = page.getByRole("button", { name: "Create my books" });
  await expect(create).toBeDisabled();
  await expect(page.getByLabel("Company name")).toHaveCount(0); // details stay closed until a yes
  await page.getByLabel("Your name, or your household's").fill("Sam Example");
  await create.click();
  await expect(page.getByRole("heading", { name: "Your books are ready" })).toBeVisible();
  await expect(page.locator("input")).toHaveCount(0); // nothing chosen, so no key is asked for
  await page.getByRole("button", { name: "Open my books" }).click();
  await expect(page).toHaveURL(/\/b\/personal$/);
  await expect(page.getByLabel("Books", { exact: true })).toHaveValue("personal");
  await page.reload();
  await expect(page.getByRole("navigation", { name: "Pages" })).toBeVisible();
  await page.goto(`${short}/b/personal/categories`);
  await expect(page.getByText(/No expenses in this period/)).toBeVisible(); // used ones only
});

test("every question answered yes", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(`${base}/`);
  await page.getByLabel("Your name, or your household's").fill("Sam Example");

  await page.getByRole("checkbox", { name: /enter accounts by hand/ }).check();
  await page.getByLabel("Your accounts: name 1").fill("Checking");
  await page.getByLabel("Your accounts: balance 1").fill("$1,250.10");
  await page.getByRole("button", { name: "Add another account" }).click();
  await page.getByLabel("Your accounts: name 2").fill("checking");

  await page.getByRole("checkbox", { name: /company you control/ }).check();
  await page.getByLabel("Company name").fill("Example Studio");
  await page.getByLabel("Your share, %").fill("50");
  await page.getByText("Tax and accounting details").click();
  await page.getByRole("combobox", { name: /^Kind/ }).selectOption("s_corp");
  await page.getByRole("combobox", { name: /^Fiscal year starts/ }).selectOption({ label: "July 1" });
  await page.getByRole("group", { name: "Accounts of Example Studio" }).getByRole("button", { name: "Add an account" }).click();
  await page.getByLabel("Accounts of Example Studio: name 1").fill("Business checking");
  await page.getByLabel("Accounts of Example Studio: balance 1").fill("400");

  await page.getByRole("checkbox", { name: /banks and cards/ }).check();
  await page.getByRole("checkbox", { name: /crypto in a wallet/ }).check();
  await page.getByRole("checkbox", { name: /suggested payees/ }).check();

  const create = page.getByRole("button", { name: "Create my books" });
  await create.click();
  await expect(page.getByRole("alert")).toHaveText(/give each its own name/); // nothing was created
  await page.getByLabel("Your accounts: name 2").fill("Visa");
  await page.getByLabel("Your accounts: kind 2").selectOption({ label: "Credit card" });
  await page.getByLabel("Your accounts: balance 2").fill("250.10");
  await create.click();
  await expect(page.getByRole("heading", { name: "Your books are ready" })).toBeVisible();

  const banks = page.getByRole("region", { name: "Banks and cards" });
  await banks.getByLabel("Client ID").fill("syntheticclient01");
  await banks.getByLabel("Secret").fill("syntheticsecret01");
  await banks.getByRole("combobox", { name: /^Environment/ }).selectOption("sandbox");
  await banks.getByRole("button", { name: "Save keys" }).click();
  await expect(banks.getByRole("status")).toHaveText(/Plaid keys saved/);

  const crypto = page.getByRole("region", { name: "Self-custody crypto" });
  const infura = crypto.getByRole("form", { name: "Infura key" });
  await infura.getByLabel("Infura API key").fill("bad key");
  await infura.getByRole("button", { name: "Save key" }).click();
  await expect(infura.getByRole("alert")).toBeVisible();
  await infura.getByLabel("Infura API key").fill("synthetic-key-0001");
  await infura.getByRole("button", { name: "Save key" }).click();
  await expect(crypto.getByText("Infura key saved.")).toBeVisible();
  const wallet = crypto.getByRole("form", { name: "Add wallet" });
  await wallet.getByLabel("Name").fill("Hardware wallet");
  await wallet.getByLabel("Public address").fill("0x" + "4a".repeat(20));
  await wallet.getByRole("button", { name: "Add wallet" }).click();
  await expect(crypto.getByText(/Added Hardware wallet\. Its history is syncing/)).toBeVisible();

  await page.getByRole("button", { name: "Continue to Sources" }).click();
  await expect(page).toHaveURL(/\/b\/personal\/sources$/);
  await expect(page.getByRole("region", { name: "Wallet syncing" }).getByText("Hardware wallet")).toBeVisible();
  await expect(page.getByText("…0001")).toBeVisible();
  await expect(page.getByText("synthetic-key-0001")).toHaveCount(0);

  await page.goto(`${base}/b/personal`); // 1,250.10 less 250.10 owed, and half of the company's 400
  await expect(page.getByRole("main").getByText(/^\$1,200(\.00)?$|^\$1\.2K$/).first()).toBeVisible();
  await page.getByLabel("Books", { exact: true }).selectOption({ label: "Example Studio" });
  await expect(page).toHaveURL(/\/b\/example-studio$/);
  await expect(page.getByRole("main").getByText(/\$400/).first()).toBeVisible();
  expect(errors).toEqual([]);
});
