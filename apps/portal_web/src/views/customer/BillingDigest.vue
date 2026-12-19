<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'

const props = defineProps<{ orgId:string; bills?:Schemas['StatementOut'][] }>()
const params = computed(() => ({path:{org_id:props.orgId}}))
const endpoint = '/api/v1/customer-orgs/{org_id}/billing-digest'
const info = useQuery({
  queryKey:['billing-digest',computed(()=>props.orgId)],
  queryFn:()=>unwrap(api.GET(endpoint,{params:params.value})),
  refetchInterval:q => q.state.data?.jobs.some(j => !j.ready_at && !j.failed) ? 2000 : false
})
const board = computed(() => info.data.value)
const selected = ref<Schemas['DigestPreference']['frequency']>('none')
const bill = ref('')
const error = ref('')
const notice = ref('')
const pending = ref(false)
watch(() => board.value?.frequency, value => { if (value) selected.value = value }, {immediate:true})
watch(() => props.bills, items => { bill.value = items?.[0]?.id ?? '' },{immediate:true})
async function save(exporting:boolean) {
  pending.value = true
  notice.value = error.value = ''
  try {
    if (exporting) {
      await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/billing-digest/exports',{
        params:params.value,body:{statement_id:bill.value,request_id:crypto.randomUUID()}
      }))
      notice.value='已提交后台导出，完成后会收到站内通知。'
    } else {
      await unwrap(api.PUT(endpoint,{params:params.value,body:{frequency:selected.value}}))
      notice.value='已更新站内订阅频率。'
    }
    await info.refetch()
  } catch (e) {error.value=errorText(e)}
  finally {pending.value=false}
}
async function file(job:Schemas['BillJob']) {
  try {
    await download('/api/v1/customer-orgs/'+props.orgId+'/billing-digest/exports/'+job.id,'billing-'+job.period+'.xlsx')
  } catch(e) {error.value=errorText(e)}
}
</script>

<template>
  <section class="digest work-panel p-5" aria-label="账单订阅与预算预测">
    <h2 class="font-semibold text-base">账单订阅与预算预测</h2>
    <SAlert v-if="error || info.error.value" color="destructive" :description="error || errorText(info.error.value)" />
    <template v-if="board">
      <p>每期结束后通过站内信发送上期已结算的调用金额。按北京时间统计，周一开始新一周。正式月结单独出账。</p>
      <div>
        <select v-model="selected" aria-label="站内订阅频率">
          <option value="none">不订阅</option><option value="daily">每天</option>
          <option value="weekly">每周</option><option value="monthly">每月</option>
        </select>
        <SButton size="sm" variant="outline" :disabled="pending || selected===board.frequency" @click="save(false)">保存订阅</SButton>
        <span v-if="board.last_delivery">上次推送 {{ formatTime(board.last_delivery) }}</span>
      </div>
      <p v-if="board.cap_micros">本期组织预算已用 {{formatMicros(board.used_micros)}} / {{formatMicros(board.cap_micros)}}，{{ formatTime(board.reset_at) }} 重置。</p>
      <p v-else>尚未设置组织预算，仅显示日均消费。</p>
      <div v-for="e in board.estimates" :key="e.days">
        <b>近 {{ e.days }} 个完整自然日</b>
        <span>日均 {{ formatMicros(e.daily_micros) }}</span>
        <span v-if="board.cap_micros">{{ e.projected_end ? '预计 '+formatTime(e.projected_end)+' 耗尽' : e.actual_micros ? '按当前日均预计重置前不会耗尽' : '暂无消费，无法预测' }}</span>
      </div>
      <p>预测仅按过去日均金额和本期剩余预算计算，未结算调用与后续调价可能影响结果。</p>
      <div v-if="bills?.length">
        <select v-model="bill" aria-label="后台导出账期">
          <option v-for="b in bills" :key="b.id" :value="b.id">{{ b.period }} · {{ formatMicros(b.amount_due_micros) }}</option>
        </select>
        <SButton size="sm" variant="outline" :disabled="!bill || pending" @click="save(true)">后台导出月账单</SButton>
      </div>
      <p v-if="notice" role="status">{{ notice }}</p>
      <div v-for="job in board.jobs" :key="job.id">
        <span>{{job.period}} · {{ formatTime(job.created_at) }}</span>
        <template v-if="job.ready_at">
          <span>七天内有效，{{ formatTime(job.expires_at) }} 到期</span>
          <SButton size="sm" variant="outline" @click="file(job)">下载导出文件</SButton>
        </template>
        <span v-else>{{ job.failed?'生成失败，请重新提交':'生成中…' }}</span>
      </div>
    </template>
  </section>
</template>
<style scoped>
.digest {display:grid;gap:10px;min-width:0;font-size:13px}
.digest div {display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap}
p {color:hsl(var(--muted-foreground))}
select {padding:7px 10px;background:hsl(var(--background));border:1px solid hsl(var(--input));border-radius:6px}
</style>
