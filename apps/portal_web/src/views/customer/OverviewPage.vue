<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import { webConfig } from '../../auth'
import { useOrg } from '../../composables/org'
import { formatMicros, statusLabel } from '../../format'
import ContactPhoneCard from './ContactPhoneCard.vue'

const { me, org, orgId, isAdmin } = useOrg()

const balance = useQuery({
  queryKey: ['balance', orgId],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/customer-orgs/{org_id}/balance', {
        params: { path: { org_id: orgId.value as string } }
      })
    ),
  enabled: computed(() => orgId.value !== null && isAdmin.value)
})

const config = useQuery({ queryKey: ['web-config'], queryFn: webConfig })
const gateway = computed(() => config.data.value?.gateway_base_url ?? '<网关地址>/v1')

const example = ref<HTMLElement | null>(null)
const feedback = ref('')
async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    feedback.value = '已复制到剪贴板'
  } catch {
    feedback.value = '请手动选中内容复制'
  }
}

const activity = useQuery({
  queryKey: ['usage-summary', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/usage-records', {
    params: { path: { org_id: orgId.value! }, query: { limit: 50 } }
  })),
  enabled: computed(() => orgId.value !== null),
  refetchInterval: 60000
})
const byModel = computed(() => {
  const counts = new Map<string, { model: string; calls: number; failed: number; cost: number }>()
  for (const item of activity.data.value ?? []) {
    const row = counts.get(item.model) ?? { model: item.model, calls: 0, failed: 0, cost: 0 }
    row.calls++
    if (!item.succeeded) row.failed++
    if (!item.plan_field) row.cost += item.bill_micros
    counts.set(item.model, row)
  }
  return [...counts.values()].sort((a, b) => b.calls - a.calls)
})
</script>

<template>
  <section class="flex flex-col gap-4">
    <h1 class="text-xl font-semibold">概览</h1>

    <div v-if="balance.data.value" class="grid gap-4 grid-cols-[repeat(auto-fill,minmax(180px,1fr))]">
      <SCard title="可用额度" description="余额＋授信剩余">
        <p class="text-2xl font-semibold tabular-nums">{{ formatMicros(balance.data.value.available_micros) }}</p>
      </SCard>
      <SCard title="实付余额">
        <p class="text-xl tabular-nums">{{ formatMicros(balance.data.value.paid_micros) }}</p>
      </SCard>
      <SCard title="赠送余额" description="不可退款">
        <p class="text-xl tabular-nums">{{ formatMicros(balance.data.value.gifted_micros) }}</p>
      </SCard>
      <SCard v-if="balance.data.value.credit_limit_micros > 0" title="授信额度" description="已用部分月结">
        <p class="text-xl tabular-nums">{{ formatMicros(balance.data.value.credit_limit_micros) }}</p>
        <p class="text-sm text-muted-foreground">应收 {{ formatMicros(balance.data.value.receivable_micros) }}</p>
      </SCard>
    </div>

    <SAlert v-if="balance.isError.value" color="destructive" :description="errorText(balance.error.value)" />
    <SCard title="模型用量" :description="`最近 ${activity.data.value?.length ?? 0} 次可见调用，费用不含套餐抵扣`">
      <SAlert v-if="activity.isError.value" color="destructive" :description="errorText(activity.error.value)" />
      <SSpinner v-else-if="activity.isPending.value" />
      <div v-else-if="byModel.length" class="grid gap-4">
        <div v-for="item in byModel" :key="item.model" class="grid gap-1">
          <div class="flex flex-wrap justify-between gap-2 text-sm">
            <strong class="break-all">{{ item.model }}</strong>
            <span class="tabular-nums">{{ item.calls }} 次 · 失败 {{ item.failed }} 次 · {{ formatMicros(item.cost) }}</span>
          </div>
          <progress :aria-label="item.model + ' 调用次数'" :value="item.calls" :max="activity.data.value?.length" class="w-full h-2" />
        </div>
      </div>
      <p v-else class="text-sm text-muted-foreground">尚无调用记录。签发令牌后，使用下方示例完成首次调用。</p>
      <RouterLink to="/console/usage" class="inline-block mt-3 text-sm text-primary">查看调用明细 →</RouterLink>
    </SCard>
    <SCard title="组织">
      <dl v-if="org.data.value" class="grid grid-cols-[8rem_1fr] gap-y-2 text-sm">
        <dt class="text-muted-foreground">状态</dt>
        <dd>{{ statusLabel(org.data.value.status) }}</dd>
        <dt class="text-muted-foreground">计费方式</dt>
        <dd>{{ statusLabel(org.data.value.billing_mode) }}</dd>
        <dt class="text-muted-foreground">价格等级</dt>
        <dd>{{ org.data.value.price_tier }}</dd>
        <dt class="text-muted-foreground">实名认证</dt>
        <dd>{{ org.data.value.kyc_status === 'verified' ? '已认证' : '未完成' }}</dd>
        <dt class="text-muted-foreground">我的角色</dt>
        <dd>{{ statusLabel(me.data.value?.member?.role ?? '') }}</dd>
        <dt class="text-muted-foreground">我的账号 ID</dt>
        <dd class="flex items-center gap-2">
          <code class="text-xs">{{ me.data.value?.subject }}</code>
          <SButton size="xs" variant="ghost" @click="copy(me.data.value?.subject ?? '')">复制</SButton>
        </dd>
      </dl>
      <p class="mt-2 text-xs text-muted-foreground">管理员添加你为成员时需要你的账号 ID。</p>
    </SCard>

    <ContactPhoneCard v-if="org.data.value" />

    <SCard title="接入" description="兼容 OpenAI 接口：把 base URL 换成下面的地址，用控制台签发的令牌作 API Key。">
      <pre class="overflow-x-auto rounded bg-muted p-3 text-xs"><code ref="example">curl {{ gateway }}/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "&lt;模型名&gt;", "messages": [{"role": "user", "content": "你好"}]}'</code></pre>
      <SButton class="mt-3" size="sm" variant="outline" @click="copy(example?.textContent ?? '')">复制示例</SButton>
    </SCard>
    <span role="status" class="text-sm">{{ feedback }}</span>
  </section>
</template>
