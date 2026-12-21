import {test,enter} from './durable-helpers'
import {firstCall} from './first-call'
test.use({permissions:['clipboard-read','clipboard-write']})
test('首次接入用真实网关计次并校验用量',async({page})=>{
  await enter(page,'overview')
  await firstCall(page,true)
})
