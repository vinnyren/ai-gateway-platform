import { expect } from '@playwright/test'
import { test, button, login, nav } from './staff-helpers'

test('统一入口按角色展示菜单，旧书签重新验权', async ({ page }) => {
  await page.goto('/admin')
  await button(page, '员工登录').click()
  await page.getByLabel('用户名').fill('ops')
  await button(page, '登录').click()
  await expect(page).toHaveURL('/admin/approvals')
  await expect(page.locator('nav a[href="/admin/governance"]')).toHaveCount(0)
  await page.goto('/control/governance')
  await expect(page).toHaveURL('/admin/governance')
  await expect(page.getByText('没有访问此页面的权限')).toBeVisible()
  await page.goto('/ops/channels')
  await expect(page).toHaveURL('/admin/channels')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await page.goto('/console/billing')
  await expect(page).toHaveURL('/admin/my/billing')
  await expect(page.getByText('没有访问此页面的权限')).toBeVisible()
})

test('集成管理仅管理员可改规则，刷新持久化，审计员只读', async ({ page, colleague }) => {
  await login(page, 'admin', '/admin/integrations')
  await button(page, '重新检测').click()
  const checks = page.getByRole('region', {name:'组件配置回读'})
  for (const component of ['PostgreSQL', 'ClickHouse', 'Keycloak']) {
    await expect(checks.getByRole('row').filter({hasText: component})).toContainText('一致')
  }
  await Promise.all([page.waitForResponse(r => r.url().endsWith('/integrations/checks') && r.ok()), button(checks,'重新核对').click()])
  await button(page, '刷新配置').click()
  await button(page, '修改规则').click()
  await button(page, '取消').click()
  for (const n of [17, 15]) {
    await button(page, '修改规则').click()
    await page.getByLabel('统计窗口（分钟）').fill(String(n))
    await page.getByLabel('变更原因').fill('本地功能回归')
    await button(page, '保存规则').click()
    await expect(page.getByText('规则已保存，下次检查生效')).toBeVisible()
    await page.reload()
    await expect(page.getByText(new RegExp(`近 ${n} 分钟至少`))).toBeVisible()
  }
  await page.getByRole('link', { name: '渠道与模型 →' }).click()
  await expect(page).toHaveURL('/admin/channels')
  await nav(page, '/admin/integrations')
  const reviewer = await colleague('auditor', '/admin/integrations')
  await expect(reviewer.getByText('渠道健康判定')).toBeVisible()
  await expect(button(reviewer, '修改规则')).toHaveCount(0)
})
