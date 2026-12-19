import { expect } from '@playwright/test'
import { button, login, open, submit, test } from './staff-helpers'

test('任务告警按角色认领、静默和恢复提醒', async ({ page }) => {
  await login(page,'admin','/admin/runtime')
  await page.locator('summary').filter({hasText:'任务告警'}).click()
  const item = page.getByRole('article',{name:'到期内容销毁告警'}).first()
  await submit(await open(item,'认领'),'值班检查')
  await expect(button(item, '认领')).toHaveCount(0)
  const d = await open(item,'升级阈值')
  await d.getByLabel('连续异常次数').fill('1')
  await submit(d,'优先核对')
  await expect(item).toContainText('严重')
  const quiet = await open(item,'静默')
  await quiet.getByLabel('静默分钟').fill('2')
  await submit(quiet,'排查中')
  await expect(item).toContainText('静默中')
  await submit(await open(item,'恢复提醒'),'重新提醒')
  await expect(button(item,'静默')).toBeVisible()
})
