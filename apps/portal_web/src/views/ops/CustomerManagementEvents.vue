<script setup lang="ts">
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, unwrap } from '../../api/client'
import { formatTime } from '../../format'

const events = useQuery({
  queryKey: ['customer-management-events'],
  queryFn: () => unwrap(api.GET('/api/v1/customer-management/events')),
  retry: false
})
const data = events.data
const reasons = { missing_headers: '缺少归因头', identity_mismatch: '身份不匹配', unknown_key: '令牌未登记', invalid_headers: '归因头无效' }
const status = { failed: '失败', delivered: '已送达', unconfigured: '未配置' }
</script>

<template>
  <div class="ds-toolbar">
    <h2>归因隔离与预算通知</h2>
    <SButton variant="outline" :loading="events.isFetching.value" @click="events.refetch()">刷新记录</SButton>
  </div>
  <SAlert v-if="events.error.value" color="destructive" :description="errorText(events.error.value)" />
  <template v-if="data">
    <p class="ds-tip">未归因请求在推理前拦截，不产生账单。以下为全平台最近 1,000 条隔离记录，请核对组织、成员和令牌归属。</p>
    <div v-if="data.isolation.length" class="ds-scroll"><table>
      <thead><tr><th>隔离时间</th><th>原因</th><th>组织 ID</th><th>成员 ID</th></tr></thead>
      <tbody><tr v-for="(v,i) of data.isolation" :key="i">
        <td>{{ formatTime(new Date(v.at).toISOString()) }}</td><td>{{ reasons[v.reason] }}</td>
        <td>{{ v.org || '未知' }}</td><td>{{ v.member || '未知' }}</td>
      </tr></tbody>
    </table></div>
    <p v-else class="ds-tip">暂无隔离记录</p>
    <div class="ds-toolbar">
      <h2>预算 Webhook</h2><span :class="data.signer_online ? 'ds-ok' : 'ds-warn'">{{ data.signer_online ? '签名网关在线' : '签名网关未就绪' }} · 待发送 {{ data.pending }}</span>
    </div>
    <div v-if="data.deliveries.length" class="ds-scroll"><table>
      <thead><tr><th>时间</th><th>范围</th><th>对象 ID</th><th>结果</th><th>尝试次数</th></tr></thead>
      <tbody><tr v-for="(v,i) of data.deliveries" :key="i">
        <td>{{ formatTime(v.at) }}</td><td>{{ v.scope === 'customer_org' ? '组织' : v.scope === 'customer_team' ? '团队' : v.scope === 'customer_tag' ? '标签' : '成员' }}</td>
        <td>{{ v.entity_id }}</td><td>{{ status[v.status] }} {{ v.http_status }}</td><td>{{ v.attempts }}</td>
      </tr></tbody>
    </table></div>
    <p v-else class="ds-tip">暂无回执。请在网关配置签名地址和密钥，再为组织、团队或成员启用通知。</p>
  </template>
</template>
