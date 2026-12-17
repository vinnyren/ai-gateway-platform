<script setup lang="ts">
/** 兑换码：批量生成须审批；明文码只能导出一次，之后库里只留哈希。 */
import { computed, reactive, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, download, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { parseAmount } from '../../staff/money'
import { useStaff } from '../../staff/perms'

type Batch = Schemas['RedeemBatchOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const batches = useQuery({ queryKey: ['redeem-batches'], queryFn: () => unwrap(api.GET('/api/v1/redeem-batches')) })

const form = reactive({ face: '', quantity: 100 as number | null, nature: 'gifted' as 'paid' | 'gifted', expires: '', memo: '' })
const faceMicros = computed(() => parseAmount(form.face))
async function requestBatch(reason: string) {
  await unwrap(
    api.POST('/api/v1/redeem-batches/requests', {
      body: {
        face_value_micros: faceMicros.value as number,
        quantity: form.quantity as number,
        fund_nature: form.nature,
        expires_at: new Date(form.expires).toISOString(),
        memo: form.memo.trim(),
        reason
      }
    })
  )
}

const exportError = ref<string | null>(null)
async function exportBatch(b: Batch) {
  exportError.value = null
  try {
    await download(`/api/v1/redeem-batches/${b.id}/export`, `redeem-${b.id}.csv`, 'POST')
  } catch (e) {
    exportError.value = errorText(e)
  }
  await queryClient.invalidateQueries({ queryKey: ['redeem-batches'] })
}

const columns = [
  { accessorKey: 'memo', header: '批次' },
  { accessorKey: 'face_value_micros', header: '面值' },
  { accessorKey: 'quantity', header: '数量' },
  { accessorKey: 'fund_nature', header: '资金性质' },
  { accessorKey: 'expires_at', header: '有效期至' },
  { accessorKey: 'exported_at', header: '导出' },
  { accessorKey: 'id', header: '' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">兑换码</h1>
        <p class="text-sm text-muted-foreground">明文码只能导出一次，请妥善保管导出的 CSV。</p>
      </div>
      <ActionDialog
        v-if="can('redeem:request')"
        label="申请生成"
        variant="solid"
        title="申请生成兑换码"
        description="提交后需另一位有审批权限的同事批准。"
        :ready="faceMicros != null && (form.quantity ?? 0) > 0 && form.expires !== '' && form.memo.trim() !== ''"
        :action="requestBatch"
      >
        <label class="flex flex-col gap-1 text-sm">面值（元）<SInput v-model="form.face" /></label>
        <label class="flex flex-col gap-1 text-sm">数量<SInputNumber v-model="form.quantity" :min="1" :max="10000" /></label>
        <label class="flex flex-col gap-1 text-sm">
          资金性质
          <SSelect v-model="form.nature" :items="[{ label: '赠送', value: 'gifted' }, { label: '已收款（实付）', value: 'paid' }]" />
        </label>
        <label class="flex flex-col gap-1 text-sm">有效期至<input v-model="form.expires" type="datetime-local" class="h-9 rounded border bg-card px-2" /></label>
        <label class="flex flex-col gap-1 text-sm">批次说明<SInput v-model="form.memo" :maxlength="200" /></label>
      </ActionDialog>
    </div>
    <SAlert v-if="batches.isError.value" color="destructive" :description="errorText(batches.error.value)" />
    <SAlert v-if="exportError" color="destructive" :description="exportError" />
    <STable :columns="columns" :data="batches.data.value ?? []" :row-key="(row: Batch) => row.id" :multiple="false">
      <template #memo="{ row }">
        <div class="flex flex-col">
          <span>{{ row.memo }}</span>
          <span class="text-xs text-muted-foreground">{{ formatTime(row.created_at) }}</span>
        </div>
      </template>
      <template #face_value_micros="{ value }">{{ formatMicros(Number(value)) }}</template>
      <template #fund_nature="{ value }">{{ value === 'paid' ? '实付' : '赠送' }}</template>
      <template #expires_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #exported_at="{ row }">
        <span v-if="row.exported_at">{{ formatTime(row.exported_at) }}</span>
        <span v-else class="text-muted-foreground">未导出</span>
      </template>
      <template #id="{ row }">
        <SPopconfirm
          v-if="!row.exported_at && can('redeem:export')"
          title="明文码只能导出这一次，确认现在导出？"
          confirm-text="导出"
          type="warning"
          @confirm="exportBatch(row)"
        >
          <template #trigger><SButton size="sm" variant="ghost">导出</SButton></template>
        </SPopconfirm>
      </template>
    </STable>
  </section>
</template>
