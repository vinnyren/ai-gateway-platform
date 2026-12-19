import { ref } from 'vue'
import { errorText } from '../../api/client'
import { formatMicros } from '../../format'
import type { Schemas } from '../../api/client'

export const categories = { error: '调用失败', slow: '耗时过长', loop: '重复工具', quality: '质量问题', safety: '安全风险' }
const stages: Record<string,string> = {
  chat: '模型调用', agent: '智能体', tool: '工具调用', step: '处理步骤', retrieval: '检索',
  request: '入口请求', retry: '重试', upstream: '上游调用', fallback: '回退'
}
export const stage = (key:string) => stages[key] ?? key
export const cost = (value:number | null) => value == null ? '未上报' : formatMicros(value)
export function useLensAction() {
  const busy = ref(false)
  const error = ref('')
  const notice = ref('')
  async function run(action:()=>Promise<void>) {
    if (busy.value) return
    busy.value = true
    error.value = notice.value = ''
    try { await action() }
    catch (e) { error.value = errorText(e) }
    finally { busy.value = false }
  }
  return { busy, error, run, notice }
}

// 深度优先遍历使用显式栈。孤儿、环或超长链也必须可见，且每个步骤只渲染一次。
type Span = Schemas['LensSpan']
export function timeline(spans:Span[]) {
  if (!spans.length) return []
  const nodes = new Set(spans.map(s=>s.span_id))
  const children = new Map<string,Span[]>()
  for (const s of spans) {
    const key = nodes.has(s.parent_id) ? s.parent_id : ''
    if (!children.has(key)) children.set(key,[])
    children.get(key)!.push(s)
  }
  const start = Math.min(...spans.map(s=>s.start_ms))
  const end = Math.max(...spans.map(s=>s.start_ms+(s.duration_ms??0)))
  const width = Math.max(1,end-start)
  const visited = new Set<string>()
  const order = []
  const stack = [...(children.get('') ?? []),...spans].reverse().map(s=>({s,depth:0}))
  while(stack.length){
    const {s,depth} = stack.pop()!
    if(visited.has(s.span_id)) continue
    visited.add(s.span_id)
    order.push({ ...s, offset:s.start_ms-start, depth, detached:!!s.parent_id && depth===0,
      style:{ left: (s.start_ms-start)*100/width + '%', width: (s.duration_ms??0)*100/width+'%' } })
    for(const child of (children.get(s.span_id)??[]).reverse()) stack.push({s:child,depth:depth+1})
  }
  return order
}
