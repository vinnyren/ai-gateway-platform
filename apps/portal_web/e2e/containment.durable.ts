import { expect } from '@playwright/test'
import { test, enter, model } from './durable-helpers'
import { button, close, open, row, runId, submit } from './staff-helpers'

test('同一令牌保留已受理流，紧急吊销后两个节点拒绝新请求',async({page})=>{
  const peer=process.env.TEST_SECOND_GATEWAY
  if(!peer||!/^http:\/\/127\.0\.0\.1:\d+$/.test(peer)) throw Error('副本须为本机隔离实例')
  await enter(page,'tokens')
  const name='stream-'+runId()
  await page.getByLabel('名称',{exact:true}).fill(name)
  await button(page,'签发').click()
  const issued=page.getByRole('dialog',{name:'令牌已签发'})
  const key=(await issued.locator('code').innerText()).trim()
  await close(issued)
  const call=(url:string,long=false)=>page.request.post(url+'/v1/chat/completions',{
    headers:{Authorization:'Bearer '+key},
    data:{model,stream:true,max_tokens:long?1024:4,messages:[{role:'user',content:long?'Count slowly from 1 to 1000 writing out every number in English in a long numbered list. '+name:'hi'}]},
    timeout:60000
  })
  let revoked=false
  try{
    // 先在副本完成一次鉴权，保证吊销前副本已有该令牌的鉴权缓存。
    expect((await call(peer)).status()).toBe(200)
    let ended=false
    const running=call('',true).finally(()=>{ended=true})
    await page.waitForTimeout(180)
    const impact=await open(row(page,name),'监测与应急','监测与应急 · '+name)
    await expect(impact).toContainText('在途请求 1',{timeout:5000})
    const confirm=await open(impact,'泄露紧急吊销')
    const label=confirm.locator('label').filter({hasText:'输入令牌 ID 后四位'})
    const suffix=(await label.innerText()).trim().slice(-4)
    await label.locator('input').fill(suffix)
    expect(ended).toBe(false)
    const start=Date.now()
    await submit(confirm,undefined,'立即吊销')
    revoked=true
    const denied=await Promise.all([call(''),call(peer)])
    const elapsed=Date.now()-start
    expect(denied.map(r=>r.status())).toEqual([401,401])
    expect(elapsed).toBeLessThan(5000)
    const result=await running
    expect(result.status()).toBe(200)
    expect((await result.text()).includes('[DONE]')).toBeTruthy()
    console.log('INFLIGHT 1, NODES 2, DENY ms',elapsed,'stream completed',result.headers()['x-request-id'] || result.headers()['x-litellm-call-id'])
  }finally{
    if(!revoked){
      await page.goto('/admin/my/tokens')
      await button(row(page,name),'吊销').click()
      await button(page,'吊销').last().click()
    }
  }
})
