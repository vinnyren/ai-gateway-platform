<script setup lang="ts">
import { ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'
import { api, errorText, send, unwrap, type Schemas } from '../../api/client'
import { formatTime } from '../../format'
import ActionDialog from '../../staff/ActionDialog.vue'

const props = defineProps<{ writable: boolean }>()
const state = useQuery({
  queryKey: ['downstream-connection'],
  queryFn: () => unwrap(api.GET('/api/v1/downstream/connection')),
  enabled: () => props.writable,
  retry: false
})
const connection = state.data
const form = ref<Schemas['CustomerPolicy']>()
function init() {
  const { token_id, org_alias, strict, webhook, revision } = connection.value!
  form.value = { token_id, org_alias, strict, webhook, revision, note: '' }
}
async function save(note: string) {
  await send(
    api.PUT('/api/v1/downstream/connection', {
      body: { ...form.value!, org_alias: form.value!.org_alias?.trim() || null, note }
    })
  )
  await state.refetch()
}
defineExpose({ refresh: () => props.writable && state.refetch() })
</script>
<template>
  <div class="ds-guide">
    <h2>应用接入</h2>
    <p>
      可信服务端持有一把平台令牌。应用完成用户鉴权后自行填入组织别名和全局唯一的成员
      ID，丢弃客户端传入的同名头。可另传 <code>x-litellm-customer-team-id</code> 选择成员所属团队。
    </p>
    <pre>
Authorization: Bearer ${APP_KEY}
x-litellm-customer-org-alias: acme
x-litellm-customer-member-id: acme-01</pre
    >
    <p>
      首次调用会自动登记未知组织和成员。默认团队计入组织容量。未携带客户头的请求仍走原令牌计费。下游身份无法授予门户、员工或内部团队权限。
    </p>
    <SAlert v-if="state.error.value" color="destructive" :description="errorText(state.error.value)" />
    <template v-if="connection && writable">
      <div class="ds-toolbar">
        <h2>信任范围与预算通知</h2>
        <ActionDialog label="接入设置" :action="save" @open="init">
          <div v-if="form" class="ds-form">
            <label
              >可信应用令牌<select v-model="form.token_id" @change="form.org_alias = null">
                <option :value="null">关闭客户头接入</option>
                <option v-for="t in connection.tokens" :key="t.id" :value="t.id">
                  {{ t.alias }} · {{ t.id }}
                </option>
              </select></label
            >
            <label v-if="form.token_id"
              >限定组织别名<input v-model="form.org_alias" placeholder="留空允许所有组织及新客户"
            /></label>
            <label class="ds-check"
              ><input type="checkbox" v-model="form.strict" />无法完整登记时拒绝推理</label
            >
            <small v-if="!form.strict">容量不足时，未登记层级可能不计费且无法执行预算限制。</small>
            <label class="ds-check"
              ><input
                type="checkbox"
                v-model="form.webhook"
                :disabled="!connection.signer_online && !connection.webhook"
              />发送预算预警和超限 Webhook</label
            >
            <small>仅信任自行核验用户身份的服务端应用。替换令牌后，原令牌立即失去客户头使用权。</small>
          </div>
        </ActionDialog>
      </div>
      <p>
        应用令牌
        <strong>{{
          connection.token_id
            ? connection.tokens.find((t) => t.id === connection!.token_id)?.alias || '已失效，请重新绑定'
            : '未绑定'
        }}</strong>
        · 组织范围 {{ connection.token_id ? connection.org_alias || '全部' : '—' }} · 容量不足时{{
          connection.strict ? '拒绝推理' : '按已登记层级计费'
        }}
      </p>
      <p>
        预算 Webhook {{ connection.webhook ? '已启用' : '已关闭' }} ·
        {{
          connection.signer_online
            ? '检测到在线签名服务'
            : '未检测到在线签名服务，请在网关部署 HTTPS 地址和签名密钥'
        }}
      </p>
      <div class="ds-scroll">
        <table>
          <thead>
            <tr>
              <th>最近投递时间</th>
              <th>对象</th>
              <th>事件</th>
              <th>结果</th>
              <th>尝试次数</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in connection.deliveries" :key="d.at">
              <td>{{ formatTime(d.at) }}</td>
              <td>{{ d.entity_id }}</td>
              <td>{{ d.event === 'budget_crossed' ? '达到预算' : '预算预警' }}</td>
              <td>
                {{ { delivered: '成功', failed: '失败', unconfigured: '未配置' }[d.status] }}
                {{ d.http_status }}
              </td>
              <td>{{ d.attempts }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!connection.deliveries.length" class="ds-empty">暂无预算通知投递记录。</p>
    </template>
  </div>
</template>
