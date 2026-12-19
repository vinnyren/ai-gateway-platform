import { expect, test, type APIRequestContext, type Page } from '@playwright/test'
import { button, download, seed } from './staff-helpers'

test.use({ permissions: ['clipboard-read', 'clipboard-write'] })

const event = (value: unknown) => 'data: ' + JSON.stringify(value) + '\r\n\r\n'
const reply = event({ choices: [{ delta: { content: '测试' } }] }) +
  event({ choices: [{ delta: { content: '通过' } }] }) +
  event({ choices: [], usage: { prompt_tokens: 8, completion_tokens: 3 } }) + 'data: [DONE]\n\n'

async function login(page: Page, request: APIRequestContext, hash = '') {
  const data = await seed(request, 'customer')
  page.on('pageerror', e => expect.soft(e.message).toBe(''))
  await page.goto('/admin/my/overview' + hash)
  await button(page, '登录 / 注册').click()
  await page.getByLabel('用户名').fill('customer-' + data.tag)
  await button(page, '登录').click()
  await expect(page.getByRole('region', { name: '开发者工具' })).toBeVisible()
}

test('接入向导、临时凭据、文档示例与流式首调清单', async ({ page, request }) => {
  // 仅本地拦截，模型调用不得穿透；只真实签发测试台模拟令牌。
  let requests = 0
  await page.route('**/v1/chat/completions', async route => {
    requests++
    const r = route.request()
    expect(new URL(r.url()).origin).toBe(new URL(page.url()).origin)
    expect(r.headers().authorization.startsWith('Bearer sk-')).toBe(true)
    expect(r.headers().cookie).toBeUndefined()
    expect(r.postDataJSON()).toMatchObject({ model: 'e2e-chat', temperature: 0.4, max_tokens: 88, stream: true })
    await route.fulfill({ contentType: 'text/event-stream', headers: { 'x-request-id': 'run-local-1' }, body: reply })
  })
  await login(page, request)
  const guide = page.getByRole('region', { name: '开发者工具' })
  await guide.getByRole('button', { name: /接入向导/ }).click()
  await guide.getByLabel('测试用途名称').fill('guide-test')
  await button(guide, '下一步 · 策略').click()
  await button(guide,'上一步').click()
  await expect(guide.getByLabel('测试用途名称')).toHaveValue('guide-test')
  await button(guide, '下一步 · 策略').click()
  await expect(guide.getByLabel('授权模型')).toHaveValue('e2e-chat')
  await button(guide, '签发临时令牌').click()
  await expect(guide.locator('code')).toHaveText(/^sk-/)
  await expect(button(guide, '收起工具')).toBeDisabled()
  await expect(button(guide, '完成并查看示例')).toBeDisabled()
  await button(guide, '复制临时令牌').click()
  const key = await page.evaluate(() => navigator.clipboard.readText())
  expect(key.startsWith('sk-')).toBe(true)
  const saved = await download(page, () => button(guide, '下载令牌').click(), /trial-api-key/)
  expect(saved.toString() === key).toBe(true)
  await guide.getByRole('checkbox', { name: '我已安全保存' }).click()
  await button(guide, '完成并查看示例').click()
  await guide.getByLabel('接入语言').selectOption('Python')
  await expect(guide.locator('pre')).toContainText('from openai import OpenAI')
  await guide.getByText('API 请求与响应说明').click()
  await expect(guide).toContainText('POST /chat/completions')
  await guide.getByText('错误码手册').click()
  await expect(guide).toContainText('429 · 请求已限流')
  await button(guide, '复制接入代码').click()
  await expect(guide).toContainText('接入代码已复制')
  await button(guide, '打开 Playground').click()
  await guide.getByLabel('温度').fill('0.4')
  await guide.getByLabel('最大输出 Token').fill('88')
  await guide.getByLabel('提问').fill('private-prompt')
  await guide.getByLabel('本次调用令牌').fill(key)
  await expect(button(guide, '运行测试')).toBeDisabled()
  await guide.getByRole('checkbox', { name: /确认发送 1 次/ }).click()
  await button(guide, '运行测试').click()
  await expect(guide).toContainText('测试通过')
  await expect(guide).toContainText('返回用量 · 输入 8 / 输出 3 Token')
  await expect(guide.getByLabel('本次调用令牌')).toHaveValue('')
  await expect(guide).toContainText('首调成功 ✓')
  await button(guide, '复制请求编号').click()
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe('run-local-1')
  await button(guide, '生成接入代码').click()
  await guide.getByLabel('接入语言').selectOption('Node.js')
  await expect(guide.locator('pre')).toContainText('"max_tokens": 88')
  await expect(guide.locator('pre')).toContainText('"temperature": 0.4')
  await expect(guide.locator('pre')).not.toContainText('private-prompt')
  expect((await page.content()).includes(key)).toBe(false)
  expect(await page.evaluate(k => [localStorage, sessionStorage].some(storage =>
    Object.values(storage).some(value => String(value).includes(k))), key)).toBe(false)
  await page.reload()
  await expect(page.getByText(/已完成 3 \/ 3/)).toBeVisible()
  expect(requests).toBe(1)
})

