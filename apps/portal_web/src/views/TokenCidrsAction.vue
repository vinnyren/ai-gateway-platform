<script setup lang="ts">
/** 令牌来源 IP 白名单的修改入口：客户控制台与内控后台共用，保存后立即下发到网关。 */
import { ref } from 'vue'

import { api, unwrap } from '../api/client'
import { parseCidrs } from '../cidrs'
import ActionDialog from '../staff/ActionDialog.vue'

const props = defineProps<{ tokenId: string; alias: string; cidrs: readonly string[] }>()
const emit = defineEmits<{ done: [] }>()

const text = ref('')

async function save() {
  await unwrap(
    api.PUT('/api/v1/tokens/{token_id}/allowed-cidrs', {
      params: { path: { token_id: props.tokenId } },
      body: { allowed_cidrs: parseCidrs(text.value) }
    })
  )
  emit('done')
}
</script>

<template>
  <ActionDialog
    label="IP 白名单"
    :title="`IP 白名单：${alias}`"
    description="只允许这些来源 IP 或网段调用该令牌，保存后立即生效；留空表示不限来源。"
    :field="null"
    confirm-text="保存"
    variant="ghost"
    :action="save"
    @open="text = cidrs.join('\n')"
  >
    <label class="flex flex-col gap-1 text-sm">
      IP 或网段（每行一个，最多 16 条）
      <STextarea v-model="text" :autosize="{ minRows: 3, maxRows: 10 }" placeholder="例如：203.0.113.0/24&#10;2001:db8::/32" />
    </label>
  </ActionDialog>
</template>
