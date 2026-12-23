<script setup lang="ts">
import { verification } from './verification'
import { computed, nextTick, onMounted, onUnmounted, ref, watchEffect } from 'vue'
import { useCommands } from './useCommands'
import { vReadableTables } from './readableTables'
import PageHelp from './PageHelp.vue'
import WorkspaceNav from './WorkspaceNav.vue'
import NavLink from './NavLink.vue'
import { RouterView, useRoute, useRouter } from 'vue-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/vue-query'

import { api, errorText, unwrap } from './api/client'
import { login, session } from './auth'
import { useNotifications } from './composables/notifications'
import { useOrg } from './composables/org'
import { useMenus } from './staff/perms'
import { site } from './site'
import { groupMenus } from './workspace'
import { statusLabel } from './format'

const route = useRoute()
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
const showBudget = computed(() => groups.value.some(group=>group.items.some(item=>item.path==='/admin/approvals')) &&
  ['/admin/approvals','/admin/departments'].includes(route.path))
const budgetInbox=useQuery({
  queryKey:['approvals','budget-inbox',computed(()=>me.data.value?.subject)],
  enabled:showBudget,
  queryFn:()=>unwrap(api.GET('/api/v1/budget-inbox')),
  refetchInterval:4000,
  retry:false
})
const budgetUpdate=computed(()=>showBudget.value && !budgetInbox.isError.value ? budgetInbox.data.value : undefined)
const matches = computed(() => groupMenus(menus.data.value ?? [], search.value))
const labels = computed(() => new Map(groups.value.flatMap(g => g.items.map(i => [i.path, i.label] as const))))
const paths = computed(() => new Set(labels.value.keys()))
const commands=useCommands(search,paths,orgId)
const searchBox = ref<HTMLInputElement>()
const navigation = ref<InstanceType<typeof WorkspaceNav>>()
const shortcut = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘ K' : 'Ctrl K'
async function focusSearch(event: KeyboardEvent) {
  if (!event.repeat && (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k' && searchBox.value) {
    if (event.defaultPrevented || event.isComposing || document.querySelector('[aria-modal=true], dialog[open]')) return
    event.preventDefault()
    navigation.value?.openSearch()
    await nextTick()
    searchBox.value?.select()
  }
}
function jump() {
  const first = matches.value[0]?.items[0]
  if (!first && commands.value[0]) {
    const {path,query}=commands.value[0]
    void router.push({path,query})
    navigation.value?.close()
  } else if (first && search.value) {
    void router.push(first.path)
    navigation.value?.close()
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

  <section v-else-if="!session.user" id="workspace-content" class="access" data-own aria-labelledby="access-title" tabindex="-1">
    <div class="wrap">
      <div class="access-lead">
        <h1 id="access-title">登录管理工作台</h1>
        <p>登录后按角色显示可用功能。员工账号需完成 2 步验证。</p>
      </div>
      <div id="workspace-access" class="access-actions" data-signature data-own>
        <section id="staff-access" aria-labelledby="staff-label">
          <strong id="staff-label">内部员工</strong>
          <p>使用员工身份进入运营、审批或审计工作区。</p>
          <SButton @click="login('staff', route.fullPath)">员工登录</SButton>
        </section>
        <section id="client-access" aria-labelledby="client-label" v-if="site.customerLogin">
          <strong id="client-label">客户与开发者</strong>
          <p>使用组织账号接入模型，管理令牌和核对用量。</p>
          <SButton variant="outline" @click="login('customer', route.fullPath)">登录 / 注册</SButton>
        </section>
        <div v-if="site.recoveryLogin">
          <strong>身份服务故障</strong>
          <p>仅供获批的应急人员使用，需由另一人复核。</p>
          <SButton variant="outline" @click="login('recovery', route.fullPath)">双人应急登录</SButton>
        </div>
      </div>
      <section id="access-help" aria-labelledby="help-label">
        <strong id="help-label">找不到工作区？</strong>
        <p>核对登录身份和所属组织。若账号尚未获得授权，请联系管理员。</p>
      </section>
      <div class="access-progress" aria-hidden="true"></div>
    </div>
  </section>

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
    <a class="workspace-skip" href="#workspace-content">跳至工作区</a>
    <WorkspaceNav ref="navigation" title="管理工作台" @reset="search = ''">
      <div v-if="customer" class="org-name">{{ org.data.value?.name ?? '…' }}</div>
      <div class="nav-search">
        <input ref="searchBox" v-model.trim="search" @keydown.enter="!$event.isComposing && jump()" type="search" aria-label="搜索菜单" placeholder="搜索菜单或编号" title="搜索菜单、模型、令牌或功能编号" aria-keyshortcuts="Control+k Meta+k" />
        <kbd v-if="!search">{{ shortcut }}</kbd>
      </div>
      <div class="nav-items">
        <RouterLink v-for="r in commands" :key="r.path+r.label+Object.values(r.query)" :to="{path:r.path,query:r.query}" class="flex gap-2 rounded-md px-2 py-2 text-sm hover:bg-muted" @click="navigation?.close()">
          <span class="text-muted-foreground shrink-0">{{r.kind}}</span><span class="truncate">{{r.label}}</span>
        </RouterLink>
        <p v-if="!matches.length && !commands.length" class="nav-section">未找到匹配的功能</p>
        <template v-for="group in matches" :key="group.key">
          <div v-if="group.heading" class="nav-section">{{ group.heading }}</div>
          <NavLink v-for="item in group.items" :key="item.key" :to="item.path" :label="item.label" @click="navigation?.close()">
            <STag v-if="item.path==='/admin/approvals' && budgetUpdate?.pending" size="sm" variant="soft" color="warning"
              class="ml-auto" :content="String(budgetUpdate.pending)" :aria-label="budgetUpdate.pending+' 项预算待办'" />
            <STag v-if="item.key === 'my.notifications' && unread" size="sm" variant="solid" color="destructive"
              class="ml-auto" :content="unread > 99 ? '99+' : String(unread)" :aria-label="`${unread} 条未读`" />
          </NavLink>
        </template>
      </div>
    </WorkspaceNav>
    <div id="workspace-content" v-readable-tables class="workspace-body" tabindex="-1">
      <SAlert
        v-if="org.data.value && NOTICES[org.data.value.status]"
        :color="org.data.value.status === 'pending' ? 'info' : 'warning'"
        :title="statusLabel(org.data.value.status)"
        :description="NOTICES[org.data.value.status]"
      />
      <PageHelp v-if="allowed" :key="route.fullPath" :path="route.path" :menus="labels" />
      <p v-if="allowed && budgetUpdate?.rejected_id" role="status" class="my-2 rounded border p-3 text-sm break-words">
        近 24 小时内最近驳回的预算申请 · {{budgetUpdate.rejected_id.slice(-8)}} · {{budgetUpdate.rejected_note}}
      </p>
      <RouterView v-if="allowed" />
      <SEmpty v-else-if="route.path !== '/admin'" title="没有访问此页面的权限" description="请选择菜单中的其他功能，或联系管理员。" />
    </div>
  </div>
</template>
