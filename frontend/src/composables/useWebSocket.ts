/** 沿用 CountBot 的单连接、抖动退避、在线重连和销毁清理。每次打开都重新取游标。 */
const BASE_RECONNECT_DELAY = 420
const MAX_RECONNECT_DELAY = 5000

interface Options {
  path: () => string
  onData: (data: string) => void
  recover: () => Promise<void>
  connection: (live: boolean) => void
}

export function useWebSocket(options: Options) {
  let socket: WebSocket | null = null
  let reconnectTimer: number | null = null
  let attempts = 0
  let disposed = false
  let recovering = false

  function getReconnectDelay(attempt: number): number {
    const base = Math.min(
      BASE_RECONNECT_DELAY * Math.pow(2, Math.max(attempt - 1, 0)),
      MAX_RECONNECT_DELAY,
    )
    return Math.round(base + base * 0.2 * Math.random())
  }

  function clearReconnectTimer() {
    if (reconnectTimer !== null) {
      window.clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
  }

  function closeSocket() {
    const old = socket
    socket = null
    old?.close()
  }

  function scheduleReconnect() {
    if (disposed || reconnectTimer !== null || recovering) return
    options.connection(false)
    reconnectTimer = window.setTimeout(attemptReconnect, getReconnectDelay(++attempts))
  }

  async function attemptReconnect() {
    clearReconnectTimer()
    if (disposed || recovering) return
    recovering = true
    try {
      await options.recover()
    } finally {
      recovering = false
      if (!disposed) openSocket()
    }
  }

  function openSocket() {
    if (disposed || socket) return
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const current = new WebSocket(`${protocol}//${window.location.host}${options.path()}`)
    socket = current
    current.onopen = () => {
      if (current === socket) options.connection(true)
    }
    current.onmessage = (event) => {
      if (current !== socket) return
      attempts = 0
      options.onData(event.data)
    }
    current.onclose = () => {
      if (current !== socket) return
      socket = null
      scheduleReconnect()
    }
  }

  function handleOnline() {
    if (!socket) void attemptReconnect()
  }

  function handleOffline() {
    closeSocket()
    scheduleReconnect()
  }

  function handleVisibilityChange() {
    if (!document.hidden) handleOnline()
  }

  window.addEventListener('online', handleOnline)
  window.addEventListener('offline', handleOffline)
  document.addEventListener('visibilitychange', handleVisibilityChange)
  openSocket()
  return () => {
    disposed = true
    clearReconnectTimer()
    closeSocket()
    window.removeEventListener('online', handleOnline)
    window.removeEventListener('offline', handleOffline)
    document.removeEventListener('visibilitychange', handleVisibilityChange)
  }
}
