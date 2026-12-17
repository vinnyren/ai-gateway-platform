<script setup lang="ts">
/** 通知：短信发送记录与黑名单、通知邮件发送记录。 */
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, send, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { staffStatus, statusColor } from '../../staff/labels'
import { useStaff } from '../../staff/perms'

type Status = 'pending' | 'sent' | 'failed' | 'skipped'

const { can } = useStaff()
const tabs = computed(() => [
  ...(can('sms:read') ? [{ value: 'sms', label: '短信' }] : []),
  ...(can('notification:read') ? [{ value: 'email', label: '通知邮件' }] : [])
])
const tab = ref(can('sms:read') ? 'sms' : 'email')
const status = ref<Status | 'all'>('all')
const orgId = ref('')
const query = computed(() => ({
  status: status.value === 'all' ? undefined : status.value,
  customer_org_id: orgId.value.trim() || undefined,
  limit: 200
}))
const emails = useQuery({
  queryKey: ['email-messages', status, orgId],
  queryFn: () => unwrap(api.GET('/api/v1/email-messages', { params: { query: query.value } })),
  enabled: computed(() => tab.value === 'email')
})
const messages = useQuery({
  queryKey: ['sms-messages', status, orgId],
  enabled: computed(() => tab.value === 'sms'),
  queryFn: () =>
    unwrap(
      api.GET('/api/v1/sms-messages', {
        params: { query: query.value }
      })
    )
})

const phones = ref('')
const parsePhones = () => phones.value.split(/[\s,，;；]+/).map(p => p.trim()).filter(Boolean)
const done = ref<string | null>(null)
async function blacklist(add: boolean, note: string) {
  const body = { phones: parsePhones(), note }
  await send(add ? api.POST('/api/v1/sms-blacklist', { body }) : api.POST('/api/v1/sms-blacklist/remove', { body }))
  done.value = `已${add ? '加入' : '移出'}黑名单 ${body.phones.length} 个号码`
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <div class="flex items-start justify-between gap-4">
      <div>
        <h1 class="text-xl font-semibold">通知</h1>
        <p class="text-sm text-muted-foreground">
          出账、授信暂停、冻结时同时发站内信、短信与通知邮件。手机号与邮箱只显示脱敏后的形式。
        </p>
      </div>
      <div v-if="tab === 'sms' && can('sms:manage')" class="flex gap-2">
        <ActionDialog label="加入黑名单" field="备注" :ready="parsePhones().length > 0" :action="(n: string) => blacklist(true, n)" @open="phones = ''">
          <label class="flex flex-col gap-1 text-sm">手机号（每行一个，最多 100 个）<STextarea v-model="phones" :autosize="{ minRows: 3, maxRows: 8 }" /></label>
        </ActionDialog>
        <ActionDialog label="移出黑名单" field="备注" :ready="parsePhones().length > 0" :action="(n: string) => blacklist(false, n)" @open="phones = ''">
          <label class="flex flex-col gap-1 text-sm">手机号（每行一个）<STextarea v-model="phones" :autosize="{ minRows: 3, maxRows: 8 }" /></label>
        </ActionDialog>
      </div>
    </div>
    <SAlert v-if="done" color="success" :description="done" />
    <STabs v-if="tabs.length > 1" v-model="tab" :items="tabs" />
    <div class="flex gap-2">
      <SSelect
        v-model="status"
        :items="[
          { label: '全部状态', value: 'all' },
          { label: '待发', value: 'pending' },
          { label: '已发送', value: 'sent' },
          { label: '失败', value: 'failed' },
          { label: '已跳过', value: 'skipped' }
        ]"
        class="w-32"
        aria-label="状态"
      />
      <SInput v-model="orgId" placeholder="客户组织 ID" class="w-80" aria-label="客户组织 ID" clearable />
    </div>
    <template v-if="tab === 'email'">
      <SAlert v-if="emails.isError.value" color="destructive" :description="errorText(emails.error.value)" />
      <STable
        :columns="[
          { accessorKey: 'created_at', header: '时间' },
          { accessorKey: 'kind', header: '类别' },
          { accessorKey: 'recipients_masked', header: '收件人' },
          { accessorKey: 'status', header: '状态' },
          { accessorKey: 'attempts', header: '尝试' },
          { accessorKey: 'error', header: '结果' }
        ]"
        :data="emails.data.value ?? []"
        :row-key="(r: Schemas['EmailMessageOut']) => r.id"
        :multiple="false"
      >
        <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
        <template #recipients_masked="{ row }">{{ row.recipients_masked.join('，') || '—' }}</template>
        <template #status="{ row }">
          <STag size="sm" variant="soft" :color="statusColor(row.status)" :content="staffStatus(row.status)" />
          <div v-if="row.sent_at" class="text-xs text-muted-foreground">{{ formatTime(row.sent_at) }}</div>
        </template>
        <template #error="{ row }">
          <span class="text-xs">{{ row.error ?? '' }}</span>
        </template>
      </STable>
    </template>
    <template v-else>
    <SAlert v-if="messages.isError.value" color="destructive" :description="errorText(messages.error.value)" />
    <STable
      :columns="[
        { accessorKey: 'created_at', header: '时间' },
        { accessorKey: 'template', header: '模板' },
        { accessorKey: 'phone_masked', header: '手机号' },
        { accessorKey: 'status', header: '状态' },
        { accessorKey: 'attempts', header: '尝试' },
        { accessorKey: 'error', header: '结果' }
      ]"
      :data="messages.data.value ?? []"
      :row-key="(r: Schemas['SmsMessageOut']) => r.id"
      :multiple="false"
    >
      <template #created_at="{ value }">{{ formatTime(value as string) }}</template>
      <template #status="{ row }">
        <STag size="sm" variant="soft" :color="statusColor(row.status)" :content="staffStatus(row.status)" />
        <div v-if="row.sent_at" class="text-xs text-muted-foreground">{{ formatTime(row.sent_at) }}</div>
      </template>
      <template #error="{ row }">
        <span class="text-xs">{{ row.error ?? row.result_code ?? '' }}</span>
      </template>
    </STable>
    </template>
  </section>
</template>
