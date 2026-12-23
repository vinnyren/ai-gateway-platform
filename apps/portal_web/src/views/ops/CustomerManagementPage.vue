<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, send, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime, statusLabel } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'
import CustomerBudgetDialog from './CustomerBudgetDialog.vue'
import CustomerProductDialog from './CustomerProductDialog.vue'
import CustomerEditor from './CustomerEditor.vue'
import CustomerManagementEvents from './CustomerManagementEvents.vue'
import CustomerUsageReport from './CustomerUsageReport.vue'

const { can } = useStaff()
const readable = computed(() => can('customer_org:read'))
const manage = computed(() => can('customer_org:open'))
const admin = computed(() => manage.value && can('member:manage'))
const finance = computed(() => can('credit:approve'))
const selected = ref('')
const sample = ref(100)
const days = ref(7)
const evidence = ref('')
function prepareSample(){
  sample.value=org.value?.content_sample_percent??100
  days.value=7
  evidence.value=''
}
async function requestSample(reason:string){
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/sampling',{
    params:{path:path.value},
    body:{percent:sample.value,days:days.value,authorization:evidence.value.trim(),reason}
  }))
  message.value='采样申请已提交，请另一位合规人员到审批中心核对授权。'
}
const search = ref('')
const page = ref(1)
const tiers={trial:'试用',standard:'标准',strategic:'重点',risk:'需关注'}
const tier=ref<Schemas['FollowUp']['tier']>('standard')
const next=ref('')
const feedError=ref('')
async function follow(note:string) {
  await send(api.POST('/api/v1/customer-management/{org_id}/follow',{params:{path:path.value},body:{tier:tier.value,next_contact:next.value,note}}))
}
async function exportFeed(id:string) {
  feedError.value=''
  try { await download(`/api/v1/customer-management/${selected.value}/teams/${id}/observations.csv`,`observations-${id}.csv`) }
  catch(e){ feedError.value=errorText(e) }
}
const events = ref(false)
const tabs = computed(() => ['成员', '团队', '预算版本', ...(can('ledger:read') ? ['用量与成本'] : []), '操作记录'])
const tab = ref('成员')
const message = ref('')
const directory = useQuery({
  queryKey: ['customer-management', search, page],
  queryFn: () => unwrap(api.GET('/api/v1/customer-management', {
    params: { query: { search: search.value, page: page.value } }
  })),
  enabled: () => readable.value && !selected.value && !events.value,
  retry: false
})
const detail = useQuery({
  queryKey: ['customer-management-detail', selected],
  queryFn: () => unwrap(api.GET('/api/v1/customer-management/{org_id}', {
    params: { path: { org_id: selected.value } }
  })),
  enabled: () => readable.value && !!selected.value,
  retry: false
})
const data = detail.data
const rows = directory.data
const org = computed(() => data.value?.org)
const active = computed(() => org.value?.status !== 'closed')
const path = computed(() => ({ org_id: selected.value }))
const budgetScope=ref('tag')
const appGroup=ref('')
const freeTag=ref('')
const tag = computed(()=> budgetScope.value==='tag'?freeTag.value : budgetScope.value==='group'?(/^[A-Za-z0-9_.-]{1,40}$/.test(appGroup.value)?'app.'+appGroup.value:'') : 'env.'+budgetScope.value)
function tagLabel(t:string) {
  if (t==='env.prod') return '生产环境'
  if (t==='env.test') return '测试环境'
  return t.startsWith('app.')?'应用分组 · '+t.slice(4):'标签 · '+t
}
watch(selected, () => { freeTag.value=''; appGroup.value=''; budgetScope.value='tag' })
const chosen = computed(() => data.value?.versions.find(v => v.tag === tag.value))
const current = (id: string) => data.value?.versions.find(v => v.subject_id === id)
function money(v?: Schemas['BudgetRevision']) {
  if (!v?.cap_micros && !v?.cap_centipoints) return '不限'
  const limits = v.cap_micros ? [formatMicros(v.cap_micros)] : []
  if (v.cap_centipoints) {
    const raw = String(v.cap_centipoints).padStart(3, '0')
    limits.push(raw.slice(0,-2) + '.' + raw.slice(-2) + ' 点')
  }
  return limits.join(' · ') + (v.period === 'daily' ? ' / 日' : ' / 月')
}
function subject(v: Schemas['BudgetRevision']) {
  if (v.tag) return tagLabel(v.tag)
  if (v.subject_id === selected.value) return '组织 · ' + org.value?.name
  if (v.is_team) {
    const name = data.value?.teams.find(t => t.id === v.subject_id)?.name
    return '团队 · ' + (name ?? '已删除 ' + v.subject_id)
  }
  return '成员 · ' + (data.value?.members.find(m => m.id === v.subject_id)?.display_name ?? v.subject_id)
}
const scopeLabel = (scope: string[] | null) => scope === null ? '继承' : scope.length ? '指定 ' + scope.length + ' 个' : '全部暂停'
const team = (id: string | null) => data.value?.teams.find(t => t.id === id)?.name ?? '未分组'
const actions: Record<string,string> = {
  products: '变更产品授权', create: '新建组织', edit: '编辑组织', close: '关闭组织', member: '保存成员', disable: '停用成员',
  follow:'客户跟进', export_feed:'导出团队观测', team: '保存团队', remove_team: '删除团队', budget: '分配预算', reset: '期中重置', export: '导出报表'
}
watch(search, () => { page.value = 1 })
function show(id = '') {
  selected.value = id
  tab.value = '成员'
  events.value = false
  message.value = ''
}
async function changed(id?: string) {
  if (id && selected.value !== id) show(id)
  else await detail.refetch()
  message.value = '变更已保存。归因、授权与预算设置将在下一轮计费同步后生效。'
}
async function openOrg() {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/open', { params: { path: path.value } }))
}
async function closeOrg(note: string) {
  await send(api.POST('/api/v1/customer-management/{org_id}/close', { params: { path: path.value }, body: { note } }))
}
async function removeTeam(team_id: string, note: string) {
  await send(api.POST('/api/v1/customer-management/{org_id}/teams/{team_id}/remove', {
    params: { path: { ...path.value, team_id } }, body: { note }
  }))
}
async function disable(member_id: string, note: string) {
  await send(api.POST('/api/v1/customer-management/{org_id}/members/{member_id}/disable', {
    params: { path: { ...path.value, member_id } }, body: { note }
  }))
}
</script>

