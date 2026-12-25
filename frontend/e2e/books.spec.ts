import { test, expect, type Page } from "@playwright/test";
import type { AccountSnapshot, AccountTree, Book } from "../src/books/api";
import { money } from "../src/api";

let books: Book[];
let tree: AccountTree;
// The tests read whatever books the workspace has: its first personal book and one of its
// retirement (else any) accounts.
let HOME: string;
let ACCT: { id: string; name: string; subgroup: string };

test.beforeAll(async ({ request }) => {
  books = (await (await request.get("/api/v1/books")).json()).books;
  HOME = (books.find((b) => b.kind === "personal") ?? books[0]).id;
  tree = await (await request.get(`/api/v1/books/${HOME}/accounts`)).json();
  const subgroups = tree.groups.flatMap((g) => g.subgroups);
  const pick = (s: (typeof subgroups)[number]) =>
    s.accounts.find((a) => !a.id.startsWith("rollup:"));
  const sub =
    subgroups.find((s) => s.id === "retirement" && pick(s)) ??
    subgroups.find((s) => pick(s))!;
  const a = pick(sub)!;
  ACCT = { id: a.id, name: a.name, subgroup: sub.name };
});

function watch(page: Page) {
  const errors: string[] = [];
  const external: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (!r.url().startsWith(process.env.FINSOFT_TEST_URL ?? "http://127.0.0.1:8770"))
      external.push(new URL(r.url()).origin);
  });
  return { errors, external };
}

