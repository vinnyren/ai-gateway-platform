import { expect, type Page } from '@playwright/test'
import { button, cancel, login, open, row, runId, submit, test } from './staff-helpers'

async function fits(page: Page) {
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
}

test('Lens 追踪导入、时间线、调查证据、发布回滚与评测门禁',async ({page})=>{
  page.setDefaultTimeout(8000)
  const tag=runId()
  const model='lens-'+tag
  const id=Date.now().toString(16).padStart(32,'1')
  const now=Date.now()-12000
  const root={
    traceId:id,spanId:'2'.repeat(16),name:'sensitive-name',
    startTimeUnixNano:now+'000000',endTimeUnixNano:(now+8000)+'000000',
    status:{code:2,message:'sensitive-error'},
    attributes:[{key:'gen_ai.request.model',value:{stringValue:model}},
      {key:'gen_ai.prompt',value:{stringValue:'sensitive-prompt'}},
      {key:'gateway.cost_micros',value:{intValue:'1345'}}],
    events:[{name:'gen_ai.user.message'},{name:'gen_ai.choice'}]
  }
  const tool={...root,spanId:'3'.repeat(16),parentSpanId:root.spanId,status:{code:1},
    attributes:[{key:'gen_ai.tool.name',value:{stringValue:'search'}}]}
  const others=Array.from({length:50},(_,i)=>({...root,traceId:(i+1).toString(16).padStart(32,'e'),status:{code:1}}))
  const payload={resourceSpans:[{scopeSpans:[{spans:[root,tool,...others]}]}]}
  await page.setViewportSize({width:1440,height:900})
  await login(page,'admin','/admin/lens')
  await expect(page.getByRole('heading',{name:'Lens 开发者'})).toBeVisible()
  const click=(name:string)=>button(page,name).click()
  const field=(name:string)=>page.getByLabel(name,{exact:true})
  await fits(page)
  await page.setViewportSize({width:390,height:844})
  await page.getByText('接入智能体追踪',{exact:true}).click()
  await field('本地 OTLP JSON').setInputFiles({name:'lens.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(payload))})
  await click('导入追踪')
  await expect(page.getByText('追踪文件已接收',{exact:false})).toBeVisible()
  await click('下一页')
  await click('上一页')
  await click('重置')
  await field('模型').fill(model)
  await field('仅看失败').check()
  await click('查询追踪')
  await expect(button(page,'查看步骤')).toHaveCount(1)
  await click('查看步骤')
  await expect(page.getByText('用户 → 助手',{exact:false})).toBeVisible()
  await expect(page.locator('body')).not.toContainText('sensitive-')
  await fits(page)
  await page.getByRole('button',{name:/工具调用 · search/}).click()
  await page.getByRole('button',{name:/模型调用 · lens-/}).click()
  await page.getByRole("combobox",{name:"信号类型"}).selectOption('safety')
  await click('标记信号')
  await expect(page.getByRole('link',{name:/转为护栏/})).toHaveAttribute('href',/lens-insights\?signal=\d+/)
  await click('收起时间线')
  await click('信号与调查')
  await field('调查模型').fill(model)
  await click('刷新调查')
  await click('创建定时调查')
  await click('暂停任务')
  await click('恢复任务')
  await click('立即调查')
  await expect(page.getByText(/复核 51 条追踪/)).toBeVisible()
  await fits(page)
  await page.getByRole('button',{name:/证据 #/}).first().click()
  await expect(page.getByText('步骤时间线 · 2 步')).toBeVisible()
  await click('信号与调查')
  await button(row(page,'安全风险').first(),'查看证据').click()
  await click('存入数据集')
  await expect(page.getByText(/关联追踪/)).toBeVisible()
  await click('移除关联')
  await click('追踪与步骤')
  await click('存入数据集')
  await click('刷新实验室')
  await field('数据集').fill(tag)
  await field('合成输入').fill('二加二')
  await field('预期答案').fill('4')
  await click('添加样例')
  await expect(button(page,'关联追踪')).toBeVisible()
  await field('提示词名称').fill(tag)
  await field('模型 ID').fill('alpha')
  const template=page.getByLabel(/提示词模板/)
  await template.fill('问 {{input}}')
  await field('预览输入').fill('天气')
  await expect(page.getByText('问 天气',{exact:true})).toBeVisible()
  await click('保存新版本')
  await submit(await open(page,'发布版本'))
  await expect(page.getByText('线上生效')).toBeVisible()
  await click('核对线上版本')
  await expect(page.getByText(/线上读取结果为/)).toBeVisible()
  await click('载入模板')
  await field('模型 ID').fill('beta')
  await template.fill('直接回答 {{input}}')
  await click('保存新版本')
  await submit(await open(page,'发布版本'))
  await submit(await open(page,'回滚版本'))
  await expect(row(page,'alpha').first()).toContainText('线上生效')
  for(const [side,answer,ms,amount] of [['基线','3','110','200'],['候选','4','75','135']]){
    await field(side+'答案').fill(answer)
    await field(side+'耗时（ms）').fill(ms)
    await field(side+'成本（微元）').fill(amount)
  }
  await field('P95 上限（ms）').fill('90')
  await field('总成本上限（微元）').fill('150')
  await click('运行评测')
  await expect(page.getByRole('table',{name:'评测对比'})).toContainText('100%')
  await expect(page.getByText('通过门禁',{exact:true})).toBeVisible()
  await fits(page)
  await field('PR 提交哈希').fill('a'.repeat(40))
  await click('检查 PR 门禁')
  await expect(page.getByText(/PR 检查未通过/)).toBeVisible()
  await click('关联追踪')
  await expect(page.getByText('步骤时间线 · 2 步')).toBeVisible()
  await page.goto('/admin/lens?trace='+id+'&span='+tool.spanId)
  await expect(page.getByRole('button',{name:/工具调用 · search/})).toHaveAttribute('aria-pressed','true')
  // 只为付费确认弹窗补上白名单，取消后断言没有请求发往任何付费操作。
  const actions:string[]=[]
  page.on('request',r=>{ if(r.method()==='POST' && r.url().includes('/api/v1/lens/')) actions.push(r.url()) })
  await page.route('**/api/v1/lens/lab',async route=>{
    const response=await route.fetch()
    await route.fulfill({response,json:{...await response.json(),gateway_models:['alpha','beta']}})
  })
  await page.route('**/api/v1/lens/investigations',async route=>{
    const response=await route.fetch()
    await route.fulfill({response,json:{...await response.json(),reviewers:['alpha']}})
  })
  await click('提示词与评测')
  await field('通过网关运行').check()
  await cancel(await open(page,'在线评测'))
  await click('信号与调查')
  await page.getByRole('combobox',{name:'评审方式'}).selectOption('alpha')
  await cancel(await open(page,'模型评审'))
  expect(actions).toHaveLength(0)
  await page.setViewportSize({width:1440,height:900})
  await fits(page)
})
