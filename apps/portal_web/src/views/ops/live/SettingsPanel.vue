<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { available, channels, when, type Config } from './api'

const props = defineProps<{ config: Config; page: string; busy: boolean; focus: string }>()
const emit = defineEmits<{ save: [object]; test: [string]; open: [string, string] }>()
const channelPage = computed(() => props.page === 'channels')
const modelPage = computed(() => props.page === 'catalog')
const keys = computed(() =>
  Object.keys(
    channelPage.value ? props.config.channels : modelPage.value ? props.config.models : props.config.routes
  )
)
const target = ref('')
const channel = ref({ rpm: 5, enabled: true, timeout: 60 })
const model = ref({ title: '', limit: 1024, listed: false, input: 0, output: 0 })
const route = ref({ alias: '', enabled: true })
const current = computed(() => props.config.models[target.value])
const options = computed(() =>
  Object.entries(props.config.models).filter(([, m]) => m.provider === target.value)
)
function choose(id: string) {
  target.value = id
  const c = props.config
  if (channelPage.value) {
    const { enabled, rpm, timeout } = c.channels[id]
    channel.value = { enabled, rpm, timeout }
  } else if (modelPage.value) {
    const { title, limit, listed, inputRate, outputRate } = c.models[id]
    model.value = { title, limit, listed, input: inputRate / 1e6, output: outputRate / 1e6 }
  } else route.value = { ...c.routes[id] }
}
watch(
  () => [props.page, props.focus],
  () => choose(keys.value.includes(props.focus) ? props.focus : keys.value[0]),
  { immediate: true }
)
watch(
  () => props.config,
  () => choose(target.value)
)
function save() {
  const { title, limit, listed, input, output } = model.value
  const data = channelPage.value
    ? channel.value
    : modelPage.value
      ? { title, limit, listed, inputRate: Math.round(input * 1e6), outputRate: Math.round(output * 1e6) }
      : route.value
  emit('save', { target: target.value, ...data })
}
function label(id: string) {
  if (channelPage.value) return props.config.channels[id].enabled ? '已启用' : '已停用'
  if (modelPage.value) return props.config.models[id].listed ? '已上架' : '未上架'
  const r = props.config.routes[id]
  return r.enabled && available(props.config, r.alias) ? '可用' : '不可用'
}
</script>
<template>
  <div class="settings">
    <aside aria-label="配置对象">
      <button v-for="id in keys" :key="id" :aria-pressed="target === id" :disabled="busy" @click="choose(id)">
        <b>{{ channelPage ? channels[id] : modelPage ? config.models[id].title : id }}</b>
        <small
          >{{ label(id) }} ·
          {{
            channelPage
              ? '个人版'
              : modelPage
                ? channels[config.models[id].provider]
                : config.models[config.routes[id].alias].title
          }}</small
        >
      </button>
    </aside>
    <div class="work-panel pad">
      <form @submit.prevent="save">
        <fieldset :disabled="busy">
          <template v-if="channelPage">
            <h2>{{ channels[target] }}</h2>
            <p class="hint">上游地址固定，密钥由本机钥匙串保管。停用渠道会立即阻止所有关联路由。</p>
            <code>{{ config.channels[target].endpoint }}</code>
            <div class="fields">
              <label
                >每分钟请求上限<input type="number" min="1" max="6" required v-model.number="channel.rpm"
              /></label>
              <label
                >超时秒数<input type="number" min="10" max="120" required v-model.number="channel.timeout"
              /></label>
            </div>
            <label class="check"><input type="checkbox" v-model="channel.enabled" />启用渠道</label>
          </template>
          <template v-else-if="modelPage">
            <h2>{{ current.model }}</h2>
            <p class="hint">
              {{ channels[current.provider] }} ·
              {{ current.checked ? '已试调 ' + when(current.checked) : '请先在渠道页完成真实试调' }}。仅在内部
              Playground 上架。
            </p>
            <div class="fields">
              <label>内部展示名<input maxlength="50" required v-model.trim="model.title" /></label>
              <label
                >最大输出 Token<input type="number" min="64" max="4096" required v-model.number="model.limit"
              /></label>
              <label
                >输入单价（元 / 百万 Token）<input
                  type="number"
                  min="0"
                  max="1000"
                  step="0.000001"
                  required
                  v-model.number="model.input"
              /></label>
              <label
                >输出单价（元 / 百万 Token）<input
                  type="number"
                  min="0"
                  max="1000"
                  step="0.000001"
                  required
                  v-model.number="model.output"
              /></label>
            </div>
            <p class="hint">仅用于内部成本估算，保存后对新请求生效。下架会拦截关联路由，保留历史记录。</p>
            <label class="check"
              ><input
                type="checkbox"
                v-model="model.listed"
                :disabled="
                  !current.checked || (!current.listed && !config.channels[current.provider].enabled)
                "
              />内部上架</label
            >
          </template>
          <template v-else>
            <h2>{{ target }}</h2>
            <p class="hint">选择一个已上架的固定版本，每次只请求一个上游。失败时不重试、不切换版本。</p>
            <label
              >目标模型
              <select v-model="route.alias">
                <option
                  v-for="(m, id) in config.models"
                  :key="id"
                  :value="id"
                  :disabled="!available(config, id)"
                >
                  {{ m.title }} · {{ channels[m.provider] }}{{ available(config, id) ? '' : ' · 不可用' }}
                </option>
              </select>
            </label>
            <code>{{ target }} → {{ config.models[route.alias].model }}</code>
            <label class="check"><input type="checkbox" v-model="route.enabled" />启用路由</label>
          </template>
          <div class="row">
            <button type="submit" class="primary">
              {{ channelPage ? '保存渠道' : modelPage ? '保存上架设置' : '保存路由' }}
            </button>
            <button v-if="modelPage" type="button" @click="emit('open', 'channels', current.provider)">
              前往渠道试调
            </button>
            <button v-if="!modelPage && !channelPage" type="button" @click="emit('open', 'runtime', target)">
              在 Playground 打开
            </button>
          </div>
        </fieldset>
      </form>
      <template v-if="channelPage">
        <hr />
        <h3>连通性与版本验证</h3>
        <p class="hint">先保存渠道，再试调。每次会发送一道简短编程题并使用个人额度。</p>
        <div v-for="[alias, m] in options" :key="alias" class="row probe">
          <div>
            <b>{{ m.model }}</b
            ><small>{{ m.checked ? '试调通过 · ' + when(m.checked) : '尚未试调' }}</small>
          </div>
          <div class="row">
            <button :disabled="busy || !config.channels[target].enabled" @click="emit('test', alias)">
              真实试调
            </button>
            <button :disabled="busy" @click="emit('open', 'catalog', alias)">上架设置</button>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>
