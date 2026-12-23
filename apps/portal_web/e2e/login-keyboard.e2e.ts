import { expect, test } from '@playwright/test'

test('登录支持键盘跳转、两种身份入口和可见焦点，窄屏无横向滚动',async({page})=>{
  for(const width of [1440,768,390,320]){
    await page.setViewportSize({width,height:844})
    await page.goto('/admin')
    const staff=page.getByRole('button',{name:'员工登录',exact:true})
    const client=page.getByRole('button',{name:'登录 / 注册',exact:true})
    await expect(staff).toBeVisible()
    await page.keyboard.press('Tab')
    await expect(page.getByRole('link',{name:'跳至主要内容'})).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(page.getByRole('main')).toBeFocused()
    for (const button of [staff,client]){
      await page.keyboard.press('Tab')
      await expect(button).toBeFocused()
      expect(await button.evaluate(el=>{
        const css=getComputedStyle(el)
        return css.outlineStyle!=='none' && parseFloat(css.outlineWidth)>=2 && el.getBoundingClientRect().height>=44
      })).toBe(true)
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true)
  }
})
