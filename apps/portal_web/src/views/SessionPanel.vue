<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery, useMutation } from '@tanstack/vue-query'
import { api, ApiError, errorText, send, unwrap } from '../api/client'
import { login, session } from '../auth'
import { formatTime } from '../format'

const open = ref(false)
const locationPath = () => window.location.pathname + window.location.search + window.location.hash
const sessions = useQuery({
  queryKey: ['sessions', computed(() => session.realm), computed(() => session.user?.profile.sub)],
  queryFn: () => unwrap(api.GET('/api/v1/me/sessions')),
  refetchInterval: 60000, gcTime: 0, retry: false
})
const needsMfa = computed(() => {
  const e = sessions.error.value
  return session.realm === 'staff' && e instanceof ApiError && e.status === 403 && e.message.includes('多因素')
})
const alert = computed(() => sessions.data.value?.some(d => d.changed))
const change = useMutation({
  mutationFn: ({ uid, action }: { uid: string, action: 'trust' | 'untrust' | 'revoke' }) =>
    send(api.POST('/api/v1/me/sessions/{uid}/{action}', { params: { path: { uid, action } } })),
  onSuccess: () => sessions.refetch()
})
</script>

<template>
  <button v-if="needsMfa" @click="login('staff', locationPath(), true)">重新验证登录</button>
  <button @click="open = true; sessions.refetch()">设备<span v-if="alert" role="status"> · 新登录</span></button>
  <SDrawer v-model:open="open" title="会话与设备" side="right" class="w-full sm:max-w-xl" :show-confirm="false">
    <div class="flex flex-col gap-3 overflow-auto text-sm">
      <p>可信标记只在当前会话有效，地址或浏览器变化后自动撤销。远程下线从下次访问门户生效。要同时结束身份源登录，请在身份源管理端注销该会话。</p>
      <SAlert v-if="sessions.error.value || change.error.value" color="destructive" :description="errorText(sessions.error.value || change.error.value)" />
      <article v-for="d in sessions.data.value" :key="d.id" class="flex flex-col gap-2 rounded border p-3">
        <strong>{{ d.current ? '当前设备' : '其他设备' }} · {{ d.trusted ? '可信' : '未确认' }} · {{ d.peer }}</strong>
        <SAlert v-if="d.changed" color="warning" description="检测到不同的登录地址或浏览器，请核对。" />
        <p class="break-all text-xs text-muted-foreground">{{ d.device }}</p>
        <p v-if="d.current">身份域 {{ session.realm === 'staff' ? '员工' : '客户' }} · {{ d.mfa ? '已验证多因素' : '未收到多因素凭据' }}</p>
        <p>最近活动 {{ formatTime(d.last_seen) }}</p>
        <p>访问令牌到期 {{ formatTime(d.expires_at) }}</p>
        <p v-if="!d.stable" class="text-xs text-muted-foreground">身份源未提供会话 ID，只能管理本次访问令牌。请在身份源退出其他登录。</p>
        <div class="flex gap-2">
          <SButton v-if="d.current && !d.trusted" size="sm" variant="outline" :disabled="change.isPending.value"
            @click="change.mutate({ uid: d.id, action: 'trust' })">信任当前设备</SButton>
          <SButton v-if="d.trusted" size="sm" variant="outline" :disabled="change.isPending.value"
            @click="change.mutate({ uid: d.id, action: 'untrust' })">撤销信任</SButton>
          <SPopconfirm v-if="!d.current" title="将该会话从门户下线？" confirm-text="确认下线"
            @confirm="change.mutate({ uid: d.id, action: 'revoke' })">
            <template #trigger><SButton size="sm" variant="outline" color="destructive">远程下线</SButton></template>
          </SPopconfirm>
        </div>
      </article>
    </div>
  </SDrawer>
</template>
