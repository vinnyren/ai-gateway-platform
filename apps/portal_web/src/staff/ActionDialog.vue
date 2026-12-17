<script setup lang="ts">
/**
 * 后台写操作的统一入口：按钮 → 对话框填写原因/备注 → 调 action。
 * 每个写操作都进审计，所以原因默认必填；额外字段放默认插槽，由 ready 控制能否提交。
 */
import { ref } from 'vue'

import { errorText } from '../api/client'

type Color = 'primary' | 'secondary' | 'accent' | 'destructive' | 'success' | 'warning' | 'info' | 'carbon'

const props = withDefaults(
  defineProps<{
    label: string
    title?: string
    description?: string
    field?: string | null
    optional?: boolean
    confirmText?: string
    color?: Color
    variant?: 'solid' | 'outline' | 'soft' | 'ghost' | 'link' | 'plain' | 'pure'
    size?: 'xs' | 'sm' | 'md' | 'lg'
    disabled?: boolean
    ready?: boolean
    action: (text: string) => Promise<unknown>
  }>(),
  {
    title: undefined,
    description: undefined,
    field: '原因',
    optional: false,
    confirmText: '提交',
    color: 'primary',
    variant: 'outline',
    size: 'sm',
    disabled: false,
    ready: true
  }
)
const emit = defineEmits<{ open: []; done: [result: unknown] }>()

const open = ref(false)
const text = ref('')
const pending = ref(false)
const error = ref<string | null>(null)

function show() {
  text.value = ''
  error.value = null
  open.value = true
  emit('open')
}

async function submit() {
  pending.value = true
  error.value = null
  try {
    const result = await props.action(text.value.trim())
    open.value = false
    emit('done', result)
  } catch (e) {
    error.value = errorText(e)
  } finally {
    pending.value = false
  }
}

const canSubmit = () => props.ready && (props.field === null || props.optional || text.value.trim().length > 0)
</script>

<template>
  <SButton :size="size" :variant="variant" :color="color" :disabled="disabled" @click="show">{{ label }}</SButton>
  <SDialog :open="open" :title="title ?? label" :description="description" @update:open="(v: boolean) => (open = v)">
    <form class="flex flex-col gap-3" @submit.prevent="submit">
      <slot />
      <label v-if="field !== null" class="flex flex-col gap-1 text-sm">
        {{ field }}{{ optional ? '（选填）' : '' }}
        <STextarea v-model="text" :maxlength="2000" :autosize="{ minRows: 2, maxRows: 6 }" />
      </label>
      <SAlert v-if="error" color="destructive" :description="error" />
      <div class="flex justify-end gap-2">
        <SButton type="button" variant="ghost" @click="open = false">取消</SButton>
        <SButton type="submit" :color="color" :loading="pending" :disabled="!canSubmit()">{{ confirmText }}</SButton>
      </div>
    </form>
  </SDialog>
</template>
