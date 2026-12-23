import { expect } from '@playwright/test'
import { test, withKey } from './durable-helpers'
import { button, login, open, row, submit } from './staff-helpers'
import type { Schemas } from '../src/api/client'

// Precondition: a published, cash-priced, local text pipeline. Only runs on an isolated deployment.
test('组合路由变更后阻止旧绑定，目录复核后恢复真实调用并逐段核账', async ({ browser, page, baseURL }) => {
  const model = process.env.TEST_PROXY_BUNDLE
  const channel = process.env.TEST_PROXY_BUNDLE_BINDING
  if (!model || !channel) throw Error('Specify TEST_PROXY_BUNDLE and TEST_PROXY_BUNDLE_BINDING')
  const ops = await browser.newPage({ baseURL })
  const reviewer = await browser.newPage({ baseURL })
  const admin = await browser.newPage({ baseURL })
  try {
    await login(admin, 'admin', '/admin/channels')
    const dialog = await open(row(admin, channel), '路由设置')
    await expect(dialog).toContainText('原绑定失效')
    const weight = dialog.locator('input:visible').first()
    await weight.fill((await weight.inputValue()) === '3' ? '5' : '3')
    await submit(dialog, '本机组合上架后变更权重，验证独立复核')
    await button(row(admin, channel), '模型发布').click()
    const panel = admin.getByRole('dialog')
    await button(panel, '回读网关').click()
    await expect(panel).toContainText('回读一致')
    await login(ops, 'ops', '/admin/catalog')
    await ops.getByLabel('筛选模型').fill(model)
    const line = row(ops, model)
    await expect(line).toContainText('组合绑定已变化（' + channel + '）')
    await withKey(page, async (key) => {
      const call = () =>
        page.request.post('/v1/chat/completions', {
          headers: { Authorization: 'Bearer ' + key },
          data: { model, max_tokens: 8, messages: [{ role: 'user', content: 'Say OK' }] }
        })
      const blocked = await call()
      expect(blocked.status()).toBe(503)
      expect((await blocked.json()).error.code).toBe('bundle_member_changed')
      await button(line, '配置上架').click()
      await button(ops, '检查配置').click()
      await expect(ops.getByText(/配置通过检查/).first()).toBeVisible()
      await submit(await open(ops, '提交复核'), '按新渠道绑定重新核对')
      await login(reviewer, 'admin2', '/admin/catalog')
      await reviewer.getByLabel('筛选模型').fill(model)
      await button(row(reviewer, model), '查看复核').click()
      await submit(await open(reviewer, '复核发布'), '核对新路由绑定与试跑')
      await ops.reload()
      await ops.getByLabel('筛选模型').fill(model)
      await expect(line).toContainText('试跑与回读通过')
      const results = ops
        .locator('details')
        .filter({ has: ops.locator('summary').filter({ hasText: model }) })
      await expect(button(ops, '刷新分摊')).toBeVisible()
      const before = await results.count()
      const started = Date.now()
      // Only the explicit pre-execution rejection is safe to probe again. Never repeat a completion.
      let attempts = 0
      while (true) {
        const res = await call()
        attempts++
        const body = await res.json()
        if (res.status() === 200) {
          expect(body.choices[0].message.content).toBeTruthy()
          break
        }
        expect(res.status(), body.error?.code).toBe(503)
        expect(body.error?.code).toBe('bundle_member_changed')
        expect(Date.now() - started).toBeLessThan(30000)
        await new Promise((resolve) => setTimeout(resolve, 1000))
      }
      console.log('复核后请求', attempts, Date.now() - started)
      let record: Schemas['BundleRecord'] | undefined
      await expect
        .poll(
          async () => {
            const response = ops.waitForResponse((r) => r.url().endsWith('/api/v1/catalog/bundle-report'))
            await button(ops, '刷新分摊').click()
            const report: Schemas['BundleReport'] = await (await response).json()
            const matched = report.records.filter((r) => r.model === model)
            record = matched[0]
            return matched.length
          },
          { timeout: 30000 }
        )
        .toBe(before + 1)
      if (!record) throw Error('Missing accounting record')
      const stages = record.stages
      expect(stages.length).toBeGreaterThanOrEqual(3)
      expect(stages.every((s) => s.produced && s.cost_micros != null)).toBe(true)
      expect(stages.at(-1)?.model).toBe(model)
      const cost = stages.reduce((sum, s) => sum + (s.cost_micros ?? 0), 0)
      expect(record.cost_micros).toBe(cost)
      expect(record.sale_micros).toBe(record.fixed_micros)
      expect(record.revenue_micros).toBe(record.sale_micros)
      expect(record.margin_micros).toBe(record.sale_micros - cost)
      await results.first().locator('summary').click()
      await expect(results.first()).toContainText('汇总 · ' + model)
      console.log(
        '分摊核对',
        JSON.stringify({
          version: record.price_version,
          stageCosts: stages.map((s) => s.cost_micros),
          sale: record.sale_micros,
          cost,
          margin: record.margin_micros
        })
      )
    })
  } finally {
    await Promise.all([admin.close(), ops.close(), reviewer.close()])
  }
})

