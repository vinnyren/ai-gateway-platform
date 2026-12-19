<script setup lang="ts">
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatCidrs, parseCidrs } from '../../cidrs'
import { formatMicros, formatTime, statusLabel } from '../../format'
import TokenCidrsAction from '../TokenCidrsAction.vue'

type Token = Schemas['CustomerTokenOut']

const queryClient = useQueryClient()
const { org, orgId } = useOrg()

const tokens = useQuery({
  queryKey: ['tokens', orgId],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/customer-orgs/{org_id}/tokens', {
        params: { path: { org_id: orgId.value as string } }
      })
    ),
  enabled: computed(() => orgId.value !== null)
})

const columns = [
  { accessorKey: 'alias', header: '名称' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'models', header: '可用模型' },
  { accessorKey: 'limit_daily_micros', header: '限额' },
  { accessorKey: 'allowed_cidrs', header: 'IP 白名单' },
  { accessorKey: 'created_at', header: '签发时间' },
  { accessorKey: 'id', header: '操作' }
]

const alias = ref('')
const cidrs = ref('')
const issuedKey = ref<string | null>(null)
const issue = useMutation({
  mutationFn: () =>
    unwrap(
      api.POST('/api/v1/customer-orgs/{org_id}/tokens', {
        params: { path: { org_id: orgId.value as string } },
        body: { alias: alias.value.trim(), allowed_cidrs: parseCidrs(cidrs.value) }
      })
    ),
  onSuccess: issued => {
    issuedKey.value = issued.key
    alias.value = ''
    cidrs.value = ''
    void queryClient.invalidateQueries({ queryKey: ['tokens'] })
  }
})

const revoke = useMutation({
  mutationFn: (token: Token) =>
    unwrap(api.POST('/api/v1/tokens/{token_id}/revoke', { params: { path: { token_id: token.id } } })),
  onSettled: () => queryClient.invalidateQueries({ queryKey: ['tokens'] })
})

function limits(t: Token): string {
  const parts = [
    t.limit_daily_micros != null ? `日 ${formatMicros(t.limit_daily_micros)}` : null,
    t.limit_monthly_micros != null ? `月 ${formatMicros(t.limit_monthly_micros)}` : null,
    t.limit_total_micros != null ? `总 ${formatMicros(t.limit_total_micros)}` : null
  ].filter(Boolean)
  return parts.length ? parts.join('，') : '不限'
}

async function copyKey() {
  if (issuedKey.value) await navigator.clipboard.writeText(issuedKey.value)
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <h1 class="text-xl font-semibold">令牌</h1>

    <SCard title="签发新令牌" description="令牌只在签发时显示一次，请立即妥善保存；泄露后请立即吊销。">
      <form class="flex flex-wrap items-end gap-2" @submit.prevent="issue.mutate()">
        <label class="flex flex-col gap-1 text-sm">
          名称
          <SInput v-model="alias" required :maxlength="100" placeholder="例如：生产环境" class="w-64" />
        </label>
        <label class="flex flex-col gap-1 text-sm">
          IP 白名单（选填，逗号分隔，留空不限）
          <SInput v-model="cidrs" placeholder="例如：203.0.113.0/24, 2001:db8::/32" class="w-96" />
        </label>
        <SButton
          type="submit"
          :loading="issue.isPending.value"
          :disabled="!alias.trim() || org.data.value?.status !== 'active'"
        >
          签发
        </SButton>
      </form>
      <SAlert v-if="issue.isError.value" class="mt-3" color="destructive" :description="errorText(issue.error.value)" />
    </SCard>

    <SAlert v-if="revoke.isError.value" color="destructive" :description="errorText(revoke.error.value)" />
    <SAlert v-if="tokens.isError.value" color="destructive" :description="errorText(tokens.error.value)" />
    <STable v-else :columns="columns" :data="tokens.data.value ?? []" :row-key="(row: Token) => row.id" :multiple="false">
      <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
      <template #models="{ row }">{{ row.models.length ? row.models.join('、') : '全部' }}</template>
      <template #limit_daily_micros="{ row }">{{ limits(row) }}</template>
      <template #allowed_cidrs="{ row }">{{ formatCidrs(row.allowed_cidrs) }}</template>
      <template #created_at="{ value }">{{ formatTime(String(value)) }}</template>
      <template #id="{ row }">
        <TokenCidrsAction
          v-if="row.status === 'active'"
          :token-id="row.id"
          :alias="row.alias"
          :cidrs="row.allowed_cidrs"
          @done="queryClient.invalidateQueries({ queryKey: ['tokens'] })"
        />
        <SPopconfirm
          v-if="row.status !== 'revoked'"
          title="吊销后使用该令牌的请求会立即失败，且不可恢复。"
          confirm-text="吊销"
          type="warning"
          @confirm="revoke.mutate(row)"
        >
          <template #trigger>
            <SButton size="sm" variant="ghost" color="destructive">吊销</SButton>
          </template>
        </SPopconfirm>
        <span v-else aria-hidden="true">—</span>
      </template>
      <template #empty><SEmpty title="还没有令牌" /></template>
    </STable>

    <SDialog
      :open="issuedKey !== null"
      title="令牌已签发"
      description="这是唯一一次显示完整令牌。关闭后无法再次查看。"
      @update:open="(open: boolean) => { if (!open) issuedKey = null }"
    >
      <div class="flex flex-col gap-3">
        <code class="break-all rounded bg-muted p-3 text-sm">{{ issuedKey }}</code>
        <SButton @click="copyKey">复制</SButton>
      </div>
    </SDialog>
  </section>
</template>
