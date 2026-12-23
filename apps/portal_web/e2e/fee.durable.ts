import { expect } from "@playwright/test";
import { test } from "./durable-helpers";
import { cancel, login, open } from "./staff-helpers";

test("试算平台费 · 真实部门用量的均摊、按成本和基点，修改后清除结果", async ({
  page,
}) => {
  await login(page, "finance", "/admin/governance");
  const month = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" })
    .format(new Date())
    .slice(0, 7);
  await page.getByLabel("账期", { exact: true }).fill(month);
  const dialog = await open(page, "录入供应商账单");
  await dialog.getByLabel("另行分摊平台运营费").check();
  const amount = dialog
    .locator("label")
    .filter({ hasText: "运营费金额" })
    .locator("input:visible");
  await amount.fill("0.010001");
  const region = dialog.getByRole("region", { name: "平台费试算" });
  await expect(region).toContainText("正式分摊前需补齐项目");
  const submit = region.getByRole("button", { name: "试算平台费" });
  for (const basis of ["equal", "usage", "fixed"]) {
    await dialog.getByLabel("分摊方式").selectOption(basis);
    await expect(region.locator("table")).toHaveCount(0);
    if (basis === "fixed") {
      const weights = dialog.getByLabel(/分摊基点/);
      const count = await weights.count();
      expect(count).toBeGreaterThan(1);
      await weights.first().fill("11000");
      await expect(submit).toBeDisabled();
      const unit = Math.floor(10000 / count);
      for (let i = 0; i < count; i++) {
        await weights
          .nth(i)
          .fill(String(i ? unit : 10000 - unit * (count - 1)));
      }
    }
    const response = page.waitForResponse((r) =>
      r.url().endsWith("/fee-preview"),
    );
    await submit.click();
    expect((await response).status()).toBe(200);
    const cells = region.locator("tbody td:last-child");
    await expect(cells.first()).toBeVisible();
    const micros = (await cells.allTextContents()).map((v) =>
      Math.round(Number(v) * 1e6),
    );
    expect(micros.reduce((a, b) => a + b, 0)).toEqual(10001);
    if (basis === "equal")
      expect(Math.max(...micros) - Math.min(...micros)).toBe(1);
  }
  await amount.fill("0");
  await expect(submit).toBeDisabled();
  await expect(region.locator("table")).toHaveCount(0);
  await cancel(dialog);
});
