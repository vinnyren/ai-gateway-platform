<script setup lang="ts">
import SupplierCharge from './SupplierCharge.vue'
import { ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, unwrap } from '../../api/client'
import { formatMicros } from '../../format'

const dayAt = (days: number) => new Date(Date.now()+28800000-days*86400000).toISOString().slice(0,10)
const day = ref(dayAt(0))
const opened = ref(false)
const exporting = ref(false)
const failure = ref('')
const {data, isFetching, error, refetch} = useQuery({
  queryKey:['daily-closing',day], enabled:() => opened.value && !!day.value, retry:false,
  queryFn:() => unwrap(api.GET('/api/v1/daily-closing',{params:{query:{day:day.value}}}))
})
async function exportDay() {
  const when=day.value
  exporting.value=true
  failure.value=''
  try { await download('/api/v1/daily-closing.csv?day='+when, '日对账-'+when+'.csv') }
  catch (err) { failure.value=errorText(err) }
  finally { exporting.value=false }
}
</script>
<template>
  <details class="ds-panel closing" @toggle="opened=($event.target as HTMLDetailsElement).open">
    <summary>每日对账 · 调用与现金分录</summary>
    <div class="ds-toolbar">
      <label>入账日期<input type="date" v-model="day" :min="dayAt(89)" :max="dayAt(0)" @change="failure=''"/></label>
      <SButton variant="outline" :loading="isFetching" :disabled="!day" @click="refetch()">重新核对</SButton>
      <SButton :loading="exporting" :disabled="!data || !!error" @click="exportDay">导出日对账</SButton>
    </div>
    <SAlert v-if="error||failure" color="destructive" :description="failure||errorText(error)" />
    <template v-if="data && !error">
      <p class="ds-tip">北京时间 · 在线明细按写入时间归集，今日尚未封账。按结算键核对，优先展示异常，最多显示 100 条。单日导出上限为 5 万条。</p>
      <p class="ds-tip">已结束的账日可按渠道逐笔登记上游凭证，绝对差额合计包含采购与客户入账差异。日终任务按组织暂停有差异的月结单，并在工单中按结算键登记差异。修正后在运行中心重试账本对账，复核通过自动解除。此处重新核对只刷新明细。</p>
      <p class="bad" v-if="data.held_customers.length">暂停出账 · {{data.held_customers.join('、')}}</p>
      <div class="figures">
        <span>已核对 <b>{{ data.checked }} 笔</b></span><span>应收 <b>{{ formatMicros(data.billed) }}</b></span>
        <span>已入账 <b>{{ formatMicros(data.posted) }}</b></span>
        <span :class="{bad:data.exceptions}">异常 <b>{{ data.exceptions }} 笔</b></span>
        <span>绝对差额合计 <b>{{ formatMicros(data.absolute_delta) }}</b></span>
        <span>已知成本 <b>{{ formatMicros(data.known_cost) }}</b> · 缺 {{ data.missing_cost }} 笔</span>
      </div>
      <div class="ds-scroll" v-if="data.rows.length"><table>
        <thead><tr><th>结果</th><th>客户 / 模型</th><th>价目</th><th>应收</th><th>入账</th><th>调用号 / 结算键</th><th>渠道与采购核对</th></tr></thead>
        <tbody><tr v-for="r in data.rows" :key="r.reference">
          <td :class="{bad:!['正常','点数','套餐'].includes(r.result)}">{{r.result}}</td>
          <td>{{ r.customer }} · {{ r.model || '未关联' }}</td><td>{{ r.version ?? '—' }}</td>
          <td>{{ formatMicros(r.billed) }}</td><td>{{ formatMicros(r.posted) }}</td>
          <td><p v-if="r.ticket_id">已建争议工单 · <code>{{r.ticket_id}}</code></p><code>{{r.call_id || '—'}}<br/>{{r.reference}}</code></td>
          <td><SupplierCharge :key="data.day + r.reference + ':' + r.revision" :day="data.day" :row="r"
              :closed="data.day < dayAt(0)" @changed="refetch()" /></td>
        </tr></tbody>
      </table></div>
      <p v-else class="ds-empty">账日暂无计量与消费分录</p>
    </template>
  </details>
</template>
<style scoped>
summary { padding:16px; font-weight:600; cursor:pointer }
.figures { display:flex; flex-wrap:wrap; gap:12px 24px; font-size:13px; padding:16px; font-variant-numeric:tabular-nums }
.bad { color:#b42318 }
td { max-width:330px; white-space:normal; overflow-wrap:anywhere }
</style>
