<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, provide, ref } from 'vue'
import { ArrowUpRight, Info, LoaderCircle, ScanBarcode } from '@lucide/vue'
import { chatAPI } from '@/api'
import { useChatStore } from '@/store/chat'
import type { Claim, Report, Run } from '@/types/chat'
import { group, inspectKey, metricLabel } from './report'
import FactValue from './FactValue.vue'
import EvidencePanel from './EvidencePanel.vue'
import CompactTable from './CompactTable.vue'

const narrow = window.matchMedia('(max-width: 640px)')
const compact = ref(narrow.matches)
const resize = () => { compact.value = narrow.matches }
narrow.addEventListener('change', resize)
onBeforeUnmount(() => narrow.removeEventListener('change', resize))

const props = defineProps<{ run: Run }>()
const chat = useChatStore()
const report = ref<Report>()
const proof = ref<Claim>()
const error = ref(false)
provide(inspectKey, claim => { proof.value = claim })
const claims = computed(() => report.value?.claims || [])
const production = computed(() => group(claims.value, 'production'))
const total = computed(() => (production.value.find(row => row.name === '合计') || production.value[0])?.item)
const devices = computed(() => production.value.filter(row => row.name !== '合计' && row.item.has_data?.value))
const scale = computed(() => Math.max(1, ...devices.value.flatMap(row =>
  [Number(row.item.part_count.value), Number(row.item.plan_count.value)])))
const comparison = computed(() => group(claims.value, 'comparison')
  .sort((a, b) => Number(a.name === '合计') - Number(b.name === '合计')))
const declines = computed(() => comparison.value.filter(row => !['合计', '未归属设备'].includes(row.name)
  && Number(row.item.part_delta.value) < 0).sort((a,b) => Number(a.item.part_delta.value) - Number(b.item.part_delta.value)))
const leader = computed(() => declines.value.length && declines.value[0].item.part_delta.value !== declines.value[1]?.item.part_delta.value
  ? declines.value[0] : null)
const trend = computed(() => group(claims.value, 'trend').filter(row => row.name !== '首尾'))
const endpoints = computed(() => claims.value.find(c => c.section === 'trend' && c.metric === 'part_delta'))
const alarms = computed(() => group(claims.value, 'alarms'))
const trace = computed(() => group(claims.value, 'trace'))
const counts = computed(() => trace.value.find(r => r.name === '已查范围')?.item)
const visits = computed(() => trace.value.filter(r => r.name !== '已查范围'))
const metrics = ['plan_count','part_count','ok_count','oee_rate']

async function load() {
  error.value = false
  try {
    const data = await chatAPI.getReport(props.run.run_id)
    if (data.run_id !== props.run.run_id || data.status !== props.run.status) throw new Error('报告不匹配')
    report.value = data
  } catch {
    error.value = true
  }
}

function tracePart(id: Claim['value']) {
  const scope = props.run.scope
  void chat.submit({ question: `查 ${scope.startDate} ${scope.locationId} 产品编号 ${id} 的工序和检测结果` })
}

onMounted(load)
</script>

