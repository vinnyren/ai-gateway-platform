<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useRoute } from 'vue-router'
import { api, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import { parseAmount } from '../../staff/money'
import { useStaff } from '../../staff/perms'

const route = useRoute()
const { can } = useStaff()
const region = ref<HTMLElement>()
const rows = ref<Schemas['Receipt'][]>([])
const plans = computed(() => Array.from(new Map(rows.value.map(r => [r.alias, r.upstream])),
  ([name, model]) => ({ name, title: `${name} · ${model}` })))
const input = ref('1')
const output = ref('3')
const selected = ref('')
const scenario = ref('')
const applied = ref('')
const message = ref('')
const busy = ref(false)
const labels: Record<string,string> = { json:'流水核算',stream:'流式去重',logic:'预算拦截' }
const filtered = computed(() => rows.value.filter(r =>
  (!selected.value || selected.value===r.alias) && (!scenario.value || scenario.value===r.case)))
const sum = (pick:(r:Schemas['Receipt'])=>number) => filtered.value.reduce((total,r)=>total+pick(r),0)
const money = (micros:number) => '¥'+(micros/1e6).toFixed(6)
async function refresh() {
  const i = parseAmount(input.value,{allowZero:true})
  const o = parseAmount(output.value,{allowZero:true})
  if(i==null || o==null || i>1e10 || o>1e10) {
    message.value='请输入 0 至 10000 元的单价，最多两位小数。'
    return
  }
  busy.value=true
  message.value=''
  try {
    rows.value=await unwrap(api.GET('/api/v1/integrations/probes/receipts/current',{
      params:{query:{input_micros:i,output_micros:o}}
    }))
    applied.value=`输入 ¥${i/1e6} · 输出 ¥${o/1e6} / 百万 Token`
  } catch {
    rows.value=[]
    message.value='无法读取已核对的实测回执，请检查实验权限和记录有效性。'
  } finally {
    busy.value=false
    if (route.query.evidence==='plans') {
      await nextTick()
      region.value?.scrollIntoView({block:'start'})
    }
  }
}
void refresh()
</script>

<template>
  <section v-if="rows.length || message" ref="region" aria-label="套餐实测与费用试算" class="receipts">
    <div class="intro">
      <div>
        <h2>套餐实测与费用试算</h2>
        <p>此处展示历史回执。记录来自 OpenCode 隔离网关。已逐笔核对上游型号、用量合计与流式结束标记。</p>
      </div>
      <span>仅内部实验</span>
    </div>
    <p>按需筛选模型与任务。填写每百万 Token 单价后重新试算，每次请求向上取整到微元。示例价格仅用于核算，不扣款，不代表供应商报价。演示追踪按网关实测时间重建，费用固定用示例价，修改试算单价不会改写历史记录。</p>
    <form @submit.prevent="refresh">
      <label>实验模型<select v-model="selected"><option value="">全部模型</option>
        <option v-for="p in plans" :key="p.name" :value="p.name">{{p.title}}</option></select></label>
      <label>测试任务<select v-model="scenario"><option value="">全部任务</option>
        <option v-for="(name,key) in labels" :key="key" :value="key">{{name}}</option></select></label>
      <label>输入单价（元）<input v-model="input" inputmode="decimal" :disabled="busy"/></label>
      <label>输出单价（元）<input v-model="output" inputmode="decimal" :disabled="busy"/></label>
      <SButton type="submit" size="sm" :disabled="busy">{{busy?'核算中':'重新试算'}}</SButton>
    </form>
    <p v-if="message" role="status">{{message}}</p>
    <template v-if="rows.length">
      <div class="summary" aria-live="polite">
        <div><span>核对一致</span><strong>{{filtered.length}} 次</strong></div>
        <div><span>输入 Token</span><strong>{{sum(r=>r.usage.prompt_tokens)}}</strong></div>
        <div><span>输出 Token</span><strong>{{sum(r=>r.usage.completion_tokens)}}</strong></div>
        <div><span>费用试算合计</span><strong>{{money(sum(r=>r.amount_micros))}}</strong></div>
      </div>
      <p>当前试算 · {{applied}}。耗时与首字均以毫秒计，非流式请求不统计首字。</p>
      <div class="sheet">
        <table>
          <thead><tr><th>实际版本 / 路由</th><th>任务 / 时间</th><th>输入 / 输出</th><th>网关 / 上游</th><th>首字</th><th>试算</th><th>观测</th></tr></thead>
          <tbody>
            <tr v-for="r in filtered" :key="r.trace_id">
              <td>{{r.upstream}}<small>{{r.route}}</small></td>
              <td>{{labels[r.case]}}<small>{{formatTime(r.at)}}</small></td>
              <td>{{r.usage.prompt_tokens}} / {{r.usage.completion_tokens}}</td>
              <td>{{r.duration_ms}} / {{r.supplier_ms}}</td><td>{{r.first_ms??'—'}}</td>
              <td>{{money(r.amount_micros)}}</td>
              <td><RouterLink v-if="can('observability:read')" :to="{path:'/admin/lens',query:{trace:r.trace_id}}">查看追踪</RouterLink><span v-else>无观测权限</span></td>
            </tr>
          </tbody>
        </table>
        <p v-if="!filtered.length">当前筛选没有记录。</p>
      </div>
    </template>
  </section>
</template>
<style scoped>
.receipts{display:grid;gap:14px;min-width:0;background:#fff;color:#192941;border:1px solid #dce5ec;border-radius:12px;padding:20px;scroll-margin-top:90px;font-size:13px;font-variant-numeric:tabular-nums}
.intro,form{display:flex;flex-wrap:wrap;align-items:center;gap:12px}
.intro{justify-content:space-between}
.intro>span{border-radius:5px;color:#086665;background:#e8f5f4;padding:4px 8px}
h2{font-size:17px;font-weight:650;margin-bottom:4px}
p,small,.summary span{color:#53667d;line-height:1.7}
form{align-items:end}
label{display:grid;gap:5px;font-size:12px;font-weight:550;min-width:0}
select,input{font:inherit;font-weight:400;border:1px solid #c2d0de;background:white;border-radius:6px;min-width:0;padding:7px 9px;min-height:34px}
input{width:125px}
.summary{display:grid;grid-template-columns:repeat(4,1fr);padding:13px;gap:12px;background:#f4f8fb;border-radius:7px}
strong,small{display:block}
strong{font-size:18px}
.sheet{overflow:auto;max-height:420px}
table{width:100%;white-space:nowrap;text-align:left}
th{background:#f2f6fa;position:sticky;top:0;font-weight:550}
td,th{padding:10px;border-bottom:1px solid #e5ebf0}
a{color:var(--brand,#006d74);text-decoration:underline;text-underline-offset:3px}
@media(max-width:650px){.receipts{padding:12px}.summary{grid-template-columns:1fr 1fr}strong{font-size:15px}form{display:grid;grid-template-columns:1fr 1fr}label:first-child{grid-column:1/-1}input{width:100%}}
</style>
