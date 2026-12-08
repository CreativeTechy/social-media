import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import UnplacedList from './UnplacedList'

const entry = (mention, extra = {}) => ({
  mention, parent_hint: null, country_hint: 'Yemen', method: 'no_match', article_count: 1, role: 'event_site',
  snippet: null, articles: [], ...extra,
})

const ENTRIES = [
  entry('Shumaila', {
    parent_hint: 'Sanaa', article_count: 5, snippet: 'clashes in Shumaila overnight',
    articles: [{ id: 7, title: 'Clashes in the capital' }, { id: 8, title: 'Second report' }, { id: 9, title: 'Third' }],
  }),
  entry('Al Qahira', { method: 'ambiguous', article_count: 3 }),
  entry('The Ministry', { article_count: 2, role: 'mentioned' }),
  ...['Wadi A', 'Wadi B', 'Wadi C', 'Wadi D', 'Wadi E'].map((name) => entry(name)),
]

function Harness(props) {
  const { t } = useTranslation(['map'])
  return <UnplacedList t={t} fmt={(value) => String(value)} {...props} />
}

function renderList(props = {}) {
  const handlers = { onPick: vi.fn(), onCancelPick: vi.fn(), onNotAPlace: vi.fn() }
  render(
    <MemoryRouter>
      <Harness entries={ENTRIES} total={ENTRIES.length} canCorrect {...handlers} {...props} />
    </MemoryRouter>,
  )
  return handlers
}

const rowOf = (name) => screen.getByText(name).closest('li')

describe('UnplacedList', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('shows each mention with its reason, context and articles', () => {
    renderList()
    expect(screen.getByRole('button', { name: /Not on the map/ })).toHaveAttribute('aria-expanded', 'true')
    const row = rowOf('Shumaila')
    expect(within(row).getByText('in Sanaa')).toBeInTheDocument()
    expect(within(row).getByText('clashes in Shumaila overnight')).toBeInTheDocument()
    expect(within(row).getByText('Clashes in the capital').closest('a')).toHaveAttribute('href', '/articles/7')
    expect(within(row).getByText('and 2 more articles')).toBeInTheDocument()
    expect(within(rowOf('The Ministry')).getByText('Mentioned')).toBeInTheDocument()
  })

  it('previews the busiest five and shows the rest on request', () => {
    renderList()
    expect(screen.queryByText('Wadi C')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show all 8' }))
    expect(screen.getByText('Wadi E')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show fewer' }))
    expect(screen.queryByText('Wadi E')).not.toBeInTheDocument()
  })

  it('searches and filters by reason', () => {
    renderList()
    fireEvent.change(screen.getByPlaceholderText('Search these places…'), { target: { value: 'wadi e' } })
    expect(screen.getByText('Wadi E')).toBeInTheDocument()
    expect(screen.queryByText('Shumaila')).not.toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('Search these places…'), { target: { value: 'nothing like it' } })
    expect(screen.getByText('No place here matches.')).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('Search these places…'), { target: { value: '' } })
    fireEvent.click(screen.getByRole('button', { name: /Several matches/ }))
    expect(screen.getByText('Al Qahira')).toBeInTheDocument()
    expect(screen.queryByText('Shumaila')).not.toBeInTheDocument()
  })

  it('folds away and remembers it', () => {
    renderList()
    fireEvent.click(screen.getByRole('button', { name: /Not on the map/ }))
    expect(screen.queryByText('Shumaila')).not.toBeInTheDocument()
    expect(window.localStorage.getItem('newsMap.unplacedOpen')).toBe('0')
  })

  it('keeps the row being picked in view and wires the actions', () => {
    const handlers = renderList({ pickingEntry: ENTRIES[7] })
    const picked = rowOf('Wadi E')
    expect(picked).toHaveClass('is-picking')
    fireEvent.click(within(picked).getByRole('button', { name: /Picking/ }))
    expect(handlers.onCancelPick).toHaveBeenCalled()
    fireEvent.click(within(rowOf('Shumaila')).getByRole('button', { name: /Pick location/ }))
    expect(handlers.onPick).toHaveBeenCalledWith(ENTRIES[0])
    fireEvent.click(within(rowOf('Shumaila')).getByRole('button', { name: /Not a place/ }))
    expect(handlers.onNotAPlace).toHaveBeenCalledWith(ENTRIES[0])
  })

  it('says when the list is capped, and hides fixes from readers', () => {
    renderList({ total: 120, canCorrect: false })
    expect(screen.getByText('Showing the 8 most-named of 120 places.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Pick location/ })).not.toBeInTheDocument()
  })
})
