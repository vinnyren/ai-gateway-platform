<script setup lang="ts">
import { ref } from 'vue'
import { pendingCheck } from './verification'
const answer=ref('')
</script>

<template>
  <SDialog v-if="pendingCheck" :open="true" title="人机核验"
    description="请在两分钟内输入计算结果。每道题只能提交一次，取消后不会办理业务。"
    @update:open="(v:boolean)=>{ if(!v) pendingCheck?.finish(null) }">
    <form class="grid gap-4" @submit.prevent="pendingCheck?.finish(answer.trim())">
      <label class="grid gap-2"><strong>{{ pendingCheck.prompt }} = ?</strong>
        <input v-model="answer" class="rounded-md border p-2" aria-label="计算结果" autofocus autocomplete="off" inputmode="numeric" required pattern="[0-9]{1,3}" maxlength="3" />
      </label>
      <div class="flex justify-end gap-3">
        <SButton type="button" variant="outline" @click="pendingCheck?.finish(null)">取消核验</SButton>
        <SButton type="submit" :disabled="!answer.trim()">确认并继续</SButton>
      </div>
    </form>
  </SDialog>
</template>
