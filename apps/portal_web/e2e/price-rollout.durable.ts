// 隔离库需先通过后台开户并向两个独立组织沙箱充值。没有直写业务库的准备步骤。
import { expect } from "@playwright/test";
import { test, withKey, model } from "./durable-helpers";
import { button, close, decide, login, open, row, runId, submit } from "./staff-helpers";

test("售价灰度与全量回退在两个入口按组织计量", async ({ page, browser, baseURL }) => {
  test.setTimeout(150000);
  const peer = process.env.TEST_SECOND_GATEWAY;
  const controlUser = process.env.TEST_PRICE_CONTROL;
  if (!controlUser || !peer || !/^http:\/\/127\.0\.0\.1:\d+$/.test(peer))
    throw Error("请使用已开户的对照组织和本机第二入口");
  const tag = runId();
  const admin = await browser.newPage({ baseURL });
  const finance = await browser.newPage({ baseURL });
  const customer = await browser.newPage({ baseURL });
  const control = await browser.newPage({ baseURL });
  try {
    await login(page, "ops", "/admin/price-books");
    await login(finance, "finance", "/admin/approvals");
    const scope = await open(page, "单独调整点点汇率");
    await scope.getByLabel("适用组织").selectOption({ index: 1 });
    const choices = scope.getByRole("checkbox");
    await expect(choices.first()).toBeVisible();
    const count = await choices.count();
    await close(scope);
    const total = Math.ceil(count / 10) * 10;
    expect(total).toBeLessThanOrEqual(20);
    if (count < total) {
      await login(admin, "admin", "/admin/customer-management");
      for (let i = count; i < total; i++) {
        const form = await open(admin, "新建组织");
        const id = "cohort-" + tag + "-" + i;
        await form.getByLabel("组织名称").fill("试价留样-" + i);
        await form.getByLabel("组织别名").fill(id);
        await form.getByLabel("仅站内观测").check();
        await form.getByLabel("管理员姓名").fill("留样负责人" + i);
        await form.getByLabel("管理员标识").fill(id);
        await form.getByLabel("管理员登录账号 ID").fill(id);
        await submit(form, "开通定价试验组织");
        await expect(row(admin, "留样负责人" + i)).toBeVisible();
        await button(admin, "返回组织列表").click();
      }
      await page.reload();
    }
    const panel = page.getByRole("region", { name: "汇率与灰度" });
    await expect(panel).toContainText("暂无分批发布安排");
    await withKey(customer, async (key) => {
      await withKey(control, async (other) => {
        async function measure(phase: string, since: number) {
          await Promise.all([["pilot", key], ["control", other]].map(async ([group, token]) => {
            await Promise.all(["", peer!].map(async (base, index) => {
              const res = await page.request.post(base + "/v1/chat/completions", {
                headers: { Authorization: "Bearer " + token },
                data: { model, messages: [{role: "user", content: "Rate test"}], max_tokens: 2 },
              });
              expect(res.status()).toBe(200);
              expect(res.headers()["x-gateway-simulated"]).toBeUndefined();
              const id = res.headers()["x-litellm-call-id"];
              expect(id).toBeTruthy();
              const elapsed = Date.now() - since;
              console.log("PRICE_CALL", phase, group, index, id, elapsed);
              if (phase === "rollback") expect.soft(elapsed).toBeLessThanOrEqual(5000);
            }));
          }));
        }
        async function approve(reason: string, phase: string) {
          const response = finance.waitForResponse(r =>
            r.url().endsWith("/approve") && r.request().method() === "POST" && r.ok());
          const decision = decide(finance, reason);
          await response;
          const start = Date.now();
          await decision;
          // 在 5 秒窗口内重新握手。计时包括刷新审批记录和两端真实推理。
          await new Promise(resolve => setTimeout(resolve, Math.max(0, 2500 - (Date.now() - start))));
          await measure(phase, start);
        }
        await measure("base", Date.now());
        const draft = await open(page, "提交新版本", "提交价目表新版本");
        await draft.getByText(/模型基准成本与售价倍率/).click();
        const summary = draft.locator("summary").filter({ hasText: model + " · " });
        await summary.click();
        const ratio = summary.locator("..").getByLabel("模型倍率");
        await expect(ratio).toHaveValue("1");
        await ratio.fill("2");
        await draft.getByLabel("适用组织").selectOption({ index: 1 });
        await expect(draft.locator(".choices input")).toHaveCount(total);
        await button(draft, "按比例选取").click();
        await expect(draft).toContainText("实际占比 10.0%");
        // 固定有实流的抽样对象，另一个实流组织留作对照。
        const selected = draft.locator(".choices input:checked");
        while (await selected.count()) await selected.first().uncheck();
        await draft.getByLabel(new RegExp("验收组织-" + model)).check();
        if (total === 20) await draft.getByLabel(/试价留样-1[0-9]|灰度对照-/).first().check();
        await expect(draft).toContainText("实际占比 10.0%");
        await button(draft, "回放调价影响").click();
        await expect(draft).toContainText(/变价 [1-9]\d* \/ [1-9]\d* 笔/);
        await expect(draft).toContainText(/有用量的时段 [1-9]\d* \/ 30/);
        await expect(draft).toContainText("最早记录");
        await submit(draft, "双节点灰度-" + tag);
        try {
          await approve("双节点灰度-" + tag, "canary");
          await page.reload();
          await expect(panel).toContainText("灰度中");
        } finally {
          await page.reload();
          const restore = await open(row(page, "当前"), "申请回退", /按价目 v.* 全量发布/);
          await submit(restore, "双节点回退-" + tag);
          await approve("双节点回退-" + tag, "rollback");
          await page.reload();
          await expect(panel).toContainText("暂无分批发布安排");
        }
      }, controlUser);
    });
  } finally {
    for (const p of [admin, finance, customer, control]) await p.close();
  }
});
