import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { session } from '../../../auth'
import { site } from '../../../site'
import { useStaff } from '../../../staff/perms'
import { persist, type Change, request, available, reason, type Config, type Receipt } from './api'

export type State = {
  scope: {
    experiment: boolean
    projects: { id: string; name: string }[]
    department: string
    name: string
    project: string
    employee: string
    token: string
    models: string[]
    environment: string
  }
  config: Config
  history: Receipt[]
  ready: boolean
  busy: boolean
}
export const paths = {
  catalog: (alias: string) => ({ path: '/admin/catalog', query: { model: 'exp/' + alias } }),
  route: (alias: string) => ({ path: '/admin/routing', query: { target: alias } }),
  play: (route: string) => ({ path: '/admin/gateway', query: { play: route } }),
  usage: (channel: string, id?: string) => ({
    path: '/admin/insights',
    query: { channel, call: id }
  })
}

export function usePlans() {
  const { me } = useStaff()
  const has = (action: string) =>
    me.data.value?.global_permissions?.includes('personal_plan:' + action) === true
  const enabled = computed(() => site.internalControl && session.realm === 'staff' && has('read'))
  const manage = computed(() => enabled.value && has('manage'))
  const invoke = computed(() => enabled.value && has('invoke'))
  const client = useQueryClient()
  const key = computed(() => ['personal-plans', session.user?.profile.sub])
  const query = useQuery({
    queryKey: key,
    queryFn: () => request<State>(),
    enabled,
    retry: false,
    gcTime: 0,
    refetchInterval: (q) => (q.state.data?.busy ? 3000 : false),
    refetchOnWindowFocus: true
  })
  const state = computed(() => (enabled.value && !query.error.value ? query.data.value : undefined))
  const config = computed(() => state.value?.config)
  const records = computed(() => state.value?.history ?? [])
  const working = ref(false)
  const busy = computed(() => working.value || !!state.value?.busy)
  const message = ref('')
  const failed = ref(false)
  const error = computed(() =>
    query.error.value ? '个人套餐加载失败，请刷新或核对角色权限。' : failed.value ? message.value : ''
  )
  const usable = computed(() => invoke.value && !!state.value?.ready && !busy.value)
  const options = computed(() => {
    const c = config.value
    if (!c) return []
    return Object.entries(c.routes)
      .filter(
        ([id, r]) =>
          r.enabled &&
          c.channels[r.alias]?.mine &&
          available(c, r.alias) &&
          state.value?.scope.models.includes(id) &&
          state.value.scope.models.includes('exp/' + r.alias)
      )
      .map(([id, r]) => ({ id, alias: r.alias, ...c.models[r.alias] }))
  })
  async function perform<T>(action: () => Promise<T>) {
    if (working.value) return
    working.value = true
    failed.value = false
    message.value = ''
    try {
      return await action()
    } catch (e) {
      failed.value = true
      message.value =
        e instanceof Error && !(e instanceof TypeError) ? e.message : '连接中断，请核对调用记录后再操作。'
      await query.refetch()
    } finally {
      working.value = false
    }
  }
  async function mutate(fn: () => Promise<unknown>) {
    return perform(async () => {
      await fn()
      await query.refetch()
      await Promise.all(
        ['channels', 'product-desk', 'model-listings', 'routing', 'dept-tokens'].map((key) =>
          client.invalidateQueries({ queryKey: [key] })
        )
      )
      return true
    })
  }
  function save(data: Change, revision: number) {
    return perform(async () => {
      if (!config.value) return false
      await persist(config.value, data, revision)
      await query.refetch()
      await Promise.all(
        ['channels', 'product-desk', 'model-listings', 'routing'].map((key) =>
          client.invalidateQueries({ queryKey: [key] })
        )
      )
      message.value = '已保存，当前配置已更新'
      return true
    })
  }
  async function updateReports() {
    await Promise.all(
      ['model-insights', 'request-traffic'].map((key) => client.invalidateQueries({ queryKey: [key] }))
    )
  }
  function run(action: 'test' | 'play', target: string, prompt: string) {
    return perform(async () => {
      const result = await request<{ config: Config; row: Receipt; reply: string }>('/run', {
        revision: config.value?.revision,
        action,
        target,
        prompt,
        id: crypto.randomUUID().replaceAll('-', '')
      })
      const { row } = result
      message.value = row.model + ' · ' + reason(row)
      failed.value = !!row.error
      await query.refetch()
      await updateReports()
      await client.invalidateQueries({ queryKey: ['product-desk'] })
      return result
    })
  }
  function sync() {
    return perform(async () => {
      await request('/sync', {})
      await query.refetch()
      await updateReports()
      if (records.value.some((r) => !r.link)) throw new Error('部分索引仍待同步，不影响已保留的记录。')
      message.value = '索引已同步'
    })
  }
  return {
    config,
    records,
    state,
    options,
    manage,
    invoke,
    usable,
    busy,
    save,
    mutate,
    run,
    sync,
    error,
    message,
    refresh: () => query.refetch()
  }
}
