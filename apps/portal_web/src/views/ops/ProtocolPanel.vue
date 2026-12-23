<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import { useMutation, useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'

const routing = useQuery({
  queryKey: ['routing'],
  queryFn: () => unwrap(api.GET('/api/v1/routing')),
  retry: false,
  refetchOnWindowFocus: false
})
const models = computed(() => [...new Set(
  routing.data.value?.deployments.filter(d => d.ready && d.kind.endsWith('_chat')).map(d => d.model) ?? []
)])
const sample = reactive<Schemas['InferenceSample']>({
  protocol: 'openai', model: '', prompt: '请查询太原天气', system: '用中文回复', stop: '',
  temperature: 0.7, output: 256, stream: true, mode: 'text'
})
const check = useMutation({
  mutationFn: () => unwrap(api.POST('/api/v1/routing/preflight', {body: {...sample}}))
})
watch(() => sample.protocol, value => {
  if (value === 'google') {
    sample.stream = false
    sample.mode = 'text'
  }
})
watch(sample, () => check.reset())
const result = computed(() => check.data.value)
const fields: Record<string, string> = {
  model: '模型', messages: '消息', temperature: '采样温度', stream: '流式开关', max_tokens: '输出上限',
  contents: '原生消息', systemInstruction: '系统提示', generationConfig: '生成选项',
  maxOutputTokens: '输出上限', stopSequences: '停止序列',
  system: '系统提示', stop: '停止序列', stop_sequences: '停止序列', tools: '工具说明',
  tool_choice: '指定工具', output_config: '输出约束', response_format: '输出约束'
}
const paths = computed(() => routing.data.value?.traffic)
</script>

<template>
  <SCard title="协议预检与转发监控" description="只使用合成样本。预检沿用网关参数校验，不会向模型或工具发起调用。">
    <form @submit.prevent="check.mutate()">
      <fieldset class="fields" :disabled="check.isPending.value">
        <label>接入协议
          <select v-model="sample.protocol">
            <option value="openai">OpenAI 对话</option>
            <option value="anthropic">Anthropic 消息</option>
            <option value="google">Google 原生文本</option>
          </select>
        </label>
        <label>公开模型
          <select v-model="sample.model">
            <option value="">仅校验协议字段</option>
            <option v-for="model in models" :key="model">{{ model }}</option>
          </select>
        </label>
        <label>输出方式
          <select v-model="sample.mode" :disabled="sample.protocol === 'google'">
            <option value="text">文本</option>
            <option value="tool">指定工具 · 查询天气</option>
            <option value="schema">结构化输出 · 提取城市</option>
          </select>
        </label>
        <label>系统提示<input v-model="sample.system" maxlength="500" /></label>
        <label>用户消息<input v-model="sample.prompt" maxlength="4000" required /></label>
        <label>停止序列<input v-model="sample.stop" maxlength="80" placeholder="可留空" /></label>
        <label>采样温度<input v-model.number="sample.temperature" type="number" step=".01" required /></label>
        <label>输出上限（Token）<input v-model.number="sample.output" type="number" min="0" max="1000000" required /></label>
        <label class="tick"><input v-model="sample.stream" type="checkbox" :disabled="sample.protocol === 'google'" />流式转发</label>
      </fieldset>
      <div class="spread mt-4">
        <p v-if="sample.protocol === 'google'">原生 generateContent 只接收单候选、非流式文本，温度为 0 至 2。请设置输出上限或策略默认值。若令牌限定接口，需勾选 Google 原生文本。</p>
        <p v-else>输出填 0 使用策略默认值。Anthropic 温度范围为 0 至 1，OpenAI 为 0 至 2。</p>
        <SButton type="submit" :loading="check.isPending.value" :disabled="!sample.prompt.trim()">预检参数</SButton>
      </div>
    </form>
    <SAlert v-if="check.isError.value" color="destructive" :description="errorText(check.error.value)" />
    <section v-if="result" class="edit" role="status">
      <strong class="break-all">参数通过 · {{ result.path }} · {{ result.streaming ? '流式' : '非流式' }}</strong>
      <div class="flex flex-wrap gap-3">
        <span v-for="name in result.fields" :key="name">{{ fields[name] }} <code>{{ name }}</code></span>
      </div>
      <p>输入与输出上限合计约 {{ result.estimate }} Token · 上下文窗口 {{ result.context ?? '未指定' }} · 输出上限 {{ result.output ?? '由上游决定' }}</p>
      <p v-if="result.candidates.length">已同步渠道及适配器 · {{ result.candidates.join('、') }}</p>
      <p>按字符估算，正式请求还会按模型分词。请在渠道测试中核对上游是否支持所选工具和输出方式。</p>
    </section>
    <div class="line">
      <strong>转发监控 · {{ formatTime(routing.data.value?.checked_at) }}</strong>
      <SButton size="sm" variant="outline" :loading="routing.isFetching.value" @click="routing.refetch()">刷新转发统计</SButton>
    </div>
    <SAlert v-if="routing.isError.value" color="destructive" :description="errorText(routing.error.value)" />
    <p v-else-if="routing.isPending.value">正在读取网关运行状态…</p>
    <p v-else-if="!paths">网关未上报转发统计，请核对运行扩展版本。</p>
    <p v-else-if="!paths.length">本进程暂无请求样本。完成一次模型调用后刷新统计。</p>
    <template v-else>
      <p>当前网关进程最近 2048 次请求。首包附加开销按入口至末次部署、上游首块至下发两段合计，含重试和审核等待。</p>
      <div class="overflow-auto">
        <table class="w-full whitespace-nowrap text-left">
          <thead><tr>
            <th>入口</th><th>请求 / 流式 / 缓存命中</th><th>失败 / 中断</th><th>重试 / 降级</th>
            <th>平均耗时</th><th>首包附加 P99</th><th>首包样本</th><th>最近错误</th>
          </tr></thead>
          <tbody>
            <tr v-for="row in paths" :key="row.path">
              <td><code>{{ row.path === '/portal/proxy' ? '认证透传（汇总）' : row.path === '/google/generate' ? 'Google 原生文本' : row.path }}</code><small v-if="row.media_quantity"> · {{ row.media_quantity }} {{ row.path.endsWith('/generations') ? '张' : '秒' }}</small></td><td>{{ row.requests }} / {{ row.streamed }} / {{ row.cache_hits ?? 0 }}</td>
              <td>{{ row.failed }} / {{ row.interrupted }}</td><td>{{ row.retries }} / {{ row.fallbacks }}</td>
              <td>{{ row.mean_ms }} ms</td><td>{{ row.overhead_p99_ms === null ? '—' : row.overhead_p99_ms + ' ms' }}</td>
              <td>{{ row.first_samples }}</td><td>{{ row.latest_error || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <div class="line"><strong>编码工具用量</strong>
      <span v-for="item in routing.data.value?.harness" :key="item.kind">
        {{ item.kind === 'agent' ? '智能体' : item.kind.toUpperCase() }} · {{ item.requests }} 次 · 失败 {{ item.failures }} 次 · 已报告 {{ item.tokens }} Token
      </span>
      <span v-if="!routing.data.value?.harness?.length">暂无模型工具调用上报</span>
    </div>
    <p>按本进程最近 2048 次工具调用统计。工具通过本机对话入口执行，费用已包含在模型用量中。</p>
    <p class="mt-3">失败时用 x-request-id 查调用明细。错误体提供平台错误码、上游状态和建议，限流时按 Retry-After 等待。X-Shuheng-Fallback 标记备用模型或固定回复。</p>
  </SCard>
</template>

<style scoped src="./gateway.css"></style>
<style scoped>
th, td { border-bottom: 1px solid hsl(var(--border)); padding: 10px 18px 10px 0; font-size: 13px }
fieldset { min-width: 0 }
</style>