test("home opens the remembered book with charts, allocations and account groups", async ({
  page,
}) => {
  const seen = watch(page);
  await page.goto("/");
  await expect(page).toHaveURL(new RegExp(`/b/${HOME}$`));
  await expect(
    page.getByRole("heading", { name: "Personal", exact: true }),
  ).toBeVisible();
  // the pages are in a top bar that stays in view; no logo
  const pages = page.getByRole("navigation", { name: "Pages" });
  for (const name of ["Home", "Accounts", "Categories", "Payees", "Questions", "Match rules", "Sources"])   // "Questions 2 to answer" when there are some
    await expect(pages.getByRole("link", { name: new RegExp(`^${name}(\\s+\\d+.*)?$`) })).toBeVisible();
  await expect(page.getByRole("link", { name: "FinSoft home" })).toHaveCount(0);
  await page.mouse.wheel(0, 2000);
  await expect(pages).toBeInViewport();
  await expect(
    page.getByRole("img", {
      name: "Assets, liabilities and net worth by month",
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: "Income and expenses by month" }),
  ).toBeVisible();
  // beside each chart, what moved it over the last month by default
  for (const name of ["Net worth change", "Top expenses"]) {
    const tile = page.getByRole("region", { name, exact: true });
    await expect(tile).toBeVisible();
    await expect(tile.getByRole("button", { name: "1M" })).toHaveAttribute("aria-pressed", "true");
    for (const label of ["1D", "7D", "3M", "6M", "12M"])
      await expect(tile.getByRole("button", { name: label })).toHaveAttribute("aria-pressed", "false");
  }
  // shorter periods too; a day's or a week's change links to the report's matching period
  const drivers = page.getByRole("region", { name: "Net worth change", exact: true });
  await drivers.getByRole("button", { name: "7D" }).click();
  await expect(drivers.getByRole("button", { name: "7D" })).toHaveAttribute("aria-pressed", "true");
  await expect(drivers.getByRole("link", { name: "Full report" }).or(drivers.getByText("No change in this period."))).toBeVisible();
  const full = drivers.getByRole("link", { name: "Full report" });
  if (await full.count()) await expect(full).toHaveAttribute("href", /period=7d/);
  await drivers.getByRole("button", { name: "1D" }).click();
  await expect(drivers.getByRole("button", { name: "1D" })).toHaveAttribute("aria-pressed", "true");
  await drivers.getByRole("button", { name: "1M" }).click();
  await expect(
    page.getByRole("img", { name: "Assets by group" }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: "Assets by class" }),
  ).toBeVisible();
  for (const name of [
    "Liquid assets",
    "Real estate equity",
    "Retirement accounts",
    "Cash",
    "Stocks",
    "Crypto",
    "Gold",
    "Startups",
    "Art",
  ])
    await expect(
      page.locator(".donut-legend").getByText(name, { exact: true }).first(),
    ).toBeVisible();
  const groups = page.locator(".groups-table");
  await expect(groups.locator(".row-total td")).toHaveText(
    money(tree.net_worth),
  );
  for (const g of tree.groups.filter((g) =>
    g.subgroups.some((s) => s.accounts.length),
  ))
    await expect(
      groups.locator(".row-group").filter({ hasText: g.name }),
    ).toContainText(money(g.balance));
  // No disclaimers or chart tables
  await expect(page.locator(".widget-notes, .widget-table")).toHaveCount(0);
  await expect(page.getByText("Show as table")).toHaveCount(0);
  // No cross-book Ledger page
  await expect(
    page.getByRole("link", { name: "Ledger", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.locator(".card").first().getByRole("button", { name: "1Y" }),
  ).toHaveAttribute("aria-pressed", "true");                    // bar charts open on one year
  await page.getByRole("button", { name: "5Y" }).first().click();
  await expect(
    page.locator(".card").first().getByRole("button", { name: "5Y" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(seen.errors).toEqual([]);
  expect(seen.external).toEqual([]);
});

test("a month on Home's charts opens that month's report; a category opens to its sub-categories", async ({ page }) => {
  const seen = watch(page);
  const month = /period=custom&start=(\d{4}-\d{2})-01&end=(\d{4}-\d{2})-\d{2}$/;
  await page.goto(`/b/${HOME}`);
  const worth = page.getByRole("link", { name: /: open the net worth change$/ });
  await worth.last().click();
  await expect(page).toHaveURL(new RegExp(`/b/${HOME}/reports/net-worth-change\\?`));
  const [, start, end] = page.url().match(month)!;
  expect(end).toBe(start);
  await expect(page.getByRole("heading", { name: "Net worth change" })).toBeVisible();

  await page.goto(`/b/${HOME}`);
  await page.getByRole("link", { name: /: open the month's income and expenses$/ }).first().click();
  await expect(page).toHaveURL(new RegExp(`/b/${HOME}/reports/income-expense\\?`));
  expect(page.url()).toMatch(month);
  await expect(page.getByRole("heading", { name: "Income vs. expenses" })).toBeVisible();

  // all of the book's expenses: a category with sub-categories lists them; one without lists its payees
  const day = new Date().toISOString().slice(0, 10);
  const all = await (await page.request.get(`/api/v1/books/${HOME}/statements/income-expense?start=1900-01-01&end=${day}`)).json();
  await page.goto(`/b/${HOME}/reports/income-expense?period=custom&start=1900-01-01&end=${day}`);
  const expenses = page.locator("section", { has: page.getByRole("heading", { name: /^Expenses/ }) });
  const named = (category: string) => new RegExp(`^${category.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`);
  const withSubs = all.expenses.rows.find((r: { subcategories: unknown[] }) => r.subcategories.length);
  const withoutSubs = all.expenses.rows.find((r: { subcategories: unknown[] }) => !r.subcategories.length);
  if (withSubs) {
    await expenses.getByRole("button", { name: named(withSubs.category) }).click();
    await expect(expenses.locator("tr.drill-sub")).toHaveCount(withSubs.subcategories.length + (withSubs.own ? 1 : 0));
    await expenses.locator("tr.drill-sub").first().getByRole("button").click();
    await expect(expenses.locator("tr.drill-sub + tr.drill-2")).toBeVisible();
    await expenses.getByRole("button", { name: named(withSubs.category) }).click();
  }
  if (withoutSubs) {
    await expenses.getByRole("button", { name: named(withoutSubs.category) }).click();
    await expect(expenses.locator("tr.drill-sub")).toHaveCount(0);
    await expect(expenses.locator("tr.drill-1").first()).toContainText("·");
  }
  expect(seen.errors).toEqual([]);
  expect(seen.external).toEqual([]);
});

test("sidebar groups open, sub-groups closed, only Crypto Wallets in the sidebar", async ({
  page,
}) => {
  const seen = watch(page);
  await page.goto(`/b/${HOME}`);
  await page.evaluate(
    (h) => localStorage.removeItem(`finsoft.tree.${h}`),
    HOME,
  );
  await page.reload();
  const nav = page.getByRole("navigation", { name: "Accounts" });
  await expect(nav.getByRole("button", { name: /Banking/ })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(nav.getByRole("button", { name: /^Cash/ })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await nav.getByRole("button", { name: /^Crypto/ }).click();
  const rollup = nav.getByRole("link", { name: /Crypto Wallets/ });
  await expect(rollup).toBeVisible();
  // Only Crypto Wallets: its wallets are listed on its snapshot, not in the sidebar
  await expect(nav.getByRole("button", { name: /wallets/ })).toHaveCount(0);
  const cryptoAccounts = tree.groups
    .find((g) => g.id === "investments")!
    .subgroups.find((s) => s.id === "crypto")!.accounts;
  await expect(
    nav
      .locator(".tree-subgroup")
      .filter({ has: page.getByRole("button", { name: /^Crypto/ }) })
      .locator(".tree-account"),
  ).toHaveCount(cryptoAccounts.length);
  await rollup.click();
  await expect(
    page.getByRole("heading", { name: "Crypto Wallets", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("img", { name: "Crypto Wallets value by month" }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: /wallets/ })).toHaveCount(0);
  const wallets = page.locator(".wallets-table");
  await expect(
    wallets.getByRole("columnheader", { name: "Public address" }),
  ).toBeVisible();
  // Full public addresses, never shortened
  await expect(wallets.locator(".wallet-address code").first()).toHaveText(/^[^…\s]+$/);
  // An account opens its page, with its register
  await nav
    .getByRole("button", { name: new RegExp(`^${ACCT.subgroup}`) })
    .click();
  await nav.getByRole("link", { name: ACCT.name }).first().click();
  await expect(
    page.getByRole("heading", { name: ACCT.name, exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("region", { name: "Register" }).getByRole("columnheader", { name: "Category or transfer" }),
  ).toBeVisible();
  expect(seen.errors).toEqual([]);
});

test("books selector switches to a company's books", async ({ page }) => {
  const company = books.find((b) => b.kind === "company")!;
  await page.goto(`/b/${HOME}`);
  await page.getByLabel("Books").selectOption(company.id);
  await expect(page).toHaveURL(new RegExp(`/b/${company.id}$`));
  await expect(
    page.getByRole("heading", { name: company.name, exact: true }),
  ).toBeVisible();
  await page.goto("/");
  await expect(page).toHaveURL(new RegExp(`/b/${company.id}$`));
  await page.goto("/b/nobody");
  await expect(
    page.getByRole("heading", { name: "Books not found" }),
  ).toBeVisible();
  await page.goto("/accounts");
  await expect(
    page.getByRole("heading", { name: "Unable to load this view" }),
  ).toBeVisible();
  await page.goto(`/b/${HOME}/accounts/a_missing`);
  await expect(
    page.getByRole("heading", { name: "Account not found" }),
  ).toBeVisible();
  await page.goto(`/b/${HOME}`);
});

test("home fits a phone screen", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/b/${HOME}`);
  await expect(
    page.getByRole("img", { name: "Assets by class" }),
  ).toBeVisible();
  await expect(page.locator(".groups-table .row-total")).toBeVisible();
  // charts size themselves to their container once laid out; the page must settle within the screen
  await expect
    .poll(() =>
      page.evaluate(() => document.documentElement.scrollWidth - innerWidth),
    )
    .toBeLessThanOrEqual(0);
});

type Conn = {
  id: string;
  name: string;
  key: { required: boolean; fragment: string | null };
  history: unknown[];
  prices: unknown[];
};

test("sources: two categories, accounts and prices per connection, key fragments", async ({
  page,
  request,
}) => {
  const seen = watch(page);
  const listing: { categories: { name: string; connections: Conn[] }[] } =
    await (await request.get(`/api/v1/connections?book=${HOME}`)).json();          // Sources lists the book's own
  const all = listing.categories.flatMap((c) => c.connections);
  await page.goto(`/b/${HOME}`);
  await page.getByRole("link", { name: "Sources", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "Sources", exact: true }),
  ).toBeVisible();
  for (const c of listing.categories)
    await expect(page.getByRole("region", { name: c.name })).toBeVisible();
  const kinds = ["Institution accounts", "Public data"];                 // in this order; one may have nothing to list
  expect(listing.categories.map((c) => c.name)).toEqual(kinds.filter((k) => listing.categories.some((c) => c.name === k)));
  expect(listing.categories.length).toBeGreaterThan(0);
  // removed: version tag, search, exchange and file sources, ownership and setup details
  for (const gone of [
    "INGESTION · 0.3",
    "Find an account",
    "Ownership needs evidence",
    "Unconfirmed",
    "Files and records",
    "Add a source",
  ])
    await expect(page.getByText(gone)).toHaveCount(0);
  const withHistory = all.find((c) => c.history.length);
  if (withHistory) {                                         // an installation with synced history
    const row = page.locator(".provider-row").filter({
      has: page.getByRole("button", { name: withHistory.name, exact: true }),
    });
    const toggle = row.getByRole("button", {
      name: withHistory.name,
      exact: true,
    });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await toggle.click();
    const details = page.locator(".connection-detail");
    await expect(
      details.getByRole("heading", { name: /Transaction history/ }),
    ).toContainText(String(withHistory.history.length));
    await expect(details.getByRole("heading", { name: /^Prices/ })).toBeVisible();
    await expect(details.locator(".connection-accounts li")).toHaveCount(
      withHistory.history.length,
    );
    await toggle.click();
    await expect(details).toHaveCount(0);
  }
  const withPrices = all.find((c) => c.prices.length);
  if (withPrices) {
    await page
      .getByRole("button", { name: withPrices.name, exact: true })
      .click();
    await expect(page.locator(".connection-assets li")).toHaveCount(
      withPrices.prices.length,
    );
  }
  // keyed connections show only a fragment; the editor opens and cancels without saving
  const keyed = all.find((c) => c.key.required && c.key.fragment);
  if (keyed) {
    const keyedRow = page.locator(".provider-row").filter({
      has: page.getByRole("button", { name: keyed.name, exact: true }),
    });
    await expect(keyedRow.locator(".key-cell code")).toHaveText(
      keyed.key.fragment!,
    );
    await keyedRow
      .getByRole("button", { name: `Edit ${keyed.name} API key` })
      .click();
    await expect(page.getByLabel(`${keyed.name} API key`)).toHaveAttribute(
      "type",
      "password",
    );
    await keyedRow.getByRole("button", { name: "Cancel" }).click();
    await expect(keyedRow.locator(".key-cell code")).toHaveText(
      keyed.key.fragment!,
    );
  }
  const publicRow = all.find((c) => !c.key.required);
  if (publicRow)
    await expect(
      page.locator(".provider-row").filter({
        has: page.getByRole("button", { name: publicRow.name, exact: true }),
      }),
    ).toContainText("Public");
  expect(seen.errors).toEqual([]);
  expect(seen.external).toEqual([]);
});

test("holdings split by chain; account ledger shows chains and full addresses", async ({
  page,
  request,
}) => {
  const seen = watch(page);
  const rollup: AccountSnapshot = await (
    await request.get(
      `/api/v1/books/${HOME}/accounts/rollup:crypto-wallets/snapshot`,
    )
  ).json();
  const wallet = rollup.members!.find((m) => {
    return m.addresses.length > 0 && m.addresses[0].address.startsWith("0x");
  })!;
  const snap: AccountSnapshot = await (
    await request.get(`/api/v1/books/${HOME}/accounts/${wallet.id}/snapshot`)
  ).json();
  const multi = snap.holdings.find((h) => h.chains && h.chains.length > 1);
  await page.goto(`/b/${HOME}/accounts/${encodeURIComponent(wallet.id)}`);
  const holdings = page.locator(".data-table").first();
  await expect(
    holdings.getByRole("columnheader", { name: "Chain" }),
  ).toBeVisible();
  if (multi)
    await expect(
      holdings.locator("tr.chain-row").filter({ hasText: multi.symbol! }),
    ).toHaveCount(0);
  await expect(
    page.locator(".page-head .wallet-address code").first(),
  ).toHaveText(wallet.addresses[0].address);
  await expect(
    page.getByRole("region", { name: "Register" }).getByRole("columnheader", { name: "Chain" }),
  ).toBeVisible();
  expect(seen.errors).toEqual([]);
});

test("chain rows start collapsed and open per holding", async ({
  page,
  request,
}) => {
  const rollup: AccountSnapshot = await (
    await request.get(
      `/api/v1/books/${HOME}/accounts/rollup:crypto-wallets/snapshot`,
    )
  ).json();
  const multi = rollup.holdings.find((h) => h.chains && h.chains.length > 1)!;
  test.skip(!multi, "no holding is on more than one chain in this installation");
  await page.goto(`/b/${HOME}/accounts/rollup%3Acrypto-wallets`);
  const holdings = page.locator(".data-table").first();
  await expect(holdings.locator("tr.chain-row")).toHaveCount(0);
  const toggle = holdings
    .getByRole("button", { name: `${multi.chains!.length} chains` })
    .first();
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(holdings.locator("tr.chain-row")).toHaveCount(
    multi.chains!.length,
  );
  await toggle.click();
  await expect(holdings.locator("tr.chain-row")).toHaveCount(0);
});

test("an account can be renamed on the Accounts page and restored", async ({ page }) => {
  await page.goto(`/b/${HOME}/accounts`);
  const original = ACCT.name;
  await page.getByRole("button", { name: `Account name: ${original}. Change` }).click();
  await page.getByRole("textbox", { name: "Account name", exact: true }).fill("Renamed by test");
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("button", { name: "Account name: Renamed by test. Change" })).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Accounts" });
  await nav
    .getByRole("button", { name: new RegExp(`^${ACCT.subgroup}`) })
    .click();
  await expect(
    nav.getByRole("link", { name: /Renamed by test/ }),
  ).toBeVisible();
  // an empty name cannot be saved; renaming back restores it
  await page.getByRole("button", { name: "Account name: Renamed by test. Change" }).click();
  await page.getByRole("textbox", { name: "Account name", exact: true }).fill("");
  await expect(page.getByRole("button", { name: "Save" })).toBeDisabled();
  await page.getByRole("textbox", { name: "Account name", exact: true }).fill(original);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByRole("button", { name: `Account name: ${original}. Change` })).toBeVisible();
});

test("categories belong to the selected book, by year, with sub-categories", async ({
  page,
  request,
}) => {
  const seen = watch(page);
  const year = String(new Date().getFullYear());
  const cats = await (
    await request.get(`/api/v1/books/${HOME}/categories?year=${year}`)
  ).json();
  await page.goto(`/b/${HOME}`);
  await page.getByRole("link", { name: "Categories", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/b/${HOME}/categories$`));
  await expect(
    page.getByRole("heading", { name: "Categories", exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("Year")).toHaveValue(year);
  const income = page.getByRole("region", { name: "Income" });
  const expenses = page.getByRole("region", { name: "Expenses" });
  await expect(income).toContainText(money(cats.income.total));
  await expect(expenses).toContainText(money(cats.expenses.total));
  await expect(income.locator("tbody tr")).toHaveCount(cats.income.rows.length);
  const parent = cats.expenses.rows.find(
    (r: { subcategories: unknown[] }) => r.subcategories.length,
  );
  if (parent) {
    const toggle = expenses.getByRole("button", {
      name: new RegExp(`^${parent.category}`),
    });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await toggle.click();
    await expect(expenses.locator("tr.chain-row")).toHaveCount(
      parent.subcategories.length + (parent.own == null ? 0 : 1),
    );
  }
  // switching books shows that book's categories
  const company = books.find((b) => b.kind === "company")!;
  await page.getByLabel("Books").selectOption(company.id);
  await expect(page).toHaveURL(new RegExp(`/b/${company.id}/categories$`));                // the switcher keeps the page
  await page.getByRole("link", { name: "Categories", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/b/${company.id}/categories$`));
  await page.getByLabel("Year").selectOption("all");
  await expect(page).toHaveURL(/year=all/);
  await page.goto(`/b/${HOME}`);
  expect(seen.errors).toEqual([]);
  expect(seen.external).toEqual([]);
});

test("the register is on the account page and loads more as it scrolls", async ({
  page,
  request,
}) => {
  // the old register address opens the account page
  await page.goto(`/b/${HOME}/accounts/${encodeURIComponent(ACCT.id)}/register`);
  await expect(page).toHaveURL(new RegExp(`/b/${HOME}/accounts/${ACCT.id}$`));
  const register = page.getByRole("region", { name: "Register" });
  await expect(register.getByRole("columnheader", { name: "Category or transfer" })).toBeVisible();
  const first = await (await request.get(`/api/v1/ledger/accounts/${encodeURIComponent(ACCT.id)}/transactions?page=1`)).json();
  if (first.total > first.page_size) {
    const before = await register.locator("tbody tr").count();
    await register.locator(".register-more").scrollIntoViewIfNeeded();
    await expect.poll(() => register.locator("tbody tr").count()).toBeGreaterThan(before);
  }
  await expect(page.getByRole("button", { name: "Next" })).toHaveCount(0);   // no pages
});

test("a category can be renamed from the categories page", async ({
  page,
  request,
}) => {
  const year = String(new Date().getFullYear());
  const cats = await (
    await request.get(`/api/v1/books/${HOME}/categories?year=${year}`)
  ).json();
  const row = [...cats.expenses.rows, ...cats.income.rows].find(
    (r: { id: string | null; subcategories: unknown[] }) =>
      r.id && !r.subcategories.length,
  );
  test.skip(!row, "no category without sub-categories this year");
  await page.goto(`/b/${HOME}/categories?year=${year}`);
  await page
    .getByRole("button", { name: `Category name: ${row.category}. Change` })
    .click();
  await page.getByRole("textbox", { name: "Category name", exact: true }).fill(`${row.category} (test)`);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText(`${row.category} (test)`)).toBeVisible();
  await page
    .getByRole("button", { name: `Category name: ${row.category} (test). Change` })
    .click();
  await page.getByRole("textbox", { name: "Category name", exact: true }).fill(row.category);
  await page.getByRole("button", { name: "Save" }).click();
  await expect(
    page.getByRole("button", { name: `Category name: ${row.category}. Change` }),
  ).toBeVisible();
});

test("register rows: one line each; description, memo and category change in place", async ({ page, request }) => {
  // an account with a transaction whose category can change (US dollars, no lots)
  let target = ACCT.id;
  for (const a of tree.groups.flatMap((g) => g.subgroups.flatMap((s) => s.accounts))) {
    const r = await request.get(`/api/v1/ledger/accounts/${encodeURIComponent(a.id)}/transactions?page=1`);
    if (r.ok() && (await r.json()).transactions.some((t: { legs: { parts?: unknown[] }[] }) => t.legs.some((l) => l.parts?.length))) {
      target = a.id;
      break;
    }
  }
  await page.goto(`/b/${HOME}/accounts/${encodeURIComponent(target)}`);
  const register = page.getByRole("region", { name: "Register" });
  const rows = register.locator("tbody tr");
  await expect(rows.first()).toBeVisible();
  const heights = await rows.evaluateAll((trs) => [...new Set(trs.map((r) => Math.round(r.getBoundingClientRect().height)))]);
  expect(heights).toHaveLength(1);                                   // every row the same height
  const row = rows.first();
  // memo
  await row.getByRole("button", { name: /^Memo: / }).click();
  await row.getByRole("textbox", { name: "Memo", exact: true }).fill("Checked by test");
  await row.getByRole("button", { name: "Save" }).click();
  await expect(row.getByRole("button", { name: "Memo: Checked by test. Change" })).toBeVisible();
  // description
  await row.getByRole("button", { name: /^Description: / }).click();
  await row.getByRole("combobox", { name: "Description", exact: true }).fill("Renamed payee");
  await row.getByRole("combobox", { name: "Description", exact: true }).press("Escape");                 // cancel leaves it as it was
  await expect(row.getByRole("button", { name: /^Description: / })).not.toHaveAccessibleName("Description: Renamed payee. Change");
  // category: type-ahead, pick, save
  const index = await rows.evaluateAll((trs) =>
    trs.findIndex((tr) => [...tr.querySelectorAll("button")].some((b) => b.getAttribute("aria-label")?.startsWith("Category or account: "))),
  );
  expect(index).toBeGreaterThanOrEqual(0);
  const editable = rows.nth(index);
  const before = (await editable.getByRole("button", { name: /^Category or account: / }).first().getAttribute("aria-label"))!
    .replace(/^Category or account: /, "")
    .replace(/\. Change$/, "");
  await editable.getByRole("button", { name: /^Category or account: / }).first().click();
  const search = editable.getByRole("combobox", { name: "Category or account" });
  await expect(editable.getByRole("button", { name: "Save" })).toBeDisabled();
  await expect(editable.getByRole("option").first()).toBeVisible();      // the choices have loaded
  await search.press("ArrowDown");
  await search.press("Enter");
  if ((await search.inputValue()) === before) {                         // pick something else than what it is now
    await search.fill("");
    await search.press("ArrowDown");
    await search.press("ArrowDown");
    await search.press("Enter");
  }
  const picked = await search.inputValue();
  expect(picked).not.toBe("");
  expect(picked).not.toBe(before);
  await editable.getByRole("button", { name: "Save" }).click();
  await expect(editable.getByRole("button", { name: `Category or account: ${picked}. Change` })).toBeVisible();
});

test("every page builds its tables the same way: same header and row heights", async ({ page }) => {
  for (const path of [`/b/${HOME}/accounts`, `/b/${HOME}/categories`, "/rules", `/b/${HOME}/sources`, `/b/${HOME}/accounts/${encodeURIComponent(ACCT.id)}`, `/b/${HOME}`]) {
    await page.goto(path);
    await expect(page.locator("main tbody tr").first()).toBeVisible();
    const sizes = await page.evaluate(() => ({
      rows: [...new Set([...document.querySelectorAll("main tbody tr")]
        .filter((r) => !r.matches(".row-group,.row-sub,.row-total,.lots-row,.chain-row,.provider-accounts"))
        .map((r) => Math.round(r.getBoundingClientRect().height)))],
      heads: [...new Set([...document.querySelectorAll("main thead th")].map((t) => Math.round(t.getBoundingClientRect().height)))],
      cards: [...new Set([...document.querySelectorAll("main section")].map((s) => s.className.split(" ")[0]))],
    }));
    expect(sizes.rows.every((h) => h >= 40 && h <= 41), `${path} rows ${sizes.rows}`).toBe(true);
    expect(sizes.heads.filter((h) => h !== 32), `${path} headers`).toEqual([]);
    expect(sizes.cards, `${path} cards`).toEqual(["card"]);
  }
});

test("payees learned from the books can be removed, restored and set to ask", async ({ page, request }) => {
  const learned = (await (await request.get("/api/v1/rules")).json()).learned as { payee: string; removed: boolean; mode: string }[];
  const one = learned.find((l) => !l.removed);
  test.skip(!one, "nothing learned in this ledger");
  await page.goto("/rules");
  const section = page.getByRole("region", { name: "Learned from your books" });
  await section.getByRole("searchbox", { name: "Find a payee or category" }).fill(one!.payee);
  const row = section.locator("tbody tr").filter({ hasText: one!.payee }).first();
  const other = one!.mode === "auto" ? "suggest" : "auto";
  await row.getByRole("combobox", { name: `Filing for ${one!.payee}` }).selectOption(other);
  await expect(row.getByText("changed by you")).toBeVisible();
  await row.getByRole("button", { name: `Remove ${one!.payee}` }).click();
  await expect(section.locator("tbody tr").filter({ hasText: one!.payee })).toHaveCount(0);
  await section.getByLabel(/Show removed/).check();
  const removed = section.locator("tbody tr").filter({ hasText: one!.payee }).first();
  await removed.getByRole("button", { name: "Restore" }).click();
  await expect(removed.getByRole("combobox", { name: `Filing for ${one!.payee}` })).toHaveValue(one!.mode);   // back to the history
});

test("an account rule files a whole account to one category; large charges are always asked", async ({ page, request }) => {
  await page.goto("/rules");
  const section = page.getByRole("region", { name: "Account rules" });
  const owners = books.find((b) => b.id === HOME)!.owners;
  const choices = ((await (await request.get("/api/v1/questions/choices?entity_id=any&kind=bank")).json()).accounts as {
    id: string;
    name: string;
    entity_id: string;
  }[]).filter((a) => owners.includes(a.entity_id));
  const taken = new Set(((await (await request.get("/api/v1/rules")).json()).account_rules as { account_id: string }[]).map((r) => r.account_id));
  const account = choices.find((a) => !taken.has(a.id));
  test.skip(!account, "every account already has a rule");
  await section.getByRole("combobox", { name: "Account for a new rule" }).selectOption(account!.id);
  await section.getByRole("button", { name: /^Category: / }).click();
  await expect(section.locator(".choice-option").first()).toBeVisible();
  const search = section.getByRole("combobox", { name: "Category" });
  await search.press("Enter");
  const picked = await search.inputValue();
  await section.getByRole("button", { name: "Save" }).click();
  await section.getByRole("combobox", { name: "Filing for the new rule" }).selectOption("suggest");
  await section.getByRole("button", { name: "Add rule" }).click();
  const row = section.locator("tbody tr:not(.add-row)").filter({ hasText: account!.name }).first();
  await expect(row.getByRole("button", { name: `Filed to: ${picked}. Change` })).toBeVisible();
  await expect(row.getByRole("combobox", { name: `Filing for ${account!.name}` })).toHaveValue("suggest");
  // the exception
  const exception = page.getByRole("region", { name: "Exception" });
  await exception.getByRole("button", { name: /^Always ask above/ }).click();
  await exception.getByRole("textbox", { name: "Always ask above", exact: true }).fill("2500");
  await exception.getByRole("button", { name: "Save" }).click();
  await expect(exception.getByRole("button", { name: "Always ask above: $2,500.00. Change" })).toBeVisible();
  // clean up
  await row.getByRole("button", { name: `Remove the rule for ${account!.name}` }).click();
  await expect(section.locator("tbody tr:not(.add-row)").filter({ hasText: account!.name })).toHaveCount(0);
  await exception.getByRole("button", { name: /^Always ask above/ }).click();
  await exception.getByRole("textbox", { name: "Always ask above", exact: true }).fill("");
  await exception.getByRole("button", { name: "Save" }).click();
  await expect(exception.getByRole("button", { name: "Always ask above: none. Change" })).toBeVisible();
});
