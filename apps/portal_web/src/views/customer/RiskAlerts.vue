<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { formatTime, parseYuan } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'
import DeliveryReceipt from './DeliveryReceipt.vue'
import '../AlertControls.css'

const { orgId, org, isAdmin } = useOrg()
const queries = useQueryClient()
const params = computed(() => ({path:{org_id:orgId.value!}}))
const board = useQuery({
  queryKey: ['risk-alerts',orgId],
  enabled: computed(() => isAdmin.value && !!orgId.value),
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/risk-alerts',{params:params.value}))
})
const data = computed(() => board.data.value)
const draft = reactive<Schemas['RiskRule']>({warning:70, urgent:85, critical:95, days:7, burst:1000, media:[],external_media:[],revision:0})
const reference = ref('')
const message = ref('')
const showAll = ref(false)
const rows = computed(() => data.value?.samples.filter(s => showAll.value || s.stage > 0))
const valid = computed(() => draft.warning < draft.urgent && draft.urgent < draft.critical && (!reference.value || !!parseYuan(reference.value)))
const credit = computed(() => !!org.data.value?.credit_limit_micros)
function prepare() {
  const saved = data.value!.rule
  Object.assign(draft,saved,{media:[...(saved.media ?? [])],external_media:[...saved.external_media]})
  reference.value=saved.wallet_micros && !credit.value ? String(saved.wallet_micros/1000000) : ''
}
async function refresh(result = '') {
  await Promise.all([board.refetch(),queries.invalidateQueries({queryKey:['notifications']})])
  message.value=result
}
async function save() {
  await unwrap(api.PUT('/api/v1/customer-orgs/{org_id}/risk-alerts',{
    params:params.value,body:{...draft,wallet_micros:parseYuan(reference.value)}
  }))
  await refresh('阈值已保存。可立即检查当前用量。')
}
async function scan() {
  const n=await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/risk-alerts/scan',{params:params.value}))
  await refresh('检查完成，新增 ' + n + ' 条通知。')
}
async function drill() {
  await unwrap(api.POST('/api/v1/customer-orgs/{org_id}/risk-alerts/drill',{params:params.value}))
  await refresh('演练完成，请核对最近一条回执。')
}
const channels = computed(() => data.value?.rule.external_media.map(m=>m==='Webhook'?'签名回调':m).join('、') || '仅站内信')
</script>

