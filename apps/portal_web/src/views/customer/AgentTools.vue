<script setup lang="ts">
import { computed, ref, watch } from 'vue'

const props = defineProps<{ gateway:string;models:string[] }>()
const model = ref('')
watch(() => props.models, values => {
  if (!values.includes(model.value)) model.value = values[0] ?? ''
}, {immediate:true})
const mode = ref<'mcp'|'agent'|'a2a'>('mcp')
const prompt = ref('')
const secret = ref<HTMLInputElement>()
const pending = ref(false)
const result = ref('')
const note = ref('')
const fault = ref('')
const url = computed(() => {
  const path = mode.value === 'a2a' ? 'a2a/' + encodeURIComponent(model.value) + '/message/send' : mode.value
  return props.gateway.replace(/\/$/,'')+'/shuheng/'+path
})
async function run() {
  const key = secret.value?.value.trim() ?? ''
  if (secret.value) secret.value.value = ''
  result.value = note.value = fault.value = ''
  if (!key.startsWith('sk-')) {fault.value = '请输入本组织签发的网关令牌。'; return}
  const action = mode.value
  const fields = {model:model.value, prompt:prompt.value, max_tokens:256}
  const rpc = {jsonrpc:'2.0', id:1}
  const body = action === 'mcp'
    ? {...rpc,method:'tools/call',params:{name:'shuheng_generate',arguments:fields}}
    : action === 'a2a' ? {...rpc,method:'message/send',params:{
      message:{kind:'message',role:'user',messageId:crypto.randomUUID(),parts:[{kind:'text',text:prompt.value}]}
    }} : fields
  pending.value = true
  try {
    const response = await fetch(url.value,{method:'POST', redirect:'error', credentials:'omit',
      cache:'no-store',referrerPolicy:'no-referrer', headers:{'Content-Type':'application/json',Authorization:'Bearer '+key},
      body:JSON.stringify(body)})
    if (!response.ok) {fault.value = '调用未完成，HTTP ' + response.status + '。请核对令牌、授权模型和可用额度。'; return}
    const data = await response.json()
    if (data.error) {fault.value = '请求未通过校验，请检查输入和所选模型。'; return}
    const meta = action === 'mcp' ? data.result._meta : action === 'a2a' ? data.result.metadata : data
    result.value = action === 'mcp' ? data.result.content[0].text : action === 'a2a' ? data.result.parts[0].text : data.answer
    note.value = '已报告 ' + (meta.tokens ?? meta['shuheng/tokens']) + ' Token · 请求号 ' + (meta.request_id ?? meta['shuheng/request_id'])
  } catch {fault.value = '无法读取结果。请先核对调用记录，避免重复扣费。'}
  finally {pending.value = false}
}
</script>
<template>
  <SCard title="模型工具接入" description="通过授权对话模型执行单轮文本任务，按实际用量计费。">
    <details class="agent text-sm">
      <summary class="cursor-pointer text-primary">接入 MCP 或智能体</summary>
      <form @submit.prevent="run">
        <fieldset :disabled="pending">
          <label>调用方式<select v-model="mode">
            <option value="mcp">MCP 文本生成工具</option><option value="a2a">A2A 同步消息</option><option value="agent">智能体调用</option>
          </select></label>
          <label>工具模型<select v-model="model" required><option v-for="m in models" :key="m">{{m}}</option></select></label>
          <label>工具令牌<input type="password" ref="secret" autocomplete="off" spellcheck="false" required placeholder="直接发送到网关，提交后清空" /></label>
        </fieldset>
        <p><code>{{url}}</code></p>
        <p>{{ mode === 'mcp' ? '工具名 shuheng_generate，支持发现与调用。' : mode === 'a2a' ? '使用 message/send 发送用户文本消息。' : '此入口直接返回文本、用量与请求号。' }}
          每次最多输出 256 Token，继承原令牌的模型范围、审核和计量规则。</p>
        <label>任务文本<textarea v-model.trim="prompt" rows="2" maxlength="8192" required /></label>
        <SButton type="submit" size="sm" :loading="pending" :disabled="pending || !model || !prompt">发送工具请求</SButton>
      </form>
      <p v-if="fault" role="alert" class="text-destructive">{{fault}}</p>
      <p v-if="note" role="status">{{note}}</p>
      <p v-if="result" class="whitespace-pre-wrap">{{result}}</p>
    </details>
  </SCard>
</template>
<style scoped>
.agent {overflow-wrap:anywhere}
form,fieldset,label {display:grid; gap:.5rem; min-width:0}
form,.agent p {margin:.75rem 0}
fieldset {grid-template-columns:repeat(auto-fit,minmax(min(220px,100%),1fr))}
input,select,textarea {min-width:0;border:1px solid hsl(var(--border)); background:transparent; padding:.5rem; border-radius:6px}
button {justify-self:start}
</style>
