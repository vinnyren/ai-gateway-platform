import { expect, test } from '@playwright/test'
import { button, cancel, choose, close, login, nav, numberField, open, row, submit } from './staff-helpers'

test('公开模型广场筛选、复制、费用试算、登录入口和第三方许可', async ({ page }) => {
  page.on('pageerror', (e) => expect.soft(e).toBeUndefined())
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '模型广场' })).toBeVisible()
  await choose(page, '厂商', '测试')
  await button(page, '对话').click()
  await expect(button(page, '对话')).toHaveAttribute('aria-pressed', 'true')
  await button(page, '全部能力').click()
  await page.getByLabel('搜索模型').fill('missing-model')
  await button(page, '清空筛选').click()
  await page.getByTitle('复制模型名 e2e-chat').click()
  await expect(page.getByRole('status')).toContainText('已复制模型名')
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe('e2e-chat')
  await button(page, '费用试算').click()
  await expect(page.getByText('预估费用 ¥0.009 / 次')).toBeVisible()
  const inputs = page.locator('label').filter({ hasText: '输入 token' })
  await inputs.locator('button:visible').last().click()
  await expect(inputs.locator('input:visible')).toHaveValue(/1,?001/)
  await inputs.locator('button:visible').first().click()
  await expect(inputs.locator('input:visible')).toHaveValue(/1,?000/)
  await numberField(page, '输入 token', 2000)
  await numberField(page, '输出 token', 1000)
  await expect(page.getByText('预估费用 ¥0.018 / 次')).toBeVisible()
  await button(page, '收起试算').click()
  await page.getByRole('link', { name: '进入控制台' }).click()
  await expect(button(page, '登录 / 注册')).toBeVisible()
  await expect(page).toHaveURL('/admin')
  await expect(button(page, '员工登录')).toBeVisible()
  await page.getByRole('link', { name: '开源许可' }).click()
  await page.getByLabel('搜索名称或许可证').fill('vue')
  await choose(page, '来源', '前端（npm）')
  const detail = page
    .locator('details')
    .filter({ has: page.getByText('vue', { exact: true }) })
    .first()
  await detail.locator('summary').click()
  await expect(detail).toHaveAttribute('open', '')
  await detail.locator('summary').click()
  await choose(page, '来源', '服务端（Python）')
  await page.getByLabel('搜索名称或许可证').fill('fastapi')
  await expect(page.locator('details').first()).toContainText(/fastapi/i)
  await choose(page, '来源', '全部来源')
  await page.locator('header a[href="/models"]').first().click()
  await expect(page).toHaveURL('/models')
})

test('运行中心按角色查看告警、服务、运行历史和安全重试', async ({ page, browser }) => {
  await login(page, 'admin', '/admin/runtime')
  await button(page, '刷新').click()
  await expect(page.getByText('ClickHouse', { exact: false })).toContainText('ms')
  await expect(page.getByText('连接失败')).toHaveCount(0)
  for (const type of ['正常', '未上报', '排队中', '全部任务', '待处理']) {
    const filter = page
      .getByRole('group', { name: '任务状态筛选' })
      .getByRole('button', { name: new RegExp('^' + type) })
    await filter.click()
    await expect(filter).toHaveAttribute('aria-pressed', 'true')
  }
  await expect(button(row(page, '到期内容销毁'), '重试')).toHaveCount(0)
  await page.getByLabel('搜索任务').fill('账本')
  const item = row(page, '账本对账')
  await expect(item).toContainText('失败')
  const history = await open(item, '运行历史', /账本对账/)
  await expect(history).toContainText('退出码 1')
  await close(history)
  const reviewer = await browser.newPage()
  await login(reviewer, 'auditor', '/admin/runtime')
  await expect(row(reviewer, '账本对账')).toBeVisible()
  await expect(button(reviewer, '重试')).toHaveCount(0)
  await expect(reviewer.getByText('选择报告')).toHaveCount(0)
  await reviewer.close()
  await cancel(await open(item, '重试', '重试账本对账'))
  const dialog = await open(item, '重试', '重试账本对账')
  await expect(button(dialog, '提交重试')).toBeDisabled()
  await submit(dialog, '检查上轮差异', '提交重试')
  await expect(page.getByText(/账本对账已加入队列/)).toBeVisible()
  await page.getByRole('button', { name: /^排队中/ }).click()
  await expect(item).toContainText('已提交')
  await expect(button(item, '重试')).toHaveCount(0)
})

