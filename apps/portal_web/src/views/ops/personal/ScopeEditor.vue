<script setup lang="ts">
import { computed, ref } from 'vue'
import { usePlans } from './usePlans'
import { send } from './api'
const { config, state, manage, invoke, mutate, busy, error } = usePlans()
const visible = ref(false)
const project = ref('')
const name = ref('')
const models = ref<string[]>([])
const mine = computed(() => Object.entries(config.value?.channels ?? {}).filter(([, c]) => c.mine))
function show() {
  const scope = state.value?.scope
  project.value = scope?.projects.find((p) => p.name === scope.project)?.id ?? scope?.projects[0]?.id ?? ''
  name.value = ''
  models.value = mine.value
    .map(([key]) => 'exp/' + key)
    .filter((id) => state.value?.scope.models.includes(id))
  visible.value = true
}
async function submit() {
  if (
    await mutate(() =>
      send('/personal-plans/scope', 'PUT', {
        name: name.value,
        project_id: project.value,
        models: models.value
      })
    )
  )
    visible.value = false
}
</script>
<template>
  <div v-if="state && manage && invoke" class="flex items-center gap-3 flex-wrap text-sm">
    <SButton size="sm" variant="outline" @click="show">配置使用范围</SButton>
    <span v-if="state.ready">已授权 {{ state.scope.models.length }} 个模型 · 仅本机</span>
    <span v-else>先确认员工归属、部门实验权限及项目，再选择模型。</span>
    <RouterLink class="text-primary" to="/admin/channels">渠道与试调 ↗</RouterLink>
  </div>
  <SDialog v-if="state" :open="visible" title="配置使用范围" @update:open="(v: boolean) => (visible = v)">
    <form class="personal-fields" @submit.prevent="submit">
      <p>
        仅为当前员工签发本机测试令牌，并绑定至 Playground。重新签发将吊销原 Playground
        令牌，历史明细保留。可在部门管理中查看和吊销。
      </p>
      <p v-if="!state.scope.department || !state.scope.experiment || !state.scope.projects.length">
        请在
        <RouterLink class="text-primary" to="/admin/departments">部门管理</RouterLink>
        将本人添加为员工，开通实验渠道并新建项目。
      </p>
      <template v-else>
        <b>{{ state.scope.name }} · {{ state.scope.employee }}</b>
        <label
          >成本归属项目<select required v-model="project">
            <option v-for="p in state.scope.projects" :key="p.id" :value="p.id">{{ p.name }}</option>
          </select></label
        >
        <label
          >令牌名称<input required maxlength="80" v-model.trim="name" placeholder="用于部门报表与审计"
        /></label>
        <fieldset class="grid gap-2">
          <legend class="pb-2">允许使用的模型</legend>
          <p v-if="!mine.length">请先在渠道中添加本人模型。</p>
          <label class="check" v-for="[alias, c] in mine" :key="c.id"
            ><input type="checkbox" v-model="models" :value="'exp/' + alias" />{{
              config?.models[alias].model
            }}
            · exp/{{ alias }}</label
          >
        </fieldset>
        <p v-if="error" role="alert">{{ error }}</p>
        <SButton type="submit" :loading="busy" :disabled="!models.length">签发并绑定</SButton>
      </template>
    </form>
  </SDialog>
</template>
<style scoped src="./fields.css"></style>
