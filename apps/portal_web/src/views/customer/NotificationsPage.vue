<script setup lang="ts">
/** 站内信：出账、到账、实名结果、余额与套餐提醒等通知。组织管理员的已验证邮箱同时收到邮件。 */
import { computed } from 'vue'
import { useMutation, useQueryClient } from '@tanstack/vue-query'

import { errorText } from '../../api/client'
import { useNotifications } from '../../composables/notifications'
import RiskAlerts from './RiskAlerts.vue'
import AlertSettingsCard from './AlertSettingsCard.vue'
import { useOrg } from '../../composables/org'
import { formatTime } from '../../format'

const queryClient = useQueryClient()
const { me, orgId, isAdmin } = useOrg()
const { list, markRead } = useNotifications(orgId)
const email = computed(() => me.data.value?.member?.email ?? null)

const read = useMutation({
  mutationFn: markRead,
  onSettled: () => Promise.all(['notifications','risk-alerts'].map(k => queryClient.invalidateQueries({ queryKey: [k] })))
})
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">通知</h1>
        <p class="text-sm text-muted-foreground">
          <template v-if="isAdmin && email">启用邮件投递的通知会发给 {{ email }}。</template>
          <template v-else-if="isAdmin">请先验证登录邮箱，才能接收已启用的通知邮件。</template>
          <template v-else>查看本组织的账单与状态通知。</template>
        </p>
      </div>
      <SButton
        variant="outline"
        :disabled="!list.data.value?.unread"
        :loading="read.isPending.value"
        @click="read.mutate()"
      >
        全部标为已读
      </SButton>
    </div>
    <AlertSettingsCard />
    <RiskAlerts v-if="isAdmin" />
    <SAlert v-if="list.isError.value" color="destructive" :description="errorText(list.error.value)" />
    <SAlert v-if="read.isError.value" color="destructive" :description="errorText(read.error.value)" />
    <div v-if="list.isPending.value" class="flex justify-center py-8"><SSpinner /></div>
    <SEmpty v-else-if="!list.data.value?.items.length" title="暂无通知" />
    <ul v-else class="flex flex-col gap-2" aria-label="通知列表">
      <li v-for="item in list.data.value.items" :key="item.id">
        <SCard>
          <div class="flex items-start justify-between gap-4">
            <div class="flex flex-col gap-1">
              <div class="flex items-center gap-2 font-medium">
                {{ item.title }}
                <STag v-if="item.unread" size="sm" variant="soft" color="primary" content="未读" />
              </div>
              <p class="text-sm">{{ item.body }}</p>
              <RouterLink v-if="isAdmin && ['billing_digest','budget_threshold','export_ready'].includes(item.kind)"
                class="text-primary text-sm" to="/admin/my/billing">查看账单和预算</RouterLink>
            </div>
            <time class="shrink-0 text-xs text-muted-foreground" :datetime="item.created_at">
              {{ formatTime(item.created_at) }}
            </time>
          </div>
        </SCard>
      </li>
    </ul>
  </section>
</template>
