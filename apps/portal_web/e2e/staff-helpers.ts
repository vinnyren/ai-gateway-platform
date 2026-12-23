import { expect, test as base } from '@playwright/test'
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'

type Scope = Page | Locator
const pageOf = (scope: Scope) => 'page' in scope ? scope.page() : scope
export const button = (scope: Scope, name: string) => scope.getByRole('button', { name, exact: true })
export const row = (scope: Scope, text: string | RegExp) => scope.getByRole('row').filter({ hasText: text })
export const runId = () => Math.random().toString(36).slice(2, 10)

export async function seed(request: APIRequestContext, kind: 'customer' | 'directory' | 'supplier-day' | 'cost-report' | 'kyc' | 'payments' | 'statement' | 'report' | 'accounts' | 'employees' | 'audit'): Promise<Record<string, string>> {
  const response = await request.post(`/e2e/staff/fixtures/${kind}`)
  await expect(response).toBeOK()
  return response.json()
}

export async function login(page: Page, username: string, path: string) {
  // 只读标签也要检查真实响应，避免 403 或 500 被空表掩盖。
  page.on('response', response => {
    const url = new URL(response.url())
    if (url.pathname.startsWith('/api/v1/') && response.status() >= 400) {
      expect.soft(response.status(), `${username} ${response.request().method()} ${url.pathname}`).toBeLessThan(400)
    }
  })
  page.on('pageerror', error => expect.soft(error, '页面未捕获异常').toBeUndefined())
  await page.goto(path)
  await button(page, '员工登录').click()
  await page.getByLabel('用户名').fill(username)
  await button(page, '登录').click()
  await expect(page).toHaveURL(path)
}

// 多角色各用独立会话，用例结束即关闭，避免后台轮询和网络记录串入后续用例。
type Colleague = (username: string, path: string) => Promise<Page>
export const test = base.extend<{ colleague: Colleague }>({
  colleague: async ({ browser }, use) => {
    const pages: Page[] = []
    try {
      await use(async (username, path) => {
        const other = await browser.newPage()
        pages.push(other)
        await login(other, username, path)
        return other
      })
    } finally {
      await Promise.all(pages.map(p => p.close()))
    }
  }
})

export async function nav(page: Page, path: string) {
  await page.locator(`nav a[href="${path}"]:visible`).click()
  await expect(page).toHaveURL(path)
}

export async function clearFilter(page: Page, label: string) {
  const field = page.getByLabel(label, { exact: true })
  await field.hover()
  await button(page, '清除输入').click()
  await expect(field).toHaveValue('')
}

export async function tab(scope: Scope, name: string | RegExp) {
  const target = scope.getByRole('tab', { name, exact: true })
  await target.click()
  await expect(target).toHaveAttribute('aria-selected', 'true')
}

export async function choose(scope: Scope, label: string, option: string) {
  const combo = scope.getByRole('combobox', { name: label })
  await combo.click()
  // 前一个菜单过渡结束前可能仍显示同名选项，只在当前按钮控制的列表中查找。
  const id = await combo.getAttribute('aria-controls')
  expect(id).toBeTruthy()
  await pageOf(scope).locator(`[id="${id}"]`).getByRole('option', { name: option, exact: true }).click()
  await expect(combo).toContainText(option)
}

export async function numberField(scope: Scope, label: string, value: number) {
  const input = scope.locator('label').filter({ hasText: label }).locator('input:visible')
  await input.fill(String(value))
  await input.blur()
}

export async function open(scope: Scope, label: string, title: string | RegExp = label) {
  const dialog = pageOf(scope).getByRole('dialog', { name: title, exact: true })
  await button(scope, label).click()
  await expect(dialog).toBeVisible()
  return dialog
}

export async function cancel(dialog: Locator) {
  await button(dialog, '取消').click()
  await expect(dialog).toBeHidden()
}

export async function close(dialog: Locator) {
  await dialog.press('Escape')
  await expect(dialog).toBeHidden()
}

export async function submit(dialog: Locator, note?: string, confirm = '提交') {
  if (note !== undefined) await dialog.locator('textarea').last().fill(note)
  const [response] = await Promise.all([
    dialog.page().waitForResponse(r => r.url().includes('/api/v1/') && ['POST', 'PATCH', 'PUT', 'DELETE'].includes(r.request().method())),
    button(dialog, confirm).click()
  ])
  expect(response.ok(), `${response.request().method()} ${response.url()} ${response.status()}`).toBeTruthy()
  await expect(dialog).toBeHidden()
  return response
}

export async function popup(scope: Locator, label: string, title: string, action = label) {
  const page = scope.page()
  await button(scope, label).click()
  const text = page.getByText(title, { exact: true })
  await expect(text).toBeVisible()
  await button(page, action).last().click()
  await expect(text).toBeHidden()
}

export async function download(page: Page, action: () => Promise<void>, filename: RegExp) {
  const [file] = await Promise.all([page.waitForEvent('download'), action()])
  expect(file.suggestedFilename()).toMatch(filename)
  const data = await readFile(await file.path())
  await file.delete()
  return data
}

// 每次复核都从同事自己的审批中心读取目标单。按唯一理由定位，避免误点其他场景的单据。
export async function decide(page: Page, reason: string, action: '批准' | '驳回' | '撤回' = '批准', detail = false) {
  await page.reload()
  const item = row(page, reason)
  await expect(item).toContainText('待处理')
  if (action === '撤回') await expect(button(item, '批准')).toHaveCount(0)
  else await expect(button(item, '撤回')).toHaveCount(0)
  const scope = detail ? await open(item, '详情', /.+/) : item
  if (detail) await expect(scope).toContainText(reason)
  const dialog = await open(scope, action)
  if (action === '驳回') await expect(button(dialog, '提交')).toBeDisabled()
  const response = action === '撤回' ? await submit(dialog, undefined, '撤回') : await submit(dialog, `复核-${reason}`)
  const [status, label] = { 批准: ['applied', '已生效'], 驳回: ['rejected', '已驳回'], 撤回: ['cancelled', '已撤回'] }[action]
  expect(await response.json()).toMatchObject({ reason, status })
  await expect(item).toHaveCount(0)
  await choose(page, '状态', label)
  await expect(item).toContainText(label)
  await expect(button(item, action)).toHaveCount(0)
}
