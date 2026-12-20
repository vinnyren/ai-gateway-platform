<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery, useQueryClient } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'

type Op = Schemas['Operation']
const cache = useQueryClient()
const key = ['private-node-exercise']
const lab = useQuery({
  queryKey: key,
  queryFn: () => unwrap(api.GET('/api/v1/operations/local-lab')),
  refetchOnWindowFocus: true
})
const data = computed(() => lab.data.value)
const state = computed(() => data.value?.state)
const phases = {
  empty: '尚未创建',
  pending: '待核验',
  review: '待独立复核',
  active: '可调用',
  cooling: '冷却中',
  blocked: '风险隔离',
  retired: '已退役'
}
const checks = ['服务可用', '短期凭据', '节点监听', '鉴权转发', '模型版本', '批次余量']
const node = ref<'a' | 'b'>('a')
const allowance = ref(5)
const cooldown = ref(30)
const session = ref<1 | 2>(1)
const busy = ref(false)
const error = ref('')
const fresh = computed(() => state.value?.phase === 'empty' || state.value?.phase === 'retired')
const valid = computed(
  () =>
    Number.isInteger(allowance.value) &&
    allowance.value >= 1 &&
    allowance.value <= 50 &&
    Number.isInteger(cooldown.value) &&
    cooldown.value >= 5 &&
    cooldown.value <= 3600
)
const canCheck = computed(() => state.value && ['pending', 'review', 'active'].includes(state.value.phase))
const healthy = computed(() => state.value && data.value?.probe.live?.includes(state.value.node))
async function step(action: Op['action']) {
  if (busy.value || !data.value) return
  error.value = ''
  busy.value = true
  try {
    const body: Op = {
      revision: data.value.revision,
      action,
      session: session.value,
      node: node.value,
      allowance: action === 'new' ? allowance.value : 5,
      cooldown: action === 'new' ? cooldown.value : 30
    }
    const next = await unwrap(api.POST('/api/v1/operations/local-lab', { body }))
    cache.setQueryData(key, next)
  } catch (e) {
    error.value = errorText(e)
    await lab.refetch()
  } finally {
    busy.value = false
  }
}
async function archive(action: Schemas['ExportChange']['action']) {
  if (!data.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const value = await unwrap(
      api.POST('/api/v1/operations/local-lab/export', {
        body: { action, snapshot: data.value.revision, revision: data.value.export.revision }
      })
    )
    if (action === 'download') {
      const lines = value.rows.map((row) =>
        [formatTime(row.at), row.marker, row.passed ? '通过' : '拒绝', row.note].join(' · ')
      )
      const link = document.createElement('a')
      link.href = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' }))
      link.download = 'lab-' + value.marker + '.txt'
      link.click()
      setTimeout(() => URL.revokeObjectURL(link.href), 1000)
    }
  } catch (e) {
    error.value = errorText(e)
  } finally {
    await lab.refetch()
    busy.value = false
  }
}
</script>

