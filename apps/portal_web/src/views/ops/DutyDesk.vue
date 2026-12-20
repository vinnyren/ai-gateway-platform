<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import ActionDialog from '../../staff/ActionDialog.vue'
import { useStaff } from '../../staff/perms'
import { formatTime } from '../../format'
import '../AlertControls.css'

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
  primary_name: '', backup_name: '', starts_at: '', ends_at: '', media: ['IM', '邮件']
})
function prepare() {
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
                :action="save" @open="prepare" :ready="!!draft.primary_name.trim() && !!draft.backup_name.trim() && draft.media.length > 0 && draft.starts_at < draft.ends_at">
                <div class="alert-fields">
                  <label>主班姓名<input v-model.trim="draft.primary_name" maxlength="60" required /></label>
                  <label>备班姓名<input v-model.trim="draft.backup_name" maxlength="60" required /></label>
                  <label class="wide">班次开始<input v-model="draft.starts_at" type="datetime-local" required /></label>
                  <label class="wide">班次结束<input v-model="draft.ends_at" type="datetime-local" required /></label>
                  <fieldset class="wide choices">
                    <legend>本地接收渠道</legend>
                    <label v-for="m in media" :key="m"><input type="checkbox" v-model="draft.media" :value="m" />{{ m }}</label>
                  </fieldset>
                </div>
              </ActionDialog>
              <ActionDialog label="演练投递" description="向当前班次发送本地 P1 测试消息。无排班时投至公共值班箱。" :action="drill" />
            </template>
          </div>
        </div>
        <p v-if="!current">当前没有值班人，告警由公共值班箱接收。</p>
        <div>
          <article v-for="s in board.data.value.shifts" :key="s.id">
            <div>
              <strong>{{ s.primary_name }} / {{ s.backup_name }}</strong> · {{ s.media.join('、') }}
              <p class="help">{{ formatTime(s.starts_at) }} 至 {{ formatTime(s.ends_at) }}</p>
            </div>
            <ActionDialog v-if="writable" label="取消班次" color="warning"
              :description="s.primary_name + ' 和 ' + s.backup_name + ' 的班次将取消，历史回执保留。'"
              :action="(note: string) => cancel(s.id,note)" />
          </article>
        </div>
        <div class="bar">
          <strong>本地接收回执 · 最近 100 条</strong>
          <select aria-label="回执等级" v-model="selected">
            <option value="">全部等级</option><option>P1</option><option>P2</option><option>P3</option>
          </select>
        </div>
        <p class="help">核验表示运营人员已检查本地收件记录。演练不拨号、不外发，也不证明外部服务商已送达。</p>
        <p v-if="!visible.length">暂无匹配记录。可通过演练核对主备收件人。</p>
        <div>
          <article v-for="r in visible" :key="r.id">
            <div>
              <strong :class="{risk:r.level==='P1'}">{{ r.level }} · {{ r.label }}</strong> · {{ r.summary }}
              <p>{{ r.recipient }} · {{ r.medium }} · 本地已接收</p>
              <small>#{{r.id}} · {{ formatTime(r.received_at) }}</small>
            </div>
            <span v-if="r.confirmed_at">{{ r.confirmed_by }} 已核验 · {{ formatTime(r.confirmed_at) }}</span>
            <ActionDialog v-else-if="writable" label="核验回执" :description="r.recipient + ' · ' + r.medium"
              :action="(note:string) => confirm(r.id,note)" />
          </article>
        </div>
      </template>
    </div>
  </details>
</template>
