/** 同源请求沿用上游的超时和错误转换。重连只读快照，POST 的重放由请求键管理。 */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
  }
}

export async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  let response: Response
  try {
    response = await fetch('/api/v1/' + path, {
      method,
      headers: body ? { 'Content-Type': 'application/json' } : {},
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: AbortSignal.timeout(15_000),
    })
  } catch {
    throw new ApiError('连接暂时中断，请检查网络后重试。', 0)
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new ApiError(response.status < 500 && typeof data?.detail === 'string'
      ? data.detail : '服务暂不可用，请稍后重试。', response.status)
  }
  if (response.status === 204) return undefined as T
  return response.json()
}
