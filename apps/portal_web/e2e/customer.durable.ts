import { expect } from "@playwright/test";
import {
  button,
  close,
  login,
  nav,
  open,
  popup,
  row,
  runId,
  submit,
  decide,
} from "./staff-helpers";
import { test, enter, model } from "./durable-helpers";

test("客户添加成员，临时令牌限定模型，停用后真实网关拒绝再次调用", async ({
  page,
  browser,
  baseURL,
}) => {
  const member = await browser.newPage({ baseURL });
  const tag = runId();
  const display = "测试成员-" + tag;
  try {
    await enter(page, "members");
    await enter(member, "overview", "member-" + tag);
    await expect(member.getByText("注册客户组织")).toBeVisible();
    const id = await member.locator("main code").innerText();
    await page.getByLabel("账号 ID").fill(id);
    await page.getByLabel("称呼").fill(display);
    // 先确认写入，再独立检查成员查询刷新，区分慢提交和列表未更新。
    const created = page.waitForResponse(
      (response) =>
        response.request().method() === "POST" &&
        /\/api\/v1\/customer-orgs\/[^/]+\/members$/.test(response.url()),
      { timeout: 30000 },
    );
    await button(page, "添加").click();
    expect((await created).status()).toBe(201);
    const target = row(page, display);
    await expect(target).toContainText("成员");
    await member.reload();
    const navs = member.getByRole("navigation", { name: "管理工作台" });
    await expect(navs).toBeVisible();
    await expect(navs).not.toContainText("充值与账单");
    await nav(member, "/admin/my/tokens");
    const alias = "short-" + tag;
    await member.getByLabel("名称", { exact: true }).fill(alias);
    await member.getByLabel("应用分组").fill("docs");
    await member.getByRole("checkbox", { name: "临时凭证" }).check();
    await expect(button(member, "签发")).toBeDisabled();
    await member.getByLabel("模型白名单", { exact: true }).fill(model);
    await button(member, "增加模型").click();
    await member.getByLabel("模型白名单 2").fill(model);
    await expect(member.getByText("模型已选择")).toBeVisible();
    await button(member, "移除模型").last().click();
    await member.getByLabel("有效分钟数").fill("10");
    await button(member, "签发").click();
    const d = member.getByRole("dialog", { name: "令牌已签发" });
    const key = (await d.locator("code").innerText()).trim();
    await close(d);
    await expect(row(member, alias)).toContainText("测试 docs · 临时");
    await expect(button(member, "限额")).toHaveCount(0);
    const invoke = () =>
      member.request.post("/v1/chat/completions", {
        headers: { Authorization: "Bearer " + key },
        data: {
          model,
          messages: [{ role: "user", content: "ok" }],
          max_tokens: 3,
        },
      });
    expect((await invoke()).status()).toBe(200);
    await page.reload();
    await expect(target).toContainText("正常");
    await popup(target, "停用", "停用后该成员的全部令牌会被吊销。");
    await expect(target).toContainText("已停用");
    await expect.poll(async () => (await invoke()).status()).toBe(401);
  } finally {
    await member.close();
  }
});
test("客户工单分派、双人试赔、重新打开及双方结案", async ({
  page,
  browser,
  baseURL,
}) => {
  const finance = await browser.newPage({ baseURL });
  const approver = await browser.newPage({ baseURL });
  try {
    const tag = runId();
    const subject = "服务咨询-" + tag;
    await enter(page, "billing");
    const panel = page.getByRole("region", { name: "客户发票与工单" });
    const create = await open(panel, "新建工单");
    await create.getByLabel("工单主题").fill(subject);
    await create.getByLabel("首次响应时限").selectOption("critical");
    await submit(create, "请核对测试用量");
    await login(finance, "finance", "/admin/payments");
    const staff = finance.getByRole("region", { name: "客户发票与工单" });
    await staff.getByLabel("筛选发票与工单").fill(tag);
    const ticket = staff.getByRole("article", { name: subject });
    await expect(ticket).toContainText("紧急 · 1 小时");
    await submit(await open(ticket, "分派工单"), "财务接单");
    await submit(await open(ticket, "回复工单"), "已受理");
    const comp = await open(ticket, "申请试赔付");
    await comp.getByLabel("赠送金额").fill("1.2");
    const note = "试运行补偿-" + tag;
    await submit(comp, note);
    await expect(button(ticket, "提交解决方案")).toBeDisabled();
    await login(approver, "admin", "/admin/approvals");
    await decide(approver, note);
    await button(staff, "刷新办理进度").click();
    await expect(ticket).toContainText("试运行赠额 ¥1.20 · 已入账");
    await submit(await open(ticket, "提交解决方案"), "审批通过");
    await button(panel, "刷新办理进度").click();
    const client = panel.getByRole("article", { name: subject });
    await expect(client).toContainText("待客户确认");
    await submit(await open(client, "重新打开"), "请补充说明");
    await button(staff, "刷新办理进度").click();
    await submit(await open(ticket, "提交解决方案"), "已提供凭据");
    await button(panel, "刷新办理进度").click();
    await submit(await open(client, "确认结案"), "收到");
    await expect(client).toContainText("已结案");
  } finally {
    await approver.close();
    await finance.close();
  }
});
