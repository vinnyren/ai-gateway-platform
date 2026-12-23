// 0070+ 浏览器补测记录。在隔离工作树 apps/portal_web/e2e 下与 staff-helpers 同目录运行。
import { expect } from '@playwright/test'
import { button, login, open, row, runId, seed, submit, test } from './staff-helpers'

test('从点点套餐选择产品，上级收窄后移除团队失效选项', async ({page,request,colleague}) => {
  const {tag} = await seed(request, 'statement')
  const ops = await colleague('ops', '/admin/payments')
  const pack = '授权验收-' + runId()
  const offer = await open(ops, '上架点点套餐')
  await offer.getByLabel('套餐名称').fill(pack)
  await offer.getByLabel('模型范围').selectOption('e2e-chat')
  await offer.getByLabel('试用额度').fill('9')
  await submit(offer)
  await login(page, 'admin', '/admin/customer-management')
  await button(page, '示例-' + tag).click()
  await button(page, '团队').click()
  const name = '授权验证-' + tag
  const team = await open(page, '新建团队')
  await team.getByLabel('团队名称').fill(name)
  await team.getByLabel('团队编号').fill('access-' + tag)
  await submit(team, '隔离验证产品范围')
  const area = row(page, name)
  const edit = () => open(area, '产品授权', '产品授权 · ' + name)
  const allow = await edit()
  await allow.getByLabel('授权方式').selectOption('allow')
  await button(allow, '＋ ' + pack).click()
  await expect(allow).toContainText('授权范围内共 1 个产品')
  await submit(allow, '按套餐复制已上架模型')
  await expect(area).toContainText('指定 1 个')
  async function changeOrg(mode: string) {
    await button(page, '产品授权').first().click()
    const form = page.getByRole('dialog', {name:'产品授权 · 示例-' + tag, exact:true})
    await form.getByLabel('授权方式').selectOption(mode)
    await submit(form, '组织验证产品范围')
  }
  await changeOrg('block')
  try {
    await expect(page.getByText('全部暂停', {exact:true}).first()).toBeVisible()
    const stale = await edit()
    await expect(stale).toContainText('e2e-chat')
    await button(stale, '移除失效选项').click()
    await expect(button(stale, '移除失效选项')).toHaveCount(0)
    await expect(button(stale, '提交')).toBeDisabled()
    await stale.getByLabel('授权方式').selectOption('inherit')
    await submit(stale, '移除失效产品后跟随组织')
    await expect(area).toContainText('产品 · 继承')
  } finally {
    await changeOrg('inherit')
  }
})
