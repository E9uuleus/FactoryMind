<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowUp, CalendarDays, ChevronDown, Clock3, Cpu, LoaderCircle, Square } from '@lucide/vue'
import { useChatStore } from '@/store/chat'
import type { Sample } from '@/types/chat'

const chat = useChatStore()
const input = ref<HTMLTextAreaElement>()
const question = ref('')
const date = ref('')
const shift = ref('')
const device = ref('')
const scope = computed(() => [date.value, shift.value, device.value].filter(Boolean).join(' '))
const combined = computed(() => [scope.value, question.value.trim()].filter(Boolean).join(' '))
const last = computed(() => chat.messages.at(-1))
const trace = computed(() => /单件|追溯|工序|NOK|生产记录|过站|DEMO-P/i.test(question.value)
  || (last.value?.intent === 'U3' && !/产量|减产|设备系列|计划|对账/.test(question.value)))
const ready = computed(() => !chat.isSending && !chat.isLoadingSessions && !!chat.demo)
const placeholder = computed(() => last.value?.needs_scope
  ? '补充日期、班次或设备，继续上次提问…'
  : last.value ? '继续追问，或输入新的生产问题…' : '例如，昨天一班 DM 系列的产量达标了吗？')

async function send() {
  if (!ready.value || !combined.value || combined.value.length > 512 || chat.active) return
  if (await chat.submit({ question: combined.value })) {
    question.value = date.value = shift.value = device.value = ''
    if (input.value) input.value.style.height = ''
  }
}

function resize() {
  if (!input.value) return
  input.value.style.height = 'auto'
  input.value.style.height = input.value.scrollHeight + 'px'
}

defineEmits<{ example: [value: Sample] }>()
</script>

<template>
  <div class="ask-area">
    <div class="ask-box">
      <textarea ref="input" v-model="question" rows="2" maxlength="512" aria-label="生产问题"
        :placeholder="placeholder" :disabled="chat.isSending" @input="resize"
        @keydown.enter.exact.prevent="!$event.isComposing && send()" />
      <div class="ask-actions">
        <label class="picker" :class="{ chosen: date }">
          <CalendarDays />
          <span>{{ date ? date.slice(5).replace('-', '/') : (trace ? '结果日期' : '工作日') }}</span>
          <ChevronDown />
          <select v-model="date" :aria-label="trace ? '结果日期' : '工作日'" :disabled="!ready">
            <option value="">{{ trace ? '结果日期' : '工作日' }}</option>
            <option value="2026-06-01">2026-06-01</option>
            <option value="2026-06-02">2026-06-02 · 昨天</option>
            <option value="2026-06-03">2026-06-03 · 今天</option>
          </select>
        </label>
        <label class="picker" :class="{ chosen: shift }">
          <Clock3 /><span>{{ shift || '班次' }}</span><ChevronDown />
          <select v-model="shift" aria-label="班次" :disabled="!ready">
            <option value="">班次</option>
            <option>一班</option><option>二班</option><option>三班</option>
          </select>
        </label>
        <label class="picker" :class="{ chosen: device }">
          <Cpu /><span>{{ device || '设备' }}</span><ChevronDown />
          <select v-model="device" aria-label="设备" :disabled="!ready">
            <option value="">设备</option>
            <option>DM 系列</option><option>DM-01</option><option>DM-02</option><option>全部设备</option>
          </select>
        </label>
        <button v-if="chat.active" class="send stop" :disabled="chat.isStoppingTask"
          aria-label="停止任务" title="停止任务" @click="chat.stopCurrentTask">
          <LoaderCircle v-if="chat.isStoppingTask" class="spin" />
          <Square v-else fill="currentColor" />
        </button>
        <button v-else class="send" :disabled="!combined || combined.length > 512 || !ready"
          aria-label="发送问题" title="发送问题 (Enter)" @click="send">
          <LoaderCircle v-if="chat.isSending" class="spin"/><ArrowUp v-else/>
        </button>
      </div>
    </div>
    <p v-if="combined.length > 512" class="input-warning" role="alert">加入查询条件后请将问题缩短到 512 字以内。</p>
    <p v-else-if="trace && shift" class="input-warning">过站记录只能按结果自然日查询，无法按班次筛选。</p>
    <div v-if="chat.messages.length" class="ask-foot">
      <div class="shortcuts">
        <button :disabled="!!chat.active || !ready" @click="$emit('example', 'u1')">班次对账</button>
        <button :disabled="!!chat.active || !ready" @click="$emit('example', 'u2')">减产分析</button>
        <button :disabled="!!chat.active || !ready" @click="$emit('example', 'u3')">单件追溯</button>
      </div>
      <span>合成数据 · 仅供演示</span>
    </div>
  </div>
</template>
