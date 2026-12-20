/**
 * 员工侧权限（ADR-0022）：/me 下发的功能点并集决定菜单与按钮显隐；服务端每个接口照旧校验。
 */
import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, unwrap } from '../api/client'
import { session } from '../auth'

export function useStaff() {
  const me = useQuery({
    queryKey: ['me'],
    queryFn: () => unwrap(api.GET('/api/v1/me')),
    enabled: computed(() => session.user !== null && (session.realm === 'staff' || session.realm === 'recovery'))
  })
  const granted = computed(() => new Set(me.data.value?.permissions ?? []))
  /** 持有任一功能点（obj:act）。 */
  const can = (...permissions: string[]) => permissions.some(p => granted.value.has(p))
  return { me, granted, can }
}

export function useMenus() {
  return useQuery({
    queryKey: ['console-menus', computed(() => session.realm), computed(() => session.user?.profile.sub)],
    queryFn: () => unwrap(api.GET('/api/v1/console/menus')),
    enabled: computed(() => session.user !== null)
  })
}

/** 最新价目表（等级列表、模型清单）。 */
export function useLatestPriceBook(enabled: () => boolean = () => true) {
  const versions = useQuery({
    queryKey: ['price-books'],
    queryFn: () => unwrap(api.GET('/api/v1/price-books')),
    enabled: computed(enabled)
  })
  const latest = computed(() => versions.data.value?.find(row=>row.active)?.version ?? versions.data.value?.reduce<number | null>((m, v) => (m === null || v.version > m ? v.version : m), null) ?? null)
  const book = useQuery({
    queryKey: ['price-book', latest],
    queryFn: () => unwrap(api.GET('/api/v1/price-books/{version}', { params: { path: { version: String(latest.value) } } })),
    enabled: computed(() => enabled() && latest.value !== null)
  })
  const content = computed(() => (book.data.value?.content ?? null) as { tiers?: Record<string, number>; models?: Record<string, unknown>; channels?: Record<string, { model: string }> } | null)
  const tiers = computed(() => Object.keys(content.value?.tiers ?? {}))
  return { versions, latest, book, content, tiers }
}
