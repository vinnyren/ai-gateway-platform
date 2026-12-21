<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { estimate } from '../../estimate'
import { formatMicros } from '../../format'
import {usePlans,paths} from '../ops/personal/usePlans'
import {reason,money,elapsed,type Receipt} from '../ops/personal/api'
import { callReceipt, chatBody, issueFor, readChat, readCompletion, retryDelay, type StreamDelta, type Params } from '../../playground'

type Model = Schemas['MarketplaceModelOut']
type Run = {
  params: Params; model: Model; text: string; status: '生成中' | '完成' | '失败' | '已停止'
  input: number; output: number; measured: boolean; first: number | null; elapsed: number
  id?: string; callId?: string; issue?: ReturnType<typeof issueFor>
}
const props = defineProps<{
  trial?: boolean
  personal?:boolean
  models: Model[]
  gateway: string | null
  version?: number | null
  initial: Omit<Params, 'model'>
}>()
const emit = defineEmits<{ success: []; entered: [value:boolean]; docs: [params: Params]; locked: [value: boolean] }>()
const selected = defineModel<string>({ required: true })
const { org, isAdmin } = useOrg()
const compare = ref(false)
const other = ref('')
const prompt = ref(props.personal?'请用 Python 写一个保持原顺序的列表去重函数。':'请用一句话介绍你自己。')
const {options,config,usable,busy,run,records,state,error:planError}=usePlans()
const target=computed(()=>options.value.find(o=>o.id===selected.value))
const answer=ref('')
const current=ref<Receipt>()
const receipt=computed(()=>current.value??records.value.find(r=>r.route===selected.value&&r.model===target.value?.model))
watch(selected,()=>{answer.value='';current.value=undefined})
async function sendPersonal(){
 if (!usable.value || !target.value || !props.personal || !prompt.value.trim())return
 answer.value=''
 const result=await run('play',selected.value,prompt.value.trim())
 current.value=result?.row
 answer.value=result?.reply??''
}
const temperature = ref(props.initial.temperature)
const maximum = ref(props.initial.max_tokens)
const credential = ref<HTMLInputElement>()
const consent = ref(false)
const running = ref(false)
const results = ref<Run[]>([])
const feedback = ref('')
const now = ref(Date.now())
const until = ref(0)
const countdown = computed(() => Math.max(0, Math.ceil((until.value - now.value) / 1000)))
const candidates = computed(() => props.models.filter(m => m.model !== selected.value))
watch(candidates, list => {
  if (!list.some(m => m.model === other.value)) other.value = list[0]?.model ?? ''
  if (!list.length) compare.value = false
}, { immediate: true })
watch([selected, other, compare, temperature, maximum, prompt, () => props.gateway, () => props.version],
  () => { consent.value = false })
const selectedModels = computed(() =>
  [selected.value, ...(compare.value ? [other.value] : [])]
    .map(id => props.models.find(m => m.model === id)).filter((m): m is Model => Boolean(m)))
const ready = computed(() =>
  props.gateway && org.data.value?.status === 'active' && consent.value && !countdown.value &&
  prompt.value.trim() && selectedModels.value.length === (compare.value ? 2 : 1) &&
  Number.isFinite(temperature.value) && temperature.value >= 0 && temperature.value <= 2 &&
  Number.isInteger(maximum.value) && maximum.value >= 1 && maximum.value <= 4096)
function params(m: Model): Params {
  return { model: m.model, stream: m.product_kind !== 'bundle', temperature: temperature.value, max_tokens: maximum.value }
}
function cost(m: Model, input: number, output: number) {
  const amount = estimate(m.price, input, output)
  return amount === null ? '暂不可估' : formatMicros(amount)
}
const inputGuess = computed(() => Array.from(prompt.value).length)
let controller: AbortController | undefined
let tick: ReturnType<typeof setInterval> | undefined
function stop() {
  if (credential.value) credential.value.value = ''
  controller?.abort()
}
onMounted(() => {
  if (props.trial) credential.value?.focus()
  tick = setInterval(() => { now.value = Date.now() }, 1000)
  window.addEventListener('pagehide', stop)
})
onBeforeUnmount(() => {
  window.removeEventListener('pagehide', stop)
  stop()
  clearInterval(tick)
})

