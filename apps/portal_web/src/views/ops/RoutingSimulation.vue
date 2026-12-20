<script setup lang="ts">
import { computed } from 'vue'
import type { Schemas } from '../../api/client'

const props = defineProps<{ report: Schemas['RoutingSimulation'] }>()
const labels: Record<keyof Schemas['RoutingPolicy'], string> = {
  admission: '接口版本、限流与项目预算', cost_plan: '成本与质量约束', key_rules: '密钥签发规则', strategy: '默认策略', latency_percent: '延迟容差（%）', retries: '同组重试次数', retry_after: '重试间隔（秒）',
  timeout: '超时（秒）', allowed_fails: '允许失败次数', cooldown: '冷却时长（秒）', sticky: '会话亲和',
  weighted: '加权切换', enforce_limits: '部署限流', groups: '路由分组', fallback: '降级链',
  retry_rules: '按异常重试', budgets: '供应商日预算', cache: '缓存后端', cache_ttl: '缓存有效期（秒）',
  global_limit: '全局并发', dynamic: '动态限流', saturation: '饱和阈值（%）', borrow: '可超借主体',
  split: '均分主体', multiple: '超借倍数', cache_plan: '缓存目标', similarity: '相似度（%）'
}
const triggers: Record<string, string> = {
  fallbacks: '常规错误', context_window_fallbacks: '上下文超限', content_policy_fallbacks: '内容策略违规'
}
const affected = computed(() => props.report.impact.filter(d => d.affected))
const fields: Record<string,string> = {
  networks:'地域映射',code:'地区编码',cidr:'网段',ceilings:'联动预算',level:'层级',subject:'生效主体',period:'预算周期',micros:'上限（微元）',require_project:'强制项目归属',
  profile:'选路档位', tags:'令牌标签', max_cost_micros:'单请求成本上限（微元）', explore:'探索流量（%）', premium:'探索溢价（%）',
  max_attempts:'总尝试上限', connect_ms:'连接毫秒', first_token_ms:'流式首包毫秒', breaker_percent:'共享熔断故障率（%）',
  breaker_samples:'熔断样本数', fallback_text:'最终兜底话术', default_output:'默认输出上限', retire:'到期停用 v1',
  ...labels, ...triggers, endpoints:'接口登记', endpoint:'路径', v2:'v2 范围', tenants:'试用主体', sunset:'预计弃用日期', idempotency_seconds:'幂等窗口（秒）', scope:'维度', scopes:'限流规则', rpm:'每分钟请求', tpm:'每分钟 Token', parallel:'并发',
  projects:'项目预算', project:'项目', daily_micros:'每天微元', wait_ms:'等待毫秒', floor:'质量底线',
  rules:'条件选路', priority:'优先级', min_inputs:'输入下限', remaining_below:'剩余预算低于（%）', action:'动作', rollout:'放量比例（%）', live_retry:'按近期故障调整重试率', channels:'评分', channel:'渠道', quality:'质量', retry_percent:'预期重试率（%）', name:'组名',
  members:'组成员', model:'模型', count:'次数', error:'异常', kind:'条件', source:'来源', targets:'目标',
  provider:'供应商', daily:'日预算（元）', style:'命名规则', prefix:'前缀', pseudonym:'令牌摘要'
}
const values: Record<string,string> = {
  ...triggers, day:'每日',week:'每周',month:'每月',year:'每年',organization:'内控组织',project:'项目', all:'全部门户令牌', pilot:'限定试用', tenant:'租户或部门', key:'令牌', ip:'来源 IP', model:'入口模型',
  economy:'省钱', quality:'质量优先', balanced:'均衡',
  team:'团队', customer_organization:'客户组织', 'simple-shuffle':'加权随机',
  'cost-based-routing':'最低成本', 'latency-based-routing':'最低延迟', 'least-busy':'最少并发',
  prefer:'优先使用目标渠道', restrict:'仅限目标渠道', priority:'按成员优先级', off:'关闭', none:'无', free:'不限', local:'本地缓存'
}
function describe(value: unknown, field = ''): string {
  if (Array.isArray(value)) return value.map(v => describe(v, field)).join(' / ') || '无'
  if (value && typeof value === 'object') return Object.entries(value).map(([key,v]) =>
    (fields[key] ?? key) + ' ' + describe(v, key)).join('，')
  if (typeof value === 'boolean') return value ? '开启' : '关闭'
  if (value === null || value === '') return '未指定'
  const text = String(value)
  return ['level','period','action','v2','scope','kind','strategy','style','borrow','split','cache','cache_plan'].includes(field)
  return ['profile','action','v2','scope','kind','strategy','style','borrow','split','cache','cache_plan'].includes(field)
    ? values[text] ?? text : text
}
function display(value: string, field: string) {
  if (value === '未接管') return value
  try { return describe(JSON.parse(value), field) }
  catch { return '格式异常，请重新仿真' }
}
</script>

