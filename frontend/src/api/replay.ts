/** GitHub Pages 只播放由 scripts.record_pages 采集的 FM-001 快照，不接受任意问题。 */
import type { Demo, Evidence, Report, RequestBody, Run, Sample, Scenario, Session } from '@/types/chat'
import { running } from '@/modules/chat/runtime/chatStreamReducer'
import { ApiError } from './client'
import type { chatAPI } from './endpoints'

type Clip = Sample | Scenario | 'follow' | 'trace'
interface Recording {
  frames: Omit<Run, 'session_id' | 'run_id' | 'created_at'>[]
  report?: Omit<Report, 'run_id'>
  facts?: Record<string, Omit<Evidence, 'run_id'>>
}
interface Library { info: Demo, recordings: Record<Clip, Recording> }
interface Playback {
  id: string
  clip: Clip
  started: number
  retry: string | null
  stoppedAt?: number
}
interface LocalSession extends Session { plays: Playback[] }

const key = 'factorymind.replay.v1'
const period = 520
const unavailable = () => new ApiError('未找到这条回放记录。', 404)
const publicSession = ({ id, name, updated_at }: LocalSession): Session => ({ id, name, updated_at })
const now = () => new Date().toISOString()
let library: Library
let sessions: LocalSession[] = []

async function open() {
  if (library) return
  const response = await fetch('./replay.json', { credentials: 'omit' })
  if (!response.ok) throw new ApiError('无法读取演示数据，请刷新页面。', response.status)
  const data: Library = await response.json()
  const saved = JSON.parse(sessionStorage.getItem(key) ?? '[]') as LocalSession[]
  sessions = saved.filter(s => s.plays.every(p => Object.hasOwn(data.recordings, p.clip)))
  library = data
}

function save() {
  sessionStorage.setItem(key, JSON.stringify(sessions))
}

function sessionFor(id: string) {
  const session = sessions.find(s => s.id === id)
  if (!session) throw unavailable()
  return session
}

function snapshot(session: LocalSession, play: Playback): Run {
  const frames = library.recordings[play.clip].frames
  const elapsed = Math.max(0, (play.stoppedAt ?? Date.now()) - play.started)
  const frame = frames[Math.min(frames.length - 1, Math.floor(elapsed / period))]
  const state = {
    ...frame, session_id: session.id, session_name: session.name, run_id: play.id,
    created_at: new Date(play.started).toISOString(), retry_of: play.retry,
  }
  if (play.stoppedAt === undefined) return state
  return {
    ...state, status: 'cancelled', seq: frames.length + 1, has_report: false, notice: '回放已停止。',
    steps: state.steps.map(step => running(step.status) ? { ...step, status: 'cancelled' } : step),
  }
}

function find(id: string) {
  for (const session of sessions) {
    const play = session.plays.find(p => p.id === id)
    if (play) return { play, run: snapshot(session, play), recording: library.recordings[play.clip] }
  }
  throw unavailable()
}

function select(body: RequestBody, session: LocalSession): Clip {
  if (body.retry_of) {
    const { run, play } = find(body.retry_of)
    if (run.session_id !== session.id || run.question !== body.question ||
      !['partial', 'failed', 'cancelled'].includes(run.status)) throw unavailable()
    if (play.clip === 'conflict') return 'u1'
    if (play.clip === 'alarm-error' || play.clip === 'alarm-timeout') return 'u2'
    return play.clip
  }
  if (body.sample_id && Object.hasOwn(library.recordings, body.sample_id)) return body.sample_id
  for (const id of ['follow', 'trace'] as const) {
    if (body.question === library.recordings[id].frames[0].question) return id
  }
  throw new ApiError('此版本只支持已录制的场景。', 400)
}

export const replayAPI: typeof chatAPI = {
  async getSessions() {
    await open()
    return { ...library.info, sessions: sessions.map(publicSession) }
  },
  async createSession() {
    const session = { id: crypto.randomUUID(), name: '新会话', updated_at: now(), plays: [] }
    sessions.unshift(session)
    save()
    return { ...library.info, session: publicSession(session) }
  },
  async deleteSession(id) {
    if (sessionFor(id).plays.some(p => running(find(p.id).run.status))) {
      throw new ApiError('请先停止该会话的回放。', 409)
    }
    sessions = sessions.filter(s => s.id !== id)
    save()
  },
  async getMessages(id) {
    const s = sessionFor(id)
    return { session: publicSession(s), messages: s.plays.map(p => snapshot(s, p)) }
  },
  async submit(body) {
    const s = sessionFor(body.session_id)
    const existing = s.plays.find(p => p.id === body.client_request_id)
    if (existing) return snapshot(s, existing)
    const last = s.plays.at(-1)
    if (last && running(snapshot(s, last).status)) throw new ApiError('已有回放正在进行。', 409)
    const clip = select(body, s)
    if (!last) s.name = library.recordings[clip].frames[0].session_name
    s.updated_at = now()
    const play = { clip, id: body.client_request_id, started: Date.now(), retry: body.retry_of ?? null }
    s.plays.push(play)
    sessions = [s, ...sessions.filter(other => other.id !== s.id)]
    save()
    return snapshot(s, play)
  },
  async getRun(id) { return find(id).run },
  async cancel(id) {
    const { play, run } = find(id)
    if (!running(run.status)) return run
    play.stoppedAt = Date.now()
    save()
    return find(id).run
  },
  async getReport(id) {
    const { recording, run } = find(id)
    if (!run.has_report || !recording.report) throw unavailable()
    return { ...recording.report, run_id: id }
  },
  async getEvidence(id, eid) {
    const { recording, run } = find(id)
    if (!run.has_report || !recording.facts || !Object.hasOwn(recording.facts, eid)) throw unavailable()
    return { ...recording.facts[eid], run_id: id }
  },
}
