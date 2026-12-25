// Banks and cards against a synthetic installation (FINSOFT_BANK_TEST_URL) whose server talks to a fake
// Plaid. Plaid Link itself is replaced in the page by a stub that returns a public token, so the flow is
// real from the button to the ledger: keys, connect, map accounts, sync, questions, transfer pairing.
import { expect, test } from "@playwright/test";

const base = process.env.FINSOFT_BANK_TEST_URL;
test.skip(!base, "needs the synthetic bank installation");
test.use({ baseURL: base });

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    (window as unknown as { Plaid: unknown }).Plaid = {
      create: (config: { token: string; onSuccess: (token: string, meta: unknown) => void }) => ({
        open: () =>
          setTimeout(() => {
            const kind = config.token.includes("loan") ? "loan" : config.token.includes("inv") ? "inv" : "bank";
            const institutions = {
              loan: { institution_id: "ins_9", name: "Home Lender" },
              inv: { institution_id: "ins_7", name: "Broker" },
              bank: { institution_id: "ins_1", name: "Test Bank" },
            };
            const tokens = { loan: "public-loan-123456", inv: "public-inv-123456", bank: "public-sandbox-123" };
            config.onSuccess(tokens[kind], { institution: institutions[kind] });
          }, 50),
        destroy: () => {},
      }),
    };
  });
});

test("connect a bank, map its accounts and answer its questions", async ({ page }) => {
  await page.goto("/sources");
  const banks = page.getByRole("region", { name: "Institution accounts" });
  await banks.getByLabel("Client ID").fill("client12345");
  await banks.getByLabel("Secret").fill("secret12345");
  await banks.getByLabel("Environment").selectOption("sandbox");
  await banks.getByRole("button", { name: "Save keys" }).click();
  await banks.getByRole("button", { name: "Connect a bank or card" }).click();
  await expect(banks.getByRole("heading", { name: "Test Bank" })).toBeVisible();
  await expect(banks.getByText("waiting for mapping").first()).toBeVisible();

  await expect(banks.getByLabel("Ledger account for Plaid Checking")).toHaveValue("chk");          // suggested by name
  await banks.getByRole("form", { name: "Map Plaid Checking" }).getByRole("button", { name: "Connect" }).click();
  await expect(banks.getByRole("form", { name: "Map Plaid Checking" })).toHaveCount(0);
  await banks.getByRole("form", { name: "Map Visa Signature" }).getByRole("button", { name: "Connect" }).click();
  await banks.getByRole("form", { name: "Map Business Checking" }).getByRole("button", { name: "Ignore" }).click();
  await expect(banks.getByText("Ignored accounts (1)")).toBeVisible();
  const savings = banks.getByRole("form", { name: "Map High Yield Savings" });
  await savings.getByLabel("Ledger account for High Yield Savings").selectOption("new");
  await savings.getByLabel("New account name").fill("Savings");
  await expect(savings.getByLabel("Owner")).toHaveValue("personal");                                    // the individual
  await savings.getByRole("button", { name: "Connect" }).click();
  await expect(banks.getByRole("form")).toHaveCount(0);

  await page.goto("/questions");
  const shop = page.getByRole("region", { name: /Strange Shop/ });
  await expect(shop.getByRole("heading", { name: "Paid to a payee FinSoft has not filed before" })).toBeVisible();
  await expect(shop).toContainText("$33.30");
  await expect(shop).toContainText("STRANGE SHOP 9");                                                // the bank's own description
  await expect(shop.getByLabel("Always treat this payee this way")).not.toBeChecked();
  await shop.getByLabel("Always treat this payee this way").check();
  await shop.getByRole("combobox", { name: "Category" }).selectOption({ label: "Groceries" });
  await expect(shop.getByLabel("Payee", { exact: true })).toHaveValue("Strange Shop");                     // what will be saved
  await expect(shop.getByLabel("Memo", { exact: true })).toHaveValue("");                                  // the bank's wording is kept apart
  await shop.getByLabel("Memo", { exact: true }).fill("birthday present");
  await shop.getByRole("button", { name: "Save answer" }).click();
  await expect(shop).toHaveCount(0);

  const coffee = page.getByRole("region", { name: /Coffee Place/ });
  await coffee.getByLabel("A payment").check();
  await coffee.getByRole("button", { name: "Split…" }).click();
  await coffee.getByLabel("Split 1 category or account").selectOption({ label: "Groceries" });
  await coffee.getByLabel("Split 1 amount").fill("10");
  await coffee.getByLabel("Split 2 category or account").selectOption({ label: "Auto:Fuel" });
  await expect(coffee.getByText("Left to split: $8.75")).toBeVisible();
  await expect(coffee.getByRole("button", { name: "Save answer" })).toBeDisabled();
  await coffee.getByLabel("Split 2 amount").fill("8.75");
  await coffee.getByLabel("Split 2 memo").fill("snacks for the road");
  await expect(coffee.getByText("Adds up")).toBeVisible();
  await expect(coffee.getByLabel("Always treat this payee this way")).toHaveCount(0);           // a split is never a rule
  await coffee.getByRole("button", { name: "Save answer" }).click();
  await expect(coffee).toHaveCount(0);

  const opening = page.getByRole("region", { name: /opening balance/ });
  await expect(opening.getByLabel(/Opening balance on/)).toHaveValue("1300");                         // 1500 less the 200 synced
  await opening.getByRole("button", { name: "Save answer" }).click();
  await expect(opening).toHaveCount(0);

  await page.goto("/sources");
  const row = page.getByRole("row", { name: /High Yield Savings/ });
  await expect(row).toContainText("$1,500.00");
  await expect(row).toContainText("$0.00");                       // the book's own account: no owner shown

  await page.goto("/rules");
  const mine = page.getByRole("region", { name: "Your rules" });
  await expect(mine).toContainText("Payee Strange Shop");                                    // the rule follows the payee
  await expect(mine).toContainText("Payment to Groceries");
  await expect(page.getByRole("region", { name: "Learned from your books" })).toContainText("market");
  await mine.getByRole("button", { name: /Remove rule/ }).click();
  await expect(mine).toContainText("No rules yet.");
});

