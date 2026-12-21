import { expect, type Page } from '@playwright/test'
import { button } from './staff-helpers'
export async function start(page: Page) {
  await page.evaluate(() => {
    const root = document.documentElement
    root.dataset.e2eInteractions = '0'
    document.addEventListener(
      'click',
      (event) => {
        if (event.isTrusted) root.dataset.e2eInteractions = String(Number(root.dataset.e2eInteractions) + 1)
      },
      true
    )
  })
}

export async function firstCall(page:Page,live:boolean){
  const guide = page.getByRole('region', { name: '开发者工具' })
  await start(page)
  const started = Date.now()
  await button(guide, '签发临时令牌').click()
  await button(guide, '复制临时令牌').click()
  const key = await page.evaluate(() => navigator.clipboard.readText())
  expect(key.startsWith('sk-')).toBe(true)
  await button(guide, '我已安全保存，进入试调').click()
  await expect(button(guide, '复制接入代码')).toBeDisabled()
  await expect(guide.getByLabel('本次调用令牌')).toBeFocused()
  await page.keyboard.press('ControlOrMeta+v')
  await button(guide, '复制接入代码').click()
  await expect(guide).toContainText('接入代码已复制')
  expect((await page.evaluate(() => navigator.clipboard.readText())).includes(key)).toBe(false)
  await expect(button(guide, '运行测试')).toBeDisabled()
  await guide.getByRole('checkbox', { name: /确认发送 1 次/ }).click()
  const response=page.waitForResponse(r=>r.url().endsWith('/v1/chat/completions')&&r.request().method()==='POST')
  await button(guide, '运行测试').click()
  const call=await response
  expect(call.status()).toBe(200)
  expect(call.headers()['x-gateway-simulated']).toBeUndefined()
  if(live){
    expect(!!(call.headers()['x-request-id'] || call.headers()['x-litellm-call-id'])).toBe(true)
    await expect(guide).toContainText('首调成功',{timeout:35000})
    await expect(guide.getByText(/返回用量.*输入 [1-9]\d* \/ 输出 [1-9]\d* Token/).first()).toBeVisible()
  }else await expect(guide).toContainText('完成测试')
  await expect(guide.getByLabel('本次调用令牌')).toHaveValue('')
  await expect(page.getByText(/已完成 3 \/ 3/)).toBeVisible()
  const count = await page.evaluate(() => Number(document.documentElement.dataset.e2eInteractions))
  console.log('TASK FIRST', count, 6, 'elapsedMs', Date.now() - started)
  expect(Date.now() - started).toBeLessThan(300000)
  expect(count).toBeLessThanOrEqual(6)
  expect(count).toBeGreaterThan(0)
  if (live) {
    const callId=call.headers()['x-litellm-call-id']
    expect(!!callId).toBe(true)
    const estimate=await guide.getByText(/^估算费用/).first().innerText()
    await expect(guide.getByText(/首字延迟 [0-9]+ ms/).first()).toBeVisible()
    await guide.getByRole('link',{name:'核对这次费用'}).click()
    await expect(page.getByText('调用编号 '+callId,{exact:false})).toBeVisible()
    const bill=page.getByRole('row').filter({hasText:'成功'})
    await expect(bill).toHaveCount(1,{timeout:20000})
    const value=estimate.match(/[¥￥][0-9,.]+/)?.[0]
    expect(!!value).toBe(true)
    await expect(bill).toContainText(value!)
    await expect(page.getByRole('region',{name:'环境分账'})).toContainText('1 次')
    console.log('SETTLED',callId,value)
  }
}
