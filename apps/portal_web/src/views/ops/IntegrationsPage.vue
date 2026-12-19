<script setup lang="ts">
import { computed, ref } from 'vue'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'
import { RouterLink } from 'vue-router'
import { api, errorText, unwrap } from '../../api/client'
import type { Schemas } from '../../api/client'
import { useMenus, useStaff } from '../../staff/perms'
import { groupMenus } from '../../workspace'

type Policy = Schemas['HealthPolicy']
const { can } = useStaff()
const menus = useMenus()
const paths = computed(() => new Set(groupMenus(menus.data.value ?? []).flatMap(group => group.items.map(item => item.path))))
const client = useQueryClient()
const summary = useQuery({
  queryKey: ['integrations'],
  queryFn: () => unwrap(api.GET('/api/v1/integrations')),
  retry: false
})
const info = computed(() => summary.data.value)
const services = useQuery({
  queryKey: ['operations-services'],
  queryFn: () => unwrap(api.GET('/api/v1/operations/services')),
  enabled: computed(() => can('maintenance:read')),
  retry: false
})
const draft = ref<Policy>()
const previous = ref<Policy>()
const note = ref('')
const confirmed = ref(false)
function edit() {
  if (!info.value) return
  draft.value = { ...info.value.health }
  previous.value = info.value.health
  note.value = ''
  confirmed.value = false
  change.reset()
}
const change = useMutation({
  mutationFn: () => unwrap(api.PUT('/api/v1/integrations/channel-health', {
    body: { policy: draft.value!, previous: previous.value!, note: note.value.trim() }
  })),
  onSuccess: async () => {
    draft.value = undefined
    await client.invalidateQueries({ queryKey: ['integrations'] })
    confirmed.value = true
  }
})
const links = computed(() => [
  ['渠道与模型', '/admin/channels'], ['成本与售价', '/admin/price-books'], ['上架管理', '/admin/catalog'],
  ['模型用量观测', '/admin/insights'], ['任务与告警', '/admin/runtime'], ['角色授权', '/admin/system/roles'],
  ['审计日志', '/admin/system/audit'], ['成本与留存治理', '/admin/governance'], ['消息记录', '/admin/sms']
].filter(([, path]) => paths.value.has(path!)))
</script>

<template>
  <section class="flex flex-col gap-5 text-sm">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1>集成管理</h1>
        <p class="text-muted-foreground">核对门户配置、检测服务连接并调整渠道告警规则。</p>
      </div>
      <SButton variant="outline" :loading="summary.isFetching.value" @click="summary.refetch()">刷新配置</SButton>
    </div>
    <div class="flex flex-wrap gap-2">
      <RouterLink v-for="[label, path] in links" :key="path" :to="path!" class="entry">{{ label }} →</RouterLink>
    </div>
    <SAlert v-if="summary.isError.value" color="destructive" :description="errorText(summary.error.value)" />
    <SCard v-if="can('maintenance:read')" title="依赖服务" description="只检测预设地址的连通性，不发送模型请求。">
      <div class="flex flex-wrap gap-3 items-center">
        <div v-for="service in services.data.value" :key="service.name" class="service">
          <strong>{{ service.name }}</strong>
          <span :class="service.available ? 'text-emerald-700' : 'text-destructive'">{{ service.available ? '可连接' : '连接失败' }}</span>
          <span class="text-muted-foreground">{{ service.elapsed_ms }} ms</span>
        </div>
        <SButton size="sm" variant="outline" :loading="services.isFetching.value" @click="services.refetch()">重新检测</SButton>
      </div>
      <SAlert v-if="services.isError.value" color="destructive" :description="errorText(services.error.value)" />
    </SCard>
    <template v-if="info">
      <SCard title="渠道健康判定" description="优先统计上游尝试。缺少追踪时使用历史计量记录，低于门槛显示样本不足。规则只用于提示，不会自动切流。">
        <div class="flex flex-wrap gap-3 items-center">
          <p>近 {{ info.health.window_minutes }} 分钟至少 {{ info.health.min_calls }} 个样本，失败率达到 {{ info.health.error_percent }}% 时提示异常。</p>
          <SButton v-if="can('integration:manage') && !draft" size="sm" variant="outline" @click="edit">修改规则</SButton>
        </div>
        <p v-if="confirmed" role="status" class="mt-2 text-emerald-700">规则已保存，下次检查生效</p>
        <form v-if="draft && can('integration:manage')" class="mt-4 flex flex-wrap items-end gap-3" @submit.prevent="change.mutate()">
          <label>统计窗口（分钟）<input v-model.number="draft.window_minutes" type="number" min="1" max="1440" required /></label>
          <label>最少样本<input v-model.number="draft.min_calls" type="number" min="1" max="1000000" required /></label>
          <label>失败率（%）<input v-model.number="draft.error_percent" type="number" min="1" max="100" required /></label>
          <label class="grow">变更原因<input v-model="note" maxlength="300" required /></label>
          <SButton type="submit" :disabled="!note.trim()" :loading="change.isPending.value">保存规则</SButton>
          <SButton type="button" variant="outline" :disabled="change.isPending.value" @click="draft = undefined">取消</SButton>
          <SAlert v-if="change.isError.value" color="destructive" :description="errorText(change.error.value)" />
        </form>
      </SCard>
      <SCard title="门户部署配置" description="配置状态取自当前实例。外部服务送达、备份与留存效果需单独验收。">
        <dl>
          <div><dt>Keycloak</dt><dd>员工登录 · 客户登录{{ info.customer_login ? '已启用' : '未启用' }}</dd></div>
          <div><dt>LiteLLM</dt><dd>渠道凭据加密{{ info.channel_encryption ? '已配置' : '未配置' }}</dd></div>
          <div><dt>PostgreSQL</dt><dd>结算明细保留 {{ info.usage_record_days }} 天</dd></div>
          <div><dt>ClickHouse</dt><dd>报表时区 {{ info.report_timezone }}</dd></div>
          <div><dt>对象存储</dt><dd>凭据{{ info.object_storage_credentials ? '已配置' : '未配置' }} · 审计锚点 {{ info.audit_anchor_days }} 天</dd></div>
          <div><dt>消息渠道</dt><dd>邮件{{ info.email_configured ? '已配置' : '未配置' }} · 短信{{ info.sms_configured ? '已配置' : '未配置' }}</dd></div>
          <div><dt>Langfuse</dt><dd>网关侧独立部署，门户未核验投递状态</dd></div>
        </dl>
      </SCard>
    </template>
  </section>
</template>

<style scoped>
.entry, .service, input { padding: 8px 12px; border: 1px solid hsl(var(--border)); border-radius: 8px; background: white }
.entry { color: var(--ink); font-weight: 500 }
.entry:hover { background: var(--tint) }
.service, label { display: grid; gap: 6px; min-width: 0 }
.service { flex: 1 1 122px }
input { width: 100%; min-width: 0 }
dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 270px), 1fr)); gap: 20px }
dt { font-weight: 600; margin-bottom: 5px }
dd { color: hsl(var(--muted-foreground)); line-height: 1.65 }
</style>
