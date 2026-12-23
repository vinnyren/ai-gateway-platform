// 在本机持久环境逐页打开说明，核对实际呈现的编号及正文。
import { chromium, expect } from '@playwright/test'
import { readFile, writeFile } from 'node:fs/promises'

const port = Number(process.env.E2E_PORT ?? 8890)
if (!Number.isInteger(port) || port < 1024 || port > 65535) throw Error('invalid loopback port')
const baseURL = 'http://localhost:' + port
const evidence = []
const errors = []
const requests = new Map()
const loading = new Map()

// Live monitoring can continue to poll after the page has rendered. Wait for
// the initial API calls for this navigation and the rendered view, not global idle.
async function ready(p) {
  await expect(p.locator('.workspace-body h1').first()).toBeVisible()
  await expect.poll(() => requests.get(p).size, {timeout: 15000}).toBeGreaterThan(0)
  const initial = [...loading.get(p)]
  await expect.poll(() => initial.filter(r => loading.get(p).has(r)).length,
    { timeout: 30000, message: '首屏接口未完成' }).toBe(0)
  await p.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))))
}
const src = await readFile(new URL('../src/featureGuide.ts', import.meta.url), 'utf8')
const rows = src.split('\n').filter(line => line.trim().startsWith('['))
  .map(line => JSON.parse(line.trim().replace(/,$/, '')))
if (rows.length !== 164) throw Error('清单总数有变化')
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome' })
const pages = new Map()
async function enter(user, path) {
  if (pages.has(user)) {
    const p = pages.get(user)
    await p.goto(path)
    return p
  }
  const p = await browser.newPage({baseURL, viewport:{width:1440,height:900}})
  // 冷启动需等待身份跳转、权限回读与懒加载。仍逐页断言正文、路径和请求结果。
  p.setDefaultTimeout(15000)
  requests.set(p, new Set())
  const pending = new Set()
  loading.set(p, pending)
  p.on('request', r => {
    if (new URL(r.url()).pathname.startsWith('/api/v1/')) pending.add(r)
  })
  p.on('requestfinished', r => pending.delete(r))
  p.on('requestfailed', r => {
    if (pending.delete(r) && !r.failure()?.errorText.includes('ERR_ABORTED')) {
      errors.push(user + ' ' + new URL(r.url()).pathname.split('/')[3] + ' network failure')
    }
  })
  p.on('pageerror', e => errors.push(e.name))
  p.on('response', r => {
    const path = new URL(r.url()).pathname
    if (path.startsWith('/e2e/')) errors.push('fixture request')
    if (path.startsWith('/api/v1/')) {
      if (r.status() >= 400) errors.push(user + ' ' + path.split('/')[3] + ' ' + r.status())
      if (r.ok()) requests.get(p).add(path.split('/')[3])
    }
  })
  await p.goto(path)
  await p.getByRole('button',{name:user==='demo'?'登录 / 注册':'员工登录',exact:true}).click()
  if (user === 'demo' && process.env.TEST_PROXY_USER) {
    await p.getByLabel('用户名').fill(process.env.TEST_PROXY_USER)
    await p.getByRole('button', {name:'登录',exact:true}).click()
  } else await p.locator('button[value="'+user+'"]').click()
  await p.waitForURL(path)
  pages.set(user,p)
  return p
}
try {
  const index = await browser.newPage({baseURL, viewport:{width:390,height:844}})
  await index.goto('/demo')
  const cards = index.locator('nav a')
  await expect(cards).toHaveCount(rows.length)
  expect(await index.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  const entries = await cards.evaluateAll(links => links.map(link => ({
    url:link.href, user:link.querySelector('code').textContent,
    id:link.querySelector('small').textContent.split(' · ')[0]
  })))
  const accounts = Object.fromEntries(entries.map(item => [new URL(item.url).pathname, item.user]))
  const query = index.getByRole('searchbox')
  await query.fill('zz-no-match')
  await expect(index.locator('#count')).toHaveText('0')
  await query.fill('p0')
  await expect(index.locator('#count')).toHaveText(String(rows.filter(row=>row[2]==='P0').length))
  await query.clear()
  await expect(index.locator('#count')).toHaveText(String(rows.length))
  const seen = new Set()
  for (const slug of new Set(rows.map(r=>r[3]))) {
    const path = '/admin/'+slug
    const user = accounts[path]
    if (!user) throw Error('缺少演示账号 '+path)
    const p = await enter(user,path)
    const help = p.locator('details.help')
    try {
      await help.locator('summary').click()
      await help.locator('dt small').first().waitFor()
      if (new URL(p.url()).pathname !== path) throw Error('入口重定向')
      const rendered = await help.locator('dl .topic').allTextContents()
      const expected = rows.filter(r=>r[3]===slug)
      const missed = expected.filter(([id,name,,,,body])=>!rendered.some(s=>s.includes(id)&&s.includes(name)&&s.includes(body)))
      for (const row of expected) if(!missed.includes(row)) seen.add(row[0])
      console.log(user,slug,expected.length-missed.length,'/',expected.length,missed.map(r=>r[0]).join(' ')||'通过')
    } catch(e) {
      console.error(user,slug,e.message.split('\n')[0])
    }
  }
  if (process.argv.includes('--links')) {
    expect(new Set(entries.map(entry=>entry.id))).toEqual(new Set(rows.map(row=>row[0])))
    let count=0
    for (const entry of entries) {
      const p=pages.get(entry.user)
      const target=new URL(entry.url)
      if (!p || target.origin!==baseURL || target.searchParams.get('topic')!==entry.id) throw Error('无效入口 '+entry.id)
      await p.goto('/demo')
      await p.getByRole('searchbox').fill(entry.id)
      const link = p.locator('nav a[href$="?topic='+entry.id+'"]')
      requests.get(p).clear()
      loading.get(p).clear()
      await link.click()
      await p.waitForURL(target.href)
      const body=rows.find(r=>r[0]===entry.id)[5]
      try {
        await p.locator('details.help[open] section').filter({hasText:entry.id}).getByText(body,{exact:true}).waitFor()
        if (process.env.PORTAL_INDEX_EVIDENCE) {
          await ready(p)
          const screen = p.locator('.workspace-body')
          await expect(screen.locator('h1').first()).toBeVisible()
          const controls = await screen.locator('button:visible,input:visible,select:visible,summary:visible').count()
          expect(requests.get(p).size).toBeGreaterThan(0)
          expect(new URL(p.url()).pathname).toBe(target.pathname)
          evidence.push({ id:entry.id, page:target.pathname, user:entry.user==='demo'?'customer':entry.user,
            controls, modules:[...requests.get(p)].sort() })
        }
        count++
      } catch(e) {
        const path = new URL(p.url()).pathname
        console.error(entry.id,path,e.message.split('\n')[0], 'HTTP', errors.slice(-3))
      }
    }
    console.log('说明直达',count,'/',rows.length)
    if(count!==rows.length) process.exitCode=1
    if (process.env.PORTAL_INDEX_EVIDENCE) {
      await writeFile(process.env.PORTAL_INDEX_EVIDENCE, JSON.stringify({evidence,errors},null,2)+'\n')
      expect(errors).toEqual([])
    }
  }
  console.log('已展示',seen.size,'/',rows.length)
  if(seen.size!==rows.length) process.exitCode=1
} finally {
  await browser.close()
}