test('实验渠道仅导入本机报告，实际型号不同不得显示通过，四个预设不带凭证', async ({ page }) => {
  await login(page, 'admin', '/admin/runtime')
  const input = page.locator('input[type=file]')
  await input.setInputFiles({ name: 'broken.jsonl', mimeType: 'application/json', buffer: Buffer.from('invalid') })
  await expect(page.getByText(/报告无效/)).toBeVisible()
  const example = {
    schema_version: 1,
    mode: 'live',
    provider: 'ARK',
    requested: 'deepseek-v4-1-flash-261017',
    upstream: 'deepseek-v4-1-flash-1214',
    case: 'json',
    reason: 'ok',
    http: 200,
    upstream_http: 200,
    pass: true
  }
  await input.setInputFiles({
    name: 'probe.jsonl',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(example))
  })
  await expect(row(page.getByRole('table').filter({hasText:'Flash 1017（历史）'}), 'deepseek-v4-1-flash-1214')).toContainText('版本不符')
  await expect(page.getByText(/Flash 1017（历史）/)).toBeVisible()
  await input.setInputFiles({
    name: 'new.jsonl',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify({ ...example, requested: example.upstream }))
  })
  await expect(row(page, 'Flash 1214')).toContainText('通过')
  await button(page, '清除报告').click()
  await expect(page.getByText('版本不符')).toHaveCount(0)
  await nav(page, '/admin/channels')
  const form = await open(page, '新建渠道')
  await expect(form.getByRole('button', { name: /1017/ })).toHaveCount(0)
  for (const [title, model] of [
    ['ERNIE 5.5', 'ernie-5.5-flash-preview'],
    ['DeepSeek', 'deepseek-v4-1-flash-1214'],
    ['ERNIE Light', 'ernie-light-dt-1.0'],
    ['GLM', 'glm-5.3']
  ]) {
    await form.getByRole('button', { name: new RegExp(title) }).click()
    await expect(form.getByLabel('上游模型名')).toHaveValue(model)
    await expect(form.getByLabel('对外模型名')).toHaveValue(/^exp\//)
    await expect(form.getByLabel('API 密钥')).toHaveValue('')
    await expect(form.getByRole('combobox', { name: '合规等级' })).toContainText('内部实验')
  }
  await cancel(form)
})

test('手机导航可收合、切换功能和直达入口，页面不横向溢出', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await login(page, 'admin', '/admin/runtime')
  // 前序用例可能已经提交重试，账本行会移动到排队区。先确认首行，再按任务名定位。
  await expect(button(page, '运行历史').first()).toBeInViewport()
  await page.getByLabel('搜索任务').fill('账本')
  await expect(button(row(page, '账本对账'), '运行历史')).toBeInViewport()
  await button(page, '管理工作台目录').click()
  await nav(page, '/admin/approvals')
  await expect(button(page, '管理工作台目录')).toHaveAttribute('aria-expanded', 'false')
  await button(page, '管理工作台目录').click()
  await nav(page, '/admin/departments')
  await page.getByRole('link', { name: '管理工作台' }).click()
  await expect(page).toHaveURL('/admin/overview')
  for (const path of ['/admin/customer-orgs', '/admin/price-books', '/admin/runtime', '/models', '/about/licenses']) {
    await page.goto(path)
    await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible()
    if (path === '/about/licenses') await expect(page.locator('summary').first()).toBeVisible()
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  }
})

test('只读核对账本恢复报告',async({page})=>{
  await login(page,'admin','/admin/runtime')
  await page.locator('summary').filter({hasText:'账本恢复演练'}).click()
  await button(page,'重读演练报告').click()
  await expect(page.getByText(/恢复前 2 笔.*恢复后 1 笔.*差额 0/)).toBeVisible()
})
