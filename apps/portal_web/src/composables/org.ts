import { computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { ApiError, api, unwrap } from '../api/client'
import { session } from '../auth'

export function useMe() {
  return useQuery({
    queryKey: ['me'],
    retry: (count, e) => !(e instanceof ApiError && e.status === 401) && count < 3,
    queryFn: () => unwrap(api.GET('/api/v1/me')),
    enabled: computed(() => session.user !== null)
  })
}

/** 当前客户成员所在的组织；员工或未注册组织时为 null。 */
export function useOrg() {
  const me = useMe()
  const orgId = computed(() => me.data.value?.member?.customer_org_id ?? null)
  const isAdmin = computed(() => me.data.value?.member?.role === 'org_admin')
  const org = useQuery({
    queryKey: ['org', orgId],
    queryFn: () =>
      unwrap(
        api.GET('/api/v1/customer-orgs/{org_id}', {
          params: { path: { org_id: orgId.value as string } }
        })
      ),
    enabled: computed(() => orgId.value !== null)
  })
  return { me, orgId, isAdmin, org }
}