<template>
  <section class="simulation" aria-label="仿真报告">
    <h3>仿真 #{{ report.simulation_id }} · {{ report.previous ? '基于修订 #' + report.previous : '首次接管' }}
      <span v-if="report.restore"> · {{ report.restore === report.previous ? '重新同步' : '恢复修订 #' + report.restore }}</span>
    </h3>
    <p>近 30 天客户结算样本中，{{ report.affected_tenants }} 个租户的 {{ report.affected_calls }} 次调用可能受影响。涉及 {{ affected.length }} 个模型及分组入口。</p>
    <p v-if="report.drift.length" class="warning">当前网关与门户基线有差异，本次同步将覆盖受管字段。请核对 {{ report.drift.join('、') }}。</p>
    <div v-if="report.diff.length" class="scroll">
      <table>
        <thead><tr><th>配置项</th><th>门户基线</th><th>拟发布值</th></tr></thead>
        <tbody>
          <tr v-for="item in report.diff" :key="item.field">
            <th>{{ labels[item.field as keyof typeof labels] ?? item.field }}</th>
            <td>{{ display(item.before, item.field) }}</td><td>{{ display(item.after, item.field) }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else>与当前门户修订相同。重新下发仍会创建修订并切换受管缓存命名空间。</p>
    <div v-if="report.impact.length" class="scroll">
      <table>
        <thead><tr><th>模型或分组</th><th>原候选渠道</th><th>新候选渠道</th><th>样本调用</th></tr></thead>
        <tbody>
          <tr v-for="item in report.impact" :key="item.model">
            <th>{{ item.model }}<small v-if="item.affected">可能受影响</small></th>
            <td>{{ item.before.join('、') || '—' }}
              <small v-for="(names, kind) in item.previous_fallbacks" :key="kind">{{ triggers[kind] }} → {{ names.join('、') || '无候选' }}</small>
            </td>
            <td :class="{warning: !item.after.length}">{{ item.after.join('、') || '无直接候选' }}
              <small v-for="(names, kind) in item.proposed_fallbacks" :key="kind">{{ triggers[kind] }} → {{ names.join('、') || '无候选' }}</small>
            </td>
            <td>{{ item.calls }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else>暂无公开渠道。接入新渠道后请重新核对策略。</p>
    <p>仿真排除待同步和冷却中的渠道。实际选路还受请求权限、实时预算和负载影响。仿真不调用上游。</p>
  </section>
</template>

<style scoped>
.simulation { display:grid; grid-template-columns:minmax(0,1fr); gap:10px; min-width:0 }
h3, th { color:var(--ink); font-weight:600 }
p, small { color:hsl(var(--muted-foreground)); line-height:1.6 }
small { display:block; font-weight:400 }
.scroll { overflow:auto; max-height:310px; border:1px solid hsl(var(--border)); border-radius:7px }
table { width:100%; min-width:480px; text-align:left; table-layout:fixed; font-size:13px }
td, th { padding:8px 12px; border-bottom:1px solid hsl(var(--border)); overflow-wrap:anywhere; vertical-align:top }
td { font-family:ui-monospace,monospace }
thead { position:sticky; top:0; background:hsl(var(--muted)) }
thead th:first-child { width:25% }
.warning { color:#854d0e; background:#fffaeb }
</style>
