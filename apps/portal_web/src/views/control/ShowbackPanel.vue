<script setup lang="ts">
import { ref, computed } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
const props=defineProps<{month:string; departmentId?:string}>()
const cadence=ref<'month'|'week'>('month')
const anchor=ref(props.month+'-01')
const discount=ref(20)
const expanded=ref(false)
const args=computed(()=>({anchor:anchor.value,cadence:cadence.value,discount:discount.value,department_id:props.departmentId}))
const valid=computed(()=>/^20\d\d-\d\d-\d\d$/.test(anchor.value) && Number.isInteger(discount.value) && discount.value>0 && discount.value<100)
const analysis=useQuery({
  queryKey:['showback',args],
  queryFn:()=>unwrap(api.GET('/api/v1/reports/showback',{params:{query:args.value}})),
  enabled:computed(()=>expanded.value && valid.value)
})
const report=analysis.data
</script>
<template>
  <details class="rounded-lg border bg-card p-4 text-sm" @toggle="expanded=($event.target as HTMLDetailsElement).open">
    <summary class="cursor-pointer font-semibold">成本周报与月报</summary>
    <section aria-label="成本分析" class="mt-3 space-y-4">
      <div class="flex flex-wrap items-end gap-3">
        <label>对比周期<select v-model="cadence"><option value="month">自然月</option><option value="week">自然周</option></select></label>
        <label>对比基准日<input v-model="anchor" type="date" min="2001-01-01" max="2098-12-31" /></label>
        <label>降档试算折扣（%）<input v-model.number="discount" type="number" min="1" max="99" /></label>
        <SButton variant="outline" :disabled="!valid" :loading="analysis.isFetching.value" @click="analysis.refetch()">更新分析</SButton>
      </div>
      <p class="text-muted-foreground">使用上方选定的部门，按基准日所在周期与上一周期比较，周一开始。按假设折扣估算可节省费用，不变更实际路由。</p>
      <SAlert v-if="analysis.isError.value" color="destructive" :description="errorText(analysis.error.value)" />
      <template v-if="report && valid">
        <p>{{ report.start }} 至 {{ report.until }}（不含） · 上期从 {{ report.previous }} 起</p>
        <dl class="grid gap-4 rounded-md bg-muted/50 p-3 sm:grid-cols-3 lg:grid-cols-5">
          <div><dt>本期已知成本</dt><dd>¥{{ report.total }}</dd></div>
          <div><dt>上期已知成本</dt><dd>¥{{ report.prior }}</dd></div>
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
              <span>¥{{ r.amount }} <span v-if="r.candidate" class="text-emerald-700">预计可省 ¥{{ r.candidate }}</span></span>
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
