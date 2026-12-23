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
    description="请填写应用访问网关时的出口地址，例如单个 IPv4 地址或 IPv6 网段。保存后立即替换原列表。留空将取消此项限制，部门策略仍可能要求指定来源。"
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
