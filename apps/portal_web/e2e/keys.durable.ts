import { expect } from "@playwright/test";
import { test, enter, model, withKey } from "./durable-helpers";
import { button, close, login, nav, open, row, runId, submit } from "./staff-helpers";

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
  const peer = process.env.TEST_SECOND_GATEWAY
  if (peer && !/^http:\/\/127\.0\.0\.1:\d+$/.test(peer)) throw Error("仅允许本机隔离副本")
  const invoke = async (key: string, base = "") =>
    (
      await page.request.post(base + "/v1/chat/completions", {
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
    if(peer) {
      expect(await invoke(previous,peer)).toBe(200)
      expect(await invoke(replacement,peer)).toBe(200)
    }
    const started = Date.now()
    await revoke(old);
    expect(await invoke(previous)).toBe(401);
    if(peer) {
      expect(await invoke(previous,peer)).toBe(401)
      const elapsed = Date.now()-started
      console.log('REVOKED 2 replicas ms',elapsed)
      expect(elapsed).toBeLessThan(5000)
      expect(await invoke(replacement,peer)).toBe(200)
    }
    expect(await invoke(replacement)).toBe(200);
  } finally {
    await page.reload();
    await expect(row(page, old)).toBeVisible();
    for (const alias of [old, next])
      if (await button(row(page, alias), "吊销").count()) await revoke(alias);
  }
});

