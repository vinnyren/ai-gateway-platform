<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import SupplierControl from './SupplierControl.vue'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'
import { formatTime } from '../../format'
import '../AlertControls.css'

const props = defineProps<{ channel: Schemas['ChannelOut']; manage: boolean }>()
const emit = defineEmits<{close: []}>()
const { can } = useStaff()
const queries = useQueryClient()
const params = {path: {channel_id:props.channel.id}}
const board = useQuery({
  queryKey: ['supply-guard', props.channel.id],
  refetchInterval: 3000,
  queryFn: () => unwrap(api.GET('/api/v1/channels/{channel_id}/guard', {params}))
})
const status = computed(() => board.data.value?.status)
const manual = computed(() => board.data.value?.orders.find(o => !o.closed_at && o.evidence.startsWith('circuit:')))
const readonly = computed(() => !props.manage || props.channel.status === 'archived')
const labels = {normal:'未摘除', open:'已申请摘除', observing:'回切观察中', held:'等待人工复核'}
const result = ref('')
const draft = reactive<Omit<Schemas['GuardEdit'],'note'>>({
  contract_end:'', automatic:false, verify_hold:false, fail_limit:3, pass_limit:2, notice_days:7, revision:0
})
function prepare() {
  const current = status.value!
  draft.contract_end = current.contract_end
    ? new Date(Date.parse(current.contract_end) + 8 * 3600000).toISOString().slice(0,16)
    : ''
  draft.automatic = current.automatic
  draft.verify_hold = current.verify_hold
  draft.fail_limit = current.fail_limit
  draft.pass_limit = current.pass_limit
  draft.notice_days = current.notice_days
  draft.revision = current.revision
}
async function refresh(message = '') {
  await Promise.all([board.refetch(),queries.invalidateQueries({queryKey:['channels']})])
  result.value=message
}
async function configure(note:string) {
  await unwrap(api.PUT('/api/v1/channels/{channel_id}/guard',{
    params,body:{...draft,note,contract_end:draft.contract_end ? draft.contract_end + '+08:00' : null}
  }))
  await refresh('预案已保存，请核对下方同步结果。')
}
const revision = ref(0)
function capture() {revision.value=status.value!.revision}
async function check(note:string) {
  await unwrap(api.POST('/api/v1/channels/{channel_id}/guard/check',{
    params,body:{revision:revision.value,note}
  }))
  await refresh('已检查，结果见下方。')
}
async function resume(note:string) {
  await unwrap(api.POST('/api/v1/channels/{channel_id}/guard/resume',{
    params,body:{revision:revision.value,note}
  }))
  await refresh('已提交恢复，请确认网关同步结果。')
}
async function resolve(order_id:number,note:string) {
  await unwrap(api.POST('/api/v1/channels/{channel_id}/guard/orders/{order_id}/resolve',{
    params:{path:{...params.path,order_id}}, body:{revision:revision.value,note}
  }))
  await refresh('已记录处理结论。')
}
</script>