<template>
  <details class="alert-controls rounded-lg border">
    <summary>分级提醒与回执　{{ data ? data.samples.filter(s=>s.stage>0).length + ' 项风险' : '' }}</summary>
    <div class="content">
      <SAlert v-if="board.error.value" color="destructive" :description="errorText(board.error.value)" />
      <SSpinner v-if="board.isPending.value" />
      <template v-if="data">
        <div class="bar">
          <strong>用量提醒 · {{data.rule.warning}}% / {{data.rule.urgent}}% / {{data.rule.critical}}%</strong>
          <div class="choices">
            <ActionDialog label="调整分级提醒" @open="prepare" :action="save" :ready="valid" :field="null" confirm-text="保存">
              <div class="alert-fields">
                <label>知会 P3（%）<input v-model.number="draft.warning" type="number" min="1" max="97" required /></label>
                <label>预警 P2（%）<input v-model.number="draft.urgent" type="number" min="2" max="98" required /></label>
                <label>紧急 P1（%）<input v-model.number="draft.critical" type="number" min="3" max="99" required /></label>
                <label v-if="!credit">钱包基准（元，可选）<input v-model.trim="reference" inputmode="decimal" placeholder="例如 100" /></label>
                <label>单令牌每小时次数<input type="number" v-model.number="draft.burst" min="1" max="10000000" required /></label>
                <label>到期前提醒天数<input type="number" v-model.number="draft.days" min="1" max="90" required /></label>
                <p class="wide">阈值需依次增大。{{ credit ? '按已用授信比例计算。' : '钱包消耗比例按基准扣除可用余额计算，留空关闭此项。' }}这些设置不改变实际调用限额。</p>
                <fieldset class="wide choices">
                  <legend>风险与恢复时对外投递</legend>
                  <label><input v-model="draft.external_media" type="checkbox" value="邮件" />管理员邮箱</label>
                  <label><input v-model="draft.external_media" type="checkbox" value="短信" />联系手机短信</label>
                  <label><input v-model="draft.external_media" type="checkbox" value="Webhook" />签名回调</label>
                </fieldset>
                <p class="wide">仅使用已验证的管理员邮箱、联系手机与平台登记的回调地址。回调只含组织编号、事件标识、级别、恢复状态和时间，七天后过期。关闭外发仍保留站内信。</p>
                <fieldset class="wide choices">
                  <legend>同步到本地测试收件箱</legend>
                  <label v-for="m in ['邮件','短信','Webhook']" :key="m"><input v-model="draft.media" type="checkbox" :value="m" />{{m}}</label>
                </fieldset>
                <p v-if="!valid" class="wide text-destructive">请检查阈值顺序和钱包基准金额。</p>
              </div>
            </ActionDialog>
            <ActionDialog label="立即检查" :action="scan" :field="null" :disabled="!data.active"
               :description="'核对已结算用量。新风险和恢复会写入站内信。当前投递设置为'+channels+'。'" />
          </div>
        </div>
        <p>风险与恢复提醒 · {{channels}}</p>
        <p class="help">分别核对预算、单令牌限额与近一小时调用。跨多档只报最高一级。一个小时内同一令牌来自两个以上地区时提醒。地区数据来自网关上报。</p>
        <p v-if="!data.active">组织未启用，检查暂停。</p>
        <p role="status" v-if="message">{{message}}</p>
        <label class="choices"><input type="checkbox" v-model="showAll"/>显示正常及未上报项目</label>
        <p v-if="!rows?.length">{{ data.samples.length ? '当前筛选下没有风险。' : '设置钱包基准、预算或签发令牌后，可在此查看风险。' }}</p>
        <div>
          <article v-for="s in rows" :key="s.subject">
            <div><strong :class="{risk:s.level==='P1'}">{{s.level}} · {{s.label}}</strong><p>{{s.detail}}</p></div>
            <RouterLink v-if="s.token_id" :to="{path:'/admin/my/usage',query:{token:s.token_id}}">查看单钥用量</RouterLink>
          </article>
        </div>
        <div class="bar">
          <strong>最近 50 条通知 · 已读与投递</strong>
          <div class="choices">
            <SButton size="sm" variant="outline" :loading="board.isFetching.value" @click="refresh()">刷新回执</SButton>
            <ActionDialog label="测试接收" :action="drill" :field="null" description="向本组织成员发送一条站内测试通知，同步到已选本地收件箱。不会向外发送邮件或短信。" />
          </div>
        </div>
        <p class="help">已读比例按启用成员统计。本地测试只核对站内收件。邮件和短信受理后仍需在终端核实，回调以接收端 HTTP 应答为准。投递异常不影响业务结果。</p>
        <div>
          <article v-for="r in data.receipts" :key="r.id">
            <div>
              <strong>{{r.title}}</strong> · {{ formatTime(r.created_at) }}
              <p>站内已读 {{ r.readers }} / {{ r.audience }}
                <span v-if="r.local_media.length"> · 本地已接收 {{r.local_media.join('、')}}</span>
              </p>
              <p v-if="r.email" class="help"><DeliveryReceipt channel="邮件" :status="r.email" :attempts="r.email_attempts" :retry="r.email_retry" /></p>
              <p v-if="r.sms" class="help"><DeliveryReceipt channel="短信" :status="r.sms" :attempts="r.sms_attempts" :retry="r.sms_retry" /></p>
              <p v-if="r.webhook" class="help"><DeliveryReceipt channel="回调" :status="r.webhook" :attempts="r.webhook_attempts" :http="r.http_status" /></p>
              <p v-if="!r.email && !r.sms && !r.webhook" class="help">没有外部投递记录</p>
            </div>
            <RouterLink v-if="r.token_id" :to="{path:'/admin/my/usage',query:{token:r.token_id,at:r.observed_at}}">告警前 24 小时</RouterLink>
          </article>
          <p v-if="!data.receipts.length">暂无记录，可先测试接收。</p>
        </div>
      </template>
    </div>
  </details>
</template>