<template>
  <div v-if="error" class="notice" role="alert">报告暂不可用。<button class="inline-action" @click="load">重新读取</button></div>
  <div v-else-if="!report" class="loading"><LoaderCircle class="spin"/> 正在读取报告</div>
  <div v-else class="report">
    <template v-if="total">
      <div v-if="total.has_data?.value === false" class="no-record">
        <FactValue :claim="total.has_data"/>
        <p>查询范围内没有生产记录，无法确认产量为零。</p>
      </div>
      <template v-else>
        <p v-if="leader" class="conclusion">
          <strong>{{ leader.name }}</strong> {{ comparison.length > 1 ? '减产最多' : '产量下降' }}，比对照工作日少
          <FactValue :claim="leader.item.part_delta" :text="Math.abs(Number(leader.item.part_delta.value)) + ' 件'"/>。
          <template v-if="leader.item.oee_delta.value !== null">
            OEE 变化 <FactValue :claim="leader.item.oee_delta"/>。
          </template>
        </p>
        <p v-else-if="comparison.length && !declines.length" class="conclusion">可比设备中未发现产量下降，本轮未查询告警。</p>
        <p v-else-if="run.intent === 'U1'" class="conclusion">
          <template v-if="total.part_count.value === 0">已记录实际产量 <FactValue :claim="total.part_count"/>，OEE 需有有效分母才能计算。</template>
          <template v-else>实际完成 <FactValue :claim="total.part_count"/>，
            <template v-if="total.plan_gap.value === 0">达到计划</template>
            <template v-else>{{ Number(total.plan_gap.value) > 0 ? '比计划少' : '超出计划' }}
              <FactValue :claim="total.plan_gap" :text="Math.abs(Number(total.plan_gap.value)) + ' 件'"/></template>。
          </template>
        </p>
        <p v-if="alarms.length" class="causal-note">告警排行无法证明减产原因，持续时间也不能直接当作停机损失。</p>
        <div class="metric-grid">
          <div v-for="key in metrics" :key="key" class="metric">
            <span>{{ metricLabel[key] }}</span>
            <FactValue :claim="total[key]" :bare="key !== 'oee_rate'"/>
          </div>
        </div>
        <template v-if="run.intent === 'U1'">
          <div class="section-head"><h3>设备明细与合计</h3><span>单位 · 件</span></div>
          <CompactTable v-if="compact" :rows="production"/>
          <div v-else class="table-wrap" tabindex="0" aria-label="设备明细与合计">
            <table>
              <thead><tr><th>设备</th><th>计划</th><th>实际产量</th><th>计划差额</th><th>合格</th><th>不合格</th><th>OEE</th></tr></thead>
              <tbody>
                <tr v-for="row in production" :key="row.name" :class="{ total: row.name === '合计' }">
                  <th>{{ row.name }}</th>
                  <td><FactValue :claim="row.item.plan_count" bare/></td>
                  <td>
                    <div class="count-bar">
                      <span v-if="row.name !== '合计'" class="track" aria-hidden="true">
                        <i :style="{ width: 100 * Number(row.item.plan_count.value) / scale + '%' }"/>
                        <b :style="{ width: 100 * Number(row.item.part_count.value) / scale + '%' }"/>
                      </span>
                      <FactValue :claim="row.item.part_count" bare/>
                    </div>
                  </td>
                  <td><FactValue :claim="row.item.plan_gap" bare/></td>
                  <td><FactValue :claim="row.item.ok_count" bare/></td>
                  <td><FactValue :claim="row.item.nok_count" bare/></td>
                  <td><FactValue :claim="row.item.oee_rate"/></td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-if="devices.length && !compact" class="legend"><i/> 计划 <i/> 实际 <span>差额 = 计划 − 实际</span></div>
        </template>
        <template v-if="comparison.length">
          <div class="section-head"><h3>同班次工作日对比</h3><span>变化 = 当期 − 对照日</span></div>
          <CompactTable v-if="compact" :rows="comparison"
            :dates="[run.previous?.slice(5) ?? '', run.scope.date?.slice(5) ?? '']"/>
          <div v-else class="table-wrap" tabindex="0" aria-label="同班次工作日对比">
            <table>
              <thead><tr><th>设备</th><th>{{ run.previous?.slice(5) }} 产量</th><th>{{ run.scope.date?.slice(5) }} 产量</th>
                <th>变化</th><th>OEE 变化</th><th>合格占比变化</th></tr></thead>
              <tbody>
                <tr v-for="row in comparison" :key="row.name" :class="{ total: row.name === '合计' }">
                  <th>{{ row.name }}</th>
                  <td><FactValue :claim="row.item.part_delta" :text="String(row.item.part_delta.values?.[0])"/></td>
                  <td><FactValue :claim="row.item.part_delta" :text="String(row.item.part_delta.values?.[1])"/></td>
                  <td :class="{ drop: Number(row.item.part_delta.value) < 0 }"><FactValue :claim="row.item.part_delta"/></td>
                  <td><FactValue :claim="row.item.oee_delta"/></td>
                  <td><FactValue :claim="row.item.share_delta"/></td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </template>
    </template>
    <template v-if="trend.length">
      <p v-if="endpoints" class="conclusion">首尾产量变化 <FactValue :claim="endpoints"/>。</p>
      <div class="section-head"><h3>工作日产量趋势</h3><span>只列已上报日期</span></div>
      <div class="table-wrap" tabindex="0" aria-label="工作日产量趋势">
        <table>
          <thead><tr><th>工作日</th><th>产量</th><th>合格</th><th>不合格</th><th>OEE</th></tr></thead>
          <tbody>
            <tr v-for="row in trend" :key="row.name">
              <th>{{ row.name }}</th>
              <td v-for="key in ['part_count', 'ok_count', 'nok_count', 'oee_rate']" :key="key">
                <FactValue :claim="row.item[key]"/>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>
    <template v-if="alarms.length">
      <div class="section-head"><h3>{{ alarms[0].name.split(' #')[0] }} 告警排行</h3><span>按累计持续时间</span></div>
      <div class="alarms">
        <div v-for="row in alarms" :key="row.name">
          <FactValue :claim="row.item.alarm_id"/>
          <span class="track" aria-hidden="true"><b :style="{ width: row.item.relative_duration.value + '%' }"/></span>
          <FactValue :claim="row.item.relative_duration"/>
          <FactValue :claim="row.item.duration"/><FactValue :claim="row.item.alarm_count"/>
        </div>
      </div>
    </template>
    <template v-if="counts">
      <p v-if="counts.record_total" class="conclusion">已查范围内匹配记录为 <FactValue :claim="counts.record_total"/>。</p>
      <p v-else class="conclusion">查到 <FactValue :claim="counts.visit_count"/> 过站记录，涉及
        <FactValue :claim="counts.unique_parts"/> 产品。</p>
      <p v-if="counts.nok_visits" class="conclusion">其中 NOK 过站
        <FactValue :claim="counts.nok_visits"/>，涉及 <FactValue :claim="counts.nok_parts"/> 产品。</p>
      <div v-if="visits.length" class="trace-view">
        <div class="trace-title">
          <ScanBarcode/> 产品编号 <FactValue :claim="visits[0].item.part_id"/>
          <button v-if="chat.demo?.traceable_parts.includes(String(visits[0].item.part_id.value))"
            class="inline-action" :disabled="!!chat.active || chat.isSending"
            @click="tracePart(visits[0].item.part_id.value)">按编号追溯 <ArrowUpRight/></button>
          <span v-else class="trace-limit">仅有过站记录</span>
        </div>
        <ol>
          <li v-for="row in visits" :key="row.name" :class="{ nok: row.item.result_state.value === 'NOK' }">
            <FactValue :claim="row.item.result_date" :text="String(row.item.result_date.value).slice(11)"/>
            <div>工序 <FactValue :claim="row.item.process_number"/></div>
            <FactValue :claim="row.item.record_id"/>
            <div><template v-if="row.item.measurement">
              <FactValue :claim="row.item.parameter"/> <FactValue :claim="row.item.measurement"/>
            </template><span v-else>无检测明细</span></div>
            <FactValue :claim="row.item.result_state" class="result-state"/>
          </li>
        </ol>
      </div>
    </template>
    <div v-for="note in report.limitations" :key="note" class="limitation">
      <Info/><span>{{ note.replace('alarm_summary', '告警查询').replace('按 result_date 自然日', '按结果自然日') }}</span>
    </div>
    <div class="report-foot"><Info/>点击数值查看证据<span>合成数据 · {{ run.mode === 'replay' ? '模型回放' : '本机模型' }}</span></div>
    <EvidencePanel v-if="proof" :claim="proof" :run="run" @close="proof = undefined"/>
  </div>
</template>
