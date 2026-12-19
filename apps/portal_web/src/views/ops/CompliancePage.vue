<script setup lang="ts">
/** 合规前置项（方案 P2-10）：逐项签核，全部签核后才能打开开户开关。 */
import { ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { site } from '../../site'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'

type Item = Schemas['ChecklistItemOut']

const queryClient = useQueryClient()
const { can } = useStaff()
const checklist = useQuery({ queryKey: ['compliance-checklist'], queryFn: () => unwrap(api.GET('/api/v1/compliance/checklist')) })
const onboarding = useQuery({ queryKey: ['onboarding'], queryFn: () => unwrap(api.GET('/api/v1/onboarding')) })

const refresh = () =>
  Promise.all([
    queryClient.invalidateQueries({ queryKey: ['compliance-checklist'] }),
    queryClient.invalidateQueries({ queryKey: ['governance-retention'] }),
    queryClient.invalidateQueries({ queryKey: ['onboarding'] })
  ])

const expires = ref('')
const reference = ref('')
const value = ref<number | null>(null)
function prepare(item: Item) {
  expires.value = item.expires_at ? new Date(new Date(item.expires_at).getTime() + 28800000).toISOString().slice(0, 19) : ''
  reference.value = item.reference ?? ''
  value.value = item.value ?? null
}
async function sign(item: Item, note: string) {
  await unwrap(
    api.PUT('/api/v1/compliance/checklist/{item}', {
      params: { path: { item: item.key } },
      body: { note, expires_at: expires.value ? expires.value + '+08:00' : null, reference: reference.value.trim(), value: item.numeric ? value.value : null }
    })
  )
  await refresh()
}
async function revoke(item: Item, note: string) {
  await unwrap(api.POST('/api/v1/compliance/checklist/{item}/revoke', { params: { path: { item: item.key } }, body: { note } }))
  await refresh()
}
async function setOnboarding(enabled: boolean, note: string) {
  await unwrap(api.PUT('/api/v1/onboarding', { body: { enabled, note } }))
  await refresh()
}
</script>

<template>
  <section class="flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">合规与开户</h1>
      <p class="text-sm text-muted-foreground">对外开户前须完成全部合规前置项签核；撤销任一项会自动关闭开户开关。</p>
    </div>
    <SAlert v-if="checklist.isError.value" color="destructive" :description="errorText(checklist.error.value)" />

    <SCard v-if="onboarding.data.value && checklist.data.value" title="开户开关">
      <div class="flex flex-wrap items-center gap-3">
        <STag
          :color="onboarding.data.value.enabled ? 'success' : 'secondary'"
          variant="soft"
          :content="onboarding.data.value.enabled ? '已开放客户开户' : '未开放客户开户'"
        />
        <span v-if="!checklist.data.value.ready" class="text-sm text-muted-foreground">
          尚缺：{{ checklist.data.value.missing.join('、') }}
        </span>
        <template v-if="can('onboarding:manage')">
          <ActionDialog
            v-if="!onboarding.data.value.enabled"
            label="开放开户"
            field="备注"
            :disabled="!checklist.data.value.ready"
            :action="(n: string) => setOnboarding(true, n)"
          />
          <ActionDialog v-else label="关闭开户" color="destructive" field="备注" :action="(n: string) => setOnboarding(false, n)" />
        </template>
      </div>
      <SAlert
        v-if="checklist.data.value.retention_mismatch"
        class="mt-3"
        color="warning"
        :description="`签核的日志留存月数与系统配置（${checklist.data.value.retention_months} 个月）不一致，请复核。`"
      />
    </SCard>

    <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
      <SCard v-for="item in checklist.data.value?.items ?? []" :key="item.key" :title="item.title">
        <div class="flex flex-col gap-2 text-sm">
          <STag class="self-start" size="sm" variant="soft" :color="item.signed ? 'success' : 'warning'" :content="item.signed ? '已签核' : '未签核'" />
          <RouterLink v-if="item.numeric && site.internalControl && can('governance:read')" class="text-primary underline" to="/admin/governance?tab=retention">核对留存配置与复核记录</RouterLink>
          <template v-if="item.signed">
            <div><span class="text-muted-foreground">凭据：</span>{{ item.reference }}</div>
            <div v-if="item.numeric"><span class="text-muted-foreground">数值：</span>{{ item.value }}</div>
            <div><span class="text-muted-foreground">签核：</span><code class="text-xs">{{ item.signed_by }}</code> · {{ formatTime(item.signed_at) }}</div>
            <div v-if="item.expires_at" :class="Date.parse(item.expires_at) <= Date.now() + 2592000000 ? 'text-warning' : ''">{{ Date.parse(item.expires_at) <= Date.now() ? '已过期，暂停开户' : '有效至' }} · {{ formatTime(item.expires_at) }}</div>
            <div v-if="item.note"><span class="text-muted-foreground">备注：</span>{{ item.note }}</div>
          </template>
          <div v-else class="text-muted-foreground">{{ item.reference_hint }}</div>
          <div v-if="can('onboarding:manage')" class="flex gap-2">
            <ActionDialog
              :label="item.signed ? '更新签核' : '签核'"
              field="备注"
              :description="item.reference_hint"
              :ready="reference.trim() !== '' && (!item.numeric || value !== null)"
              :action="(n: string) => sign(item, n)"
              @open="prepare(item)"
            >
              <label class="flex flex-col gap-1 text-sm">凭据（编号、文件名或链接）<SInput v-model="reference" :maxlength="500" /></label>
              <label class="flex flex-col gap-1 text-sm">有效至（北京时间，留空长期有效）<input type="datetime-local" step="1" v-model="expires" /></label>
              <label v-if="item.numeric" class="flex flex-col gap-1 text-sm">数值<SInputNumber v-model="value" :min="0" /></label>
            </ActionDialog>
            <ActionDialog
              v-if="item.signed"
              label="撤销"
              color="destructive"
              field="撤销原因"
              description="撤销后开户开关会被自动关闭。"
              :action="(n: string) => revoke(item, n)"
            />
          </div>
        </div>
      </SCard>
    </div>
  </section>
</template>
