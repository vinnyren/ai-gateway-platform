<script setup lang="ts">
import { computed, ref, reactive, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, unwrap } from '../../api/client'
import { formatMicros } from '../../format'

const props = defineProps<{ orgId: string }>()
const tag = ref('')
const valid = computed(() => !tag.value || /^[a-zA-Z0-9_.-]{1,64}$/.test(tag.value))
const month = ref(new Date(Date.now() + 28800000).toISOString().slice(0, 7))
const base=useQuery({
  queryKey:['spend-options',()=>props.orgId,month],
  enabled:()=>Boolean(month.value),
  queryFn:()=>unwrap(api.GET('/api/v1/customer-management/{org_id}/usage',{
    params:{path:{org_id:props.orgId},query:{month:month.value}}
  }))
})
const options=(key:'model'|'channel'|'token')=>[...new Set((base.data.value??[]).map(x=>x[key]))]
const members=computed(()=>new Map((base.data.value??[]).filter(x=>x.member_id).map(x=>[x.member_id!,x.name])))
const teams = computed(() => new Map((base.data.value ?? []).filter(x => x.team_id)
  .map(x => [x.team_id!, x.team_name ?? x.team_id!] as const)))
const modes={cash:'现金',points:'点点',plan:'套餐'}
const defaults=()=>({model:'',channel:'',token:'',team:'',member:'',mode:'' as keyof typeof modes|'',succeeded:'' as ''|'true'|'false',since:'',through:''})
const extra=reactive(defaults())
function reset(){ tag.value=''; Object.assign(extra,defaults()) }
watch([month,()=>props.orgId],reset)
const params=computed(()=>({
  month:month.value,tag:tag.value||undefined,model:extra.model||undefined,token:extra.token||undefined,
  team:extra.team||undefined,member:extra.member||undefined,channel:extra.channel||undefined,mode:extra.mode||undefined,
  succeeded:extra.succeeded===''?undefined:extra.succeeded==='true',since:extra.since||undefined,through:extra.through||undefined
}))
const usage = useQuery({
  queryKey: ['customer-management-usage', () => props.orgId,params],
  queryFn: () => unwrap(api.GET('/api/v1/customer-management/{org_id}/usage', {
    params: { path: { org_id: props.orgId }, query:params.value }
  })),
  enabled: () => Boolean(month.value) && valid.value, retry: false
})
const search=computed(()=>{
  const q=new URLSearchParams()
  for(const [k,v] of Object.entries(params.value))if(v!==undefined)q.set(k,String(v))
  return q.toString()
})
const rows = computed(() => usage.data.value ?? [])
const bill = computed(() => rows.value.reduce((n, v) => n + v.bill_micros, 0))
const budget=computed(()=>rows.value.reduce((n,v)=>n+v.budget_micros,0))
const failure = ref('')
const pending = ref(false)
async function exportData() {
  failure.value = ''
  pending.value = true
  try {
    await download(`/api/v1/customer-management/${props.orgId}/usage.csv?${search.value}`,
      `客户用量-${month.value}.csv`)
  } catch (e) {
    failure.value = errorText(e)
  } finally { pending.value = false }
}
</script>

