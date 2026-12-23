<script setup lang="ts">
import { useChatStore } from '@/store/chat'
import { computed } from 'vue'
import { FlaskConical, Square } from '@lucide/vue'

const chat = useChatStore()
const last = computed(() => chat.messages.at(-1))
const follow = '与前一个工作日比，哪台减产最多？能确定是报警导致的吗？'
defineEmits<{ faults: [] }>()
</script>

<template>
  <div class="replay-controls">
    <div class="options">
      <button v-if="chat.active" class="stop" :disabled="chat.isStoppingTask" @click="chat.stopCurrentTask">
        <Square/> 停止回放
      </button>
      <template v-else>
        <button v-if="last?.intent === 'U1' && last.status === 'completed'" class="follow"
          @click="chat.submit({question: follow})">追问哪台减产最多</button>
        <button @click="chat.submit({sample_id: 'u1'})">班次对账</button>
        <button @click="chat.submit({sample_id: 'u2'})">减产分析</button>
        <button @click="chat.submit({sample_id: 'u3'})">单件追溯</button>
        <button @click="$emit('faults')"><FlaskConical/>异常演示</button>
      </template>
    </div>
    <p>FM-001 合成数据 · 交互回放 · 无模型调用</p>
  </div>
</template>

<style scoped>
.options { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; }
.options button {
  border: 1px solid var(--line); background: white; padding: 9px 15px; border-radius: 10px;
  display: inline-flex; align-items: center; gap: 5px; color: #385379; font-weight: 500;
}
.options .follow, .options button:hover { background: var(--hover); border-color: #c5d7ff; color: var(--blue); }
.options .stop { color: #a33c21; }
.options svg { width: 15px; height: 15px; }
p { color: var(--muted); margin-top: 11px; text-align: center; font-size: 12px; }
@media (max-width: 640px) {
  .options { gap: 5px; }
  .options button { font-size: 12px; padding: 7px 8px; }
  .options svg { display: none; }
}
</style>
