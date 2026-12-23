<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { FileText, LoaderCircle, X } from '@lucide/vue'
import { chatAPI } from '@/api'
import type { Claim, Evidence, Run } from '@/types/chat'
import { formulas, formatValue, metricLabel, scopeText } from './report'

const props = defineProps<{ run: Pick<Run, 'run_id' | 'mode' | 'variant'>, claim: Claim, historical?: boolean }>()
defineEmits<{ close: [] }>()
const drawer = ref<HTMLDialogElement>()
const facts = ref<Evidence[]>([])
const error = ref(false)
const example = computed(() => {
  const fact = facts.value[0]
  return fact?.source === 'fixture:FM-001@1.1' && fact.source_path === 'data.total.oeeRate'
    && fact.scope.date === '2026-06-02' && fact.scope.locationPrefix === 'DM-' && fact.scope.shiftId === 1
})

async function load() {
  error.value = false
  try {
    const rid = props.run.run_id
    const records = await Promise.all(props.claim.evidence_ids.map(eid => chatAPI.getEvidence(rid, eid)))
    if (records.some((r, index) => r.run_id !== rid || r.id !== props.claim.evidence_ids[index])) {
      throw new Error('引用不一致')
    }
    facts.value = records
  } catch {
    error.value = true
  }
}

onMounted(() => {
  drawer.value?.showModal()
  void load()
})
</script>

<template>
  <dialog ref="drawer" class="drawer" aria-labelledby="proof-title" @click.self="drawer?.close()" @close="$emit('close')">
    <div class="proof-panel">
      <div class="proof-heading">
        <FileText/><h2 id="proof-title">结论依据</h2>
        <button class="icon-btn" aria-label="关闭证据" @click="drawer?.close()"><X/></button>
      </div>
      <section class="proof-number">
        <span>{{ claim.subject }} · {{ metricLabel[claim.metric] }}</span>
        <strong>{{ formatValue(claim) }}</strong>
        <b>{{ claim.kind === 'derived' ? '本地计算' : '来源值' }}</b>
      </section>
      <div v-if="error" class="notice">证据暂不可用。<button class="inline-action" @click="load">重新读取</button></div>
      <div v-else-if="!facts.length" class="loading"><LoaderCircle class="spin"/> 正在核对引用</div>
      <template v-else>
        <section v-if="claim.formula || claim.metric === 'oee_rate'" class="formula">
          <h3>计算依据</h3>
          <template v-if="claim.metric === 'oee_rate'">
            <p v-if="facts[0].source_path === 'data.total.oeeRate'">取服务端合计字段，设备 OEE 不能直接平均。</p>
            <p>Σ加工时间 ÷ Σ目标时间 × Σ合格数 ÷ Σ产量 × 100%</p>
            <p v-if="example && !historical">合成样例验算<br/>(36000 ÷ 43200) × (1430 ÷ 1500) × 100% ≈ 79.44%</p>
            <small>接口已返回百分数。原始时间项未随摘要返回，无法据此推断停机原因。</small>
          </template>
          <template v-else>
            <p>{{ formulas[claim.metric] }}</p>
            <code>{{ claim.formula }}</code>
          </template>
        </section>
        <p v-if="claim.value === null" class="notice">来源字段为空或缺少有效分母，无法计算，不能填零。</p>
        <p v-else-if="claim.metric === 'has_data' && !claim.value" class="notice">当前范围无匹配数据，无法确认产量为零。</p>
        <p v-else-if="claim.metric === 'part_count' && claim.value === 0" class="notice">来源存在生产记录，实际产量确认为 0 件。</p>
        <h3>引用证据 · {{ facts.length }} 条</h3>
        <section v-for="fact in facts" :key="fact.id" class="evidence">
          <div class="proof-fact">
            <span>{{ metricLabel[fact.metric] }}</span>
            <strong>{{ formatValue(fact) }}</strong>
            <code>{{ fact.id }}</code>
          </div>
          <dl>
            <dt>数据来源</dt><dd>{{ fact.source }}</dd>
            <dt>查询工具</dt><dd><code>{{ fact.tool }}</code></dd>
            <dt>原始字段</dt><dd><code>{{ fact.source_path }}</code></dd>
            <dt>查询范围</dt><dd>{{ scopeText(fact.scope) }}</dd>
            <dt>日期口径</dt><dd>{{ fact.scope.date_basis === 'working_day' ? '工作日' : '结果自然日' }}</dd>
            <dt v-if="fact.scope.locationPrefix">设备前缀</dt><dd v-if="fact.scope.locationPrefix">{{ fact.scope.locationPrefix }}</dd>
            <dt>记录类型</dt><dd>{{ fact.basis === 'source_aggregate' ? '来源汇总' : '来源明细' }}</dd>
          </dl>
          <details>
            <summary>查看查询条件</summary>
            <pre>{{ JSON.stringify(fact.scope, null, 2) }}</pre>
          </details>
        </section>
        <p class="proof-mode">合成数据 · {{ run.mode === 'replay' ? '模型回放' : '本机模型' }} · {{ run.variant }}</p>
      </template>
    </div>
  </dialog>
</template>
