<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import { reportDay } from './reportDay'
import {site} from '../../site'
import { useStaff } from '../../staff/perms'
import { formatTime } from '../../format'
import '../AlertControls.css'

function chainLink(key:string) {
  const [chain, at] = key.split(':')
  return {path:'/admin/insights',query:{chain,day:reportDay(site.reportTimezone,Number(at))}}
}
const { can } = useStaff()
const writable = computed(() => can('maintenance:retry'))
const board = useQuery({
  queryKey: ['duty'],
  queryFn: () => unwrap(api.GET('/api/v1/operations/duty')),
  refetchInterval: 30000
})
const current = computed(() => board.data.value?.shifts.find(s => Date.parse(s.starts_at) <= Date.now() && Date.parse(s.ends_at) > Date.now()))
const selected = ref('')
const media = ['IM', '邮件', '电话', 'Webhook']
const draft = reactive<Omit<Schemas['DutyEdit'], 'note'>>({
  primary_name: '', backup_name: '', starts_at: '', ends_at: '', send_mail:false, media: ['IM', '邮件']
})
const mailNames = computed(() => board.data.value?.mail_names ?? [])
const ready = computed(() => !!draft.primary_name && !!draft.backup_name &&
  draft.primary_name !== draft.backup_name && draft.media.length > 0 && draft.starts_at < draft.ends_at &&
  (!draft.send_mail || (draft.media.includes('邮件') && mailNames.value.includes(draft.primary_name)
    && mailNames.value.includes(draft.backup_name))))
const mailStatus:Record<string,string> = {pending:'等待投递',sent:'SMTP 已接收',failed:'投递失败',skipped:'已跳过'}
async function resend(receipt_id:number,note:string) {
  await unwrap(api.POST('/api/v1/operations/duty/receipts/{receipt_id}/retry',{
    params: {path: {receipt_id}}, body: {note}
  }))
  await board.refetch()
}
function prepare() {
  draft.send_mail = false
  const now = Date.now() + 8 * 3600000
  draft.starts_at = new Date(now).toISOString().slice(0,16)
  draft.ends_at = new Date(now + 8 * 3600000).toISOString().slice(0,16)
}
async function refresh() {
  selected.value = ''
  await board.refetch()
}
async function save(note: string) {
  await unwrap(api.POST('/api/v1/operations/duty/shifts', { body: {
    ...draft, note, starts_at: draft.starts_at + '+08:00', ends_at: draft.ends_at + '+08:00'
  }}))
  await refresh()
}
async function cancel(shift_id: number, note: string) {
  await unwrap(api.POST('/api/v1/operations/duty/shifts/{shift_id}/cancel', {
    params: { path: { shift_id } }, body: {note}
  }))
  await refresh()
}
async function drill(note: string) {
  await unwrap(api.POST('/api/v1/operations/duty/drill', {body: {note}}))
  await refresh()
}
async function confirm(receipt_id:number, note:string) {
  await unwrap(api.POST('/api/v1/operations/duty/receipts/{receipt_id}/confirm', {
    params: {path: {receipt_id}}, body: {note}
  }))
  await board.refetch()
}
const visible = computed(() => board.data.value?.receipts.filter(r => !selected.value || r.level === selected.value) ?? [])
</script>

