import { expect } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import { test, withKey, model, enter } from './durable-helpers'
import { login, button, open, row, choose, decide, download, runId, submit, numberField } from './staff-helpers'

const owner=process.env.TEST_PROXY_SECOND_USER
const org=process.env.TEST_PROXY_OTHER_ORG || ''
test('月结前在真实授信账户产生超过一分钱的消费',async({page})=>{
  expect(owner && org).toBeTruthy()
  await withKey(page,async key=>{
    let input=0
    for(let i=0;i<6;i++){
      const res=await page.request.post('/v1/chat/completions',{headers:{Authorization:'Bearer '+key},data:{
        model,messages:[{role:'user',content:runId()+' '+(' apple orange green '.repeat(300))+' Say yes'}],max_tokens:3}})
      expect(res.status()).toBe(200)
      input+=(await res.json()).usage.prompt_tokens
    }
    expect(input).toBeGreaterThan(5000)
  },owner)
})

test('合规角色核对独立托管日密钥和过期清理',async({page})=>{
  await login(page,'compliance','/admin/content-access')
  const status=page.locator('details').filter({hasText:'归档密钥托管与销毁'})
  await status.locator('summary').click()
  await expect(status).toContainText('Vault Transit')
  if(process.env.TEST_EXPIRED==='yes') await expect(status).toContainText(/已清理对象组 [1-9]/)
  else await expect(status).toContainText(/独立托管 [1-9]/)
})


const month=process.env.TEST_CLOSED_MONTH||''
function readSheet(bytes:Buffer) {
  return JSON.parse(execFileSync('python',['-c',
    'import openpyxl,json,io,sys; b=openpyxl.load_workbook(io.BytesIO(sys.stdin.buffer.read()),read_only=True);print(json.dumps([list(ws.values) for ws in b]))'
  ],{input:bytes}).toString())
}
test('正式月结后财务和客户导出同一账单并验证明细',async({page,browser,baseURL})=>{
  expect(month && org && owner).toBeTruthy()
  await login(page,'finance','/admin/statements')
  const bill=row(page,org)
  await expect(bill).toContainText(month)
  const preview=await open(bill,'打印账单','月结账单摘要')
  await expect(preview).toContainText(month)
  await button(preview,'关闭预览').click()
  const receipt=readSheet(await download(page,()=>button(bill,'导出').click(),/^statement-.*xlsx$/))
  const meta=Object.fromEntries(receipt[0])
  expect(meta['账期']).toBe(month)
  expect(meta['客户组织']).toBe(org)
  expect(meta['应付（元）']).toBeGreaterThan(0)
  expect(meta['应付（元）']).toBe(Math.floor(meta['本期合计（含上期零头，元）']*100)/100)
  const usage=receipt[1].find((line:unknown[])=>line[0]===model)
  expect(usage[1]).toBeGreaterThanOrEqual(6)
  expect(usage[2]).toBe(meta['本期新增应收（元）'])
  const customer=await browser.newPage({baseURL})
  try{
    await enter(customer,'billing',owner)
    const actual=readSheet(await download(customer,()=>button(row(customer,month),'导出 Excel').click(),/xlsx$/))
    expect(actual).toEqual(receipt)
    console.log('closed',month,usage,meta['应付（元）'],meta['付款期限'])
  }finally{await customer.close()}
  const grace=await open(page,'设置宽限天数')
  await numberField(grace,'逾期宽限',2)
  await submit(grace,'跨月审批校验')
  await expect(page.getByText(/当前 2 天/)).toBeVisible()
})

