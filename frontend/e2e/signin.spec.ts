// Sign-in, session-protected writes and sign-out, against an installation that has users (a
// container, or scripts/signin_test_server.py at FINSOFT_SIGNIN_TEST_URL). Runs only when FINSOFT_TEST_USER and
// FINSOFT_TEST_PASSWORD (test values) are set.
import { expect, test } from "@playwright/test";

const user = process.env.FINSOFT_TEST_USER;
const password = process.env.FINSOFT_TEST_PASSWORD;
test.skip(!user || !password, "needs a test installation with a user");
if (process.env.FINSOFT_SIGNIN_TEST_URL) test.use({ baseURL: process.env.FINSOFT_SIGNIN_TEST_URL });

test("sign-in gates the app; writes carry the session token; sign-out ends it", async ({ page }) => {
  await page.goto("/");
  const form = page.getByRole("form", { name: "Sign in" });
  await expect(form).toBeVisible();
  expect((await page.request.get("/api/v1/books")).status()).toBe(401);

  await form.getByLabel("Name").fill(user!);
  await form.getByLabel("Password").fill("not-the-password");
  await form.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toContainText("wrong");

  await form.getByLabel("Password").fill(password!);
  await form.getByRole("button", { name: "Sign in" }).click();
  await expect(page.locator(".sidebar-user")).toHaveText(user!);          // the user, beside Sign out
  await expect(page.locator(".sidebar")).toBeVisible();

  await page.reload();
  await expect(page.locator(".sidebar-user")).toHaveText(user!);          // the user, beside Sign out

  // a write: the session's token is required, and the change is logged under the user
  const result = await page.evaluate(async () => {
    const session = await (await fetch("/api/v1/session")).json();
    const post = (token: string, name: string) =>
      fetch("/api/v1/ledger/accounts/chk/name", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Finsoft-Token": token },
        body: JSON.stringify({ name }),
      }).then((r) => r.status);
    return [await post("wrong", "Everyday"), await post(session.token, "Everyday"), await post(session.token, "Checking")];
  });
  expect(result).toEqual([403, 200, 200]);

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("form", { name: "Sign in" })).toBeVisible();
  expect((await page.request.get("/api/v1/books")).status()).toBe(401);
});
