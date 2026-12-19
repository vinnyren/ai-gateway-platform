import { expect } from '@playwright/test'
import { button, cancel, login, open, submit, test } from './staff-helpers'

test('预算核查可刷新、取消、复查并保留未补齐的任务', async ({ page, request }) => {
  const fixture = await request.post('/e2e/staff/fixtures/budget')
  await expect(fixture).toBeOK()
  const { dept, tag } = await fixture.json()
  await login(page, 'finance', '/admin/departments')
  const queue = page.getByRole('region', { name: '预算核查' })
  const item = queue.getByRole('article').filter({ hasText: dept })
  await expect(item).toContainText('缺报 2 次')
  await expect(item).toContainText('同步未完成')
  const title = `重新核查 · ${dept}`
  const first = await open(item, '重新核查', title)
  await expect(button(first, '提交')).toBeDisabled()
  await cancel(first)
  await page.setViewportSize({ width: 390, height: 844 })
  await submit(await open(item, '重新核查', title), `等待补报-${tag}`)
  await expect(queue).toContainText('仍有缺口')
  await expect(item).toContainText(`等待补报-${tag}`)
  await Promise.all([
    page.waitForResponse(r => r.url().endsWith('/reports/budget-checks') && r.ok()),
    button(queue, '刷新核查列表').click()
  ])
  await expect(item).toContainText(`等待补报-${tag}`)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
})
