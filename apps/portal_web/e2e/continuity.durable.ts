import { expect } from "@playwright/test";
import { test, model, withKey } from "./durable-helpers";
import { button, login, open, submit, runId, row } from "./staff-helpers";

const other = process.env.TEST_PROXY_OTHER || "";
const standby = process.env.TEST_PROXY_SECOND || "";
const group = process.env.TEST_PROXY_POOL || "";

test("两个实机节点建立路由分组和降级链，异人审批后重新读取", async ({
  page,
  browser,
  baseURL,
}) => {
  expect(other && group).toBeTruthy();
  const review = await browser.newPage({ baseURL });
  try {
    await login(page, "admin", "/admin/routing");
    await login(review, "admin2", "/admin/routing");
    await button(page, "编辑策略").click();
    if (!(await page.getByLabel("组名", { exact: true }).count()))
      await button(page, "添加分组").click();
    const enabled = page.getByLabel("允许通过组名调用对话接口");
    if ((await enabled.count()) && (await enabled.isChecked()))
      await enabled.uncheck();
    await page.getByLabel("组名", { exact: true }).fill(group);
    await page.getByLabel("组内策略").selectOption("priority");
    for (const member of [other, model])
      await page.getByLabel("组成员 " + member).check();
    if (!(await page.getByLabel("来源模型").count()))
      await button(page, "添加降级").click();
    await page.getByLabel("来源模型").selectOption(other);
    await page.getByLabel("降级目标 " + model).check();
    await page.getByLabel("跨渠道总尝试上限").fill("4");
    await enabled.check();
    if (!(await page.getByLabel("v2 开放范围").count()))
      await button(page, "登记接口").click();
    await page.getByLabel("v2 开放范围").selectOption("all");
    await page
      .getByLabel("v1 预计弃用日期")
      .fill(new Date(Date.now() + 86400000 * 30).toISOString().slice(0, 10));
    const scope = page.getByRole("combobox", { name: "限流维度", exact: true });
    if (!(await scope.count())) await button(page, "添加限流维度").click();
    await scope.selectOption("key");
    await page.getByLabel("维度并发上限").fill("1");
    await page.getByLabel("维度并发排队上限（毫秒）").fill("150");
    const note = "多节点切换验证-" + runId();
    await page.getByLabel("变更原因").fill(note);
    await button(page, "运行仿真").click();
    await expect(page.getByRole("region", { name: "仿真报告" })).toContainText(
      "近 30 天",
    );
    await button(page, "提交审批").click();
    await expect(button(page, "撤回变更")).toBeVisible();
    await review.reload();
    await expect(
      review.getByRole("article").filter({ hasText: note }),
    ).toBeVisible();
    await submit(await open(review, "批准并发布"), "核对真实节点", "确认发布");
    await expect(review.getByText("回读一致", { exact: true })).toBeVisible();
    await page.reload();
    await expect(page.getByText("回读一致", { exact: true })).toBeVisible();
    await button(page, "编辑策略").click();
    await expect(page.getByLabel("组名", { exact: true })).toHaveValue(group);
    await expect(page.getByLabel("来源模型")).toHaveValue(other);
    await expect(page.getByLabel("降级目标 " + model)).toBeChecked();
  } finally {
    await review.close();
  }
});

test("第二上游在真实客户令牌下的请求与账本关联", async ({ page }) => {
  expect(other).toBeTruthy();
  await withKey(page, async (key) => {
    const response = await page.request.post("/v1/chat/completions", {
      headers: { Authorization: "Bearer " + key },
      data: {
        model: other,
        messages: [{ role: "user", content: "Say OK" }],
        max_tokens: 4,
      },
    });
    console.log(
      "probe",
      response.status(),
      response.headers()["x-request-id"],
      response.headers()["x-shuheng-fallback"],
      response.headers()["x-shuheng-attempts"],
    );
    expect(response.status()).toBe(200);
    if (process.env.TEST_PROXY_EXPECT_FAILOVER === "1") {
      expect(response.headers()["x-shuheng-fallback"]).toBe("true");
      expect(Number(response.headers()["x-shuheng-attempts"])).toBeGreaterThan(
        1,
      );
    }
    expect((await response.json()).usage.total_tokens).toBeGreaterThan(0);
  });
});

for (const [phase, target] of [
  ["断连", "已申请摘除"],
  ["重启", "回切观察中"],
  ["实流量", "未摘除"],
] as const) {
  test(phase + "后巡检实际节点", async ({ page }) => {
    expect(standby).toBeTruthy();
    await login(page, "admin", "/admin/channels");
    await button(row(page, standby), "渠道预案").click();
    const desk = page.getByRole("region", { name: "渠道预案与工单" });
    await button(desk, "刷新预案").click();
    if (phase === "断连") {
      const edit = await open(desk, "设置预案");
      await edit.getByLabel("按渠道同步周期").check();
      await edit.getByLabel("连续失败次数").fill("1");
      await edit.getByLabel("恢复所需通过次数").fill("1");
      await submit(edit, "核对节点中断与恢复");
      await expect(desk).toContainText("自动巡检");
    }
    for (let i = 0; i < 2; i++) {
      if (await desk.getByText(target, { exact: true }).isVisible()) break;
      await submit(await open(desk, "执行巡检"), "核对节点健康");
      await button(desk, "刷新预案").click();
    }
    await expect(desk.getByText(target, { exact: true })).toBeVisible({
      timeout: 5000,
    });
  });
}

