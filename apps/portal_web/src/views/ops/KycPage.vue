<script setup lang="ts">
/** 实名审核：核验接口不可用或未接入时由合规人工审核；查看完整证件号需填写理由并留痕。 */
import { ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Submission = Schemas['KycSubmissionOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const status = ref<'pending' | 'verified' | 'rejected' | 'all'>('pending')
const orgId = ref('')

const list = useQuery({
  queryKey: ['kyc-submissions', status, orgId],
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/kyc-submissions', {
        params: {
          query: {
            status: status.value === 'all' ? undefined : status.value,
            customer_org_id: orgId.value.trim() || undefined,
            limit: 200
          }
        }
      })
    )
})

const revealed = ref<Record<string, string>>({})
async function reveal(s: Submission, note: string) {
  const r = await unwrap(api.POST('/api/v1/kyc-submissions/{submission_id}/reveal', { params: { path: { submission_id: s.id } }, body: { note } }))
  revealed.value = { ...revealed.value, [s.id]: r.id_number }
}

const rejectReason = ref('')
async function decide(s: Submission, approve: boolean, note: string) {
  await unwrap(
    api.POST('/api/v1/kyc-submissions/{submission_id}/decision', {
      params: { path: { submission_id: s.id } },
      body: { approve, note, reason: approve ? '' : rejectReason.value.trim() }
    })
  )
  await queryClient.invalidateQueries({ queryKey: ['kyc-submissions'] })
}

const columns = [
  { accessorKey: 'subject_name', header: '主体' },
  { accessorKey: 'id_masked', header: '证件号' },
  { accessorKey: 'provider', header: '核验方式' },
  { accessorKey: 'status', header: '状态' },
  { accessorKey: 'created_at', header: '提交时间' },
  { accessorKey: 'id', header: '操作' }
]
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">实名审核</h1>
      <p class="text-sm text-muted-foreground">证件号默认脱敏；查看完整号码需填写理由，并记入审计日志。</p>
    </div>
    <div class="flex flex-wrap gap-2">
      <SSelect
        v-model="status"
        :items="[{ label: '待审核', value: 'pending' }, { label: '已通过', value: 'verified' }, { label: '已驳回', value: 'rejected' }, { label: '全部', value: 'all' }]"
        class="w-32"
        aria-label="状态"
      />
      <SInput v-model="orgId" placeholder="客户组织 ID" class="w-80" aria-label="客户组织 ID" clearable />
    </div>
    <SAlert v-if="list.isError.value" color="destructive" :description="errorText(list.error.value)" />
    <STable :columns="columns" :data="list.data.value ?? []" :row-key="(row: Submission) => row.id" :multiple="false">
      <template #subject_name="{ row }">
        <div class="flex flex-col">
          <span>{{ row.subject_name }}<span class="text-xs text-muted-foreground"> · {{ row.subject_type === 'enterprise' ? '企业' : '个人' }}</span></span>
          <span v-if="row.legal_rep_name" class="text-xs text-muted-foreground">法人 {{ row.legal_rep_name }}</span>
          <span class="font-mono text-xs text-muted-foreground">{{ row.customer_org_id }}</span>
        </div>
      </template>
      <template #id_masked="{ row }">
        <code class="text-xs">{{ revealed[row.id] ?? row.id_masked }}</code>
      </template>
      <template #status="{ row }">
        <STag size="sm" variant="soft" :color="statusColor(row.status)" :content="staffStatus(row.status)" />
        <div v-if="row.reason" class="text-xs text-muted-foreground">{{ row.reason }}</div>
      </template>
      <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #id="{ row }">
        <div class="flex gap-1">
          <ActionDialog
            v-if="can('kyc:reveal') && !revealed[row.id]"
            label="查看证件号"
            variant="ghost"
            field="查看理由"
            :action="(n: string) => reveal(row, n)"
          />
          <template v-if="can('kyc:review') && row.status === 'pending'">
            <ActionDialog label="通过" variant="ghost" color="success" field="审核备注" :action="(n: string) => decide(row, true, n)" />
            <ActionDialog
              label="驳回"
              variant="ghost"
              color="destructive"
              field="审核备注（内部）"
              :ready="rejectReason.trim() !== ''"
              :action="(n: string) => decide(row, false, n)"
              @open="rejectReason = ''"
            >
              <label class="flex flex-col gap-1 text-sm">驳回原因（客户可见）<SInput v-model="rejectReason" :maxlength="200" /></label>
            </ActionDialog>
          </template>
        </div>
      </template>
    </STable>
    <SEmpty v-if="list.data.value && list.data.value.length === 0" title="没有实名提交" />
  </section>
</template>
