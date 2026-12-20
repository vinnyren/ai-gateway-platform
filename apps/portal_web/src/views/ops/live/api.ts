import { accessToken } from '../../../auth'

export const channels: Record<string, string> = { ARK: '火山 Coding Plan', QF: '千帆 Token Plan' }
export type Channel = { enabled: boolean; timeout: number; rpm: number; endpoint: string }
export type Listing = {
  title: string
  model: string
  provider: string
  limit: number
  listed: boolean
  inputRate: number
  outputRate: number
  checked: number | null
}
export type Routing = { alias: string; enabled: boolean }
export type Config = {
  revision: number
  channels: Record<string, Channel>
  models: Record<string, Listing>
  routes: Record<string, Routing>
}
type Interval = { start: number; end: number }
export type Receipt = Interval & {
  id: string
  action: 'test' | 'play'
  route: string
  model: string
  alias: string
  provider: string
  revision: number
  verified: boolean
  first: number | null
  reference: string
  http: number
  finish: string
  error: string
  link: string
  inputRate: number
  outputRate: number
  amount: number | null
  limit: number
  timeout: number
  tokens: { cache_read_tokens: number; cache_write_tokens: number; reasoning_tokens: number } | null
  prompt: number | null
  completion: number | null
  steps: (Interval & { name: string; failed: boolean })[]
}

export function available(c: Config, alias: string) {
  const m = c.models[alias]
  return !!m?.listed && !!m.checked && c.channels[m.provider].enabled
}
export function reason(r: Receipt) {
  if (!r.end) return '正在执行'
  if (!r.error) return r.finish === 'length' ? '达到输出上限' : '成功'
  const errors: Record<string, string> = {
    credential: '本机钥匙串未解锁或缺少凭证',
    http: '供应商返回 HTTP ' + r.http,
    version: '版本不一致，已阻止输出',
    timeout: '上游响应超时',
    stream: '连接中断或回包异常',
    usage: '缺少用量回执',
    client: 'OpenCode 启动失败或超时',
    output: 'OpenCode 未返回完整文本',
    interrupted: '服务中断，结果待确认'
  }
  return errors[r.error] || '调用失败'
}
export const elapsed = (r: Interval) => (r.end ? ((r.end - r.start) / 1e6).toFixed(1) + ' ms' : '—')
export const when = (n: number) => new Date(n / 1e6).toLocaleString('zh-CN', { hour12: false })
export const money = (micro: number | null) => (micro === null ? '待核对' : '¥' + (micro / 1e6).toFixed(6))
export const steps: Record<string, string> = {
  auth: '身份与权限',
  route: '渠道与路由',
  client: 'OpenCode 会话',
  supplier: '上游推理',
  meter: '用量核算'
}
export async function request<T>(path = '', data?: object): Promise<T> {
  const resp = await fetch('/demo/internal' + path, {
    method: data ? 'POST' : 'GET',
    cache: 'no-store',
    redirect: 'error',
    headers: {
      Authorization: 'Bearer ' + accessToken(),
      'X-Lab-Owner': sessionStorage.getItem('lab-owner') || '',
      'Content-Type': 'application/json'
    },
    body: data ? JSON.stringify(data) : undefined
  })
  const result = await resp.json()
  if (!resp.ok) {
    if (resp.status === 403) sessionStorage.removeItem('lab-owner')
    throw new Error(typeof result.detail === 'string' ? result.detail : '请检查填写的参数')
  }
  return result
}
