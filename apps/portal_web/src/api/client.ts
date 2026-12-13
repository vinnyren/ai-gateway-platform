/** 类型来自门户 API 的 OpenAPI 文档（openapi.json → schema.d.ts，pnpm gen:api）。 */
import createClient from 'openapi-fetch'
import type { Middleware } from 'openapi-fetch'

import { accessToken } from '../auth'
import type { components, paths } from './schema'

export type Schemas = components['schemas']

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string
  ) {
    super(message)
  }
}

const auth: Middleware = {
  onRequest({ request }) {
    const token = accessToken()
    if (token) request.headers.set('Authorization', `Bearer ${token}`)
    return request
  }
}

export const api = createClient<paths>({ baseUrl: '' })
api.use(auth)

/** 把 openapi-fetch 的 { data, error } 变成抛错，便于交给 TanStack Query。 */
export async function unwrap<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>
): Promise<T> {
  const { data, error, response } = await call
  if (error !== undefined || data === undefined) {
    throw new ApiError(response.status, describe(error) ?? `请求失败（${response.status}）`)
  }
  return data
}

function describe(error: unknown): string | undefined {
  if (error && typeof error === 'object' && 'detail' in error) {
    const detail = (error as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      return detail.map(d => (d as { msg?: string }).msg ?? '').filter(Boolean).join('；')
    }
  }
  return undefined
}

/** 常见错误的中文提示；没有对应提示的原样返回服务端说明。 */
export function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return '登录已过期，请重新登录'
    if (error.status === 403) return '没有权限执行此操作'
    return error.message
  }
  return error instanceof Error ? error.message : String(error)
}
