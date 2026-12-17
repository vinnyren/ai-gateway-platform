import { computed, type Ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, send, unwrap } from '../api/client'

/** 本组织的站内信与当前成员的未读数；一分钟刷新一次，供导航角标与通知页共用。 */
export function useNotifications(orgId: Ref<string | null>) {
  const path = computed(() => ({ path: { org_id: orgId.value as string } }))
  const list = useQuery({
    queryKey: ['notifications', orgId],
    queryFn: () =>
      unwrap(api.GET('/api/v1/customer-orgs/{org_id}/notifications', { params: path.value })),
    enabled: computed(() => orgId.value !== null),
    refetchInterval: 60_000
  })
  const markRead = () =>
    send(api.POST('/api/v1/customer-orgs/{org_id}/notifications/read', { params: path.value }))
  return { list, markRead }
}
