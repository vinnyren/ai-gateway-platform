// Real-time DEV-05 run. No Playwright trace, browser profile, raw headers or prompts in evidence.
import { chromium } from '@playwright/test'
import { strict as assert } from 'node:assert'
import { randomUUID } from 'node:crypto'
import { existsSync, lstatSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const hour = 3600000
const iso = (time) => new Date(time).toISOString()
const btn = (scope, name) => scope.getByRole('button', { name, exact: true })
const row = (page, alias) => page.getByRole('row').filter({ hasText: alias })

export function schedule(end, duration) {
  const marks = [{ name: '开始', at: end - duration }]
  for (let i = 1; i * hour < duration; ++i)
    marks.push({ name: '第 ' + i + ' 小时', at: end - duration + i * hour })
  return marks.concat([
    { name: '到期前 20 秒', at: end - 20000 },
    { name: '到期前 3 秒', at: end - 3000 },
    { name: '到期检查', at: end, expired: true },
    { name: '到期后复查', at: end + 10000, expired: true },
  ])
}

export function valid(mark, sample, end) {
  const nodes = sample.filter(r => r.key === '旧')
  const replacements = sample.filter(r => r.key === '新')
  const success = r => r.status === 200 && r.tokens > 0 && r.receipt
  const both = rows => [1, 2].every(n => rows.some(r => r.node === n))
  if (!both(nodes) || !both(replacements) || !replacements.every(success)) return false
  if (sample.some(r => r.start < mark.at || r.start - mark.at > 30000)) return false
  if (!mark.expired) return nodes.every(success) && sample.every(r => r.finish < end)
  return [1, 2].every(n => {
    const tries = nodes.filter(r => r.node === n)
    const denied = tries.find(r => r.status === 401)
    return denied && tries.every(r => [200,401].includes(r.status)) &&
      (mark.at !== end || denied.finish - end <= 5000)
  })
}

async function portal(config, action) {
  const browser = await chromium.launch({ channel: 'chrome' })
  try {
    const p = await browser.newPage({ baseURL: config.portal })
    p.setDefaultTimeout(15000)
    await p.goto('/admin/my/tokens')
    await btn(p, '登录 / 注册').click()
    await p.getByLabel('用户名').fill(config.account)
    await btn(p, '登录').click()
    await p.waitForURL('/admin/my/tokens')
    await btn(p, '签发').waitFor()
    return await action(p)
  } finally {
    await browser.close()
  }
}

async function issue(c) {
  return portal(c, async p => {
    await p.getByLabel('名称', { exact: true }).fill(c.old)
    await btn(p, '签发').click()
    const issued = p.getByRole('dialog', { name: '令牌已签发' })
    const previous = (await issued.locator('code').innerText()).trim()
    await issued.press('Escape')
    await btn(row(p, c.old), '监测与应急').click()
    const info = p.getByRole('dialog', { name: '监测与应急 · ' + c.old })
    await btn(info,'双钥轮换').click()
    const form = p.getByRole('dialog', { name: '双钥轮换', exact: true })
    await form.getByLabel('替换令牌名称').fill(c.next)
    if (c.duration === 60000) {
      await form.getByLabel('宽限单位').selectOption({label:'分钟'})
      await form.getByLabel('宽限期（1 至 59 分钟）').fill('1')
    } else {
      await form.getByLabel('宽限期（1 至 168 小时）').fill('24')
    }
    const list = p.waitForResponse(r => r.request().method() === 'GET' &&
      new URL(r.url()).pathname.endsWith('/tokens') && r.ok())
    const before = Date.now()
    await btn(form,'签发替换令牌').click()
    const tokens = await (await list).json()
    const end = Date.parse(tokens.find(t => t.alias === c.old)?.expires_at)
    assert(end >= before + c.duration - 1000 && end <= Date.now() + c.duration + 1000)
    const replacement = (await info.locator('code').innerText()).trim()
    assert(previous.startsWith('sk-') && replacement.startsWith('sk-') && replacement !== previous)
    await btn(info, '已安全保存').click()
    return { previous, replacement, end }
  })
}

async function retire(c) {
  await portal(c, async p => {
    for (const alias of [c.next, c.old]) {
      const item = row(p, alias)
      await item.waitFor()
      const revoke = btn(item, '吊销')
      if (await revoke.count()) {
        await revoke.click()
        await btn(p,'吊销').last().click()
        await revoke.waitFor({state:'hidden'})
      }
    }
  })
}

async function measure(c, keys, mark) {
  const sample = []
  async function call(i, old) {
    const r = { node: i + 1, key: old ? '旧' : '新', start: Date.now(), status: 0 }
    try {
      const res = await fetch(c.gateways[i] + '/v1/chat/completions', {
        method: 'POST', redirect: 'error', signal: AbortSignal.timeout(8000),
        headers: { Authorization: 'Bearer ' + (old ? keys.previous : keys.replacement),
          'Content-Type':'application/json' },
        body: JSON.stringify({model:c.model, max_tokens:3, temperature:0,
          messages:[{ role:'user',content:'Reply ok ' + randomUUID().slice(0,8) }]})
      })
      r.status = res.status
      if (res.ok && !res.headers.has('x-gateway-simulated')) {
        const receipt = res.headers.get('x-litellm-call-id')
        const tokens = (await res.json()).usage?.total_tokens
        if (/^[a-fA-F0-9-]{24,40}$/.test(receipt) && Number.isSafeInteger(tokens)) {
          r.receipt = receipt
          r.tokens = tokens
        }
      } else await res.body?.cancel()
    } catch {
      r.status = 0
    }
    r.finish = Date.now()
    sample.push(r)
    return r.status
  }
  await Promise.all([0,1].map(async i => {
    let status = await call(i,true)
    while (mark.at === keys.end && status === 200 && Date.now() < keys.end + 4800) {
      await sleep(90)
      status = await call(i,true)
    }
    await call(i,false)
  }))
  return sample
}

function save(file, contents) {
  const tmp = file + '.' + randomUUID()
  writeFileSync(tmp,contents,{mode:0o600,flag:'wx'})
  renameSync(tmp,file)
}

export function checkedConfig(env) {
  const c = { portal: env.TEST_PORTAL, gateways: [env.TEST_FIRST_GATEWAY, env.TEST_SECOND_GATEWAY],
    account:env.TEST_PROXY_USER, model:env.TEST_PROXY_ALIAS,
    duration:env.TEST_ROTATION_MODE === 'minute' ? 60000 : 24*hour }
  assert(['minute','day'].includes(env.TEST_ROTATION_MODE))
  assert(/^http:\/\/localhost:\d{4,5}$/.test(c.portal))
  assert(c.gateways.every(url => /^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(url)))
  const ports = [c.portal,...c.gateways].map(url => Number(new URL(url).port))
  assert(new Set(ports).size === 3 && ports.every(n => n >= 1024 && n !== 8890))
  assert([c.model,c.account].every(s => typeof s === 'string' && /^[a-z0-9-]{3,52}$/.test(s)))
  return c
}

async function main() {
  process.umask(0o077)
  const dir = process.env.TEST_ROTATION_DIR
  const st = lstatSync(dir)
  assert(st.isDirectory() && st.uid === process.getuid() && !(st.mode & 0o077))
  const secret = join(dir,'pair.private')
  const results = join(dir,'samples.json')
  const report = join(dir,'status.md')
  const config = checkedConfig(process.env)
  if (!existsSync(secret)) {
    if (existsSync(results)) {
      assert(JSON.parse(readFileSync(results,'utf8')).retired)
      return
    }
    // Never reissue after a partial start. Keep aliases for administrative cleanup.
    const id = randomUUID().slice(0,12)
    const run = {...config, old:'old-'+id, next:'new-'+id}
    writeFileSync(join(dir,'request.json'),JSON.stringify(run),{mode:0o600,flag:'wx'})
    save(secret, JSON.stringify(await issue(run)))
  }
  const {old,next,...stored} = JSON.parse(readFileSync(join(dir,'request.json'),'utf8'))
  assert.deepEqual(stored,config)
  const run = {...stored,old,next}
  const keys = JSON.parse(readFileSync(secret,'utf8'))
  const end = keys.end
  const marks = schedule(end,run.duration)
  const data = existsSync(results) ? JSON.parse(readFileSync(results,'utf8')) :
    {started:iso(end-run.duration),cutoff:iso(end),total:marks.length,checks:[],retired:false}
  function write() {
    const failures = data.checks.filter(t => !t.pass)
    const next = marks[data.checks.length]
    data.status = data.retired ? (failures.length ? '未通过' : '通过') :
      next ? '观察中' : '等待回收'
    const table = data.checks.map(t => '| ' + [t.name, iso(t.at),
      ...[1,2].map(n => t.sample.filter(r => r.node === n).map(r => r.key + ' ' + r.status).join(' / ') || '缺测'),
      t.pass ? '通过' : '未通过'].join(' | ') + ' |')
    const text = ['# 双入口轮换实测', '', data.status+'，已检查 '+data.checks.length+' / '+data.total+'，异常 '+failures.length+' 次。', '',
      '时间为 UTC。开始 '+data.started+'，旧钥截止 '+data.cutoff+'。',
      next ? '下次计划 '+iso(next.at) : '检查已结束。', '',
      '| 阶段 | 计划时间 | 入口 1 | 入口 2 | 结果 |','| --- | --- | --- | --- | --- |',...table,'',
      '时限从门户返回的实际失效时刻算到两入口各自首次 HTTP 401 响应结束。到期前两把令牌都需成功，到期后替换令牌仍需返回计量及调用号。缺测记为未通过。','']
    save(results, JSON.stringify(data,null,2)+'\n')
    save(report,text.join('\n'))
  }
  write()
  for (const mark of marks.slice(data.checks.length)) {
    while (Date.now() < mark.at) await sleep(Math.min(60000,mark.at-Date.now()))
    const missed = Date.now() - mark.at > 30000
    const sample = missed ? [] : await measure(run,keys,mark)
    data.checks.push({...mark,sample,pass:valid(mark,sample,end)})
    write()
  }
  await retire(run)
  data.retired = true
  write()
  unlinkSync(secret)
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  main().catch(() => {
    console.error('轮换观察中断。核对隔离服务、授权和本地状态，不能将中断计为通过。')
    process.exitCode = 1
  })
}
