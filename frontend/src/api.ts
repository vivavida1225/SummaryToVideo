import type { EditorAttempt, InfoXPrepareInput, InfoXRun, Job, MyassetSource, SessionInfo, SourceFile } from './types'
import type { DownloadRecord, PublicationRecord, PublishInput, RerenderInput, PublishCharge } from './types'

interface ApiErrorBody {
  detail?: string
  job_id?: string
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly jobId?: string,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

let appToken = ''

async function parseError(response: Response): Promise<never> {
  let body: ApiErrorBody = {}
  try {
    body = (await response.json()) as ApiErrorBody
  } catch {
    // A useful fallback is provided below for non-JSON server failures.
  }
  throw new ApiError(body.detail?.trim() || `요청을 처리하지 못했습니다. (${response.status})`, response.status, body.job_id)
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('X-App-Token', appToken)
  if (init.body !== undefined) headers.set('Content-Type', 'application/json')
  const response = await fetch(path, { ...init, headers })
  if (!response.ok) return parseError(response)
  return response.json() as Promise<T>
}

export async function bootstrapSession(): Promise<SessionInfo> {
  const response = await fetch('/api/session')
  if (!response.ok) return parseError(response)
  const session = (await response.json()) as SessionInfo
  appToken = session.token
  return session
}

export const api = {
  manualReviewInfox(id: string, expected_version: number): Promise<InfoXRun> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/manual-review`, {
      method: 'POST', body: JSON.stringify({ expected_version }),
    })
  },
  infoxDownloads(id: string) {
    return request<{ downloads: DownloadRecord[] }>(`/api/infox-publications/${id}/downloads`)
  },
  startInfoxDownload(id: string, input: { intent_id: string; kind: 'video' | 'all' }) {
    return request<DownloadRecord>(`/api/infox-publications/${id}/downloads`, { method: 'POST', body: JSON.stringify(input) })
  },
  retryInfoxDownload(id: string, intentId: string) {
    return request<DownloadRecord>(`/api/infox-downloads/${id}/retry`, { method: 'POST', body: JSON.stringify({ intent_id: intentId }) })
  },
  startInfoxPublication(runId: string, input: PublishInput): Promise<PublicationRecord> {
    return request(`/api/infox-runs/${encodeURIComponent(runId)}/publications`, { method: 'POST', body: JSON.stringify(input) })
  },
  latestInfoxPublication(runId: string): Promise<{ publication: PublicationRecord | null }> {
    return request(`/api/infox-runs/${encodeURIComponent(runId)}/publications`)
  },
  rerenderInfoxPublication(runId: string, input: RerenderInput): Promise<PublicationRecord> {
    return request(`/api/infox-runs/${encodeURIComponent(runId)}/publications/rerender`, { method:'POST', body:JSON.stringify(input) })
  },
  infoxPublicationHistory(runId: string): Promise<{ publications: PublicationRecord[] }> {
    return request(`/api/infox-runs/${encodeURIComponent(runId)}/publications/history`)
  },
  infoxPublication(id: string): Promise<PublicationRecord> {
    return request(`/api/infox-publications/${encodeURIComponent(id)}`)
  },
  copyInfoxPublicationLink(id: string): Promise<PublicationRecord> {
    return request(`/api/infox-publications/${encodeURIComponent(id)}/copy-link`, { method: 'POST', body: '{}' })
  },
  infoxPublicationPreview(runId: string): Promise<PublishCharge> {
    return request(`/api/infox-runs/${encodeURIComponent(runId)}/publications/preview`)
  },
  latestEditor(id: string): Promise<{ attempt: EditorAttempt | null }> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/editor-attempts`)
  },
  claimEditor(id: string, body: { attempt_id: string; mode: 'automatic' | 'manual'; tab_state: 'created' | 'blocked' }): Promise<{ claimed: boolean; attempt: EditorAttempt }> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/editor-attempts`, { method: 'POST', body: JSON.stringify(body) })
  },
  updateEditor(id: string, attempt: string, body: { expected_version: number; state: string }): Promise<EditorAttempt> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/editor-attempts/${encodeURIComponent(attempt)}`, { method: 'POST', body: JSON.stringify(body) })
  },
  planInfox(id: string): Promise<InfoXRun> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/replacement-plan`, { method: 'POST' })
  },

  auditInfox(id: string): Promise<InfoXRun> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/audit`, { method: 'POST' })
  },

  startInfox(id: string): Promise<InfoXRun> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/start`, { method: 'POST' })
  },

  saveInfox(id: string): Promise<InfoXRun> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}/save-assets`, { method: 'POST' })
  },

  prepareInfox(id: string, input: InfoXPrepareInput): Promise<InfoXRun> {
    return request(`/api/jobs/${encodeURIComponent(id)}/infox-runs`, { method: 'POST', body: JSON.stringify(input) })
  },

  async latestInfox(id: string): Promise<InfoXRun | null> {
    const result = await request<{ run: InfoXRun | null }>(`/api/jobs/${encodeURIComponent(id)}/infox-runs`)
    return result.run ?? null
  },

  infoxRun(id: string): Promise<InfoXRun> {
    return request(`/api/infox-runs/${encodeURIComponent(id)}`)
  },

  myassetSource(baseDate: string, gubun: number): Promise<MyassetSource> {
    return request('/api/sources/myasset', { method: 'POST', body: JSON.stringify({ base_date: baseDate, gubun }) })
  },

  takeMyassetStartupSource(): Promise<MyassetSource | null> {
    return request('/api/sources/myasset/startup', { method: 'POST' })
  },

  async files(): Promise<SourceFile[]> {
    const response = await request<{ files: SourceFile[] }>('/api/files')
    return response.files
  },

  clipboard(): Promise<{ text: string; format: 'text' | 'html' }> {
    return request('/api/clipboard/read', { method: 'POST' })
  },

  createJob(source: ({ html: string; source_date?: string } | { file_path: string }) & { model?: string; transcribe_numbers: boolean }): Promise<Job> {
    return request('/api/jobs', { method: 'POST', body: JSON.stringify(source) })
  },

  job(id: string): Promise<Job> {
    return request(`/api/jobs/${encodeURIComponent(id)}`)
  },

  saveCompressed(id: string, text: string, revision: number): Promise<Job> {
    return request(`/api/jobs/${encodeURIComponent(id)}/compressed`, {
      method: 'POST', body: JSON.stringify({ text, revision }),
    })
  },

  retry(id: string, model?: string): Promise<Job> {
    return request(`/api/jobs/${encodeURIComponent(id)}/retry`, { method: 'POST', body: JSON.stringify({ model }) })
  },

  copy(id: string, stage: 'serialized' | 'compressed'): Promise<{ ok: true }> {
    return request(`/api/jobs/${encodeURIComponent(id)}/copy`, {
      method: 'POST',
      body: JSON.stringify({ stage }),
    })
  },

  async artifact(id: string, name: 'serialized.txt' | 'compressed.txt'): Promise<Blob> {
    const response = await fetch(`/api/jobs/${encodeURIComponent(id)}/artifacts/${name}`, {
      headers: { 'X-App-Token': appToken },
    })
    if (!response.ok) return parseError(response)
    return response.blob()
  },
}
