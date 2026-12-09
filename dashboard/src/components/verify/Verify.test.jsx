import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import i18n from '../../i18n/index.js'
import VerifyPage from './VerifyPage'
import VerifyResultPage from './VerifyResultPage'
import { useAuth } from '../../auth/useAuth.js'

vi.mock('../../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const SENDS = {
  sightengine: 'media', hive: 'media', google_vision: 'media', serpapi_lens: 'media_url',
  google_factcheck: 'claim_queries', serpapi_web: 'claim_queries', gdelt: 'claim_queries',
  url_fetch: 'link', fxtwitter: 'link', ytdlp: 'link', page_fetch: 'found_links',
}
const LIMITS = {
  max_upload_mb: 50, max_video_seconds: 180, daily_quota: 50, quota_exempt: false, used_today: 3,
  claim_min_chars: 10, claim_max_chars: 5000, retention_days: 30,
}

function caps({ external = false, planned = {} } = {}) {
  return {
    external_enabled: external,
    providers: { hive: external, google_factcheck: external },
    planned: { media_upload: [], media_url: [], claim: [], ...planned },
    sends: SENDS,
    url_fetch: false,
    local: { forensics: true, c2pa: false, ffmpeg: false, local_articles: true, llm: true },
    limits: LIMITS,
  }
}

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function renderStart(path = '/under-scope') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/under-scope" element={<VerifyPage projects={[{ id: 1, name: 'Port' }]} />} />
        <Route path="/under-scope/:verificationId" element={<p>result page</p>} />
      </Routes>
    </MemoryRouter>,
  )
}

function renderResult(id = 7) {
  return render(
    <MemoryRouter initialEntries={[`/under-scope/${id}`]}>
      <Routes>
        <Route path="/under-scope/:verificationId" element={<VerifyResultPage />} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('VerifyPage', () => {
  let fetchMock

  beforeEach(async () => {
    await i18n.changeLanguage('en')
    useAuth.mockReturnValue({ hasPermission: () => true })
  })

  function stub(capabilities) {
    fetchMock = vi.fn(async (url, options = {}) => {
      if (url === '/api/verify/capabilities') return json(capabilities)
      if (url.startsWith('/api/verify?')) return json({ items: [], total: 0 })
      if (url === '/api/verify/claim' && options.method === 'POST') return json({ id: 42, status: 'queued' }, 202)
      throw new Error(`unexpected ${url}`)
    })
    vi.stubGlobal('fetch', fetchMock)
  }

  it('says every check stays on the server when external providers are off', async () => {
    stub(caps())
    renderStart('/under-scope?tab=claim')
    expect(await screen.findAllByText(/switched off on this deployment, so this check runs on this server only/)).not.toHaveLength(0)
    expect(screen.queryByRole('checkbox')).toBeNull()
  })

  it('claims are sent local-only unless the opt-in is ticked', async () => {
    stub(caps({ external: true, planned: { claim: ['google_factcheck'] } }))
    renderStart('/under-scope?tab=claim')
    const box = await screen.findByRole('checkbox', { name: /Use external providers for this check/ })
    expect(box.checked).toBe(false)
    const listed = within(screen.getByRole('list', { name: /Providers that would receive material/ }))
    expect(listed.getByText('Google Fact Check Tools')).toBeTruthy()
    expect(listed.getByText(/receives search queries made from the claim's text/)).toBeTruthy()

    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'The harbour bridge reopened on Monday' } })
    fireEvent.click(screen.getByRole('button', { name: /Check claim/ }))
    await screen.findByText('result page')
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/verify/claim')
    expect(JSON.parse(call[1].body).use_external_providers).toBe(false)
  })

  it('sends the opt-in when the user ticks it', async () => {
    stub(caps({ external: true, planned: { claim: ['google_factcheck'] } }))
    renderStart('/under-scope?tab=claim')
    fireEvent.click(await screen.findByRole('checkbox', { name: /Use external providers/ }))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'The harbour bridge reopened on Monday' } })
    fireEvent.click(screen.getByRole('button', { name: /Check claim/ }))
    await screen.findByText('result page')
    const call = fetchMock.mock.calls.find(([url]) => url === '/api/verify/claim')
    expect(JSON.parse(call[1].body).use_external_providers).toBe(true)
  })

  it('shows a translated quota error', async () => {
    fetchMock = vi.fn(async (url) => {
      if (url === '/api/verify/capabilities') return json(caps())
      if (url.startsWith('/api/verify?')) return json({ items: [], total: 0 })
      return json({ error: { code: 'verify.quota_exceeded', params: { limit: 2 } } }, 429)
    })
    vi.stubGlobal('fetch', fetchMock)
    renderStart('/under-scope?tab=claim')
    await screen.findByText(/3 of 50 checks used/)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'The harbour bridge reopened on Monday' } })
    fireEvent.click(screen.getByRole('button', { name: /Check claim/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('daily limit of 2 checks')
  })

  it('hides the start forms without verify.run', async () => {
    useAuth.mockReturnValue({ hasPermission: (key) => key === 'verify.view' })
    stub(caps())
    renderStart()
    await screen.findByText('Recent checks')
    expect(screen.queryByRole('tab')).toBeNull()
  })
})