test('同题对比、单侧限流、截断响应与错误脱敏', async ({ page, request }) => {
  await page.route('**/api/v1/customer-orgs/*/marketplace', async route => {
    const response = await route.fetch()
    const market = await response.json()
    const chat = market.models.find((m: { model: string }) => m.model === 'e2e-chat')
    market.models.push({ ...chat, model: 'compare-chat' })
    await route.fulfill({ response, json: market })
  })
  const sent = new Map<string, string>()
  let truncated = false
  await page.route('**/v1/chat/completions', async route => {
    const body = route.request().postDataJSON()
    sent.set(body.model, body.messages[0].content)
    if (body.model === 'compare-chat') {
      await route.fulfill({ status: 429, headers: { 'Retry-After': '3' }, json: { error: 'sensitive-body' } })
    } else {
      await route.fulfill({ contentType: 'text/event-stream', body: truncated ? reply.split('data: [DONE]')[0] : reply })
    }
  })
  await login(page, request)
  const guide = page.getByRole('region', { name: '开发者工具' })
  await guide.getByRole('button', { name: /Playground/ }).click()
  await guide.getByRole('checkbox', { name: /确认发送 1 次/ }).click()
  await guide.getByRole('checkbox', { name: '对比模式' }).click()
  await expect(guide.getByRole('checkbox', { name: /确认发送 2 次/ })).not.toBeChecked()
  await guide.getByLabel('本次调用令牌').fill('sk-local-test-only')
  await guide.getByRole('checkbox', { name: /确认发送 2 次/ }).click()
  await button(guide, '运行测试').click()
  await expect(guide).toContainText('测试通过')
  await expect(guide).toContainText('请求已限流')
  await expect(guide).not.toContainText('sensitive-body')
  await expect(guide.getByRole('button', { name: /请等待/ })).toBeDisabled()
  expect(sent.size).toBe(2)
  expect(sent.get('e2e-chat')).toBe(sent.get('compare-chat'))
  truncated = true
  await guide.getByRole('checkbox', { name: '对比模式' }).click()
  await guide.getByLabel('本次调用令牌').fill('sk-local-test-only')
  await guide.getByRole('checkbox', { name: /确认发送 1 次/ }).click()
  await button(guide, '运行测试').click()
  await expect(guide).toContainText('未收到完整结果')
})

test('直达 Playground 后可停止生成，不标记为首调成功', async ({ page, request }) => {
  let unblock!: () => void
  const wait = new Promise<void>(resolve => { unblock = resolve })
  await page.route('**/v1/chat/completions', async route => {
    await wait
    await route.abort()
  })
  await login(page, request, '#playground')
  const guide = page.getByRole('region', { name: '开发者工具' })
  await guide.getByLabel('本次调用令牌').fill('sk-local-test-only')
  await guide.getByRole('checkbox', { name: /确认发送 1 次/ }).click()
  const start = page.waitForRequest('**/v1/chat/completions')
  await button(guide, '运行测试').click()
  await start
  try {
    await button(guide, '停止生成').click()
    await expect(guide).toContainText('已停止')
    await expect(guide).not.toContainText('首调成功 ✓')
    await expect(guide.getByLabel('本次调用令牌')).toHaveValue('')
    await button(guide, '收起工具').click()
    await expect(guide.getByLabel('本次调用令牌')).toHaveCount(0)
  } finally { unblock() }
})
