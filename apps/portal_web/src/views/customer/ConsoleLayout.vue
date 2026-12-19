<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { useMutation, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import { login, session } from '../../auth'
import { useNotifications } from '../../composables/notifications'
import { useOrg } from '../../composables/org'
import { statusLabel } from '../../format'

const route = useRoute()
const queryClient = useQueryClient()
const { me, org, orgId, isAdmin } = useOrg()
const { list: notifications } = useNotifications(orgId)
const unread = computed(() => notifications.data.value?.unread ?? 0)

const nav = computed(() => [
  { to: '/console', label: '概览' },
  { to: '/console/models', label: '模型广场' },
  { to: '/console/tokens', label: '令牌' },
  { to: '/console/usage', label: '调用明细' },
  { to: '/console/notifications', label: '通知', badge: true },
  ...(isAdmin.value
    ? [
        { to: '/console/billing', label: '充值与账单' },
        { to: '/console/members', label: '成员' },
        { to: '/console/kyc', label: '实名认证' }
      ]
    : [])
])

const NOTICES: Record<string, string> = {
  pending: '组织尚未开户：完成实名认证后，由平台运营开户，开户后才能签发令牌。',
  frozen: '组织因内容安全违规被冻结，全部调用已暂停，请联系平台运营复核。',
  overdue_suspended: '月结账单逾期未结清，授信额度已暂停，仅可使用余额。结清后自动恢复。',
  closed: '组织已关闭。'
}

const copied = ref('')
async function copySubject() {
  try {
    await navigator.clipboard.writeText(me.data.value!.subject)
    copied.value = '账号 ID 已复制'
  } catch {
    copied.value = '请手动选中账号 ID 复制'
  }
}
const orgName = ref('')
const displayName = ref('')
const signup = useMutation({
  mutationFn: () =>
    unwrap(
      api.POST('/api/v1/customer-orgs', {
        body: { org_name: orgName.value.trim(), display_name: displayName.value.trim() }
      })
    ),
  onSuccess: () => queryClient.invalidateQueries({ queryKey: ['me'] })
})
</script>

<template>
  <div v-if="!session.ready" class="flex justify-center py-16"><SSpinner /></div>

  <SCard
    v-else-if="!session.user"
    class="mx-auto mt-16 max-w-md"
    title="客户控制台"
    description="登录后管理令牌、查看用量与账单。还没有账号可在登录页注册。"
  >
    <SButton @click="login('customer', route.fullPath)">登录 / 注册</SButton>
  </SCard>

  <SAlert
    v-else-if="session.realm !== 'customer'"
    color="warning"
    title="当前登录的是员工账号"
    description="客户控制台只对客户账号开放，请退出后用客户账号登录。"
  />

  <div v-else-if="me.isPending.value" class="flex justify-center py-16"><SSpinner /></div>
  <SAlert v-else-if="me.isError.value" color="destructive" :description="errorText(me.error.value)" />

  <SCard
    v-else-if="!me.data.value?.member"
    class="mx-auto mt-16 max-w-md"
    title="注册客户组织"
    description="你将成为该组织的管理员。注册后需完成实名认证，由平台开户后即可使用。"
  >
    <div class="mb-5 grid gap-2 rounded-lg bg-muted p-3 text-sm">
      <strong>加入已有组织</strong>
      <span>将账号 ID 发给组织管理员，添加成员后刷新本页。</span>
      <code class="break-all">{{ me.data.value?.subject }}</code>
      <SButton size="sm" variant="outline" @click="copySubject">复制账号 ID</SButton>
      <span role="status">{{ copied }}</span>
    </div>
    <form class="flex flex-col gap-3" @submit.prevent="signup.mutate()">
      <label class="flex flex-col gap-1 text-sm">
        组织名称（与实名主体一致）
        <SInput v-model="orgName" required :maxlength="200" />
      </label>
      <label class="flex flex-col gap-1 text-sm">
        你的称呼
        <SInput v-model="displayName" required :maxlength="100" />
      </label>
      <SAlert v-if="signup.isError.value" color="destructive" :description="errorText(signup.error.value)" />
      <SButton type="submit" :loading="signup.isPending.value" :disabled="!orgName.trim() || !displayName.trim()">
        注册
      </SButton>
    </form>
  </SCard>

  <div v-else class="flex gap-6">
    <nav class="flex w-40 shrink-0 flex-col gap-1" aria-label="客户控制台">
      <div class="px-3 pb-2 text-sm font-medium">{{ org.data.value?.name ?? '…' }}</div>
      <SButton
        v-for="item in nav"
        :key="item.to"
        :as="RouterLink"
        :to="item.to"
        variant="ghost"
        class="justify-start"
        exact-active-class="bg-primary/10"
      >
        {{ item.label }}
        <STag
          v-if="item.badge && unread"
          size="sm"
          variant="solid"
          color="destructive"
          class="ml-auto"
          :content="unread > 99 ? '99+' : String(unread)"
          :aria-label="`${unread} 条未读`"
        />
      </SButton>
    </nav>
    <div class="flex min-w-0 flex-1 flex-col gap-4">
      <SAlert
        v-if="org.data.value && NOTICES[org.data.value.status]"
        :color="org.data.value.status === 'pending' ? 'info' : 'warning'"
        :title="statusLabel(org.data.value.status)"
        :description="NOTICES[org.data.value.status]"
      />
      <RouterView />
    </div>
  </div>
</template>
