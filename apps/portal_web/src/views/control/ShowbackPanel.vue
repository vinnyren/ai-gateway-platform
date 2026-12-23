<script setup lang="ts">
import CostAmount from './CostAmount.vue'
import { ref, computed, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
const props=defineProps<{month:string; departmentId?:string}>()
const cadence=ref<'month'|'week'>('month')
function defaultAnchor(month:string) {
  const today=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date())
  return today.startsWith(month+'-')?today:month+'-01'
}
const anchor=ref(defaultAnchor(props.month))
watch(()=>props.month,month=>{anchor.value=defaultAnchor(month)})
const discount=ref(20)
const expanded=ref(false)
const args=computed(()=>({anchor:anchor.value,cadence:cadence.value,discount:discount.value,department_id:props.departmentId}))
const valid=computed(()=>/^20\d\d-\d\d-\d\d$/.test(anchor.value) && Number.isInteger(discount.value) && discount.value>0 && discount.value<100)
const analysis=useQuery({
  queryKey:['showback',args],
  queryFn:()=>unwrap(api.GET('/api/v1/reports/showback',{params:{query:args.value}})),
  enabled:computed(()=>expanded.value && valid.value)
})
const scope=computed(()=>({department_id:props.departmentId!,cadence:cadence.value}))
const inbox=useQuery({
  queryKey:['cost-inbox',scope],
  queryFn:()=>unwrap(api.GET('/api/v1/reports/cost-inbox/{department_id}/{cadence}',{params:{path:scope.value}})),
  enabled:computed(()=>!!props.departmentId && expanded.value),
  refetchOnWindowFocus:false
})
const subscribing=ref(false)
const notice=ref('')
const archived=ref(false)
const delivery=inbox.data
const report=computed(()=>archived.value?delivery.value?.report:analysis.data.value)
watch([cadence,anchor,discount,()=>props.departmentId],()=>{archived.value=false; notice.value=''})
async function subscribe(){
  const path=scope.value
  const enabled=!delivery.value?.subscribed
  subscribing.value=true
  notice.value=''
  try{
    await unwrap(api.PUT('/api/v1/reports/cost-inbox/{department_id}/{cadence}',{params:{path},body:{enabled}}))
    archived.value=false
    await inbox.refetch()
  }catch(e){notice.value=errorText(e)}
  finally{subscribing.value=false}
}
</script>
<template>
  <details class="rounded-lg border bg-card p-4 text-sm" @toggle="expanded=($event.target as HTMLDetailsElement).open">
    <summary class="cursor-pointer font-semibold">成本周报与月报</summary>
    <section aria-label="成本分析" class="mt-3 space-y-4">
      <div class="flex flex-wrap items-end gap-3">
        <label>对比周期<select v-model="cadence"><option value="month">自然月</option><option value="week">自然周</option></select></label>
        <label>对比基准日<input v-model="anchor" type="date" min="2001-01-01" max="2098-12-31" /></label>
        <label>降档试算折扣（%）<input v-model.number="discount" type="number" min="1" max="99" /></label>
        <SButton variant="outline" :disabled="!valid" :loading="analysis.isFetching.value" @click="archived=false;analysis.refetch()">更新分析</SButton>
      </div>
      <div v-if="departmentId" class="rounded-md border p-3 space-y-2">
        <div class="flex flex-wrap items-center gap-3">
          <strong>部门{{cadence==='week'?'周报':'月报'}} · 站内收件箱</strong>
          <SButton v-if="delivery" size="sm" variant="outline" :loading="subscribing" @click="subscribe">{{delivery.subscribed?'取消订阅':'订阅本部门报表'}}</SButton>
          <SButton v-if="delivery?.report" size="sm" variant="outline" @click="archived=!archived">{{archived?'返回实时分析':'查看最近送达'}}</SButton>
        </div>
        <p v-if="delivery?.delivered">最近送达 {{new Date(delivery.delivered).toLocaleString('zh-CN')}} · 下期自 {{delivery.due}} 起生成</p>
        <p class="text-muted-foreground">订阅后先收到上一完整周期的报表，此后由通知任务按期更新。仅本人有权查看对应部门时可取阅，保留最近一期，取消后移除。</p>
        <p v-if="notice || inbox.isError.value" role="alert">{{notice || errorText(inbox.error.value)}}</p>
      </div>
      <p v-else>选择具体部门可订阅站内报表。</p>
      <p v-if="archived" role="status">正在查看已送达报表。按 20% 假设折扣估算，金额按微元汇总并显示六位小数，缓存读取占比按输入与缓存读取总量计算。</p>
      <p v-else class="text-muted-foreground">使用上方选定的部门，按基准日所在周期与上一周期比较，周一开始。按假设折扣估算可节省费用，不变更实际路由。</p>
      <SAlert v-if="!archived && analysis.isError.value" color="destructive" :description="errorText(analysis.error.value)" />
      <template v-if="report && (valid || archived)">
        <p>{{ report.start }} 至 {{ report.until }}（不含） · 上期从 {{ report.previous }} 起</p>
        <details class="rounded border px-3 py-2 text-sm">
          <summary class="cursor-pointer font-medium">金额与缓存计算口径</summary>
          <p>已知成本按微元累加后以元展示，保留六位小数。点按金额查看逐笔明细。预计可省按合计成本乘折扣后向下取整到微元。未定价的调用无法计入已知成本。请按报表起止日核对，结束日不计入。</p>
          <p>缓存读取占比以读取量除以输入和缓存读取总量。预计可省按假设折扣计算，不会触发调价或修改实际账单。</p>
        </details>
        <dl class="grid gap-4 rounded-md bg-muted/50 p-3 sm:grid-cols-3 lg:grid-cols-5">
          <div><dt>本期已知成本</dt><dd><CostAmount label="本期" :amount="report.total" :start="report.start" :end="report.until" :department="departmentId" /></dd></div>
          <div><dt>上期已知成本</dt><dd><CostAmount label="上期" :amount="report.prior" :start="report.previous" :end="report.start" :department="departmentId" /></dd></div>
          <div><dt>环比</dt><dd>{{ report.change ?? '暂不可比' }}</dd></div>
          <div><dt>项目归属率</dt><dd>{{ report.attribution ?? '无调用' }}</dd></div>
          <div><dt>缓存读取占比</dt><dd>{{ report.cache_share ?? '无数据' }}</dd></div>
        </dl>
        <div class="grid gap-5 lg:grid-cols-2">
          <div v-for="kind in (['projects','models'] as const)" :key="kind" class="min-w-0 overflow-auto">
            <h3 class="font-medium">{{ kind==='models'?'模型构成与降档试算':'应用成本前十（按项目）' }}</h3>
            <p v-if="!report[kind].length" class="py-2 text-muted-foreground">本期没有汇总记录</p>
            <ul><li v-for="(r,i) in report[kind]" :key="i" class="flex flex-wrap justify-between gap-2 border-b py-2">
              <span>{{ r.name }} · {{ r.calls }} 次</span>
              <CostAmount :label="r.name" :amount="r.amount" :start="report.start" :end="report.until"
                :department="departmentId" :dimension="kind==='models' ? 'model' : 'project'" :match="r.key" :estimate="r.candidate" />
            </li></ul>
          </div>
        </div>
        <p>未见调用的有效令牌（最多 20 个） · {{ report.idle.join('、') || '无候选或本期未结束' }}</p>
        <p v-for="a in report.anomalies" :key="a" class="text-amber-700">{{ a }}</p>
        <ul class="list-disc pl-5"><li v-for="s in report.actions" :key="s">{{ s }}</li></ul>
      </template>
    </section>
  </details>
</template>
<style scoped>
label { display:grid; gap:4px }
input,select { border:1px solid var(--border); background:var(--background); border-radius:6px; padding:6px }
dt { color:var(--muted-foreground); font-size:12px }
dd { font-weight:600; margin-top:4px; font-variant-numeric:tabular-nums }
</style>
