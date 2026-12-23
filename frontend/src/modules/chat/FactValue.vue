<script setup lang="ts">
import { inject } from 'vue'
import type { Claim } from '@/types/chat'
import { formatValue, metricLabel, inspectKey } from './report'

defineProps<{ claim?: Claim, bare?: boolean, text?: string | number }>()
const inspect = inject(inspectKey)!
</script>

<template>
  <button v-if="claim" class="fact-value" :data-metric="claim.metric" :data-subject="claim.subject"
    :class="{ unavailable: claim.value === null }"
    :title="'查看' + (metricLabel[claim.metric] || claim.metric) + '的证据'"
    :aria-label="claim.subject + ' ' + metricLabel[claim.metric] + ' ' + (text ?? formatValue(claim)) + '，查看证据'"
    @click="inspect(claim)">{{ text ?? formatValue(claim, !bare) }}</button>
  <span v-else class="unavailable">缺失</span>
</template>