async function request(run: Run, base: string, content: string, secret: string, signal: AbortSignal) {
  const start = performance.now()
  const elapsed = () => Math.round(performance.now() - start)
  try {
    const response = await fetch(base + '/chat/completions', {
      method: 'POST', credentials: 'omit', redirect: 'error', referrerPolicy: 'no-referrer',
      cache: 'no-store', signal, headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + secret },
      body: JSON.stringify(chatBody(run.params, content))
    })
    // 调用明细按结算编号过滤，保留请求编号用于网关排障。
    const receipt = callReceipt(response.headers, secret)
    Object.assign(run, receipt)
    if (!response.ok) {
      if (response.status === 429) {
        now.value = Date.now()
        until.value = Math.max(until.value, now.value + retryDelay(response.headers.get('retry-after'), now.value))
      }
      run.issue = issueFor(response.status)
      run.status = '失败'
      await response.body?.cancel()
      return
    }
    if (!response.body) throw new Error()
    const update = (part: StreamDelta) => {
      run.elapsed = elapsed()
      if (part.content) {
        if (run.params.stream) run.first ??= run.elapsed
        run.text += part.content
        if (!run.measured) run.output += Array.from(part.content).length
      }
      if (part.input !== undefined && part.output !== undefined) {
        run.input = part.input
        run.output = part.output
        run.measured = true
      }
    }
    if (run.params.stream === false) update(await readCompletion(response.body))
    else await readChat(response.body, update)
    if (signal.aborted) throw new Error()
    run.status = '完成'
    emit('success')
  } catch {
    const stopped = signal.aborted && signal.reason?.name !== 'TimeoutError'
    run.status = stopped ? '已停止' : '失败'
    if (!stopped) run.issue ??= issueFor(0)
  } finally {
    run.elapsed = elapsed()
  }
}
async function send() {
  const base = props.gateway
  if (!ready.value || !base || running.value || !credential.value) return
  const secret = credential.value.value.trim()
  credential.value.value = ''
  emit('entered', false)
  if (!secret || /\s/.test(secret) || prompt.value.includes(secret)) {
    feedback.value = '请单独输入令牌，提问中请勿包含凭据。'
    return
  }
  feedback.value = ''
  running.value = true
  consent.value = false
  emit('locked', true)
  controller = new AbortController()
  const signal = controller.signal
  const timer = setTimeout(() => controller?.abort(new DOMException('', 'TimeoutError')), 120000)
  try {
    results.value = selectedModels.value.map(model => ({
      params: params(model), model, text: '', status: '生成中', elapsed: 0, first: null,
      input: inputGuess.value, output: 0, measured: false
    }))
    await Promise.all(results.value.map(run => request(run, base, prompt.value, secret, signal)))
  } finally {
    clearTimeout(timer)
    controller = undefined
    running.value = false
    emit('locked', false)
  }
}
async function copyId(id: string) {
  try {
    await navigator.clipboard.writeText(id)
    feedback.value = '已复制请求编号。'
  } catch { feedback.value = '请选中请求编号手动复制。' }
}
</script>