test("自然宽限截止前双节点都接受新旧钥，截止后只接受替换令牌", async ({ page }) => {
  await enter(page, "tokens");
  const tag = runId();
  const old = "old-" + tag,
    next = "new-" + tag;
  await page.getByLabel("名称", { exact: true }).fill(old);
  await button(page, "签发").click();
  const issued = page.getByRole("dialog", { name: "令牌已签发" });
  const previous = (await issued.locator("code").innerText()).trim();
  await close(issued);
  const peer = process.env.TEST_SECOND_GATEWAY
  if (peer && !/^http:\/\/127\.0\.0\.1:\d+$/.test(peer)) throw Error("仅允许本机隔离副本")
  const invoke = async (key: string, base = "") =>
    (
      await page.request.post(base + "/v1/chat/completions", {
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
    await d.getByLabel('宽限单位').selectOption({label:'分钟'})
    await d.getByLabel('宽限期（1 至 59 分钟）').fill('1')
    const list = page.waitForResponse(r=>r.request().method()==='GET' && new URL(r.url()).pathname.endsWith('/tokens') && r.ok())
    await submit(d, undefined, "签发替换令牌");
    const until = Date.parse((await (await list).json()).find((t:{alias:string})=>t.alias===old).expires_at)
    expect(until-Date.now()).toBeGreaterThan(52000)
    const replacement = (await impact.locator("code").innerText()).trim();
    expect(replacement !== previous).toBeTruthy();
    await button(impact, "已安全保存").click();
    await expect(impact).toContainText("旧令牌截止");
    await close(impact);
    expect(await invoke(previous)).toBe(200);
    expect(await invoke(replacement)).toBe(200);
    if(peer) {
      expect(await invoke(previous,peer)).toBe(200)
      expect(await invoke(replacement,peer)).toBe(200)
    }
    if(!peer)throw Error('需要第二个网关')
    const both = (key:string)=>Promise.all([invoke(key),invoke(key,peer)])
    await page.waitForTimeout(Math.max(0,until-Date.now()-3500))
    expect(await both(previous)).toEqual([200,200])
    expect(await both(replacement)).toEqual([200,200])
    await page.waitForTimeout(Math.max(0,until-Date.now()))
    await expect.poll(()=>both(previous),{timeout:4800,intervals:[120,180,300]}).toEqual([401,401])
    const ms=Date.now()-until
    expect(ms).toBeLessThan(5000)
    expect(await both(replacement)).toEqual([200,200])
    console.log('NATURAL 60s, 2 nodes, old rejected after ms',ms)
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
    const rsp = await page.request.post( "/v1/chat/completions", {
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
    const cadence = panel.getByLabel("站内订阅频率");
    await expect(cadence).toBeVisible();
    await expect(panel).toContainText("近 30 个完整自然日");
    if (await cadence.inputValue() === "monthly") {
      await cadence.selectOption("weekly");
      await button(panel, "保存订阅").click();
      await expect(panel).toContainText("已更新站内订阅频率");
      await page.reload()
      await expect(cadence).toHaveValue("weekly")
    }
    await cadence.selectOption("monthly");
    await panel.getByLabel("达到 100%").check();
    await button(panel, "保存订阅").click();
    await expect(panel).toContainText("已更新站内订阅频率");
    await page.reload();
    await expect(panel.getByLabel("站内订阅频率")).toHaveValue("monthly");
    await expect(panel).toContainText("近 30 个完整自然日");
  });
});

test('真实超限事件进邮件队列并由回环 SMTP 接收',async({page})=>{
  expect(process.env.TEST_MAIL_LOCAL).toBe('1')
  await withKey(page,async key=>{
    await nav(page,'/admin/my/notifications')
    const risk=page.locator('details').filter({has:page.locator('summary').filter({hasText:'分级提醒与回执'})})
    await risk.locator('summary').click()
    const d=await open(risk,'调整分级提醒')
    const burst=await d.getByLabel('单令牌每小时次数').inputValue()
    await d.getByLabel('单令牌每小时次数').fill('1')
    const initial=await d.getByLabel('管理员邮箱').isChecked()
    await d.getByLabel('管理员邮箱').check()
    await submit(d,undefined,'保存')
    try{
      const res=await page.request.post('/v1/chat/completions',{headers:{Authorization:'Bearer '+key},data:{model,messages:[{role:'user',content:runId()}],max_tokens:4}})
      expect(res.status()).toBe(200)
      await submit(await open(risk,'立即检查'))
      await expect(risk).toContainText(/等待投递|服务商已受理/)
      console.log('outbox-ready')
      await expect.poll(async()=>{
         await button(risk,'刷新回执').click()
         return risk.innerText()
      },{timeout:30000,intervals:[800,1200]}).toContain('服务商已受理')
    } finally{
      const reset=await open(risk,'调整分级提醒')
      await reset.getByLabel('单令牌每小时次数').fill(burst)
      await reset.getByLabel('管理员邮箱').setChecked(initial)
      await submit(reset,undefined,'保存')
    }
  })
})

test('充值风控触发、人机核验取消及沙箱新订单',async({page,browser,baseURL})=>{
 await login(page,'ops','/admin/moderation')
 await page.getByText('注册与资金行为风控').click()
 const box=page.getByLabel('充值申请须人机核验')
 const was=await box.isChecked()
 const customer=await browser.newPage({baseURL})
 try{
   if(!was){
     await box.check()
     await submit(await open(page,'保存行为规则'),'隔离验证充值风险')
   }
   await enter(customer,'billing')
   const orders=row(customer,'沙箱（测试）')
   await expect(orders.filter({hasText:'已入账'}).first()).toBeVisible()
   const before=await orders.count()
   await customer.getByLabel('充值金额').fill('5.56')
   await button(customer,'去支付').click()
   const dialog=customer.getByRole('dialog',{name:'人机核验'})
   await button(dialog,'取消核验').click()
   await expect(orders).toHaveCount(before)
   await button(customer,'去支付').click()
   const [a,b]=(await dialog.locator('strong').innerText()).match(/\d+/g)!.map(Number)
   await dialog.getByLabel(/算结果/).fill(String(a!+b!))
   await button(dialog,'确认并继续').click()
   await expect(orders.first()).toContainText('待支付')
 }finally{
   await customer.close()
   if(!was){
     await box.uncheck()
     await submit(await open(page,'保存行为规则'),'恢复风控设置')
   }
 }
})
