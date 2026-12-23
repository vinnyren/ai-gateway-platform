import { expect } from "@playwright/test";
import { test, model, channel } from "./durable-helpers";
import {
  button,
  choose,
  close,
  login,
  open,
  popup,
  row,
  runId,
  submit,
  tab,
} from "./staff-helpers";

test("团队预算分级站内通知、自动转低价、拒绝、调额恢复及审计", async ({
  page,
  browser,
  baseURL,
}) => {
  test.setTimeout(175000);
  const cheaper = process.env.TEST_CHEAPER_CHANNEL!;
  const peer = process.env.TEST_SECOND_GATEWAY!;
  if (!cheaper || !/^http:\/\/127\.0\.0\.1:\d+$/.test(peer))
    throw Error("缺少受控第二网关和低价供给");
  // TC-ORG-02 的百元组使用独立自托管模型报价，不能修改在用模型的采购价。
  const hundred = process.env.TEST_TEAM_BUDGET_CNY === "100";
  const amounts = hundred
    ? { initial: "100", restored: "267", stream: "433", final: "800" }
    : { initial: "0.0015", restored: "0.004", stream: "0.0065", final: "0.012" };
  const team = "预算-" + runId();
  await login(page, "admin", "/admin/departments");
  const create = await open(page, "新建部门");
  await create.getByLabel("部门名称").fill(team);
  await submit(create, undefined, "创建");
  await expect(page.getByRole("heading", { name: team })).toBeVisible();
  const add = await open(page, "添加员工");
  await add.getByLabel("姓名").fill(team);
  await add.getByLabel("账号 ID").fill("budget-" + runId());
  await submit(add, undefined, "添加");
  await expect(row(page, team)).toBeVisible();
  await tab(page, "令牌");
  const issue = await open(page, "签发令牌");
  const alias = "team-" + runId();
  await issue.getByLabel("名称", { exact: true }).fill(alias);
  await choose(issue, "持有人", team);
  await issue.getByLabel("限定模型", { exact: true }).fill(model);
  await submit(issue, undefined, "签发");
  const issued = page.getByRole("dialog", { name: "令牌已签发" });
  const key = (await issued.locator("code").innerText()).trim();
  await close(issued);
  const ops = await browser.newPage({ baseURL });
  const review = await browser.newPage({ baseURL });
  const onCall = process.env.TEST_TEAM_DUTY === "1" ? await browser.newPage({ baseURL }) : null;
  const desk = onCall?.locator("details").filter({
    has: onCall.locator("summary").filter({ hasText: "值班与回执" }),
  });
  let shift = false;
  const call = async (base = "") =>
    page.request.post(base + "/v1/chat/completions", {
      headers: { Authorization: "Bearer " + key },
      data: {
        model,
        max_tokens: 8,
        messages: [{ role: "user", content: "Hi" }],
      },
    });
  async function configure(amount: string, initial = false) {
    await ops.reload();
    await button(ops, "编辑策略").click();
    if (initial) {
      await ops.getByLabel("默认策略").selectOption("cost-based-routing");
      await ops.getByLabel("会话亲和").uncheck();
      await ops.getByLabel("质量底线（分）").fill("0");
      for (const label of ["移除选路规则", "移除联动额度"]) {
        while (await button(ops, label).count())
          await button(ops, label).first().click();
      }
      for (const [name, priority, below] of [
        [cheaper, "92", "30"],
        [channel, "91", "0"],
      ] as const) {
        await button(ops, "添加选路规则").click();
        await ops.getByLabel("匹配模型").last().selectOption(model);
        await ops
          .getByLabel("规则渠道 " + name)
          .last()
          .check();
        await ops.getByLabel("规则优先级").last().fill(priority);
        await ops.getByLabel("剩余预算低于").last().fill(below);
        await ops.getByLabel("命中动作").last().selectOption("restrict");
        await ops.getByLabel("放量比例").last().fill("100");
      }
      await button(ops, "添加联动额度").click();
      await ops.getByLabel("预算层级").selectOption("team");
      await ops.getByLabel("预算主体").selectOption({ label: team });
      await expect(ops.getByLabel("第1级")).toHaveValue("70");
      await expect(ops.getByLabel("第2级")).toHaveValue("85");
      await expect(ops.getByLabel("第3级")).toHaveValue("95");
    }
    await ops.getByLabel("周期额度（元）").fill(amount);
    const note = "预算与优先级 " + runId();
    await ops.getByLabel("变更原因").fill(note);
    await button(ops, "运行仿真").click();
    await button(ops, "提交审批").click();
    await expect(button(ops, "撤回变更")).toBeVisible();
    await review.reload();
    await expect(
      review.getByRole("article").filter({ hasText: note }),
    ).toBeVisible();
    await submit(
      await open(review, "批准并发布"),
      "核对预算及自动降档",
      "确认发布",
    );
    const at = Date.now();
    await expect(review.getByText("回读一致", { exact: true })).toBeVisible();
    return at;
  }
  try {
    if (onCall && desk) {
      await login(onCall, "admin", "/admin/runtime");
      await desk.locator("summary").click();
      await expect(desk.locator("summary")).toContainText("公共值班箱");
      const slot = await open(desk, "安排值班");
      await slot.getByLabel("主班姓名").fill("当班甲");
      await slot.getByLabel("备班姓名").fill("备班乙");
      await slot.getByLabel("向登记邮箱投递告警和演练邮件").check();
      await submit(slot, "预算试验接收限本机邮箱");
      shift = true;
    }
    await login(ops, "admin", "/admin/routing");
    await login(review, "admin2", "/admin/routing");
    await configure(amounts.initial, true);
    let calls = 0;
    while (calls < 130) {
      const result = await call();
      if (!result.ok()) {
        const code = (await result.json()).error?.code;
        console.log("STOP", calls, result.status(), code);
        expect(result.status()).toBe(402);
        expect(code).toBe("project_budget_exceeded");
        break;
      }
      expect(result.headers()["x-gateway-simulated"]).toBeUndefined();
      calls++;
    }
    expect(calls).toBeLessThan(130);
    expect(calls).toBeGreaterThan(2);
    const blocked = await call(peer);
    console.log("PEER stop", blocked.status());
    expect(blocked.status()).toBe(402);
    const inbox = page.getByRole("region", { name: "团队预算通知" });
    for (const n of [70, 85, 95]) {
      const notice = inbox.locator("li").filter({ hasText: "已达 " + n + "%" });
      await expect(notice).toHaveCount(1, { timeout: 16000 });
      if (hundred) {
        const summary = await notice.locator("strong").innerText();
        const value = summary.match(/已达 \d+% · [¥￥]([\d.]+) \/ [¥￥]100\.00$/);
        expect(value).not.toBeNull();
        expect(Number(value![1])).toBeGreaterThanOrEqual(n);
        expect(Number(value![1])).toBeLessThanOrEqual(100);
        console.log("TEAM threshold", summary);
      }
    }
    await expect(inbox).toContainText("预算降档");
    await expect(inbox).toContainText(cheaper);
    const at = await configure(amounts.restored);
    await expect
      .poll(
        async () =>
          Promise.all(
            ["", peer].map(async (host) => (await call(host)).status()),
          ),
        { timeout: 4700, intervals: [100, 200, 300] },
      )
      .toEqual([200, 200]);
    console.log("TEAM budget warnings 70/85/95; recovery ms", Date.now() - at);
    expect(Date.now() - at).toBeLessThan(5000);
    await expect(inbox).toContainText("恢复常规选路", { timeout: 16000 });
    await expect(inbox.locator("li").first()).toContainText(channel);
    await expect(inbox.locator("li")).toHaveCount(5);
    if (desk) {
      for (const n of [70, 85, 95]) {
        const line = await inbox.locator("li").filter({ hasText: "已达 " + n + "%" }).innerText();
        const audit = line.match(/审计 #\d+/)?.[0];
        expect(audit).toBeTruthy();
        const item = desk.getByRole("article").filter({ hasText: "团队预算已达 " + n + "% · " + audit })
          .filter({ hasText: " · 邮件" });
        await expect.poll(async () => {
          await button(desk, "刷新回执").click();
          return item.filter({ hasText: "SMTP 已接收" }).count();
        }, { timeout: 16000 }).toBe(n === 95 ? 2 : 1);
        await expect(item).toHaveCount(n === 95 ? 2 : 1);
        await expect(item.filter({ hasText: "当班甲" })).toHaveCount(1);
        if (n === 95) {
          const backup = item.filter({ hasText: "备班乙" });
          await submit(await open(backup, "核验回执"), "备班已收到预算告警");
          await expect(backup).toContainText("已核验");
        }
      }
      console.log("DUTY SMTP 70/85/95 received 1+1+2, backup confirmed");
    }
    // 让一个正常流先获得剩余额度，再从另一副本申请同等上限。
    await configure(amounts.stream);
    const headers = {
      Authorization: "Bearer " + key,
      "Content-Type": "application/json",
    };
    const data = {
      model,
      temperature: 0,
      max_tokens: 1024,
      stream: true,
      stream_options: { include_usage: true },
      messages: [
        {
          role: "user",
          content:
            "Print the numbers from 1 to 1000 in order, separated by commas, with no other text. Start with 1, 2, 3, 4, 5, 6, 7, 8, 9, 10,",
        },
      ],
    };
    const started = Date.now();
    const res = await fetch(baseURL + "/v1/chat/completions", {
      method: "POST",
      headers,
      body: JSON.stringify(data),
      signal: AbortSignal.timeout(60000),
    });
    expect(res.status).toBe(200);
    expect(res.headers.has("x-gateway-simulated")).toBe(false);
    const reader = res.body!.getReader();
    const first = await reader.read();
    expect(first.done).toBe(false);
    const firstMs = Date.now() - started;
    const decoding = new TextDecoder();
    let output = decoding.decode(first.value, { stream: true });
    let ended = false;
    const reading = (async () => {
      for (;;) {
        const part = await reader.read();
        if (part.done) break;
        output += decoding.decode(part.value, { stream: true });
      }
      ended = true;
    })();
    // 不复用相同提示，防止两个独立计费请求被请求合并或缓存命中。
    const competing = await fetch(peer + "/v1/chat/completions", {
      method: "POST",
      headers,
      body: JSON.stringify({
        ...data,
        messages: [{ role: "user", content: "Reply OK " + alias }],
      }),
      signal: AbortSignal.timeout(30000),
    });
    const inflight = !ended;
    const peerMs = Date.now() - started;
    await reading;
    console.log("BUDGET_STREAM_MS", { firstMs, peerMs, finishMs: Date.now() - started, status: competing.status });
    expect(inflight).toBe(true);
    expect(competing.status).toBe(402);
    expect((await competing.json()).error.code).toBe("project_budget_exceeded");
    expect(output).toContain("[DONE]");
    const tokens = output
      .split("\n")
      .filter((s) => s.startsWith("data: {"))
      .map((s) => JSON.parse(s.slice(6)).usage?.total_tokens)
      .find((n) => n > 0);
    expect(tokens).toBeGreaterThan(0);
    console.log(
      "STREAM peer 402 while admitted, natural finish, total tokens",
      tokens,
    );
    await configure(amounts.final);
    expect((await call(peer)).status()).toBe(200);
  } finally {
    await review.close();
    await ops.close();
    try {
      await popup(row(page, alias), "吊销", "吊销后该令牌立即失效，不可恢复。");
    } finally {
      if (shift && desk) await submit(await open(desk, "取消班次"), "预算试验结束");
      await onCall?.close();
    }
  }
});
