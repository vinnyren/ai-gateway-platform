<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatMicros, formatTime } from '../../format'
import { parseAmount, parseUsageAmount, toYuanInput } from '../../staff/money'
import { useStaff } from '../../staff/perms'
import ActionDialog from '../../staff/ActionDialog.vue'

const props = defineProps<{channel:Schemas['ChannelOut']; writable:boolean}>()
const {can}=useStaff()
const queries=useQueryClient()
const params={path:{channel_id:props.channel.id}}
const query=useQuery({
  queryKey:['supplier',props.channel.id],
  queryFn:()=>unwrap(api.GET('/api/v1/channels/{channel_id}/supplier',{params}))
})
const board=query.data
const state=computed(()=>board.value?.control)
const sample=computed(()=>state.value?.sample)
const policy=reactive<Schemas['SupplierPolicy']>({auto_propose:false,provider_scope:false,share:100,adaptive:false,borrow:false,reserve:10,queue_limit:10,quote_minutes:1440})
const expiresAt=computed(()=>state.value?.synchronized_at
  ? new Date(Date.parse(state.value.synchronized_at) + (state.value.policy?.quote_minutes ?? 1440)*60000)
  : undefined)
const daily=ref('')
const local=reactive({balance:'',allowance:'',remaining:'',queued:'',concurrent:'',input:'',output:''})
const version=ref(0)
const message=ref('')
const number=(v:string)=>v.trim() ? Number(v) : null
const yuan=(v:string)=>parseAmount(v,{allowZero:true})
const valid=computed(()=>Object.values(local).some(v=>v!=='') &&
  (!!local.input===!!local.output) && (!!local.allowance===!!local.remaining) &&
  [local.balance,local.input,local.output].every(v=>yuan(v)!==null))
function prepare(){
  version.value=state.value!.revision
  Object.assign(policy,state.value!.policy)
  daily.value=policy.daily_micros?(policy.daily_micros/1e6).toFixed(6).replace(/\.?0+$/,''):''
  Object.assign(local,{
    balance:toYuanInput(sample.value?.balance_micros),
    input:toYuanInput(sample.value?.input_micros),
    output:toYuanInput(sample.value?.output_micros),
    allowance:String(sample.value?.allowance??''), remaining:String(sample.value?.remaining??''),
    queued:String(sample.value?.queued??''),concurrent:String(sample.value?.concurrent??'')
  })
}
async function change(action:Schemas['SupplierAction']['action'],note:string,upload=false) {
  const body:Schemas['SupplierAction']={note,action,revision:version.value}
  if(action==='save') body.policy={...policy,daily_micros:parseUsageAmount(daily.value)??null}
  if(upload) body.sample={
    balance_micros:yuan(local.balance),allowance:number(local.allowance),remaining:number(local.remaining),
    concurrent:number(local.concurrent),queued:number(local.queued),
    input_micros:yuan(local.input),output_micros:yuan(local.output)
  }
  await unwrap(api.POST('/api/v1/channels/{channel_id}/supplier',{params,body}))
  await Promise.all([query.refetch(),...['channels','supply-guard','approvals'].map(key=>queries.invalidateQueries({queryKey:[key]}))])
  message.value={save:'调速策略已更新',sync:'已重新核对余量、成本和排队状态',gate:'已启用门禁',admit:'已复核准入',quote:'已提交调价审批'}[action]
}
</script>

