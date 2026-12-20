<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { available, channels, money, reason, request, when, type Config, type Receipt } from './api'
import SettingsPanel from './SettingsPanel.vue'
import CallDetail from './CallDetail.vue'
import './lab.css'

const router = useRouter()
const location = useRoute()
const pages: Record<string, string> = {
  channels: '渠道配置',
  catalog: '模型上架',
  routing: '路由设置',
  runtime: 'Playground'
}
const page = computed(() => location.path.slice(7))
const focus = computed(() => String(location.query.target || ''))
const config = ref<Config>()
const history = ref<Receipt[]>([])
const picked = ref('')
const choice = ref('')
const reply = ref('')
const busy = ref(false)
const ready = ref(false)
const pending = ref('')
const error = ref('')
const notice = ref('')
const prompt = ref('请用 Python 写一个保持原顺序的列表去重函数，给出一行示例。')
const filter = ref('')
const detail = ref<HTMLElement>()
const active = computed(() => history.value.find((r) => r.id === picked.value))
const routes = computed(() =>
  config.value
    ? Object.entries(config.value.routes).filter(([, r]) => r.enabled && available(config.value!, r.alias))
    : []
)
const selected = computed(() => config.value?.models[config.value.routes[choice.value]?.alias])
const records = computed(() => history.value.filter((r) => !filter.value || r.alias === filter.value))
const limit = ref(10)
function open(key: string, target = '') {
  if (!busy.value)
    void router.push({ path: '/admin/' + key, query: { lab: '1', target: target || undefined } })
}
function changeRoute() {
  recent()
  notice.value = error.value = ''
}
function recent() {
  const last = history.value.find((r) => r.route === choice.value && r.model === selected.value?.model)
  if (last?.id !== picked.value) reply.value = ''
  picked.value = last?.id || ''
}
function choose(navigated = false) {
  const preferred = (navigated && page.value === 'runtime' && focus.value) || choice.value
  choice.value =
    routes.value.find(([id]) => id === preferred)?.[0] ||
    (page.value === 'runtime' && focus.value && navigated ? '' : routes.value[0]?.[0] || '')
}
watch([page, focus], () => {
  notice.value = error.value = ''
  choose(true)
  if (page.value === 'runtime') recent()
  else {
    picked.value = ''
    reply.value = ''
  }
  window.scrollTo(0, 0)
})
watch(filter, () => (limit.value = 10))

async function work(message: string, action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  pending.value = message
  notice.value = error.value = ''
  try {
    await action()
  } catch (err) {
    if (!sessionStorage.getItem('lab-owner')) config.value = undefined
    error.value =
      err instanceof Error && !(err instanceof TypeError)
        ? err.message
        : '连接中断，请刷新记录核对结果，避免重复调用。'
  } finally {
    busy.value = false
    pending.value = ''
  }
}
function load() {
  if (!sessionStorage.getItem('lab-owner')) return
  return work('加载实测配置', async () => {
    const state = await request<{ config: Config; history: Receipt[]; busy: boolean; ready: boolean }>()
    ready.value = state.ready
    config.value = state.config
    history.value = state.history
    if (state.busy) notice.value = '有调用正在执行，请稍后刷新记录。'
    const first = !choice.value
    choose(first)
    if (page.value === 'runtime') recent()
  })
}
function save(data: object) {
  return work('保存配置', async () => {
    config.value = await request<Config>('/configure', { revision: config.value!.revision, ...data })
    notice.value = '保存成功 · 配置 v' + config.value.revision + ' 已生效'
    choose()
  })
}
function sync() {
  return work('同步索引', async () => {
    history.value = (await request<{ history: Receipt[] }>('/sync', {})).history
    if (history.value.some((i) => !i.link)) error.value = '索引未同步，请稍后重试。该操作不会调用模型。'
    else notice.value = '索引已同步'
  })
}
function inspect(id: string) {
  if (picked.value !== id) reply.value = ''
  picked.value = id
  detail.value?.scrollIntoView({ block: 'start', behavior: 'smooth' })
}
function run(test = '') {
  const question = test ? '只输出 Python 表达式 sum([2, 3, 4]) 的结果，不运行命令。' : prompt.value.trim()
  if (!question || !(test || choice.value)) return
  return work('OpenCode 正在请求上游，请勿重复发送', async () => {
    const data = await request<{ row: Receipt; config: Config; reply: string }>('/run', {
      action: test ? 'test' : 'play',
      id: crypto.randomUUID().replaceAll('-', ''),
      prompt: question,
      target: test || choice.value,
      revision: config.value!.revision
    })
    config.value = data.config
    reply.value = data.reply
    history.value.unshift(data.row)
    picked.value = data.row.id
    filter.value = ''
    if (data.row.error) error.value = reason(data.row) + '。已记录本次请求，请查看明细。'
    else notice.value = (test ? '试调通过' : '调用完成') + ' · ' + data.row.model
    choose()
  })
}
onMounted(load)
</script>

