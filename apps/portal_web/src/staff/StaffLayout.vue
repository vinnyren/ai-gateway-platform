<script setup lang="ts">
/** 运营后台与内控后台共用的外壳：员工登录、按功能点下发的侧边菜单（ADR-0022）。 */
import { computed, watchEffect } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'

import { errorText } from '../api/client'
import type { Schemas } from '../api/client'
import { login, session } from '../auth'
import { useMenus, useStaff } from './perms'

const props = defineProps<{ console: 'ops' | 'control'; title: string }>()

type Node = Schemas['MenuNodeOut']

const route = useRoute()
const router = useRouter()
const { me } = useStaff()
const menus = useMenus()

const root = computed<Node | undefined>(() => menus.data.value?.find(m => m.key === props.console))
const groups = computed(() =>
  (root.value?.children ?? []).map(n => ({
    key: n.key,
    label: n.label,
    items: n.children?.length ? n.children : [n]
  }))
)
const first = computed(() => groups.value[0]?.items[0]?.path ?? null)

// 进入后台根路径时跳到第一个有权限的菜单
watchEffect(() => {
  if (route.path === `/${props.console}` && first.value) void router.replace(first.value)
})
</script>

<template>
  <div v-if="!session.ready" class="flex justify-center py-16"><SSpinner /></div>

  <SCard
    v-else-if="!session.user"
    class="mx-auto mt-16 max-w-md"
    :title="title"
    description="员工账号登录（需两步验证）。"
  >
    <SButton @click="login('staff', route.fullPath)">员工登录</SButton>
  </SCard>

  <SAlert
    v-else-if="session.realm !== 'staff'"
    color="warning"
    title="当前登录的是客户账号"
    :description="`${title}只对员工账号开放，请退出后用员工账号登录。`"
  />

  <div v-else-if="me.isPending.value || menus.isPending.value" class="flex justify-center py-16"><SSpinner /></div>
  <SAlert v-else-if="me.isError.value" color="destructive" :description="errorText(me.error.value)" />
  <SAlert v-else-if="menus.isError.value" color="destructive" :description="errorText(menus.error.value)" />

  <SAlert
    v-else-if="me.data.value?.account_disabled"
    color="destructive"
    title="账号已停用"
    description="你的后台账号已被管理员停用，所有后台权限已收回。如有疑问请联系系统管理员。"
  />

  <SEmpty
    v-else-if="groups.length === 0"
    class="py-16"
    :title="`你还没有${title}的任何权限`"
    description="请联系系统管理员为你分配角色。"
  />

  <div v-else class="flex gap-6">
    <nav class="flex w-44 shrink-0 flex-col gap-1" :aria-label="title">
      <template v-for="g in groups" :key="g.key">
        <div v-if="g.items.length > 1 || g.items[0]?.key !== g.key" class="px-3 pt-3 pb-1 text-xs font-medium text-muted-foreground">
          {{ g.label }}
        </div>
        <SButton
          v-for="item in g.items"
          :key="item.key"
          :as="RouterLink"
          :to="item.path ?? '/'"
          variant="ghost"
          class="justify-start"
          active-class="bg-primary/10"
        >
          {{ item.label }}
        </SButton>
      </template>
    </nav>
    <div class="flex min-w-0 flex-1 flex-col gap-4">
      <RouterView v-if="groups.some(g => g.items.some(item => item.path === route.path))" />
      <SEmpty v-else-if="route.path !== '/' + props.console" title="没有访问此页面的权限" description="请选择左侧菜单中的其他功能，或联系管理员。" />
    </div>
  </div>
</template>
