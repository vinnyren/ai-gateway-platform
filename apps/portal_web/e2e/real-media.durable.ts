import { button, login, open, submit, runId } from './staff-helpers'
import { expect } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { test, withKey } from './durable-helpers'

test('客户令牌在真实语义重排服务上排序并校验原文索引',async ({page})=>{
  await withKey(page,async key=>{
    const headers={Authorization:'Bearer '+key}
    const documents=['地铁时刻表和客运班次','秋天的金色稻田','天气预报有雨']
    for(const [path,query,index] of [['rerank','天气预报有雨',2],['rank','地铁时刻表和客运班次',0]] as const){
      const res=await page.request.post('/v1/'+path,{headers,data:{model:'local-ranker',query,documents,top_n:2}})
      console.log(path,res.status(),res.headers()['x-request-id'],res.ok()?'ok':(await res.json()).error?.code)
      expect(res.status()).toBe(200)
      const ranked=(await res.json()).results
      expect(ranked).toHaveLength(2)
      expect(ranked[0].index).toBe(index)
      expect(ranked[0].relevance_score).toBeGreaterThan(ranked[1].relevance_score)
    }
    const fail=await page.request.post('/v1/rerank',{headers,data:{model:'local-ranker',query:'天气',documents:Array(16).fill('天气') }})
    expect(fail.status()).toBe(400)
  })
})

test('本机语音模型转写真实朗读并按秒计量',async({page})=>{
 const audio=readFileSync(process.env.TEST_SPEECH_FILE!)
 await withKey(page,async key=>{
  const headers={Authorization:'Bearer '+key}
  const res=await page.request.post('/v1/audio/transcriptions',{headers,multipart:{model:'local-asr',file:{name:'speech.wav',mimeType:'audio/wav',buffer:audio}}})
  console.log('transcribe',res.status(),res.headers()['x-request-id'],res.headers()['x-shuheng-usage-quantity'],res.ok()?'ok':(await res.json()).error?.code)
  expect(res.status()).toBe(200)
  expect((await res.json()).text).toMatch(/hello|test|world|one|two|three/i)
  expect(Number(res.headers()['x-shuheng-usage-quantity'])).toBeGreaterThan(0)
 })
})

test('自托管同一版本直连、网关、Messages 与中途断流',async({page,baseURL})=>{
  const messages=[{role:'user',content:'Say only OK'}]
  const max_tokens=10
  const data={messages,max_tokens,temperature:0}
  const endpoint='http://127.0.0.1:58801/v1/chat/completions'
  const direct=await page.request.post(endpoint,{maxRedirects:0,
    headers:{Authorization:'Bearer '+readFileSync(process.env.TEST_PROXY_KEY_FILE!,'utf8').trim()},
    data:{...data,model:process.env.E2E_WEIGHT_ALIAS}})
  expect(direct.status()).toBe(200)
  const baseline=await direct.json()
  expect(baseline.usage.total_tokens).toBeGreaterThan(0)
  const model=process.env.TEST_PROXY_ALIAS
  await withKey(page,async key=>{
    const headers={Authorization:'Bearer '+key,'anthropic-version':'2023-06-01'}
    for (const route of ['/v1/chat/completions','/v2/chat/completions','/v1/messages']){
      const denied=await page.request.post(route,{data:{model,...data}})
      expect([401,403]).toContain(denied.status())
      const result=await page.request.post(route,{headers,data:{model,...data}})
      console.log(route,'anonymous',denied.status(),'customer',result.status(),result.headers()['x-request-id'])
      expect(result.status()).toBe(200)
      const reply=await result.json()
      if(route.endsWith('/messages')){
        expect(reply.content[0].text.trim()).toEqual(baseline.choices[0].message.content.trim())
        expect(reply.usage.output_tokens).toEqual(baseline.usage.completion_tokens)
      }else{
        expect(reply.choices[0].message.content).toEqual(baseline.choices[0].message.content)
        expect(reply.usage.total_tokens).toEqual(baseline.usage.total_tokens)
      }
    }
    const ac=new AbortController()
    const stream=await fetch(baseURL+'/v1/chat/completions',{signal:ac.signal,method:'POST',
      headers:{...headers,'content-type':'application/json'},
      body:JSON.stringify({model,stream:true,messages:[{role:'user',content:'Count from one to two hundred slowly'}],max_tokens:256})})
    expect(stream.status).toBe(200)
    const reader=stream.body!.getReader()
    let body=''
    while(body.length<12000&&!body.includes('"content"')){
      const {value,done}=await reader.read()
      if(done) break
      body+=new TextDecoder().decode(value)
    }
    ac.abort()
    console.log('aborted',stream.headers.get('x-request-id'),stream.headers.get('x-litellm-call-id'))
    expect(body).toContain('"content"')
    expect(body).not.toContain('[DONE]')
    await page.waitForTimeout(2200)
  })
})

test('双人审核网关接口开放范围',async({page,browser,baseURL})=>{
  const review = await browser.newPage({ baseURL });
  try {
    await login(page, "admin", "/admin/routing");
    await login(review, "admin2", "/admin/routing");
    await button(page, "编辑策略").click();
    if (!(await page.getByLabel("v2 开放范围").count()))
      await button(page, "登记接口").click();
    await page.getByLabel("v2 开放范围").selectOption("all");
    const note = "开放隔离接口-" + runId();
    await page.getByLabel("变更原因").fill(note);
    await button(page, "运行仿真").click();
    await expect(page.getByRole("region", { name: "仿真报告" })).toContainText(
      "近 30 天",
    );
    await button(page, "提交审批").click();
    await expect(button(page, "撤回变更")).toBeVisible();
    await review.reload();
    await expect(
      review.getByRole("article").filter({ hasText: note }),
    ).toBeVisible();
    await submit(await open(review, "批准并发布"), "核对真实节点", "确认发布");
    await expect(review.getByText("回读一致", { exact: true })).toBeVisible();

  } finally {await review.close()}
})
