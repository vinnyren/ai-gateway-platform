import { expect } from '@playwright/test'
import { choose, close, login, numberField, open, row, runId, submit, test } from './staff-helpers'

test('按模型类型配置重排渠道、修改限制并查看调用示例', async ({ page }) => {
  const name = 'rank-' + runId()
  await login(page, 'admin', '/admin/channels')
  const form = await open(page, '新建渠道')
  await form.getByLabel('名称', { exact: true }).fill(name)
  await form.getByLabel('对外模型名').fill(name)
  await choose(form, '模型类型', '向量模型')
  await numberField(form, '固定向量维度', 1024)
  await choose(form, '模型类型', '重排模型')
  await expect(form.getByText('固定向量维度')).toHaveCount(0)
  // 真实代理拒绝占位地址。仅登记内置供应商并归档，不签发或调用。
  const builtin = process.env.TEST_PROXY_RANKER === 'cohere'
  await choose(form, '供应商', builtin ? 'cohere' : 'hosted_vllm')
  await form.getByLabel('上游模型名').fill(builtin ? 'rerank-v3.5' : 'bge-reranker')
  if (!builtin) await form.getByLabel('Base URL').fill('https://example.invalid')
  await numberField(form, '每分钟请求数', 90)
  await numberField(form, '单次文档数上限', 20)
  const response = await submit(form, undefined, '创建')
  expect(await response.json()).toMatchObject({ model_kind: 'rerank', dimensions: null, rpm: 90, max_documents: 20 })
  const channel = row(page, name)
  await expect(channel).toContainText('/v1/rerank')
  await expect(channel).toContainText('90 RPM')
  const edit = await open(channel, '编辑')
  await numberField(edit, '单次文档数上限', 12)
  await submit(edit, '缩小重排批量')
  await expect(channel).toContainText('最多 12 篇文档')
  const sample = await open(channel, '调用示例')
  await expect(sample.locator('pre')).toContainText('"documents"')
  await expect(sample.locator('pre')).not.toContainText('example.invalid')
  await close(sample)
  await submit(await open(channel, '归档'), '清理测试渠道')
})

test('建立图片和音频渠道，核对计量上限和客户端示例后归档', async ({ page }) => {
  await login(page, 'admin', '/admin/channels')
  for (const [kind, label, path, sample, limit] of [
    ['image_generation', '图片生成', '/v1/images/generations', '"n":1', '单次图片上限'],
    ['transcription', '音频转写', '/v1/audio/transcriptions', 'file=@sample.wav', '单次音频上限']
  ] as const) {
    const name = 'media-' + runId() + (kind === 'transcription' ? '-wav' : '-img')
    const form = await open(page, '新建渠道')
    await form.getByLabel('名称', { exact: true }).fill(name)
    await form.getByLabel('对外模型名').fill(name)
    await choose(form, '模型类型', label)
    await expect(form.getByText('按 1 个输入单位结算', { exact: false })).toBeVisible()
    await numberField(form, limit, 5)
    await form.getByLabel('上游模型名').fill('media-sandbox')
    const response = await submit(form, undefined, '创建')
    expect(await response.json()).toMatchObject({ model_kind: kind, context_tokens: 5 })
    const channel = row(page, name)
    await expect(channel).toContainText(path)
    const example = await open(channel, '调用示例')
    await expect(example.locator('pre')).toContainText(sample)
    await close(example)
    await submit(await open(channel, '归档'), '清理测试渠道')
  }
})
