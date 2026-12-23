// Browser-only writes. Run against a local durable portal with a real proxy and local weights.
// Do not save browser storage, traces, typed secrets or raw model responses.
import { recordClick } from './record-click.mjs'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { chromium, expect } from '@playwright/test'
import { readFile } from 'node:fs/promises'

const port = Number(process.env.E2E_PORT)
const baseURL = 'http://localhost:' + port
const alias = process.env.TEST_PROXY_ALIAS,
  channel = process.env.TEST_PROXY_CHANNEL
if (!port || !alias || !channel || !/^[a-z0-9-]+$/.test(alias + channel)) throw Error('local deployment required')
const stage = process.argv[2]
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' })
const btn = (p, name) => p.getByRole('button', { name, exact: true })
const click = (p, name) => btn(p, name).click()
const row = (p, text) => p.getByRole('row').filter({ hasText: text }).first()
const pages = []
const errors = []
const shot = async (p, name) => {
  if (process.env.PROXY_SHOTS && !(await p.locator('input[type=password]:visible').count()))
    await p.screenshot({ path: process.env.PROXY_SHOTS + '/' + name + '.png' })
}
async function login(user, slug, customer = false) {
  const p = await browser.newPage({ baseURL, viewport: { width: 1500, height: 980 } })
  p.setDefaultTimeout(11000)
  pages.push(p)
  p.on('console', recordClick)
  p.on('pageerror', (e) => errors.push(e.name))
  p.on('response', (r) => {
    if (r.status() >= 400 && r.url().startsWith(baseURL + '/api/'))
      console.log(
        'HTTP',
        r.status(),
        r.request().method(),
        new URL(r.url()).pathname.split('/').slice(2, 5).join('/')
      )
  })
  await p.goto('/admin/' + slug)
  await click(p, customer ? '登录 / 注册' : '员工登录')
  await p.getByLabel('用户名').fill(user)
  await click(p, '登录')
  await p.waitForURL('/admin/' + slug)
  return p
}
async function modal(p, scope, label, title = label) {
  await click(scope, label)
  const dlg = p.getByRole('dialog', { name: title, exact: true })
  await expect(dlg).toBeVisible()
  return dlg
}
async function send(p, scope, label) {
  const [response] = await Promise.all([
    // Publication waits for both durable approval and gateway synchronization.
    // A timeout must not cause a second submission of a committed mutation.
    p.waitForResponse(
      (r) =>
        r.url().startsWith(baseURL + '/api/') && ['PATCH', 'POST', 'PUT', 'DELETE'].includes(r.request().method()),
      { timeout: 45000 }
    ),
    click(scope, label)
  ])
  if (!response.ok()) throw Error(label + ' HTTP ' + response.status())
  return response
}
async function submit(p, d, action = '提交', note = '') {
  if (note) await d.locator('textarea').last().fill(note)
  const r = await send(p, d, action)
  await expect(d).toBeHidden()
  return r
}
async function create() {
  const p = await login('admin', 'channels')
  const d = await modal(p, p, '新建渠道')
  if (process.env.TEST_PROXY_LISTENER) await d.getByLabel('已核验的推理节点').selectOption(process.env.TEST_PROXY_LISTENER)
  await click(d, '使用自托管地址')
  if (process.env.TEST_PROXY_KIND==='rerank') await d.getByLabel('单次文档数上限').fill('15')
  await d.getByLabel('名称', { exact: true }).fill(channel)
  await d.getByLabel('对外模型名').fill(alias)
  await expect(d.getByLabel('上游模型名')).not.toHaveValue('')
  await submit(p, d, '创建')
  await expect(row(p, channel)).toBeVisible()
  console.log('PASS create channel with discovered inference endpoint')
}
async function pricing() {
  const p = await login('admin', 'price-books')
  const book = await modal(p, p, '提交新版本', '提交价目表新版本')
  const note = '实机定价-' + channel
  await book.getByLabel('原因').fill(note)
  if (!process.env.TEST_PROXY_EXTRA_SUPPLY) {
    await book.getByText(/模型基准成本与售价倍率/).click()
    await click(book, '添加模型定价')
    const sale = book.getByLabel('模型标识').last().locator('xpath=ancestor::details[1]')
    await book.getByLabel('模型标识').last().fill(alias)
    if (process.env.TEST_PROXY_MEMBERS || process.env.TEST_PROXY_KIND==='rerank') await sale.getByLabel('按次费用').last().fill('0.01')
    await sale.getByLabel('输入单价', { exact: true }).last().fill((process.env.TEST_PROXY_MEMBERS || process.env.TEST_PROXY_KIND==='rerank') ? '0' : '2')
    await sale.getByLabel('输出单价', { exact: true }).last().fill((process.env.TEST_PROXY_MEMBERS || process.env.TEST_PROXY_KIND==='rerank') ? '0' : '8')
  }
  await book.getByText(/渠道采购成本（/).click()
  await click(book, '添加采购成本')
  const purchase = book.getByLabel('渠道标识').last().locator('xpath=ancestor::details[1]')
  await book.getByLabel('渠道标识').last().fill(channel)
  await book.getByLabel('对应模型').last().fill(alias)
  if (process.env.TEST_PROXY_KIND==='rerank') await purchase.getByLabel('按次费用').last().fill('0.005')
  await purchase.getByLabel('输入单价', { exact: true }).last().fill(process.env.TEST_PROXY_KIND==='rerank'?'0':process.env.TEST_PROXY_INPUT_COST||'1')
  await purchase.getByLabel('输出单价', { exact: true }).last().fill(process.env.TEST_PROXY_KIND==='rerank'?'0':process.env.TEST_PROXY_OUTPUT_COST||'4')
  await submit(p, book)
  console.log('PASS submit sale and cost')
  await approve()
}
async function approve() {
  const p = await login('finance', 'approvals')
  const target = row(p, '实机定价-' + channel)
  await expect(target).toContainText('待处理')
  const r = await submit(p, await modal(p, target, '批准'), '提交', '验收本机推理计价')
  expect((await r.json()).status).toBe('applied')
  await expect(target).toHaveCount(0)
  console.log('PASS independent pricing approval')
}
async function bind() {
  const p = await login('admin', 'channels')
  const d = await modal(p, row(p, channel), '模型发布')
  const action = async (name) => {
    const r = await send(p, d, name)
    await expect(d.getByText('正在处理…')).toHaveCount(0)
    return r
  }
  if (stage === 'bind') {
    await d.getByLabel('新连接名称').fill(channel)
    const secret = (await readFile(process.env.TEST_PROXY_KEY_FILE, 'utf8')).trim()
    await d.getByLabel('供应商密钥').fill(secret)
    const res = await action('登记连接')
    if ((await res.text()).includes(secret)) throw Error('credential leaked')
    console.log('PASS register encrypted provider connection')
    await d.getByLabel('新配额池名称').fill(channel)
    await action('按上方总量建池')
  }
  if (stage==='rebind'){
    await d.getByText('修正试跑契约').click()
    await d.getByLabel('新契约名').fill('bundle-'+channel)
    await d.getByLabel('修正计费单位').selectOption('request')
    await action('确认修正契约')
  }
  if (stage==='bind') {
    if(process.env.TEST_PROXY_MEMBERS){
      await d.getByLabel('契约名').fill('bundle-'+channel)
      await d.getByRole('combobox',{name:/计费单位/}).click()
      await p.getByRole('option',{name:'含按次费用'}).click()
    }
    await action('分配并绑定渠道')
    console.log('PASS pool and binding')
  }
  if (stage === 'rotate') {
    const secret = (await readFile(process.env.TEST_PROXY_KEY_FILE, 'utf8')).trim()
    if (!secret) throw Error('missing replacement credential')
    await d.getByLabel('新密钥', { exact: true }).fill(secret)
    const res = await action('轮换共享密钥')
    if ((await res.text()).includes(secret)) throw Error('credential leaked')
    console.log('PASS rotate shared credential')
  }
  if (stage === 'sync') await action('重新下发')
  await expect(d).toContainText('回读一致')
  const version = await d.getByLabel('候选上游版本').inputValue()
  if (!version) throw Error('missing upstream version')
  const r = await action('受控试跑')
  const data = await r.json()
  if (!data.ok || data.simulated || !data.artifact_digest || data.estimated_micros == null)
    throw Error('no real trial evidence: ' + (data.summary || ''))
  console.log('PASS live tool call with metering and artifact receipt', data.estimated_micros)
  await action('回读网关')
  await expect(d).toContainText('回读一致')
}
async function check() {
  const p = await login('admin', 'gateway')
  await expect(p.getByRole('region', { name: '部署核对' })).toContainText(channel)
  await shot(p, 'gateway')
  console.log('PASS deployment listed')
}
async function retire() {
  if (port === 8890) throw Error('isolated check only')
  const p = await login('ops', 'catalog')
  await p.getByLabel('筛选模型').fill(alias)
  await click(row(p, alias), '配置上架')
  await p.getByRole('button', { name: /发布范围/ }).click()
  await p.getByLabel('存量迁移方案').fill('隔离验收结束，保留历史账单')
  await submit(p, await modal(p, p, '下架商品'), '提交', '验证客户可见范围')
  await click(p, '返回目录')
  await expect(row(p, alias)).toContainText('已下架')
  console.log('PASS retired through portal')
}
async function product() {
  const p = await login('ops', 'catalog')
  await p.getByLabel('筛选模型').fill(alias)
  await click(row(p, alias), '配置上架')
  if (process.env.TEST_PROXY_MEMBERS) {
    await p.getByLabel('组合模型', {exact:true}).check()
    await p.getByLabel('组合方式').selectOption('pipeline')
    for(const name of process.env.TEST_PROXY_MEMBERS.split(',')) await p.getByLabel(name,{exact:true}).check()
  }
  await p.getByLabel('展示名称').fill(process.env.TEST_PROXY_MEMBERS?'协同生成':process.env.TEST_PROXY_KIND==='rerank'?'中文语义重排':process.env.TEST_PROXY_KIND==='transcription'?'语音转写':process.env.TEST_PROXY_KIND==='image_generation'?'本机图像生成':'本机轻量对话')
  await p.getByLabel('厂商').fill('自托管')
  await p.getByLabel('发布版本').fill('local-v1')
  await p.getByLabel('使用场景与限制').fill('本机推理及计费演示。仅供本机登录的测试组织使用。')
  await p.getByRole('button', { name: /供给与售价/ }).click()
  await expect(p.getByText(process.env.TEST_PROXY_KIND ? /权重核对及真实试跑通过|试跑与回读通过/ : /权重核对及真实试跑通过/).first()).toBeVisible()
  await p.getByLabel('授权凭据编号').fill('local-weights-' + channel)
  await p.getByRole('button', { name: /发布范围/ }).click()
  await p.getByLabel('展示范围').selectOption('customers')
  await p.getByLabel('本次变更').fill('首次连接本机推理服务')
  await p.getByLabel('客户公告').fill('本机模型与实际代理联调，仅限登录后在本地调用。')
  await click(p, '检查配置')
  if(process.env.TEST_PROXY_MEMBERS){
    await p.locator('li.warn').or(p.getByText('配置通过检查',{exact:false})).first().waitFor()
    const issues = await p.locator('li.warn').allTextContents()
    if(issues.length) throw Error(issues.join(' / '))
  }
  await expect(p.getByText('配置通过检查', { exact: false })).toBeVisible()
  await submit(p, await modal(p, p, '提交复核'), '提交', '本机模型上架验证')
  console.log('PASS local-only listing submission')
  await publish()
}
async function publish() {
  const p = await login('admin2', 'catalog')
  await p.getByLabel('筛选模型').fill(alias)
  await click(row(p, alias), '查看复核')
  await submit(p, await modal(p, p, '复核发布'), '提交', '核对权重、试跑及受众')
  console.log('PASS listing approved by second operator')
  await shot(p, 'catalog')
}

