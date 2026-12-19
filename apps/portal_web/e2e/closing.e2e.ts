import { expect } from '@playwright/test'
import { button, login, test } from './staff-helpers'

test('财务按账日下钻并导出逐笔核对结果',async({page})=>{
  await login(page,'finance','/admin/statements')
  await page.locator('summary').filter({hasText:'每日对账'}).click()
  await expect(page.getByText('绝对差额合计',{exact:false})).toBeVisible()
  const response = page.waitForResponse(r=>r.url().includes('/daily-closing?'))
  await button(page,'重新核对').click()
  expect((await response).ok()).toBeTruthy()
  const received = page.waitForEvent('download')
  await button(page,'导出日对账').click()
  expect((await received).suggestedFilename()).toContain('日对账')
})
