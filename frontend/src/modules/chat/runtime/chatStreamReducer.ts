import type { Run, Status } from '@/types/chat'

export interface ChatStreamRuntimeState {
  current: Run
  pending: Record<number, Run>
}

export type ChatStreamAction =
  | { type: 'hydrate_runtime'; payload: Run }
  | { type: 'run'; payload: Run }

export function running(status: Status) {
  return status === 'queued' || status === 'running' || status === 'stopping'
}

export function createInitialChatStreamState(snapshot: Run): ChatStreamRuntimeState {
  return { current: snapshot, pending: {} }
}

export function mapRealtimeMessageToAction(message: Run & { type: string }): ChatStreamAction | null {
  return message.type === 'run' ? { type: 'run', payload: message } : null
}

/** 只合并同一会话、同一轮次的连续序号。HTTP 快照可跨过缺口，终态只能读取。 */
export function chatStreamReducer(
  state: ChatStreamRuntimeState,
  action: ChatStreamAction,
): ChatStreamRuntimeState {
  const { current } = state
  const next = action.payload
  if (next.session_id !== current.session_id || next.run_id !== current.run_id ||
      !Number.isSafeInteger(next.seq) || next.seq <= current.seq || !running(current.status)) {
    return state
  }
  const pending = { ...state.pending }
  let value = current
  switch (action.type) {
    case 'hydrate_runtime':
      value = next
      for (const key of Object.keys(pending)) if (+key <= value.seq) delete pending[+key]
      break
    case 'run':
      if (pending[next.seq]) return state
      pending[next.seq] = next
      break
  }
  while (running(value.status) && pending[value.seq + 1]) {
    value = pending[value.seq + 1]
    delete pending[value.seq]
  }
  return { current: value, pending: running(value.status) ? pending : {} }
}