test("真实令牌通过虚拟组名请求", async ({ page }) => {
  expect(group).toBeTruthy();
  await withKey(page, async (key) => {
    const headers = { Authorization: "Bearer " + key };
    const index = await page.request.get("/v1/models", { headers });
    expect(
      (await index.json()).data.map((m: { id: string }) => m.id),
    ).toContain(group);
    const res = await page.request.post("/v1/chat/completions", {
      headers,
      data: {
        model: group,
        messages: [{ role: "user", content: "One" }],
        max_tokens: 3,
      },
    });
    if (!res.ok())
      console.log("group status", res.status(), (await res.json()).error?.code);
    expect(res.status()).toBe(200);
    expect((await res.json()).usage.total_tokens).toBeGreaterThan(0);
    expect(res.headers()["x-shuheng-api-version"]).toBe("v1");
    expect(res.headers()["sunset"]).toBeTruthy();
    const next = await page.request.post("/v2/chat/completions", {
      headers,
      data: {
        model: group,
        messages: [{ role: "user", content: "Two" }],
        max_tokens: 3,
      },
    });
    expect(next.status()).toBe(200);
    expect(next.headers()["x-shuheng-api-version"]).toBe("v2");
  });
});

test("单令牌真实并发超过等待窗口后限流并恢复", async ({ page }) => {
  await withKey(page, async (key) => {
    const run = async (n: number, limit: number) => {
      const start = Date.now();
      const res = await page.request.post("/v1/chat/completions", {
        headers: { Authorization: "Bearer " + key },
        data: {
          model,
          messages: [
            {
              role: "user",
              content: "Write a sequence of 50 numbers from " + n,
            },
          ],
          max_tokens: limit,
        },
      });
      return {
        status: res.status(),
        elapsed: Date.now() - start,
        code: res.ok() ? "ok" : (await res.json()).error?.code,
      };
    };
    const all = await Promise.all(
      Array.from({ length: 5 }, (_, i) => run(i, 128)),
    );
    console.log("load", JSON.stringify(all));
    expect(all.some((x) => x.status === 200)).toBeTruthy();
    expect(all.some((x) => x.status === 429 && x.elapsed >= 145)).toBeTruthy();
    expect(all.every((x) => [200, 429].includes(x.status))).toBeTruthy();
    expect((await run(6, 1)).status).toBe(200);
  });
});

test("按真实已结算采购成本切换日预算预警、摘除与恢复", async ({ page }) => {
  const target = process.env.TEST_PROXY_BUNDLE_CHANNEL;
  expect(target).toBeTruthy();
  await login(page, "admin", "/admin/channels");
  await button(row(page, target!), "渠道预案").click();
  const desk = page.getByRole("region", { name: "渠道预案与工单" });
  await desk.getByText("供应商余量、报价与准入").click();
  await expect(button(desk, "录入本地样本")).toHaveCount(0);
  await submit(await open(desk, "立即同步余量"), "获取真实节点采集记录");
  await expect(desk).toContainText(/并发 \d+ · 排队 \d+/);
  const cost = Number(
    (await desk.innerText()).match(/已结算成本 ¥([.\d]+)/)?.[1],
  );
  expect(cost).toBeGreaterThan(0);
  const change = async (value: string, expected: number) => {
    const dialog = await open(desk, "设置调速");
    await dialog.getByLabel("日预算").fill(value);
    await dialog.getByLabel("按余量和排队状态自动调速").setChecked(!!value);
    await dialog.getByLabel("余量预警线").fill("20");
    await dialog.getByLabel("基准份额").fill("100");
    await submit(dialog, "验证服务保护与恢复");
    await expect(desk).toContainText("调速至 " + expected + "%");
  };
  try {
    await change((cost * 1.1).toFixed(6), 50);
    await expect(desk).toContainText("日预算紧张");
    await change("0.000001", 0);
  } finally {
    await change("", 100);
  }
});

test("实机故障生成巡检告警，授权重试独立回执且保留原告警", async ({ page }) => {
  await login(page, "admin", "/admin/runtime");
  await page.getByLabel("搜索任务").fill("自托管节点巡检");
  const job = row(page, "自托管节点巡检");
  await expect(job).toContainText("失败");
  const dialog = await open(job, "重试", "重试自托管节点巡检");
  await expect(button(dialog, "提交重试")).toBeDisabled();
  await submit(dialog, "已恢复节点，仅复核拨测", "提交重试");
  await expect(button(job, "重试")).toHaveCount(0);
  await expect
    .poll(
      async () => {
        await button(page, "刷新").first().click();
        return job.innerText();
      },
      { timeout: 30000, intervals: [800, 1500] },
    )
    .toContain("复核通过");
  const history = await open(job, "运行历史", /自托管节点巡检/);
  await expect(history).toContainText("退出码 1");
  await expect(history).toContainText("复核通过");
});
