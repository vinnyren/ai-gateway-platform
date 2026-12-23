import { expect } from "@playwright/test";
import {
  button,
  login,
  choose,
  nav,
  open,
  submit,
  row,
  runId,
  tab,
  popup,
  close,
  download,
} from "./staff-helpers";
import { test, withKey,model } from "./durable-helpers";

test("本机任务展示实际调度周期、上报历史与未调度边界", async ({ page }) => {
  await login(page, "admin", "/admin/runtime");
  const filters = page.getByLabel("搜索任务");
  for (const task of [
    "retry-checks",
    "reconcile-ledger",
    "reconcile-payments",
    "issue-statements",
    "poll-payments",
    "notify-alerts",
    "reconcile",
    "budget-guard",
    "experiment-guard",
    "probe-schedule",
  ]) {
    await filters.fill(task);
    const item = page
      .getByRole("row")
      .filter({ has: page.getByText(task, { exact: true }) });
    await expect(item).toContainText("本机每");
    await expect(item).toContainText("正常");
    await button(item, "运行历史").click();
    const pop = page.getByRole("dialog");
    await expect(pop.getByText(/退出码 0/).first()).toBeVisible();
    await close(pop);
  }
  await filters.fill("shred-content");
  await expect(row(page, "shred-content")).toContainText("本机未调度");
});

test("客户网关拒绝匿名工具调用与个人套餐模型", async ({ page }) => {
  expect(
    (await page.request.post("/v1/shuheng/mcp", { data: {} })).status(),
  ).toBe(401);
  await withKey(page, async (key) => {
    const response = await page.request.post("/v1/shuheng/agent", {
      headers: { Authorization: "Bearer " + key },
      data: { model: "exp/restricted", prompt: "test" },
    });
    expect(response.status()).toBe(403);
  });
});

test("空库新员工首次登录、部门管理员任命、部门报表授权和取消订阅", async ({
  page,
  browser,
  baseURL,
}) => {
  const id = runId();
  const employee = "report-" + id;
  const dept = "报表部-" + id;
  const member = await browser.newPage({ baseURL });
  try {
    await login(member, employee, "/admin/cost-report");
    await expect(member.getByText(/没有管理工作台的任何权限/)).toBeVisible();
    await login(page, "admin", "/admin/system/accounts");
    await page.getByLabel("搜索", { exact: true }).fill(employee);
    const subject = (
      await row(page, employee).locator("span.font-mono").innerText()
    ).trim();
    expect(subject).toBeTruthy();
    await nav(page, "/admin/departments");
    const d = await open(page, "新建部门");
    await d.getByLabel("部门名称").fill(dept);
    await submit(d, undefined, "创建");
    await expect(
      page.getByRole("heading", { name: dept, exact: true }),
    ).toBeVisible();
    const add = await open(page, "添加员工");
    await add.getByLabel("账号 ID").fill(subject);
    await add.getByLabel("姓名").fill(employee);
    await submit(add, undefined, "添加");
    await expect(row(page, employee)).toContainText("正常");
    await tab(page, "部门管理员");
    const assign = await open(page, "设为部门管理员");
    await choose(assign, "员工", employee);
    await submit(assign, undefined, "添加");
    await expect(row(page, employee)).toContainText("部门管理员");
    const project = "审批核算-"+id
    const alias="project-"+id
    await tab(page,"项目")
    const create=await open(page,"新建项目")
    await create.getByLabel("项目名称").fill(project)
    await submit(create,undefined,"创建")
    await expect(row(page,project)).toBeVisible()
    await tab(page,"令牌")
    const issue=await open(page,"签发令牌")
    await issue.getByLabel("名称").fill(alias)
    await choose(issue,"持有人",employee)
    await choose(issue,"项目",project)
    await choose(issue,"有效期","90 天")
    await issue.getByLabel("限定模型",{exact:true}).fill(model)
    await submit(issue,undefined,"签发")
    const issued=page.getByRole("dialog",{name:"令牌已签发"})
    const token=(await issued.locator("code").innerText()).trim()
    await close(issued)
    try {
      const result=await page.request.post("/v1/chat/completions",{headers:{Authorization:"Bearer "+token},data:{model,messages:[{role:"user",content:"Hello"}],max_tokens:8}})
      console.log("department",result.status(),result.ok()?"ok":(await result.json()).error?.code)
      expect(result.status()).toBe(200)
    }finally{
      await popup(row(page,alias),"吊销","吊销后该令牌立即失效，不可恢复。")
    }
    await member.reload();
    await choose(member, "部门", dept);
    for (const group of [
      "项目",
      "令牌",
      "员工",
      "渠道",
      "日期",
      "部门",
      "模型",
    ]) {
      await choose(member, "分组", group);
      await expect(
        member.getByRole("columnheader", { name: group, exact: true }),
      ).toBeVisible();
    }
    await download(
      member,
      () => button(member, "导出 CSV").click(),
      /^cost-.*-model\.csv$/,
    );
    await member.getByText("成本周报与月报", { exact: true }).click();
    const summary = member.getByRole("region", { name: "成本分析" });
    await summary.getByLabel("对比周期").selectOption("week");
    await summary.getByLabel("降档试算折扣").fill("15")
    const today=new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai"}).format(new Date())
    await summary.getByLabel('对比基准日').fill(today)
    await expect(async()=>{
      await button(summary,'更新分析').click()
      await expect(summary).toContainText(project,{timeout:1500})
    }).toPass({timeout:24000})
    await expect(summary).toContainText(model)
    await expect(summary).toContainText('预计可省')
    await summary.getByText('金额与缓存计算口径').click()
    await expect(summary.getByText(/已知成本按微元/)).toBeVisible()
    console.log("dimensions",dept,project)
    await button(summary, "订阅本部门报表").click();
    await expect(summary).toContainText("下期自");
    await button(summary, "取消订阅").click();
    await expect(button(summary, "订阅本部门报表")).toBeVisible();
  } finally {
    await member.close();
  }
});
