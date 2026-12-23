import { ApiError, chatAPI, isPlayback } from '@/api'
import { useWebSocket } from '@/composables/useWebSocket'
import type { Run } from '@/types/chat'
import {
  chatStreamReducer, createInitialChatStreamState, mapRealtimeMessageToAction, running,
  type ChatStreamAction,
} from '../runtime/chatStreamReducer'

interface Options {
  dispatchStreamEvent: (value: Run) => void
  getCurrentSessionId: () => string | null
  connection: (live: boolean) => void
  revoked: () => void
}

export function useChatRealtime(snapshot: Run, options: Options) {
  let state = createInitialChatStreamState(snapshot)
  let disposed = false
  let fetching = false

  function merge(action: ChatStreamAction) {
    if (disposed || options.getCurrentSessionId() !== snapshot.session_id) return
    const last = state.current
    state = chatStreamReducer(state, action)
    if (state.current !== last) options.dispatchStreamEvent(state.current)
    if (!running(state.current.status)) close()
    else if (Object.keys(state.pending).length) void recover()
  }

  async function recover() {
    if (fetching || disposed) return
    fetching = true
    try {
      merge({ type: 'hydrate_runtime', payload: await chatAPI.getRun(snapshot.run_id) })
    } catch (error) {
      if (!disposed && error instanceof ApiError && error.status === 404) {
        close()
        options.revoked()
      }
    } finally {
      fetching = false
    }
  }

  function onData(data: string) {
    let packet
    try {
      packet = JSON.parse(data)
    } catch {
      void recover()
      return
    }
    if (packet?.run_id !== snapshot.run_id) return
    if (packet.type === 'resync') {
      void recover()
      return
    }
    const action = mapRealtimeMessageToAction(packet)
    if (action) merge(action)
  }

  function observeReplay() {
    const interval = window.setInterval(recover, 160)
    return () => window.clearInterval(interval)
  }

  const disconnect = isPlayback ? observeReplay() : useWebSocket({
    path: () => `/ws/v1/runs/${snapshot.run_id}?after_seq=${state.current.seq}`,
    onData,
    recover,
    connection: options.connection,
  })

  function close() {
    if (disposed) return
    disposed = true
    disconnect()
    options.connection(true)
  }
  return close
}