<template>
  <details class="ds-panel alert-controls">
    <summary>值班与回执　{{ current ? current.primary_name + ' 当班' : '公共值班箱' }}</summary>
    <div class="content">
      <p class="help">按北京时间排班。P2 预警发给主班，达到任务阈值后升级为 P1，通知主备两人。P3 通知恢复。静默期间暂停升级提醒。同一事件每级只发一次。</p>
      <SAlert v-if="board.error.value" color="destructive" :description="errorText(board.error.value)" />
      <SSpinner v-if="board.isPending.value" />
      <template v-if="board.data.value">
        <div class="bar">
          <strong>值班表</strong>
          <div class="choices">
            <SButton size="sm" variant="outline" :loading="board.isFetching.value" @click="refresh">刷新回执</SButton>
            <template v-if="writable">
              <ActionDialog label="安排值班" description="日期按北京时间填写。相邻班次可以首尾相接。"
                :action="save" @open="prepare" :ready="ready">
                <div class="alert-fields">
                  <label>主班姓名<input v-model.trim="draft.primary_name" list="duty-names" maxlength="60" required /></label>
                  <label>备班姓名<input v-model.trim="draft.backup_name" list="duty-names" maxlength="60" required /></label>
                  <datalist id="duty-names"><option v-for="n in mailNames" :key="n" :value="n" /></datalist>
                  <label class="wide">班次开始<input v-model="draft.starts_at" type="datetime-local" required /></label>
                  <label class="wide">班次结束<input v-model="draft.ends_at" type="datetime-local" required /></label>
                  <fieldset class="wide choices">
                    <legend>本地接收渠道</legend>
                    <label v-for="m in media" :key="m"><input type="checkbox" v-model="draft.media" :value="m" />{{ m }}</label>
                  </fieldset>
                  <label class="wide"><input type="checkbox" v-model="draft.send_mail" :disabled="mailNames.length < 2" />向登记邮箱投递告警和演练邮件</label>
                  <p class="wide" v-if="mailNames.length < 2">请先由部署人员登记至少两名值班人的邮箱。</p>
                  <p class="wide" v-else-if="draft.send_mail">勾选邮件，并从登记名单中选择不同的主备值班人。{{mailNames.join('、')}}</p>
                </div>
              </ActionDialog>
              <ActionDialog label="演练投递" description="向当前主备班发送 P1 测试消息。启用值班邮件的班次也会向登记邮箱投递。无排班时仅投至公共值班箱。" :action="drill" />
            </template>
          </div>
        </div>
        <p v-if="!current">当前没有值班人，告警由公共值班箱接收。</p>
        <div>
          <article v-for="s in board.data.value.shifts" :key="s.id">
            <div>
              <strong>{{ s.primary_name }} / {{ s.backup_name }}</strong> · {{ s.media.join('、') }}{{s.send_mail ? ' · 已启用值班邮件' : ' · 仅本地'}}
              <p class="help">{{ formatTime(s.starts_at) }} 至 {{ formatTime(s.ends_at) }}</p>
            </div>
            <ActionDialog v-if="writable" label="取消班次" color="warning"
              :description="s.primary_name + ' 和 ' + s.backup_name + ' 的班次将取消，历史回执保留。'"
              :action="(note: string) => cancel(s.id,note)" />
          </article>
        </div>
        <div class="bar">
          <strong>投递与核验 · 最近 100 条</strong>
          <select aria-label="回执等级" v-model="selected">
            <option value="">全部等级</option><option>P1</option><option>P2</option><option>P3</option>
          </select>
        </div>
        <p class="help">本地接收表示已写入值班箱。SMTP 接收表示邮件服务器已受理，核验由值班人员手动完成。电话、IM 和 Webhook 仅在本地演练。</p>
        <p class="help">团队预算按路由设置的阈值提醒，达到 85% 的提醒升至 P2，达到 95% 升至 P1 并通知备班。值班人员可按审计号交接，获授权的部门管理员可在团队预算通知中核对金额。</p>
        <p v-if="!visible.length">暂无匹配记录。可通过演练核对主备收件人。</p>
        <div>
          <article v-for="r in visible" :key="r.id">
            <div>
              <strong :class="{risk:r.level==='P1'}">{{ r.level }} · {{ r.label }}</strong> · {{ r.summary }}
              <RouterLink v-if="r.source==='traffic' && can('observability:read')" class="text-primary underline" :to="chainLink(r.event_key)">定位调用瀑布</RouterLink>
              <p>{{ r.recipient }} · {{ r.medium }} · 本地已接收</p>
              <p v-if="r.mail_status">
                邮件{{ mailStatus[r.mail_status] }} · 尝试 {{ r.attempts }} 次
                <span v-if="r.mail_error"> · {{ r.mail_error }}</span>
                <span v-if="r.attempts && r.next_attempt_at"> · 下次重试 {{formatTime(r.next_attempt_at)}}</span>
                <span v-if="r.sent_at"> · {{formatTime(r.sent_at)}}</span>
              </p>
              <small>#{{r.id}} · {{ formatTime(r.received_at) }}</small>
            </div>
            <ActionDialog v-if="writable && r.shift_id === current?.id && (r.mail_status==='failed' || r.mail_status==='skipped') && mailNames.includes(r.recipient)"
              label="补发邮件" :description="'请先排除故障。将为 '+r.recipient+' 重新排队，不改变核验记录。'"
              :action="(note:string) => resend(r.id,note)" />
            <span v-if="r.confirmed_at">{{ r.confirmed_by }} 已核验 · {{ formatTime(r.confirmed_at) }}</span>
            <ActionDialog v-else-if="writable" label="核验回执" :description="r.recipient + ' · ' + r.medium"
              :action="(note:string) => confirm(r.id,note)" />
          </article>
        </div>
      </template>
    </div>
  </details>
</template>
