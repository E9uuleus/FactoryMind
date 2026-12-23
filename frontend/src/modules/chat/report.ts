import type { InjectionKey } from 'vue'
import type { Claim, Evidence, Scope, Status } from '@/types/chat'

export const inspectKey: InjectionKey<(claim: Claim) => void> = Symbol('inspect')
export const statusLabel: Record<Status, string> = {
  queued: '排队中', running: '分析中', stopping: '停止中', completed: '已完成', partial: '部分完成',
  cancelled: '已停止', failed: '运行失败', interrupted: '已中断', timed_out: '运行超时',
  budget_exhausted: '已达限额', clarification: '需要补充',
}

export const metricLabel: Record<string, string> = {
  part_count: '实际产量', plan_count: '计划产量', ok_count: '合格数', nok_count: '不合格数',
  oee_rate: 'OEE', cycle_time: '节拍', has_data: '数据状态', ok_share: '合格占比',
  plan_gap: '计划差额', part_delta: '产量变化', oee_delta: 'OEE 变化', share_delta: '合格占比变化',
  duration: '告警持续时间', alarm_count: '告警次数', relative_duration: '相对最长项', alarm_id: '告警编号',
  nok_visits: 'NOK 过站次数', nok_parts: '涉及产品数',
  visit_count: '过站次数', unique_parts: '产品数', record_total: '记录总数', result_state: '过站状态',
  process_number: '工序号', record_id: '记录编号', part_id: '产品编号', result_date: '结果时间',
  parameter: '检测项目', measurement: '检测值',
}

export const formulas: Record<string, string> = {
  plan_gap: '计划产量 − 实际产量',
  part_delta: '当期产量 − 对照日产量',
  oee_delta: '当期 OEE − 对照日 OEE，单位为百分点',
  ok_share: '合格数 ÷ 实际产量 × 100%，分母为零时不可计算',
  share_delta: '当期合格占比 − 对照日合格占比，使用未舍入的原始比率计算',
  nok_visits: '只统计状态为 NOK 的过站记录，按记录编号去重',
  nok_parts: '只统计状态为 NOK 的过站记录，按产品编号去重',
  unique_parts: '按产品编号去重后计数',
  visit_count: '按过站记录编号去重后计数',
}

export function formatValue(item: Claim | Evidence, withUnit = true) {
  if (item.value === null) return '不可计算'
  if (typeof item.value === 'boolean') return item.value ? '有记录' : '无数据'
  let display = String(item.value)
  if (typeof item.value === 'number') {
    if (item.unit === '%' || item.unit === '个百分点') display = item.value.toFixed(2)
    if (item.metric.endsWith('_delta') && item.value > 0) display = '+' + display
  }
  return display + (withUnit && item.unit ? (item.unit === '%' ? '%' : ' ' + item.unit) : '')
}

export function scopeText(scope: Scope) {
  const time = scope.date || (scope.startDate !== scope.endDate && scope.endDate
    ? scope.startDate + ' 至 ' + scope.endDate : scope.startDate)
  const target = scope.locationId || (scope.locationPrefix?.endsWith('-') ? scope.locationPrefix.slice(0, -1) + ' 系列' : scope.locationPrefix)
  return [time, scope.shiftId && ['','一班','二班','三班'][scope.shiftId],
    target || (scope.date && scope.shiftId ? '全部设备' : ''), scope.identNo].filter(Boolean).join(' · ')
}

export function group(claims: Claim[], section: Claim['section']) {
  const map = new Map<string, Record<string, Claim>>()
  for (const claim of claims) {
    if (claim.section !== section) continue
    if (!map.has(claim.subject)) map.set(claim.subject, {})
    map.get(claim.subject)![claim.metric] = claim
  }
  return Array.from(map, ([name, item]) => ({ name, item }))
}
