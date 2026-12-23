import { describe, expect, it } from 'vitest'
import {
  chatStreamReducer as apply, createInitialChatStreamState as initialize, mapRealtimeMessageToAction,
  type ChatStreamAction,
} from '@/modules/chat/runtime/chatStreamReducer'
import type { Run, Status } from '@/types/chat'

const base: Run = {
  run_id: 'r1', session_id: 's1', session_name: '班次对账', seq: 1, status: 'running',
  question: '昨天一班 DM 系列产量', created_at: '', retry_of: null, sample_id: 'u1',
  mode: 'replay', variant: 'A', intent: 'U1', scope: {}, previous: null,
  has_report: false, notice: '', needs_scope: false, steps: [],
}
const packet = (seq: number, change: Partial<Run> = {}): ChatStreamAction => ({
  type: 'run', payload: { ...base, seq, ...change },
})

describe('运行事件', () => {
  it('先到的终帧等待缺口，补齐后只接受一次同序号更新', () => {
    const start = initialize(base)
    const last = apply(start, packet(4, { status: 'completed', has_report: true }))
    expect(last.current.seq).toBe(1)
    expect(apply(last, packet(4, { status: 'failed' }))).toBe(last)
    const third = apply(last, packet(3))
    const done = apply(third, packet(2))
    expect(done.current).toMatchObject({ seq: 4, status: 'completed', has_report: true })
    expect(done.pending).toEqual({})
    expect(start).toEqual(initialize(base))
  })

  it('断线按快照跨过保留窗口，旧快照不能倒退', () => {
    const start = apply(initialize(base), packet(42, { status: 'partial', has_report: true }))
    const current = apply(start, { type: 'hydrate_runtime', payload: { ...base, seq: 41 } })
    expect(current.current).toMatchObject({ seq: 42, status: 'partial' })
    expect(apply(current, { type: 'hydrate_runtime', payload: base })).toBe(current)
  })

  it('不同会话和其他运行的消息、重复序号及非整数都不写入', () => {
    const start = initialize(base)
    for (const action of [packet(1), packet(8, { session_id: 's2' }), packet(2, { run_id: 'r2' }),
      packet(-1), packet(NaN), packet(2.5)]) expect(apply(start, action)).toBe(start)
    expect(mapRealtimeMessageToAction({ ...base, type: 'message_chunk' })).toBeNull()
  })

  it.each<Status>(['cancelled','interrupted','failed','budget_exhausted','timed_out','partial'])(
    '终态 %s 不接受迟到的成功帧', status => {
      const end = apply(initialize(base), packet(2, { status }))
      const late = packet(3, { status: 'completed', has_report: true })
      expect(apply(end, late)).toBe(end)
      expect(apply(end, { ...late, type: 'hydrate_runtime' })).toBe(end)
    },
  )
})
