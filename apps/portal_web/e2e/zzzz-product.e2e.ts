import { expect, type Page } from '@playwright/test'
import { button, login, open, row, submit, test } from './staff-helpers'

test('上架资料、成员、真实准入检查、撤回、驳回、双人发布与下架',async({page, colleague,request})=>{
  test.setTimeout(100000)
  const response=await request.post('/e2e/staff/catalog')
  await expect(response).toBeOK()
  const {model}=await response.json()
  const review=await colleague('admin','/admin/catalog')
  async function select(p:Page, label:string) {
    await p.getByLabel('筛选模型').fill(model)
    await button(row(p,model),label).click()
  }
  await login(page,'ops','/admin/catalog')
  await button(page,'刷新目录').click()
  await select(page,'配置上架')
  await page.getByLabel('厂商',{exact:true}).fill('模拟向量厂商')
  await page.getByLabel('展示名称').fill('验证检索')
  await expect(page.getByLabel('输入文本',{exact:true})).toBeChecked()
  await page.getByLabel('输出向量').uncheck()
  await button(page,'检查配置').click()
  await expect(page.getByText('向量模型须设置文本输入和向量输出')).toBeVisible()
  await page.getByLabel('输出向量').check()
  await page.getByLabel('组合模型',{exact:true}).check()
  await expect(page.getByLabel('组合方式')).toBeVisible()
  await page.getByLabel('订阅套餐',{exact:true}).check()
  await expect(page.getByLabel('超额处理说明')).toBeVisible()
  await page.getByLabel('单模型',{exact:true}).check()
  await button(page,'检查配置').click()
  await expect(page.getByText('填写发布版本、变更说明和客户公告')).toBeVisible()
  await button(page,'保存草稿').click()
  await expect(page.getByText('已保存草稿',{exact:false})).toBeVisible()
  await page.getByRole('button',{name:/供给与售价/}).click()
  await expect(page.getByText('试跑与回读通过')).toBeVisible()
  await page.getByLabel('授权凭据编号').fill('QA-confirmation')
  await page.getByRole('button',{name:/发布范围/}).click()
  await page.getByLabel('本次变更').fill('发布向量版本')
  await page.getByLabel('客户公告').fill('向量新品试用')
  for (const action of ['withdraw','reject','approve']) {
    await button(page,'检查配置').click()
    await expect(page.getByText('配置通过检查',{exact:false})).toBeVisible()
    await submit(await open(page,'提交复核'),'资料已核对')
    await expect(button(page,'复核发布')).toHaveCount(0)
    if (action==='withdraw') {
      await submit(await open(page,'撤回申请'),'重新核查')
      continue
    }
    await review.reload()
    await select(review,'查看复核')
    await submit(await open(review,action==='reject'?'退回修改':'复核发布'),'复核完成')
    await page.reload()
    await select(page,'配置上架')
  }
  const inMarket=async()=> (await (await request.get('/api/v1/marketplace')).json()).models.some((m:{model:string})=>m.model===model)
  expect(await inMarket()).toBeTruthy()
  const market=(await (await request.get('/api/v1/marketplace')).json()).models
  expect(market.find((m:{model:string})=>m.model===model)).toMatchObject({inputs:['text'],outputs:['vector']})
  await page.getByRole('button',{name:/发布范围/}).click()
  await page.getByLabel('存量迁移方案').fill('通知使用方，保留已有凭证')
  await submit(await open(page,'下架商品'),'测试期结束')
  expect(await inMarket()).toBeFalsy()
  await button(page,'返回目录').click()
  await expect(row(page,model)).toContainText('已下架')
})
