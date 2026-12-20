import { expect } from "@playwright/test";
import { test, enter, model, withKey } from "./durable-helpers";
import { button, close, nav, open, row, runId, submit } from "./staff-helpers";

test("客户双钥重叠期都能调用，切换后仅保留替换令牌", async ({ page }) => {
  await enter(page, "tokens");
  const tag = runId();
  const old = "old-" + tag,
    next = "new-" + tag;
  await page.getByLabel("名称", { exact: true }).fill(old);
  await button(page, "签发").click();
  const issued = page.getByRole("dialog", { name: "令牌已签发" });
  const previous = (await issued.locator("code").innerText()).trim();
  await close(issued);
  const invoke = async (key: string) =>
    (
      await page.request.post("/v1/chat/completions", {
        headers: { Authorization: "Bearer " + key },
        data: {
          model,
          messages: [{ role: "user", content: "ok" }],
          max_tokens: 3,
        },
      })
    ).status();
  const revoke = async (alias: string) => {
    await button(row(page, alias), "吊销").click();
    await button(page, "吊销").last().click();
    await expect(button(row(page, alias), "吊销")).toHaveCount(0);
  };
  try {
    const impact = await open(
      row(page, old),
      "监测与应急",
      "监测与应急 · " + old,
    );
    await expect(impact).toContainText("已投影");
    const d = await open(impact, "双钥轮换");
    await d.getByLabel("替换令牌名称").fill(next);
    await submit(d, undefined, "签发替换令牌");
    const replacement = (await impact.locator("code").innerText()).trim();
    expect(replacement !== previous).toBeTruthy();
    await button(impact, "已安全保存").click();
    await expect(impact).toContainText("旧令牌截止");
    await close(impact);
    expect(await invoke(previous)).toBe(200);
    expect(await invoke(replacement)).toBe(200);
    await revoke(old);
    expect(await invoke(previous)).toBe(401);
    expect(await invoke(replacement)).toBe(200);
  } finally {
    await page.reload();
    await expect(row(page, old)).toBeVisible();
    for (const alias of [old, next])
      if (await button(row(page, alias), "吊销").count()) await revoke(alias);
  }
});

test("客户配置单钥风险阈值、站内通知、分时用量与账单订阅，不开启外发", async ({
  page,
}) => {
  await withKey(page, async (key) => {
    await nav(page, "/admin/my/notifications");
    const desk = page
      .locator("details")
      .filter({
        has: page.locator("summary").filter({ hasText: "分级提醒与回执" }),
      });
    await desk.locator("summary").click();
    const d = await open(desk, "调整分级提醒");
    await d.getByLabel("预警 P2").fill("65");
    await expect(button(d, "保存")).toBeDisabled();
    await d.getByLabel("预警 P2").fill("80");
    await d.getByLabel("单令牌每小时次数").fill("1");
    await d.getByLabel("钱包基准").fill("1000");
    for (const box of await d
      .getByRole("group", { name: "风险与恢复时对外投递" })
      .getByRole("checkbox")
      .all())
      await box.uncheck();
    await submit(d, undefined, "保存");
    const rsp = await page.request.post("/v1/chat/completions", {
      headers: { Authorization: "Bearer " + key },
      data: {
        model,
        messages: [{ role: "user", content: "ok" }],
        max_tokens: 3,
      },
    });
    expect(rsp.status()).toBe(200);
    await submit(await open(desk, "立即检查"));
    await expect(desk).toContainText("钱包基准额度");
    await desk.getByLabel("显示正常及未上报项目").check();
    await desk.getByRole("link", { name: "查看单钥用量" }).first().click();
    await expect(page.getByText("单令牌用量 · 最近 24 小时")).toBeVisible();
    await page.getByText("逐小时用量与费用").click();
    await nav(page, "/admin/my/billing");
    const panel = page.getByRole("region", { name: "账单订阅与预算预测" });
    await panel.getByLabel("站内订阅频率").selectOption("monthly");
    await panel.getByLabel("达到 100%").check();
    await button(panel, "保存订阅").click();
    await expect(panel).toContainText("已更新站内订阅频率");
    await page.reload();
    await expect(panel.getByLabel("站内订阅频率")).toHaveValue("monthly");
    await expect(panel).toContainText("近 30 个完整自然日");
  });
});
