import { createHmac } from "node:crypto";
import { expect, type Page, test } from "@playwright/test";

const EMAIL = process.env.DEMO_EMAIL ?? "owner@example.com", PASSWORD = process.env.DEMO_PASSWORD ?? "example-demo-password";
const shot = (page: Page, name: string) => page.screenshot({ path: `../docs/images/${name}.png` });

function totp(secret: string): string {
  const bits = [...secret].map((c) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0")).join("");
  const key = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)));
  const time = Buffer.alloc(8);
  time.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000)));
  const mac = createHmac("sha1", key).update(time).digest(), at = mac[19] & 15;
  return String((mac.readUInt32BE(at) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

test("an owner signs in, moves IT Glue into Hudu and reviews the result", async ({ page }) => {
  const problems: string[] = [];
  page.on("console", (m) => { if (m.type() === "error" && !/status of (401|403)/.test(m.text())) problems.push(m.text()); });
  page.on("pageerror", (e) => problems.push(e.message));

  await page.goto("/");
  await page.getByLabel("Email").fill(EMAIL);
  await page.getByLabel("Password").fill(PASSWORD);
  await shot(page, "sign-in");
  await page.getByRole("button", { name: "Sign in" }).click();
  const secret = (await page.locator("code.secret").textContent())!;
  await page.getByLabel(/6-digit code/).fill(totp(secret));
  await page.getByRole("button", { name: "Verify" }).click();

  await expect(page.getByRole("heading", { name: "Hudu tools" })).toBeVisible();
  await expect(page.getByText("None yet")).toBeVisible();
  await shot(page, "home");
  await page.keyboard.press("n");

  await page.getByLabel("Address").fill("http://mock:9000");
  await page.getByLabel("API key").first().fill("hudu-example-key-000");
  await page.getByLabel("API key").last().fill("ITG.wrong-key");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.locator(".notice.bad")).toBeVisible();
  await page.getByLabel("API key").last().fill("ITG.example-key-000");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.locator(".notice.ok")).toHaveCount(2);
  await shot(page, "wizard-connect");
  await page.getByRole("button", { name: "Continue" }).click();
  await shot(page, "wizard-choose");
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("button", { name: "Run the start checks" })).toBeDisabled();
  await page.getByRole("checkbox").first().check();
  await shot(page, "wizard-start");
  await page.getByRole("button", { name: "Run the start checks" }).click();

  // The demo Hudu has a layout "Backups", IT Glue has "Backup": the run stops and asks.
  await expect(page.getByRole("heading", { name: "Choose how to handle these layouts" })).toBeVisible({ timeout: 40_000 });
  await page.getByText("Compare the fields").click();
  await shot(page, "layout-choice");
  await page.getByRole("radio").first().check();
  await page.getByRole("button", { name: "Start the migration" }).click();

  await expect(page.locator("header .status.busy")).toBeVisible({ timeout: 40_000 });
  await page.waitForTimeout(1500);
  await shot(page, "progress-running");
  await expect(page.locator("header .status.warn")).toHaveText("Finished, with issues", { timeout: 90_000 });
  await shot(page, "progress");
  for (const [tab, name] of [["Issues", "issues"], ["Threads and cost", "threads"], ["Start checks", "checks"], ["Options", "options"], ["Log", "log"]]) {
    await page.getByRole("link", { name: tab }).last().click();
    await page.waitForTimeout(700);
    await shot(page, name);
  }

  const [log] = await Promise.all([page.waitForEvent("download"), page.goto(page.url().replace(/options$/, "log")).then(() => page.getByRole("button", { name: "Download" }).first().click())]);
  expect(await (await import("node:fs/promises")).readFile((await log.path())!, "utf8")).toContain("finished: completed_with_issues");

  await page.keyboard.press("m");
  await expect(page.getByRole("row")).toHaveCount(2);
  await page.keyboard.press("s");
  await page.waitForTimeout(400);
  await shot(page, "settings-connections");
  await page.getByRole("row").nth(1).click();
  await page.getByRole("link", { name: "Clients and items" }).click();
  await expect(page.getByRole("link", { name: "Example Dental" }).first()).toBeVisible();
  await shot(page, "connection-items");
  await page.keyboard.press("s");
  await page.getByRole("link", { name: "API keys" }).click();
  await page.getByLabel("Name").fill("Reporting");
  await page.getByRole("button", { name: "Create key" }).click();
  await expect(page.getByText("Copy the key now")).toBeVisible();
  await expect(page.getByRole("cell", { name: "Reporting" })).toBeVisible();
  await page.evaluate(() => { document.querySelector("code.secret")!.textContent = "shown here once"; });
  await shot(page, "settings-api-keys");
  await page.getByRole("link", { name: "People" }).click();
  await page.waitForTimeout(400);
  await shot(page, "settings-people");
  await page.getByRole("link", { name: "Audit log" }).click();
  await expect(page.getByRole("row").nth(3)).toBeVisible();
  await shot(page, "settings-audit");
  await page.reload();
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("button", { name: "Sign in" })).toBeVisible();
  expect(problems).toEqual([]);
});
