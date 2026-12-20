<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { useStaff } from '../../../staff/perms'
import { usePlans } from './usePlans'
import { send, type Connection } from './api'
import ModelCreate from './ModelCreate.vue'

const { config, manage, busy, mutate, error, state } = usePlans()
const { can } = useStaff()
const writable = computed(() => manage.value && can('channel:manage_experiment') && can('channel:manage'))
const form = reactive({ name: '', endpoint: '', secret: '', expires: '' })
const editing = ref<Connection>()
const opened = ref(false)
const result = ref('')
function show(c?: Connection) {
  editing.value = c
  Object.assign(form, {
    name: c?.name ?? '',
    endpoint: c?.endpoint ?? '',
    secret: '',
    expires: c?.expires?.slice(0, 10) ?? ''
  })
  opened.value = true
  result.value = ''
}
function close() {
  form.secret = ''
  opened.value = false
}
async function submit() {
  const c = editing.value
  const secret = form.secret.trim()
  form.secret = ''
  const expires_at = form.expires ? new Date(form.expires + 'T23:59:59+08:00').toISOString() : null
  const url = '/model-releases/connections'
  if (
    await mutate(() =>
      c
        ? send(
            url + '/' + c.id,
            'PUT',
            { revision: c.revision, secret, expires_at },
            { 'X-Config-Revision': String(config.value!.revision) }
          )
        : send(url, 'POST', { name: form.name.trim(), personal_endpoint: form.endpoint, secret, expires_at })
    )
  ) {
    close()
    result.value = c
      ? '密钥已更新。请逐个试调该连接的模型，确认版本后才可调用。'
      : '已创建渠道连接。可在下方添加模型。'
  }
}
</script>
<template>
  <section class="work-panel p-4 grid gap-3 text-sm min-w-0" aria-label="内部渠道连接">
    <div class="flex flex-wrap items-center gap-3">
      <h2 class="font-semibold">内部渠道连接</h2>
      <STag size="sm" variant="soft" content="个人套餐" />
      <SButton v-if="writable" class="ml-auto" size="sm" @click="show()">新增个人渠道</SButton>
    </div>
    <p class="text-muted-foreground">
      每个供应商连接只需录入一次密钥。添加模型后，配置采购成本和使用范围，再到下方真实试调并上架。试调消耗本人额度。
    </p>
    <div v-for="c in config?.connections" :key="c.id" class="flex flex-wrap gap-3 items-center border-t pt-3">
      <div class="grow min-w-0">
        <b>{{ c.name }}</b> · 已加密 v{{ c.revision }} ·
        {{ c.expires ? new Date(c.expires).toLocaleDateString() + ' 到期' : '未设到期日' }}
        <p class="text-muted-foreground break-all text-xs mt-1">{{ c.endpoint }}</p>
      </div>
      <span
        >{{
          Object.values(config?.channels ?? {}).filter((x) => x.connectionId === c.id).length
        }}
        个模型</span
      >
      <template v-if="writable && c.mine">
        <SButton size="sm" variant="ghost" @click="show(c)">轮换密钥</SButton>
        <ModelCreate v-if="can('catalog:manage')" :connection="c.id" />
      </template>
    </div>
    <div v-if="config?.connections.length" class="flex flex-wrap gap-4 text-primary">
      <RouterLink to="/admin/price-books">配置采购成本 ↗</RouterLink>
      <RouterLink to="/admin/gateway">配置使用范围 ↗</RouterLink>
      <RouterLink to="/admin/catalog">模型上架 ↗</RouterLink>
    </div>
    <p v-if="state && config?.connections.length && !state.ready" class="text-muted-foreground">
      当前没有可用的本人测试令牌。请在 Playground 配置使用范围。
    </p>
    <p v-if="result" role="status">{{ result }}</p>
    <SDialog
      :open="opened"
      :title="editing ? '轮换密钥' : '新增个人渠道'"
      @update:open="
        (v: boolean) => {
          if (!v) close()
        }
      "
    >
      <form class="personal-fields" @submit.prevent="submit" autocomplete="off">
        <p>仅限内部员工本人编程使用。OpenAI 兼容协议，禁止向客户或公共路由转发。</p>
        <label
          >连接名称<input
            required
            v-model.trim="form.name"
            :disabled="!!editing"
            maxlength="64"
            placeholder="供应商或套餐名称"
        /></label>
        <label
          >套餐端点<input
            type="url"
            required
            maxlength="500"
            v-model.trim="form.endpoint"
            :disabled="!!editing"
            placeholder="https://api.example.com/v1"
        /></label>
        <p>请核对供应商的公网 HTTPS 地址，不含 /chat/completions。保存后端点锁定，更换地址请新建连接。</p>
        <label
          >API 密钥<input
            required
            type="password"
            autocomplete="new-password"
            v-model="form.secret"
            maxlength="4096"
            placeholder="加密保存，仅可替换"
        /></label>
        <label>到期日（可选）<input type="date" v-model="form.expires" /></label>
        <p v-if="editing">密钥更新后，所有关联模型都需要重新试调。</p>
        <p v-if="error" role="alert">{{ error }}</p>
        <SButton type="submit" :loading="busy">{{ editing ? '保存新密钥' : '创建连接' }}</SButton>
      </form>
    </SDialog>
  </section>
</template>
<style scoped src="./fields.css"></style>
