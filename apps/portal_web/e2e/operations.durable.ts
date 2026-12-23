import { expect } from "@playwright/test";
import { button, login, choose, open, submit, runId } from "./staff-helpers";
import { test, enter, model, channel, withKey } from "./durable-helpers";

test("自建渠道策略仿真、审批、回读和真实受限令牌调用", async ({
  page,
  browser,
  baseURL,
}) => {
  const review = await browser.newPage({ baseURL });
  try {
    await login(page, "admin", "/admin/routing");
    await login(review, "admin2", "/admin/routing");
    await button(page, "编辑策略").click();
    await page.getByLabel("默认策略").selectOption("cost-based-routing");
    await page.getByLabel("会话亲和").check();
    await page.getByLabel("跨渠道总尝试上限").fill("4");
    await page.getByLabel("连接时限（毫秒）").fill("1500");
    await page.getByLabel("首包时限（毫秒）").fill("5000");
    await page.getByLabel("共享熔断故障率").fill("50");
    await page.getByLabel("熔断样本数").fill("30");
    await page.getByLabel("按近期故障调整重试率").check();
    await page.getByLabel("默认选路档位").selectOption("balanced");
    const channels = await page.getByLabel("评分渠道").evaluateAll(
      rows => rows.map(row => (row as HTMLSelectElement).value)
    );
    const current = channels.indexOf(channel);
    if (current >= 0)
      await button(page, "移除评分").nth(current).click();
    await button(page, "登记渠道评分").click();
    await page.getByLabel("评分渠道").last().selectOption(channel);
    const score = page.getByLabel("质量评分").last();
    await score.fill((await score.inputValue()) === "82" ? "83" : "82");
    await page.getByLabel("预期重试率").last().fill("10");
    if (!(await page.getByLabel("匹配模型").count()))
      await button(page, "添加选路规则").click();
    await page.getByLabel("匹配模型").last().selectOption(model);
    await page
      .getByLabel("规则渠道 " + channel)
      .last()
      .check();
    await page.getByLabel("规则优先级").last().fill("80");
    await page.getByLabel("命中动作").last().selectOption("restrict");
    await page.getByLabel("单令牌 RPM 上限").fill("120");
    await page.getByLabel("单令牌 TPM 上限").fill("32000");
    await page.getByLabel("单令牌并发上限").fill("6");
    await page.getByLabel("幂等窗口（秒）").fill("7200");
    await page.getByLabel("放量比例").last().fill("100");
    const note = "核对自建渠道规则 " + runId();
    await page.getByLabel("变更原因").fill(note);
    await button(page, "运行仿真").click();
    const report = page.getByRole("region", { name: "仿真报告" });
    await expect(report).toContainText("近 30 天");
    await expect(report).toContainText("仅限目标渠道");
    await button(page, "提交审批").click();
    await expect(button(page, "撤回变更")).toBeVisible();
    await expect(button(page, "批准并发布")).toHaveCount(0);
    await review.reload();
    const pending = review.getByRole("article").filter({ hasText: note });
    await expect(pending).toBeVisible();
    await submit(
      await open(review, "批准并发布"),
      "核对范围与预算",
      "确认发布",
    );
    await expect(review.getByText("回读一致", { exact: true })).toBeVisible();
    await page.reload();
    await expect(page.getByText("回读一致", { exact: true })).toBeVisible();
    await button(page, "编辑策略").click();
    await expect(page.getByLabel("匹配模型").last()).toHaveValue(model);
    await expect(page.getByLabel("评分渠道").last()).toHaveValue(channel);
    await expect(page.getByLabel("会话亲和")).toBeChecked();
  } finally {
    await review.close();
  }
  const customer = await browser.newPage({ baseURL });
  try {
    await withKey(customer, async (key) => {
      const post = (content = "Say ok") =>
        customer.request.post("/v1/chat/completions", {
          headers: {
            Authorization: "Bearer " + key,
            "Idempotency-Key": "policy-" + run,
          },
          data: {
            model,
            messages: [{ role: "user", content }],
            max_tokens: 3,
          },
        });
      const run = runId();
      const one = await post();
      expect(one.status()).toBe(200);
      const first = await one.json();
      expect(first.usage.total_tokens).toBeGreaterThan(0);
      const two = await post();
      expect(two.status()).toBe(409);
      const id = one.headers()["x-request-id"];
      expect(id).toBeTruthy();
      expect((await two.json()).error).toMatchObject({
        code: "idempotency_replay",
        original_request_id: id,
      });
      const changed = await post("different");
      expect(changed.status()).toBe(409);
      expect((await changed.json()).error.code).toBe("idempotency_conflict");
    });
  } finally {
    await customer.close();
  }
});

test("客户从实际站内回执进入通知、已读和阈值校验", async ({ page }) => {
  await enter(page, "notifications");
  const list = page.getByRole("list", { name: "通知列表" });
  await expect(list).toContainText("充值");
  if (await button(page, "全部标为已读").isEnabled())
    await button(page, "全部标为已读").click();
  await expect(list).not.toContainText("未读");
  await expect(button(page, "全部标为已读")).toBeDisabled();
  const summary = page.getByTestId("alert-summary");
  await choose(page, "余额不足提醒", "自定义");
  await page.getByLabel("提醒阈值").fill("10.001");
  await expect(button(page, "保存")).toBeDisabled();
  await page.getByLabel("提醒阈值").fill("18.25");
  await button(page, "保存").click();
  await expect(summary).toContainText("低于 ¥18.25");
  await choose(page, "余额不足提醒", "不提醒");
  await button(page, "保存").click();
  await expect(summary).toContainText("不发余额不足提醒");
  await page.reload();
  await expect(summary).toContainText("不发余额不足提醒");
  await choose(page, "余额不足提醒", "平台默认（¥10.00）");
  await button(page, "保存").click();
  await expect(summary).toContainText("低于 ¥10.00");
});
