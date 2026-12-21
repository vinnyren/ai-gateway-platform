<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { errors, exampleCode, type Language, type Params } from '../../playground'
import PlaygroundPanel from './PlaygroundPanel.vue'
import TrialKey from './TrialKey.vue'
import MediaPlayground from './MediaPlayground.vue'
const props = defineProps<{
  gateway: string | null
  market?: Schemas['MarketplaceOut']
  activity?: Schemas['UsageRecordOut'][]
  copied: boolean
  marketError?: string
}>()
const emit = defineEmits<{ refresh: [] }>()
const { orgId, me } = useOrg()
const route = useRoute()
const member = computed(() => me.data.value?.member?.id)
const tokens = useQuery({
  queryKey: ['tokens', orgId],
  queryFn: () => unwrap(api.GET('/api/v1/customer-orgs/{org_id}/tokens', {
    params: { path: { org_id: orgId.value! } }
  })),
  enabled: computed(() => orgId.value !== null && Boolean(member.value))
})
const mine = computed(() => (tokens.data.value ?? []).filter(row => row.member_id === member.value))
const active = computed(() => mine.value.some(t => t.status === 'active'))
const billed = computed(() => {
  const owned = new Set(mine.value.map(t => t.id))
  return Boolean(props.activity?.some(item => item.succeeded && owned.has(item.token_id)))
})
// 浏览器仅记住当前成员的任务完成标记。调用是否入账始终以调用明细为准。
const progress = computed(() => member.value ? 'guide:' + orgId.value + ':' + member.value : null)
const copiedHere = ref(false)
const called = ref(false)
function remember(step: 'sample' | 'run') {
  if (step === 'sample') copiedHere.value = true
  else called.value = true
  if (progress.value) {
    try { localStorage.setItem(progress.value + ':' + step, '1') } catch { /* 隐私模式只保留本页进度 */ }
  }
}
watch(progress, id => {
  copiedHere.value = called.value = false
  if (!id) return
  try {
    copiedHere.value = localStorage.getItem(id + ':sample') === '1'
    called.value = localStorage.getItem(id + ':run') === '1'
  } catch { /* 无可用浏览器存储 */ }
}, { immediate: true })
watch(() => props.copied, ok => { if (ok) remember('sample') })
watch(billed, ok => { if (ok) remember('run') }, { immediate: true })

const models = computed(() => props.market?.models.filter(m =>
  (!m.model_kind || m.model_kind.endsWith('_chat')) && m.capabilities.includes('chat') && /^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}$/.test(m.model)) ?? [])
const selected = ref('')
watch(models, list => {
  if (!list.some(m => m.model === selected.value)) selected.value = list[0]?.model ?? ''
}, { immediate: true })
const language = ref<Language>('curl')
const languages: Language[] = ['curl', 'Python', 'Node.js']
const options = ref({ max_tokens: 256, temperature: 0.7 })
const snippet = computed(() => props.gateway && selected.value ?
  exampleCode(props.gateway, { ...options.value, model: selected.value, stream: models.value.find(m => m.model === selected.value)?.product_kind !== 'bundle' }, language.value) : '')
const note = ref('')
const locked = ref(false)
const draft = ref(false)
type Panel = 'playground' | 'docs' | 'trial' | ''
const panel = ref<Panel>('')
const quick = ref(false)
const entered = ref(false)
let opened = false
watch([progress, () => tokens.isSuccess.value, models], ([id, ready, list]) => {
  if (id && ready && list.length && !route.hash && !opened && !copiedHere.value && !called.value) open('trial')
}, { immediate: true })
function completeTrial(run: boolean) {
  open(run ? 'playground' : 'docs')
  entered.value = false
  quick.value = run
}
function open(target: Panel) {
  if (locked.value) return
  opened = true
  quick.value = false
  if (target === 'trial') draft.value = true
  note.value = ''
  panel.value = target
}
watch(() => route.hash, hash => {
  if (hash === '#playground') open('playground')
  if (hash === '#docs') open('docs')
  if (hash === '#trial') open('trial')
}, { immediate: true })
function docs(params: Params) {
  selected.value = params.model
  options.value = { temperature: params.temperature, max_tokens: params.max_tokens }
  open('docs')
}
async function copy() {
  try {
    await navigator.clipboard.writeText(snippet.value)
    remember('sample')
    note.value = '接入代码已复制。'
  } catch { note.value = '请选中示例手动复制。' }
}
function success() {
  remember('run')
  emit('refresh')
}
const tasks = computed(() => [
  { id: 'trial', label: '创建令牌', done: active.value },
  { id: 'docs', label: '复制接入代码', done: copiedHere.value },
  { id: 'playground', label: '首调成功', done: called.value || billed.value }
] as const)
</script>

