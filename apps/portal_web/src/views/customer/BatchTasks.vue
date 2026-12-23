<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

const props = defineProps<{ gateway: string; models: string[] }>()
interface Result {
  line: number
  request_id: string
  status: number
  tokens: number | null
}
const states = { running: '执行中', completed: '已完成', interrupted: '已中断', cancelled: '已取消' }
interface Batch {
  id: string
  items: Result[]
  state: keyof typeof states
  background?: boolean
  total: number
}
const gateway = computed(() => {
  try {
    const url = new URL(props.gateway)
    const local = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname)
    if (url.username || url.password || url.search || url.hash || !url.pathname.replace(/\/$/, '').endsWith('/v1')) return ''
    if (!(url.protocol === 'https:' || (local && url.protocol === 'http:'))) return ''
    return url.href.replace(/\/$/, '') + '/shuheng/batches'
  } catch { return '' }
})

const secret = ref<HTMLInputElement>()
const upload = ref<HTMLInputElement>()
const model = ref('')
const maxTokens = ref(256)
const latest = ref<Batch>()
const uid = ref('')
const output = ref<Record<number,string>>({})
const pending = ref(false)
const background = ref(false)
const error = ref('')
const cancelling = ref(false)
const totalTokens = computed(() => latest.value?.items.reduce((sum,item) => sum + (item.tokens ?? 0),0) ?? 0)
watch(() => props.models, models => {
  if (models.length && !models.includes(model.value)) model.value = models[0]!
}, { immediate:true })

let active: AbortController | undefined
let cancelActive: (() => Promise<void>) | undefined
onBeforeUnmount(() => {
  active?.abort()
  cancelActive = undefined
})

function takeCredential() {
  const key = secret.value?.value.trim()
  if (secret.value) secret.value.value = ''
  if (!key?.startsWith('sk-')) throw new Error('请填写本组织签发的网关令牌。')
  return { Authorization: 'Bearer ' + key }
}

async function request(path:string, options:RequestInit) {
  if (!gateway.value) throw new Error('请先配置安全的网关地址。')
  const response = await fetch(gateway.value + path, { ...options, mode:'cors', redirect:'error', cache:'no-store', credentials:'omit', referrerPolicy:'no-referrer' })
  if (!response.ok) throw new Error(response.status === 404 ? '未找到批次，请核对原令牌、批次号和有效期。'
    : [401,403].includes(response.status) ? '请重新输入可用的网关令牌。'
    : [413,415,422].includes(response.status) ? '请检查文件编码、大小和每行长度。'
    : '网关请求失败，HTTP ' + response.status)
  return response
}

function report(e:unknown) {
  error.value = e instanceof Error && !(e instanceof TypeError) ? e.message : '连接中断，请用原令牌查询进度后再决定是否重试。'
}

async function query(cancel = false) {
  if (pending.value && !cancel) return
  error.value = ''
  try {
    if (pending.value && cancel && cancelActive) {
      await cancelActive()
      return
    }
    if (!/^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/.test(uid.value)) throw new Error('请填写完整的批次号。')
    const headers = takeCredential()
    const response = await request('/' + uid.value + (cancel ? '/cancel' : ''), {
      method: cancel ? 'POST' : 'GET', headers
    })
    const next: Batch = await response.json()
    if (next.id !== latest.value?.id) output.value = {}
    latest.value = next
    if (cancel) cancelling.value = next.state === 'running'
    else if (next.background) {
      const result = await request('/' + next.id + '/results', { headers })
      const packet = await result.json()
      latest.value = packet.batch
      output.value = packet.output
    }
  } catch (e) { report(e) }
}

async function start() {
  error.value = ''
  const file = upload.value?.files?.[0]
  if (!file || !file.size || file.size > 256 * 1024) {
    error.value = '请选择非空文本文件，最多 256 KiB。'
    return
  }
  if (pending.value) return
  pending.value = true
  cancelling.value = false
  active = new AbortController()
  try {
    const headers = takeCredential()
    const params = new URLSearchParams({model:model.value, max_tokens:String(maxTokens.value)})
    if (background.value) {
      const fileResponse = await request('/files', {
        method:'POST', headers:{...headers, 'content-type':'text/plain; charset=utf-8'}, body:file, signal:active.signal
      })
      const acceptance = await fileResponse.json()
      uid.value = acceptance.id
      latest.value = undefined
      output.value = {}
      const started = await request('/files/' + encodeURIComponent(uid.value) + '/submit?' + params, {
        method:'POST', headers, signal:active.signal
      })
      latest.value = await started.json()
      return
    }
    const response = await request('?' + params, {
      method:'POST', headers:{...headers, 'content-type':'text/plain; charset=utf-8'}, body:file, signal:active.signal
    })
    if (!response.body) throw new Error('浏览器无法读取批量响应。')
    latest.value = undefined
    output.value = {}
    uid.value = ''
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
    let partial = ''
    for (;;) {
      const {done,value} = await reader.read()
      if (done) break
      const lines = (partial+value).split('\n')
      partial = lines.pop() ?? ''
      for (const line of lines) {
        if (!line) continue
        const packet: {batch:Batch;output:string|null} = JSON.parse(line)
        latest.value = packet.batch
        uid.value = packet.batch.id
        if (packet.output !== null) output.value[packet.batch.items.length] = packet.output
        cancelActive = async () => {
          await request('/'+encodeURIComponent(packet.batch.id)+'/cancel', {method:'POST',headers})
          cancelling.value = true
        }
      }
    }
    if (partial) throw new Error('响应中断，请核对批次进度。')
  } catch (e) { report(e) }
  finally {
    cancelActive = undefined
    active = undefined
    pending.value = false
    if (upload.value) upload.value.value = ''
  }
}

