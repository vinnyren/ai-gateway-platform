<script setup lang="ts">
import { computed, ref } from 'vue'
import { Icon } from '@iconify/vue'
import { RouterLink } from 'vue-router'
import { session } from '../auth'
import { kindLabels, modelPath } from '../modelKinds'
import { estimate } from '../estimate'
import { useQuery } from '@tanstack/vue-query'

import { api, errorText, unwrap } from '../api/client'
import type { Schemas } from '../api/client'
import { formatMicros, formatTokens, formatUnitPrice } from '../format'

/** 不传 orgId 是公开广场（标准价格等级）；传了则是该组织实际适用的价格。 */
const props = defineProps<{ orgId?: string | null }>()

const CAPABILITIES: Record<string, string> = {
  chat: '对话',
  vision: '图像理解',
  tools: '工具调用',
  reasoning: '深度思考',
  json: '结构化输出',
  embedding: '向量',
  image_generation: '图片生成', audio_transcription: '音频转写',
  rerank: '重排',
  audio: '语音'
}

const market = useQuery({
  queryKey: ['marketplace', computed(() => props.orgId ?? 'public')],
  queryFn: () =>
    props.orgId
      ? unwrap(
          api.GET('/api/v1/customer-orgs/{org_id}/marketplace', {
            params: { path: { org_id: props.orgId } }
          })
        )
      : unwrap(api.GET('/api/v1/marketplace'))
})

const media:Record<string,string>={text:'文本',image:'图片',audio:'音频',documents:'文档列表',vector:'向量',scores:'相关性评分'}
const langs:Record<string,string>={zh:'中文',en:'英语',ja:'日语',multilingual:'多语言'}
const keyword = ref('')
const capability = ref('')
const inputs = ref<number | null>(1000)
const outputs = ref<number | null>(500)
const feedback = ref('')
const estimating = ref(false)
const target = computed(() => (props.orgId ? '/admin/my/tokens' : '/admin'))
const choices = computed(() => [...new Set((market.data.value?.models ?? []).flatMap((m) => m.capabilities))])

const vendor = ref<string>('全部')

const vendors = computed(() => {
  const names = new Set((market.data.value?.models ?? []).map((m) => m.vendor ?? '其他'))
  return ['全部', ...[...names].sort()]
})

const models = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  return (market.data.value?.models ?? []).filter(
    (m) =>
      (!capability.value || m.capabilities.some((c) => c === capability.value)) &&
      (vendor.value === '全部' || (m.vendor ?? '其他') === vendor.value) &&
      (!k ||
        m.model.toLowerCase().includes(k) ||
        m.display_name.toLowerCase().includes(k) ||
        m.description.toLowerCase().includes(k))
  )
})

function priceRows(price: Schemas['SellPriceOut']): [string, string][] {
  const rows: [string, string][] = [
    ['输入', formatUnitPrice(price.input)],
    ['输出', formatUnitPrice(price.output)]
  ]
  if (price.cache_read != null) rows.push(['缓存命中', formatUnitPrice(price.cache_read)])
  if (price.cache_write != null) rows.push(['缓存写入', formatUnitPrice(price.cache_write)])
  if (price.reasoning != null) rows.push(['思考', formatUnitPrice(price.reasoning)])
  if (price.per_request > 0) rows.push(['按次', `${formatMicros(price.per_request)} / 次`])
  return rows
}

async function copy(text: string) {
  try {
    await navigator.clipboard.writeText(text)
    feedback.value = '已复制模型名 ' + text
  } catch {
    feedback.value = '请手动复制模型名 ' + text
  }
}

function reset() {
  keyword.value = capability.value = feedback.value = ''
  vendor.value = '全部'
}
const quoted = computed(() =>
  models.value.map((m) => ({ m, amount: estimate(m.price, inputs.value, m.capabilities.some(c => ['embedding', 'rerank', 'image_generation', 'audio_transcription'].includes(c)) ? 0 : outputs.value) }))
)
</script>

