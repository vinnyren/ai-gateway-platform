<script setup lang="ts">
import { ref } from 'vue'
import { channels, when, type Config } from './api'
const props = defineProps<{ config: Config; alias: string; disabled: boolean; busy: boolean }>()
const emit = defineEmits<{ save: [data: object, revision: number] }>()
const revision = props.config.revision
const source = props.config.models[props.alias]
const model = ref({ ...source, input: source.inputRate / 1e6, output: source.outputRate / 1e6 })
function submit() {
  const { title, limit, input, output, listed } = model.value
  emit(
    'save',
    {
      target: props.alias,
      title,
      limit,
      inputRate: Math.round(input * 1e6),
      outputRate: Math.round(output * 1e6),
      listed
    },
    revision
  )
}
</script>
<template>
  <form class="grid gap-3 text-sm" @submit.prevent="submit">
    <b>{{ source.model }} · {{ channels[source.provider] }}</b>
    <p>
      {{
        source.checked ? '试调通过 · ' + when(source.checked) : '请先在渠道页完成真实试调'
      }}。仅向授权员工开放，不进入客户模型广场。
    </p>
    <fieldset :disabled="disabled || busy" class="grid gap-3 sm:grid-cols-2">
      <label>内部展示名<input required maxlength="50" v-model.trim="model.title" /></label>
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
      <label class="flex items-center gap-2"
        ><input
          type="checkbox"
          v-model="model.listed"
          :disabled="!source.checked || (!source.listed && !config.channels[source.provider].enabled)"
        />内部上架</label
      >
    </fieldset>
    <p class="text-muted-foreground">
      价格用于新请求的内部成本估算。下架后所有指向该模型的路由立即停止接受新请求。
    </p>
    <SButton v-if="!disabled" type="submit" :loading="busy">保存上架设置</SButton>
  </form>
</template>
<style scoped>
input:not([type='checkbox']) {
  display: block;
  width: 100%;
  padding: 8px;
  border: 1px solid hsl(var(--input));
  border-radius: 7px;
  margin-top: 5px;
}
</style>
