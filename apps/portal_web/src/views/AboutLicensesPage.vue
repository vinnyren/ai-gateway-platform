<script setup lang="ts">
import { computed, ref } from 'vue'
import { useQuery } from '@tanstack/vue-query'

import { filterComponents } from '../licenses'
import type { LicenseNotices } from '../licenses'

// 第三方许可声明（方案 §9）：tools/license_gate/notices.py 在构建前生成的静态文件，CI 校验与依赖一致
const notices = useQuery({
  queryKey: ['third-party-licenses'],
  queryFn: async (): Promise<LicenseNotices> => {
    const res = await fetch('/third-party-licenses.json')
    if (!res.ok) throw new Error(`加载失败（${res.status}）`)
    return (await res.json()) as LicenseNotices
  },
  staleTime: Infinity
})

const keyword = ref('')
const ecosystem = ref('all')

const components = computed(() =>
  filterComponents(notices.data.value?.components ?? [], keyword.value, ecosystem.value)
)
</script>

<template>
  <div class="license-page mx-auto max-w-4xl flex flex-col gap-4">
    <div>
      <h1 class="text-xl font-semibold">第三方许可声明</h1>
      <p class="mt-1 text-sm text-muted-foreground">
        本服务使用了下列开源软件。按各自许可证的要求，在此列出名称、版本、许可证与随包提供的许可证原文。
      </p>
    </div>
    <div v-if="notices.isPending.value" class="flex justify-center py-16"><SSpinner /></div>
    <SAlert v-else-if="notices.isError.value" color="destructive" :description="String(notices.error.value)" />
    <template v-else-if="notices.data.value">
      <div class="flex flex-wrap gap-2">
        <SInput v-model="keyword" placeholder="搜索名称或许可证" class="w-72" aria-label="搜索名称或许可证" clearable />
        <SSelect
          v-model="ecosystem"
          :items="[
            { label: '全部来源', value: 'all' },
            { label: '服务端（Python）', value: 'PyPI' },
            { label: '前端（npm）', value: 'npm' }
          ]"
          class="w-44"
          aria-label="来源"
        />
        <span class="self-center text-sm text-muted-foreground">共 {{ components.length }} 个组件</span>
      </div>
      <ul class="divide-y rounded-md border">
        <li v-for="c in components" :key="`${c.ecosystem}/${c.name}@${c.version}`">
          <details class="group">
            <summary class="flex flex-wrap cursor-pointer items-center gap-2 px-4 py-2 hover:bg-muted/50">
              <span class="font-medium">{{ c.name }}</span>
              <span class="text-sm text-muted-foreground">{{ c.version }}</span>
              <span class="flex-1" />
              <STag size="sm" variant="soft" :content="c.license.length > 80 ? '查看许可原文' : c.license || '未声明'" />
            </summary>
            <div class="px-4 pb-4">
              <p v-if="c.license.length > 80 && c.texts.length" class="text-xs whitespace-pre-wrap">{{ c.license }}</p>
              <pre
                v-for="id in c.texts"
                :key="id"
                class="mt-2 max-h-80 overflow-auto whitespace-pre-wrap rounded bg-muted p-3 text-xs"
              >{{ notices.data.value.texts[id] }}</pre>
              <p v-if="!c.texts.length" class="mt-2 text-sm text-muted-foreground">
                该组件未随包提供许可证文件，许可证为 {{ c.license || '未声明' }}。
              </p>
            </div>
          </details>
        </li>
      </ul>
      <section v-if="notices.data.value.images.length">
        <h2 class="mt-4 text-base font-semibold">部署使用的第三方容器镜像</h2>
        <p class="mt-1 text-sm text-muted-foreground">镜像内各组件的许可证原文随镜像提供。</p>
        <ul class="mt-2 divide-y rounded-md border">
          <li v-for="i in notices.data.value.images" :key="i.name" class="flex items-center px-4 py-2">
            <span class="flex-1 font-medium">{{ i.name }}</span>
            <STag size="sm" variant="soft" :content="i.license" />
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>