<template>
  <section class="market" :class="{ public: !orgId }">
    <div class="market-head">
      <div>
        <h1>模型广场</h1>
        <p>人民币计价，单价按百万 token 展示。</p>
        <RouterLink class="text-primary underline text-sm" to="/status">服务状态与模型验真</RouterLink>
        <p v-if="market.data.value?.price_version">
          价目表第 {{ market.data.value.price_version }} 版<template v-if="orgId">
            · 价格等级 {{ market.data.value.price_tier }}</template
          >
        </p>
        <SButton v-if="session.realm !== 'staff'" class="mt-5" :as="RouterLink" :to="target">
          {{ orgId ? '管理令牌' : '进入控制台' }} <Icon icon="lucide:arrow-up-right" />
        </SButton>
      </div>
      <svg v-if="!orgId" class="routes" viewBox="0 0 560 210" aria-hidden="true" fill="none">
        <defs>
          <linearGradient id="line">
            <stop stop-color="currentColor" stop-opacity="0" />
            <stop offset=".56" stop-color="currentColor" />
            <stop offset="1" stop-color="currentColor" stop-opacity=".35" />
          </linearGradient>
          <linearGradient id="face" x2=".8" y2="1">
            <stop stop-color="white" />
            <stop offset="1" stop-color="currentColor" stop-opacity=".18" />
          </linearGradient>
          <pattern id="dots" width="16" height="16" patternUnits="userSpaceOnUse">
            <circle cx="3" cy="3" r=".9" fill="currentColor" opacity=".19" />
          </pattern>
        </defs>
        <rect x="60" width="500" height="210" fill="url(#dots)" />
        <g v-for="n in 17" :key="n">
          <path
            :d="`M0 ${n * 14 - 28} C 165 ${n * 14 - 28} 176 ${107 + (n - 9) * 2} 294 107 S 447 ${231 - n * 14} 563 ${231 - n * 14}`"
            stroke="url(#line)"
            :opacity="n % 4 === 1 ? 1 : 0.33"
          />
        </g>
        <g
          v-for="(node, i) in [
            [178, 62],
            [162, 143],
            [455, 60],
            [421, 144]
          ]"
          :key="i"
          :transform="`translate(${node[0]} ${node[1]})`"
        >
          <circle r="11" fill="currentColor" opacity=".12" />
          <circle r="4.5" stroke="white" stroke-width="2" fill="currentColor" />
        </g>
        <g v-for="i in [2, 1, 0]" :key="i" :transform="`translate(306 ${78 + i * 26})`">
          <path
            d="M-68 0V8Q-68 13 -60 17L-9 45Q0 50 9 45L60 17Q68 13 68 8V0Z"
            fill="currentColor"
            :opacity="i ? 0.38 : 0.94"
          />
          <path d="M-63 -6L-9 -36Q0 -41 9 -36L63 -6Q74 0 63 6L9 36Q0 41 -9 36L-63 6Q-74 0 -63 -6Z" fill="white" />
          <path
            d="M-63 -6L-9 -36Q0 -41 9 -36L63 -6Q74 0 63 6L9 36Q0 41 -9 36L-63 6Q-74 0 -63 -6Z"
            stroke="currentColor"
            fill="url(#face)"
          />
        </g>
        <path d="m278 77 27-15 27 15-27 15z" stroke="currentColor" stroke-width="3" stroke-linejoin="round" />
        <path d="m293 77 12-7 12 7-12 7z" fill="currentColor" />
      </svg>
    </div>
    <div class="toolbar">
      <div class="flex gap-2">
        <SInput v-model="keyword" placeholder="搜索模型" clearable class="w-56" aria-label="搜索模型" />
        <SSelect
          v-model="vendor"
          :items="vendors.map((v) => ({ label: v, value: v }))"
          class="w-36"
          aria-label="厂商"
        />
      </div>
      <SButton
        :variant="estimating ? 'soft' : 'outline'"
        :aria-expanded="estimating"
        @click="estimating = !estimating"
      >
        <Icon icon="lucide:calculator" />{{ estimating ? '收起试算' : '费用试算' }}
      </SButton>
    </div>
    <div class="capabilities" v-if="choices.length">
      <button :aria-pressed="!capability" @click="capability = ''">全部能力</button>
      <button v-for="c in choices" :key="c" :aria-pressed="capability === c" @click="capability = c">
        {{ CAPABILITIES[c] ?? c }}
      </button>
      <span class="ml-auto">共 {{ models.length }} 个模型</span>
    </div>
    <div v-if="estimating" class="estimate">
      <label>输入 token <SInputNumber v-model="inputs" :min="0" :max="100000000" /></label>
      <label>输出 token <SInputNumber v-model="outputs" :min="0" :max="100000000" /></label>
      <p>图片或音频模型在输入框填写张数或向上取整的秒数，忽略输出。按每次调用估算，包含阶梯价与按次费，未计缓存、思考和套餐抵扣。</p>
    </div>
    <p v-if="feedback" class="feedback" role="status">{{ feedback }}</p>
    <SAlert v-if="market.isError.value" color="destructive" :description="errorText(market.error.value)" />
    <div v-else-if="market.isPending.value" class="flex justify-center py-12"><SSpinner /></div>
    <div v-else-if="models.length === 0" class="text-center py-8">
      <SEmpty title="暂无模型" description="没有符合条件的模型。" />
      <SButton v-if="keyword || capability || vendor !== '全部'" variant="outline" @click="reset">清空筛选</SButton>
    </div>
    <div v-else class="model-list">
      <article v-for="{ m, amount } in quoted" :key="m.model">
        <div class="model-info">
          <div class="model-name">
            <span class="glyph"
              ><Icon
                :icon="
                  m.capabilities.includes('vision')
                    ? 'lucide:scan-eye'
                    : m.capabilities.includes('embedding')
                      ? 'lucide:waypoints'
                      : 'lucide:messages-square'
                "
            /></span>
            <div>
              <h2>{{ m.display_name }}</h2>
              <small v-if="m.release_version">{{ m.release_version }} · {{ m.product_kind === 'plan' ? '套餐' : m.product_kind === 'bundle' ? '组合模型' : '单模型' }}</small>
              <small>{{ m.vendor ?? '其他' }}</small>
            </div>
          </div>
          <button type="button" class="copy" :title="'复制模型名 ' + m.model" @click="copy(m.model)">
            模型 ID · {{ m.model }} <Icon icon="lucide:copy" />
          </button>
          <p v-if="m.announcement">{{ m.announcement }}</p>
          <small v-if="m.members?.length">成员模型 {{ m.members.join('、') }}</small>
          <small v-if="m.inputs?.length">输入 {{m.inputs.map(k=>media[k]).join('、')}} → 输出 {{m.outputs?.map(k=>media[k]).join('、')}}</small>
          <small v-if="m.languages?.length">支持 {{m.languages.map(k=>langs[k]).join('、')}}</small>
          <small v-if="m.max_output">最大输出 {{ m.max_output }} Token</small>
          <a v-if="m.documentation?.startsWith('https://')" :href="m.documentation" target="_blank" rel="noopener noreferrer">查看接入文档 ↗</a>
          <small v-if="m.model_kind">{{ kindLabels[m.model_kind] }} · {{ modelPath(m.model_kind) }}</small>
          <p v-if="m.description">{{ m.description }}</p>
          <div class="flex flex-wrap gap-2">
            <STag v-if="m.dimensions" size="sm" variant="outline" :content="m.dimensions + ' 维'" />
            <STag v-if="m.max_documents" size="sm" variant="outline" :content="'最多 ' + m.max_documents + ' 篇文档'" />
            <STag v-if="m.exclusive" color="primary" size="sm" content="专属价" />
            <STag v-for="c in m.capabilities" :key="c" size="sm" variant="soft" :content="CAPABILITIES[c] ?? c" />
            <STag
              v-if="m.context_tokens"
              size="sm"
              variant="outline"
              :content="m.model_kind === 'image_generation' ? '单次最多 ' + m.context_tokens + ' 张' : m.model_kind === 'transcription' ? '单次最多 ' + m.context_tokens + ' 秒' : '上下文 ' + formatTokens(m.context_tokens)"
            />
          </div>
        </div>
        <div class="prices">
          <dl v-if="m.model_kind === 'image_generation' || m.model_kind === 'transcription'">
            <dt>每{{ m.model_kind === 'image_generation' ? '张' : '秒' }}</dt><dd>¥{{ m.price.input / 1e12 }}</dd>
            <template v-if="m.price.per_request"><dt>按次</dt><dd>{{ formatMicros(m.price.per_request) }}</dd></template>
          </dl>
          <dl v-else>
            <template v-for="[label, value] in priceRows(m.price)" :key="label">
              <dt>{{ label }}</dt>
              <dd>{{ value }}</dd>
            </template>
          </dl>
          <p v-for="t in m.price.tiers" :key="t.when_input_tokens_gt">
            <template v-if="m.model_kind === 'image_generation' || m.model_kind === 'transcription'">超过 {{ t.when_input_tokens_gt }} {{ m.model_kind === 'image_generation' ? '张' : '秒' }}，单价 ¥{{ t.input / 1e12 }}</template>
            <template v-else>输入超过 {{ formatTokens(t.when_input_tokens_gt) }} token 时，输入 {{ formatUnitPrice(t.input) }}，输出
            {{ formatUnitPrice(t.output) }}</template>
          </p>
          <strong v-if="estimating"
            >预估费用 {{ amount == null ? '请检查用量' : formatMicros(amount) + ' / 次' }}</strong
          >
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.market {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 18px;
}
.public {
  max-width: 1200px;
  margin: 0 auto;
}
.market-head {
  display: flex;
  align-items: center;
  position: relative;
  overflow: hidden;
}
.market-head > div {
  z-index: 1;
}
.public .market-head {
  padding: 30px 38px;
  background: linear-gradient(108deg, #fff 5%, var(--tint));
  border: 1px solid hsl(var(--border));
  border-radius: 16px;
}
.public .market-head h1 {
  font-size: 30px;
}
.market p,
.model-name small,
.capabilities {
  color: hsl(var(--muted-foreground));
  font-size: 14px;
  line-height: 1.7;
}
.market-head p + p {
  font-size: 13px;
}
.routes {
  position: absolute;
  right: 0;
  top: 50%;
  transform: translateY(-50%);
  height: 100%;
  max-width: 55%;
  color: hsl(var(--primary));
}
.toolbar,
.capabilities,
.model-name,
.estimate {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.toolbar {
  justify-content: space-between;
  margin-top: 6px;
}
.toolbar > div {
  max-width: 100%;
}
.capabilities {
  gap: 4px;
  font-size: 13px;
}
.capabilities button {
  padding: 5px 14px;
  border-radius: 7px;
}
.capabilities button[aria-pressed='true'],
.capabilities button:hover {
  color: var(--ink);
  background: var(--tint);
  font-weight: 550;
}
.estimate,
.model-list article {
  font-size: 14px;
  background: white;
  border: 1px solid hsl(var(--border));
  border-radius: 12px;
  padding: 20px 24px;
}
.estimate label {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  gap: 6px;
  width: 208px;
}
.estimate p {
  font-size: 13px;
  flex: 1;
  min-width: 220px;
}
.feedback {
  overflow-wrap: anywhere;
  color: var(--ink);
}
.model-list {
  display: grid;
  gap: 14px;
}
.model-list article {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(340px, 38%);
  gap: 24px;
  align-items: center;
  box-shadow: 0 2px 4px rgb(24 40 88 / 3%);
}
.model-info,
.prices {
  display: grid;
  gap: 10px;
  overflow-wrap: anywhere;
}
.glyph {
  width: 42px;
  height: 42px;
  display: grid;
  place-items: center;
  color: var(--ink);
  background: var(--tint);
  border-radius: 12px;
  font-size: 22px;
}
.model-name h2 {
  font-size: 18px;
  font-weight: 600;
}
.model-name small {
  font-size: 13px;
}
.copy {
  display: flex;
  gap: 6px;
  align-items: center;
  justify-self: start;
  font:
    13px ui-monospace,
    monospace;
  color: var(--ink);
  text-align: left;
}
.copy:hover {
  text-decoration: underline;
}
.prices {
  padding: 10px 0 10px 28px;
  border-left: 1px solid hsl(var(--border));
}
.prices dl {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 12px 8px;
}
.prices dt {
  color: hsl(var(--muted-foreground));
}
.prices dd {
  text-align: right;
  font-weight: 550;
}
.prices p {
  font-size: 13px;
}
.prices strong {
  color: var(--ink);
  border-top: 1px solid hsl(var(--border));
  padding-top: 12px;
  text-align: right;
}
@media (max-width: 960px) {
  .model-list article {
    grid-template-columns: minmax(0, 1fr);
    padding: 18px;
    gap: 16px;
  }
  .prices {
    padding: 16px 0 0;
    border-left: 0;
    border-top: 1px solid hsl(var(--border));
  }
}
@media (max-width: 760px) {
  .public .market-head {
    padding: 20px;
  }
  .public .market-head h1 {
    font-size: 24px;
  }
  .market-head p {
    max-width: 74%;
    font-size: 13px;
  }
  .market-head > div {
    width: 100%;
  }
  .routes {
    max-width: 58%;
    right: -12%;
    top: 66%;
  }
  .toolbar > div {
    width: 100%;
  }
  .toolbar > div > * {
    min-width: 0;
  }
  .estimate {
    padding: 14px;
  }
  .estimate label {
    max-width: 100%;
  }
}
</style>