function saveResults() {
  if (!latest.value) return
  const lines = latest.value.items.map(row => [
    '第 ' + row.line + ' 条 · HTTP ' + row.status + ' · ' + (row.tokens ?? '未知') + ' Token',
    row.request_id, output.value[row.line] ?? ''
  ].join('\n'))
  const anchor = document.createElement('a')
  anchor.download = 'batch-' + latest.value.id + '.txt'
  anchor.href = URL.createObjectURL(new Blob([lines.join('\n\n')], {type:'text/plain;charset=utf-8'}))
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(anchor.href), 1000)
}
</script>

<template>
  <SCard title="批量对话" description="每行独立调用，按实际用量计费。可选择本页接收回复，或由网关后台继续执行。">
    <details class="batch text-sm">
      <summary class="cursor-pointer text-primary">提交文本文件或查询批次</summary>
      <p v-if="!gateway">此环境没有可用的 HTTPS 网关地址。</p>
      <template v-else>
        <p>输入仅发送至 {{ gateway }}。批次进度保留 24 小时。默认离开页面会中断连接，回复仅在本页下载。每行遵循正常的内容审核和留存策略。</p>
        <form @submit.prevent="start">
          <fieldset :disabled="pending">
            <label>网关令牌<input ref="secret" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="输入 sk- 开头的令牌，提交后清空" /></label>
            <label>对话模型<select v-model="model" required>
              <option v-for="name in models" :key="name" :value="name">{{ name }}</option>
            </select></label>
            <label>每条输出上限（Token）<input v-model.number="maxTokens" type="number" min="1" max="8192" required /></label>
            <label>文本文件<input ref="upload" type="file" accept=".txt,text/plain" /></label>
          </fieldset>
          <label class="flex gap-2"><input type="checkbox" v-model="background" :disabled="pending" class="w-auto" />后台执行，离开页面后继续</label>
          <p v-if="background">后台任务最长 1 小时。上传文件临时加密保存 10 分钟，任务启动即移除文件。回复加密保留 24 小时，单条超过 128 KiB 不保存。请记下批次号，重新输入原令牌查询进度或取消。网关重启会中断未完成的任务。</p>
          <p>UTF-8 编码，每个非空行一个问题，最多 50 行、每行 8192 个字符，文件不超过 256 KiB。</p>
          <SButton size="sm" type="submit" :loading="pending" :disabled="!model || pending">开始批量调用</SButton>
        </form>
        <div class="flex gap-2 flex-wrap items-end">
          <label class="grow">批次号<input v-model.trim="uid" :disabled="pending" placeholder="重新查询时需要输入原令牌" /></label>
          <SButton type="button" variant="outline" size="sm" :disabled="!uid || pending" @click="query()">查询批次</SButton>
          <SButton v-if="latest?.state === 'running'" size="sm" variant="outline" :disabled="cancelling" @click="query(true)">{{ cancelling ? '已申请取消' : '取消后续调用' }}</SButton>
        </div>
        <p v-if="error" role="alert" class="text-destructive">{{ error }}</p>
        <template v-if="latest">
          <p v-if="latest.background">后台批次已提交。请记下批次号，输入原令牌后点“查询批次”获取最新结果。</p>
          <p role="status">{{ states[latest.state] }} · {{ latest.items.length }} / {{ latest.total }} 条 · 已报告 {{ totalTokens }} Token</p>
          <progress :max="latest.total" :value="latest.items.length" class="w-full" aria-label="批量进度" />
          <SButton v-if="latest.items.length" size="sm" variant="outline" @click="saveResults">下载本页结果</SButton>
          <ol class="max-h-64 overflow-auto">
            <li v-for="item in latest.items" :key="item.line" class="py-2 break-all">
              第 {{ item.line }} 条 · HTTP {{ item.status }} · {{ item.tokens ?? '未报告' }} Token · {{ item.request_id }}
              <p v-if="output[item.line]">{{ output[item.line] }}</p>
            </li>
          </ol>
        </template>
      </template>
    </details>
  </SCard>
</template>

<style scoped>
.batch { overflow-wrap: anywhere }
.batch input[type=checkbox] {width:auto}
.batch p, .batch form, .batch > div { margin: .75rem 0 }
fieldset { display:grid; gap:.75rem; grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr)); min-width:0 }
label { min-width:0; display:grid; gap:.3rem }
input, select { box-sizing:border-box; width:100%; min-width:0; padding:.45rem; border:1px solid currentColor; border-radius:6px; background:transparent }
</style>
