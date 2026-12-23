<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { usePlans } from './usePlans'
import { send } from './api'
const props = defineProps<{ connection?: string }>()
const { config, busy, mutate, error } = usePlans()
const form = reactive({ id: '', alias: '', code: '', model: '', kind: 'large_chat', rpm: 5, timeout: 90 })
const owned = computed(() => config.value?.connections.filter((c) => c.mine) ?? [])
const selected = computed(() => owned.value.find((c) => c.id === form.id))
const open = ref(false)
function show() {
  Object.assign(form, {
    id: props.connection ?? owned.value[0]?.id ?? '',
    alias: '',
    code: '',
    model: '',
    kind: 'large_chat',
    rpm: 5,
    timeout: 90
  })
  open.value = true
}
async function submit() {
  if (!selected.value || !config.value) return
  const body = {
    personal_connection_id: form.id,
    name: form.code,
    model: 'exp/' + form.alias,
    model_kind: form.kind,
    base_url: selected.value.endpoint,
    compliance_level: 'internal_experiment',
    provider: 'openai_compatible',
    upstream_model: form.model,
    timeout_seconds: form.timeout,
    rpm: form.rpm,
    max_retries: 0
  }
  if (
    await mutate(() =>
      send('/channels', 'POST', body, { 'X-Config-Revision': String(config.value!.revision) })
    )
  )
    open.value = false
}
</script>
<template>
  <SButton size="sm" variant="outline" @click="show()">添加模型</SButton>
  <SDialog :open="open" title="添加内部模型" @update:open="(v: boolean) => (open = v)">
    <form class="personal-fields" @submit.prevent="submit">
      <p v-if="!owned.length">
        请先在 <RouterLink class="text-primary" to="/admin/channels">渠道管理</RouterLink> 新增本人连接。
      </p>
      <template v-else>
        <label
          >所属连接<select v-model="form.id" required>
            <option v-for="c in owned" :key="c.id" :value="c.id">{{ c.name }}</option>
          </select></label
        >
        <label
          >上游模型 ID<input
            v-model.trim="form.model"
            required
            maxlength="80"
            placeholder="按供应商提供的完整版本填写"
        /></label>
        <div class="pair">
          <label
            >模型别名<input
              v-model.trim="form.alias"
              required
              maxlength="53"
              pattern="[a-z0-9][a-z0-9\-]*"
              placeholder="小写字母、数字或短横线"
          /></label>
          <label
            >渠道标识<input
              v-model.trim="form.code"
              required
              maxlength="63"
              pattern="[a-z0-9][a-z0-9\-]+"
              placeholder="用于采购成本归集"
          /></label>
        </div>
        <label
          >模型类型<select v-model="form.kind">
            <option value="large_chat">大模型对话</option>
            <option value="small_chat">小模型对话</option>
          </select></label
        >
        <div class="pair">
          <label
            >每分钟请求上限<input type="number" min="1" max="6" required v-model.number="form.rpm"
          /></label>
          <label
            >超时秒数<input type="number" min="10" max="120" required v-model.number="form.timeout"
          /></label>
        </div>
        <p>
          内部模型为 exp/{{
            form.alias || '模型别名'
          }}。添加后默认下架，需配置成本价、授权并试调。连接内共享请求计数，不自动重试。
        </p>
        <p v-if="error" role="alert">{{ error }}</p>
        <SButton type="submit" :loading="busy">保存模型</SButton>
      </template>
    </form>
  </SDialog>
</template>
<style scoped src="./fields.css"></style>
