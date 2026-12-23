import { expect } from "@playwright/test";
import { button, login, open, submit, runId } from "./staff-helpers";
import { test, model, channel, withKey } from "./durable-helpers";

test("双供给影子对照、审批放量、恢复旧版和质量拦截", async ({
  page,
  browser,
  baseURL,
}) => {
  const other = process.env.TEST_CHEAPER_CHANNEL;
  if (!other || other === channel)
    throw new Error("请先通过后台登记第二条低采购价渠道");
  const review = await browser.newPage({ baseURL });
  const pages = [];
  // 只在隔离回归中顺序重放公开样例。线上影子决策不复制请求。
  const cases = [
    ["add", "What is 2+2? Reply with only the number.", "4"],
    ["subtract", "What is 9 minus 3? Reply with only the number.", "6"],
    ["extract", "Return only the digits from ABC123.", "123"],
    ["choice", "Which is larger: 7 or 2? Return only the number.", "7"],
    ["zh", "请只回复一个汉字：红", "红"],
    ["copy", "Repeat exactly the word BLUE and nothing else.", "BLUE"],
  ] as const;
  const ids = new Set<string>();
  try {
    await login(page, "admin", "/admin/routing");
    await login(review, "admin2", "/admin/routing");
    const baseline = "影子对照 " + runId();
    for (const phase of ["shadow", "active", "restore", "floor"]) {
      const below = phase === "floor";
      const active = phase === "active";
      const note = phase === "shadow" ? baseline : phase + " " + runId();
      await page.goto("/admin/routing");
      if (phase === "restore") {
        await button(
          page.locator(".bar.rule").filter({ hasText: baseline }),
          "恢复此版",
        ).click();
        await expect(page.getByLabel("放量比例").last()).toHaveValue("0");
      } else {
        await button(page, "编辑策略").click();
        await page.getByLabel("默认策略").selectOption("cost-based-routing");
        await page.getByLabel("会话亲和").uncheck();
        await page.getByLabel("默认选路档位").selectOption("economy");
        await page.getByLabel("质量底线（分）").fill("70");
        while (await button(page, "移除评分").count())
          await button(page, "移除评分").first().click();
        // 质量底线是全局配置。隔离库中可能同时上架了重排等模型。
        await button(page, "登记渠道评分").click();
        const available = await page
          .getByLabel("评分渠道")
          .locator("option")
          .evaluateAll((options) =>
            options.map((o) => (o as HTMLOptionElement).value),
          );
        expect(available).toEqual(expect.arrayContaining([channel, other]));
        for (const [index, name] of available.entries()) {
          if (index) await button(page, "登记渠道评分").click();
          await page.getByLabel("评分渠道").last().selectOption(name);
          await page
            .getByLabel("质量评分")
            .last()
            .fill(
              name === channel
                ? "90"
                : name !== other
                  ? "70"
                  : below
                    ? "65"
                    : "83",
            );
          await page.getByLabel("预期重试率").last().fill("0");
        }
        while (await button(page, "移除选路规则").count())
          await button(page, "移除选路规则").first().click();
        await button(page, "添加选路规则").click();
        await page.getByLabel("匹配模型").last().selectOption(model);
        await page
          .getByLabel("规则渠道 " + channel)
          .last()
          .check();
        await page.getByLabel("规则优先级").last().fill("91");
        await page.getByLabel("命中动作").last().selectOption("restrict");
        await page
          .getByLabel("放量比例")
          .last()
          .fill(active ? "100" : "0");
      }
      await page.getByLabel("变更原因").fill(note);
      await button(page, "运行仿真").click();
      await expect(
        page.getByRole("region", { name: "仿真报告" }),
      ).toContainText("近 30 天");
      await button(page, "提交审批").click();
      await expect(button(page, "撤回变更")).toBeVisible();
      await review.reload();
      await expect(
        review.getByRole("article").filter({ hasText: note }),
      ).toBeVisible();
      await submit(
        await open(review, "批准并发布"),
        "核对两条实际供给",
        "确认发布",
      );
      await expect(review.getByText("回读一致", { exact: true })).toBeVisible();
      const customer = await browser.newPage({ baseURL });
      pages.push(customer);
      await withKey(customer, async (key) => {
        const samples =
          phase === "shadow" || active ? cases : cases.slice(0, 1);
        for (const [code, content, expected] of samples) {
          const start = Date.now();
          const response = await customer.request.post("/v1/chat/completions", {
            headers: { Authorization: "Bearer " + key },
            data: {
              model,
              max_tokens: 12,
              temperature: 0,
              messages: [
                {
                  role: "user",
                  content,
                },
              ],
            },
          });
          const ms = Date.now() - start;
          expect(response.status()).toBe(200);
          expect(response.headers()["x-gateway-simulated"]).toBeUndefined();
          const id =
            response.headers()["x-request-id"] ||
            response.headers()["x-litellm-call-id"];
          expect(id).toBeTruthy();
          expect(ids.has(id)).toBe(false);
          ids.add(id);
          await page.goto("/admin/insights");
          const trace = page.getByRole("region", { name: "请求与尝试" });
          const view = button(trace, "查看请求链");
          await expect(view).toBeEnabled();
          await view.click();
          await trace.getByLabel("请求号").fill(id);
          await expect(async () => {
            await button(trace, "筛选请求").click();
            await expect(
              trace.getByRole("button", { name: /展开 .* 次/ }),
            ).toHaveCount(1, { timeout: 1800 });
          }).toPass({ timeout: 18000 });
          await trace.getByRole("button", { name: /展开 .* 次/ }).click();
          await expect(trace).toContainText(id);
          await expect(trace).toContainText(active ? "已应用" : "仅模拟");
          if (!active)
            await expect(trace).toContainText(below ? "选路一致" : "选路不同");
          await expect(trace).toContainText("按规则选择 " + channel);
          await expect(trace).toContainText(
            "实际选择 " + (active || below ? channel : other),
          );
          if (below)
            await expect(trace).toContainText(other + " · 低于质量底线");
          const result = await response.json();
          const output = result.choices[0].message.content.trim();
          expect(result.usage.total_tokens).toBeGreaterThan(0);
          expect(output.length).toBeGreaterThan(0);
          console.log(
            "COST",
            phase,
            id,
            ms,
            "ms",
            result.usage.total_tokens,
            "tokens",
            code,
            Number(output === expected),
          );
          if (code === "add") expect(output).toBe(expected);
        }
      });
    }
  } finally {
    await review.close();
    for (const customer of pages) await customer.close();
  }
});
