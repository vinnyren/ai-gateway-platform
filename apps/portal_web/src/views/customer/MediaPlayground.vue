<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import type { Schemas } from '../../api/client'
import { useOrg } from '../../composables/org'
import { kindLabels, modelPath } from '../../modelKinds'
import { issueFor } from '../../playground'

type Model = Schemas['MarketplaceModelOut']
const props = defineProps<{ models: Model[]; hasChat: boolean; locked: boolean; gateway: string | null; version?: number | null }>()
const emit = defineEmits<{ success: []; locked: [value: boolean] }>()
const { org } = useOrg()
const available = computed(() => props.models.filter(m =>
  m.model_kind && ['transcription','rerank','image_generation','embedding'].includes(m.model_kind) &&
  !m.model.startsWith('exp/') && !m.plan_code))
const useMedia = ref(!props.hasChat)
const selected = ref('')
const entry = computed(() => available.value.find(m => m.model === selected.value))
const kind = computed(() => entry.value?.model_kind)
const credential = ref<HTMLInputElement>()
const file = ref<File>()
const query = ref('')
const documents = ref('')
const lines = computed(() => documents.value.split(/\r?\n/).map(v => v.trim()).filter(Boolean))
const consent = ref(false)
const busy = ref(false)
const note = ref('')
const receipt = ref('')
const report = ref('')
const ordered = ref<{ text: string; score: number }[]>([])
const image = ref('')
let controller: AbortController | undefined
const limit = computed(() => Math.min(entry.value?.max_documents ?? 100, 100))
const valid = computed(() => kind.value === 'transcription'
  ? !!file.value && file.value.size > 0 && file.value.size <= 20 * 1024 * 1024 && /\.wav$/i.test(file.value.name)
  : !!query.value.trim() && (kind.value !== 'rerank' || (lines.value.length > 0 && lines.value.length <= limit.value)))
const ready = computed(() => valid.value && !!entry.value && consent.value && !!props.gateway &&
  org.data.value?.status === 'active' && !busy.value)
function reset() {
  receipt.value = note.value = report.value = image.value = ''
  consent.value = false
  ordered.value = []
}
watch(useMedia, () => {
  if (credential.value) credential.value.value = ''
  reset()
  file.value = undefined
})
watch(available, list => {
  if (!entry.value) selected.value = list[0]?.model ?? ''
}, { immediate:true })
watch([selected, () => props.gateway, () => props.version], () => {
  controller?.abort()
  if (credential.value) credential.value.value = ''
  query.value = documents.value = ''
  file.value = undefined
  reset()
})
watch([query, documents, file], reset)
onBeforeUnmount(() => controller?.abort())

async function submit(){
  const base = props.gateway
  const mode = kind.value
  if (!ready.value || !mode || !base || !credential.value) return
  const token = credential.value.value.trim()
  credential.value.value = ''
  if (!token || /\s/.test(token) || query.value.includes(token) || documents.value.includes(token)){
    note.value = '请单独填写本次令牌，勿将凭据写入测试内容。'
    return
  }
  const model = selected.value
  const headers = new Headers({ Authorization: 'Bearer ' + token })
  let body: FormData|string
  if (mode === 'transcription'){
    if (!file.value) return
    body = new FormData()
    body.set('file',file.value,'speech.wav')
    body.set('model',model)
  } else {
    headers.set('Content-Type','application/json')
    const text = query.value.trim()
    body = JSON.stringify(mode === 'rerank'
      ? { model, query:text, documents:lines.value, top_n:lines.value.length }
      : mode === 'embedding' ? { model, input:text } : { model, prompt:text, n:1 })
  }
  reset()
  busy.value = true
  emit('locked',true)
  const start = performance.now()
  controller = new AbortController()
  const signal = controller.signal
  const timeout = setTimeout(() => controller?.abort(),120000)
  try {
    const response = await fetch(base + modelPath(mode).slice(3), {
      method:'POST',credentials:'omit',cache:'no-store',redirect:'error',referrerPolicy:'no-referrer',
      headers,body,signal
    })
    const id = response.headers.get('x-request-id') ?? response.headers.get('x-litellm-call-id')
    const trace = id && /^[a-zA-Z0-9_:.\/-]{1,128}$/.test(id) && !id.includes(token) ? ' · 请求 ' + id : ''
    if (!response.ok) {
      const failure = await response.json().catch(() => null)
      note.value = 'HTTP ' + response.status + ' · ' + (failure?.error?.code === 'routing_policy_excluded' ? '暂无符合策略的渠道，请联系管理员核对渠道评分、采购价和路由规则' : issueFor(response.status).title) + trace
      return
    }
    const data = await response.json()
    if (signal.aborted) return
    let detail = ''
    if (mode === 'rerank') {
      if (!Array.isArray(data.results) || !data.results.length || data.results.length > lines.value.length) throw Error()
      const used = new Set<number>()
      ordered.value = data.results.map((r:{index:number;relevance_score:number}) => {
        const text = lines.value[r.index]
        if (!Number.isInteger(r.index) || used.has(r.index) || !text || !Number.isFinite(r.relevance_score)) throw Error()
        used.add(r.index)
        return {text,score:r.relevance_score}
      })
      detail = '已重排 ' + ordered.value.length + ' 篇文档'
    } else if (mode === 'transcription') {
      if (typeof data.text !== 'string' || data.text.includes(token)) throw Error()
      report.value = data.text || '未识别到语音'
      const seconds = Number(response.headers.get('x-shuheng-usage-quantity'))
      detail = seconds > 0 ? '已转写 · 计量 ' + seconds + ' 秒' : '已转写'
    } else if (mode === 'embedding') {
      const vector = data.data?.[0]?.embedding
      if (!Array.isArray(vector) || !vector.length || !vector.every(Number.isFinite)) throw Error()
      detail = '向量维度 ' + vector.length
      report.value = '前六维 · ' + vector.slice(0,6).map(n => n.toFixed(5)).join('，')
    } else {
      const result = data.data?.[0]
      if (!result?.url && !result?.b64_json) throw Error()
      detail = '已生成 1 张图片'
      const encoded = result.b64_json
      if (typeof encoded === 'string' && encoded.length < 8000000 && /^(iVBORw0KGgo|\/9j\/)[A-Za-z0-9+/]+=*$/.test(encoded))
        image.value='data:image/'+(encoded.startsWith('/')?'jpeg':'png')+';base64,'+encoded
      else report.value = '仅在页面内预览小于 6 MB 的内嵌 PNG 或 JPEG。外部图片不会自动加载。'
    }
    const call = response.headers.get('x-litellm-call-id')
    if (call && /^[a-zA-Z0-9_-]{1,128}$/.test(call) && !call.includes(token)) receipt.value = call
    note.value = detail + ' · ' + Math.round(performance.now()-start) + ' ms' + trace
    emit('success')
  } catch {
    note.value='未取得有效结果，请先核对调用明细再重试。'
  } finally {
    clearTimeout(timeout)
    controller = undefined
    busy.value = false
    emit('locked',false)
  }
}
</script>