<template>
  <details>
    <summary class="cursor-pointer font-semibold">供应商余量、报价与准入</summary>
    <SAlert v-if="query.error.value" color="destructive" :description="errorText(query.error.value)" />
    <SSpinner v-if="query.isPending.value" />
    <div v-if="state && board" class="flex flex-col gap-3 pt-3">
      <div class="bar">
        <strong>{{board.blocked?'限制投影':'供应检查未拦截'}} · 目标权重 {{board.weight}} · RPM {{board.rpm??'—'}}</strong>
        <SButton variant="outline" size="sm" @click="query.refetch()">刷新采集记录</SButton>
      </div>
      <p v-if="board.blocked" class="risk">{{board.blocked}}</p>
      <p v-if="message" role="status">{{message}}</p>
      <p class="help">凭证托管 · {{board.key_source==='transit'?'Transit 启动解封':board.key_source==='local'?'本地密钥环':'未配置'}} · 验真采集 · {{board.probe_service?'已登记服务':'未启用外部服务'}}。轮换或到期后请先检查同步回读，再重新试跑。</p>
      <p class="help">{{board.local?'当前为隔离环境，只采集本地样本。':board.adapter?'随渠道同步任务读取已登记的适配器。':'前往 Gateway 管理登记采集地址，当前仅统计本地结算。'}}余额与排队数据按最近快照显示，实际限流以网关同步结果为准。</p>
      <p v-if="state.error" class="risk">{{state.error}}</p>
      <p v-if="sample">{{formatTime(state.synchronized_at)}} · 余额 {{sample.balance_micros==null?'未上报':formatMicros(sample.balance_micros)}} · 剩余 {{sample.remaining??'—'}} / {{sample.allowance??'—'}} 次 · 并发 {{sample.concurrent??'—'}} · 排队 {{sample.queued??'—'}}</p>
      <p v-else>上游快照未上报</p>
      <p>今日{{state.policy?.provider_scope?'同供应商':'本渠道'}}已结算成本 {{formatMicros(state.adjustment?.spend??0)}} · 日预算 {{state.policy?.daily_micros?formatMicros(state.policy.daily_micros):'未设置'}} · 缺少成本 {{state.adjustment?.missing??0}} 条 · 调速至 {{state.adjustment?.factor??100}}%</p>
      <p class="help">最近正式全量抽检 · 五库平均分 {{state.adjustment?.quality??'暂无可判定记录'}}。演练样本不计分，随余量同步更新。</p>
      <p v-if="state.adjustment?.reasons?.length" class="risk">{{state.adjustment.reasons.join('、')}}</p>
      <div class="choices" v-if="writable">
        <ActionDialog label="设置调速" @open="prepare" :ready="parseUsageAmount(daily)!==null"
          :action="(note:string)=>change('save',note)"
          description="按北京时间自然日汇总结算成本，调速仅应用于当前渠道。设置日预算后，超支或成本缺失会在同步时摘除渠道。">
          <div class="alert-fields">
            <label>日预算（元，最多六位小数，可留空）<input v-model="daily" inputmode="decimal"/></label>
            <label>报价有效期（分钟）<input type="number" min="1" max="10080" required v-model.number="policy.quote_minutes"/></label>
            <p class="wide help">按最近一次成功采集计时。提交和复核时均检查报价有效期，超时请先同步。采集失败时保留历史快照供核对。</p>
            <label>余量预警线（%）<input type="number" min="1" max="95" required v-model.number="policy.reserve"/></label>
            <label>排队预警数<input type="number" min="1" required v-model.number="policy.queue_limit"/></label>
            <label>基准份额（%）<input type="number" min="1" max="100" required v-model.number="policy.share"/></label>
            <label class="wide"><input type="checkbox" v-model="policy.provider_scope"/>汇总同供应商、同合规等级下所有渠道的日成本</label>
            <label class="wide"><input type="checkbox" v-model="policy.auto_propose" :disabled="!can('price_book:request')"/>报价变化自动提交采购调价审批</label>
            <p class="wide help">仅对有效且可比较的输入、输出单价生成提案。待审期间继续使用原价，撤回或驳回后同一报价须手动重提。</p>
            <label class="wide"><input type="checkbox" v-model="policy.adaptive"/>按余量和排队状态自动调速</label>
            <label class="wide"><input type="checkbox" :disabled="!policy.adaptive" v-model="policy.borrow"/>无预警时借用剩余份额至原上限</label>
            <p class="wide">启用调速后，触及预警线时按基准份额的一半投影权重与 RPM，上游额度耗尽则摘除。同步恢复后再回切。</p>
          </div>
        </ActionDialog>
        <ActionDialog v-if="board.local" label="录入本地样本" @open="prepare" :ready="valid"
          :action="(note:string)=>change('sync',note,true)"
          description="用一份完整样本替换上次快照，空白表示未上报。总次数与剩余次数、输入与输出报价须成对填写。">
          <div class="alert-fields">
            <label>上游余额（元）<input v-model="local.balance" inputmode="decimal"/></label>
            <label>总次数<input v-model="local.allowance" type="text" inputmode="numeric" pattern="[0-9]+"/></label>
            <label>剩余次数<input v-model="local.remaining" type="text" inputmode="numeric" pattern="[0-9]+"/></label>
            <label>并发请求数<input v-model="local.concurrent" type="text" inputmode="numeric" pattern="[0-9]+"/></label>
            <label>排队请求数<input v-model="local.queued" type="text" inputmode="numeric" pattern="[0-9]+"/></label>
            <label>输入报价（元/百万）<input v-model="local.input" inputmode="decimal"/></label>
            <label>输出报价（元/百万）<input v-model="local.output" inputmode="decimal"/></label>
          </div>
        </ActionDialog>
        <ActionDialog label="立即同步余量" @open="prepare" :action="(note:string)=>change('sync',note)"
          description="按当前快照和当日成本更新限流，触发预案时会变更渠道投影。" />
      </div>
      <p v-if="sample?.input_micros!=null && sample.output_micros!=null">上游每百万 token 报价 · 输入 {{ formatMicros(sample.input_micros) }} · 输出 {{formatMicros(sample.output_micros)}}</p>
      <p v-if="sample?.input_micros!=null && expiresAt">报价有效至 {{formatTime(expiresAt.toISOString())}} · 提交和审批均按服务端时间核验。调价只改变采购成本。</p>
      <div class="bar" v-if="state.suggestion">
        <span>调价建议 · 基于价目 v{{state.suggestion.version}}，仅调整此渠道的输入和输出成本。</span>
        <ActionDialog v-if="writable && can('price_book:request')" label="提交调价建议" @open="prepare"
          :action="(note:string)=>change('quote',note)" :disabled="!!state.error" description="提交到现有价目审批队列。审批通过前保持原价格。" />
      </div>
      <p v-if="state.approval_id">最近审批号 {{state.approval_id}}</p>
      <p>准入门禁 · {{state.gated?'已启用':'未启用'}} · {{state.admitted?'有复核记录':'暂无复核记录'}}</p>
      <p class="help">生产新建正式渠道默认开启门禁。兼容接口先绑定连接并试跑当前版本。原生对话接口核查模型价目。对话模型均需通过正式五库验真，再由另一位平台管理员放行。演练报告不能用于正式准入。</p>
      <div v-if="writable && can('channel:manage_experiment')" class="choices">
        <ActionDialog v-if="!state.gated" label="启用准入门禁" @open="prepare" color="warning"
          :action="(note:string)=>change('gate',note)" description="启用后立即停止当前渠道接单，完成独立复核后才能恢复。此开关不可撤销。" />
        <template v-else>
          <ActionDialog label="复核放行" @open="prepare" :disabled="!!board.requirement"
            :action="(note:string)=>change('admit',note)" description="放行当前版本及凭证，配置变更后须重新复核。" />
          <p v-if="board.requirement">{{board.requirement}}</p>
        </template>
        <RouterLink v-if="!channel.personal_plan && channel.model_kind.endsWith('_chat') && can('maintenance:read')"
          :to="{path:'/admin/runtime',query:{probe:channel.id}}">查看五库验真</RouterLink>
      </div>
    </div>
  </details>
</template>
