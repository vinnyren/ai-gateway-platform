<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, download, errorText, unwrap } from '../../api/client'

const status = useQuery({
  queryKey: ['management-grpc'],
  queryFn: () => unwrap(api.GET('/api/v1/gateway/management')),
  retry: false,
  refetchOnWindowFocus: false
})
const info = computed(() => status.data.value)
const labels: Record<string, string> = {
  Check: '检查服务', ListChannels: '渠道列表', SetChannelWeight: '调整渠道权重',
  ListPriceBooks: '价格版本', Quote: '费用试算', ListStaff: '员工账号',
  GetBalance: '组织余额', ListLedger: '账务明细'
}
const health = {
  ready: '探测通过', unavailable: '服务不可达或版本不匹配', unconfigured: '尚未配置探测地址'
}
const saving = ref(false)
const error = ref('')
async function save(openapi = false) {
  saving.value = true
  error.value = ''
  try {
    if (openapi) await download('/api/v1/gateway/management/openapi', 'portal-openapi.json')
    else await download('/api/v1/gateway/management/schema', 'management.proto')
  } catch (e) {
    error.value = errorText(e)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <SCard title="管理接口" description="自动化程序使用门户令牌。权限、数据范围和审计规则与工作台一致。">
    <div class="spread">
      <strong>gRPC · {{ info ? health[info.state] : '正在核对' }}</strong>
      <div class="flex gap-2 flex-wrap">
        <SButton size="sm" variant="outline" :loading="status.isFetching.value" @click="status.refetch()">核对 gRPC</SButton>
        <SButton size="sm" :loading="saving" @click="save()">下载协议文件</SButton>
        <SButton size="sm" variant="outline" :disabled="saving" @click="save(true)">门户 OpenAPI</SButton>
      </div>
    </div>
    <SAlert v-if="status.isError.value || error" color="destructive" :description="error || errorText(status.error.value)" />
    <template v-if="info">
      <p class="mt-3">服务名 <code>{{ info.service }}</code>。除连通性检查外，所有方法均需在 authorization 元数据中传入 Bearer 令牌。调整权重会影响正式流量，操作时请填写变更原因。</p>
      <div class="line">
        <span v-for="op in info.operations" :key="op">{{ labels[op] }} <code>{{ op }}</code></span>
      </div>
      <p v-if="info.state !== 'ready'">请联系部署管理员核对独立 gRPC 服务和 PORTAL_GRPC_PROBE。此处的探测仅检查服务版本。</p>
    </template>
  </SCard>
</template>

<style scoped src="./gateway.css"></style>
