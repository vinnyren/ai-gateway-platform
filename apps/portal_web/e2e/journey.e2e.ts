/**
 * 客户自助旅程：注册 → 实名 → 平台开户 → 充值 → 签发令牌（有效期）→ 来源 IP 白名单 → 调用 → 调用明细与余额
 * → 令牌限额 → 申请退款
 * → 平台冻结 → 客户收到站内信（充值到账、冻结）→ 管理员自设余额提醒阈值。
 *
 * 平台侧前提（合规确认单、开户开关、价目表、模型上架）由测试台通过真实接口预置；
 * 价目：e2e-chat 成本 2 / 8 元每百万 token，加价 1.5 倍 → 售价 3 / 12 元每百万 token。
 */
import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

// 每次运行唯一：本地可复用同一个测试台（reuseExistingServer），证件号与组织名不能重复
const RUN = Date.now().toString(36)
const ORG = `端到端测试科技有限公司-${RUN}`
// 一次调用：1200 输入 token × 3 元 + 300 输出 token × 12 元（每百万 token）= 0.0072 元
const CALL = { prompt_tokens: 1200, completion_tokens: 300 }

async function signIn(page: Page, button: string, username: string): Promise<void> {
  await page.getByRole('button', { name: button }).click()
  await page.getByLabel('用户名').fill(username)
  await page.getByRole('button', { name: '登录' }).click()
}

/** 合法的 18 位居民身份证号（GB 11643 校验位），顺序码随机。 */
function idNumber(): string {
  const pick = (n: number) => Math.floor(Math.random() * n)
  const birth = new Date(Date.UTC(1960 + pick(40), pick(12), 1 + pick(28))).toISOString().slice(0, 10).replaceAll('-', '')
  const body = `110105${birth}${String(pick(1000)).padStart(3, '0')}`
  const weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
  const sum = [...body].reduce((acc, digit, i) => acc + Number(digit) * weights[i], 0)
  return body + '10X98765432'[sum % 11]
}

function nav(page: Page, label: string) {
  return page.getByRole('navigation', { name: '管理工作台' }).getByRole('link', { name: label, exact: true })
}

