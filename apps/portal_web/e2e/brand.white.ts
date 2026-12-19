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
  await page.goto('/control/departments')
  await expect(page).toHaveURL('/models')
  await login(page, 'admin', '/ops/runtime')
  await expect(page.getByText('到期内容销毁')).toBeVisible()
  await expect(page.getByRole('link', { name: '内控后台' })).toHaveCount(0)
  await expect(page.getByText('员工账号同步')).toHaveCount(0)
  await expect(page.getByText('部门配额核对')).toHaveCount(0)
  await button(page, '退出').click()
  await page.goto('/console')
  await expect(button(page, '登录 / 注册')).toBeVisible()
})
