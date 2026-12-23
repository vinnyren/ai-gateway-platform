import {expect,type Page} from '@playwright/test'
import {test,button,login,open,submit} from './staff-helpers'

test('隔离身份源：管理员预登记、远程下线、应急双人申请、复核和收回', async({page,colleague,browser})=>{
  const target='/admin/runtime'
  await login(page,'admin',target)
  const existing=await colleague('admin2',target)
  await expect(existing.getByText('运行中心',{exact:true}).last()).toBeVisible()
  const peer=await colleague('admin',target)
  const device=await open(peer,'设备','会话与设备')
  await button(device,'远程下线').first().click()
  await button(peer,'确认下线').click()
  await expect(button(device,'远程下线')).toHaveCount(0)
  const enter=async(p:Page,user:string)=>{
    await p.goto(target)
    await button(p,'双人应急登录').click()
    await p.getByLabel('用户名').fill(user)
    await button(p,'登录').click()
    await expect(button(p,'申请应急访问')).toBeVisible()
  }
  const a=await browser.newPage({baseURL:new URL(page.url()).origin})
  const b=await browser.newPage({baseURL:new URL(page.url()).origin})
  try{
    await enter(a,'admin')
    const dialog=await open(a,'申请应急访问')
    await dialog.getByLabel('故障或演练原因').fill('本地隔离验证')
    await submit(dialog)
    await expect(button(a,'批准应急访问')).toHaveCount(0)
    await enter(b,'admin2')
    await submit(await open(b,'批准应急访问'))
    await expect(a.getByRole('heading',{name:'运行中心'})).toBeVisible()
    await submit(await open(b,'终止申请'))
    await expect(button(a,'申请应急访问')).toBeVisible()
  }finally{await a.close();await b.close()}
})