test('客户从注册到调用计费的完整旅程', async ({ page, browser, request }) => {
  // 1. 客户登录（customer realm）并注册组织
  await page.goto('/admin/my/overview')
  await signIn(page, '登录 / 注册', `customer-${RUN}`)
  await expect(page.getByText('注册客户组织')).toBeVisible()
  await page.getByLabel('组织名称（与实名主体一致）').fill(ORG)
  await page.getByLabel('你的称呼').fill('测试管理员')
  await page.getByRole('button', { name: '注册', exact: true }).click()
  await expect(page.getByText('待开户').first()).toBeVisible()

  // 2. 实名认证（模拟核验，提交即出结果）
  await nav(page, '实名认证').click()
  await page.getByLabel('姓名').fill('张三')
  await page.getByLabel('身份证号').fill(idNumber())
  await page.getByRole('button', { name: '提交', exact: true }).click()
  await expect(page.getByText('已实名')).toBeVisible()

  // 3. 平台运营在运营后台开户（staff realm，另一个浏览器上下文）
  const staff = await browser.newContext()
  const ops = await staff.newPage()
  await ops.goto('/admin/customer-orgs')
  await signIn(ops, '员工登录', 'ops')
  await ops.getByRole('row', { name: new RegExp(ORG) }).getByRole('button', { name: '管理' }).click()
  await ops.getByRole('button', { name: '开户', exact: true }).click()
  const opening = ops.getByRole('dialog', { name: '开户', exact: true })
  const [opened] = await Promise.all([
    ops.waitForResponse(r => r.request().method() === 'POST' && /\/customer-orgs\/[^/]+\/open$/.test(r.url())),
    opening.getByRole('button', { name: '开户', exact: true }).click()
  ])
  expect(opened.ok()).toBeTruthy()
  await expect(opening).toBeHidden()
  await expect(ops.getByRole('button', { name: '冻结', exact: true })).toBeVisible()
  await expect(ops.getByText('开户时间').locator('..').locator('dd')).toHaveText(/\d{4}/)
  await staff.close()

  // 4. 在线充值 100 元（沙箱渠道），在充值记录里模拟付款
  await nav(page, '充值与账单').click()
  await page.getByLabel('充值金额').fill('100')
  await page.getByRole('button', { name: '去支付' }).click()
  const order = page.getByRole('row', { name: /沙箱（测试）/ })
  await expect(order).toContainText('待支付')
  await order.getByRole('button', { name: '模拟支付' }).click()
  await expect(order).toContainText('已入账')
  // 单日充值上限（平台默认 20 万元）与今日累计
  await expect(page.getByText('单日充值上限 ¥200,000.00，今日已充值 ¥100.00。')).toBeVisible()

  // 5. 签发令牌，记下只显示一次的明文
  await nav(page, '令牌').click()
  await page.getByLabel('名称').fill('生产环境')
  await page.getByRole('combobox', { name: '有效期' }).click()
  await page.getByRole('option', { name: '90 天' }).click()
  await page.getByRole('button', { name: '签发', exact: true }).click()
  const issued = page.getByRole('dialog', { name: '令牌已签发' })
  const apiKey = (await issued.locator('code').textContent())?.trim() ?? ''
  expect(apiKey).toMatch(/^sk-/)
  await issued.press('Escape')
  await expect(issued).toBeHidden()
  const tokenRow = page.getByRole('row', { name: /生产环境/ })
  await expect(tokenRow).toBeVisible()
  await expect(tokenRow).toContainText('不限')
  await expect(tokenRow).not.toContainText('长期') // 有效期至 90 天后

  // 5b. 来源 IP 白名单：只放行文档网段时，本机调用在预扣之前就被网关拒绝（403）
  async function setCidrs(text: string): Promise<void> {
    await tokenRow.getByRole('button', { name: 'IP 白名单' }).click()
    const dialog = page.getByRole('dialog', { name: 'IP 白名单：生产环境' })
    await dialog.getByLabel('IP 或网段').fill(text)
    await dialog.getByRole('button', { name: '保存', exact: true }).click()
    await expect(dialog).toBeHidden()
  }
  await setCidrs('192.0.2.0/24')
  await expect(tokenRow).toContainText('192.0.2.0/24')
  const blocked = await request.post('/e2e/call', { data: { api_key: apiKey, model: 'e2e-chat', ...CALL } })
  expect(blocked.status()).toBe(403)
  expect(await blocked.text()).toContain('ip_not_allowed')
  // 放行本机（测试台可能经 IPv4 或 IPv6 回环访问）
  await setCidrs('127.0.0.0/8\n::1')
  await expect(tokenRow).toContainText('127.0.0.0/8、::1/128')

  // 6. 用令牌经网关调用：开户与余额由 worker 下发到 Valkey 后预扣才会通过
  await expect
    .poll(
      async () => (await request.post('/e2e/call', { data: { api_key: apiKey, model: 'e2e-chat', ...CALL } })).status(),
      { timeout: 30_000, intervals: [500] }
    )
    .toBe(200)

  // 7. worker 结算后：调用明细出现这次调用，余额扣掉 0.0072 元
  await nav(page, '调用明细').click()
  await expect(page).toHaveURL(/\/admin\/my\/usage$/)
  const record = page.getByRole('row', { name: /e2e-chat/ })
  await expect(async () => {
    await page.reload()
    await expect(record).toBeVisible({ timeout: 2_000 })
  }).toPass({ timeout: 30_000 })
  await expect(record).toContainText('1,200 / 300')
  await expect(record).toContainText('¥0.0072')
  await expect(record).toContainText('成功')

  await nav(page, '概览').click()
  await expect(page.getByText('¥99.9928').first()).toBeVisible()

  // 7b. 组织管理员设令牌日限额；申请原路退款 10 元（冻结在「退款中」，等财务审核）
  await nav(page, '令牌').click()
  await tokenRow.getByRole('button', { name: '限额' }).click()
  const limitDialog = page.getByRole('dialog', { name: '令牌限额：生产环境' })
  await limitDialog.getByLabel('日限额（元）').fill('50')
  await limitDialog.getByLabel('说明').fill('端到端测试')
  await limitDialog.getByRole('button', { name: '保存', exact: true }).click()
  await expect(limitDialog).toBeHidden()
  await expect(tokenRow).toContainText('日 ¥50.00')

  // 进入账单页时原支付可能晚于退款卡片返回，不能提前默认对公退款。
  let release!: () => void
  const gate = new Promise<void>(resolve => { release=resolve })
  await page.route('**/payment-orders', async route => {
    await gate
    await route.continue()
  }, { times: 1 })
  await nav(page, '充值与账单').click()
  const applyRefund = page.getByRole('button', { name: '申请退款' })
  try {
    await expect(applyRefund).toBeDisabled()
  } finally { release() }
  await applyRefund.click()
  const refundDialog = page.getByRole('dialog', { name: '申请退款' })
  await expect(refundDialog.getByRole('combobox', { name: '退回到哪笔支付' })).toContainText('可退 ¥100.00')
  await refundDialog.getByLabel('退款金额（元）').fill('10')
  await refundDialog.getByLabel('退款原因').fill('端到端测试')
  await refundDialog.getByRole('button', { name: '提交申请' }).click()
  await expect(refundDialog).toBeHidden()
  const refundRow = page.getByRole('row', { name: /原路退回/ })
  await expect(refundRow).toContainText('¥10.00')
  await expect(refundRow).toContainText('待审核')

  // 8. 平台运营冻结组织 → 客户控制台出现未读站内信，管理员的已验证邮箱排上通知邮件
  const staff2 = await browser.newContext()
  const ops2 = await staff2.newPage()
  await ops2.goto('/admin/customer-orgs')
  await signIn(ops2, '员工登录', 'ops')
  await ops2.getByRole('row', { name: new RegExp(ORG) }).getByRole('button', { name: '管理' }).click()
  // 抽屉滑入动画结束、数据加载完再点，否则按钮还在移动
  await expect(ops2.getByText('开户时间')).toBeVisible()
  const freezeButton = ops2.getByRole('button', { name: '冻结', exact: true })
  const freeze = ops2.getByRole('dialog', { name: '冻结', exact: true })
  await expect(async () => {
    await freezeButton.click()
    await expect(freeze).toBeVisible({ timeout: 1_000 })
  }).toPass({ timeout: 10_000 })
  await freeze.getByLabel('冻结说明').fill('端到端测试')
  await freeze.getByRole('button', { name: '提交', exact: true }).click()
  await expect(freeze).toBeHidden()
  await ops2.goto('/admin/sms')
  await ops2.getByRole('tab', { name: '通知邮件' }).click()
  await expect(ops2.getByRole('row', { name: /frozen/ }).first()).toBeVisible()
  await staff2.close()

  await page.reload()
  await expect(page.getByText('组织因内容安全违规被冻结').first()).toBeVisible()
  // 充值到账与冻结各一条
  await expect(page.getByLabel('2 条未读')).toBeVisible()
  // 带未读角标时链接名是「通知 2 条未读」
  await page.getByRole('navigation', { name: '管理工作台' }).getByRole('link', { name: /^通知/ }).click()
  await expect(page).toHaveURL(/\/admin\/my\/notifications$/)
  const item = page.getByRole('list', { name: '通知列表' }).getByRole('listitem').first()
  await expect(item).toContainText('组织已被冻结')
  await expect(item).toContainText('未读')
  await expect(page.getByRole('list', { name: '通知列表' })).toContainText('充值 ¥100.00 已到账')
  await expect(page.getByText(`启用邮件投递的通知会发给 customer-${RUN}@e2e.invalid。`)).toBeVisible()
  await page.getByRole('button', { name: '全部标为已读' }).click()
  await expect(item).not.toContainText('未读')
  await expect(page.getByLabel('2 条未读')).toBeHidden()

  // 9. 组织管理员自设余额不足提醒阈值
  await expect(page.getByTestId('alert-summary')).toContainText('可用余额低于 ¥10.00 时提醒')
  await page.getByRole('combobox', { name: '余额不足提醒' }).click()
  await page.getByRole('option', { name: '自定义' }).click()
  await page.getByLabel('提醒阈值').fill('500')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByTestId('alert-summary')).toContainText('可用余额低于 ¥500.00 时提醒')
})