<template>
  <section class="live" aria-label="个人套餐内部测试">
    <header class="row between">
      <div>
        <h1>内部 Playground</h1>
        <p class="hint">个人编程套餐 · 仅本机本人使用。试调与发送会消耗真实额度，客户不可见。</p>
      </div>
      <div class="row">
        <button v-if="config" :disabled="busy" @click="load">刷新记录</button>
        <RouterLink :to="location.path">返回常规管理</RouterLink>
      </div>
    </header>
    <nav aria-label="个人套餐管理">
      <button
        v-for="(title, key) in pages"
        :key="key"
        :aria-current="page === key ? 'page' : undefined"
        :disabled="busy"
        @click="open(key)"
      >
        {{ title }}
      </button>
      <small v-if="config">配置 v{{ config.revision }}</small>
    </nav>
    <p v-if="busy || error || notice" class="message" :class="{ bad: error }" role="status">
      {{ pending || error || notice }}
    </p>
    <div v-if="!config && !busy" class="work-panel pad">
      <h2>需要本机通行证</h2>
      <p>在访达按 ⇧⌘G，前往下方目录。双击「打开内部 Playground.html」，选择员工登录和平台管理员。</p>
      <code>~/.local/share/ai-gateway-platform/unified/</code>
      <p class="hint">通行证仅在当前标签页使用。请勿分享该文件或在演示页面输入供应商密钥。</p>
    </div>
    <template v-if="config">
      <p v-if="!ready" class="bad">个人套餐内测的部门实验权限、员工或计量令牌已停用，请在企业内控核对。</p>
      <SettingsPanel
        v-if="page !== 'runtime'"
        :page="page"
        :config="config"
        :busy="busy"
        :focus="focus"
        @open="open"
        @save="save"
        @test="run"
      />
      <div :class="{ play: page === 'runtime' }">
        <form v-if="page === 'runtime'" class="work-panel pad" @submit.prevent="run()">
          <fieldset :disabled="busy">
            <h2>编程会话</h2>
            <label
              >调用路由
              <select
                v-model="choice"
                required
                @change="changeRoute"
              >
                <option value="" disabled>请选择可用路由</option>
                <option v-for="[id, r] in routes" :key="id" :value="id">
                  {{ config.models[r.alias].title }} · {{ id }}
                </option>
              </select>
            </label>
            <p v-if="selected" class="hint">
              {{ channels[selected.provider] }} · 输出上限 {{ selected.limit }} Token<br /><b>{{
                selected.model
              }}</b
              ><br />渠道超时 {{ config.channels[selected.provider].timeout }} 秒 · 失败不自动重试
            </p>
            <p v-else class="hint">路由不可用，请先完成真实试调、内部上架并启用路由。</p>
            <label
              >编程问题<textarea
                v-model="prompt"
                rows="6"
                required
                maxlength="4000"
                placeholder="请输入代码问题，请勿包含密钥或敏感信息"
              ></textarea>
            </label>
            <small>单轮调用，不执行工具。请勿提交密钥或敏感代码。仅当前页面显示正文。</small>
            <div class="row between">
              <button type="button" @click="open('routing', choice)">路由设置</button>
              <button type="submit" class="primary" :disabled="!choice || !prompt.trim() || busy || !ready">
                发送真实请求
              </button>
            </div>
          </fieldset>
        </form>
        <div ref="detail" class="detail">
          <CallDetail v-if="active" :item="active" :reply="reply" :busy="busy" @sync="sync" />
          <div v-else-if="page === 'runtime'" class="work-panel pad">
            <h2>当前路由暂无调用记录</h2>
            <p v-if="choice">发送编程问题后，可在此查看回复、计费明细和完整链路。</p>
            <p v-else>
              在渠道配置中试调模型，通过后在模型上架页启用。选择路由发送请求，即可查看回复、计费明细和完整链路。
            </p>
            <button :disabled="busy" @click="open('channels')">配置渠道</button>
          </div>
        </div>
      </div>
      <div class="work-panel pad">
        <div class="row between">
          <h2>近 14 天调用记录 · {{ records.length }}</h2>
          <select aria-label="按实测模型筛选" v-model="filter">
            <option value="">全部实测模型</option>
            <option v-for="(m, id) in config.models" :key="id" :value="id">{{ m.model }}</option>
          </select>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>发起时间</th>
                <th>模型与路由</th>
                <th>输入 / 输出</th>
                <th>估算成本</th>
                <th>结果</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in records.slice(0, limit)" :key="r.id" :class="{ picked: r.id === picked }">
                <td>{{ when(r.start) }}</td>
                <td>
                  {{ r.model }}<small>{{ r.action === 'test' ? '渠道试调' : r.route }}</small>
                </td>
                <td>{{ r.prompt ?? '—' }} / {{ r.completion ?? '—' }}</td>
                <td>{{ money(r.amount) }}</td>
                <td :class="{ bad: r.error }">{{ reason(r) }}</td>
                <td><button :disabled="busy" @click="inspect(r.id)">查看明细</button></td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="!records.length" class="hint">没有符合条件的调用。</p>
        <button v-if="limit < records.length" @click="limit += 10">加载更多</button>
      </div>
    </template>
  </section>
</template>