<template>
  <div class="ds-toolbar">
    <label>账单月份<input type="month" v-model="month" required/></label>
    <label>筛选标签<input v-model.trim="tag" maxlength="64" placeholder="全部计费标签"/></label>
    <strong v-if="usage.isSuccess.value">现金计费 {{ formatMicros(bill) }} · 预算用量 {{ formatMicros(budget) }}</strong>
    <SButton variant="outline" :loading="pending" :disabled="!usage.isSuccess.value || !month" @click="exportData">导出 CSV</SButton>
  </div>
  <details class="filters">
    <summary>更多费用筛选与接口地址</summary>
    <div class="ds-toolbar">
      <label>用量开始日<input v-model="extra.since" type="date"/></label>
      <label>用量结束日<input v-model="extra.through" type="date"/></label>
      <label>预扣团队<select v-model="extra.team"><option value="">全部</option><option v-for="[id,name] of teams" :key="id" :value="id">{{name}}</option></select></label>
      <label>调用成员<select v-model="extra.member"><option value="">全部</option><option v-for="[id,name] of members" :key="id" :value="id">{{name}}</option></select></label>
      <label>调用模型<select v-model="extra.model"><option value="">全部</option><option v-for="v in options('model')" :key="v">{{v}}</option></select></label>
      <label>计费渠道<select v-model="extra.channel"><option value="">全部</option><option v-for="v in options('channel')" :key="v">{{v}}</option></select></label>
      <label>令牌编号<select v-model="extra.token"><option value="">全部</option><option v-for="v in options('token')" :key="v">{{v}}</option></select></label>
      <label>扣费方式<select v-model="extra.mode"><option value="">全部</option><option v-for="(v,k) in modes" :key="k" :value="k">{{v}}</option></select></label>
      <label>调用结果<select v-model="extra.succeeded"><option value="">全部</option><option value="true">成功</option><option value="false">失败</option></select></label>
      <SButton variant="outline" @click="reset">清空费用筛选</SButton>
    </div>
    <p>起止日均包含在内，请选择本账单月内的日期。页面、导出与接口共用筛选。以具备客户管理及账务读取权限的凭证访问以下地址。</p>
    <code>GET /api/v1/customer-management/{{props.orgId}}/usage?{{search}}</code>
  </details>
  <p v-if="!valid" role="alert">标签只能包含字母、数字、点、横线和下划线。</p>
  <p class="ds-tip">折合点数按当时的价目换算。实扣按点账流水分别汇总点、次和 Token。预算用量含点点抵扣前计费金额。选定标签可查该标签预算版本。多标签调用只计一次。按北京时间和原预扣时刻分组，展示门户保留的结算明细（通常近 90 天）。版本 0 表示尚未配置预算。</p>
  <SAlert v-if="failure || usage.error.value" color="destructive" :description="failure || errorText(usage.error.value)" />
  <div v-if="rows.length" class="ds-scroll">
    <table>
      <thead><tr><th>成员</th><th>预扣团队</th><th>模型 ID</th><th>请求</th><th>输入及输出 Token</th><th>费用</th><th>已知成本</th><th>组织 / 团队 / 成员预算版本</th><th>价目版本</th><th>请求时标签</th><th>折合点数</th><th>点账实扣</th><th>预算用量</th><th>扣费方式 / 结果</th><th>渠道 / 令牌编号</th><th>标签版本</th></tr></thead>
      <tbody><tr v-for="(v, i) in rows" :key="i">
        <td>{{ v.name }}</td><td>{{ v.team_name ?? v.team_id ?? '—' }}</td><td><code>{{ v.model }}</code></td><td>{{ v.calls }}</td><td>{{ v.tokens }}</td>
        <td>{{ formatMicros(v.bill_micros) }}</td><td>{{ v.cost_micros == null ? '未上报' : formatMicros(v.cost_micros) }}
          <small v-if="v.missing_cost">（{{ v.missing_cost }} 笔缺失）</small></td>
        <td>V{{ v.org_version }} / {{ v.team_id ? 'V' + v.team_version : '—' }} / V{{ v.member_version }}</td><td>{{ v.price_version ?? '未定价' }}</td>
        <td>{{ v.tags || '未设置' }}</td><td>{{ v.shadow_points ?? '—' }}<small v-if="v.points_missing">（{{ v.points_missing }} 笔无快照）</small></td>
        <td>
          <template v-if="v.debited_points != null">
            <span v-if="Number(v.debited_points) || (!v.debited_requests && !v.debited_tokens)">{{ v.debited_points }} 点</span>
            <span v-if="v.debited_requests" class="block">{{ v.debited_requests }} 次</span>
            <span v-if="v.debited_tokens" class="block">{{ v.debited_tokens }} Token</span>
          </template>
          <span v-else>{{ v.mode === 'points' ? '待核对' : '—' }}</span>
        </td>
        <td>{{formatMicros(v.budget_micros)}}</td><td>{{modes[v.mode]}} · {{v.succeeded?'成功':'失败'}}</td>
        <td>{{v.channel}} · {{v.token}}</td><td>{{v.tag_version??'—'}}</td>
      </tr></tbody>
    </table>
  </div>
  <p v-else-if="!usage.error.value" class="ds-empty">{{ usage.isFetching.value ? '正在查询结算明细…' : '所选月份没有保留的结算记录，请切换月份。' }}</p>
</template>

<style scoped>
.filters{font-size:13px;padding:8px 0;min-width:0;overflow-wrap:anywhere}
.filters summary{font-weight:600;cursor:pointer}
.filters code{display:block;margin:8px 0;color:hsl(var(--muted-foreground))}
.filters select{width:100%;max-width:230px;border:1px solid hsl(var(--border));border-radius:6px;background:white;padding:6px}
</style>
