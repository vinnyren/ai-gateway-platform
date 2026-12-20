import { expect } from '@playwright/test'
import { button, decide, login, open, runId, submit, test } from './staff-helpers'

test('智能观测从追踪生成建议，双人审批并回滚，运营只读', async ({ page, colleague }) => {
  const tag = runId()
  const model = 'intel-' + tag
  const now = Date.now()
  const spans = Array.from({ length: 8 }, (_, i) => {
    const current = i >= 4
    const start = now - (current ? 1 : 25) * 3600000 + i * 1200
    return {
      traceId: (now + i).toString(16).padStart(32, 'c'),
      spanId: (i + 1).toString().padStart(16, 'd'),
      startTimeUnixNano: start + '000000',
      endTimeUnixNano: (start + (current ? 1050 : 100)) + '000000',
      status: { code: current ? 2 : 1 },
      attributes: [
        { key: 'gen_ai.request.model', value: { stringValue: model } },
        { key: 'session.id', value: { stringValue: 'session-' + tag } },
        { key: 'gateway.cost_micros', value: { intValue: current ? '300' : '100' } }
      ]
    }
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await login(page, 'admin', '/admin/lens')
  await page.getByText('接入智能体追踪', { exact: true }).click()
  await page.getByLabel('本地 OTLP JSON').setInputFiles({
    name: 'events.json', mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({ resourceSpans: [{ scopeSpans: [{ spans }] }] }))
  })
  await button(page, '导入追踪').click()
  await expect(page.getByText(/追踪文件已接收/)).toBeVisible()
  await page.goto('/admin/intelligence')
  await page.getByRole('button', {name: /^失败模式/}).click()
  await button(page,'清除筛选').click()
  const search = page.getByLabel('筛选模型 ID')
  await search.fill(model)
  const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  const item = (signal: string) => page.locator('article.advice').filter({ hasText: signal })
  await expect(item('失败模式')).toContainText('失败 4 次')
  await expect(page.getByRole('table', { name: '会话诊断' })).toContainText(model)
  await fits()
  await page.setViewportSize({ width: 390, height: 844 })
  await fits()
  await expect(button(item('成本异常'), '采纳送审')).toBeInViewport()
  await submit(await open(item('时延退化'), '驳回建议'), '先检查渠道')
  await expect(item('时延退化')).toContainText('已驳回建议')
  const reason = '成本护栏-' + tag
  const dialog = await open(item('成本异常'), '采纳送审')
  await expect(dialog).toContainText('2048 Token')
  await submit(dialog, reason)
  await expect(item('成本异常')).toContainText('待处理')
  await fits()
  const ops = await colleague('ops', '/admin/intelligence')
  await expect(ops.locator('article.history').filter({ hasText: model })).toContainText('待处理')
  await expect(button(ops, '采纳送审')).toHaveCount(0)
  const checker = await colleague('admin2', '/admin/approvals')
  await decide(checker, reason, '批准', true)
  await button(page, '刷新观测').click()
  const live = page.locator('article.history').filter({ hasText: model }).filter({ hasText: '回读一致' })
  await expect(live).toContainText('V1')
  await live.getByText('核查生效结果').click()
  await expect(live.getByRole('table',{name:'护栏效果对照'})).toBeVisible()
  await button(live,'更新对照').click()
  await submit(await open(live,'登记效果复核'),'已复核窗口')
  await expect(live).toContainText('已复核窗口')
  await fits()
  await page.setViewportSize({ width: 1440, height: 900 })
  const undo = '回滚护栏-' + tag
  await submit(await open(live, '申请回滚'), undo)
  await expect(button(live, '申请回滚')).toHaveCount(0)
  await decide(checker, undo)
  await button(page, '刷新观测').click()
  await expect(live).toContainText('V2')
  await expect(live).toContainText('恢复 V0')
  await fits()
})

test('按量计费异常可校验结算覆盖，在不改变价目的情况下撤回调价建议',async({page,request})=>{
  await expect(await request.post('/e2e/staff/lens-cost')).toBeOK()
  await login(page,'admin','/admin/intelligence')
  await page.getByLabel('筛选模型 ID').fill('e2e-chat')
  const item=page.locator('article.advice').filter({hasText:'计量明细'}).filter({hasText:'成本异常'})
  const [response]=await Promise.all([
    page.waitForResponse(r=>r.url().endsWith('/intelligence/pricing/preview')),
    button(item,'测算保本倍率').click()
  ])
  const preview=await response.json()
  await expect(item).toContainText('排除套餐、点数和专属价')
  if(!preview.suggested){
    // 同一测试进程可能有先前用例缺报成本或限时发布，须展示原因并禁止送审。
    await expect(item).toContainText(preview.detail)
    await expect(button(item,'调价送审')).toHaveCount(0)
    return
  }
  const note='调价核对-'+runId()
  await submit(await open(item,'调价送审'),note)
  await page.getByText('调价建议与审批记录',{exact:true}).click()
  await button(page,'更新记录').click()
  await expect(page.locator('article').filter({hasText:note})).toContainText('待处理')
  await page.goto('/admin/approvals')
  await submit(await open(page.getByRole('row').filter({hasText:note}),'撤回'),undefined,'撤回')
  await page.goto('/admin/intelligence')
  await page.getByText('调价建议与审批记录',{exact:true}).click()
  await button(page,'更新记录').click()
  await expect(page.locator('article').filter({hasText:note})).toContainText('已撤回')
})
