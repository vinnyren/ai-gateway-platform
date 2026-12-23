<script setup lang="ts">
import type { Schemas } from '../../api/client'
import { formatTime } from '../../format'

defineProps<{ report: Schemas['Replay'] }>()
</script>

<template>
  <div class="my-2 text-sm">
    <p>有用量的时段 {{ report.sampled_windows }} / 30，按回放结束时间每 24 小时向前划分。</p>
    <p v-if="report.oldest_sample && report.newest_sample">
      最早记录 {{ formatTime(report.oldest_sample) }} · 最近记录 {{ formatTime(report.newest_sample) }}
    </p>
    <p v-if="report.limited" class="font-medium">已达到取样上限，结果只涵盖最近 {{ report.examined }} 笔。</p>
    <p v-else-if="report.sampled_windows < 30">部分时段无样本，请按实际覆盖范围评估收入影响。</p>
  </div>
</template>
