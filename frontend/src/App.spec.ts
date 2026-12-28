import { fireEvent, render, screen, waitFor } from '@testing-library/vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import App from './App.vue'
import type { Job } from './types'

const session = {
  token: 'session-token', model: 'gpt-6.2-sol', configured_keys: [1, 3],
  configured_keys_by_provider: { gemini: [1, 3], openai: [1] },
  models: [
    { id: 'gpt-6.2-sol', label: 'GPT 6.2 Sol', provider: 'openai' },
    { id: 'gpt-6.1-terra', label: 'GPT 6.1 Terra', provider: 'openai' },
    { id: 'gpt-6-luna', label: 'GPT 6 Luna', provider: 'openai' },
    { id: 'gemini-3.8-flash', label: 'Gemini 3.8 Flash', provider: 'gemini' },
    { id: 'gemini-3.6-flash', label: 'Gemini 3.6 Flash', provider: 'gemini' },
    { id: 'gemini-3.5-flash-lite', label: 'Gemini 3.5 Flash-Lite', provider: 'gemini' },
  ],
}

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: 'job-1',
    parent_id: null,
    state: 'queued',
    source: 'clipboard',
    created_at: '2026-09-11T00:00:00Z',
    elapsed_seconds: 0,
    attempt: 0,
    max_attempts: 3,
    key_number: null,
    retry_at: null,
    serialized: null,
    compressed: null,
    scene_count: null,
    body_char_count: null,
    warnings: [],
    error: null,
    output_dir: 'outputs/job-1',
    events: [{ at: '2026-09-11T00:00:00Z', message: '작업 대기 중' }],
    ...overrides,
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function makeInfoxRun(revision = 0, text = '원본') {
  return { id: 'a'.repeat(32), stage: 'prepared', version: 0, requires_reconciliation: false,
    snapshot: { revision, text, scenes: [{ text }], settings: { title: '시황 영상', template_id: 1786,
      voice_id: 'e9d18b28-937c-42ae-8fe0-de92517c233f', voice_speed: '1.0', auto_replace: true } },
    project: { state: 'not_sent' }, generation: { state: 'not_sent' }, video_id: null, task_id: null }
}

function requestPath(input: RequestInfo | URL): string {
  return typeof input === 'string' ? input : input instanceof URL ? input.pathname : new URL(input.url).pathname
}

function requestInit(input: RequestInfo | URL, init?: RequestInit): RequestInit {
  return input instanceof Request ? { method: input.method, headers: input.headers, body: input.body } : (init ?? {})
}

function installBootstrapFetch(extra: (path: string, init: RequestInit) => Response | Promise<Response>) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = requestPath(input)
    if (path === '/api/session') return jsonResponse(session)
    if (path === '/api/files') return jsonResponse({ files: [{ path: '오늘 시장.html', size: 2048 }] })
    if (path === '/api/clipboard/read') return jsonResponse({ text: '<article>오늘의 시장</article>', format: 'html' })
    return extra(path, requestInit(input, init))
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

async function finishBootstrap() {
  await screen.findByRole('heading', { name: '영상 원고 만들기' })
  await waitFor(() => expect(screen.getByRole('button', { name: '변환 및 1분 압축' })).toBeEnabled())
}

