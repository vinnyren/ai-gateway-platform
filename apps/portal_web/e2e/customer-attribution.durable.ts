import { execFileSync } from 'node:child_process'
import { expect } from '@playwright/test'
import { button, login, open, row, runId, submit } from './staff-helpers'
import { enter, model, test, withKey } from './durable-helpers'

// 本机身份提供方公开的 subject 映射，仅用来填写界面中的账号 ID。
function subject(user: string) {
  return execFileSync('python', ['-c',
    'import sys,uuid;print(uuid.uuid5(uuid.NAMESPACE_URL,"e2e:customer:"+sys.argv[1]))',user],
    {encoding:'utf8'}).trim()
}

test('从第六家组织对照引擎映射、双前缀归因、隔离与成员预算', async ({page,browser,baseURL}) => {
  test.setTimeout(170000)
  const tag = runId()
  const owner = 'owner-'+tag
  const alias = 'alias-'+tag
  const member = 'member-'+tag
  const group = 'team-'+tag
  const account = await browser.newPage({baseURL})
  const userPage = await browser.newPage({baseURL})
  const finance = await browser.newPage({baseURL})
  const path = '/admin/customer-management'
  try {
    await login(page,'admin',path)
    for (let i=1;i<=6;i++) {
      const org = await open(page,'新建组织')
      const id = i===6 ? owner : owner+'-'+i
      await org.getByLabel('组织名称').fill('归因验收-'+tag+'-'+i)
      await org.getByLabel('组织别名').fill(i===6?alias:alias+'-'+i)
      await org.getByLabel('强制校验归因头').check()
      await org.getByLabel('仅站内观测').check()
      await org.getByLabel('管理员姓名').fill('负责人'+i)
      await org.getByLabel('管理员标识').fill(id)
      await org.getByLabel('管理员登录账号 ID').fill(subject(id))
      await submit(org,'本机隔离开户')
      await expect(row(page,'负责人'+i)).toBeVisible()
      if (i<6) await button(page,'返回组织列表').click()
    }
    await enter(account,'kyc',owner)
    await account.getByLabel('姓名').fill('测试用户')
    const digits='11010519900101'+String(100+Math.floor(Math.random()*899))
    const check=[7,9,10,5,8,4,2,1,6,3,7,9,10,5,8,4,2].reduce((a,v,i)=>a+v*Number(digits[i]),0)
    await account.getByLabel('身份证号').fill(digits+'10X98765432'[check%11])
    await button(account,'提交').click()
    await expect(account.getByText('已实名')).toBeVisible()
    await button(page,'刷新').click()
    await submit(await open(page,'开户'),undefined,'开户')
    await page.getByText('查看归因头与引擎映射').click()
    const teamId=page.locator('details.ds-guide code').first()
    await expect(teamId).toHaveText(/^org-[0-9a-f-]{36}$/)
    const orgId=(await teamId.innerText()).slice(4)
    await account.goto('/admin/my/billing')
    await account.getByLabel('充值金额').fill('10')
    await button(account,'去支付').click()
    const order=row(account,'沙箱（测试）')
    await button(order,'模拟支付').click()
    await expect(order).toContainText('已入账')
    await button(page,'团队').click()
    for(let i=1;i<=6;i++) {
      const d=await open(page,'新建团队')
      await d.getByLabel('团队名称').fill('客服组'+i)
      await d.getByLabel('团队编号').fill(group+'-'+i)
      await submit(d,'新增测试组')
      await expect(row(page,'客服组'+i)).toBeVisible()
    }
    await button(page,'成员').click()
    for(let i=1;i<=6;i++){
      const d=await open(page,'新建成员')
      await d.getByLabel('成员名称').fill('客服员工'+i)
      await d.getByLabel('成员标识').fill(member+'-'+i)
      await d.getByLabel('登录账号 ID').fill(subject(member+'-'+i))
      await d.getByLabel('所属团队').selectOption({label:'客服组'+i})
      await submit(d,'加入团队')
      await expect(row(page,'客服员工'+i)).toContainText('客服组'+i)
    }
    await login(finance,'finance',path)
    await button(row(finance,'归因验收-'+tag+'-6'),'查看详情').click()
    const budget=await open(row(finance,'客服员工6'),'分配预算')
    await budget.getByLabel('预算上限').fill('1')
    await budget.getByLabel('每分钟请求数').fill('2')
    await submit(budget,'共享成员每分钟两次')
    await expect(row(finance,'客服员工6')).toContainText('1.00')
    await withKey(userPage,async key=>{
      // 不让两次成功和第三次拒绝跨过分钟窗口。
      const seconds = new Date().getSeconds()
      if (seconds >= 47) await userPage.waitForTimeout((61 - seconds) * 1000)
      const invoke = (brand:string, who=member+'-6') => userPage.request.post('/v1/rerank',{
        headers:{Authorization:'Bearer '+key,...(brand?{
          ['x-'+brand+'-customer-org-alias']:alias,
          ['x-'+brand+'-customer-member-id']:who,
          ['x-'+brand+'-customer-team-id']:group+'-6'
        }:{})},
        data:{model,query:'地铁',documents:['小船','地铁'],top_n:2}
      })
      await expect.poll(async()=> (await invoke('')).status(),{timeout:18000}).toBe(403)
      expect((await invoke('shuheng',member+'-2')).status()).toBe(403)
      for(const prefix of ['shuheng','litellm']){
        const resp = await invoke(prefix)
        expect(resp.status(), (await resp.json()).error?.code).toBe(200)
        expect((await resp.json()).results[0].index).toBe(1)
        console.log('ATTRIBUTED',prefix,resp.headers()['x-request-id'])
      }
      const over = await invoke('shuheng')
      expect(over.status()).toBe(429)
      expect((await over.json()).error.code).toBe('customer_rate_exceeded')
      await button(page,'返回组织列表').click()
      await button(page,'隔离与通知').click()
      await expect(row(page,orgId).first()).toBeVisible()
      expect(await page.content().then(html=>html.includes(key))).toBe(false)
    },member+'-6')
  } finally {
    await finance.close()
    await account.close()
    await userPage.close()
  }
})
