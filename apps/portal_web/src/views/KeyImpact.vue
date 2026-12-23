<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../api/client'
import { formatMicros, formatTime } from '../format'
import ActionDialog from '../staff/ActionDialog.vue'

const props = defineProps<{ token: { id: string; alias: string; status: string; temporary?: boolean | null; project_id?: string | null; employee_id?: string | null; expires_at?: string | null } }>()
const emit = defineEmits<{ done: [] }>()
const open = ref(false)
const confirm = ref('')
const nextName = ref('')
const hours = ref(24)
const shortGrace = ref(false)
const issued = ref('')
async function rotate(immediate=false) {
  const result = await unwrap(api.POST('/api/v1/tokens/{token_id}/rotate', {
    params: params.value, body: { alias: nextName.value.trim(), hours: immediate||shortGrace.value?0:hours.value, minutes: !immediate && shortGrace.value ? hours.value : 0, emergency_suffix:immediate?confirm.value:null }
  }))
  issued.value = result.key
  if (!immediate) emit('done')
  await impact.refetch()
}
const params = computed(() => ({ path: { token_id: props.token.id } }))
const impact = useQuery({
  queryKey: ['token-impact', computed(() => props.token.id), computed(() => props.token.status)],
  queryFn: () => unwrap(api.GET('/api/v1/tokens/{token_id}/impact', { params: params.value })),
  enabled: open, gcTime: 0
})
const details = impact.data
const days = computed(() => details.value?.days ?? [])
const peak = computed(() => Math.max(1, ...days.value.map(d => d.calls ?? 0)))
const calls = computed(() => days.value.reduce((s, d) => s + (d.calls ?? 0), 0))
const amount = computed(() => days.value.reduce((s, d) => s + (d.amount_micros ?? 0), 0))
const last = computed(() => days.value.filter(d => d.last_at).at(-1)?.last_at)
async function revoke() {
  await unwrap(api.POST('/api/v1/tokens/{token_id}/revoke', {
    params: { ...params.value, query: { emergency_suffix: confirm.value } }
  }))
  emit('done')
  await impact.refetch()
}
</script>

<template>
  <SButton size="sm" variant="ghost" @click="open = true">监测与应急</SButton>
  <SDrawer v-model:open="open" @update:open="(v: boolean) => { if (!v && issued) {issued = ''; emit('done')} }" :title="'监测与应急 · ' + token.alias" side="right" class="w-full sm:max-w-xl" :show-confirm="false">
    <div class="flex flex-col gap-3 overflow-auto text-sm">
      <p class="font-mono text-xs text-muted-foreground">{{ token.id }}</p>
      <SAlert v-if="impact.isError.value" color="destructive" :description="errorText(impact.error.value)" />
      <template v-if="details">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span>{{ details.gateway }}</span>
          <SButton size="sm" variant="outline" :loading="impact.isFetching.value" @click="impact.refetch()">重新核对</SButton>
        </div>
        <SAlert v-for="a in details.alerts" :key="a" color="warning" :description="a" />
        <p>近七天影响面 · {{ details.source }} · 北京时间</p>
        <template v-if="days.length">
          <p class="font-semibold">{{ calls }} 次调用 · {{ formatMicros(amount) }}</p>
          <p v-if="last">最近调用 {{ formatTime(last) }}</p>
          <div v-for="d in days" :key="d.day" class="flex items-center gap-2 text-xs">
            <span>{{ d.day.slice(5) }}</span>
            <div class="h-2 flex-1 overflow-hidden rounded bg-muted">
              <div class="h-full bg-primary" :style="{ width: 100 * (d.calls ?? 0) / peak + '%' }" />
            </div>
            <span>{{ d.calls }} 次 · 失败 {{ d.failed }} · {{ formatMicros(d.amount_micros ?? 0) }}</span>
          </div>
        </template>
        <p class="text-xs text-muted-foreground">在途请求 {{ details.in_flight ?? '暂无单令牌数据' }}。回执来自网关管理端，各节点的缓存状态需单独核验。</p>
        <p v-if="details.previous_id" class="break-all">轮换来源 {{ details.previous_id }}</p>
        <p v-if="details.replacement_id" class="break-all">
          替换令牌 {{ details.replacement_id }}。请逐个切换应用并检查新旧令牌调用量。
          <span v-if="token.expires_at">旧令牌截止 {{ formatTime(token.expires_at) }}</span>
        </p>
        <div v-if="issued" class="flex flex-col gap-2 rounded border p-3">
          <strong>请立即保存新凭据，关闭后无法再次查看</strong>
          <code class="select-all break-all">{{ issued }}</code>
          <SButton size="sm" @click="issued = ''; emit('done')">已安全保存</SButton>
        </div>
        <ActionDialog v-if="token.status === 'active' && details.can_manage && !details.replacement_id && !token.temporary && (!token.project_id || token.employee_id)"
          label="双钥轮换" confirm-text="签发替换令牌" :field="null" :action="()=>rotate()"
          :ready="!!nextName.trim() && nextName.trim() !== token.alias && Number.isInteger(hours) && hours >= 1 && hours <= (shortGrace ? 59 : 168)"
          description="新令牌继承持有人、来源、模型、环境和原有效期。宽限期内新旧令牌可并行调用，限流分别计数。旧令牌在宽限期结束后失效。">
          <label>替换令牌名称<SInput v-model="nextName" :maxlength="100" /></label>
          <label>宽限单位<select class="block rounded border bg-card p-2" v-model="shortGrace" @change="hours=shortGrace?15:24"><option :value="false">小时</option><option :value="true">分钟</option></select></label>
          <label>{{shortGrace?'宽限期（1 至 59 分钟）':'宽限期（1 至 168 小时）'}}<input class="block rounded border bg-card p-2" v-model.number="hours" type="number" min="1" :max="shortGrace?59:168" /></label>
          <p class="text-xs text-muted-foreground">原令牌必须在宽限期后仍然有效。存在独立消费上限、临时增额或无法安全复制的网关配置时，系统会拒绝轮换。已泄露的令牌请直接吊销。</p>
        </ActionDialog>
        <ActionDialog
          v-if="token.status === 'active' && details.can_manage && !details.replacement_id && !token.temporary && (!token.project_id || token.employee_id)"
          label="立即吊销并换发" color="destructive" confirm-text="无宽限换发" :field="null"
          :ready="confirm===token.id.slice(-4) && !!nextName.trim() && nextName.trim()!==token.alias"
          :action="()=>rotate(true)" @open="confirm=''; nextName=''"
          description="网关核实旧令牌消失后才交付新令牌。独立消费限额或特殊策略无法复制时，请单独紧急吊销。">
          <label>应急换发名称<SInput v-model="nextName" :maxlength="100" /></label>
          <label>核对编号后四位 {{token.id.slice(-4)}}<SInput v-model="confirm" :maxlength="4" /></label>
        </ActionDialog>
        <ActionDialog
          v-if="token.status === 'active' && details.can_manage"
          label="泄露紧急吊销" color="destructive" confirm-text="立即吊销"
          description="旧令牌将永久失效。请核实令牌 ID 后四位再执行。"
          :field="null" :ready="confirm === token.id.slice(-4)" :action="revoke" @open="confirm = ''"
        >
          <label>输入令牌 ID 后四位 {{ token.id.slice(-4) }}<SInput v-model="confirm" :maxlength="4" /></label>
        </ActionDialog>
        <SAlert v-if="token.status === 'revoked'" description="旧令牌已吊销。请确认新令牌已安全保存并更新应用配置，排查泄露来源后再恢复调用。" />
      </template>
    </div>
  </SDrawer>
</template>
