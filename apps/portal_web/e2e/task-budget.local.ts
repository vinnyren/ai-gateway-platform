import { expect, type Page } from '@playwright/test'
import { test, button, close, download, login, nav, open, popup, row, seed, submit } from './staff-helpers'

// Count browser clicks from the default workspace. Exclude typing and login.
// Cases use synthetic accounts and sandbox orders in an isolated harness.
test.use({ permissions: ['clipboard-read', 'clipboard-write'] })
import { firstCall, start } from './first-call'
async function result(page: Page, task: string, limit: number) {
  const count = await page.evaluate(() => Number(document.documentElement.dataset.e2eInteractions))
  expect(count).toBeGreaterThan(0)
  console.log('TASK', task, count, limit)
  expect(count).toBeLessThanOrEqual(limit)
}

test('客户默认概览到签发、沙箱充值、违规申诉，合规复核', async ({ page, request, colleague }) => {
  const { tag } = await seed(request, 'customer')
  await page.goto('/admin/my/overview')
  await button(page, '登录 / 注册').click()
  await page.getByLabel('用户名').fill('customer-' + tag)
  await button(page, '登录').click()
  await expect(page).toHaveURL('/admin/my/overview')
  await start(page)
  await nav(page, '/admin/my/tokens')
  await page.getByLabel('名称', { exact: true }).fill('使用路径核对')
  await button(page, '签发').click()
  const issued = page.getByRole('dialog', { name: '令牌已签发' })
  await button(issued, '复制').click()
  await expect
    .poll(async () => page.evaluate(async () => (await navigator.clipboard.readText()).startsWith('sk-')))
    .toBe(true)
  await close(issued)
  await result(page, 'KEY', 4)
  await page.goto('/admin/my/overview')
  await start(page)
  await nav(page, '/admin/my/billing')
  await page.getByLabel('充值金额').fill('10')
  await button(page, '去支付').click()
  const payment = row(page, '沙箱（测试）')
  await button(payment, '模拟支付').click()
  await expect(payment).toContainText('已入账')
  await result(page, 'PAY', 3)
  await page.goto('/admin/my/overview')
  await start(page)
  await page.getByRole('link', { name: '拦截记录与申诉' }).click()
  await expect(page).toHaveURL('/admin/my/usage?events=1')
  await popup(row(page, tag), '申诉', '将此记录提交合规复核？', '确认申诉')
  await expect(row(page, tag)).toContainText('申诉待复核')
  await result(page, 'APPEAL', 3)
  const reviewer = await colleague('compliance', '/admin/approvals')
  await start(reviewer)
  const item = row(reviewer, '内容误判复核 · ' + tag)
  const detail = await open(item, '详情', /.+/)
  await submit(await open(detail, '批准'), '核对违规记录与客户申诉')
  await result(reviewer, 'REVIEW', 3)
})
test('财务从默认工作台导出月账单', async ({ page, request }) => {
  const { org } = await seed(request, 'statement')
  await login(page, 'finance', '/admin/overview')
  for (const path of ['runtime','insights','channels','catalog']) {
    await expect(page.locator('a[href="/admin/'+path+'"]')).toHaveCount(0)
  }
  await start(page)
  await nav(page, '/admin/statements')
  const file = await download(page, () => button(row(page, org), '导出').click(), /^statement-.*\.xlsx$/)
  expect(file.subarray(0, 2).toString()).toBe('PK')
  await result(page, 'EXPORT', 2)
})
test('审计员从默认工作台打开权限复核', async ({ page }) => {
  await login(page, 'auditor', '/admin/overview')
  await start(page)
  await nav(page, '/admin/system/audit')
  const review = await open(page, '权限复核')
  await expect(button(review, '导出复核结果')).toBeVisible()
  await result(page, 'ACCESS', 2)
})

test('首次接入从客户概览计次，完整保留临时令牌保存、费用确认及首调清单', async ({ page, request }) => {
  const { tag } = await seed(request, 'customer')
  await page.route('**/v1/chat/completions', async (route) => {
    expect(route.request().postDataJSON().stream).toBe(true)
    const frames = [
      { choices: [{ delta: { content: '完成测试' } }] },
      { choices: [], usage: { prompt_tokens: 5, completion_tokens: 2 } }
    ]
    await route.fulfill({
      contentType: 'text/event-stream',
      body: frames.map((d) => 'data: ' + JSON.stringify(d) + '\n\n').join('') + 'data: [DONE]\n\n'
    })
  })
  await page.goto('/admin/my/overview')
  await button(page, '登录 / 注册').click()
  await page.getByLabel('用户名').fill('customer-' + tag)
  await button(page, '登录').click()
  await expect(page).toHaveURL('/admin/my/overview')
  await firstCall(page,false)
})
