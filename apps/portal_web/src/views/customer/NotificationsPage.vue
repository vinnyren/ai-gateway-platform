<script setup lang="ts">
/** 站内信：出账、到账、实名结果、余额与套餐提醒等通知。组织管理员的已验证邮箱同时收到邮件。 */
import { computed } from 'vue'
import { useMutation, useQueryClient } from '@tanstack/vue-query'

import { errorText } from '../../api/client'
import { useNotifications } from '../../composables/notifications'
import AlertSettingsCard from './AlertSettingsCard.vue'
import { useOrg } from '../../composables/org'
import { formatTime } from '../../format'

const queryClient = useQueryClient()
const { me, orgId, isAdmin } = useOrg()
const { list, markRead } = useNotifications(orgId)
const email = computed(() => me.data.value?.member?.email ?? null)

const read = useMutation({
  mutationFn: markRead,
  onSettled: () => queryClient.invalidateQueries({ queryKey: ['notifications'] })
})
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">通知</h1>
        <p class="text-sm text-muted-foreground">
          <template v-if="isAdmin && email">通知同时发送到你的邮箱 {{ email }}。</template>
          <template v-else-if="isAdmin">你的登录邮箱尚未验证，验证后会同时收到通知邮件。</template>
          <template v-else>账单与组织状态通知，组织管理员会同时收到邮件。</template>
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