<template>
  <section v-if="readable" class="ds-page cm-page">
    <header class="ds-toolbar">
      <div><h1>客户管理</h1><p>按组织与成员归集调用，管理团队、消费预算和速率。</p></div>
      <div class="ds-filters">
        <SButton v-if="selected || events" variant="outline" @click="show()">返回组织列表</SButton>
        <template v-else>
          <SButton variant="outline" @click="events = true">隔离与通知</SButton>
          <CustomerEditor v-if="manage" kind="组织" @saved="changed" />
        </template>
      </div>
    </header>
    <div v-if="events" class="ds-panel"><CustomerManagementEvents /></div>
    <div v-else-if="!selected" class="ds-panel cm-directory">
      <div class="ds-toolbar">
        <label>客户组织<input v-model.trim="search" type="search" placeholder="搜索名称或组织别名" maxlength="100"/></label>
        <SButton variant="outline" :loading="directory.isFetching.value" @click="directory.refetch()">刷新</SButton>
      </div>
      <SAlert v-if="directory.error.value" color="destructive" :description="errorText(directory.error.value)"/>
      <div v-else-if="rows?.length" class="ds-scroll">
        <table>
          <thead><tr><th>组织名称</th><th>状态</th><th>组织别名</th><th>归因方式</th><th>引擎 Team</th><th>操作</th></tr></thead>
          <tbody><tr v-for="o in rows" :key="o.id">
            <td><button class="ds-link" @click="show(o.id)">{{ o.name }}</button></td>
            <td>{{ statusLabel(o.status) }}</td><td><code>{{ o.attribution_alias || '未配置' }}</code></td>
            <td>{{ o.require_attribution ? '强制校验归因头' : '令牌持有人' }}</td>
            <td>{{ o.litellm_team_id ? '已映射' : '待开户' }}</td><td><SButton size="sm" variant="ghost" @click="show(o.id)">查看详情</SButton></td>
          </tr></tbody>
        </table>
      </div>
      <p v-else class="ds-empty">{{ directory.isFetching.value ? '正在读取客户组织…' : search ? '未找到匹配的组织，请修改搜索条件。' : '暂无组织，开户前请先登记客户。' }}</p>
      <div class="ds-pager">
        <SButton variant="outline" size="sm" :disabled="page === 1" @click="page--">上一页</SButton>
        第 {{ page }} 页
        <SButton variant="outline" size="sm" :disabled="rows?.length !== 50" @click="page++">下一页</SButton>
      </div>
    </div>
    <SAlert v-else-if="detail.error.value" color="destructive" :description="errorText(detail.error.value)"/>
    <template v-else-if="data && org">
      <p v-if="message" role="status" class="ds-ok">{{ message }}</p>
      <div class="ds-panel">
        <div class="ds-toolbar">
          <div><h2>{{ org.name }} <span class="ds-tag">{{ statusLabel(org.status) }}</span></h2>
            <p v-if="org.sample_until && Date.parse(org.sample_until)>Date.now()">正文采样 {{ org.content_sample_percent }}% · 截至 {{ formatTime(org.sample_until) }}</p>
            <p v-else>正文全量留存</p>
            <small>{{ org.attribution_alias || '未配置别名' }} · {{ org.require_attribution ? '强制归因' : '按令牌归因' }} · {{ org.local_traces_only ? '仅站内观测' : '允许脱敏追踪' }}</small>
          </div>
          <div class="ds-filters">
            <SButton size="sm" variant="outline" :loading="detail.isFetching.value" @click="detail.refetch()">刷新</SButton>
            <ActionDialog v-if="manage && org.status === 'pending' && org.kyc_status === 'verified'" label="开户"
              :description="org.name + ' 开户后，成员即可签发令牌。请确认合规开关已打开。'"
              :field="null" confirm-text="开户" :action="openOrg" @done="changed()"/>
            <ActionDialog v-if="active && can('content_retention:request')" label="申请正文采样" @open="prepareSample" :action="requestSample"
              :ready="!!evidence.trim() && Number.isInteger(sample) && sample>=1 && sample<=100 && Number.isInteger(days) && days>=1 && days<=90"
              description="仅影响批准后新调用的请求与响应正文。审计和计量始终全量。合规人员批准并同步后启用，到期自动恢复全量。">
              <div class="ds-fields">
                <label>正文留存比例（%）<input type="number" min="1" max="100" required v-model.number="sample"></label>
                <label v-if="sample<100">授权天数<input type="number" min="1" max="90" required v-model.number="days"></label>
                <label class="ds-span">授权依据编号<input maxlength="120" placeholder="合同或留存审批编号" required v-model="evidence"></label>
              </div>
              <p>当前组织 {{org.name}}。如需提前恢复全量，请提交 100% 并完成复核。正文减采不能补回，须核对合同和留存要求。</p>
            </ActionDialog>
            <CustomerProductDialog v-if="active && admin" :detail="data" :target="org" @saved="changed()"/>
            <CustomerEditor v-if="active && manage" kind="组织" :detail="data" @saved="changed"/>
            <ActionDialog v-if="active && admin" label="关闭组织" variant="ghost" color="destructive"
              :description="org.name + ' 将永久关闭，全部令牌会被吊销，历史账单和审计记录保留。'"
              :action="closeOrg" @done="changed()"/>
          </div>
        </div>
        <div class="ds-toolbar">
          <div><small>组织产品范围</small><p>{{ org.product_models === null ? '跟随上架范围' : scopeLabel(org.product_models) }}</p></div>
          <div><small>组织预算</small><h2>{{ money(current(selected)) }}</h2></div>
          <div class="ds-filters" v-if="active && finance">
            <CustomerBudgetDialog :org-id="selected" :subject="selected" :name="org.name" :current="current(selected)" @saved="changed()"/>
          </div>
        </div>
        <p class="ds-tip" v-if="org.status === 'pending'">实名与合规审核完成后，前往 <RouterLink class="ds-link" to="/admin/customer-orgs">客户组织</RouterLink> 开户并建立引擎 Team。</p>
        <div class="ds-toolbar">
          <p v-if="data.follow_up" class="break-all">客户分层 · {{ tiers[data.follow_up.tier] }} · 下次联系 {{ data.follow_up.next_contact }} · {{ data.follow_up.note }}</p>
          <ActionDialog v-if="active && manage" label="登记跟进" :action="follow" @done="changed()" :ready="!!next"
            @open="tier=data.follow_up?.tier??'standard'; next=data.follow_up?.next_contact??''"
            field="跟进记录" description="记录客户阶段、近期需求及下次联系日。不要录入证件、密钥或聊天原文。历史记录在操作记录中查看。">
            <div class="ds-form"><label>客户级别<select v-model="tier"><option v-for="(v,k) in tiers" :key="k" :value="k">{{v}}</option></select></label>
            <label>下次联系日<input v-model="next" type="date" required></label></div>
          </ActionDialog>
        </div>
        <details class="ds-guide">
          <summary>查看归因头与引擎映射</summary>
          <p>引擎 Team <code>{{ org.litellm_team_id || '尚未建立' }}</code>。同一成员的全部有效 Key 共用一份成员预算，同时受所属团队与组织的预算约束。</p>
          <pre>x-shuheng-customer-org-alias: {{ org.attribution_alias || '&lt;组织别名&gt;' }}
