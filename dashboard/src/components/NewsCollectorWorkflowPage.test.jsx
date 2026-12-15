import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import i18n from '../i18n/index.js'
import NewsCollectorWorkflowPage from './NewsCollectorWorkflowPage'

const PROJECTS = [{ id: 1, name: 'Coast' }]
const WORKFLOW = {
  collection_enabled: true,
  project_enabled: false,
  language: 'ar',
  count: 30,
  timezone: 'Asia/Beirut',
  worker: { source: 'ollama', model: 'qwen3:8b' },
  llm_budget: 105,
  llm_concurrency: 2,
  fetch_concurrency: 4,
  stages: [
    { key: 'plan', runs_on: 'llm', enabled: true, prompts: ['planner'], params: { max_queries_per_language: 5 } },
    { key: 'retrieve', runs_on: 'code', enabled: true, prompts: [],
      params: { backends: ['google_news'], discovery_provider: null, candidates_per_topic: 40 } },
    { key: 'screen', runs_on: 'embedding', enabled: false, prompts: [], params: { mode: 'off' } },
  ],
  prompts: [
    { key: 'planner', stage: 'plan', file: 'storage/prompts/news_collector_planner_system_prompt.txt',
      text: 'You plan web searches.', placeholders: {} },
  ],
  topics_source: 'template',
  topics: [
    { key: 'hormuz', label: 'Strait of Hormuz', kind: 'news', max_share: 0.3,
      description: "Iranian military and political moves around the Strait of Hormuz; shipping disruptions, threats, naval movements and security incidents; oil and gas transport and energy supply risk; statements by the United States, Iran and Gulf states.",
      queries: { en: ['Hormuz shipping'] } },
  ],
  indicators: [
    { key: 'gold', name: 'Gold - COMEX front-month futures', kind: 'market', unit: 'USD per troy ounce', enabled: false },
  ],
}

function json(body, status = 200) {
  return { ok: status < 400, status, json: async () => body }
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/news-collector/workflow?project_id=1']}>
      <NewsCollectorWorkflowPage projects={PROJECTS} />
    </MemoryRouter>,
  )
}

describe('NewsCollectorWorkflowPage', () => {
  let fetchMock

  beforeEach(() => {
    fetchMock = vi.fn(() => Promise.resolve(json(WORKFLOW)))
    vi.stubGlobal('fetch', fetchMock)
  })

  it('shows the stages, prompts, topics and indicators for the project', async () => {
    await i18n.changeLanguage('en')
    renderPage()
    expect(await screen.findByRole('heading', { name: 'Plan searches' })).toBeInTheDocument()
    expect(fetchMock.mock.calls[0][0]).toBe('/api/news-collector/workflow?project_id=1')
    expect(screen.getByText('qwen3:8b')).toBeInTheDocument()
    expect(screen.getByText('App-wide provider: Ollama')).toBeInTheDocument()
    expect(screen.getByText('Search: Google News')).toBeInTheDocument()
    expect(screen.getByText('Off for this project')).toBeInTheDocument()
    expect(screen.getByText(/The News Collector is off for this project/)).toBeInTheDocument()
    expect(screen.getByText('You plan web searches.')).toBeInTheDocument()
    expect(screen.getByText('Hormuz shipping')).toBeInTheDocument()
    expect(screen.getByText('Off on this server')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Workflow & prompts' })).toHaveAttribute(
      'href', '/news-collector/workflow?project_id=1')
  })

  it('translates the template text in Arabic but keeps the prompt as written', async () => {
    await i18n.changeLanguage('ar')
    renderPage()
    expect(await screen.findByText(/التحركات العسكرية والسياسية الإيرانية حول مضيق هرمز/)).toBeInTheDocument()
    expect(screen.getByText('الذهب - عقود COMEX الآجلة لأقرب شهر')).toBeInTheDocument()
    expect(screen.getByText('You plan web searches.')).toBeInTheDocument()
    await i18n.changeLanguage('en')
  })
})
