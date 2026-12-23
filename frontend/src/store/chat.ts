import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { ApiError, chatAPI } from '@/api'
import type { Session, Demo, Run, RequestBody } from '@/types/chat'
import { running } from '@/modules/chat/runtime/chatStreamReducer'
import { useChatRealtime } from '@/modules/chat/composables/useChatRealtime'

const LAST = 'factorymind.session'

export const useChatStore = defineStore('chat', () => {
  const sessions = ref<Session[]>([])
  const currentSessionId = ref<string | null>(null)
  const currentSession = computed(() => sessions.value.find(s => s.id === currentSessionId.value))
  const demo = ref<Demo>()
  const messages = ref<Run[]>([])
  const active = computed(() => messages.value.find(row => running(row.status)))
  const isLoadingSessions = ref(false)
  const isSending = ref(false)
  const isStoppingTask = ref(false)
  const connected = ref(true)
  const error = ref('')
  let view = 0
  let closeStream: (() => void) | undefined
  let uncertain: RequestBody | undefined

  function showError(e: unknown) {
    error.value = e instanceof ApiError ? e.message : '请求未完成，请重新加载。'
  }

  function detach() {
    ++view
    closeStream?.()
    closeStream = undefined
    connected.value = true
    messages.value = []
    error.value = ''
    isStoppingTask.value = false
  }

  function update(row: Run) {
    if (row.session_id !== currentSessionId.value) return
    const index = messages.value.findIndex(m => m.run_id === row.run_id)
    if (index < 0) messages.value.push(row)
    else if (row.seq > messages.value[index].seq && running(messages.value[index].status)) messages.value[index] = row
  }

  function observe() {
    closeStream?.()
    if (!active.value) return
    closeStream = useChatRealtime(active.value, {
      getCurrentSessionId: () => currentSessionId.value,
      dispatchStreamEvent: update,
      connection: live => { connected.value = live },
      revoked: () => { void loadSessions() },
    })
  }

  async function switchSession(sid: string) {
    if (isSending.value) return
    detach()
    const selected = view
    currentSessionId.value = sid
    sessionStorage.setItem(LAST, sid)
    isLoadingSessions.value = true
    try {
      const data = await chatAPI.getMessages(sid)
      if (selected !== view || data.session.id !== sid) return
      messages.value = data.messages.filter(m => m.session_id === sid)
      observe()
    } catch (e) {
      if (selected === view) showError(e)
    } finally {
      if (selected === view) isLoadingSessions.value = false
    }
  }

  async function loadSessions() {
    detach()
    const selected = view
    isLoadingSessions.value = true
    try {
      const data = await chatAPI.getSessions()
      if (view !== selected) return
      demo.value = data
      sessions.value = data.sessions
      const last = sessionStorage.getItem(LAST)
      const chosen = sessions.value.find(s => s.id === last) ?? sessions.value[0]
      if (chosen) await switchSession(chosen.id)
      else currentSessionId.value = null
    } catch (e) {
      if (selected === view) showError(e)
    } finally {
      if (selected === view) isLoadingSessions.value = false
    }
  }

  async function newSession() {
    const { session } = await chatAPI.createSession()
    detach()
    sessions.value.unshift(session)
    currentSessionId.value = session.id
    sessionStorage.setItem(LAST, session.id)
    return session.id
  }

  async function createSession() {
    if (isSending.value || isLoadingSessions.value) return
    isSending.value = true
    try {
      await newSession()
    } catch (e) {
      showError(e)
    } finally {
      isSending.value = false
    }
  }

  async function deleteSession(sid: string) {
    if (isSending.value) return
    try {
      await chatAPI.deleteSession(sid)
      sessions.value = sessions.value.filter(s => s.id !== sid)
      if (uncertain?.session_id === sid) uncertain = undefined
      if (sid === currentSessionId.value) {
        detach()
        currentSessionId.value = null
        sessionStorage.removeItem(LAST)
        if (sessions.value[0]) await switchSession(sessions.value[0].id)
      }
    } catch (e) {
      showError(e)
    }
  }

  async function submit(data: Omit<RequestBody, 'session_id' | 'client_request_id'>) {
    if (active.value || isSending.value || isLoadingSessions.value || !demo.value) return false
    isSending.value = true
    error.value = ''
    try {
      const sid = currentSessionId.value ?? await newSession()
      // HTTP 响应丢失后再次提交相同输入，仍沿用同一个请求键。手动重跑带有新 retry_of。
      if (!uncertain || uncertain.session_id !== sid || uncertain.question !== data.question ||
          uncertain.retry_of !== data.retry_of || uncertain.sample_id !== data.sample_id) {
        uncertain = { ...data, session_id: sid, client_request_id: crypto.randomUUID() }
      }
      const row = await chatAPI.submit(uncertain)
      uncertain = undefined
      if (row.session_id !== currentSessionId.value) return false
      if (currentSession.value) {
        const session = currentSession.value
        session.name = row.session_name
        sessions.value = [session, ...sessions.value.filter(s => s.id !== sid)]
      }
      update(row)
      observe()
      return true
    } catch (e) {
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) uncertain = undefined
      showError(e)
      return false
    } finally {
      isSending.value = false
    }
  }

  async function stopCurrentTask() {
    if (!active.value || isStoppingTask.value) return
    const selected = view
    const rid = active.value.run_id
    isStoppingTask.value = true
    try {
      const row = await chatAPI.cancel(rid)
      if (selected === view) {
        update(row)
        if (!active.value) closeStream?.()
      }
    } catch (e) {
      if (selected === view) showError(e)
    } finally {
      if (selected === view) isStoppingTask.value = false
    }
  }

  return { sessions, currentSessionId, currentSession, messages, active, demo, error, connected,
    isSending, isLoadingSessions, isStoppingTask, loadSessions, createSession, switchSession, deleteSession,
    submit, stopCurrentTask, detach }
})
