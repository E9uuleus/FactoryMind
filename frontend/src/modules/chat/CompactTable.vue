<script setup lang="ts">
import { computed } from 'vue'
import type { Claim } from '@/types/chat'
import FactValue from './FactValue.vue'

const props = defineProps<{
  rows: { name: string, item: Record<string, Claim> }[]
  dates?: string[]
}>()

interface Column {
  key: string
  label: string
  index?: number
}

const fields = computed<Column[]>(() => props.dates ? [
  { key: 'part_delta', label: props.dates[0] + ' 产量', index: 0 },
  { key: 'part_delta', label: props.dates[1] + ' 产量', index: 1 },
  { key: 'part_delta', label: '产量变化' },
  { key: 'oee_delta', label: 'OEE 变化' },
  { key: 'share_delta', label: '合格占比变化' },
] : [
  { key: 'plan_count', label: '计划' }, { key: 'part_count', label: '实际产量' },
  { key: 'plan_gap', label: '计划差额' }, { key: 'ok_count', label: '合格' },
  { key: 'nok_count', label: '不合格' }, { key: 'oee_rate', label: 'OEE' },
])
</script>

<template>
  <div class="table-wrap compact">
    <table>
      <thead><tr><th>指标</th><th v-for="row in rows" :key="row.name">{{ row.name }}</th></tr></thead>
      <tbody>
        <tr v-for="field in fields" :key="field.label">
          <th>{{ field.label }}</th>
          <td v-for="row in rows" :key="row.name" :class="{ total: row.name === '合计' }">
            <FactValue :claim="row.item[field.key]" :bare="field.key !== 'oee_rate'"
              :text="field.index == null ? undefined : String(row.item[field.key].values?.[field.index])"/>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
  <p v-if="dates" class="legend">产量单位为件，OEE 与合格占比变化用百分点表示。</p>
</template>
