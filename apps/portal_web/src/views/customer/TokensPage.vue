<script setup lang="ts">
import { useRoute } from 'vue-router'
import ModelScope from "../ModelScope.vue"
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatCidrs, parseCidrs } from '../../cidrs'
import { formatMicros, formatTime, statusLabel } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { parseAmount, toYuanInput } from '../../staff/money'
import { EXPIRY_OPTIONS, expiresAt, formatExpiry } from '../../tokens'
import KeyImpact from '../KeyImpact.vue'
import TokenCidrsAction from '../TokenCidrsAction.vue'

type Token = Schemas['CustomerTokenOut']

const route=useRoute()
const queryClient = useQueryClient()
const { org, orgId, isAdmin } = useOrg()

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
  { accessorKey: 'expires_at', header: '有效期至' },
  { accessorKey: 'id', header: '操作' }
]

const alias = ref('')
const cidrs = ref('')
const models = ref('')
const expiry = ref('0')
const environment = ref<'test' | 'prod'>('test')
const group = ref('')
const short = ref(false)
const minutes = ref(15)
const issuedKey = ref<string | null>(null)
const issue = useMutation({
  mutationFn: async () => {
    const issued = await unwrap(
      api.POST('/api/v1/customer-orgs/{org_id}/tokens', {
        params: { path: { org_id: orgId.value as string } },
        body: { alias: alias.value.trim(), models: models.value.split(/[，,\s]+/).filter(Boolean), allowed_cidrs: parseCidrs(cidrs.value),
          expires_at: short.value ? null : expiresAt(expiry.value),
          ttl_minutes: short.value ? minutes.value : null, environment: environment.value, group_name: group.value.trim() || null }
      })
    )
    // 明文只留在一次性展示区，不写入 Query 的 mutation 缓存。
    issuedKey.value = issued.key
  },
  onSuccess: () => {
    alias.value = ''
    cidrs.value = ''
    models.value = ''
    expiry.value = '0'
    short.value = false
    minutes.value = 15
    group.value = ''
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

// ---- 令牌限额（组织管理员自设；空表示不限） ----
const limitForm = ref({ daily: '', monthly: '', total: '' })
function editLimits(t: Token) {
  limitForm.value = { daily: toYuanInput(t.limit_daily_micros), monthly: toYuanInput(t.limit_monthly_micros), total: toYuanInput(t.limit_total_micros) }
}
const parsedLimits = computed(() => ({
  daily: parseAmount(limitForm.value.daily),
  monthly: parseAmount(limitForm.value.monthly),
  total: parseAmount(limitForm.value.total)
}))
const limitsValid = computed(() => Object.values(parsedLimits.value).every(v => v !== null))
async function saveLimits(t: Token, note: string) {
  const l = parsedLimits.value
  await unwrap(
    api.PUT('/api/v1/customer-orgs/{org_id}/tokens/{token_id}/limits', {
      params: { path: { org_id: orgId.value as string, token_id: t.id } },
      body: { daily_micros: l.daily ?? null, monthly_micros: l.monthly ?? null, total_micros: l.total ?? null, note }
    })
  )
  await queryClient.invalidateQueries({ queryKey: ['tokens'] })
}

async function copyKey() {
  if (issuedKey.value) await navigator.clipboard.writeText(issuedKey.value)
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <h1 class="text-xl font-semibold">令牌</h1>

    <SCard title="签发新令牌" description="令牌只在签发时显示一次，请立即妥善保存；泄露后请立即吊销。">
      <p class="mb-3 text-sm text-muted-foreground">名称用于识别应用，请勿填写密钥。填写模型名后，仅允许调用列表内已授权的模型。IP 白名单校验应用访问网关时的出口地址。有效期从签发时开始，到期后须更新应用凭据。</p>
      <form class="flex flex-wrap items-end gap-2" @submit.prevent="issue.mutate()">
        <label class="flex flex-col gap-1 text-sm">
          名称
          <SInput v-model="alias" required :maxlength="100" placeholder="例如：生产环境" class="w-64" />
        </label>
        <ModelScope label="模型白名单" :org-id="orgId" hint="留空继承持有人的组织、团队和个人产品权限。临时令牌需指定模型。" v-model="models" class="w-72 max-w-full" />
        <label class="flex flex-col gap-1 text-sm">
          IP 白名单（选填，逗号分隔，留空不限）
          <SInput v-model="cidrs" placeholder="例如：203.0.113.0/24, 2001:db8::/32" class="w-96" />
        </label>
        <label class="flex flex-col gap-1 text-sm">
          环境
          <SSelect v-model="environment" :items="[{ label: '测试', value: 'test' }, { label: '生产', value: 'prod' }]" class="w-32" />
        </label>
        <label class="flex flex-col gap-1 text-sm">应用分组（选填）
          <SInput v-model="group" :maxlength="40" placeholder="例如 search-api" />
        </label>
        <SCheckbox v-model="short" label="临时凭证" />
        <label v-if="short" class="flex flex-col gap-1 text-sm">有效分钟数
          <input class="w-32 rounded border bg-card p-2" v-model.number="minutes" required type="number" min="1" max="60" />
        </label>
        <label v-else class="flex flex-col gap-1 text-sm">
          有效期
          <SSelect v-model="expiry" :items="EXPIRY_OPTIONS" class="w-32" />
        </label>
        <SButton
          type="submit"
          :loading="issue.isPending.value"
          :disabled="!alias.trim() || (short && !models.trim()) || org.data.value?.status !== 'active'"
        >
          签发
        </SButton>
      </form>
      <p class="mt-3 text-xs text-muted-foreground">测试和生产分别签发令牌。财务可在客户管理的预算版本页按环境或应用分组分别限额，组织钱包共享。分组名限 40 个英文字母、数字、点、短横线或下划线。临时凭证仅允许指定模型，1 至 60 分钟后失效，可提前吊销。</p>
      <SAlert v-if="issue.isError.value" class="mt-3" color="destructive" :description="errorText(issue.error.value)" />
    </SCard>

    <SAlert v-if="revoke.isError.value" color="destructive" :description="errorText(revoke.error.value)" />
    <SAlert v-if="tokens.isError.value" color="destructive" :description="errorText(tokens.error.value)" />
    <STable v-else :columns="columns" :data="(tokens.data.value ?? []).filter(t=>!route.query.token||route.query.token===t.id)" :row-key="(row: Token) => row.id" :multiple="false">
      <template #alias="{ row }">
        {{ row.alias }}
        <p class="text-xs text-muted-foreground">{{ row.environment === 'test' ? '测试' : row.environment === 'prod' ? '生产' : '未分类' }} {{ row.group_name }} {{ row.temporary ? '· 临时' : '' }}</p>
      </template>
      <template #status="{ value }">{{ statusLabel(String(value)) }}</template>
      <template #models="{ row }">{{ row.models.length ? row.models.join('、') : '继承持有人授权' }}</template>
      <template #limit_daily_micros="{ row }">{{ limits(row) }}</template>
      <template #allowed_cidrs="{ row }">{{ formatCidrs(row.allowed_cidrs) }}</template>
      <template #created_at="{ value }">{{ formatTime(String(value)) }}</template>
      <template #expires_at="{ row }">{{ formatExpiry(row.expires_at) }}</template>
      <template #id="{ row }">
        <ActionDialog
          v-if="isAdmin && row.status === 'active'"
          label="限额"
          :title="`令牌限额：${row.alias}`"
          description="单令牌按实际扣费累计，套餐内调用不计。每日和每月额度按北京时间重置，累计额度不重置。任一上限触发都会限制调用。留空表示不设置该项上限。"
          field="说明"
          confirm-text="保存"
          variant="ghost"
          :ready="limitsValid"
          :action="(note: string) => saveLimits(row, note)"
          @open="editLimits(row)"
        >
          <label class="flex flex-col gap-1 text-sm">日限额（元）<SInput v-model="limitForm.daily" inputmode="decimal" /></label>
          <label class="flex flex-col gap-1 text-sm">月限额（元）<SInput v-model="limitForm.monthly" inputmode="decimal" /></label>
          <label class="flex flex-col gap-1 text-sm">累计限额（元）<SInput v-model="limitForm.total" inputmode="decimal" /></label>
        </ActionDialog>
        <KeyImpact :token="row" @done="queryClient.invalidateQueries({ queryKey: ['tokens'] })" />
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
    <RouterLink v-if="route.query.token" class="underline" to="/admin/my/tokens">查看全部令牌</RouterLink>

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
