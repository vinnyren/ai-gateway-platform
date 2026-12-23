import { test, model, withKey } from "./durable-helpers";
import { expect } from "@playwright/test";
import {
  button,
  login,
  open,
  submit,
  row,
  runId,
  decide,
  numberField,
  close,
} from "./staff-helpers";

test("按组织启用预扣，令牌调用用完次数后拦截并核对点账", async ({
  page,
  request,
  browser,
}) => {
  const name = process.env.TEST_PROXY_OTHER_ORG;
  const account = process.env.TEST_PROXY_SECOND_USER;
  expect(name && account).toBeTruthy();
  await login(page, "finance", "/admin/price-books");
  const panel = page.getByRole("region", { name: "点点账户" });
  const options = panel.getByLabel("点点客户组织");
  await options.selectOption(
    await options.locator("option").filter({ hasText: name }).elementHandle(),
  );
  await panel.getByLabel("点账操作").selectOption("plan");
  await panel.getByLabel("额度单位").selectOption("requests");
  await panel.getByLabel("额度数量").fill("1");
  await button(panel, "核对操作").click();
  await button(panel, "确认记账").click();
  await expect(panel).toContainText("订阅套餐已记入试运行流水");
  await page.setViewportSize({ width: 390, height: 844 });
  const dialog = await open(panel, "设置网关预扣");
  await dialog.getByLabel("启用点点预扣").check();
  await dialog.getByLabel("并发上限").fill("2");
  await dialog.getByLabel("每分钟请求上限").fill("30");
  await dialog.getByLabel("两项额度都不足时").selectOption("block");
  await submit(dialog, "仅可用一次");
  await expect
    .poll(async () => {
      await button(panel, "刷新点账").click();
      return panel.innerText();
    })
    .toContain("已同步");
  await expect
    .poll(() => panel.evaluate((el) => el.scrollWidth <= el.clientWidth + 1))
    .toBeTruthy();
  const owner = await browser.newPage();
  try {
    await withKey(
      owner,
      async (key) => {
        const run = () =>
          request.post("/v1/chat/completions", {
            headers: { Authorization: "Bearer " + key },
            data: {
              model,
              messages: [{ role: "user", content: "Say OK" }],
              max_tokens: 4,
            },
          });
        await expect(await run()).toBeOK();
        const exhausted = await run();
        expect(exhausted.status()).toBe(402);
        expect(await exhausted.text()).toContain("point_limit");
        await expect
          .poll(async () => {
            await button(panel, "刷新点账").click();
            return panel.innerText();
          })
          .toContain("最近 2 笔");
        await button(panel, "三账核对").click();
        await expect(panel).toContainText("含结算调用 1 笔");
        await expect(panel).toContainText("三账一致");
      },
      account,
    );
  } finally {
    await owner.close();
  }
});

test("用完点数的零余额客户获批授信后正常后付费", async ({
  page,
  browser,
  baseURL,
}) => {
  const org = process.env.TEST_PROXY_OTHER_ORG!,
    account = process.env.TEST_PROXY_SECOND_USER!;
  expect(org && account).toBeTruthy();
  const tag = runId();
  const finance = await browser.newPage({ baseURL }),
    owner = await browser.newPage({ baseURL });
  try {
    await login(page, "ops", "/admin/customer-orgs");
    await login(finance, "finance", "/admin/approvals");
    await page.getByLabel("搜索", { exact: true }).fill(org);
    const r = row(page, org);
    const detail = await open(r, "管理", "客户组织详情");
    const credit = await open(detail, "申请授信");
    await credit.getByLabel("授信额度").fill("35");
    await numberField(credit, "账期", 15);
    await submit(credit, "授信-" + tag);
    await finance.reload();
    await decide(finance, "授信-" + tag);
    await close(detail);
    await page.reload();
    await expect(r).toContainText("后付费");
    await finance.goto("/admin/price-books");
    const panel = finance.getByRole("region", { name: "点点账户" });
    const options = panel.getByLabel("点点客户组织");
    await options.selectOption(
      await options.locator("option").filter({ hasText: org }).elementHandle(),
    );
    const dialog = await open(panel, "设置网关预扣");
    await dialog.getByLabel("启用点点预扣").uncheck();
    await submit(dialog, "切换授信后付费");
    await expect
      .poll(async () => {
        await button(panel, "刷新点账").click();
        return panel.innerText();
      })
      .toContain("已同步");
    await withKey(
      owner,
      async (key) => {
        const res = await page.request.post("/v1/chat/completions", {
          headers: { Authorization: "Bearer " + key },
          data: {
            model,
            messages: [{ role: "user", content: "Credit" }],
            max_tokens: 2,
          },
        });
        expect(res.status()).toBe(200);
        expect((await res.json()).usage.total_tokens).toBeGreaterThan(0);
      },
      account,
    );
  } finally {
    await owner.close();
    await finance.close();
  }
});

