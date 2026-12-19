import { expect } from '@playwright/test'
import { button, login, open, seed, submit, test } from './staff-helpers'

test('客户目录翻页、名称检索、实名后开户和团队日志策略', async ({page, request}) => {
  const {tag} = await seed(request, 'directory')
  await login(page, 'admin', '/admin/customer-management')
  await button(page,'刷新').click()
  await button(page,'下一页').click()
  await expect(page.getByText(/第 2 页/)).toBeVisible()
  await button(page,'上一页').click()
  await expect(page.getByText(/第 1 页/)).toBeVisible()
  const label = '示例-' + tag
  await page.getByRole('searchbox', {name:'客户组织'}).fill(label)
  await button(page,label).click()
  await submit(await open(page,'开户'), undefined, '开户')
  await expect(button(page,'开户')).toHaveCount(0)
  const dialog=await open(page,'编辑组织')
  await dialog.getByLabel('组织别名').fill('admitted-'+tag)
  await dialog.getByLabel('仅站内观测').check()
  await submit(dialog,'只保留内部计量')
  await expect(page.getByText(/仅站内观测/)).toBeVisible()
})
