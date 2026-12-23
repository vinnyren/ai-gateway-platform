import { shallowRef } from 'vue'
import { api, unwrap } from './api/client'
import { accessToken } from './auth'

type Request = { prompt: string; finish: (answer: string | null) => void }
export const pendingCheck = shallowRef<Request>()
export async function verification(action: 'signup' | 'invite' | 'payment'): Promise<Record<string,string>> {
  const token=accessToken()
  const q=await unwrap(api.POST('/api/v1/human-check/{action}', { params:{path:{action}} }))
  if (token !== accessToken()) throw new Error('登录状态变化，请重新提交')
  if (!q.nonce) return {}
  if (pendingCheck.value) throw new Error('请先完成当前核验')
  const result=await new Promise<string|null>(resolve=>{
    const timer=window.setTimeout(()=>finish(null),120000)
    function finish(answer:string|null){
      window.clearTimeout(timer)
      pendingCheck.value=undefined
      resolve(answer)
    }
    pendingCheck.value={prompt:q.prompt??'',finish}
  })
  if (!result || token !== accessToken()) throw new Error('核验已取消或过期，请重新提交')
  return {'X-Human-Check':q.nonce,'X-Human-Answer':result}
}