test("connect a mortgage and split its payment", async ({ page }) => {
  await page.goto("/sources");
  const banks = page.getByRole("region", { name: "Institution accounts" });
  await banks.getByRole("button", { name: "Connect a mortgage or loan" }).click();
  await expect(banks.getByRole("heading", { name: "Home Lender" })).toBeVisible();
  await expect(banks.getByLabel("Ledger account for Home Loan")).toHaveValue("mortgage");                // secured by the house
  await banks.getByRole("form", { name: "Map Home Loan" }).getByRole("button", { name: "Connect" }).click();
  await banks.getByRole("form", { name: "Map Student Loan" }).getByRole("button", { name: "Ignore" }).click();
  await expect(banks.getByRole("form")).toHaveCount(0);
  const loan = page.getByRole("row", { name: /Home Loan/ });
  await expect(loan).toContainText("6.5%");

  await page.goto("/questions");
  const payment = page.getByRole("region", { name: /HOME LENDER PMT/ });
  await expect(payment.getByRole("heading", { name: /A loan payment to split/ })).toBeVisible();
  await expect(payment.getByRole("note")).toContainText("principal $410.00, interest $690.00, escrow and fees $400.00");
  await expect(payment.getByLabel("Split 1 category or account")).toHaveValue("a:mortgage");
  await expect(payment.getByLabel("Split 1 amount")).toHaveValue("410");
  await expect(payment.getByLabel("Split 2 amount")).toHaveValue("690");
  await payment.getByLabel("Split 2 amount").fill("");
  await expect(payment.getByRole("button", { name: "Save answer" })).toBeDisabled();                     // the split does not add up
  await payment.getByLabel("Ignore this transaction").check();
  await expect(payment.getByRole("button", { name: "Save answer" })).toBeEnabled();                      // ignoring needs no split
  await payment.getByLabel("A payment").check();
  await payment.getByLabel("Split 2 amount").fill("690");
  await payment.getByLabel("Split 2 category or account").selectOption({ label: "Auto" });
  await payment.getByLabel("Split 3 category or account").selectOption({ label: "Groceries" });
  await expect(payment.getByText("Adds up")).toBeVisible();
  await payment.getByRole("button", { name: "Save answer" }).click();
  await expect(payment).toHaveCount(0);

  await page.goto("/sources");
  await page.getByRole("region", { name: "Institution accounts" }).getByRole("button", { name: "Sync now" }).click();
  await expect(page.getByRole("region", { name: "Institution accounts" }).getByRole("button", { name: "Sync now" })).toBeEnabled();
  // a sync says what it did: the bank's data at Plaid is two days old, and syncing does not change that
  await expect(banks.getByText(/^Synced at \d/)).toContainText("Plaid has nothing newer yet from Test Bank");
  await expect(banks.getByText(/^Synced at \d/)).not.toContainText("Home Lender");
  await expect(banks.getByRole("columnheader", { name: "Data as of" }).first()).toBeVisible();
  await expect(banks.getByText(/Plaid's last attempt to collect its data failed/)).toHaveCount(1);       // the bank, not the lender
  await page.goto("/questions");
  const balance = page.getByRole("region", { name: /the books say/ });
  await expect(balance.getByRole("heading", { name: "A loan's balance differs from the lender's" })).toBeVisible();
  await balance.getByLabel("Bring the books to the lender's balance").check();
  await balance.getByRole("combobox", { name: "Category" }).selectOption({ label: "Auto" });
  await balance.getByRole("button", { name: "Save answer" }).click();
  await expect(balance).toHaveCount(0);

  await page.goto("/sources");
  const after = page.getByRole("row", { name: /Home Loan/ });
  await expect(after).toContainText("−$198,590.00");
  await expect(after.getByRole("cell").nth(4)).toHaveText("$0.00");
});

test("connect a brokerage, identify a security and check holdings", async ({ page }) => {
  await page.goto("/sources");
  const banks = page.getByRole("region", { name: "Institution accounts" });
  await banks.getByRole("button", { name: "Connect a brokerage or exchange" }).click();
  await expect(banks.getByRole("heading", { name: "Broker" })).toBeVisible();
  await expect(banks.getByLabel("Ledger account for Individual Brokerage")).toHaveValue("brk");
  await banks.getByRole("form", { name: "Map Individual Brokerage" }).getByRole("button", { name: "Connect" }).click();
  const roth = banks.getByRole("form", { name: "Map Roth IRA" });
  await roth.getByLabel("Ledger account for Roth IRA").selectOption("new");
  await roth.getByRole("button", { name: "Connect" }).click();
  await expect(banks.getByRole("form")).toHaveCount(0);

  await page.goto("/questions");
  const newco = page.getByRole("region", { name: /which security is NEWCO/ });
  await expect(newco).toContainText("New Co");
  await newco.getByLabel("A new security").check();
  await newco.getByRole("button", { name: "Save answer" }).click();
  await expect(newco).toHaveCount(0);
  const opening = page.getByRole("region", { name: /opening positions/ });
  await expect(opening.getByRole("row", { name: /GDX/ })).toContainText("$90.00");
  await opening.getByRole("button", { name: "Save answer" }).click();
  await expect(opening).toHaveCount(0);

  await page.goto("/sources");
  const brk = page.getByRole("row", { name: /Individual Brokerage/ });
  await expect(brk.getByRole("cell").nth(4)).toHaveText("$0.00");                                     // the books equal the broker
  await expect(page.getByRole("row", { name: /Roth IRA/ }).first().getByRole("cell").nth(4)).toHaveText("$0.00");
  const groups = page.getByRole("region", { name: "Institution accounts" });
  await expect(groups.getByRole("group", { name: "Brokerages and exchanges" })).toContainText("Broker");
  await expect(groups.getByRole("group", { name: "Mortgages and loans" })).toContainText("Home Lender");
  await expect(groups.getByRole("group", { name: "Banks and cards" })).toContainText("Test Bank");
  const exchanges = groups.getByRole("group", { name: "Brokerages and exchanges" });
  await expect(exchanges).toContainText("Kraken (direct)");
  await exchanges.getByRole("button", { name: "Connect Kraken" }).click();
  const form = exchanges.getByRole("form", { name: "Connect Kraken" });
  await expect(form.getByLabel("Your Kraken account")).toContainText("Kraken");                    // the book's exchange account
  await expect(form.getByLabel("API key")).toBeVisible();                                           // no key on this computer: a new one
  await exchanges.getByRole("button", { name: "Cancel" }).click();
});
