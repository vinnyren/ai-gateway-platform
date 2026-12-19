import { expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { test, button, login, nav, seed } from './staff-helpers'

async function checkPages(page: Page, expected: number) {
  const links = page.locator('.workspace-side nav a')
  await expect(links.first()).toBeVisible()
  const paths = await links.evaluateAll(nodes => nodes.map(link => link.getAttribute('href')!))
  expect(paths).toHaveLength(expected)
  for (const path of paths) {
    await nav(page, path)
    await expect(page.locator('.workspace-body h1').first(), path).toBeVisible()
    await expect(page.locator('.workspace-side [aria-current="page"]')).toHaveAttribute('href', path)
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 })
      await page.evaluate(
        () => new Promise<void>(done => requestAnimationFrame(() => requestAnimationFrame(() => done())))
      )
      expect
        .soft(await page.evaluate(() => document.documentElement.scrollWidth), path + ' @ ' + width)
        .toBeLessThanOrEqual(width)
    }
    await page.setViewportSize({ width: 1440, height: 900 })
  }
}

test('逐一点击运营与内控菜单，核对激活项、页面标题与桌面和手机宽度', async ({ page, colleague }) => {
  await login(page, 'admin', '/ops/approvals')
  await checkPages(page, 18)
  await page.getByRole('link', { name: '内控后台' }).click()
  await expect(page).toHaveURL('/control/approvals')
  await checkPages(page, 4)
  await expect(page.locator('nav a[href="/control/content-access"]')).toHaveCount(0)
  const compliance = await colleague('compliance', '/control/approvals')
  await nav(compliance, '/control/content-access')
  await expect(compliance.locator('h1')).toHaveText('内容调阅')
  await compliance.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => compliance.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
})

test('逐一点击客户管理员菜单，核对窄屏布局和令牌快捷方式', async ({ page, request }) => {
  const { tag } = await seed(request, 'customer')
  await page.goto('/console')
  await button(page, '登录 / 注册').click()
  await page.getByLabel('用户名').fill('customer-' + tag)
  await button(page, '登录').click()
  await expect(page).toHaveURL('/console')
  await page.getByRole('link', { name: '管理令牌', exact: true }).click()
  await expect(page).toHaveURL('/console/tokens')
  await checkPages(page, 8)
  await page.setViewportSize({ width: 390, height: 844 })
  await button(page, '客户控制台目录').click()
  await nav(page, '/console')
  const copy = button(page, '复制')
  await expect(copy).toBeVisible()
  expect(await copy.evaluate(b => {
    const range = document.createRange()
    const texts = document.createTreeWalker(b, NodeFilter.SHOW_TEXT)
    while (texts.nextNode()) {
      if (texts.currentNode.textContent?.trim() !== '复制') continue
      range.selectNodeContents(texts.currentNode)
      return range.getClientRects().length
    }
    return 0
  })).toBe(1)
  await expect(button(page, '客户控制台目录')).toHaveAttribute('aria-expanded', 'false')
})
