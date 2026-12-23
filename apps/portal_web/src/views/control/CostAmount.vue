<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, unwrap, errorText } from '../../api/client'
import { formatTime, formatMicros } from '../../format'

const props = defineProps<{
  label:string
  amount:string
  start:string
  end:string
  department?:string
  dimension?:'project'|'model'
  match?:string|null
  estimate?:string|null
}>()
const open = ref(false)
const page = ref(1)
const query = computed(() => ({
  start:props.start, end:props.end, department_id:props.department,
  dimension:props.dimension ?? 'all' as const, key:props.match ?? '', page:page.value
}))
const valid = computed(() => !props.dimension || props.match != null)
const { data, isFetching, error, refetch } = useQuery({
  queryKey:['showback-calls',query],
  enabled:false,
  gcTime:0,
  retry:false,
  queryFn:()=>unwrap(api.GET('/api/v1/reports/showback/calls',{params:{query:query.value}}))
})
watch(()=>[props.department,props.start,props.end,props.dimension,props.match,props.amount],() => {
  open.value = false
  page.value = 1
})
function toggle() {
  open.value = !open.value
  if (open.value) void refetch()
}
watch(page,()=>{ if (open.value && Number.isInteger(page.value) && page.value>0) void refetch() }, {flush:'post'})
</script>
<template>
  <div class="amount">
    <button v-if="valid" class="read" type="button" :aria-expanded="open" @click="toggle">
      ¥{{ amount }}<span v-if="estimate"> · 预计可省 ¥{{ estimate }}</span>
      <span class="sr-only"> · {{ label }}调用明细</span>
    </button>
    <span v-else>¥{{ amount }} · 旧报表缺少归属编号，请在实时分析选择同一周期</span>
    <section v-if="open" :aria-label="label+'逐笔成本'" class="calls">
      <p>按当前权限查阅留存明细，调用号已脱敏。节省金额为假设折扣试算。</p>
      <p v-if="isFetching" role="status">正在核对调用…</p>
      <p v-else-if="error" role="alert">{{ errorText(error) }}</p>
      <template v-else-if="data">
        <p>可见 {{ data.count }} 笔，已知成本 ¥{{ data.known_yuan }}</p>
        <p v-if="data.known_yuan !== amount">与报表金额不同。请核对授权、保留期限和日汇总时间。</p>
        <ol>
          <li v-for="call in data.calls" :key="call.call_ref">
            <code>{{ call.call_ref }}</code> · {{ formatTime(new Date(call.at_ms).toISOString()) }}
            <div>{{ call.model }} · {{ call.succeeded?'成功':'失败' }} · 缓存读取 {{ call.cache_read }} Token ·
              {{ call.cost_micros == null ? '未定价' : formatMicros(call.cost_micros) }}
            </div>
          </li>
        </ol>
      </template>
      <label v-if="page!==1 || (data && data.count>50)">每页 50 笔，页码
        <input v-model.lazy.number="page" type="number" min="1" :max="data ? Math.ceil(data.count/50) : 1000000" />
      </label>
    </section>
  </div>
</template>
<style scoped>
.amount { min-width:0; max-width:100%; overflow-wrap:anywhere }
.read { min-height:32px; color:hsl(var(--primary)); text-decoration:underline; text-underline-offset:4px; text-align:left }
.read span { font-weight:400 }
.calls { min-width:0; padding:10px; margin-top:6px; border:1px solid var(--border); border-radius:6px; font-weight:400 }
.calls p,.calls li { font-size:12px; margin:5px 0 }
.calls li { border-top:1px solid var(--border); padding:6px 0 }
.calls ol { max-height:320px; overflow-y:auto }
.calls input { width:80px; border:1px solid var(--border); padding:5px }
@media(max-width:640px) { .read { min-height:44px } }
</style>