x-shuheng-customer-member-id: &lt;成员标识&gt;
x-shuheng-customer-team-id: &lt;可选团队编号&gt;</pre>
          <p>兼容 x-litellm-customer-org-alias、x-litellm-customer-member-id 和 x-litellm-customer-team-id。整组使用同一前缀。归因信息必须与令牌持有人相符。</p>
        </details>
      </div>
      <div class="ds-panel">
        <div class="ds-tabs"><button v-for="t in tabs" :key="t" :aria-pressed="tab === t" @click="tab=t">{{ t }}</button></div>
        <template v-if="tab === '成员'">
          <div class="ds-toolbar"><h2>成员 · {{ data.members.length }}</h2>
            <CustomerEditor v-if="active && admin" kind="成员" :detail="data" @saved="changed"/>
          </div>
          <p class="ds-tip">同一成员的新旧 API Key 共用个人额度。每次请求同时检查组织、所属团队和个人的上限。未分组成员不受团队额度限制。</p>
          <div v-if="data.members.length" class="ds-scroll"><table>
            <thead><tr><th>名称 / 成员标识</th><th>角色</th><th>团队</th><th>有效 Key</th><th>个人预算</th><th>状态</th><th v-if="active && (admin || finance)">操作</th></tr></thead>
            <tbody><tr v-for="m of data.members" :key="m.id">
              <td>{{ m.display_name }}<br/><code>{{ m.attribution_alias || m.id }}</code><small class="block">产品 · {{ scopeLabel(m.product_models) }}</small></td>
              <td>{{ statusLabel(m.role) }}</td><td>{{ team(m.customer_team_id) }}
                <small v-if="m.customer_team_id" class="block">共享 {{ money(current(m.customer_team_id)) }}</small>
              </td>
              <td>{{ m.keys }}</td><td>{{ money(current(m.id)) }}</td><td>{{ statusLabel(m.status) }}</td>
              <td v-if="active && (admin || finance)">
                <div v-if="m.status==='active'" class="ds-actions">
                  <CustomerBudgetDialog v-if="finance" :org-id="selected" :subject="m.id" :name="m.display_name" :current="current(m.id)" @saved="changed()"/>
                  <CustomerProductDialog v-if="admin" :detail="data" :target="m" @saved="changed()"/>
                  <CustomerEditor v-if="admin" kind="成员" :member="m" :detail="data" @saved="changed"/>
                  <ActionDialog v-if="admin" label="停用成员" :description="m.display_name + ' 将失去访问权限，名下全部令牌会被吊销。'"
                    color="destructive" variant="ghost" :action="note => disable(m.id, note)" @done="changed()"/>
                </div>
              </td>
            </tr></tbody>
          </table></div>
          <p v-else class="ds-empty">暂无成员，请先添加客户账号。</p>
        </template>
        <template v-else-if="tab === '团队'">
          <div class="ds-toolbar"><h2>团队 · {{ data.teams.length }}</h2>
            <CustomerEditor v-if="active && manage" kind="团队" :detail="data" @saved="changed"/>
          </div>
          <p class="ds-tip">团队预算由全体成员共享。归属同步后，现有和新签发的 API Key 自动执行团队限额，无需添加标签。转组前已预扣的请求仍计入原团队。</p>
          <div v-if="data.teams.length" class="ds-scroll"><table>
            <thead><tr><th>团队名称</th><th>团队编号</th><th>成员数</th><th>团队预算</th><th>站内观测 · 近 30 天</th><th v-if="active && (manage || finance)">操作</th></tr></thead>
            <tbody><tr v-for="t of data.teams" :key="t.id">
              <td>{{ t.name }}<small class="block">产品 · {{ scopeLabel(t.product_models) }}</small></td><td>{{ t.code }}</td><td>{{ data.members.filter(m => m.customer_team_id===t.id).length }}</td>
              <td>{{ money(current(t.id)) }}
                <small v-if="current(t.id)?.rpm || current(t.id)?.tpm" class="block">
                  {{ current(t.id)?.rpm ?? '不限' }} RPM · {{ current(t.id)?.tpm ?? '不限' }} TPM
                </small>
              </td>
              <td>
                <p>{{ [t.quality_feed?'质量分析':'',t.incident_feed?'故障排查':''].filter(Boolean).join(' / ') || '已关闭' }}</p>
                <p v-for="f in data.feeds.filter(r=>r.team_id===t.id)" :key="f.stream">{{ f.stream==='quality'?'质量':'故障' }} · {{f.total}} 条 · 失败 {{f.failed}} · 平均 {{f.mean_ms??'—'}} ms</p>
                <SButton variant="ghost" size="sm" @click="exportFeed(t.id)">导出观测汇总</SButton>
                <p v-if="feedError" role="alert">{{feedError}}</p>
              </td>
              <td v-if="active && (manage || finance)">
                <div class="ds-actions">
                  <CustomerBudgetDialog v-if="finance" :org-id="selected" :subject="t.id" :name="'团队 · ' + t.name"
                    :current="current(t.id)" @saved="changed()"/>
                  <CustomerProductDialog v-if="admin" :detail="data" :target="t" @saved="changed()"/>
                  <CustomerEditor v-if="manage" kind="团队" :team="t" :detail="data" @saved="changed"/>
                  <ActionDialog v-if="manage" label="删除团队" color="destructive" variant="ghost" :description="'将删除空团队 ' + t.name"
                    :action="note => removeTeam(t.id, note)" @done="changed()"/>
                </div>
              </td>
            </tr></tbody>
          </table></div>
          <p v-else class="ds-empty">尚未分组。可先新建团队，再编辑成员的团队归属。</p>
        </template>
        <template v-else-if="tab === '预算版本'">
          <section v-if="active && finance" aria-label="标签预算" class="space-y-2">
            <div class="ds-fields">
              <label>共享预算范围<select v-model="budgetScope">
                <option value="tag">计费标签</option><option value="test">测试环境</option><option value="prod">生产环境</option><option value="group">应用分组</option>
              </select></label>
              <label v-if="budgetScope==='group'">应用分组名<input v-model.trim="appGroup" maxlength="40" placeholder="与签发时的分组一致"></label>
              <label v-if="budgetScope==='tag'">计费标签<input v-model.trim="freeTag" maxlength="64" placeholder="输入令牌标签，如 support" list="billing-tag-list" /></label>
              <datalist id="billing-tag-list">
                <option v-for="value in new Set(data.versions.map(v=>v.tag).filter(Boolean))" :key="String(value)" :value="value ?? ''"/>
              </datalist>
              <div v-if="/^[a-zA-Z0-9_.-]{1,64}$/.test(tag)" class="flex items-end gap-2">
                <CustomerBudgetDialog :key="tag" :org-id="selected" :subject="selected" :tag="tag" :name="tagLabel(tag)" :current="chosen" @saved="changed()"/>
              </div>
            </div>
            <p class="ds-tip">环境和应用分组取自签发记录，从启用计量后累计。组织、团队、成员、标签和分组限额同时生效，任一命中即拒绝。组织钱包共享，环境分别限额。分组名区分大小写。</p>
          </section>
          <div v-if="data.versions.length" class="ds-scroll"><table>
            <thead><tr><th>生效时间</th><th>对象</th><th>版本</th><th>预算</th><th>RPM / TPM</th><th>Webhook</th><th>期中重置时间</th></tr></thead>
            <tbody><tr v-for="v of data.versions" :key="v.subject_id+v.version">
              <td>{{ formatTime(v.effective_at) }}</td><td>{{ subject(v) }}</td>
              <td>V{{ v.version }}</td><td>{{ money(v) }}</td><td>{{ v.rpm ?? '不限' }} / {{ v.tpm ?? '不限' }}</td>
              <td>{{ v.webhook ? '已开启' : '已关闭' }}</td><td>{{ formatTime(v.reset_at) }}</td>
            </tr></tbody>
          </table></div>
          <p v-else class="ds-empty">尚未分配预算。财务人员可在组织、团队或成员处设置上限。</p>
        </template>
        <CustomerUsageReport v-else-if="tab === '用量与成本' && can('ledger:read')" :org-id="selected"/>
        <template v-else>
          <div v-if="data.history.length" class="ds-scroll"><table>
            <thead><tr><th>时间</th><th>操作人</th><th>操作</th><th>原因</th></tr></thead>
            <tbody><tr v-for="(v,i) of data.history" :key="i">
              <td>{{ formatTime(v.occurred_at) }}</td><td>{{ v.actor }}</td><td>{{ actions[v.action.split('.').pop()!] ?? v.action }}</td><td>{{ v.note }}</td>
            </tr></tbody>
          </table></div>
          <p v-else class="ds-empty">暂无客户管理变更记录</p>
        </template>
      </div>
    </template>
    <p v-else class="ds-empty">正在读取组织详情…</p>
  </section>
