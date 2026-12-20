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
    const guide=page.locator('details.help')
    await guide.locator('summary').click()
    await expect(guide.getByText('如何操作',{exact:true}),path).toBeVisible()
    await expect(guide.locator('p').nth(1),path).not.toBeEmpty()
    await guide.locator('summary').click()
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
  await login(page, 'admin', '/admin/approvals')
  await expect(page.locator('nav a[href="/admin/approvals"]')).toHaveCount(1)
  await checkPages(page, 33)
  await page.getByLabel('搜索菜单').fill('内控')
  await expect(page.locator('nav a[href="/admin/channels"]')).toHaveCount(0)
  await nav(page, '/admin/departments')
  await expect(page.getByLabel('搜索菜单')).toHaveValue('')
  await expect(page.locator('nav a[href="/admin/content-access"]')).toHaveCount(0)
  const compliance = await colleague('compliance', '/admin/approvals')
  await nav(compliance, '/admin/content-access')
  await expect(compliance.locator('h1')).toHaveText('内容调阅')
  await compliance.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => compliance.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
})

test('逐一点击客户管理员菜单，核对窄屏布局和令牌快捷方式', async ({ page, request }) => {
  const { tag } = await seed(request, 'customer')
  await page.goto('/admin/my/overview')
  await button(page, '登录 / 注册').click()
  await page.getByLabel('用户名').fill('customer-' + tag)
  await button(page, '登录').click()
  await expect(page).toHaveURL('/admin/my/overview')
  await page.getByRole('link', { name: '管理令牌', exact: true }).click()
  await expect(page).toHaveURL('/admin/my/tokens')
  await checkPages(page, 8)
  await page.setViewportSize({ width: 390, height: 844 })
  await button(page, '管理工作台目录').click()
  await nav(page, '/admin/my/overview')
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
  await expect(button(page, '管理工作台目录')).toHaveAttribute('aria-expanded', 'false')
})

test('窄屏用快捷键搜索，在有权限的步骤间转交并保持流程选择', async ({ page }) => {
  await login(page, 'admin', '/admin/channels')
  await page.setViewportSize({ width: 390, height: 844 })
  const trigger = button(page, '管理工作台目录')
  await trigger.click()
  await page.keyboard.press('Escape')
  await expect(trigger).toBeFocused()
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')
  await page.keyboard.press('Control+k')
  const search = page.getByLabel('搜索菜单')
  await expect(search).toBeFocused()
  await search.fill('无此菜单')
  await page.keyboard.press('Escape')
  await expect(search).toHaveValue('')
  await expect(trigger).toBeFocused()
  const help = page.locator('details.help')
  await help.locator('summary').click()
  const pick = help.getByLabel('选择业务流程')
  await pick.selectOption('F03')
  await help.locator('ol a[href="/admin/catalog?flow=F03"]').click()
  await expect(page).toHaveURL('/admin/catalog?flow=F03')
  await expect(pick).toHaveValue('F03')
  await expect(help.locator('ol .here')).toHaveCount(1)
  await expect(help.locator('ol li')).toHaveCount(4)
})

test('客户的流程指南显示交接提示，无法越权跳转或读取隔离指南', async ({ page, request }) => {
  const { tag } = await seed(request, 'customer')
  await page.goto('/admin/my/overview')
  await button(page, '登录 / 注册').click()
  await page.getByLabel('用户名').fill('customer-' + tag)
  await button(page, '登录').click()
  await expect(page).toHaveURL('/admin/my/overview')
  await page.setViewportSize({ width: 320, height: 720 })
  await page.goto('/admin/my/billing?flow=F07')
  const help = page.locator('details.help')
  await expect(help.locator('ol .handoff')).toHaveCount(2)
  await expect(help.locator('ol a')).toHaveCount(0)
  await expect(help.locator('option[value="F21"]')).toHaveCount(0)
  await expect(page.locator('.workspace-body h1')).toHaveText('充值与账单')
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
})
