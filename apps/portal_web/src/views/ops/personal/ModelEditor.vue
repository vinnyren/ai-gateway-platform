<script setup lang="ts">
import { ref } from 'vue'
import { channels, when, type Change, type Config } from './api'
const props = defineProps<{ config: Config; alias: string; disabled: boolean; busy: boolean }>()
const emit = defineEmits<{ save: [data: Change, revision: number] }>()
const revision = props.config.revision
const source = props.config.models[props.alias]
const model = ref({ ...source })
function submit() {
  const { title, limit, listed } = model.value
  emit(
    'save',
    {
      target: props.alias,
      title,
      limit,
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
      <label class="flex items-center gap-2"
        ><input
          type="checkbox"
          v-model="model.listed"
          :disabled="!source.listed && (!source.checked || !source.priced || !config.channels[alias].ready)"
        />内部上架</label
      >
    </fieldset>
    <p class="text-muted-foreground">
      <span v-if="source.priced"
        >生效价目 v{{ config.priceVersion }} · 每百万 Token 输入 ¥{{ source.inputRate / 1e6 }}、输出 ¥{{
          source.outputRate / 1e6
        }}。</span
      >
      <span v-else>缺少渠道采购成本，暂停调用。</span>
      <RouterLink to="/admin/price-books" class="text-primary"
        >在价目表配置 {{ config.channels[alias].name }} 的成本 ↗</RouterLink
      >
      发布需独立复核，历史调用按冻结版本核算。下架后所有指向该模型的路由立即停止接受新请求。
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