const CHECK = {
  id: 7, user_id: 1, username: 'owner', kind: 'media', status: 'success', stage: 'done',
  verdict: 'inconclusive', confidence: 0.4, confidence_level: 'low', review_verdict: 'manipulated',
  review_note: 'Cropped.', reviewed_by_username: 'reviewer', reviewed_at: '2026-12-01T10:00:00Z',
  created_at: '2026-12-01T09:00:00Z', language: 'en', use_external_providers: true,
  external_calls: [{ provider: 'hive', sent: 'media', count: 1 }],
  result: { summary: 'Short summary.', summary_language: 'en', media: { mime: 'image/png', size_bytes: 2048 }, signals: [], unavailable: [] },
}

describe('VerifyResultPage', () => {
  beforeEach(async () => {
    await i18n.changeLanguage('en')
    useAuth.mockReturnValue({ hasPermission: () => true })
  })

  it('labels the verdict as the tool verdict, lists what was sent and shows the override history', async () => {
    const history = [
      { id: 1, reviewer_name: 'reviewer', previous_verdict: null, new_verdict: 'manipulated', note: 'Cropped.', created_at: '2026-12-01T10:00:00Z' },
    ]
    vi.stubGlobal('fetch', vi.fn(async () => json({ verification: CHECK, review_history: history, can_review: true, can_delete: true })))
    renderResult()
    expect(await screen.findByText('Under Scope verdict')).toBeTruthy()
    expect(screen.getByText(/separate from the analysts' evidence assessment/)).toBeTruthy()
    expect(screen.getByText('Sent to external providers:')).toBeTruthy()
    expect(screen.getByText('Hive (receives the uploaded image or video)')).toBeTruthy()
    expect(screen.getByText('reviewer changed the verdict from the automated verdict to Likely manipulated')).toBeTruthy()
    expect(screen.getByRole('button', { name: /Save review/ })).toBeTruthy()
  })

  it('a member without review rights sees the history but no review form', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({
      verification: { ...CHECK, use_external_providers: false, external_calls: [] },
      review_history: [{ id: 1, reviewer_name: 'reviewer', previous_verdict: null, new_verdict: 'manipulated', note: '', created_at: '2026-12-01T10:00:00Z' }],
      can_review: false,
      can_delete: false,
    })))
    renderResult()
    expect(await screen.findByText('Override history')).toBeTruthy()
    expect(screen.getByText(/nothing was sent to external providers/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /Save review/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /Delete/ })).toBeNull()
  })

  it('a failed check shows its coded reason', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({
      verification: { ...CHECK, status: 'failed', error_code: 'interrupted', result: null },
      review_history: [], can_review: false, can_delete: true,
    })))
    renderResult()
    expect(await screen.findByText(/interrupted because the server restarted/)).toBeTruthy()
  })

  it('a check the user cannot see shows the not-found message', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ error: { code: 'verify.not_found', params: {} } }, 404)))
    renderResult()
    expect(await screen.findByRole('alert')).toHaveTextContent('Verification not found.')
  })

  it('submits a review and shows the returned history', async () => {
    const fetchMock = vi.fn(async (url, options = {}) => {
      if (options.method === 'POST' && url.endsWith('/review')) {
        return json({
          verification: { ...CHECK, review_verdict: 'likely_authentic' },
          review_history: [
            { id: 1, reviewer_name: 'reviewer', previous_verdict: null, new_verdict: 'manipulated', note: '', created_at: '2026-12-01T10:00:00Z' },
            { id: 2, reviewer_name: 'reviewer', previous_verdict: 'manipulated', new_verdict: 'likely_authentic', note: '', created_at: '2026-12-01T11:00:00Z' },
          ],
          can_review: true, can_delete: true,
        })
      }
      return json({ verification: CHECK, review_history: [], can_review: true, can_delete: true })
    })
    vi.stubGlobal('fetch', fetchMock)
    renderResult()
    const select = await screen.findByRole('combobox')
    fireEvent.change(select, { target: { value: 'likely_authentic' } })
    fireEvent.click(screen.getByRole('button', { name: /Save review/ }))
    await waitFor(() => expect(screen.getByText(/from Likely manipulated to Likely authentic/)).toBeTruthy())
    const call = fetchMock.mock.calls.find(([url]) => url.endsWith('/review'))
    expect(JSON.parse(call[1].body)).toEqual({ verdict: 'likely_authentic', note: 'Cropped.' })
  })
})
