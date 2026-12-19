import { expect, test } from '@playwright/test'
import { button, close, download, nav, seed } from './staff-helpers'

test('客户批次上传、逐行用量、状态、下载和取消不经过门户凭据代理', async ({page, request}) => {
  const data = await seed(request, 'payments')
  await page.goto('/admin/my/tokens')
  await button(page, '登录 / 注册').click()
  await page.getByLabel('用户名').fill('customer-' + data.tag)
  await button(page, '登录').click()
  await page.getByLabel('名称').fill('文本批次')
  await button(page, '签发').click()
  const dialog = page.getByRole('dialog', { name: '令牌已签发' })
  const token = (await dialog.locator('code').innerText()).trim()
  await close(dialog)
  page.on('request', r => {
    if (new URL(r.url()).pathname.startsWith('/api/')) {
      expect.soft((r.postData() ?? '').includes(token)).toBe(false)
      expect.soft((r.headers().authorization ?? '').includes(token)).toBe(false)
    }
  })
  await nav(page, '/admin/my/overview')
  const panel = page.locator('details').filter({ hasText:'提交文本文件或查询批次' })
  await panel.getByText('提交文本文件或查询批次').click()
  await panel.getByLabel('对话模型', {exact:false}).selectOption('e2e-chat')
  await panel.getByLabel('每条输出上限').fill('30')
  const send = async (count:number) => {
    await panel.getByLabel('网关令牌', {exact:true}).fill(token)
    await panel.locator('input[type="file"]').setInputFiles({
      name:'batch.txt', mimeType:'text/plain', buffer:Buffer.from('你好\n'.repeat(count))
    })
    await button(page,'开始批量调用').click()
    await expect(panel.getByLabel('网关令牌',{exact:true})).toHaveValue('')
  }
  await send(2)
  await expect(panel.getByText(/已完成 · 2 \/ 2 条 · 已报告 20 Token/)).toBeVisible()
  const result = await download(page, () => button(page, '下载本页结果').click(), /batch-.*\.txt$/)
  expect(result.toString()).toContain('你好！')
  expect(result.toString().includes(token)).toBe(false)
  await panel.getByLabel('网关令牌',{exact:true}).fill(token)
  await button(page,'查询批次').click()
  await expect(panel.getByLabel('网关令牌',{exact:true})).toHaveValue('')
  await send(20)
  await button(page,'取消后续调用').click()
  await expect(panel.getByText(/已取消 · .* \/ 20 条/)).toBeVisible()
  await page.setViewportSize({width:390,height:844})
  expect(await page.evaluate(()=> document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
})