describe('App', () => {
  function titleForm(run: ReturnType<typeof makeInfoxRun> | null = null,
    onPrepare?: (body: Record<string, unknown>) => Response) {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-11-01T16:00:00Z'))
    return installBootstrapFetch((path, init) => {
      if (path.endsWith('/editor-attempts')) return jsonResponse({ attempt:null })
      if (path.endsWith('/infox-runs')) {
        if (init.method === 'POST' && onPrepare) return onPrepare(JSON.parse(String(init.body)))
        return jsonResponse({ run })
      }
      if (path === '/api/jobs/job-1') return jsonResponse(makeJob({ state:'completed', compressed:'원본', revision:0 }))
      throw new Error(`unexpected ${path}`)
    })
  }

  it('오늘 날짜 기본 제목을 채우고 개별 수정 제목으로 전송본을 확정한다', async () => {
    let prepared: Record<string, unknown> | undefined
    titleForm(null, body => {
      prepared = body
      const run = makeInfoxRun()
      run.snapshot.settings.title = (body.settings as {title:string}).title
      return jsonResponse(run)
    })
    render(App)
    const title = await screen.findByRole('textbox', { name:'InfoX 영상 제목' })
    await waitFor(() => expect(title).toBeEnabled())
    expect(title).toHaveValue('1102_시황영상')
    await fireEvent.update(title, '이번 영상만 다른 제목')
    await fireEvent.click(screen.getByRole('button', { name:'InfoX 영상 제작 시작' }))
    await waitFor(() => expect(prepared?.settings).toMatchObject({ title:'이번 영상만 다른 제목' }))
    expect(localStorage.getItem('market-compressor.infox-title-template')).toBe(null)
  }, 15000)

  it('UI에서 기본 형식을 저장하고 다음 날 복원하면 날짜를 새로 채운다', async () => {
    titleForm()
    const view = render(App)
    const title = await screen.findByRole('textbox', { name:'InfoX 영상 제목' })
    await waitFor(() => expect(title).toBeEnabled())
    await fireEvent.click(screen.getByText('기본 제목 설정', { exact:true }))
    await fireEvent.update(screen.getByRole('textbox', { name:'기본 제목 형식' }), 'MMDD_장마감')
    await fireEvent.click(screen.getByRole('button', { name:'기본값 저장 및 현재 제목에 적용' }))
    expect(localStorage.getItem('market-compressor.infox-title-template')).toBe('MMDD_장마감')
    expect(title).toHaveValue('1102_장마감')
    view.unmount()
    vi.setSystemTime(new Date('2026-11-02T16:00:00Z'))
    render(App)
    const restored = await screen.findByRole('textbox', { name:'InfoX 영상 제목' })
    await waitFor(() => expect(restored).toBeEnabled())
    expect(restored).toHaveValue('1103_장마감')
  })

  it('저장된 기본 형식이 있어도 기존 확정 제목을 복원하고 기본값 저장만으로 재확정하지 않는다', async () => {
    localStorage.setItem('market-compressor.infox-title-template', 'MMDD_장마감')
    const run = makeInfoxRun()
    run.snapshot.settings.title = '이전에 확정한 제목'
    const requests = titleForm(run)
    render(App)
    const title = await screen.findByRole('textbox', { name:'InfoX 영상 제목' })
    await waitFor(() => expect(title).toHaveValue('이전에 확정한 제목'))
    await fireEvent.click(screen.getByText('기본 제목 설정', { exact:true }))
    expect(screen.getByRole('textbox', { name:'기본 제목 형식' })).toHaveValue('MMDD_장마감')
    await fireEvent.update(screen.getByRole('textbox', { name:'기본 제목 형식' }), 'MMDD_오전시황')
    await fireEvent.click(screen.getByRole('button', { name:'기본값 저장 및 현재 제목에 적용' }))
    expect(title).toHaveValue('1102_오전시황')
    expect(screen.getByText(/확정 대본 버전 0 · 1장면 · 이전에 확정한 제목/)).toBeVisible()
    expect(requests.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(0)
  })

  it('응답 유실 요청을 복원할 때 저장된 기본값보다 원래 요청 제목을 우선한다', async () => {
    localStorage.setItem('market-compressor.infox-title-template', 'MMDD_장마감')
    let prepared: Record<string, unknown> | undefined
    titleForm(null, body => { prepared = body; return jsonResponse(makeInfoxRun()) })
    sessionStorage.setItem('market-compressor.infox-pending.job-1', JSON.stringify({
      intent_id:'11111111-1111-4111-8111-111111111111', revision:3,
      settings:{ title:'유실 요청의 원래 제목', auto_replace:true }, review_confirmed:false, new_run:false,
    }))
    render(App)
    const button = await screen.findByRole('button', { name:'확정 결과 다시 확인' })
    await waitFor(() => expect(button).toBeEnabled())
    expect(screen.getByRole('textbox', { name:'InfoX 영상 제목' })).toHaveValue('유실 요청의 원래 제목')
    await fireEvent.click(screen.getByText('기본 제목 설정', { exact:true }))
    expect(screen.getByRole('button', { name:'기본값 저장 및 현재 제목에 적용' })).toBeDisabled()
    await fireEvent.click(button)
    await waitFor(() => expect(prepared?.settings).toMatchObject({ title:'유실 요청의 원래 제목' }))
  })

  it('기본값 저장이 차단되면 실패를 알리고 현재 제목을 덮지 않는다', async () => {
    titleForm()
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('blocked', 'SecurityError') })
    render(App)
    const title = await screen.findByRole('textbox', { name:'InfoX 영상 제목' })
    await waitFor(() => expect(title).toBeEnabled())
    await fireEvent.click(screen.getByText('기본 제목 설정', { exact:true }))
    await fireEvent.update(screen.getByRole('textbox', { name:'기본 제목 형식' }), 'MMDD_장마감')
    await fireEvent.click(screen.getByRole('button', { name:'기본값 저장 및 현재 제목에 적용' }))
    expect(screen.getByText('기본 제목을 저장하지 못했습니다. 브라우저 저장소를 확인하세요.')).toBeVisible()
    expect(title).toHaveValue('1102_시황영상')
  })

  it('저장 요청 응답 유실은 GET으로 확인하고 저장 완료·재생 미확인을 표시한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const run = { ...makeInfoxRun(), stage: 'replacement_planned', replacement_plan: { state: 'ready', selections: [] },
      asset_audit: { state: 'completed', items: [], issues: [] } }
    let posts = 0
    installBootstrapFetch((path) => {
      if (path.endsWith('/save-assets')) { posts++; throw new TypeError('Failed to fetch') }
      if (path === `/api/infox-runs/${run.id}`) return jsonResponse({ ...run, stage: 'ready_for_editor', tracking_active: false,
        asset_save: { state: 'saved_verified', receipt_state: 'accepted' } })
      if (path.endsWith('/infox-runs')) return jsonResponse({ run })
      if (path === '/api/jobs/job-1') return jsonResponse(makeJob({ state: 'completed', compressed: '원본', revision: 0 }))
      throw new Error(`unexpected ${path}`)
    })
    render(App)
    const button = await screen.findByRole('button', { name: '검증한 교체 계획 서버 저장' })
    await waitFor(() => expect(button).toBeEnabled())
    await fireEvent.click(button)
    await screen.findByText('서버 저장·재조회 검증 완료', {}, { timeout: 4000 })
    expect(screen.queryByText('교체 계획 검증 완료 · 서버에는 저장하지 않았습니다.')).not.toBeInTheDocument()
    expect(screen.queryByText(/교체·저장은 아직 수행하지 않았습니다/)).not.toBeInTheDocument()
    expect(screen.getByText('교체 전 검사 기록입니다. 이후 저장·적용 결과는 아래 검증 상태에서 확인하세요.')).toBeInTheDocument()
    expect(posts).toBe(1)
  })
  it('교체 계획 응답 유실은 POST를 반복하지 않고 고정 후보를 조회한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const run = { ...makeInfoxRun(), stage: 'assets_audited', asset_audit: { state: 'completed', items: [], issues: [] } }
    let posts = 0
    installBootstrapFetch((path) => {
      if (path.endsWith('/replacement-plan')) { posts++; throw new TypeError('Failed to fetch') }
      if (path === `/api/infox-runs/${run.id}`) return jsonResponse({ ...run, stage: 'replacement_planned', tracking_active: false,
        replacement_plan: { state: 'ready', selections: [], checks: { scope_preserved: true, normal_assets_preserved: true,
          layout_preserved: true, timing_preserved: true, references_consistent: true, old_active_references_removed: true } } })
      if (path.endsWith('/infox-runs')) return jsonResponse({ run })
      if (path === '/api/jobs/job-1') return jsonResponse(makeJob({ state: 'completed', compressed: '원본', revision: 0 }))
      throw new Error(`unexpected ${path}`)
    })
    render(App)
    const button = await screen.findByRole('button', { name: '즐겨찾기 교체 계획 만들기' })
    await waitFor(() => expect(button).toBeEnabled())
    await fireEvent.click(button)
    await screen.findByText('교체 계획 검증 완료 · 서버에는 저장하지 않았습니다.', {}, { timeout: 4000 })
    expect(posts).toBe(1)
  })
  it('기존 시안의 에셋 검사 응답 유실은 실행 조회로 복구하고 검사 결과를 표시한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const run = { ...makeInfoxRun(), stage: 'draft_ready', tracking: { completion_seen: true },
      asset_audit: { state: 'not_started', items: [], issues: [] } }
    let audits = 0
    installBootstrapFetch((path) => {
      if (path.endsWith('/audit')) { audits++; throw new TypeError('Failed to fetch') }
      if (path === `/api/infox-runs/${run.id}`) return jsonResponse({ ...run, stage: 'assets_audited', tracking_active: false,
        asset_audit: { state: 'completed', items: [], issues: [] } })
      if (path.endsWith('/infox-runs')) return jsonResponse({ run })
      if (path === '/api/jobs/job-1') return jsonResponse(makeJob({ state: 'completed', compressed: '원본', revision: 0 }))
      throw new Error(`unexpected ${path}`)
    })
    render(App)
    const button = await screen.findByRole('button', { name: '기업 에셋 검사' })
    await waitFor(() => expect(button).toBeEnabled())
    await fireEvent.click(button)
    await screen.findByText('장면별 배치 구조 확인 완료', {}, { timeout: 4000 })
    expect(audits).toBe(1)
    expect(screen.getByRole('button', { name: '배정 에셋 다시 검사' })).toBeEnabled()
  })
  it('InfoX 제작 시작 응답 유실은 POST를 반복하지 않고 실행 조회로 복구한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const run = makeInfoxRun()
    let starts = 0
    let reads = 0
    installBootstrapFetch((path) => {
      if (path.endsWith('/start')) { starts++; throw new TypeError('Failed to fetch') }
      if (path === `/api/infox-runs/${run.id}`) {
        reads++
        return jsonResponse({ ...run, stage: reads === 1 ? 'needs_attention' : 'draft_ready',
          tracking_active: reads === 1 })
      }
      if (path.endsWith('/infox-runs')) return jsonResponse({ run })
      if (path === '/api/jobs/job-1') return jsonResponse(makeJob({ state: 'completed', compressed: '원본', revision: 0 }))
      throw new Error(`unexpected ${path}`)
    })
    render(App)
    const button = await screen.findByRole('button', { name: '확정본으로 제작 계속' })
    await waitFor(() => expect(button).toBeEnabled())
    await fireEvent.click(button)
    await screen.findByText('시안 준비 확인 · 에셋 검사를 시작할 수 있습니다.', {}, { timeout: 5000 })
    expect(starts).toBe(1)
    expect(reads).toBe(2)
  })
  it('InfoX 제작은 확정 실행 ID로 시안 준비를 조회하고 수기 전환 전에는 직접 편집 링크를 숨긴다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const run = makeInfoxRun()
    let started = false
    let starts = 0
    const fetchMock = installBootstrapFetch((path, init) => {
      if (path.endsWith('/start')) {
        starts++
        started = true
        return jsonResponse({ ...run, stage: 'creating_project' }, 202)
      }
      if (path === `/api/infox-runs/${run.id}`) return jsonResponse({ ...run, stage: 'draft_ready',
        video_id: 'video-1', task_id: 'task-1', editor_url: 'https://infox2.infomaxai.com/studio/library/videos/video-1?chatboxView=script',
        tracking: { completion_seen: true, task_status: 'completed', progress: 100 } })
      if (path.endsWith('/infox-runs')) return jsonResponse({ run })
      if (path === '/api/jobs/job-1') return jsonResponse(makeJob({ state: 'completed', compressed: '원본', revision: 0 }))
      throw new Error(`unexpected ${path} ${init.method}`)
    })
    render(App)
    const button = await screen.findByRole('button', { name: '확정본으로 제작 계속' })
    await waitFor(() => expect(button).toBeEnabled())
    expect(started).toBe(false)
    await fireEvent.click(button)
    await screen.findByText('시안 준비 확인 · 에셋 검사를 시작할 수 있습니다.', {}, { timeout: 4000 })
    expect(starts).toBe(1)
    expect(screen.queryByRole('link', { name: 'InfoX 편집 화면 수동 열기' })).not.toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([input]) => requestPath(input).includes('/infox-runs/'))).toBe(true)
  })
  it('InfoX 확정은 편집 저장 후 최신 revision을 사용하며 중복 클릭을 막는다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const original = makeJob({ state: 'completed', compressed: '원본', revision: 0 })
    let save!: (response: Response) => void
    let prepare!: (response: Response) => void
    const requests: Array<Record<string, unknown>> = []
    const fetchMock = installBootstrapFetch((path, init) => {
      if (path.endsWith('/compressed')) return new Promise(resolve => { save = resolve })
      if (path.endsWith('/infox-runs')) {
        if (init.method !== 'POST') return jsonResponse({ run: null })
        requests.push(JSON.parse(String(init.body)))
        return new Promise(resolve => { prepare = resolve })
      }
      return jsonResponse(original)
    })
    render(App)
    const input = await screen.findByRole('textbox', { name: '압축 결과' })
    await waitFor(() => expect(input).not.toHaveAttribute('readonly'))
    await fireEvent.update(input, '최신 편집')
    const button = await screen.findByRole('button', { name: 'InfoX 영상 제작 시작' })
    await fireEvent.click(button)
    await fireEvent.click(button)
    expect(requests).toHaveLength(0)
    save(jsonResponse({ ...original, compressed: '최신 편집', revision: 1, edited_at: 'now' }))
    await waitFor(() => expect(requests).toHaveLength(1))
    expect(requests[0]).toMatchObject({ revision: 1, review_confirmed: false })
    expect(typeof requests[0].intent_id).toBe('string')
    prepare(jsonResponse(makeInfoxRun(1, '최신 편집'), 201))
    expect(await screen.findByText('전송본이 확정되었습니다.')).toBeInTheDocument()
    const post = fetchMock.mock.calls.find(([path, init]) => requestPath(path).endsWith('/infox-runs') && init?.method === 'POST')
    expect(new Headers(post?.[1]?.headers).get('X-App-Token')).toBe('session-token')
  })

  it.each(['composition', 'save_failure', 'revision_conflict'])('InfoX 확정은 %s 상태에서 실행 기록을 만들지 않는다', async mode => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const original = makeJob({ state: 'completed', compressed: '원본', revision: 0 })
    let prepares = 0
    installBootstrapFetch((path, init) => {
      if (path.endsWith('/compressed')) return jsonResponse({ detail: '저장 거절' }, mode === 'revision_conflict' ? 409 : 503)
      if (path.endsWith('/infox-runs')) {
        if (init.method === 'POST') prepares++
        return jsonResponse({ run: null })
      }
      return jsonResponse(original)
    })
    render(App)
    const input = await screen.findByRole('textbox', { name: '압축 결과' })
    await waitFor(() => expect(input).not.toHaveAttribute('readonly'))
    if (mode === 'composition') await fireEvent.compositionStart(input)
    await fireEvent.update(input, '수정 중')
    const button = screen.getByRole('button', { name: 'InfoX 영상 제작 시작' })
    await fireEvent.click(button)
    await waitFor(() => expect(button).not.toHaveTextContent('준비하는 중'))
    expect(prepares).toBe(0)
    expect(input).toHaveValue('수정 중')
  })

  it('검토 필요 대본은 명시적 확인이 있어야 InfoX 전송본을 확정한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const job = makeJob({ state: 'needs_review', compressed: '검토 대본', validation_issues: ['한자 포함'] })
    let body: Record<string, unknown> | undefined
    installBootstrapFetch((path, init) => {
      if (path.endsWith('/infox-runs')) {
        if (init.method !== 'POST') return jsonResponse({ run: null })
        body = JSON.parse(String(init.body))
        return jsonResponse(makeInfoxRun(0, '검토 대본'), 201)
      }
      return jsonResponse(job)
    })
    render(App)
    const checkbox = await screen.findByRole('checkbox', { name: '검토 사유를 확인하고 이 대본을 사용합니다' })
    const button = screen.getByRole('button', { name: 'InfoX 영상 제작 시작' })
    expect(button).toBeDisabled()
    await waitFor(() => expect(checkbox).toBeEnabled())
    await fireEvent.click(checkbox)
    await waitFor(() => expect(button).toBeEnabled())
    await fireEvent.click(button)
    await waitFor(() => expect(body?.review_confirmed).toBe(true))
    expect(screen.getByText('한자 포함')).toBeInTheDocument()
  })

  it('InfoX 응답 유실 후 새 편집이 있어도 같은 intent와 revision으로 결과를 확인한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const job = makeJob({ state: 'completed', compressed: '원본', revision: 0 })
    const requests: Array<Record<string, unknown>> = []
    installBootstrapFetch((path, init) => {
      if (path.endsWith('/compressed')) return jsonResponse({ ...job, compressed: '추가 편집', revision: 1, edited_at: 'now' })
      if (path.endsWith('/infox-runs')) {
        if (init.method !== 'POST') return jsonResponse({ run: null })
        requests.push(JSON.parse(String(init.body)))
        if (requests.length === 1) throw new TypeError('network disconnected')
        return jsonResponse(makeInfoxRun(), 200)
      }
      return jsonResponse(job)
    })
    render(App)
    await waitFor(() => expect(screen.getByRole('button', { name: 'InfoX 영상 제작 시작' })).toBeEnabled())
    await fireEvent.click(screen.getByRole('button', { name: 'InfoX 영상 제작 시작' }))
    const retry = await screen.findByRole('button', { name: '확정 결과 다시 확인' })
    await fireEvent.update(screen.getByRole('textbox', { name: '압축 결과' }), '추가 편집')
    await fireEvent.click(retry)
    await waitFor(() => expect(requests).toHaveLength(2))
    expect(requests[1]).toEqual(requests[0])
    expect(await screen.findByText('현재 편집본 또는 설정이 확정본과 다릅니다.')).toBeInTheDocument()
  })

  it('복원한 InfoX 실행은 조회만 하며 불명확한 접수를 다시 보내지 않는다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    let posts = 0
    installBootstrapFetch((path, init) => {
      if (path.endsWith('/infox-runs')) {
        if (init.method === 'POST') posts++
        return jsonResponse({ run: { ...makeInfoxRun(), stage: 'creating_project', requires_reconciliation: true } })
      }
      return jsonResponse(makeJob({ state: 'completed', compressed: '원본' }))
    })
    render(App)
    expect(await screen.findByText('접수 여부 확인이 필요합니다. 기존 실행은 다시 전송하지 않습니다.')).toBeInTheDocument()
    expect(posts).toBe(0)
  })

  it('InfoX 응답 유실 후 새로고침하고 대본을 비워도 원래 요청 결과를 확인할 수 있다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const pending = { intent_id: 'b'.repeat(32), revision: 0, settings: { title: '이전 제목', auto_replace: true },
      review_confirmed: false, new_run: false }
    sessionStorage.setItem('market-compressor.infox-pending.job-1', JSON.stringify(pending))
    let sent: unknown
    installBootstrapFetch((path, init) => {
      if (path.endsWith('/infox-runs')) {
        if (init.method !== 'POST') return jsonResponse({ run: null })
        sent = JSON.parse(String(init.body))
        return jsonResponse(makeInfoxRun())
      }
      return jsonResponse(makeJob({ state: 'completed', compressed: '', revision: 1 }))
    })
    render(App)
    const button = await screen.findByRole('button', { name: '확정 결과 다시 확인' })
    await waitFor(() => expect(button).toBeEnabled())
    await fireEvent.click(button)
    await waitFor(() => expect(sent).toEqual(pending))
  })

  it('InfoX 실행 복원 중에는 제목과 대체 설정 편집을 잠근다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    let restore!: (response: Response) => void
    installBootstrapFetch(path => {
      if (path.endsWith('/infox-runs')) return new Promise(resolve => { restore = resolve })
      return jsonResponse(makeJob({ state: 'completed', compressed: '원본' }))
    })
    render(App)
    await waitFor(() => expect(screen.getByRole('combobox', { name: '시작 모델' })).toBeEnabled())
    const title = screen.getByRole('textbox', { name: 'InfoX 영상 제목' })
    const replace = screen.getByRole('checkbox', { name: '즐겨찾기 영상 자동 배치 사용' })
    expect(title).toBeDisabled()
    expect(replace).toBeDisabled()
    restore(jsonResponse({ run: makeInfoxRun() }))
    await waitFor(() => expect(title).toBeEnabled())
    expect(replace).toBeEnabled()
  })
  it('선택한 공급자의 키 상태를 표시한다', async () => {
    installBootstrapFetch(() => jsonResponse({}, 404))
    render(App)
    await finishBootstrap()
    expect(screen.getByText('OpenAI 키 1')).toBeInTheDocument()
    const select = screen.getByRole('combobox', { name: '시작 모델' })
    await fireEvent.update(select, 'gemini-3.6-flash')
    expect(screen.getByText('Gemini 키 1 · 3')).toBeInTheDocument()
    await fireEvent.update(select, 'gpt-6-luna')
    expect(screen.getByText('OpenAI 키 1')).toBeInTheDocument()
  })

  it('OpenAI 키가 없으면 Gemini 키를 표시하지 않는다', async () => {
    const fetchMock = installBootstrapFetch(() => jsonResponse({}, 404))
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      const path = requestPath(input)
      if (path === '/api/session') return jsonResponse({ ...session,
        configured_keys_by_provider: { gemini: [1, 3], openai: [] } })
      if (path === '/api/files') return jsonResponse({ files: [] })
      return jsonResponse({ text: '<article>원문</article>', format: 'html' })
    })
    render(App)
    await finishBootstrap()
    expect(screen.getByText('OpenAI 키 없음')).toBeInTheDocument()
    expect(screen.queryByText('Gemini 키 1 · 3')).not.toBeInTheDocument()
  })

  it('GPT 요청 중에는 공급자 중립 진행 제목을 표시한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    installBootstrapFetch(() => jsonResponse(makeJob({ state: 'requesting', model: 'gpt-6.2-sol' })))
    render(App)
    expect(await screen.findByRole('heading', { name: '모델 응답을 기다리는 중' })).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: '시작 모델' })).toBeDisabled()
  })

  it('수치 전사 옵션은 기본으로 켜져 있고 저장한 선택을 일반 변환 요청에 보낸다', async () => {
    const fetchMock = installBootstrapFetch(path => path === '/api/jobs'
      ? jsonResponse(makeJob(), 202) : jsonResponse({}, 404))
    render(App)
    await finishBootstrap()

    const checkbox = screen.getByRole('checkbox', { name: '수치 한국어로 바로 전사' })
    expect(checkbox).toBeChecked()
    expect(localStorage.getItem('market-compressor.transcribe-numbers')).toBe('true')
    await fireEvent.click(checkbox)
    expect(localStorage.getItem('market-compressor.transcribe-numbers')).toBe('false')
    await fireEvent.click(screen.getByRole('button', { name: '변환 및 1분 압축' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/jobs')).toBe(true))
    const call = fetchMock.mock.calls.find(([request]) => requestPath(request) === '/api/jobs')
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({
      html: '<article>오늘의 시장</article>', model: 'gpt-6.2-sol', transcribe_numbers: false,
    })
  })

  it('저장된 수치 전사 선택을 다시 불러온다', async () => {
    localStorage.setItem('market-compressor.transcribe-numbers', 'false')
    installBootstrapFetch(() => jsonResponse({}, 404))
    render(App)
    await finishBootstrap()
    expect(screen.getByRole('checkbox', { name: '수치 한국어로 바로 전사' })).not.toBeChecked()
  })

  it('myasset 자동 변환도 현재 수치 전사 옵션을 전달한다', async () => {
    const fetchMock = installBootstrapFetch(path => {
      if (path === '/api/sources/myasset') return jsonResponse({ html: '<p>원문</p>' })
      if (path === '/api/jobs') return jsonResponse(makeJob(), 202)
      return jsonResponse({}, 404)
    })
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('checkbox', { name: '수치 한국어로 바로 전사' }))
    await fireEvent.click(screen.getByRole('button', { name: 'myasset에서 불러오기' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/jobs')).toBe(true))
    const call = fetchMock.mock.calls.find(([request]) => requestPath(request) === '/api/jobs')
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({ transcribe_numbers: false })
  })

  it('저장 중 원래 내용으로 되돌려도 미완료 요청이 있으면 이탈 경고를 유지한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const original = makeJob({ state: 'completed', compressed: '원본' })
    installBootstrapFetch(path => path.endsWith('/compressed') ? new Promise<Response>(() => {}) : jsonResponse(original))
    render(App)
    const input = await screen.findByRole('textbox', { name: '압축 결과' })
    await waitFor(() => expect(input).not.toHaveAttribute('readonly'))
    await fireEvent.update(input, '수정')
    await fireEvent.update(input, '원본')
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
  })

  it.each([
    ['압축 결과 다운로드', '/api/jobs/job-1/artifacts/compressed.txt'],
    ['변환 및 1분 압축', '/api/jobs'],
    ['myasset에서 불러오기', '/api/sources/myasset'],
    ['대본 재생성', '/api/jobs/job-1/retry'],
  ])('%s는 최신 편집 저장 응답 뒤에만 실행된다', async (buttonName, target) => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const original = makeJob({ state: 'needs_review', serialized: '원문', compressed: '원본' })
    let completeSave!: (response: Response) => void
    const fetchMock = installBootstrapFetch(path => {
      if (path.endsWith('/compressed')) return new Promise<Response>(resolve => { completeSave = resolve })
      if (path.endsWith('/artifacts/compressed.txt')) return new Response('수정')
      if (path === '/api/sources/myasset') return jsonResponse({ html: '<p>원문</p>' })
      return jsonResponse(original)
    })
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:download'), revokeObjectURL: vi.fn() }))
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(App)
    const input = await screen.findByRole('textbox', { name: '압축 결과' })
    await waitFor(() => expect(input).not.toHaveAttribute('readonly'))
    await fireEvent.update(screen.getByRole('textbox', { name: '클립보드 HTML 원문' }), '<p>입력</p>')
    await fireEvent.update(input, '수정')
    await fireEvent.click(screen.getByRole('button', { name: buttonName }))
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === target)).toBe(false)
    completeSave(jsonResponse({ ...original, compressed: '수정', revision: 1, edited_at: 'now' }))
    await waitFor(() => expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === target)).toBe(true))
  })

  it('편집 대본 저장을 순서대로 합치며 오래된 응답이 최신 입력을 덮지 않고 복사는 저장을 기다린다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const original = makeJob({ state: 'completed', serialized: '원문', compressed: '원본 대본' })
    const saves: Array<{ body: { text: string; revision: number }; resolve: (response: Response) => void }> = []
    const fetchMock = installBootstrapFetch((path, init) => {
      if (path.endsWith('/compressed')) return new Promise<Response>(resolve => saves.push({ body: JSON.parse(String(init.body)), resolve }))
      if (path.endsWith('/copy')) return jsonResponse({ ok: true })
      return jsonResponse(original)
    })
    render(App)
    const input = await screen.findByRole('textbox', { name: '압축 결과' })
    await waitFor(() => expect(input).not.toHaveAttribute('readonly'))
    await fireEvent.update(input, '첫 수정')
    await waitFor(() => expect(saves).toHaveLength(1))
    await fireEvent.update(input, '두 번째')
    await fireEvent.update(input, '최신 😀 대본')
    expect(saves).toHaveLength(1)
    await fireEvent.click(screen.getByRole('button', { name: '압축 결과 복사' }))
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request).endsWith('/copy'))).toBe(false)
    saves[0]!.resolve(jsonResponse({ ...original, compressed: '첫 수정', revision: 1, edited_at: 'now' }))
    await waitFor(() => expect(saves).toHaveLength(2))
    expect(input).toHaveValue('최신 😀 대본')
    expect(saves[1]!.body).toEqual({ text: '최신 😀 대본', revision: 1 })
    saves[1]!.resolve(jsonResponse({ ...original, compressed: '최신 😀 대본', revision: 2, edited_at: 'now' }))
    await screen.findByText('압축 결과를 클립보드에 복사했습니다.')
    expect(screen.getByText('수정한 영상 대본')).toBeInTheDocument()
  })

  it.each([409, 503])('저장 오류 %s에서 편집값을 유지하고 복사를 중단하며 명시적 저장 재시도가 가능하다', async status => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const original = makeJob({ state: 'completed', compressed: '원본' })
    let failing = true
    const fetchMock = installBootstrapFetch(path => {
      if (path.endsWith('/compressed')) return failing ? jsonResponse({ detail: '저장 실패' }, status) : jsonResponse({ ...original, compressed: '', revision: 1, edited_at: 'now' })
      if (path.endsWith('/copy')) return jsonResponse({ ok: true })
      return jsonResponse(original)
    })
    render(App)
    const input = await screen.findByRole('textbox', { name: '압축 결과' })
    await waitFor(() => expect(input).not.toHaveAttribute('readonly'))
    await fireEvent.update(input, '')
    await screen.findByRole('button', { name: '저장 다시 시도' })
    expect(input).toHaveValue('')
    const unload = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(unload)
    expect(unload.defaultPrevented).toBe(true)
    await fireEvent.click(screen.getByRole('button', { name: '압축 결과 복사' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '압축 결과 복사' })).toBeEnabled())
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request).endsWith('/copy'))).toBe(false)
    failing = false
    await fireEvent.click(screen.getByRole('button', { name: '저장 다시 시도' }))
    await waitFor(() => {
      const event = new Event('beforeunload', { cancelable: true })
      window.dispatchEvent(event)
      expect(event.defaultPrevented).toBe(false)
    })
    expect(input).toHaveValue('')
    expect(input).not.toHaveAttribute('readonly')
    const savedUnload = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(savedUnload)
    expect(savedUnload.defaultPrevented).toBe(false)
  })

  it('한글 조합 중에는 저장하지 않고 조합 완료 후 전체 문장을 저장한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const original = makeJob({ state: 'completed', compressed: '원본' })
    const fetchMock = installBootstrapFetch((path, init) => path.endsWith('/compressed')
      ? jsonResponse({ ...original, compressed: JSON.parse(String(init.body)).text, revision: 1, edited_at: 'now' })
      : jsonResponse(original))
    render(App)
    const input = await screen.findByRole('textbox', { name: '압축 결과' })
    await waitFor(() => expect(input).not.toHaveAttribute('readonly'))
    await fireEvent.compositionStart(input)
    await fireEvent.update(input, 'ㅎ')
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request).endsWith('/compressed'))).toBe(false)
    await fireEvent.compositionEnd(input, { target: { value: '한글' } })
    await waitFor(() => {
      const event = new Event('beforeunload', { cancelable: true })
      window.dispatchEvent(event)
      expect(event.defaultPrevented).toBe(false)
    })
    const call = fetchMock.mock.calls.find(([request]) => requestPath(request).endsWith('/compressed'))
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ text: '한글', revision: 0 })
  })

  beforeEach(() => {
    sessionStorage.clear()
    localStorage.clear()
    vi.useRealTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  it('설정창 내부 클릭은 유지하고 바깥 클릭은 닫으며 설정 버튼으로 다시 열 수 있다', async () => {
    installBootstrapFetch(() => jsonResponse({ detail: 'unexpected' }, 500))
    render(App)
    await finishBootstrap()
    const settings = screen.getByRole('button', { name: '불러오기 설정' })
    await fireEvent.click(settings)
    await fireEvent.click(screen.getByLabelText('gubun'))
    expect(settings).toHaveAttribute('aria-expanded', 'true')
    await fireEvent.update(screen.getByLabelText('gubun'), '1')
    await fireEvent.click(screen.getByRole('heading', { name: '영상 원고 만들기' }))
    expect(settings).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByLabelText('gubun')).not.toBeInTheDocument()
    await fireEvent.click(settings)
    expect(screen.getByLabelText('gubun')).toHaveValue(1)
    await fireEvent.click(settings)
    expect(settings).toHaveAttribute('aria-expanded', 'false')
  })

  it('myasset 설정은 한국 시간 오늘과 30으로 시작하고 변경만으로 요청하지 않는다', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-09-16T15:30:00Z'))
    const fetchMock = installBootstrapFetch(() => jsonResponse({}, 404))
    const { unmount } = render(App)
    await finishBootstrap()
    const settings = screen.getByRole('button', { name: '불러오기 설정' })
    await fireEvent.click(settings)
    expect(screen.getByLabelText('날짜')).toHaveValue('2026-09-17')
    expect(screen.getByLabelText('gubun')).toHaveValue(30)
    await fireEvent.update(screen.getByLabelText('gubun'), '1')
    await fireEvent.keyDown(screen.getByLabelText('gubun'), { key: 'Escape' })
    expect(settings).toHaveAttribute('aria-expanded', 'false')
    expect(settings).toHaveFocus()
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/sources/myasset')).toBe(false)
    unmount()
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('button', { name: '불러오기 설정' }))
    expect(screen.getByLabelText('gubun')).toHaveValue(30)
    expect(screen.getByLabelText('날짜')).toHaveValue('2026-09-17')
  })

  it('myasset HTML을 파일 탭에서 불러와 선택 모델로 한 번 자동 실행한다', async () => {
    const html = '<article>가져온 원문</article>'
    const fetchMock = installBootstrapFetch((path) => {
      if (path === '/api/sources/myasset') return jsonResponse({ html, source_url: 'https://www.myasset.com', base_date: '2026-09-17', gubun: 1 })
      if (path === '/api/jobs') return jsonResponse(makeJob({ state: 'needs_review', serialized: '정돈된 원문', compressed: '검토 대본', validation_issues: ['숫자 경계를 확인해야 합니다.'] }))
      return jsonResponse({}, 404)
    })
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('radio', { name: '저장된 파일' }))
    await fireEvent.update(screen.getByRole('combobox', { name: 'HTML 파일 선택' }), '오늘 시장.html')
    await fireEvent.update(screen.getByRole('combobox', { name: '시작 모델' }), 'gemini-3.6-flash')
    await fireEvent.click(screen.getByRole('button', { name: '불러오기 설정' }))
    await fireEvent.update(screen.getByLabelText('날짜'), '2026-09-17')
    await fireEvent.update(screen.getByLabelText('gubun'), '1')
    await fireEvent.click(screen.getByRole('button', { name: 'myasset에서 불러오기' }))
    expect(await screen.findByRole('textbox', { name: '클립보드 HTML 원문' })).toHaveValue(html)
    await screen.findByText('생성된 대본을 확인하세요')
    expect(screen.getByText('숫자 경계를 확인해야 합니다.')).toBeInTheDocument()
    const imports = fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/sources/myasset')
    expect(JSON.parse(String(imports[0]?.[1]?.body))).toEqual({ base_date: '2026-09-17', gubun: 1 })
    expect(new Headers(imports[0]?.[1]?.headers).get('X-App-Token')).toBe('session-token')
    const jobs = fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/jobs')
    expect(jobs).toHaveLength(1)
    expect(JSON.parse(String(jobs[0]?.[1]?.body))).toEqual({
      html, source_date: '2026-09-17', model: 'gemini-3.6-flash', transcribe_numbers: true,
    })
    expect(fetchMock.mock.calls.some(([request]) => /\/(copy|retry)$/.test(requestPath(request)))).toBe(false)
  })

  it('myasset 미게시 응답은 기존 파일 선택과 입력을 보존하고 작업을 만들지 않는다', async () => {
    const fetchMock = installBootstrapFetch(() => jsonResponse({ detail: '게시글 본문을 찾을 수 없습니다.' }, 404))
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('radio', { name: '저장된 파일' }))
    await fireEvent.update(screen.getByRole('combobox', { name: 'HTML 파일 선택' }), '오늘 시장.html')
    await fireEvent.click(screen.getByRole('button', { name: 'myasset에서 불러오기' }))
    await screen.findByText('게시글 본문을 찾을 수 없습니다.')
    expect(screen.getByRole('combobox', { name: 'HTML 파일 선택' })).toHaveValue('오늘 시장.html')
    await fireEvent.click(screen.getByRole('radio', { name: '클립보드' }))
    expect(screen.getByRole('textbox', { name: '클립보드 HTML 원문' })).toHaveValue('<article>오늘의 시장</article>')
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/jobs')).toBe(false)
  })

  it('myasset 가져오기 중 중복 요청과 입력 변경을 잠그고 언마운트 뒤 자동 실행하지 않는다', async () => {
    let resolveImport!: (response: Response) => void
    const fetchMock = installBootstrapFetch(() => new Promise<Response>(resolve => { resolveImport = resolve }))
    const { unmount } = render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('button', { name: '불러오기 설정' }))
    const button = screen.getByRole('button', { name: 'myasset에서 불러오기' })
    await fireEvent.click(button)
    await fireEvent.click(button)
    expect(button).toHaveTextContent('myasset에서 불러오는 중…')
    expect(button).toBeDisabled()
    expect(screen.queryByLabelText('gubun')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('날짜')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '불러오기 설정' })).toBeDisabled()
    expect(screen.getByRole('radio', { name: '저장된 파일' })).toBeDisabled()
    expect(screen.getByRole('textbox', { name: '클립보드 HTML 원문' })).toBeDisabled()
    expect(screen.getByRole('combobox', { name: '시작 모델' })).toBeDisabled()
    unmount()
    resolveImport(jsonResponse({ html: '<p>late</p>' }))
    await new Promise(resolve => setTimeout(resolve, 0))
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/sources/myasset')).toHaveLength(1)
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/jobs')).toBe(false)
  })

  it('myasset 원문은 작업 생성 실패 뒤에도 남아 수동으로 다시 실행할 수 있다', async () => {
    let submissions = 0
    const html = '<p>보존할 원문</p>'
    const fetchMock = installBootstrapFetch(path => {
      if (path === '/api/sources/myasset') return jsonResponse({ html })
      if (path === '/api/jobs') return ++submissions === 1 ? jsonResponse({ detail: '작업 시작 실패' }, 500) : jsonResponse(makeJob())
      return jsonResponse({}, 404)
    })
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('button', { name: 'myasset에서 불러오기' }))
    await screen.findByText('작업 시작 실패')
    expect(screen.getByRole('textbox', { name: '클립보드 HTML 원문' })).toHaveValue(html)
    await fireEvent.click(screen.getByRole('button', { name: '변환 및 1분 압축' }))
    await screen.findByText('작업을 준비하는 중')
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/jobs')).toHaveLength(2)
  })

  it.each(['', '-1', '1.5'])('myasset 잘못된 gubun %s는 요청을 막고 이유를 표시한다', async value => {
    const fetchMock = installBootstrapFetch(() => jsonResponse({}, 404))
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('button', { name: '불러오기 설정' }))
    await fireEvent.update(screen.getByLabelText('gubun'), value)
    expect(screen.getByRole('button', { name: 'myasset에서 불러오기' })).toBeDisabled()
    expect(screen.getByText('gubun은 0 이상의 정수로 입력하세요.')).toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/sources/myasset')).toBe(false)
  })

  it('myasset 빈 날짜는 가져오기를 막고 오류를 알린다', async () => {
    const fetchMock = installBootstrapFetch(() => jsonResponse({}, 404))
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('button', { name: '불러오기 설정' }))
    await fireEvent.update(screen.getByLabelText('날짜'), '')
    expect(screen.getByRole('button', { name: 'myasset에서 불러오기' })).toBeDisabled()
    expect(screen.getByText('날짜를 YYYY-MM-DD 형식의 유효한 날짜로 입력하세요.')).toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/sources/myasset')).toBe(false)
  })

  it('myasset 조회 오류가 기존 완료 결과를 유지한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const fetchMock = installBootstrapFetch(path => path === '/api/jobs/job-1'
      ? jsonResponse(makeJob({ state: 'completed', serialized: '기존 원문', compressed: '기존 대본' }))
      : jsonResponse({ detail: '본문 없음' }, 404))
    render(App)
    const button = await screen.findByRole('button', { name: 'myasset에서 불러오기' })
    await waitFor(() => expect(button).toBeEnabled())
    await fireEvent.click(button)
    await screen.findByText('본문 없음')
    expect(screen.getByRole('textbox', { name: '압축 결과' })).toHaveValue('기존 대본')
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/jobs')).toBe(false)
  })

  it('한자 검토 대본의 사유를 표시하고 수동 복사·다운로드·재생성을 허용한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const draft = '오늘의 AI 시황입니다.\n中동 긴장으로 유가가 올랐습니다.'
    const issue = "장면 2: 한자 '中'(U+4E2D)가 포함되어 있습니다. 한국어 표기를 확인하세요. 문맥: 中동 긴장으로 유가가 올랐…"
    const review = makeJob({ state: 'needs_review', serialized: '보관된 원문', compressed: draft,
      validation_issues: [issue] })
    const fetchMock = installBootstrapFetch(path => {
      if (path === '/api/jobs/job-1') return jsonResponse(review)
      if (path === '/api/jobs/job-1/copy') return jsonResponse({ ok: true })
      if (path === '/api/jobs/job-1/artifacts/compressed.txt') return new Response(draft)
      if (path === '/api/jobs/job-1/retry') return jsonResponse(makeJob({ id: 'regenerated' }), 202)
      return jsonResponse({}, 404)
    })
    vi.stubGlobal('URL', Object.assign(URL, {
      createObjectURL: vi.fn(() => 'blob:download'), revokeObjectURL: vi.fn(),
    }))
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(App)
    expect(await screen.findByText(issue)).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('생성된 대본을 확인하세요')
    expect(screen.getByRole('textbox', { name: '압축 결과' })).toHaveValue(draft)
    await waitFor(() => expect(screen.getByRole('button', { name: '대본 재생성' })).toBeEnabled())
    await new Promise(resolve => setTimeout(resolve, 1100))
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/jobs/job-1')).toHaveLength(1)
    expect(fetchMock.mock.calls.some(([request]) => /\/(copy|retry)$/.test(requestPath(request)))).toBe(false)
    await fireEvent.click(screen.getByRole('button', { name: '압축 결과 복사' }))
    await screen.findByText('압축 결과를 클립보드에 복사했습니다.')
    await fireEvent.click(screen.getByRole('button', { name: '압축 결과 다운로드' }))
    await waitFor(() => expect(clickSpy).toHaveBeenCalledOnce())
    await fireEvent.click(screen.getByRole('button', { name: '대본 재생성' }))
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request).endsWith('/retry'))).toHaveLength(1)
  })

  it('이전 분량 진단은 복원하고 상한 표시 없이 명시적 재생성에서만 요청한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const review = makeJob({ state: 'needs_review', serialized: '보관된 원문', compressed: '가'.repeat(551),
      body_char_count: 551, excess_char_count: 1, validation_issues: ['1자 초과', '지수 불일치'] })
    const fetchMock = installBootstrapFetch((path) => {
      if (path === '/api/jobs/job-1') return jsonResponse(review)
      if (path === '/api/jobs/job-1/retry') return jsonResponse(makeJob({ id: 'regenerated' }), 202)
      if (path === '/api/jobs/job-1/copy') return jsonResponse({ ok: true })
      return jsonResponse({}, 404)
    })
    render(App)
    expect(await screen.findByText('551자')).toBeInTheDocument()
    expect(screen.getByText('1자 초과')).toBeInTheDocument()
    expect(screen.queryByText(/상한 550자보다/)).not.toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: '압축 결과' })).toHaveValue(review.compressed)
    expect(screen.getByText('지수 불일치')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('combobox', { name: '시작 모델' })).toBeEnabled())
    await new Promise(resolve => setTimeout(resolve, 1100))
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/jobs/job-1')).toHaveLength(1)
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request).endsWith('/retry'))).toBe(false)
    await fireEvent.click(screen.getByRole('button', { name: '압축 결과 복사' }))
    await screen.findByText('압축 결과를 클립보드에 복사했습니다.')
    await fireEvent.update(screen.getByRole('combobox', { name: '시작 모델' }), 'gemini-3.6-flash')
    const regenerate = screen.getByRole('button', { name: '대본 재생성' })
    await fireEvent.click(regenerate)
    await fireEvent.click(regenerate)
    const calls = fetchMock.mock.calls.filter(([request]) => requestPath(request).endsWith('/retry'))
    expect(calls).toHaveLength(1)
    expect(JSON.parse(String(calls[0]?.[1]?.body))).toEqual({ model: 'gemini-3.6-flash' })
  })

  it('시작 모델을 저장해 요청에 전달하고 작업 중에는 변경을 막는다', async () => {
    const fetchMock = installBootstrapFetch((path) => path === '/api/jobs'
      ? jsonResponse(makeJob(), 202) : jsonResponse({}, 404))
    render(App)
    await finishBootstrap()
    const select = screen.getByRole('combobox', { name: '시작 모델' })
    expect(select).toHaveValue('gpt-6.2-sol')
    expect(Array.from((select as HTMLSelectElement).options).map(option => option.value)).toEqual([
      'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-luna',
      'gemini-3.8-flash', 'gemini-3.6-flash', 'gemini-3.5-flash-lite',
    ])
    await fireEvent.update(select, 'gemini-3.6-flash')
    expect(localStorage.getItem('market-compressor.model')).toBe('gemini-3.6-flash')
    await fireEvent.click(screen.getByRole('button', { name: '변환 및 1분 압축' }))
    await waitFor(() => expect(select).toBeDisabled())
    const call = fetchMock.mock.calls.find(([request]) => requestPath(request) === '/api/jobs')
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({
      html: '<article>오늘의 시장</article>', model: 'gemini-3.6-flash', transcribe_numbers: true,
    })
  })

  it.each([
    ['gemini-3.6-flash', 'gemini-3.6-flash'], ['removed-model', 'gpt-6.2-sol'],
    ['gemini-3.7-flash', 'gpt-6.2-sol'], ['gpt-6.1-terra', 'gpt-6.1-terra'],
    ['gpt-6.1-sol', 'gpt-6.2-sol'],
  ])('저장된 모델 %s를 복원한다', async (saved, expected) => {
    localStorage.setItem('market-compressor.model', saved)
    installBootstrapFetch(() => jsonResponse({}, 404))
    render(App)
    await finishBootstrap()
    expect(screen.getByRole('combobox', { name: '시작 모델' })).toHaveValue(expected)
    expect(localStorage.getItem('market-compressor.model')).toBe(expected)
  })

  it('브라우저 저장소가 차단되어도 모델을 선택하고 실행한다', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new Error('denied') })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('denied') })
    installBootstrapFetch((path) => path === '/api/jobs' ? jsonResponse(makeJob(), 202) : jsonResponse({}, 404))
    render(App)
    await finishBootstrap()
    await fireEvent.update(screen.getByRole('combobox', { name: '시작 모델' }), 'gemini-3.6-flash')
    await fireEvent.click(screen.getByRole('button', { name: '변환 및 1분 압축' }))
    expect(await screen.findByText('작업을 준비하는 중')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('폴백된 실제 모델을 표시하면서 시작 모델은 유지한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    installBootstrapFetch(() => jsonResponse(makeJob({ state: 'completed', model: 'gpt-6.1-terra', requested_model: 'gpt-6.2-sol' })))
    render(App)
    expect(await screen.findByText('응답 모델: GPT 6.1 Terra')).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: '시작 모델' })).toHaveValue('gpt-6.2-sol')
  })

  it('파일 목록 오류가 나도 클립보드 기본 입력은 불러온다', async () => {
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
      const path = requestPath(input)
      if (path === '/api/session') return jsonResponse(session)
      if (path === '/api/files') return jsonResponse({ detail: '파일 목록을 읽지 못했습니다.' }, 500)
      if (path === '/api/clipboard/read') return jsonResponse({ text: '<div>원문</div>', format: 'text' })
      return jsonResponse({}, 404)
    }))
    render(App)
    await waitFor(() => expect(screen.getByRole('textbox', { name: '클립보드 HTML 원문' })).toHaveValue('<div>원문</div>'))
    await waitFor(() => expect(screen.getByRole('button', { name: '변환 및 1분 압축' })).toBeEnabled())
  })

  it('조회 중 작업이 사라지면 반복 조회를 멈추고 새 실행을 허용한다', async () => {
    installBootstrapFetch((path) => {
      if (path === '/api/jobs') return jsonResponse(makeJob())
      return jsonResponse({ detail: '작업 기록을 찾을 수 없습니다.' }, 404)
    })
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('button', { name: '변환 및 1분 압축' }))
    await screen.findByText('작업 기록을 찾을 수 없습니다.', {}, { timeout: 3000 })
    expect(screen.getByRole('button', { name: '변환 및 1분 압축' })).toBeEnabled()
    expect(sessionStorage.getItem('market-compressor.job-id')).toBeNull()
  })

  it('서버 재시작으로 토큰이 만료되면 세션을 갱신하여 작업 기록을 복구한다', async () => {
    let sessions = 0
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const path = requestPath(input)
      if (path === '/api/session') return jsonResponse({ ...session, token: ++sessions === 1 ? 'old' : 'new' })
      if (path === '/api/files') return jsonResponse({ files: [] })
      if (path === '/api/clipboard/read') return jsonResponse({ text: '<div>원문</div>', format: 'text' })
      if (path === '/api/jobs') return jsonResponse(makeJob())
      if (new Headers(init?.headers).get('X-App-Token') !== 'new') return jsonResponse({ detail: '세션 만료' }, 403)
      return jsonResponse(makeJob({ state: 'failed', serialized: '보관된 원문', error: '서버 종료로 중단되었습니다.' }))
    }))
    render(App)
    await finishBootstrap()
    await fireEvent.click(screen.getByRole('button', { name: '변환 및 1분 압축' }))
    await screen.findByText('서버 종료로 중단되었습니다.', {}, { timeout: 3000 })
    expect(screen.getByRole('button', { name: '압축 다시 시도' })).toBeEnabled()
    expect(screen.getByRole('textbox', { name: '직렬화 원문' })).toHaveValue('보관된 원문')
  })

  it('저장된 작업이 없으면 시작할 때 클립보드를 한 번 읽어 편집 가능한 원문에 넣는다', async () => {
    const fetchMock = installBootstrapFetch(() => jsonResponse({ detail: 'unexpected' }, 500))

    render(App)

    const input = await screen.findByRole('textbox', { name: '클립보드 HTML 원문' })
    await waitFor(() => expect(input).toHaveValue('<article>오늘의 시장</article>'))
    await fireEvent.update(input, '<article>수정한 시장</article>')
    expect(input).toHaveValue('<article>수정한 시장</article>')
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/clipboard/read')).toHaveLength(1)
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request).startsWith('/api/jobs/'))).toBe(false)

    await fireEvent.click(screen.getByRole('button', { name: '클립보드 다시 읽기' }))
    await waitFor(() => expect(input).toHaveValue('<article>오늘의 시장</article>'))
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/clipboard/read')).toHaveLength(2)
  })

  it('선택한 파일 경로만 작업 생성 요청에 전송한다', async () => {
    const fetchMock = installBootstrapFetch((path) => {
      if (path === '/api/jobs') return jsonResponse(makeJob({ id: 'file-job', source: '오늘 시장.html' }), 202)
      return jsonResponse({ detail: 'unexpected' }, 500)
    })
    render(App)
    await finishBootstrap()

    await fireEvent.click(screen.getByRole('radio', { name: '저장된 파일' }))
    const select = screen.getByRole('combobox', { name: 'HTML 파일 선택' })
    expect(select).toHaveValue('')
    await fireEvent.click(screen.getByRole('button', { name: '파일 목록 새로고침' }))
    await waitFor(() => expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/files')).toHaveLength(2))
    await screen.findByText('파일 목록을 새로 불러왔습니다.')
    await fireEvent.update(select, '오늘 시장.html')
    await fireEvent.click(screen.getByRole('button', { name: '변환 및 1분 압축' }))

    await waitFor(() => {
      const call = fetchMock.mock.calls.find(([request]) => requestPath(request) === '/api/jobs')
      expect(call).toBeDefined()
      expect(JSON.parse(String(call?.[1]?.body))).toEqual({
        file_path: '오늘 시장.html', model: 'gpt-6.2-sol', transcribe_numbers: true,
      })
      expect(new Headers(call?.[1]?.headers).get('X-App-Token')).toBe('session-token')
    })
  })

  it('클립보드 작업을 한 번만 실행하고 완료될 때까지 폴링해 결과를 표시한다', async () => {
    const completed = makeJob({
      state: 'completed',
      serialized: '장 마감 원문',
      compressed: '첫 장면입니다.\n둘째 장면입니다.\n셋째 장면입니다.\n넷째 장면입니다.\n마지막 장면입니다.',
      scene_count: 6,
      body_char_count: 472,
      elapsed_seconds: 4.2,
      attempt: 1,
      key_number: 1,
      events: [
        { at: '2026-09-11T00:00:00Z', message: '원문 직렬화 완료' },
        { at: '2026-09-11T00:00:04Z', message: '압축 완료' },
      ],
    })
    let polls = 0
    const fetchMock = installBootstrapFetch((path) => {
      if (path === '/api/jobs') return jsonResponse(makeJob(), 202)
      if (path === '/api/jobs/job-1') {
        polls += 1
        return jsonResponse(completed)
      }
      return jsonResponse({ detail: 'unexpected' }, 500)
    })
    render(App)
    await finishBootstrap()

    const runButton = screen.getByRole('button', { name: '변환 및 1분 압축' })
    await fireEvent.click(runButton)
    await fireEvent.click(runButton)
    expect(fetchMock.mock.calls.filter(([request]) => requestPath(request) === '/api/jobs')).toHaveLength(1)

    await waitFor(() => expect(polls).toBe(1), { timeout: 2000 })
    expect(await screen.findByRole('textbox', { name: '압축 결과' })).toHaveValue(completed.compressed)
    expect(screen.getByText('입력 6개 → 최종 5줄 대본')).toBeInTheDocument()
    expect(sessionStorage.getItem('market-compressor.job-id')).toBe('job-1')
  })

  it.each(['변환 및 1분 압축', 'myasset에서 불러오기'])('%s: 409 응답의 작업 ID를 보존하고 이미 진행 중인 작업을 복원한다', async buttonName => {
    const active = makeJob({ id: 'server-active', state: 'requesting', attempt: 1, key_number: 3 })
    installBootstrapFetch((path) => {
      if (path === '/api/sources/myasset') return jsonResponse({ html: '<p>가져온 원문</p>' })
      if (path === '/api/jobs') return jsonResponse({ detail: '이미 실행 중인 작업이 있습니다.', job_id: 'server-active' }, 409)
      if (path === '/api/jobs/server-active') return jsonResponse(active)
      return jsonResponse({ detail: 'unexpected' }, 500)
    })
    render(App)
    await finishBootstrap()

    await fireEvent.click(screen.getByRole('button', { name: buttonName }))

    expect(await screen.findByText('모델 응답을 기다리는 중')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('이미 진행 중인 작업을 이어서 표시합니다.')
    expect(sessionStorage.getItem('market-compressor.job-id')).toBe('server-active')
  })

  it('실패한 작업의 재시도는 원본을 다시 보내지 않고 서버 스냅샷 경로를 사용한다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'failed-job')
    const failed = makeJob({ id: 'failed-job', state: 'failed', error: '형식 검증에 실패했습니다.', serialized: '보존된 직렬화 원문' })
    const retried = makeJob({ id: 'retry-job', parent_id: 'failed-job' })
    const fetchMock = installBootstrapFetch((path) => {
      if (path === '/api/jobs/failed-job') return jsonResponse(failed)
      if (path === '/api/jobs/failed-job/retry') return jsonResponse(retried, 202)
      return jsonResponse({ detail: 'unexpected' }, 500)
    })
    render(App)

    await waitFor(() => expect(screen.getByRole('combobox', { name: '시작 모델' })).toBeEnabled())
    await fireEvent.update(screen.getByRole('combobox', { name: '시작 모델' }), 'gemini-3.6-flash')
    await fireEvent.click(await screen.findByRole('button', { name: '압축 다시 시도' }))

    await waitFor(() => {
      const retryCall = fetchMock.mock.calls.find(([request]) => requestPath(request) === '/api/jobs/failed-job/retry')
      expect(retryCall).toBeDefined()
      expect(JSON.parse(String(retryCall?.[1]?.body))).toEqual({ model: 'gemini-3.6-flash' })
      expect(sessionStorage.getItem('market-compressor.job-id')).toBe('retry-job')
    })
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/clipboard/read')).toBe(false)
  })

  it('직렬화 스냅샷이 없는 실패 작업에는 재시도 버튼을 표시하지 않는다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'failed-job')
    installBootstrapFetch((path) => {
      if (path === '/api/jobs/failed-job') return jsonResponse(makeJob({ id: 'failed-job', state: 'failed', error: '원문 변환 실패' }))
      return jsonResponse({ detail: 'unexpected' }, 500)
    })

    render(App)

    expect(await screen.findByText('원문 변환 실패')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '압축 다시 시도' })).not.toBeInTheDocument()
  })

  it.each(['completed', 'failed'] as const)('%s 결과를 같은 article에서 복사하고 다운로드한다', async (state) => {
    sessionStorage.setItem('market-compressor.job-id', 'job-1')
    const completed = makeJob({ state, error: state === 'failed' ? '응답 검증 실패: 분량 미달' : null, serialized: '직렬화', compressed: '최종 압축본', scene_count: 5, body_char_count: 480 })
    const fetchMock = installBootstrapFetch((path) => {
      if (path === '/api/jobs/job-1') return jsonResponse(completed)
      if (path === '/api/jobs/job-1/copy') return jsonResponse({ ok: true })
      if (path === '/api/jobs/job-1/artifacts/compressed.txt') return new Response('최종 압축본', { headers: { 'Content-Type': 'text/plain; charset=utf-8' } })
      return jsonResponse({ detail: 'unexpected' }, 500)
    })
    const createObjectURL = vi.fn(() => 'blob:download')
    const revokeObjectURL = vi.fn()
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL, revokeObjectURL }))
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    render(App)

    await fireEvent.click(await screen.findByRole('button', { name: '압축 결과 복사' }))
    expect(screen.getByRole('textbox', { name: '압축 결과' }).closest('article')).not.toBeNull()
    if (state === 'failed') {
      expect(screen.getByRole('alert')).toHaveTextContent('응답 검증 실패: 분량 미달')
      expect(screen.getByRole('alert').closest('.progress-column')).not.toBeNull()
      expect(screen.getByText('검증 실패 대본')).toBeInTheDocument()
      expect(screen.queryByText('최종 5줄 영상 대본')).not.toBeInTheDocument()
    } else {
      expect(screen.getByText('영상 원고가 완성되었습니다')).toBeInTheDocument()
    }
    await screen.findByText('압축 결과를 클립보드에 복사했습니다.')
    await fireEvent.click(screen.getByRole('button', { name: '압축 결과 다운로드' }))

    await waitFor(() => expect(clickSpy).toHaveBeenCalledOnce())
    const copyCall = fetchMock.mock.calls.find(([request]) => requestPath(request).endsWith('/copy'))
    expect(JSON.parse(String(copyCall?.[1]?.body))).toEqual({ stage: 'compressed' })
    const downloadCall = fetchMock.mock.calls.find(([request]) => requestPath(request).includes('/artifacts/compressed.txt'))
    expect(new Headers(downloadCall?.[1]?.headers).get('X-App-Token')).toBe('session-token')
    expect(createObjectURL).toHaveBeenCalledOnce()
  })

  it('새로고침 시 진행 중 작업을 복원하고 시작 클립보드를 덮어쓰지 않는다', async () => {
    sessionStorage.setItem('market-compressor.job-id', 'active-job')
    const active = makeJob({ id: 'active-job', state: 'requesting', serialized: '복원한 직렬화', attempt: 2, key_number: 3 })
    const fetchMock = installBootstrapFetch((path) => {
      if (path === '/api/jobs/active-job') return jsonResponse(active)
      return jsonResponse({ detail: 'unexpected' }, 500)
    })

    render(App)

    expect(await screen.findByText('모델 응답을 기다리는 중')).toBeInTheDocument()
    expect(screen.getByText('시도 2 / 3')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: '직렬화 원문' })).toHaveValue('복원한 직렬화')
    expect(fetchMock.mock.calls.some(([request]) => requestPath(request) === '/api/clipboard/read')).toBe(false)
  })
})