<template>
  <label v-if="available.length && hasChat" class="max-w-sm">测试接口
    <select v-model="useMedia" :disabled="locked">
      <option :value="false">对话与模型对比</option>
      <option :value="true">检索、图片与语音</option>
    </select>
  </label>
  <slot v-if="hasChat && (!useMedia || !available.length)" />
  <p v-else-if="!available.length">暂无组织可调用的模型，请先在模型广场核对开放范围。</p>
  <form v-else class="workspace" aria-label="非对话模型测试" @submit.prevent="submit">
    <fieldset :disabled="busy" class="grid min-w-0 gap-3">
      <label>测试模型
        <select v-model="selected">
          <option v-for="m in available" :value="m.model" :key="m.model">{{ kindLabels[m.model_kind!] }} · {{ m.display_name }}（{{ m.model }}）</option>
        </select>
      </label>
      <template v-if="kind === 'transcription'">
        <label>音频文件<input :key="selected" type="file" accept=".wav,audio/wav" @change="file=($event.target as HTMLInputElement).files?.[0]" /></label>
        <p>选择不超过 20 MiB 的 PCM WAV，按开始的每秒计量。本机转写支持 90 秒以内、16 位的音频。</p>
      </template>
      <template v-else>
        <label>{{ kind==='rerank'?'检索问题':kind==='embedding'?'向量文本':'图片描述' }}
          <textarea v-model="query" rows="2" :maxlength="kind==='image_generation'?8192:4000" />
        </label>
        <template v-if="kind==='rerank'">
          <label>候选文档<textarea v-model="documents" rows="5" maxlength="40000" placeholder="每行一篇，空行忽略" /></label>
          <p>已填写 {{lines.length}} / {{limit}} 篇。模型将按与问题的相关程度排序。</p>
        </template>
        <p v-else-if="kind==='image_generation'">每次请求生成 1 张图片，按实际生成数量计费。</p>
      </template>
      <label>本次调用令牌<input ref="credential" type="password" required autocomplete="off" spellcheck="false" /></label>
      <p v-if="gateway">请求发送至 {{gateway}}，令牌在发送时清空。请勿上传隐私或机密信息。</p>
      <p v-else>尚未配置公开网关。</p>
      <SCheckbox v-model="consent" label="我确认发送一次可能计费的请求" />
      <SButton type="submit" :disabled="!ready" :loading="busy">运行测试</SButton>
    </fieldset>
    <section aria-live="polite" class="min-w-0 rounded-lg border p-4">
      <h3 class="mb-3 font-semibold">运行结果</h3>
      <p class="break-all">{{busy?'正在请求模型…':note||'发送请求后，可在这里核对结果与请求编号。'}}</p>
      <ol class="divide-y">
        <li v-for="(item,i) in ordered" :key="i" class="flex gap-2 py-3"><span>{{i+1}}</span>
          <span class="min-w-0 flex-1 break-words">{{ item.text }}</span>
          <b class="tabular-nums text-primary">{{ item.score.toFixed(4) }}</b></li>
      </ol>
      <p v-if="report" class="my-4 break-words whitespace-pre-wrap">{{ report }}</p>
      <img v-if="image" :src="image" class="max-w-full" alt="本次生成结果"/>
      <RouterLink class="mt-4 inline-block text-primary" :to="{path:'/admin/my/usage',query:{call:receipt || undefined}}">查看调用明细</RouterLink>
    </section>
  </form>
</template>

<style scoped>
.workspace{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,19rem),1fr));gap:1.25rem}
label{display:grid;gap:.375rem;min-width:0}
select,input,textarea{border:1px solid hsl(var(--border));border-radius:.5rem;background:hsl(var(--card));padding:.6rem;width:100%;min-width:0}
p{overflow-wrap:anywhere;color:hsl(var(--muted-foreground));line-height:1.6}
</style>