for (const release of [false,true])test((release?'解除':'建立')+'真实归档保全',async({page})=>{
  const tag='隔离保全-'+month
  const d=process.env.TEST_HOLD_DAY || ''
  await login(page,release?'admin':'finance','/admin/governance')
  await button(page,'留存复核').click()
  if(release){
    await submit(await open(row(page,tag),'解除保全'),'已核对到期清理和保全差异')
    await expect(row(page,tag)).toHaveCount(0)
  }else{
    const freeze=await open(page,'冻结保全')
    await freeze.getByLabel('主体类型').selectOption('department')
    await freeze.locator('label').filter({hasText:'主体 ID'}).locator('input:visible').fill(process.env.TEST_HOLD_DEPT||'')
    await freeze.getByLabel('开始日期').fill(d)
    await freeze.getByLabel('结束日期').fill(d)
    await submit(freeze,tag)
    await expect(row(page,tag)).toContainText('已冻结')
    await submit(await open(row(page,tag),'固化保全快照'),'核对真实部门记录')
    await expect(row(page,tag)).toContainText(/请求轨迹 [1-9]/)
  }
})

test('验证逾期、宽限期或核销后账单状态',async({page})=>{
  await login(page,'finance','/admin/statements')
  const bill=row(page,org)
  const expected=process.env.TEST_STATEMENT_STATE
  if(expected==='settled') await choose(page,'状态','已结清')
  await expect(bill).toContainText(month)
  await expect(bill).toContainText(expected==='late'?'逾期':expected==='settled'?'已结清':'待付款')
  if(expected==='settled') await expect(button(bill,'申请核销')).toHaveCount(0)
})

test('隔离回单双人审批后核销逾期应收',async({page,browser,baseURL})=>{
  const review=await browser.newPage({baseURL})
  try{
    await login(review,'admin','/admin/approvals')
    await login(page,'finance','/admin/statements')
    const bill=row(page,org)
    const payment=await open(bill,'申请核销')
    await expect(payment.getByLabel('本次收款')).toHaveValue('0.01')
    const tag='隔离收款-'+runId()
    await payment.getByLabel('银行流水号').fill('LOCAL-ONLY-'+runId())
    await submit(payment,tag)
    await decide(review,tag)
    await page.reload()
    await choose(page,'状态','已结清')
    await expect(bill).toContainText('已结清')
    await expect(button(bill,'申请核销')).toHaveCount(0)
  }finally{await review.close()}
})

test('隔离回单核销后重新签发令牌并实际调用',async({page})=>{
  expect(owner && org).toBeTruthy()
  await withKey(page,async key=>{
    const response=await page.request.post('/v1/chat/completions',{headers:{Authorization:'Bearer '+key},data:{
      model,messages:[{role:'user',content:runId()+' Reply yes'}],max_tokens:3}})
    expect(response.status()).toBe(200)
    expect((await response.json()).usage.total_tokens).toBeGreaterThan(0)
  },owner)
})

