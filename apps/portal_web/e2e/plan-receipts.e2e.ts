import { expect } from '@playwright/test'
import { button, login, test } from './staff-helpers'

test('套餐回执按版本和任务核价，打开对应观测步骤',async({page})=>{
  await login(page,'admin','/admin/runtime?evidence=plans')
  const panel=page.getByRole('region',{name:'套餐实测与费用试算'})
  await expect(panel.locator('tbody tr')).toHaveCount(12)
  await panel.getByLabel('实验模型').selectOption('ark-1214')
  await expect(panel.locator('tbody tr')).toHaveCount(3)
  await expect(panel).toContainText('deepseek-v4-1-flash-1214')
  await expect(panel).toContainText('¥0.001528')
  await panel.getByLabel('测试任务').selectOption('stream')
  await expect(panel.locator('tbody tr')).toHaveCount(1)
  await panel.getByLabel('输入单价').fill('-1')
  await button(panel,'重新试算').click()
  await expect(panel).toContainText('请输入 0 至 10000')
  await panel.getByLabel('输入单价').fill('2')
  await panel.getByLabel('输出单价').fill('4')
  await button(panel,'重新试算').click()
  await expect(panel).toContainText('¥0.000776')
  await page.setViewportSize({width:390,height:844})
  await expect.poll(()=>page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  if (process.env.E2E_PLAN_TRACES==='1') {
    await panel.getByRole('link',{name:'查看追踪'}).click()
    await expect(page.getByText('步骤时间线 · 2 步')).toBeVisible()
    await expect(page.getByRole('button',{name:/deepseek-v4-1-flash-1214/})).toBeVisible()
    await expect(page.getByRole('button',{name:/exp\/ark-1214/})).toBeVisible()
  }
})