async function onboard() {
  if (port === 8890) throw Error('Only isolated onboarding')
  const p = await login('compliance', 'compliance')
  const start = btn(p, '开放开户')
  await expect(start).toBeVisible()
  let n = 0
  while ((await btn(p, '签核').count()) && n < 40) {
    const count = await btn(p, '签核').count()
    await btn(p, '签核').first().click()
    const d = p.getByRole('dialog', { name: '签核', exact: true })
    await d.getByLabel('凭据').fill('isolated-ui-' + ++n)
    const number = d.locator('label').filter({ hasText: '数值' }).locator('input:visible')
    if (await number.count()) {
      await number.fill('6')
      await number.blur()
    }
    await submit(p, d, '提交', '仅限隔离本机功能验证，无生产效力')
    await expect(btn(p, '签核')).toHaveCount(count - 1)
  }
  await submit(p, await modal(p, p, '开放开户'), '提交', '仅开放本机测试')
  await expect(p.getByText('已开放客户开户')).toBeVisible()
  console.log('PASS isolated onboarding controls', n)
}

const account = port === 8890 ? 'demo' : process.env.TEST_PROXY_USER || 'local-client'
const org = '验收组织-' + alias
async function customer() {
  if (port === 8890) throw Error('isolated only')
  const p = await login(account, 'my/overview', true)
  await p.getByLabel('组织名称（与实名主体一致）').fill(org)
  await p.getByLabel('你的称呼').fill('演示操作员')
  await click(p, '注册')
  await expect(p.getByText('待开户').first()).toBeVisible()
  await p.goto('/admin/my/kyc')
  await p.getByLabel('姓名').fill('测试用户')
  const digits = '11010519900101' + String(100 + Math.floor(Math.random() * 899))
  const index = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2].reduce(
    (a, v, i) => a + v * Number(digits[i]),
    0
  )
  await p.getByLabel('身份证号').fill(digits + '10X98765432'[index % 11])
  await click(p, '提交')
  await expect(p.getByText('已实名')).toBeVisible()
  console.log('PASS registration and sandbox identity')
  await activate()
}
async function activate() {
  if (port === 8890) throw Error('isolated only')
  const p = await login('ops', 'customer-orgs')
  await click(row(p, org), '管理')
  await submit(p, await modal(p, p, '开户'), '开户')
  await expect(btn(p, '冻结')).toBeVisible()
  console.log('PASS new organization and gateway team')
}
async function pay() {
  if (port === 8890) throw Error('isolated only')
  const p = await login(account, 'my/billing', true)
  await p.getByLabel('充值金额').fill('10')
  await click(p, '去支付')
  const order = row(p, '沙箱（测试）')
  await expect(order).toContainText('待支付')
  await click(order, '模拟支付')
  await expect(order).toContainText('已入账')
  console.log('PASS sandbox recharge credited')
}

