import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import i18n from '../../i18n/index.js'
import SentimentPovSection from './SentimentPovSection'
import { useAuth } from '../../auth/useAuth.js'
import { clearSentimentPov, getSentimentPov, saveSentimentPov } from '../../api/sentimentPovApi.js'

vi.mock('../../auth/useAuth.js', () => ({ useAuth: vi.fn() }))
vi.mock('../../api/sentimentPovApi.js', () => ({
  getSentimentPov: vi.fn(),
  saveSentimentPov: vi.fn(),
  clearSentimentPov: vi.fn(),
}))

const PROJECTS = [{ id: 3, name: 'Yemen-Saudi' }, { id: 4, name: 'Lebanon fuel' }]
const LEBANON = {
  name_en: 'Lebanon', name_ar: 'لبنان', country: 'LB', aliases: ['Beirut'], description: 'its people',
  configured: true, key: 'lebanon',
}
const NONE = { name_en: '', name_ar: '', country: '', aliases: [], description: '', configured: false, key: '' }

describe('SentimentPovSection', () => {
  beforeEach(() => {
    useAuth.mockReturnValue({ hasPermission: (key) => key === 'projects.update' })
    getSentimentPov.mockImplementation((projectId) => Promise.resolve({ point_of_view: projectId === '3' ? LEBANON : NONE }))
    saveSentimentPov.mockImplementation((_id, pov) => Promise.resolve({ point_of_view: { ...pov, configured: true, key: 'x' } }))
    clearSentimentPov.mockResolvedValue({ point_of_view: NONE })
  })

  afterEach(async () => {
    vi.clearAllMocks()
    await i18n.changeLanguage('en')
  })

  it("loads the first project's point of view into the form", async () => {
    render(<SentimentPovSection projects={PROJECTS} />)
    expect(await screen.findByDisplayValue('Lebanon')).toBeInTheDocument()
    expect(screen.getByDisplayValue('لبنان')).toBeInTheDocument()
    expect(screen.getByDisplayValue('Beirut')).toBeInTheDocument()
    expect(getSentimentPov).toHaveBeenCalledWith('3', expect.anything())
  })

  it('saves a new point of view for the picked project', async () => {
    render(<SentimentPovSection projects={PROJECTS} />)
    await screen.findByDisplayValue('Lebanon')
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '4' } })
    await waitFor(() => expect(getSentimentPov).toHaveBeenCalledWith('4', expect.anything()))
    const save = screen.getByRole('button', { name: 'Save' })
    expect(save).toBeDisabled()
    fireEvent.change(screen.getByPlaceholderText('e.g. Lebanon'), { target: { value: 'Saudi Arabia' } })
    fireEvent.change(screen.getByPlaceholderText('LB'), { target: { value: 'sa' } })
    fireEvent.change(screen.getByPlaceholderText('e.g. Lebanese state, Beirut'), { target: { value: 'KSA, Riyadh ,' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(saveSentimentPov).toHaveBeenCalledWith('4', {
      name_en: 'Saudi Arabia', name_ar: '', country: 'SA', aliases: ['KSA', 'Riyadh'], description: '',
    }))
    expect(await screen.findByText('Saved')).toBeInTheDocument()
  })

  it('clears a configured point of view', async () => {
    render(<SentimentPovSection projects={PROJECTS} />)
    await screen.findByDisplayValue('Lebanon')
    fireEvent.click(screen.getByRole('button', { name: 'Clear' }))
    await waitFor(() => expect(clearSentimentPov).toHaveBeenCalledWith('3'))
    await waitFor(() => expect(screen.queryByDisplayValue('Lebanon')).not.toBeInTheDocument())
  })

  it('ignores a save that returns after another project was picked', async () => {
    let finishSave
    saveSentimentPov.mockImplementation(() => new Promise((resolve) => { finishSave = resolve }))
    render(<SentimentPovSection projects={PROJECTS} />)
    await screen.findByDisplayValue('Lebanon')
    fireEvent.change(screen.getByPlaceholderText('e.g. Lebanon'), { target: { value: 'Lebanon (state)' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(saveSentimentPov).toHaveBeenCalledWith('3', expect.anything()))

    fireEvent.change(screen.getByRole('combobox'), { target: { value: '4' } })
    const nameInput = screen.getByPlaceholderText('e.g. Lebanon')
    await waitFor(() => expect(nameInput).not.toBeDisabled())
    finishSave({ point_of_view: { ...LEBANON, name_en: 'Lebanon (state)', key: 'lebanon (state)' } })
    await new Promise((resolve) => setTimeout(resolve, 0))

    // Project 4 keeps its own (empty) point of view and stays editable.
    expect(screen.getByRole('combobox')).toHaveValue('4')
    expect(nameInput).toHaveValue('')
    expect(nameInput).not.toBeDisabled()
    expect(screen.queryByDisplayValue('Lebanon (state)')).not.toBeInTheDocument()
    expect(screen.queryByText('Saved')).not.toBeInTheDocument()
    fireEvent.change(nameInput, { target: { value: 'Saudi Arabia' } })
    expect(screen.getByRole('button', { name: 'Save' })).not.toBeDisabled()
  })

  it('is read-only without projects.update', async () => {
    useAuth.mockReturnValue({ hasPermission: () => false })
    render(<SentimentPovSection projects={PROJECTS} />)
    expect(await screen.findByDisplayValue('Lebanon')).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Clear' })).not.toBeInTheDocument()
  })

  it('shows in Arabic', async () => {
    await i18n.changeLanguage('ar')
    render(<SentimentPovSection projects={PROJECTS} />)
    expect(await screen.findByText('وجهة النظر في تحليل المشاعر')).toBeInTheDocument()
  })

  it('renders nothing without projects', () => {
    const { container } = render(<SentimentPovSection projects={[]} />)
    expect(container).toBeEmptyDOMElement()
  })
})
