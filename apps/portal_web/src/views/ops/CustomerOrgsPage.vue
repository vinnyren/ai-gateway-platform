<script setup lang="ts">
/** 客户组织：列表 + 详情抽屉（开户、价格等级、授信、调账、冻结与解冻、成员与令牌）。 */
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime, statusLabel } from '../../format'
import { staffStatus, statusColor } from '../../staff/labels'
import CustomerOrgDetail from './CustomerOrgDetail.vue'

type Org = Schemas['CustomerOrgOut']

const orgs = useQuery({ queryKey: ['customer-orgs'], queryFn: () => unwrap(api.GET('/api/v1/customer-orgs')) })

const q = ref('')
const status = ref('all')
const rows = computed(() =>
  (orgs.data.value ?? []).filter(
    o =>
      (status.value === 'all' || o.status === status.value) &&
      (!q.value.trim() || o.name.includes(q.value.trim()) || o.id.startsWith(q.value.trim()))
  )
)
const selected = ref<string | null>(null)

const columns = [
  { accessorKey: 'name', header: '组织' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'kyc_status', header: '实名' },
  { accessorKey: 'billing_mode', header: '计费' },
  { accessorKey: 'price_tier', header: '价格等级' },
  { accessorKey: 'credit_limit_micros', header: '授信额度' },
  { accessorKey: 'created_at', header: '注册时间' },
  { accessorKey: 'id', header: '' }
]
const STATUS_ITEMS = [
  { label: '全部状态', value: 'all' },
  { label: '待开户', value: 'pending' },
  { label: '正常', value: 'active' },
  { label: '冻结', value: 'frozen' },
  { label: '逾期停用', value: 'overdue_suspended' },
  { label: '已关闭', value: 'closed' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <h1 class="text-xl font-semibold">客户组织</h1>
    <div class="flex flex-wrap gap-2">
      <SInput v-model="q" placeholder="组织名称或 ID" class="w-64" aria-label="搜索" clearable />
      <SSelect v-model="status" :items="STATUS_ITEMS" class="w-36" aria-label="状态" />
    </div>
    <SAlert v-if="orgs.isError.value" color="destructive" :description="errorText(orgs.error.value)" />
    <STable :columns="columns" :data="rows" :row-key="(row: Org) => row.id" :multiple="false">
      <template #name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.name }}</span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.id }}</span>
        </div>
      </template>
      <template #status="{ value }">
        <STag size="sm" variant="soft" :color="statusColor(String(value))" :content="statusLabel(String(value))" />
      </template>
      <template #kyc_status="{ value }">{{ staffStatus(String(value)) }}</template>
      <template #billing_mode="{ value }">{{ statusLabel(String(value)) }}</template>
      <template #credit_limit_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
      <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #id="{ row }"><SButton size="sm" variant="ghost" @click="selected = row.id">管理</SButton></template>
    </STable>
    <SEmpty v-if="orgs.data.value && rows.length === 0" title="没有符合条件的客户组织" />

    <SDrawer
      :open="selected !== null"
      side="right"
      class="w-full sm:max-w-4xl"
      title="客户组织详情"
      :show-fullscreen="false"
      :show-confirm="false"
      @update:open="(v: boolean) => { if (!v) selected = null }"
    >
      <CustomerOrgDetail v-if="selected" :org-id="selected" />
    </SDrawer>
  </section>
</template>
