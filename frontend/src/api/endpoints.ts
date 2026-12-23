import { request } from './client'
import type { Demo, Session, Run, Report, Evidence, RequestBody } from '@/types/chat'

const id = encodeURIComponent
export const chatAPI = {
  getSessions: () => request<Demo & { sessions: Session[] }>('sessions'),
  createSession: () => request<Demo & { session: Session }>('sessions', 'POST', {}),
  deleteSession: (sid: string) => request<void>(`sessions/${id(sid)}`, 'DELETE'),
  getMessages: (sid: string) => request<{ session: Session, messages: Run[] }>(`sessions/${id(sid)}/messages`),
  submit: (body: RequestBody) => request<Run>('runs', 'POST', body),
  getRun: (rid: string) => request<Run>(`runs/${id(rid)}`),
  cancel: (rid: string) => request<Run>(`runs/${id(rid)}/cancel`, 'POST'),
  getReport: (rid: string) => request<Report>(`runs/${id(rid)}/report`),
  getEvidence: (rid: string, eid: string) => request<Evidence>(`runs/${id(rid)}/evidence/${id(eid)}`),
}