<template>
  <details v-if="data?.probe.available || data?.revision || lab.isError.value" class="ds-panel p-4 exercise">
    <summary>内部隔离验证 · {{ data?.probe.available && state ? phases[state.phase] : '服务不可用' }}</summary>
    <p>
      仅访问本机模型。两个私有监听节点与两份短期凭据独立于个人套餐，不接受外部地址、密钥或提示词。实验不扣客户余额。
    </p>
    <SButton size="sm" variant="outline" :loading="lab.isFetching.value" :disabled="busy" @click="lab.refetch()"
      >刷新节点与记录</SButton
    >
    <p v-if="error || lab.isError.value" role="alert">{{ error || '未取得实验状态，请刷新。' }}</p>
    <section v-if="data && state" aria-label="本机隔离批次">
      <p>
        正常监听 ·
        {{
          (data.probe.live ?? [])
            .map((x) => x.toUpperCase())
            .sort()
            .join('、') || '无'
        }}　凭据 · {{ data.probe.valid ? '有效' : '未签发或已失效' }}
      </p>
      <p v-if="state.note" role="status" :class="{ bad: !state.passed }">{{ state.note }}</p>
      <fieldset :disabled="busy || !data.probe.available">
        <template v-if="fresh">
          <label
            >首选节点<select v-model="node">
              <option value="a">节点 A</option>
              <option value="b">节点 B</option>
            </select></label
          >
          <label>每轮次数<input v-model.number="allowance" type="number" min="1" max="50" /></label>
          <label>冷却秒数<input v-model.number="cooldown" type="number" min="5" max="3600" /></label>
          <SButton size="sm" :disabled="!valid" @click="step('new')">新建隔离批次</SButton>
          <p>
            每轮 1 至 50 次，冷却 5 至 3600 秒。签发后 1 小时到期，验证结果有效 10 分钟。服务重启后需退役旧批次。
          </p>
        </template>
        <template v-else>
          <div class="line">
            <b>{{ state.marker }} · 节点 {{ state.node.toUpperCase() }}</b> · {{ phases[state.phase] }} · 本轮
            {{ state.spent }} / {{ state.allowance }} 次 · 冷却 {{ state.cooldown }} 秒<br />
            到期 {{ formatTime(state.expires) }} · 核验有效至 {{ formatTime(state.verified_until) }}<br />
            会话 1 固定槽位 1，已调用 {{ state.first }} 次。会话 2 固定槽位 2，已调用 {{ state.second }} 次。累计
            {{ state.tokens }} Token。{{ state.model }}
          </div>
          <template v-if="canCheck">
            <SButton size="sm" @click="step('verify')">核验本机链路</SButton>
            <SButton size="sm" variant="outline" @click="step('switch')">改绑另一节点</SButton>
            <SButton size="sm" variant="outline" @click="step(healthy ? 'stop' : 'start')">{{
              healthy ? '停止当前监听' : '恢复当前监听'
            }}</SButton>
            <ul v-if="state.checks?.length">
              <li v-for="(item, i) in checks" :key="item" :class="{ bad: !state.checks?.[i] }">
                {{ item }} · {{ state.checks?.[i] ? '通过' : '未通过' }}
              </li>
            </ul>
            <p v-if="state.phase === 'review'">
              请另一位实验管理员核对绑定、有效期与次数后批准。改绑或故障恢复后需重新核验。
            </p>
            <SButton v-if="data.can_review" size="sm" @click="step('approve')">批准本机验证</SButton>
            <template v-if="state.phase === 'active'">
              <label
                >测试会话<select v-model="session">
                  <option :value="1">会话 1</option>
                  <option :value="2">会话 2</option>
                </select></label
              >
              <SButton size="sm" :disabled="!healthy || !data.probe.valid" @click="step('run')"
                >调用本机模型</SButton
              >
            </template>
          </template>
          <template v-if="state.phase === 'cooling'">
            <p>冷却至 {{ formatTime(state.resume_at) }}，恢复后仍须双人复核。</p>
            <SButton size="sm" @click="step('renew')">申请恢复额度</SButton>
          </template>
          <p v-if="!healthy && canCheck">监听已停止。可恢复或改绑，通过核验与复核后再调用。</p>
          <p>停用立即隔离两份凭据，退役后剩余次数作废。操作仅影响本机实验批次。</p>
          <SButton v-if="state.phase !== 'blocked'" variant="outline" size="sm" @click="step('invalidate')"
            >停用实验凭据</SButton
          >
          <SButton size="sm" variant="outline" @click="step('retire')">退役本批次</SButton>
        </template>
      </fieldset>
      <details v-if="data.records.length">
        <summary>隔离审计 · 最近 {{ data.records.length }} 条</summary>
        <fieldset v-if="state.phase === 'retired'" :disabled="busy">
          <p>仅导出当前已退役批次最近 30 条脱敏记录。异人审批通过后 10 分钟内可取一次，开启新批次后入口将切换。</p>
          <SButton v-if="data.export.step === 'request'" size="sm" variant="outline" @click="archive('request')"
            >申请导出本批记录</SButton
          >
          <template v-else-if="data.export.step === 'review'">
            <SButton size="sm" @click="archive('approve')">批准本批导出</SButton>
            <SButton size="sm" variant="outline" @click="archive('reject')">驳回本批导出</SButton>
          </template>
          <SButton v-else-if="data.export.step === 'download'" size="sm" @click="archive('download')"
            >下载本批记录</SButton
          >
          <span v-else>等待复核或申请人下载</span>
          <span v-if="data.export.deadline">本步截至 {{ formatTime(data.export.deadline) }}</span>
        </fieldset>
        <article v-for="record in data.records" :key="record.revision">
          <span>{{ formatTime(record.at) }} · {{ record.marker }}</span
          ><b :class="{ bad: !record.passed }">{{ record.note }}</b>
        </article>
      </details>
    </section>
  </details>
</template>
<style scoped>
.exercise {
  font-size: 14px;
  line-height: 1.65;
  overflow-wrap: anywhere;
  min-width: 0;
}
summary {
  font-weight: 600;
  cursor: pointer;
}
p {
  margin: 10px 0;
  color: var(--ds-text-secondary, #48596b);
  width: 100%;
}
fieldset,
ul {
  display: flex;
  gap: 12px;
  align-items: end;
  flex-wrap: wrap;
  padding: 0;
  border: 0;
  min-width: 0;
}
label {
  display: grid;
  gap: 4px;
}
select,
input {
  max-width: 128px;
  border: 1px solid #ccd5df;
  padding: 5px 9px;
  border-radius: 6px;
  background: white;
  color: #23354b;
}
ul,
.line {
  width: 100%;
  margin: 6px 0;
}
li {
  list-style: none;
  color: #13654c;
}
.bad {
  color: #a33b24;
}
article {
  display: flex;
  gap: 8px 24px;
  justify-content: space-between;
  flex-wrap: wrap;
  border-top: 1px solid #dee5ec;
  padding: 8px 0;
}
article span {
  font-size: 13px;
  color: #50637a;
}
section details {
  margin-top: 16px;
}
</style>