<template>
  <section class="ds-panel alert-controls" aria-label="渠道预案与工单">
    <div class="content pt-4">
      <div class="bar">
        <strong>渠道预案 · {{ channel.name }}</strong>
        <div class="choices">
          <SButton size="sm" variant="outline" :loading="board.isFetching.value" @click="refresh()">刷新预案</SButton>
          <SButton size="sm" variant="ghost" @click="emit('close')">收起预案</SButton>
        </div>
      </div>
      <SAlert v-if="board.error.value" color="destructive" :description="errorText(board.error.value)" />
      <SSpinner v-if="board.isPending.value" />
      <template v-if="status">
        <div class="bar">
          <div>
            <strong v-if="manual" class="risk" role="alert">熔断（需人工） · 工单 #{{ manual.id }}</strong>
            <strong v-else :class="{risk:status.state==='held'||status.state==='open'}">{{ labels[status.state] }}</strong>
            · {{ status.automatic ? '自动巡检' : '仅手动拨测' }} · {{ status.verify_hold ? '验真异常自动摘除' : '验真异常仅告警' }}
            <p v-if="status.guard_reason">{{ status.guard_reason }}</p>
          </div>
          <div class="choices" v-if="!readonly">
            <ActionDialog label="设置预案" :action="configure" @open="prepare"
              description="预案只作用于当前渠道。自动摘除会停止向该渠道派发新请求，请先确认可用的备用渠道。">
              <div class="alert-fields">
                <label class="wide"><input type="checkbox" v-model="draft.automatic" />按渠道同步周期拨测并自动摘除、回切</label>
                <label v-if="can('channel:manage_experiment')" class="wide"><input type="checkbox" v-model="draft.verify_hold" />正式验真异常时摘除，复测通过后人工恢复</label>
                <label>连续失败次数<input type="number" min="1" max="20" v-model.number="draft.fail_limit" required /></label>
                <label>恢复所需通过次数<input type="number" min="1" max="20" v-model.number="draft.pass_limit" required /></label>
                <label>提前提醒天数<input type="number" min="1" max="90" v-model.number="draft.notice_days" required /></label>
                <label class="wide">折扣合同截止时间（北京时间，可选）<input type="datetime-local" v-model="draft.contract_end" /></label>
                <p class="wide">合同到期后在下次同步摘除，续约后更新期限。留空表示不设合同期限。凭证到期请单独轮换。</p>
              </div>
            </ActionDialog>
            <ActionDialog v-if="channel.status==='active'" label="执行巡检" @open="capture" :action="check"
              description="用固定样本检查当前版本，同时读取最近已结算调用。已核验的自托管节点会执行真实推理。外部服务需授权并可能消耗额度。已开启的预案会立即生效。" />
            <ActionDialog v-if="['open','held'].includes(status.state) && channel.status==='active'" label="人工恢复" color="warning" @open="capture" :action="resume"
              description="确认故障已排除。恢复后该渠道可能立即承接新请求。因验真摘除的渠道必须先通过正式复测。" />
          </div>
        </div>
        <p>凭证到期 {{ channel.secret_expires_at ? formatTime(channel.secret_expires_at) : '未设置' }} · 合同到期 {{ status.contract_end ? formatTime(status.contract_end) : '未设置' }} · 提前 {{status.notice_days}} 天开单</p>
        <p class="help">连续失败 {{status.failures}} / {{status.fail_limit}} 次，恢复探活通过 {{status.successes}} / {{status.pass_limit}} 次。回切后真实调用再次连续失败会转人工复核。演练抽检仅开单。</p>
        <p v-if="result" role="status">{{result}}</p>
        <p>{{ status.last_check ? formatTime(status.last_check) + ' · ' + status.last_result : '尚未拨测。请先在渠道中配置兼容地址和凭证。' }}</p>
        <p :class="{risk:!!channel.projection_error}">同步结果 · {{channel.projection_error || (channel.projected_at ? '已同步 ' + formatTime(channel.projected_at) : '尚无结果')}}</p>
        <SupplierControl v-if="channel.compliance_level!=='internal_experiment' || can('channel:manage_experiment')" :channel="channel" :writable="!readonly" />
        <strong>处置工单 · 最近 100 条</strong>
        <p v-if="!board.data.value?.orders.length" class="help">暂无工单。凭证或合同临期、连续失败、验真异常时会自动开单。</p>
        <div>
          <article v-for="order in board.data.value?.orders" :key="order.id">
            <div>
              <strong>#{{order.id}} · {{order.severity}} {{order.category}}</strong> · {{order.summary}}
              <p class="help">{{formatTime(order.opened_at)}} · 依据 {{ order.evidence }}</p>
              <p v-if="order.closed_at">已处理 · {{order.resolved_by}} · {{order.resolution}}</p>
            </div>
            <ActionDialog v-if="!readonly && !order.closed_at && (!order.evidence.startsWith('probe:') || can('channel:manage_experiment'))"
              label="处理工单" field="处理结论" :description="order.evidence.startsWith('circuit:')
                ? '请先排查真实失败请求。结单后将在冷却结束时允许一次探测，成功后回切，失败后重新锁定并建单。'
                : '登记处理结果并关闭工单 #' + order.id + '。该操作不改变渠道状态。'"
              @open="capture" :action="(note:string) => resolve(order.id,note)" />
          </article>
        </div>
      </template>
    </div>
  </section>
</template>