<template>
  <div class="grid min-w-0 gap-4 text-sm lg:grid-cols-[17rem_minmax(0,1fr)]">
    <div class="grid gap-2">
      <fieldset class="grid min-w-0 gap-2" :disabled="running || (personal && busy)">
        <template v-if="personal">
          <label>调用路由<select class="block w-full rounded border bg-card p-2" v-model="selected">
            <option disabled value="">请选择可用路由</option>
            <option v-for="o in options" :key="o.id" :value="o.id">{{o.title}} · {{o.id}}</option>
          </select></label>
          <div v-if="target && config" class="rounded bg-muted p-3 break-all">
            <b>{{target.provider}}</b>
            <p>{{target.model}}</p>
            <p>渠道 {{config.channels[target.alias].name}} · 价目 v{{config.priceVersion}}</p><p>输出上限 {{target.limit}} Token · 超时 {{config.channels[target.alias].timeout}} 秒</p>
          </div>
          <p v-else>未选中可用路由，请核对渠道、上架状态及路由目标。</p>
          <p v-if="state&&!state.ready" role="alert">仅限套餐所属员工。请核对部门实验权限、员工身份和测试令牌。</p>
        </template>
        <template v-else>
        <label>对话模型
          <select v-model="selected" class="block w-full rounded border bg-card p-2">
            <option v-for="m in models" :key="m.model" :value="m.model">{{ m.model }}</option>
          </select>
        </label>
        <p v-if="selectedModels.some(m => m.product_kind === 'bundle')" class="text-sm text-muted-foreground">组合模型按非流式文本请求，一次返回完整结果。各阶段计费以结算记录为准。</p>
        <SCheckbox v-model="compare" :disabled="running || !candidates.length" label="对比模式" />
        <p class="text-xs text-muted-foreground">
          {{ candidates.length ? '同一问题会分别请求两个模型，令牌须同时有权使用两个模型。' : '当前仅一个对话模型，开放更多模型后可对比。' }}
        </p>
        <label v-if="compare">对比模型
          <select v-model="other" class="block w-full rounded border bg-card p-2">
            <option v-for="m in candidates" :key="m.model" :value="m.model">{{ m.model }}</option>
          </select>
        </label>
        <label>温度
          <input v-model.number="temperature" class="block w-full rounded border bg-card p-2" type="number" min="0" max="2" step="0.1" />
        </label>
        <p class="text-xs text-muted-foreground">0 至 2，数值较低时回答更集中。部分模型仅支持固定温度。</p>
        <label>最大输出 Token
          <input v-model.number="maximum" class="block w-full rounded border bg-card p-2" type="number" min="1" max="4096" />
        </label>
        <p class="text-xs text-muted-foreground">1 至 4096，控制生成长度和成本，仍受模型上下文和输出上限约束。</p>
        </template>
        <label>提问
          <textarea v-model="prompt" class="block w-full rounded border bg-card p-2" :rows="personal?5:3" :maxlength="personal?4000:8000" />
        </label>
        <p class="text-xs text-muted-foreground">只发送本次提问。请勿输入个人信息、凭据或机密内容。</p>
        <template v-if="!personal">
        <label>本次调用令牌
          <input ref="credential" @input="emit('entered', Boolean(credential?.value.trim()))" class="block w-full rounded border bg-card p-2" type="password" placeholder="仅输入 API Key" autocomplete="off" spellcheck="false" />
        </label>
        <p v-if="gateway" class="break-all text-xs text-muted-foreground">直连 {{ gateway }}。凭据发送后清空，页面不保存。请核对目标地址和令牌归属。</p>
        <p v-else role="alert">未配置安全公开网关地址，暂时无法运行。</p>
        <p v-if="org.data.value?.status !== 'active'" role="alert">请先确认组织已开通且状态正常。</p>
        <p v-for="m in selectedModels" :key="m.model" class="break-all tabular-nums">
          {{ m.model }} · 输出到上限时约 {{ cost(m, inputGuess, maximum) }}
        </p>
        <SCheckbox :key="selectedModels.length" v-model="consent" :disabled="running" :label="'我确认发送 ' + selectedModels.length + ' 次可能计费的请求'" />
        </template>
      </fieldset>
      <SButton v-if="personal" :loading="busy" :disabled="!target||!usable||!prompt.trim()" @click="sendPersonal">发送真实请求</SButton>
      <SButton v-else-if="running" variant="outline" @click="stop">停止生成</SButton>
      <SButton v-else :disabled="!ready" @click="send">{{ countdown ? '请等待 ' + countdown + ' 秒' : '运行测试' }}</SButton>
      <p role="status">{{ feedback }}</p>
    </div>
    <div v-if="personal" class="min-w-0 rounded border p-4 space-y-3" aria-live="polite">
      <p v-if="busy">正在请求 {{target?.model}}，请勿重复提交。</p>
      <p v-else-if="planError" class="text-destructive">{{planError}}</p>
      <template v-if="receipt && !busy">
        <b>{{answer?'本次回复':'最近调用'}} · {{receipt.model}} · {{reason(receipt)}}</b>
        <pre v-if="answer" class="whitespace-pre-wrap break-words p-3 bg-muted rounded max-h-80 overflow-auto">{{answer}}</pre>
        <p>输入 {{receipt.prompt??'—'}} / 输出 {{receipt.completion??'—'}} Token · {{elapsed(receipt)}}</p>
        <p>内部估算 {{money(receipt.amount)}} · 客户扣款 ¥0.00</p>
        <div class="flex flex-wrap gap-4 text-primary">
          <RouterLink :to="paths.usage(receipt.channel,receipt.id)">用量与计费明细</RouterLink>
          <RouterLink v-if="receipt.link" :to="'/admin/lens?trace='+receipt.id">完整链路</RouterLink>
        </div>
      </template>
      <p v-else-if="!busy">选择路由并发送编程问题。响应、用量及链路会显示在此处。</p>
    </div>
    <div v-else class="min-w-0 space-y-3">
      <div v-if="!results.length" class="rounded border border-dashed p-5">
        <strong>等待首次对话</strong>
        <p class="mt-2">选择模型并输入令牌，确认计费后运行。结果、耗时和费用会显示在这里。</p>
      </div>
      <div class="grid gap-3" :class="results.length === 2 ? 'xl:grid-cols-2' : ''">
        <article v-for="r in results" :key="r.model.model" class="flex min-w-0 flex-col gap-3 rounded border p-3">
          <strong class="break-all">{{ r.model.model }} · {{ r.status }}</strong>
          <p v-if="r.text" class="max-h-96 overflow-auto whitespace-pre-wrap break-words">{{ r.text }}</p>
          <div v-if="r.issue" class="grid gap-2" role="alert">
            <strong>{{ r.issue.title }}</strong>
            <p>{{ r.issue.code }} · {{ r.issue.reason }}</p>
            <p>{{ r.issue.action }}</p>
            <RouterLink v-if="r.issue.code === 402 && isAdmin" class="text-primary" to="/admin/my/billing">查看充值与账单</RouterLink>
            <RouterLink v-else-if="r.issue.code === 401 || r.issue.code === 403" class="text-primary" to="/admin/my/tokens">检查令牌</RouterLink>
            <RouterLink v-else-if="r.issue.code === 404" class="text-primary" to="/admin/my/models">查看模型广场</RouterLink>
            <RouterLink v-else class="text-primary" to="/admin/my/usage">核对调用明细</RouterLink>
          </div>
          <div v-if="r.id" class="break-all text-xs">
            请求编号 {{ r.id }}
            <SButton size="xs" variant="ghost" @click="copyId(r.id)">复制请求编号</SButton>
          </div>
          <div class="mt-auto grid gap-1 border-t pt-3 text-xs tabular-nums">
            <p>{{ r.measured ? '返回用量' : '估算用量' }} · 输入 {{ r.input }} / 输出 {{ r.output }} Token</p>
            <p><template v-if="r.params.stream">首字延迟 {{ r.first === null ? '—' : r.first + ' ms' }}</template><template v-else>非流式</template> · 耗时 {{ r.elapsed }} ms</p>
            <p>估算费用 {{ r.text ? cost(r.model, r.input, r.output) : '—' }}</p>
          </div>
          <SButton variant="outline" size="sm" :disabled="running" @click="emit('docs', r.params)">生成接入代码</SButton>
          <RouterLink v-if="r.callId && r.status === '完成'" class="text-sm text-primary" :to="{path:'/admin/my/usage',query:{call:r.callId}}">核对这次费用</RouterLink>
        </article>
      </div>
      <p class="text-xs leading-relaxed text-muted-foreground">
        {{ version != null ? '价目表第 ' + version + ' 版。' : '' }}未返回用量时按每字符约 1 Token 粗估，返回后采用网关统计。
        费用按普通输入、输出和按次价格估算，不含缓存和套餐抵扣，最终以调用明细为准。停止生成或两分钟超时后，已处理的内容仍可能计费。
      </p>
    </div>
  </div>
</template>
