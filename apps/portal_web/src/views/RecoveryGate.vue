<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, send, unwrap } from '../api/client'
import { formatTime } from '../format'
import { session } from '../auth'
import ActionDialog from '../staff/ActionDialog.vue'

const state = useQuery({
  queryKey: ['recovery', computed(() => session.user?.profile.sub)],
  queryFn: () => unwrap(api.GET('/api/v1/recovery')),
  refetchInterval: 5000, retry: false, gcTime: 0
})
const reason = ref('')
const pending = computed(() => state.data.value?.grants.some(item => item.mine && !item.checker))
async function apply() {
  await send(api.POST('/api/v1/recovery', { body: { reason: reason.value.trim() } }))
  await state.refetch()
}
async function decide(uid: string, action: 'approve' | 'revoke') {
  await send(api.POST('/api/v1/recovery/{uid}/{action}', { params: { path: { uid, action } } }))
  await state.refetch()
}
</script>

<template>
  <SCard title="双人应急登录" description="限预先登记的管理员使用。另一人批准后，仅本次会话可进入工作台，最长十分钟。任一方登录失效时权限收回。故障解除后请主动终止申请。">
    <SAlert v-if="state.error.value" color="destructive" :description="errorText(state.error.value)" />
    <div v-if="state.data.value" class="flex flex-col gap-2 text-sm">
      <p v-if="pending && !state.data.value.active" role="status">等待另一名管理员核对故障原因和申请人，页面每五秒刷新。</p>
      <ActionDialog v-else-if="!state.data.value.active" label="申请应急访问" :field="null" :action="apply" :ready="reason.trim().length >= 3">
        <label>故障或演练原因<SInput v-model="reason" :maxlength="300" /></label>
      </ActionDialog>
      <div v-for="r in state.data.value.grants" :key="r.id" class="flex flex-wrap items-center gap-2">
        <b>{{ r.requester }}</b> {{ r.reason }} · {{ formatTime(r.expires_at) }} 到期
        <span>{{ r.checker ? '复核人 ' + r.checker : '待另一名管理员批准' }}</span>
        <ActionDialog v-if="!r.mine && !r.checker" label="批准应急访问" :field="null" :action="() => decide(r.id, 'approve')"
          :description="'请线下核实申请人和故障原因。申请人 ' + r.requester" />
        <ActionDialog label="终止申请" color="destructive" :field="null" :action="() => decide(r.id, 'revoke')" />
      </div>
    </div>
  </SCard>
  <slot v-if="state.data.value?.active && !state.error.value" />
</template>
