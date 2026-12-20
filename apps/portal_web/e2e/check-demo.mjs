// 只访问本机一次性演示，逐页打开说明，核对实际呈现的编号及正文。
import { chromium } from '@playwright/test'
import { readFile } from 'node:fs/promises'

const baseURL = 'http://localhost:8890'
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
  p.setDefaultTimeout(6000)
  await p.goto(path)
  await p.getByRole('button',{name:user==='demo'?'登录 / 注册':'员工登录',exact:true}).click()
  await p.locator('button[value="'+user+'"]').click()
  await p.waitForURL(path)
  pages.set(user,p)
  return p
}
try {
  const index = await browser.newPage()
  await index.goto(new URL('../../../docs/verification/shuheng-items.html', import.meta.url).href)
  const accounts = await index.locator('tbody tr').evaluateAll(lines => Object.fromEntries(
    lines.map(line => [line.querySelector('a').pathname, line.dataset.user])
  ))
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
    const entries=await index.locator('tbody tr').evaluateAll(lines=>lines.map(line=>({
      url:line.querySelector('a').href,user:line.dataset.user,id:line.cells[0].textContent
    })))
    let count=0
    for (const entry of entries) {
      const p=pages.get(entry.user)
      const target=new URL(entry.url)
      if (!p || target.origin!==baseURL || target.searchParams.get('topic')!==entry.id) throw Error('无效入口 '+entry.id)
      await p.goto(target.href)
      const body=rows.find(r=>r[0]===entry.id)[5]
      try {
        await p.locator('details.help[open] section').filter({hasText:entry.id}).getByText(body,{exact:true}).waitFor()
        count++
      } catch(e) { console.error(entry.id,e.message.split('\n')[0]) }
    }
    console.log('说明直达',count,'/',rows.length)
    if(count!==rows.length) process.exitCode=1
  }
  console.log('已展示',seen.size,'/',rows.length)
  if(seen.size!==rows.length) process.exitCode=1
} finally {
  await browser.close()
}
