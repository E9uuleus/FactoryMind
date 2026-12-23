<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronDown, CircleAlert, CircleCheck, LoaderCircle, RefreshCw, Square } from '@lucide/vue'
import type { Run, Scenario } from '@/types/chat'
import { useChatStore } from '@/store/chat'
import { isPlayback } from '@/api'
import mark from '@/assets/factorymind.svg'
import { running } from './runtime/chatStreamReducer'
import { scopeText, statusLabel } from './report'
import ReportView from './ReportView.vue'
import EvidencePanel from './EvidencePanel.vue'

const props = defineProps<{ run: Run }>()
const faults: Record<Scenario, string> = {
  conflict: '合计冲突', 'alarm-error': '告警查询失败', 'alarm-timeout': '告警查询超时',
}
const fault = computed(() => props.run.sample_id && Object.hasOwn(faults, props.run.sample_id)
  ? faults[props.run.sample_id as Scenario] : null)
const chat = useChatStore()
const expanded = ref<boolean>()
const showReference = ref(false)
const busy = computed(() => running(props.run.status))
const open = computed(() => expanded.value ?? (busy.value || ['failed', 'partial'].includes(props.run.status)))
const retryable = computed(() => !busy.value && !['completed', 'clarification'].includes(props.run.status))
const label = computed(() => {
  const { reference, scope, intent, capability, previous } = props.run
  if (reference) return '历史依据'
  if (capability || (intent === 'U2' && !previous && scope.byDevice)) return '告警查询'
  if (intent === 'U2' && !previous) return scope.startDate ? '产量趋势' : '产量与告警'
  return intent ? { U1: '班次对账', U2: '减产分析', U3: '单件追溯' }[intent] : '生产分析'
})
</script>

<template>
  <article class="turn" :data-status="run.status" :data-run="run.run_id">
    <div class="question-line">
      <div v-if="fault" class="fault-text">异常演示 · {{ fault }}</div>
      <span v-if="run.retry_of" class="fault-text">重新执行</span>
      <div class="question">{{ run.question }}</div>
    </div>
    <div class="run-bar">
      <img :src="mark" alt="" width="26" height="26"/>
      <h2>{{ label }}</h2>
      <button class="step-trigger" :aria-expanded="open" :disabled="!run.steps.length" @click="expanded = !open">
        <span :class="['status', run.status]" role="status">
          <LoaderCircle v-if="busy" class="spin"/>
          <CircleCheck v-else-if="run.status === 'completed'"/>
          <CircleAlert v-else/>
          {{ statusLabel[run.status] }}
        </span>
        <span v-if="run.steps.length">{{ run.steps.length }} 步</span>
        <ChevronDown v-if="run.steps.length" class="chevron"/>
      </button>
      <span class="run-context">{{ scopeText(run.scope) }}<template v-if="run.variant && chat.demo?.variant === 'auto'">
        · {{ { A: '单 Agent', B: '多角色串行', C: '多角色并行' }[run.variant] }}</template>
      </span>
    </div>
    <div v-if="open && run.steps.length" class="steps">
      <div v-for="(step,i) in run.steps" :key="i" class="step">
        <span class="step-point" :class="step.status"/>
        <span>{{ step.label }}{{ step.attempt && step.attempt > 1 ? ' · 重试 ' + (step.attempt - 1) : '' }}</span>
        <small v-if="step.scope">{{ scopeText(step.scope) }}</small>
        <small v-if="step.duration_ms != null" class="duration">{{ step.duration_ms }} ms</small>
        <span :class="['status', step.status]">{{ statusLabel[step.status] }}</span>
      </div>
    </div>
    <div v-if="busy" class="waiting">
      <LoaderCircle class="spin"/>
      {{ isPlayback ? '正在回放已录制的步骤' : run.status === 'stopping' || chat.isStoppingTask ? '正在停止任务' : run.steps.length ? '正在查询并核验证据' : '正在解析问题与查询范围' }}
      <button class="inline-action" :disabled="chat.isStoppingTask" @click="chat.stopCurrentTask">
        <Square/>停止
      </button>
    </div>
    <div v-if="run.notice" class="notice" :class="{ warning: run.status === 'partial' || run.status === 'failed' }">
      <CircleAlert/> <span>{{ run.notice }}</span>
      <button v-if="retryable" class="inline-action" :disabled="!!chat.active || chat.isSending"
        @click="chat.submit({ question: run.question, retry_of: run.run_id })">
        <RefreshCw/>重试
      </button>
    </div>
    <template v-if="run.reference">
      <button class="inline-action" @click="showReference = true">查看原报告依据</button>
      <EvidencePanel v-if="showReference" historical :run="run.reference" :claim="run.reference.claim" @close="showReference = false"/>
    </template>
    <ReportView v-if="run.has_report" :run="run"/>
  </article>
</template>
