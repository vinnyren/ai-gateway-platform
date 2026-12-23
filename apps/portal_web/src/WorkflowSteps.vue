<script setup lang="ts">
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'
import { relatedWorkflows } from './workflows'

const props = defineProps<{ menus: ReadonlyMap<string, string>; experiments: boolean }>()
const route = useRoute()
const available = computed(() => relatedWorkflows(route.path, props.experiments))
// Staff permissions can arrive after the route when a bookmark is opened directly.
const choice = ref(typeof route.query.flow === 'string' ? route.query.flow : '')
const selected = computed({
  get: () => available.value.find((w) => w.id === choice.value)?.id ?? '',
  set: (id: string) => {
    choice.value = id
  }
})
const current = computed(() => available.value.find((w) => w.id === selected.value))
</script>

<template>
  <div v-if="available.length" class="workflow" data-guide-ready>
    <label>
      <strong>按流程操作</strong>
      <select v-model="selected" aria-label="选择业务流程">
        <option value="">选择与本页相关的流程</option>
        <option v-for="w in available" :key="w.id" :value="w.id">{{ w.id }}　{{ w.name }}</option>
      </select>
    </label>
    <template v-if="current">
      <ol :aria-label="current.name">
        <li v-for="([role, page, action, handoff], index) in current.steps" :key="index">
          <div class="step">
            <span class="owner">{{ role }}</span>
            <template v-if="menus.has('/admin/' + page)">
              <span>{{ action }}</span>
              <span v-if="route.path === '/admin/' + page" class="here">本页</span>
              <RouterLink v-else :to="{ path: '/admin/' + page, query: { flow: current.id } }">
                {{ menus.get('/admin/' + page) }}
              </RouterLink>
            </template>
            <span v-else class="handoff">交接事项 · {{ handoff }}。</span>
          </div>
        </li>
      </ol>
      <p>{{ current.note }}</p>
    </template>
  </div>
  <span v-else hidden data-guide-ready />
</template>

<style scoped>
.workflow {
  grid-column: 1/-1;
  min-width: 0;
  overflow-wrap: anywhere;
}
label {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 16px;
}
strong,
.owner {
  color: hsl(var(--foreground));
  font-weight: 600;
}
select {
  width: min(100%, 24rem);
  min-width: 0;
  color: hsl(var(--foreground));
  padding: 7px 10px;
  border: 1px solid hsl(var(--input));
  border-radius: 6px;
  background: hsl(var(--card));
}
ol {
  list-style: decimal;
  padding-left: 20px;
  margin: 12px 0;
}
li {
  padding: 8px 0;
  border-bottom: 1px solid hsl(var(--border));
}
.step {
  display: grid;
  grid-template-columns: minmax(9em, 16%) minmax(0, 1fr) 8em;
  align-items: baseline;
  gap: 6px 16px;
}
li::marker,
.here,
a {
  color: var(--ink);
  font-weight: 600;
}
.handoff {
  grid-column: 2 / -1;
}
.here,
a {
  justify-self: start;
}
a {
  text-decoration: underline;
  text-underline-offset: 3px;
}
@media (max-width: 1060px) {
  .step {
    grid-template-columns: 1fr auto;
  }
  .step > span:nth-child(2) {
    grid-column: 1/-1;
  }
  .here,
  a {
    grid-column: 2;
    grid-row: 1;
  }
}
@media (max-width: 760px) {
  .step {
    gap: 4px;
  }
  .step a {
    min-height: 44px;
  }
  select {
    font-size: 16px;
  }
}
</style>