test("组织灰度汇率由第二人复核并按全量基线回退", async ({
  page,
  browser,
  baseURL,
}) => {
  const tag = runId(),
    org = "验收组织-" + model;
  const finance = await browser.newPage({ baseURL });
  try {
    const cohort = process.env.TEST_TEN_ORGS === "1";
    if (cohort) {
      // 只在独立验收库中开户，允许同一套环境重复执行。
      test.setTimeout(150000);
      const admin = await browser.newPage({ baseURL });
      try {
        await login(admin, "admin", "/admin/customer-management");
        await login(page, "ops", "/admin/price-books");
        const inspect = await open(page, "单独调整点点汇率");
        await inspect.getByLabel("适用组织").selectOption({ index: 1 });
        const choices = inspect.getByRole("checkbox");
        await expect(choices.first()).toBeVisible();
        const existing = await choices.count();
        expect(existing).toBeLessThanOrEqual(10);
        await close(inspect);
        for (let i = existing; i < 10; i++) {
          const form = await open(admin, "新建组织");
          const id = "pilot-" + tag + "-" + i;
          await form.getByLabel("组织名称").fill("灰度对照-" + i);
          await form.getByLabel("组织别名").fill(id);
          await form.getByLabel("仅站内观测").check();
          await form.getByLabel("管理员姓名").fill("对照负责人" + i);
          await form.getByLabel("管理员标识").fill(id);
          await form.getByLabel("管理员登录账号 ID").fill(id);
          await submit(form, "开通灰度对照组织");
          await expect(row(admin, "对照负责人" + i)).toBeVisible();
          await button(admin, "返回组织列表").click();
        }
      } finally {
        await admin.close();
      }
    }
    await login(finance, "finance", "/admin/approvals");
    if (cohort) {
      await page.reload();
      const draft = await open(page, "提交新版本", "提交价目表新版本");
      await draft.getByText(/模型基准成本与售价倍率/).click();
      const summary = draft.locator("summary").filter({ hasText: model + " · " });
      await summary.click();
      const ratio = summary.locator("..").getByLabel("模型倍率");
      await ratio.fill("2");
      const impact = page.waitForResponse(
        (r) => r.url().endsWith("/api/v1/price-books/impact"),
      );
      await button(draft, "回放调价影响").click();
      const response = await impact;
      expect(response.status()).toBe(200);
      const result = await response.json();
      expect(result.affected_calls).toBeGreaterThan(0);
      expect(result.projected_micros).toBeGreaterThan(result.original_micros);
      await expect(draft).toContainText("收入差额");
      console.log("调价草稿", result.affected_calls, result.original_micros, result.projected_micros);
      await ratio.fill("1");
      await expect(draft).not.toContainText("收入差额");
      await close(draft);
    } else await login(page, "ops", "/admin/price-books");
    const panel = page.getByRole("region", { name: "汇率与灰度" });
    const dialog = await open(panel, "单独调整点点汇率");
    await dialog.getByLabel("新汇率").fill("173");
    await dialog.getByLabel("适用组织").selectOption({ index: 1 });
    if (cohort) {
      await expect(dialog.getByRole("checkbox")).toHaveCount(10);
      await button(dialog, "按比例选取").click();
      await expect(dialog).toContainText("实际占比 10.0%");
      await button(dialog, "回放调价影响").click();
      await expect(dialog).toContainText("受影响组织");
      await dialog.getByRole("checkbox", { checked: true }).uncheck();
      await expect(dialog).not.toContainText("受影响组织");
    }
    await dialog.getByLabel(/筛选客户组织/).fill(org);
    await dialog.getByLabel(new RegExp(org)).check();
    await dialog
      .getByLabel("自动回退时间")
      .fill(new Date(Date.now() + 86400000 * 2).toISOString().slice(0, 16));
    if (cohort) {
      await expect(dialog).toContainText("实际占比 10.0%");
      await button(dialog, "回放调价影响").click();
      await expect(dialog).toContainText(/变价 \d+ \/ [1-9]\d* 笔/);
      console.log("回放结果", await dialog.locator("strong").filter({hasText:"受影响组织"}).innerText());
    }
    await submit(dialog, "灰度-" + tag);
    await finance.reload();
    await decide(finance, "灰度-" + tag);
    await page.reload();
    await expect(panel).toContainText("灰度中");
    await expect(panel).toContainText("173 点/元");
    const customer = await browser.newPage({ baseURL });
    try {
      await withKey(customer, async (key) => {
        const res = await page.request.post("/v1/chat/completions", {
          headers: { Authorization: "Bearer " + key },
          data: {
            model,
            messages: [{ role: "user", content: "Rate" }],
            max_tokens: 2,
          },
        });
        expect(res.status()).toBe(200);
      });
    } finally {
      await customer.close();
    }
    const restore = await open(
      row(page, "当前"),
      "申请回退",
      /按价目 v.* 全量发布/,
    );
    await submit(restore, "回退-" + tag);
    await finance.reload();
    await decide(finance, "回退-" + tag);
    await page.reload();
    await expect(panel).toContainText("暂无分批发布安排");
  } finally {
    await finance.close();
  }
});
