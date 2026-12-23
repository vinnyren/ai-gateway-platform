import { expect } from '@playwright/test'
import { button, login, open, runId, submit } from './staff-helpers'
import { channel, model, test, withKey } from './durable-helpers'

// 隔离环境先发布有正质量门槛的成本策略，再从后台登记一条未评分的本机重排渠道。
test('上架后没有合格供给时提示核对评分，双人登记后再调同一模型', async ({page,browser,baseURL}) => {
  const reviewer = await browser.newPage({baseURL})
  const customer = await browser.newPage({baseURL})
  try {
    await login(page, 'admin', '/admin/routing')
    await login(reviewer, 'admin2', '/admin/routing')
    await expect(page.getByRole('status').filter({hasText:'无渠道达到质量底线'})).toContainText(model)
    await withKey(customer, async key => {
      const infer = () => customer.request.post('/v1/rerank', {
        headers: {Authorization: 'Bearer '+key},
        data:{model,query:'春日花卉',documents:['城市道路','春日花卉'],top_n:2}
      })
      const rejected = await infer()
      expect(rejected.status()).toBe(503)
      expect((await rejected.json()).error?.code).toBe('routing_policy_excluded')
      expect(rejected.headers()['x-shuheng-attempts']).toBe('0')
      await button(page,'编辑策略').click()
      const floor = await page.getByLabel('质量底线（分）').inputValue()
      expect(Number(floor)).toBeGreaterThan(0)
      await button(page,'登记渠道评分').click()
      await page.getByLabel('评分渠道').last().selectOption(channel)
      await page.getByLabel('质量评分').last().fill('85')
      await page.getByLabel('预期重试率').last().fill('0')
      await expect(page.getByRole('status').filter({hasText:model})).toHaveCount(0)
      const note = '重排合格渠道 '+runId()
      await page.getByLabel('变更原因').fill(note)
      await button(page,'运行仿真').click()
      await expect(page.getByRole('region',{name:'仿真报告'})).toContainText('近 30 天')
      await button(page,'提交审批').click()
      await expect(button(page,'撤回变更')).toBeVisible()
      expect((await infer()).status()).toBe(503)
      await reviewer.reload()
      await expect(reviewer.getByRole('article').filter({hasText:note})).toBeVisible()
      await submit(await open(reviewer,'批准并发布'),'核对重排实测及适用范围','确认发布')
      await expect(reviewer.getByText('回读一致',{exact:true})).toBeVisible()
      await page.reload()
      await expect(page.getByLabel('质量底线（分）')).toHaveValue(floor)
      const success = await infer()
      expect(success.status()).toBe(200)
      expect((await success.json()).results[0].index).toBe(1)
      const requestId = success.headers()['x-request-id']
      expect(requestId).toBeTruthy()
      console.log('POLICY_RECOVERY',floor,requestId)
    })
  } finally {
    await reviewer.close()
    await customer.close()
  }
})