test('客户在 Playground 选择组合，发起一次非流式调用并查看按次账单', async ({ page, browser, baseURL }) => {
  const model = process.env.TEST_PROXY_BUNDLE
  if (!model) throw Error('Specify TEST_PROXY_BUNDLE')
  const ops = await browser.newPage({ baseURL })
  try {
    await login(ops, 'ops', '/admin/catalog')
    const read = async () => {
      const response = ops.waitForResponse((r) => r.url().endsWith('/api/v1/catalog/bundle-report'))
      await button(ops, '刷新分摊').click()
      const body: Schemas['BundleReport'] = await (await response).json()
      return body.records.filter((r) => r.model === model)
    }
    const old = await read()
    await withKey(page, async (key) => {
      await page.goto('/admin/my/overview?flow=F19')
      await expect(page.getByLabel('选择业务流程')).toHaveValue('F19')
      await page.locator('details.help summary').click()
      const guide = page.getByRole('region', { name: '开发者工具' })
      await guide.getByRole('button', { name: /Playground/ }).click()
      await guide.getByLabel('对话模型').selectOption(model)
      await expect(guide).toContainText('组合模型按非流式文本请求')
      await guide.getByLabel('最大输出 Token').fill('16')
      await guide.getByLabel('温度').fill('0')
      await guide.getByLabel('提问').fill('Say OK')
      await guide.getByLabel('本次调用令牌').fill(key)
      await guide.getByRole('checkbox', { name: /我确认发送/ }).click()
      const response = page.waitForResponse((r) => r.url().endsWith('/v1/chat/completions'))
      await button(guide, '运行测试').click()
      const res = await response
      expect(res.request().postDataJSON().stream).toBe(false)
      expect(res.request().postDataJSON()).not.toHaveProperty('stream_options')
      expect(res.status()).toBe(200)
      expect(res.headers()['x-gateway-simulated']).toBeUndefined()
      await expect(guide.getByLabel('本次调用令牌')).toHaveValue('')
      await expect(guide).toContainText(model + ' · 完成')
      await expect(guide).toContainText(/返回用量.*输入 [1-9]\d* \/ 输出 [1-9]\d* Token/)
      await expect(guide).toContainText('非流式 · 耗时')
      await expect.poll(async () => (await read()).length, { timeout: 30000 }).toBe(old.length + 1)
      const result = (await read())[0]
      expect(result.stages.every((s) => s.produced && s.cost_micros != null)).toBe(true)
      const costs = result.stages.map((s) => s.cost_micros ?? 0)
      expect(costs).toHaveLength(3)
      expect(result.cost_micros).toBe(costs.reduce((a, b) => a + b, 0))
      expect(result.revenue_micros).toBe(result.fixed_micros)
      expect(result.margin_micros).toBe(result.fixed_micros - result.cost_micros!)
      const item = ops
        .locator('details')
        .filter({ has: ops.locator('summary').filter({ hasText: model }) })
        .first()
      await item.locator('summary').click()
      await expect(item).toContainText('汇总 · ' + model)
      console.log(
        'Playground 核对',
        JSON.stringify({
          version: result.price_version,
          stageCosts: costs,
          sale: result.revenue_micros,
          cost: result.cost_micros,
          margin: result.margin_micros
        })
      )
    })
  } finally {
    await ops.close()
  }
})
