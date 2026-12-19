import { expect, test } from '@playwright/test'
import { button, login } from './staff-helpers'

test('白牌品牌色、链接、员工后台、内控关闭和留存状态', async ({ page, request }) => {
  const config = await (await request.get('/api/v1/web-config')).json()
  expect(config.internal_control_enabled).toBe(false)
  await page.route('**/brand/brand.json', (route) =>
    route.fulfill({
      json: {
        name: '星河智算',
        primaryColor: '#006a62',
        footerText: '星河企业服务',
        icp: '测试备案号',
        supportEmail: 'support@example.invalid',
        links: [{ label: '站点说明', url: 'https://example.invalid/about' }]
      }
    })
  )
  await page.goto('/models')
  await expect(page).toHaveTitle('星河智算')
  await expect(page.getByRole('link', { name: '进入控制台' })).toHaveCSS('background-color', 'rgb(0, 106, 98)')
  await expect(page.locator('footer')).toContainText('星河企业服务')
  await expect(page.getByRole('link', { name: '站点说明' })).toHaveAttribute('href', 'https://example.invalid/about')
  // 真实点击两个新窗口链接，拦截目标页面，隔离测试不向站外发请求。
  for (const [name, target] of [
    ['站点说明', 'https://example.invalid/about'],
    ['测试备案号', 'https://beian.miit.gov.cn/']
  ]) {
    await page.context().route(target, route => route.fulfill({ contentType: 'text/html', body: 'fixture' }))
    const [popup] = await Promise.all([
      page.waitForEvent('popup'),
      page.getByRole('link', { name }).click()
    ])
    await expect(popup).toHaveURL(target)
    await expect(popup.locator('body')).toHaveText('fixture')
    await popup.close()
  }
  for (const path of ['/control/departments', '/admin/departments', '/admin/governance']) {
    await page.goto(path)
    await expect(page).toHaveURL('/models')
  }
  await login(page, 'admin', '/admin/runtime')
  await expect(page.getByText('到期内容销毁')).toBeVisible()
  await expect(page.getByRole('link', { name: '部门', exact: true })).toHaveCount(0)
  await expect(page.locator('nav a[href="/admin/governance"]')).toHaveCount(0)
  await expect(page.getByText('员工账号同步')).toHaveCount(0)
  await expect(page.getByText('部门配额核对')).toHaveCount(0)
  await button(page, '退出').click()
  await page.goto('/admin/my/overview')
  await expect(button(page, '登录 / 注册')).toBeVisible()
})
