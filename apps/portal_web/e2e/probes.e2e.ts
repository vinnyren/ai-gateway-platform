import { expect } from '@playwright/test'
import type { APIRequestContext, Locator } from '@playwright/test'
import { button, cancel, choose, download, login, open, submit, test } from './staff-helpers'

async function fixture(request: APIRequestContext, path = '') {
  const response = await request.post('/e2e/staff/probes' + path)
  await expect(response).toBeOK()
  return response.json()
}

async function upload(dialog: Locator, data: unknown) {
  await dialog.getByLabel('采样证据 JSON').setInputFiles({
    name: 'authorized.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(data))
  })
  await submit(dialog, '本地合成证据')
}

test('模型验真按渠道建档，演练五库异常和复测，导出脱敏证据', async ({ page, request }) => {
  const { name, model } = process.env.TEST_PROXY_CHANNEL && process.env.TEST_PROXY_ALIAS
    ? { name: process.env.TEST_PROXY_CHANNEL, model: process.env.TEST_PROXY_ALIAS }
    : await fixture(request)
  await login(page, 'admin', '/admin/runtime')
  const block = page.getByRole('region', { name: '五库验真' })
  await choose(block, '验真渠道', name)
  await expect(block).toContainText(model)
  const file = await download(page, () => button(block, '下载当月题集').click(), /^probe-dataset.json$/)
  expect(JSON.parse(file.toString()).items).toHaveLength(530)
  await cancel(await open(block, '演练建档', `演练建档 · ${name}`))
  await submit(await open(block, '演练建档', `演练建档 · ${name}`), '独立校准')
  await expect(block).toContainText('仅供演练')
  await block.locator('summary').first().click()
  await expect(block.getByText('160 / 160')).toBeVisible()
  await choose(block, '演练场景', '型号不符')
  await submit(await open(block, '手动抽检', `手动抽检 · ${name}`), '投诉复查')
  const failed = block.getByRole('article').filter({ hasText: '投诉复查' })
  await expect(failed).toContainText('回报型号不一致')
  await expect(failed).toContainText('不可判定')
  const proof = await download(page, () => button(failed, '下载证据').click(), /^probe-\d+.json$/)
  expect(JSON.parse(proof.toString()).data.evidence.samples[0].upstream).toBe('unexpected-v2')
  await page.setViewportSize({ width: 390, height: 844 })
  await submit(await open(failed, '复核异常', /复核异常 #/), '已核对上游版本')
  await expect(block).toContainText('待复测 1')
  await choose(block, '演练场景', '正常响应')
  await submit(await open(failed, '执行复测', /执行复测 #/), '重新抽检')
  await expect(block).toContainText('复测恢复')
  await expect(block).toContainText('待复测 0')
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('导入独立基准与授权采样，按任务提交，限额后复核并复测', async ({ page, request }) => {
  const { name, target, reference } = await fixture(request)
  await login(page, 'admin', `/admin/runtime?probe=${target}`)
  const block = page.getByRole('region', { name: '五库验真' })
  const form = await open(block, '导入授权基准', `导入授权基准 · ${name}`)
  await expect(button(form, '提交')).toBeDisabled()
  await upload(form, reference)
  await expect(block).toContainText('授权证据')
  const daily = await fixture(request, `/${target}?scheduled=true`)
  await button(block, '刷新验真记录').click()
  await upload(await open(block, '提交采样', /提交采样 #/), daily)
  await expect(block).toContainText('待采集 0')
  await upload(await open(block, '导入抽检', `导入抽检 · ${name}`), await fixture(request, `/${target}?scenario=quota`))
  await expect(block).toContainText('额度耗尽或限流')
  await submit(await open(block, '复核异常', /复核异常 #/), '核对配额')
  await upload(await open(block, '导入复测', /导入复测 #/), await fixture(request, `/${target}`))
  await expect(block).toContainText('复测恢复')
  await expect(block).toContainText('指标达标，可提交人工准入')
  await upload(await open(block, '导入抽检', `导入抽检 · ${name}`), await fixture(request, `/${target}?scenario=degraded`))
  await expect(block).toContainText('暂缓准入')
  await block.locator('summary').first().click()
  await expect(block.getByText('-50.00').first()).toBeVisible()
  await expect(button(block, '演练建档')).toHaveCount(0)
})

test('演练链接直达异常档案，切换渠道时隔离记录', async ({ page, request }) => {
  const { name, model, direct, target } = await fixture(request, '?demo=true')
  await login(page, 'admin', `/admin/runtime?probe=${target}`)
  const block = page.getByRole('region', { name: '五库验真' })
  await expect(block).toContainText(name)
  await expect(block).toContainText('上游版本偏差演练')
  await expect(block).toContainText('待复核 1')
  await expect(block).toContainText('演练不参与准入')
  await choose(block, '验真渠道', name.replace('probe-', 'direct-'))
  await expect(block).toContainText('当前版本尚无本月基准')
  await expect(block).not.toContainText('上游版本偏差演练')
  const file = await download(page, () => button(block, '下载当月题集').click(), /^probe-dataset.json$/)
  expect(JSON.parse(file.toString())).toMatchObject({ channel_id: direct, model })
})