test('跨期实际成本对账、双人复核、分摊导出及隔离过账冲正',async({page,browser,baseURL})=>{
  const path='/admin/governance'
  const month=process.env.TEST_CLOSED_MONTH!
  const tag='LAB-'+runId()
  const admin=await browser.newPage({baseURL})
  const field=(dialog:import('@playwright/test').Locator,name:string)=>dialog.locator('label').filter({hasText:name}).locator('input:visible')
  try{
    await login(page,'finance',path)
    await page.getByLabel('账期',{exact:true}).fill(month)
    await expect(row(page,'报表部-').first()).toBeVisible()
    const groups=page.locator('tr').filter({hasText:'待录入'})
    const n=await groups.count()
    expect(n).toBeGreaterThan(0)
    const totals=[] as string[]
    for(let i=0;i<n;i++)totals.push((await groups.nth(i).locator('td').nth(1).innerText()).trim())
    console.log("month",month,"groups",n,"cost",totals)
    const policy=await open(page,'登记容差制度')
    await field(policy,'制度文件编号').fill(tag)
    await field(policy,'容差基点').fill('0')
    await submit(policy,'隔离月结要求逐组无差异')
    const dialog=await open(page,'录入供应商账单')
    await field(dialog,'账单或凭证编号').fill(tag)
    for(let i=0;i<n;i++){
      expect(Number(totals[i])).toBeGreaterThan(0)
      await field(dialog,'供应商').nth(i).fill('本地自托管')
      await field(dialog,'合同版本').nth(i).fill('v1')
      await field(dialog,'凭证行号').nth(i).fill('L-'+i)
      await field(dialog,'原币金额').nth(i).fill(totals[i]!)
    }
    await submit(dialog,'按实际用量逐组生成内部对照单')
    await expect(button(page,'复核分摊')).toHaveCount(0)
    await login(admin,'admin',path)
    await admin.getByLabel('账期',{exact:true}).fill(month)
    await submit(await open(admin,'复核分摊'),'闭月复核')
    const allocation=await download(admin,()=>button(admin,'导出分摊 CSV').click(),/^allocation-.*\.csv$/)
    expect(allocation.toString()).toContain('报表部-')
    for(const total of totals)expect(allocation.toString()).toContain(total)
    const focus=await download(admin,()=>button(admin,'导出 FOCUS 映射').click(),/^focus-.*\.csv$/)
    expect(focus.toString()).toContain('EffectiveCost')
    expect(focus.toString()).toContain('报表部-')
    const post=await open(admin,'登记过账回执')
    await field(post,'财务回执编号').fill('P-'+tag)
    await submit(post,'仅限隔离环境的财务回执')
    await expect(admin.getByText('全公司 · 已过账')).toBeVisible()
    const reverse=await open(admin,'登记关联冲正')
    await expect(reverse).toContainText('P-'+tag)
    await field(reverse,'财务回执编号').fill('R-'+tag)
    await submit(reverse,'隔离回执冲正')
    await expect(admin.getByText('全公司 · 已冲正')).toBeVisible()
    await expect(admin.getByText(/净额 ¥0/)).toBeVisible()
  } finally { await admin.close() }
})

test('发布跨夜与套餐组合倍率并回放真实计量',async({page,browser,baseURL})=>{
 const reason='分时折扣-'+runId()
 const finance=await browser.newPage({baseURL})
 try{
  await login(page,'admin','/admin/price-books')
  if (process.env.TEST_REPLAY_ONLY!=='1'){
    const d=await open(page,'提交新版本','提交价目表新版本')
    await d.getByLabel('原因').fill(reason)
    await d.getByText(/条件倍率（/).click()
    for(const [stage,start,end,ppm] of [['period',22,7,1500000],['plan',0,24,800000]] as const){
      await button(d,'新增条件倍率').click()
      await d.locator('.rule select').last().selectOption(stage)
      await d.getByLabel('百万分比').last().fill(String(ppm))
      await d.getByLabel('起始小时').last().fill(String(start))
      await d.getByLabel('结束小时').last().fill(String(end))
      await d.getByLabel('结束小时').last().blur()
    }
    await submit(d)
    await login(finance,'finance','/admin/approvals')
    await decide(finance,reason)
    await page.reload()
  }
  await button(page,'回放近 30 天').click()
  const section=page.getByRole('region',{name:'点点回放'})
  await section.getByText(/峰谷与套餐折扣/).click()
  const rows=section.getByRole('table',{name:'逐时计价'}).locator('tbody tr')
  await expect(rows).toHaveCount(24)
  const points=[]
  for(let h=0;h<24;h++){
    const cells=await rows.nth(h).locator('td').allTextContents()
    expect(cells[1]).toBe(h>=22||h<7?'1、2':'2')
    expect(Number(cells[4])).toBeGreaterThanOrEqual(Number(cells[3]))
    points.push(Number(cells[2]))
  }
  expect(points[7]).toBeGreaterThan(0)
  for (const h of [0,6,22,23]) expect(points[h]).toBeCloseTo(1.5*points[7]!,9)
  expect(points[21]).toEqual(points[7])
  console.log("valley",points[7],"peak",points[22])
 }finally{await finance.close()}
})
