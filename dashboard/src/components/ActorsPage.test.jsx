import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import i18n from '../i18n/index.js'
import ActorsPage, { ACTORS_PAGE_SIZE } from './ActorsPage'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

const PROJECTS = [{ id: 1, name: 'Project A' }]

const HEZBOLLAH = {
  actor_key: 'hezbollah', label: 'Hezbollah', name_en: 'Hezbollah', name_ar: 'حزب الله', type: 'armed_group',
  in_registry: true, article_count: 3, merged_from: [],
  variants: [
    { name: 'Hezbollah', spellings: ['Hezbollah'], article_count: 1, match: 'registry', merged_from: null, can_split: true, overridden: false },
    { name: 'حزب الله', spellings: ['حزب الله'], article_count: 1, match: 'registry', merged_from: null, can_split: true, overridden: false },
    { name: 'Hizbullah', spellings: ['Hizbullah'], article_count: 1, match: 'registry', merged_from: null, can_split: true, overridden: false },
  ],
}
const ELDERS = {
  actor_key: 'raw:village elder', label: 'Village elders', name_en: null, name_ar: null, type: 'civilians',
  in_registry: false, article_count: 2, merged_from: [],
  variants: [
    { name: 'Village elders', spellings: ['Village elders'], article_count: 2, match: 'unknown', merged_from: null, can_split: false, overridden: false },
  ],
}
const REGISTRY = [{ actor_key: 'idf', type: 'military', name_en: 'Israeli army (IDF)', name_ar: 'الجيش الإسرائيلي', country: 'IL' }]

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="location-search">{location.search}</output>
}

function jsonResponse(body) {
  return { ok: true, json: async () => body }
}

function renderPage() {
  return render(
    <MemoryRouter>
      <ActorsPage projectId={null} projects={PROJECTS} />
    </MemoryRouter>
  )
}

describe('ActorsPage', () => {
  let fetchMock

  beforeEach(() => {
    useAuth.mockReturnValue({ hasPermission: () => true })
    fetchMock = vi.fn((url) => {
      const href = String(url)
      if (href.endsWith('/api/projects/1/actors')) {
        return Promise.resolve(jsonResponse({ actors: [HEZBOLLAH, ELDERS], registry: REGISTRY, registry_version: 'x' }))
      }
      return Promise.resolve(jsonResponse({}))
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  it('lists resolved actors with their spellings and counts', async () => {
    renderPage()
    const row = await screen.findByRole('button', { name: /Hezbollah.*3 articles/ })
    expect(screen.getByText('Not in registry')).toBeInTheDocument()
    fireEvent.click(row)
    expect(screen.getByText('حزب الله')).toBeInTheDocument()
    expect(screen.getByText('Hizbullah')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /Split off/ })).toHaveLength(3)
  })

  it('names registry actors in the interface locale', async () => {
    await i18n.changeLanguage('ar')
    renderPage()
    expect(await screen.findByRole('button', { name: /حزب الله/ })).toBeInTheDocument()
  })

  it('merges an actor into another and reloads the list', async () => {
    renderPage()
    await screen.findByRole('button', { name: /Village elders/ })
    fireEvent.click(screen.getAllByRole('button', { name: /Merge into/ })[1])
    const picker = screen.getByLabelText(/Count "Village elders" as/)
    expect(within(picker).getByRole('option', { name: 'Israeli army (IDF)' })).toBeInTheDocument()
    fireEvent.change(picker, { target: { value: 'hezbollah' } })
    fireEvent.click(screen.getByRole('button', { name: 'Merge' }))
    await waitFor(() => {
      const merge = fetchMock.mock.calls.find(([url]) => String(url).endsWith('/actors/merge'))
      expect(merge).toBeTruthy()
      expect(JSON.parse(merge[1].body)).toEqual({ source_key: 'raw:village elder', target_key: 'hezbollah' })
    })
    await waitFor(() => expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/projects/1/actors'))).toHaveLength(2))
  })

  it('hides corrections from users who cannot edit projects', async () => {
    useAuth.mockReturnValue({ hasPermission: () => false })
    renderPage()
    await screen.findByRole('button', { name: /Village elders/ })
    expect(screen.queryByRole('button', { name: /Merge into/ })).not.toBeInTheDocument()
  })

  it('pages long actor lists and starts a search from the first page', async () => {
    const many = Array.from({ length: ACTORS_PAGE_SIZE + 5 }, (_, index) => ({
      ...ELDERS,
      actor_key: `raw:group ${index + 1}`,
      label: `Group ${index + 1}`,
      article_count: 100 - index,
      variants: [{ ...ELDERS.variants[0], name: `Group ${index + 1}`, spellings: [`Group ${index + 1}`] }],
    }))
    fetchMock.mockImplementation(() => Promise.resolve(jsonResponse({ actors: many, registry: [] })))
    // The list's rows (their expand buttons) - the chart repeats the names.
    const listed = () => screen.getAllByRole('button', { expanded: false })
      .map((button) => button.querySelector('strong')?.textContent).filter(Boolean)
    renderPage()
    await screen.findByText(`1–${ACTORS_PAGE_SIZE} of 30 actors`)
    expect(listed()).toHaveLength(ACTORS_PAGE_SIZE)
    expect(listed()[0]).toBe('Group 1')

    fireEvent.click(screen.getByRole('button', { name: /Next/ }))
    await screen.findByText(`${ACTORS_PAGE_SIZE + 1}–30 of 30 actors`)
    expect(listed()).toEqual(['Group 26', 'Group 27', 'Group 28', 'Group 29', 'Group 30'])
    expect(screen.getByRole('button', { name: '2' })).toHaveAttribute('aria-current', 'page')

    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Group 1' } })
    // Group 1 and Group 10-19 fit on one page: back on page 1, no pager.
    await waitFor(() => expect(listed()[0]).toBe('Group 1'))
    expect(listed()).toHaveLength(11)
    expect(screen.queryByRole('navigation', { name: 'Actors pages' })).not.toBeInTheDocument()
  })

  // App.jsx carries `?project_id=` into the app-wide selection, so the next
  // section opened from the sidebar shows the project picked here.
  it('keeps the picked project in the URL', async () => {
    const projects = [...PROJECTS, { id: 2, name: 'Project B' }]
    render(
      <MemoryRouter initialEntries={['/actors?project_id=1']}>
        <ActorsPage projectId={null} projects={projects} />
        <LocationProbe />
      </MemoryRouter>
    )
    await screen.findByRole('button', { name: /Hezbollah/ })
    fireEvent.change(screen.getByLabelText('Project'), { target: { value: '2' } })
    await waitFor(() => expect(screen.getByTestId('location-search').textContent).toBe('?project_id=2'))
  })
})
