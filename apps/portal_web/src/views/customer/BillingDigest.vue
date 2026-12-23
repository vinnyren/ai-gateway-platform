<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import DeliveryReceipt from './DeliveryReceipt.vue'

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
const byEmail=ref(false)
const byWebhook=ref(false)
const thresholds=ref<number[]>([])
const levels=computed(()=>[...new Set([70,85,95,100,...(board.value?.thresholds??[])])].sort((a,b)=>a-b))
const ordered=computed(()=>[...thresholds.value].sort((a,b)=>a-b))
const changed=computed(()=>board.value && (selected.value!==board.value.frequency||
  byEmail.value!==board.value.by_email||byWebhook.value!==board.value.by_webhook||
  ordered.value.join(',')!==board.value.thresholds.join(',')))
const bill = ref('')
const error = ref('')
const notice = ref('')
const pending = ref(false)
watch(()=>board.value && [board.value.frequency,board.value.by_email,board.value.by_webhook,board.value.thresholds.join(',')].join('/'),()=>{
  if(!board.value)return
  selected.value=board.value.frequency
  byEmail.value=board.value.by_email
  byWebhook.value=board.value.by_webhook
  thresholds.value=[...board.value.thresholds]
},{immediate:true})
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
      await unwrap(api.PUT(endpoint,{params:params.value,body:{frequency:selected.value,by_email:byEmail.value,by_webhook:byWebhook.value,thresholds:ordered.value}}))
      notice.value='已更新站内订阅频率和提醒设置。'
    }
    await info.refetch()
  } catch (e) {error.value=errorText(e)}
  finally {pending.value=false}
}
async function currentUsage() {
  pending.value=true
  error.value=notice.value=''
  try {
    await download('/api/v1/customer-orgs/'+props.orgId+'/statements/current/export','本月用量.xlsx')
  } catch(e) {error.value=errorText(e)}
  finally {pending.value=false}
}
async function file(job:Schemas['BillJob']) {
  try {
    await download('/api/v1/customer-orgs/'+props.orgId+'/billing-digest/exports/'+job.id,'billing-'+job.period+'-v'+(job.revision ?? 'history')+'.xlsx')
  } catch(e) {error.value=errorText(e)}
}
</script>

<template>
  <section class="digest work-panel p-5" aria-label="账单订阅与预算预测">
    <h2 class="font-semibold text-base">账单订阅与预算预测</h2>
    <SAlert v-if="error || info.error.value" color="destructive" :description="error || errorText(info.error.value)" />
    <div>
      <SButton variant="outline" size="sm" :disabled="pending" @click="currentUsage">下载本月用量</SButton>
      <span>按北京时间汇总本月已入账调用，供核对模型、次数和消费金额。正式金额以月结单为准。</span>
    </div>
    <template v-if="board">
      <p>每期结束后通过站内信发送上期已结算的调用金额。按北京时间统计，周一开始新一周。正式月结单独出账。</p>
      <div>
        <select v-model="selected" aria-label="站内订阅频率">
          <option value="none">不订阅</option><option value="daily">每天</option>
          <option value="weekly">每周</option><option value="monthly">每月</option>
        </select>
        <label><input type="checkbox" v-model="byEmail"/>同时发给组织管理员邮箱</label>
        <label><input type="checkbox" v-model="byWebhook"/>同时推送签名回调</label>
      </div>
      <div>
        <strong>预算用量提醒</strong>
        <label v-for="level in levels" :key="level"><input type="checkbox" v-model="thresholds" :value="level" :disabled="thresholds.length>=5&&!thresholds.includes(level)"/>达到 {{level}}%</label>
      </div>
      <p>阈值独立于账单频率。配置组织预算后，每个周期每档提醒一次。取消全部勾选即可关闭阈值提醒。</p>
      <p>邮件只发给在职管理员的已验证邮箱。签名回调将组织编号、统计周期及用量金额发送至平台登记的接收端，七天内未投递则过期。保存设置不会立即外发。</p>
      <div>
        <SButton size="sm" variant="outline" :disabled="pending || !changed" @click="save(false)">保存订阅</SButton>
        <span v-if="board.last_delivery">上次推送 {{ formatTime(board.last_delivery) }}</span>
      </div>
      <details>
        <summary>最近投递记录 · {{board.deliveries.length}}</summary>
        <SButton variant="outline" size="sm" :loading="info.isFetching.value" @click="info.refetch()">刷新投递状态</SButton>
        <p v-if="!board.deliveries.length">暂无记录，定时任务生成订阅摘要或预算提醒后可在此查看。</p>
        <p v-else>邮件受理后请到邮箱核实。回调结果在下一轮通知任务中更新。投递失败时请联系平台检查配置，账单金额不受影响。</p>
        <article v-for="(item,i) in board.deliveries" :key="i" class="py-2 border-t">
          <strong>{{item.title}}</strong> · {{formatTime(item.at)}} · 站内已发送
          <p v-if="item.period">{{item.period}}</p>
          <p v-if="item.email"><DeliveryReceipt channel="邮件" :status="item.email" :attempts="item.email_attempts" :retry="item.email_retry" /></p>
          <p v-if="item.webhook"><DeliveryReceipt channel="回调" :status="item.webhook" :attempts="item.webhook_attempts" :http="item.http_status" /></p>
        </article>
      </details>
      <p v-if="board.cap_micros">本期组织预算已用 {{formatMicros(board.used_micros)}} / {{formatMicros(board.cap_micros)}}，{{ formatTime(board.reset_at) }} 重置。</p>
      <p v-else>尚未设置组织预算，仅显示日均消费。</p>
      <div v-for="e in board.estimates" :key="e.days">
        <b>近 {{ e.days }} 个完整自然日</b>
        <span>日均 {{ formatMicros(e.daily_micros) }}</span>
        <span v-if="board.cap_micros">{{ e.projected_end ? '预计 '+formatTime(e.projected_end)+' 耗尽' : e.actual_micros ? '按当前日均预计重置前不会耗尽' : '暂无消费，无法预测' }}</span>
      </div>
      <p>预算含按量费用及点点抵扣前的计费金额。预测仅按过去日均金额和本期剩余预算计算，未结算调用与后续调价可能影响结果。</p>
      <div v-if="bills?.length">
        <select v-model="bill" aria-label="后台导出账期">
          <option v-for="b in bills" :key="b.id" :value="b.id">{{ b.period }} · {{ formatMicros(b.amount_due_micros) }}</option>
        </select>
        <SButton size="sm" variant="outline" :disabled="!bill || pending" @click="save(true)">后台导出月账单</SButton>
      </div>
      <p v-if="notice" role="status">{{ notice }}</p>
      <div v-for="job in board.jobs" :key="job.id">
        <span>{{job.period}} · 账单 {{job.statement_id.slice(-8)}} · {{job.revision?'第 '+job.revision+' 版':job.ready_at?'历史文件':'待生成'}} · {{ formatTime(job.created_at) }}</span>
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
.digest summary{cursor:pointer;padding:6px 0;font-weight:600}
.digest label{display:flex;align-items:center;gap:5px;cursor:pointer}
.digest input{accent-color:hsl(var(--primary))}
.digest div {display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap}
p {color:hsl(var(--muted-foreground))}
select {padding:7px 10px;background:hsl(var(--background));border:1px solid hsl(var(--input));border-radius:6px}
</style>