<template>
  <SCard title="首次接入" :description="'已完成 ' + tasks.filter(t => t.done).length + ' / 3 · 签发测试令牌，复制服务端示例，再发送第一条消息。'">
    <section aria-label="开发者工具" class="grid min-w-0 gap-4 text-sm">
      <div class="grid gap-2 md:grid-cols-3">
        <button v-for="(t, i) in tasks" :key="t.id" type="button" :disabled="locked"
          class="rounded border p-3 text-left hover:bg-muted disabled:opacity-70"
          :aria-pressed="panel === t.id" :class="{ 'border-primary': panel === t.id }" @click="open(t.id)">
          <span class="block font-medium">{{ i + 1 }} · {{ t.label }} {{ t.done ? '✓' : '' }}</span>
          <span class="mt-1 block text-xs text-primary">{{ t.id === 'docs' ? '文档中心' : t.id === 'trial' ? '接入向导' : 'Playground' }} →</span>
        </button>
      </div>
      <p class="text-xs text-muted-foreground">
        进度按本人有效令牌、本机复制和测试结果、最近 50 条可见调用核对。成功响应与实际扣费可能存在延迟。
      </p>
      <SAlert v-if="tokens.isError.value" color="destructive" :description="errorText(tokens.error.value)" />
      <div v-if="panel" class="flex items-center justify-between gap-2">
        <strong>{{ panel === 'docs' ? '文档中心' : panel === 'trial' ? '接入向导' : 'Playground' }}</strong>
        <SButton variant="ghost" size="sm" :disabled="locked" @click="open('')">收起工具</SButton>
      </div>
      <SAlert v-if="panel && marketError" color="destructive" :description="marketError" />
      <SSpinner v-else-if="panel && !market" />
      <p v-else-if="panel && panel!=='playground' && !models.length">尚无可用对话模型。请先到 <RouterLink class="text-primary" to="/admin/my/models">模型广场</RouterLink> 确认组织可用范围。</p>
      <TrialKey v-if="draft" v-show="panel === 'trial'" v-model="selected" :models="models.map(m => m.model)"
        @locked="locked = $event" @complete="completeTrial" />
      <MediaPlayground v-if="panel === 'playground' && market" :models="market.models" :has-chat="!!models.length"
        :gateway="gateway" :version="market.price_version" :locked="locked" @locked="locked = $event" @success="success">
        <div v-if="quick" class="grid gap-2 rounded border p-3">
          <strong>首次试调</strong>
          <p>先将刚保存的令牌粘贴到下方输入框，再复制不含密钥的示例。复制会覆盖剪贴板。</p>
          <SButton variant="outline" :disabled="!snippet || locked || !entered" @click="copy">复制接入代码</SButton>
          <p role="status">{{ note }}</p>
        </div>
        <PlaygroundPanel v-model="selected" :trial="quick" @entered="entered = $event" :models="models" :gateway="gateway" :version="market.price_version"
          :initial="options" @locked="locked = $event" @success="success" @docs="docs" />
      </MediaPlayground>
      <div v-if="panel === 'docs'" class="grid min-w-0 gap-3 leading-relaxed">
        <p>请把令牌放入服务端环境变量 <code>API_KEY</code>，不要写入网页、公开仓库或日志。示例使用“你好”，仅复用所选模型、温度和输出上限。运行示例会发起真实调用。</p>
        <div v-if="models.length" class="flex flex-wrap items-end gap-3">
          <label>示例模型
            <select v-model="selected" class="block max-w-full rounded border bg-card p-2">
              <option v-for="m in models" :key="m.model" :value="m.model">{{ m.model }}</option>
            </select>
          </label>
          <label>接入语言
            <select v-model="language" class="block rounded border bg-card p-2">
              <option v-for="lang in languages" :key="lang">{{ lang }}</option>
            </select>
          </label>
          <SButton :disabled="!snippet" @click="copy">复制接入代码</SButton>
          <SButton variant="outline" @click="open('playground')">打开 Playground</SButton>
        </div>
        <p role="status">{{ note }}</p>
        <p v-if="!gateway">公开网关地址未配置或不是安全地址，请联系管理员。</p>
        <p v-if="language === 'Python'">使用 <code>python -m pip install openai</code> 安装 SDK 后在服务端运行示例。</p>
        <p v-if="language === 'Node.js'">使用 <code>npm install openai</code> 安装 SDK，把示例保存为 .mjs 并使用 Node.js 运行。</p>
        <pre v-if="snippet" class="overflow-x-auto rounded bg-muted p-3 text-xs"><code>{{ snippet }}</code></pre>
        <details>
          <summary class="cursor-pointer font-medium">API 请求与响应说明</summary>
          <p class="mt-2 break-all">公开地址 {{ gateway ?? '待配置' }}。在地址后追加下列路径，发送请求时使用 Bearer 令牌和 application/json 内容类型。</p>
          <ul class="mt-2 grid list-disc gap-2 pl-4">
            <li><code>POST /chat/completions</code> · model 指定模型 ID，messages 按顺序给出角色和内容。temperature 控制随机性，max_tokens 限制输出。流式读取每段 choices[0].delta.content，遇到 [DONE] 结束。末段 usage 可包含输入与输出统计。</li>
            <li><code>POST /embeddings</code> · 为向量模型传入 model 和 input 文本或文本列表，读取 data 各项中的 embedding 向量。</li>
            <li><code>POST /rerank</code> · 传入重排模型、query 问题和 documents 候选文档，用 top_n 控制返回条数，按相关度读取结果。</li>
          </ul>
          <RouterLink to="/admin/my/models" class="text-primary">查看模型能力与价格</RouterLink>
        </details>
        <details>
          <summary class="cursor-pointer font-medium">错误码手册</summary>
          <div v-for="e in errors" :key="e.code" class="mt-2 border-t pt-2">
            <strong>{{ e.code }} · {{ e.title }}</strong>
            <p>{{ e.reason }}。{{ e.action }}</p>
          </div>
        </details>
      </div>
    </section>
  </SCard>
</template>