</template>

<style scoped>
.cm-page h2 { font-size: 16px; font-weight: 600; overflow-wrap: anywhere; }
.cm-page summary { cursor: pointer; color: var(--ink); }
.cm-page .ds-guide { border-top: 1px solid hsl(var(--border)); padding: 12px 20px; }
.cm-page .ds-guide[open] > * + * { margin-top: 8px; }
.cm-page .ds-toolbar > div { min-width: 0; overflow-wrap: anywhere; }
.cm-page .ds-scroll { font-variant-numeric: tabular-nums; }
.cm-page .ds-scroll td { max-width: 340px; overflow-wrap: anywhere; white-space: normal; }
.cm-page .ds-actions { min-width: 220px; }
@media (max-width: 620px) {
  .cm-directory .ds-toolbar { flex-wrap: nowrap; }
  .cm-directory .ds-toolbar label { flex:1; min-width:0; }
  .cm-directory .ds-toolbar input { width:0; flex:1; min-width:0; }
  .cm-directory table, .cm-directory tbody { display:block; width:100%; min-width:0; }
  .cm-directory thead { position:absolute; clip-path:inset(50%); width:1px; height:1px; overflow:hidden; }
  .cm-directory tr { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center; padding:12px 14px; border-top:1px solid hsl(var(--border)); }
  .cm-directory .ds-scroll td { border:none; padding:3px 0; text-align:left; max-width:none; }
  .cm-directory td:first-child { font-size:15px; font-weight:600; }
  .cm-directory td:nth-child(2) { text-align:right; color:var(--ink); }
  .cm-directory td:nth-child(n+3):nth-child(-n+5) { color:hsl(var(--muted-foreground)); font-size:12px; grid-column:1; }
  .cm-directory td:nth-child(3)::before { content:'别名　'; }
  .cm-directory td:nth-child(4)::before { content:'归因　'; }
  .cm-directory td:nth-child(5)::before { content:'映射　'; }
  .cm-directory td:last-child { grid-area:3 / 2 / 6 / 3; padding-left:12px; }
}

</style>