async function play() {
  const p = await login(account, 'my/tokens', true)
  const tokenName = 'proxy-' + Date.now()
  await p.getByLabel('名称', { exact: true }).fill(tokenName)
  await click(p, '签发')
  const issued = p.getByRole('dialog', { name: '令牌已签发' })
  await expect(issued).toBeVisible()
  const key = (await issued.locator('code').textContent())?.trim()
  if (!key?.startsWith('sk-')) throw Error('missing gateway key')
  await issued.press('Escape')
  await expect(issued).toBeHidden()
  console.log('PASS virtual key issued')
  try {
    await expect
      .poll(
        async () => {
          const list = await p.request.get('/v1/models', { headers: { Authorization: 'Bearer ' + key } })
          if (!list.ok()) return null
          const names = (await list.json()).data.map((x) => x.id)
          if (names.some((name) => name.startsWith('exp/'))) throw Error('employee name in customer discovery')
          return names.includes(alias)
        },
        { timeout: 15000 }
      )
      .toBe(stage !== 'unlisted')
    console.log('PASS discovery', stage !== 'unlisted')
    if (stage === 'unlisted') {
      if (port === 8890) throw Error('isolated checks only')
      const headers = { Authorization: 'Bearer ' + key }
      const r = await p.request.post('/v1/chat/completions', {
        headers,
        data: { model: alias, max_tokens: 8, messages: [{ role: 'user', content: 'Return 2' }] }
      })
      console.log('HTTP unpublished', r.status())
      expect(r.status()).toBe(404)
      return
    }
    await p.goto('/admin/my/overview')
    const guide = p.getByRole('region', { name: '开发者工具' })
    await guide
      .getByRole('button', { name: /Playground/ })
      .first()
      .click()
    if (process.env.TEST_PROXY_KIND) {
      const rank = process.env.TEST_PROXY_KIND === 'rerank'
      const image = process.env.TEST_PROXY_KIND === 'image_generation'
      if (!rank && !image && process.env.TEST_PROXY_KIND !== 'transcription') throw Error('unsupported media test')
      await guide.getByLabel('测试接口').selectOption({label:'检索、图片与语音'})
      const media = guide.getByRole('form', {name:'非对话模型测试'})
      await media.getByLabel('测试模型').selectOption(alias)
      const run = btn(media,'运行测试')
      await expect(run).toBeDisabled()
      if (rank) {
        await media.getByLabel('检索问题').fill('城市天气预报')
        await media.getByLabel('候选文档').fill('地铁时刻表\n城市天气预报\n春季花卉种植')
      } else if (image) {
        await media.getByLabel('图片描述').fill('A tiny blue boat sailing on a sunny lake, watercolor')
      } else {
        await media.getByLabel('音频文件').setInputFiles(process.env.TEST_SPEECH_FILE)
      }
      const credential = media.getByLabel('本次调用令牌')
      await credential.fill(key)
      await media.getByRole('checkbox',{name:/我确认发送/}).click()
      const [answer] = await Promise.all([
        p.waitForResponse(r=>r.url().endsWith(rank?'/v1/rerank':image?'/v1/images/generations':'/v1/audio/transcriptions') && r.request().method()==='POST'),
        run.click()
      ])
      await expect(credential).toHaveValue('')
      if (answer.status() !== 200) {
        const failure = (await answer.json().catch(() => null))?.error
        const code = failure?.code ?? failure?.type
        const categories = (failure?.message || '').match(/限额|预算|额度|过期|不存在|并发|限制|失败|队列|[Ff]allback|[Rr]ate|[Ll]imit|[Rr]outer|[Dd]eployment|cooldown|[Mm]odel|quota|policy|[Tt]eam|[Kk]ey|available|healthy/g)
        if (categories) console.log('media error type', categories.slice(0, 10).join(' '))
        throw Error('media status ' + answer.status() + (/^[a-z0-9_]{1,48}$/i.test(code ?? '') ? ' ' + code : ''))
      }
      await expect(media).toContainText(rank?'已重排 3 篇文档':image?'已生成 1 张图片':'已转写')
      if (rank) await expect(media.getByRole('listitem').first()).toContainText('城市天气预报')
      else if (image) {
        const preview = media.locator('img')
        await expect(preview).toBeVisible()
        await expect.poll(()=>preview.evaluate(img=>img.naturalWidth)).toBe(512)
      }
      else await expect(media).toContainText(/hello|world|one|test/i)
      if ((await media.innerText()).includes(key)) throw Error('unexpected credential')
      console.log('PASS real media',alias,answer.headers()['x-request-id'])
      if(process.env.PROXY_SHOTS) {
        await media.evaluate(node=>node.scrollIntoView({block:'center'}))
        await p.waitForTimeout(300)
        await media.screenshot({path:process.env.PROXY_SHOTS+'/'+alias+'.png'})
        await p.setViewportSize({width:390,height:844})
        await expect.poll(()=>p.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
        await p.setViewportSize({width:390,height:1280})
        await media.evaluate(node=>node.scrollIntoView({block:'center'}))
        await p.waitForTimeout(300)
        await media.screenshot({path:process.env.PROXY_SHOTS+'/'+alias+'-mobile.png'})
      }
      await media.getByRole('link',{name:'查看调用明细'}).click()
      const receipt = answer.headers()['x-litellm-call-id']
      if (!receipt) throw Error('missing call id')
      await expect(p.getByText(receipt,{exact:false}).first()).toBeVisible()
      const line = row(p,alias)
      await expect(line).toBeVisible({timeout:18000})
      if (rank || image) {
        await expect(line).toContainText(rank ? '1 次' : '1 张')
      } else {
        const sample = spawnSync('python', [
          '-c',
          'import sys,wave; f=wave.open(sys.argv[1]); print(f.getnframes(), f.getframerate())',
          process.env.TEST_SPEECH_FILE
        ], { encoding: 'utf8', timeout: 5000 })
        expect(sample.status).toBe(0)
        const [frames, rate] = sample.stdout.trim().split(' ').map(Number)
        const seconds = Math.ceil(frames / rate)
        expect(seconds).toBeGreaterThan(0)
        expect(answer.headers()['x-shuheng-usage-quantity']).toBe(String(seconds))
        await expect(line).toContainText(seconds + ' 秒')
        console.log('PASS measured audio', frames, rate, seconds)
      }
      console.log('PASS scoped receipt',receipt)
      return
    }
    await guide.getByLabel('对话模型').selectOption(alias)
    await guide.getByLabel('最大输出 Token').fill('40')
    await guide.getByLabel('温度').fill('0')
    await guide.getByLabel('提问').fill('What is two plus three? Answer with a number.')
    await guide.getByLabel('本次调用令牌').fill(key)
    await guide.getByRole('checkbox', { name: /我确认发送/ }).click()
    const [result] = await Promise.all([
      p.waitForResponse((r) => r.url().endsWith('/v1/chat/completions'), { timeout: 35000 }),
      click(guide, '运行测试')
    ])
    console.log('HTTP', result.status())
    if (!result.ok() || result.headers()['x-gateway-simulated']) throw Error('expected real inference')
    await expect(guide).toContainText('首调成功', { timeout: 25000 })
    await expect(guide.getByLabel('本次调用令牌')).toHaveValue('')
    const id = result.headers()['x-request-id'] || result.headers()['x-litellm-call-id']
    if (!id || !/^[a-zA-Z0-9:_-]{6,100}$/.test(id)) throw Error('missing request identifier')
    console.log('PASS actual stream', id)
    const measured = guide.getByText(/返回用量.*输入 [1-9]\d* \/ 输出 [1-9]\d* Token/)
    await expect(measured.first()).toBeVisible()
    console.log('PASS upstream usage', await measured.first().innerText())
    const messages = await p.request.post('/v1/messages', {
      headers: { 'x-api-key': key, 'anthropic-version': '2023-06-01' },
      data: { model: alias, max_tokens: 32, messages: [{ role: 'user', content: 'Reply with the number five.' }] }
    })
    console.log('Messages HTTP', messages.status())
    if (!messages.ok()) throw Error('messages protocol failed')
    const counts = (await messages.json()).usage
    if (!counts?.input_tokens || !counts?.output_tokens) throw Error('missing protocol usage')
    console.log('PASS Messages usage', counts.input_tokens, counts.output_tokens)
    const resp = await p.request.post('/v1/chat/completions', {
      headers: { Authorization: 'Bearer ' + key },
      data: { model: 'exp/restricted', messages: [{ role: 'user', content: 'test' }] }
    })
    expect(resp.status()).toBe(403)
    console.log('PASS employee models unavailable', resp.status())
    if (stage === 'observe') {
      const monitor = await login('admin', 'lens')
      const me = monitor.waitForRequest((r) => r.url() === baseURL + '/api/v1/me' && !!r.headers().authorization)
      await monitor.reload()
      const operator = (await me).headers().authorization
      const script = fileURLToPath(new URL('../../../tools/e2e/trace_client.py', import.meta.url))
      const result = spawnSync('python', [script, String(port), alias], {
        input: operator + '\n' + key + '\n',
        encoding: 'utf8',
        timeout: 65000,
        env: { PATH: process.env.PATH, HOME: process.env.HOME, NO_PROXY: 'localhost,127.0.0.1' }
      })
      if (result.status !== 0)
        throw Error(
          'OTLP verification failed ' +
            (result.stderr || '')
              .split('\n')
              .filter((v) => /^(AssertionError|KeyError|httpx\.|ModuleNotFoundError|TypeError|ValueError)/.test(v))
              .map((v) => v.split(':')[0])
              .join(',')
        )
      const trace = result.stdout.trim()
      expect(trace).toMatch(/^[a-f0-9]{32}$/)
      await monitor.goto('/admin/lens?trace=' + trace)
      await expect(monitor.locator('button.step')).toHaveCount(1)
      await expect(monitor.locator('body')).toContainText(alias)
      console.log('PASS OTel exporter, Lens timeline and token readback', trace)
    }
    await p.goto('/admin/my/usage')
    await expect(p.getByText(alias, { exact: false }).first()).toBeVisible({ timeout: 12000 })
    await shot(p, 'usage')
  } finally {
    await p.goto('/admin/my/tokens')
    await click(row(p, tokenName), '吊销')
    const revoked = p.waitForResponse(
      r => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith('/revoke'),
      { timeout: 45000 }
    )
    await btn(p, '吊销').last().click()
    expect((await revoked).ok()).toBe(true)
    await expect(btn(row(p, tokenName), '吊销')).toHaveCount(0, { timeout: 15000 })
    console.log('PASS test token revoked')
  }
}

async function routing() {
  const p = await login('admin', 'channels')
  const line = row(p, channel)
  const d = await modal(p, line, '路由设置')
  await expect(d.getByLabel('上游模型名')).toHaveCount(0)
  const numbers = d.locator('input').filter({ visible: true })
  const current = Number(await numbers.first().inputValue())
  const weight = current === 3 ? 5 : 3
  await numbers.first().fill(String(weight))
  await numbers.nth(1).fill('0')
  const changed = await submit(p, d, '提交', '复核同级流量分配和下发结果')
  const updated = await changed.json()
  if (updated.weight !== weight || updated.priority !== 0 || updated.projection_error)
    throw Error('deployment mismatch')
  await p.reload()
  const panel = await modal(p, row(p, channel), '模型发布')
  const verify = await send(p, panel, '回读网关')
  if (Object.keys((await verify.json()).failures).length) throw Error('routing was not applied')
  await expect(panel).toContainText('回读一致')
  console.log('PASS verified weight and priority', weight, 0)
  await shot(p, 'route')
}
async function capacity() {
  const p = await login('admin', 'channels')
  await click(row(p, channel), '渠道预案')
  const panel = p.getByRole('region', { name: '渠道预案与工单' })
  await panel.getByText('供应商余量、报价与准入').click()
  await expect(btn(panel, '录入本地样本')).toHaveCount(0)
  const d = await modal(p, panel, '立即同步余量')
  await submit(p, d, '提交', '核对推理服务的实际并发和队列')
  const result = panel.getByText(/并发 [0-9]+ · 排队 [0-9]+/)
  await expect(result).toBeVisible()
  await expect(panel).not.toContainText('采集失败')
  console.log('PASS metrics', (await result.innerText()).match(/并发 [0-9]+ · 排队 [0-9]+/)[0])
  await shot(p, 'capacity')
}
async function run() {
  const actions = {
    retire,
    unlisted: play,
    observe: play,
    capacity,
    routing,
    play,
    customer,
    activate,
    pay,
    publish,
    onboard,
    product,
    create,
    pricing,
    approve,
    bind,
    rebind: bind,
    rotate: bind,
    sync: bind,
    trial: bind,
    check
  }
  if (!Object.hasOwn(actions, stage)) throw Error('unknown stage')
  await actions[stage]()
  if (errors.length) throw Error('page errors: ' + errors.join(','))
}
try {
  await run()
} catch (e) {
  console.error('FAIL', stage, e.message.split('\n').slice(0, 2).join(' ').slice(0, 145))
  console.error(
    e.stack
      .split('\n')
      .filter((x) => x.includes('real-proxy.mjs:'))
      .map((x) => x.split('real-proxy.mjs:')[1])
      .join(',')
  )
  for (const p of pages) {
    const alerts = await p.locator('[role="alert"]:visible').allTextContents()
    for (const a of alerts) if (!/sk-|Bearer|[a-z0-9]{30}/i.test(a)) console.error(a.slice(0, 105))
  }
  process.exitCode = 1
} finally {
  await browser.close()
}
