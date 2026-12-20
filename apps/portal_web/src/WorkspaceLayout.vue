<script setup lang="ts">
import { defineAsyncComponent } from 'vue'
import { verification } from './verification'
import { computed, onMounted, onUnmounted, ref, watchEffect } from 'vue'
import { useCommands } from './useCommands'
import PageHelp from './PageHelp.vue'
import WorkspaceNav from './WorkspaceNav.vue'
import NavLink from './NavLink.vue'
import { RouterView, useRoute, useRouter } from 'vue-router'
import { useMutation, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from './api/client'
import { login, session } from './auth'
import { useNotifications } from './composables/notifications'
import { useOrg } from './composables/org'
import { useMenus } from './staff/perms'
import { site } from './site'
import { groupMenus } from './workspace'
import { statusLabel } from './format'

const InternalLab = defineAsyncComponent(() => import('./views/ops/live/InternalLab.vue'))
const route = useRoute()
const personal = computed(() => site.liveLab && site.internalControl && session.realm === 'staff' &&
  session.user?.profile.sub === '3f17273a-8bf5-5a83-9228-8557eb20d57c')
const labPages = ['/admin/channels', '/admin/catalog', '/admin/routing', '/admin/runtime']
const internal = computed(() => personal.value && labPages.includes(route.path) && route.query.lab === '1')
const queryClient = useQueryClient()
const { me, org, orgId } = useOrg()
const { list: notifications } = useNotifications(orgId)
const unread = computed(() => notifications.data.value?.unread ?? 0)

const NOTICES: Record<string, string> = {
  pending: '组织尚未开户：完成实名认证后，由平台运营开户，开户后才能签发令牌。',
  frozen: '组织因内容安全违规被冻结，全部调用已暂停，请联系平台运营复核。',
  overdue_suspended: '月结账单逾期未结清，授信额度已暂停，仅可使用余额。结清后自动恢复。',
  closed: '组织已关闭。'
}

const router = useRouter()
const menus = useMenus()
const search = ref('')
const groups = computed(() => groupMenus(menus.data.value ?? []))
const matches = computed(() => groupMenus(menus.data.value ?? [], search.value))
const paths=computed(()=>new Set(groups.value.flatMap(g=>g.items.map(i=>i.path))))
const commands=useCommands(search,paths,orgId)
const searchBox = ref<HTMLInputElement>()
function focusSearch(event: KeyboardEvent) {
  if (!event.repeat && (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && searchBox.value?.offsetWidth) {
    event.preventDefault()
    searchBox.value.select()
  }
}
function jump() {
  const first = matches.value[0]?.items[0]
  if (!first && commands.value[0]) {
    const {path,query}=commands.value[0]
    void router.push({path,query})
    search.value=''
  } else if (first && search.value) {
    void router.push(first.path)
    search.value = ''
  }
}
onMounted(() => window.addEventListener('keydown', focusSearch))
onUnmounted(() => window.removeEventListener('keydown', focusSearch))
const customer = computed(() => session.realm === 'customer')
const allowed = computed(() => groups.value.some(group => group.items.some(item => item.path === route.path)))
watchEffect(() => {
  const first = groups.value[0]?.items[0]?.path
  if (route.path.replace(/\/$/, '') === '/admin' && first && !menus.isFetching.value) void router.replace(first)
})

const copied = ref('')
async function copySubject() {
  try {
    await navigator.clipboard.writeText(me.data.value!.subject)
    copied.value = '账号 ID 已复制'
  } catch {
    copied.value = '请手动选中账号 ID 复制'
  }
}
const orgName = ref('')
const displayName = ref('')
const signup = useMutation({
  mutationFn: async () =>
    unwrap(
      api.POST('/api/v1/customer-orgs', {
        headers: await verification('signup'),
        body: { org_name: orgName.value.trim(), display_name: displayName.value.trim() }
      })
    ),
  onSuccess: () => Promise.all([
    queryClient.invalidateQueries({ queryKey: ['me'] }),
    queryClient.invalidateQueries({ queryKey: ['console-menus'] })
  ])
})
</script>

<template>
  <div v-if="!session.ready" class="flex justify-center py-16"><SSpinner /></div>

  <SCard
    v-else-if="!session.user"
    class="login-panel mx-auto mt-16 max-w-md"
    title="登录管理工作台"
    description="登录后将按账号角色展示可用功能。员工账号需完成两步验证。"
  >
    <div class="flex flex-wrap gap-3">
      <SButton @click="login('staff', route.fullPath)">员工登录</SButton>
      <SButton v-if="site.recoveryLogin" variant="outline" @click="login('recovery', route.fullPath)">双人应急登录</SButton>
      <SButton v-if="site.customerLogin" variant="outline" @click="login('customer', route.fullPath)">登录 / 注册</SButton>
    </div>
    <p v-if="site.customerLogin" class="mt-3 text-sm text-muted-foreground">客户请使用「登录 / 注册」管理令牌、查看用量与账单。</p>
  </SCard>

  <div v-else-if="me.isPending.value" class="flex justify-center py-16"><SSpinner /></div>
  <SAlert v-else-if="me.isError.value" color="destructive" :description="errorText(me.error.value)" />

  <SCard
    v-else-if="customer && !me.data.value?.member"
    class="login-panel mx-auto mt-16 max-w-md"
    title="注册客户组织"
    description="你将成为该组织的管理员。注册后需完成实名认证，由平台开户后即可使用。"
  >
    <div class="mb-5 grid gap-2 rounded-lg bg-muted p-3 text-sm">
      <strong>加入已有组织</strong>
      <span>将账号 ID 发给组织管理员，添加成员后刷新本页。</span>
      <code class="break-all">{{ me.data.value?.subject }}</code>
      <SButton size="sm" variant="outline" @click="copySubject">复制账号 ID</SButton>
      <span role="status">{{ copied }}</span>
    </div>
    <form class="flex flex-col gap-3" @submit.prevent="signup.mutate()">
      <label class="flex flex-col gap-1 text-sm">
        组织名称（与实名主体一致）
        <SInput v-model="orgName" required :maxlength="200" />
      </label>
      <label class="flex flex-col gap-1 text-sm">
        你的称呼
        <SInput v-model="displayName" required :maxlength="100" />
      </label>
      <SAlert v-if="signup.isError.value" color="destructive" :description="errorText(signup.error.value)" />
      <SButton type="submit" :loading="signup.isPending.value" :disabled="!orgName.trim() || !displayName.trim()">
        注册
      </SButton>
    </form>
  </SCard>

  <SAlert v-else-if="me.data.value?.account_disabled" color="destructive" title="账号已停用"
    description="你的后台账号已被管理员停用，所有后台权限已收回。如有疑问请联系系统管理员。" />
  <div v-else-if="menus.isPending.value" class="flex justify-center py-16"><SSpinner /></div>
  <SAlert v-else-if="menus.isError.value" color="destructive" :description="errorText(menus.error.value)" />
  <SEmpty v-else-if="!groups.length" class="py-16" title="你还没有管理工作台的任何权限" description="请联系系统管理员为你分配角色。" />
  <div v-else class="workspace">
    <WorkspaceNav title="管理工作台">
      <div v-if="customer" class="org-name">{{ org.data.value?.name ?? '…' }}</div>
      <div class="nav-search">
        <input ref="searchBox" v-model.trim="search" @keydown.enter="!$event.isComposing && jump()" type="search" aria-label="搜索菜单" placeholder="菜单、模型、令牌或功能编号" @keydown.esc="search = ''" />
        <kbd v-if="!search">⌘ K</kbd>
      </div>
      <RouterLink v-for="r in commands" :key="r.path+r.label+Object.values(r.query)" :to="{path:r.path,query:r.query}" class="flex gap-2 rounded-md px-2 py-2 text-sm hover:bg-muted" @click="search=''">
        <span class="text-muted-foreground shrink-0">{{r.kind}}</span><span class="truncate">{{r.label}}</span>
      </RouterLink>
      <p v-if="!matches.length && !commands.length" class="nav-section">未找到匹配的功能</p>
      <NavLink v-if="personal && !search" to="/admin/runtime?lab=1" label="内部 Playground" />
      <template v-for="group in matches" :key="group.key">
        <div v-if="group.heading" class="nav-section">{{ group.heading }}</div>
        <NavLink v-for="item in group.items" :key="item.key" :to="item.path" :label="item.label" @click="search = ''">
          <STag v-if="item.key === 'my.notifications' && unread" size="sm" variant="solid" color="destructive"
            class="ml-auto" :content="unread > 99 ? '99+' : String(unread)" :aria-label="`${unread} 条未读`" />
        </NavLink>
      </template>
    </WorkspaceNav>
    <div class="workspace-body">
      <SAlert
        v-if="org.data.value && NOTICES[org.data.value.status]"
        :color="org.data.value.status === 'pending' ? 'info' : 'warning'"
        :title="statusLabel(org.data.value.status)"
        :description="NOTICES[org.data.value.status]"
      />
      <InternalLab v-if="allowed && internal" />
      <template v-else-if="allowed">
        <RouterLink v-if="personal && labPages.includes(route.path)" class="personal-entry" :to="route.path + '?lab=1'">
          个人套餐 · 内部实测　进入{{ ({channels:'渠道配置',catalog:'模型上架',routing:'路由设置',runtime:'Playground'} as Record<string,string>)[route.path.slice(7)] }} →
        </RouterLink>
        <PageHelp :key="route.fullPath" :path="route.path"/>
        <RouterView />
      </template>
      <SEmpty v-else-if="route.path !== '/admin'" title="没有访问此页面的权限" description="请选择菜单中的其他功能，或联系管理员。" />
    </div>
  </div>
</template>
