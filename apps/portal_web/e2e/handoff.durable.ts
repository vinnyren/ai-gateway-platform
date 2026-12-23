import { expect } from '@playwright/test'
import { test, model, withKey } from './durable-helpers'
import { execFileSync } from 'node:child_process'

test('隔离双网关同一客户凭据连续推理，停止首实例后仍可用',async({page})=>{
  test.skip(process.env.TEST_GATEWAY_HANDOFF!=='isolated','仅针对本轮两个独立网关实例')
  if (process.env.E2E_LITELLM_URL!=='http://127.0.0.1:59644') throw Error('只允许本机验收入口')
  const docker=(...args:string[])=>execFileSync('docker',args,{encoding:'utf8',timeout:45000}).trim()
  const ip=(name:string)=>docker('inspect','--format','{{(index .NetworkSettings.Networks "shz64-lan").IPAddress}}',name)
  const primary=ip('shz64-live')
  const standby=ip('shz64-spare')
  expect(primary && standby && primary!==standby).toBeTruthy()
  const probe=async(address:string)=>{
    const live=await page.request.get(process.env.E2E_LITELLM_URL+'/health/liveliness')
    expect(live.status()).toBe(200)
    expect(live.headers()['x-acceptance-replica']).toContain(address+':4000')
  }
  await withKey(page,async key=>{
    const ids=new Set<string>()
    for(const stage of ['primary','secondary','repeat']){
      if(stage==='secondary') docker('stop','-t','5','shz64-live')
      await probe(stage==='primary'?primary:standby)
      const response=await page.request.post('/v1/chat/completions',{headers:{Authorization:'Bearer '+key},data:{model,messages:[{role:'user',content:stage+' say OK'}],max_tokens:5}})
      console.log(stage,response.status(),response.headers()['x-request-id'])
      expect(response.status()).toBe(200)
      const data=await response.json()
      expect(data.usage.total_tokens).toBeGreaterThan(0)
      ids.add(data.id)
    }
    expect(ids.size).toBe(3)
  })
})
