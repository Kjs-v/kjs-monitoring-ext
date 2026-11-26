import { expect, type Page, test } from "@playwright/test";

// Test accounts created by e2e/backend_server.py (temporary database, fake CRM).
const OWNER = { email: "owner@e2e.test", password: "e2e-owner-password" };
const MANAGER = { email: "manager@e2e.test", password: "e2e-manager-password" };
const SHOTS = "test-results/pages";

async function login(page: Page, who = OWNER) {
  await page.goto("/");
  await expect(page).toHaveURL(/#\/login/);
  await page.getByLabel("Email").fill(who.email);
  await page.getByLabel("Password").fill(who.password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Live status" })).toBeVisible();
}

function trackErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (m) => {
    if (m.type() === "error") errors.push(`console: ${m.text()}`);
  });
  return errors;
}

test.describe("sign-in", () => {
  test("wrong password is refused, right one opens live status", async ({ page }) => {
    await page.goto("/");
    await page.getByLabel("Email").fill(OWNER.email);
    await page.getByLabel("Password").fill("not-the-password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByText("wrong email or password")).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/01-login-error.png` });
    await page.getByLabel("Password").fill(OWNER.password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { name: "Live status" })).toBeVisible();
  });

  test("sign out returns to the login page and protects pages", async ({ page }) => {
    await login(page);
    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/#\/login/);
    await page.goto("/#/reports");
    await expect(page).toHaveURL(/#\/login/);
  });

  test("invalid CRM SSO link shows an error", async ({ page }) => {
    await page.goto("/#/sso?token=not-a-real-token");
    await expect(page.getByText(/invalid or expired/)).toBeVisible();
  });
});

test.describe("owner", () => {
  test("live status shows counts, states and filters", async ({ page }) => {
    const errors = trackErrors(page);
    await login(page);
    const table = page.locator("table");
    await expect(table.getByText("Priya Sharma")).toBeVisible();
    await expect(table.getByRole("row", { name: /Anita Desai/ })).toContainText("Break");
    await expect(table.getByRole("row", { name: /Rahul Verma/ })).toContainText("Locked");
    await expect(table.getByRole("row", { name: /Priya Sharma/ })).toContainText("Working");
    await page.screenshot({ path: `${SHOTS}/02-live.png`, fullPage: true });

    await page.getByPlaceholder("Search name, id or laptop").fill("karan");
    await expect(table.locator("tbody tr")).toHaveCount(1);
    await page.getByPlaceholder("Search name, id or laptop").fill("");
    await page.getByRole("button", { name: /^Locked/ }).click();
    await expect(table.locator("tbody tr")).toHaveCount(2);
    expect(errors).toEqual([]);
  });

  test("employee day: KPIs, timeline, top lists, screenshots viewer, activity", async ({ page }) => {
    const errors = trackErrors(page);
    await login(page);
    await page.locator("table").getByRole("link", { name: "Priya Sharma" }).click();
    await expect(page.getByRole("heading", { name: "Priya Sharma" })).toBeVisible();
    await expect(page.getByText("Working time").first()).toBeVisible();
    await expect(page.getByRole("heading", { name: "Timeline" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Top apps" })).toBeVisible();
    // seeded data may cross midnight, so today has 1-3 screenshots
    await expect(page.getByRole("heading", { name: /Screenshots \([123]\)/ })).toBeVisible();
    const thumbs = page.getByRole("img", { name: /Screenshot at/ });
    const n = await thumbs.count();
    expect(n).toBeGreaterThan(0);
    // images really load through signed URLs
    await expect.poll(async () => thumbs.first().evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth)).toBeGreaterThan(0);
    await page.screenshot({ path: `${SHOTS}/03-employee-day.png`, fullPage: true });

    await thumbs.first().click();
    await expect(page.getByText(`1 / ${n}`)).toBeVisible();
    if (n > 1) {
      await page.keyboard.press("ArrowRight");
      await expect(page.getByText(`2 / ${n}`)).toBeVisible();
    }
    await page.screenshot({ path: `${SHOTS}/04-lightbox.png` });
    await page.keyboard.press("Escape");
    await expect(page.getByText(` / ${n}`)).toBeHidden();

    await expect(page.locator("table").getByText(/code\.exe|chrome\.exe|teams\.exe/).first()).toBeVisible();
    // two days back: no data, but no crash (yesterday may have seeded data after midnight)
    await page.getByRole("button", { name: "←" }).click();
    await page.getByRole("button", { name: "←" }).click();
    await expect(page.getByText("No activity recorded for this day.")).toBeVisible();
    expect(errors).toEqual([]);
  });

  test("unlock requests: reject needs a comment, approve removes it", async ({ page }) => {
    await login(page);
    await page.getByRole("link", { name: /Unlock requests/ }).click();
    const cards = page.locator(".card", { hasText: "Reason:" });
    await expect(cards).toHaveCount(2);
    await page.screenshot({ path: `${SHOTS}/05-approvals.png`, fullPage: true });

    const rahul = cards.filter({ hasText: "Rahul Verma" });
    await rahul.getByRole("button", { name: "Reject" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByRole("button", { name: "Reject" })).toBeDisabled();
    await dialog.getByRole("textbox").fill("Please call me first");
    await dialog.getByRole("button", { name: "Reject" }).click();
    await expect(cards).toHaveCount(1);

    const karan = cards.filter({ hasText: "Karan Mehta" });
    await karan.getByRole("button", { name: "Approve" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Approve and unlock" }).click();
    await expect(page.getByText("No pending requests.")).toBeVisible();

    await page.getByRole("button", { name: "Rejected" }).click();
    await expect(page.getByText("comment: Please call me first")).toBeVisible();
    await page.getByRole("button", { name: "Approved" }).click();
    await expect(page.getByRole("link", { name: "Karan Mehta" })).toBeVisible();

    // live status reflects the decisions
    await page.getByRole("link", { name: "Live status" }).click();
    await expect(page.locator("table").getByRole("row", { name: /Karan Mehta/ })).toContainText("Working");
    await expect(page.locator("table").getByRole("row", { name: /Rahul Verma/ })).toContainText("Locked");
  });

  test("reports: chart, table and Excel export", async ({ page }) => {
    const errors = trackErrors(page);
    await login(page);
    await page.getByRole("link", { name: "Reports" }).click();
    await expect(page.getByText("Choose an employee to see the report.")).toBeVisible();
    await page.locator("select").first().selectOption("EMP-1");
    await expect(page.getByRole("heading", { name: "Minutes per day" })).toBeVisible();
    await expect(page.locator(".recharts-bar-rectangle").first()).toBeVisible();
    await expect(page.locator("tbody tr")).toHaveCount(7);
    await page.screenshot({ path: `${SHOTS}/06-reports.png`, fullPage: true });

    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Export Excel (CSV)" }).click();
    const file = await download;
    expect(file.suggestedFilename()).toMatch(/^report-EMP-1-.*\.csv$/);
    const text = await (await file.createReadStream()).toArray().then((b) => Buffer.concat(b).toString("utf8"));
    expect(text.split("\r\n")).toHaveLength(8);
    expect(text).toContain("Priya Sharma");
    expect(errors).toEqual([]);
  });

  test("enrollment token shows a copyable install command; revoke works", async ({ page }) => {
    await login(page);
    await page.getByRole("link", { name: "Laptops & enrollment" }).click();
    const row = page.locator("tr", { hasText: "Other Team" });
    await row.getByRole("button", { name: "Enroll laptop" }).click();
    await page.getByRole("button", { name: "Create token" }).click();
    await expect(page.locator("pre")).toContainText("install.ps1 -ServerUrl");
    await expect(page.locator("pre")).toContainText("-EnrollToken");
    await page.screenshot({ path: `${SHOTS}/07-enroll.png` });
    await page.getByRole("button", { name: "Done" }).click();

    const priya = page.locator("tr", { hasText: "Priya Sharma" });
    await priya.getByRole("button", { name: "revoke" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Revoke" }).click();
    await expect(priya.locator(".line-through")).toBeVisible();
  });

  test("config editor refuses invalid YAML and applies a valid change", async ({ page }) => {
    await login(page);
    await page.getByRole("link", { name: "Settings (config)" }).click();
    const editor = page.locator("textarea");
    await expect(editor).toContainText("screenshot_interval_min: 10");
    const before = await page.getByText(/version/).first().textContent();

    const original = await editor.inputValue();
    await editor.fill(original + "\nnot_a_real_setting: true\n");
    await page.getByRole("button", { name: "Save and apply" }).click();
    await expect(page.getByText(/Not saved:/)).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/08-config-invalid.png`, fullPage: true });

    await editor.fill(original.replace("screenshot_interval_min: 10", "screenshot_interval_min: 15"));
    await page.getByRole("button", { name: "Save and apply" }).click();
    await expect(page.getByText(/Saved as version/)).toBeVisible();
    await expect(page.getByText(/version/).first()).not.toHaveText(before!);

    await page.getByPlaceholder("Employee ID (e.g. EMP-1)").fill("EMP-1");
    await page.getByRole("button", { name: "Show" }).click();
    await expect(page.locator("pre").last()).toContainText('"screenshot_interval_min": 15');

    // put it back for other runs
    await editor.fill(original);
    await page.getByRole("button", { name: "Save and apply" }).click();
    await expect(page.getByText(/Saved as version/)).toBeVisible();
  });

  test("alerts and audit log record what happened", async ({ page }) => {
    await login(page);
    await page.getByRole("link", { name: /Alerts/ }).click();
    await page.getByLabel("Open only").uncheck();
    await expect(page.getByText(/Unlock requested|Unlock rejected/).first()).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/09-alerts.png`, fullPage: true });

    await page.getByRole("link", { name: "Audit log" }).click();
    await expect(page.getByRole("cell", { name: "View screenshots" }).first()).toBeVisible();
    await expect(page.getByRole("cell", { name: "Update config" }).first()).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/10-audit.png`, fullPage: true });
  });
});

test.describe("manager", () => {
  test("sees only their team, no screenshots, no admin pages", async ({ page }) => {
    await login(page, MANAGER);
    await expect(page.getByRole("link", { name: "Laptops & enrollment" })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Settings (config)" })).toHaveCount(0);
    await expect(page.getByRole("link", { name: "Audit log" })).toHaveCount(0);
    await expect(page.locator("table").getByText("Other Team")).toHaveCount(0); // other manager's employee
    await expect(page.locator("table").getByText("Priya Sharma")).toBeVisible();
    await page.screenshot({ path: `${SHOTS}/11-manager-live.png`, fullPage: true });

    await page.goto("/#/config");
    await expect(page.getByRole("heading", { name: "Live status" })).toBeVisible();

    await page.goto("/#/employee/EMP-1");
    await expect(page.getByRole("heading", { name: "Timeline" })).toBeVisible();
    await expect(page.getByRole("heading", { name: /Screenshots/ })).toHaveCount(0);

    await page.goto("/#/employee/EMP-5");
    await expect(page.getByText("employee not in your team")).toBeVisible();
  });
});
