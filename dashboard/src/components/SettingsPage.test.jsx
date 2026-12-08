import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import i18n from '../i18n/index.js'
import SettingsPage from './SettingsPage'
import { useAuth } from '../auth/useAuth.js'
import { listRuntimeSettings } from '../api/adminApi.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))
vi.mock('../api/adminApi.js', () => ({
  listRuntimeSettings: vi.fn(),
  updateRuntimeSetting: vi.fn(),
  resetRuntimeSetting: vi.fn(),
}))

const SETTINGS = {
  LLM_PROVIDER: {
    type: 'enum', choices: ['ollama', 'openai'], value: 'ollama', default: 'ollama', overridden: false,
    description: 'Provider.',
  },
  SENTIMENT_MARKET_REPORTS: {
    type: 'enum', choices: ['exclude', 'include'], value: 'exclude', default: 'exclude', overridden: false,
    description: 'Market reports.',
  },
}

function renderPage() {
  return render(
    <MemoryRouter>
      <SettingsPage />
    </MemoryRouter>
  )
}

describe('SettingsPage choice labels', () => {
  beforeEach(() => {
    useAuth.mockReturnValue({ hasPermission: () => true })
    listRuntimeSettings.mockResolvedValue({ settings: SETTINGS })
  })

  afterEach(async () => {
    await i18n.changeLanguage('en')
  })

  it('shows a choice in the interface language, not the raw value', async () => {
    await i18n.changeLanguage('ar')
    renderPage()
    expect(await screen.findByRole('button', { name: 'استبعاد' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'احتساب' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'exclude' })).not.toBeInTheDocument()
  })

  it('labels the same choices in English', async () => {
    renderPage()
    expect(await screen.findByRole('button', { name: 'Exclude' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Include' })).toBeInTheDocument()
  })

  it('keeps a choice with no label as written (provider names)', async () => {
    await i18n.changeLanguage('ar')
    renderPage()
    expect(await screen.findByRole('button', { name: 'ollama' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'openai' })).toBeInTheDocument()
  })
})
