import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import NewsMapPage from './NewsMapPage'
import { useAuth } from '../auth/useAuth.js'

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }))

// No WebGL in jsdom: the canvas is replaced by a stand-in that exposes what
// the page passed it and lets a test "click" a point.
const canvasProps = { current: null }
vi.mock('./map/NewsMapCanvas.jsx', () => ({
  default: (props) => {
    canvasProps.current = props
    return (
      <div data-testid="map-canvas" data-mode={props.mode} data-selected={props.selectedKey || ''} data-hovered={props.hoveredKey || ''}>
        {props.points.map((point) => (
          <button key={point.place_key} type="button" onClick={() => props.onSelect(point.place_key)}>
            pin:{point.place_key}
          </button>
        ))}
      </div>
    )
  },
}))

vi.mock('../lib/newsMap.js', async (importOriginal) => ({
  ...(await importOriginal()),
  detectBasemap: vi.fn(async () => ({ kind: 'outline' })),
}))

const PROJECTS = [{ id: 1, name: 'Yemen monitor' }, { id: 2, name: 'Other' }]

const MAP = {
  gazetteer_ready: true,
  roles: ['event_site'],
  points: [
    {
      place_key: 'osm:n200', label: 'Haddah, Sanaa', name: 'Haddah', level: 'neighborhood', country_code: 'YE',
      lat: 15.315, lon: 44.186, mention_count: 2, confidence: 0.9, article_count: 2, approximate_count: 0,
      approximate: false, sentiment: { positive: 0, negative: 2, neutral: 0, mixed: 0 }, dominant_sentiment: 'negative',
      top_articles: [{ id: 11, title: 'Airstrike hits Hadda', published: '2026-10-20', sentiment: 'negative', snippet: 'An airstrike hit Hadda', role: 'event_site' }],
    },
    {
      place_key: 'geonames:71137', label: 'Sanaa', name: 'Sanaa', level: 'city', country_code: 'YE',
      lat: 15.35, lon: 44.2, mention_count: 1, confidence: 0.4, article_count: 1, approximate_count: 1,
      approximate: true, sentiment: { positive: 0, negative: 0, neutral: 1, mixed: 0 }, dominant_sentiment: 'neutral',
      top_articles: [],
    },
  ],
  unplaced: [{ mention: 'Wadi Nowhere', parent_hint: null, country_hint: 'Yemen', method: 'no_match', article_count: 1 }],
  summary: { articles_in_scope: 5, articles_located: 3, articles_with_points: 3, points: 2, mentions_placed: 3, mentions_unplaced: 1 },
}

function jsonResponse(body, ok = true, status = 200) {
  return { ok, status, json: async () => body }
}

function renderPage(path = '/map') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <NewsMapPage projectId={null} projects={PROJECTS} />
    </MemoryRouter>,
  )
}

describe('NewsMapPage', () => {
  let fetchMock
  let mapRequests

  beforeEach(() => {
    useAuth.mockReturnValue({ hasPermission: () => true })
    mapRequests = []
    fetchMock = vi.fn(async (url, options) => {
      const href = String(url)
      if (href.startsWith('/api/projects/1/map')) {
        mapRequests.push(new URL(href, 'http://x').searchParams)
        return jsonResponse(MAP)
      }
      if (href === '/api/projects/1/locations/backfill' && options?.method === 'POST') {
        return jsonResponse({ job_id: 'job-1', status: 'running', total: 2, done: 0, located: 0, failed: 0 })
      }
      return jsonResponse({}, false, 404)
    })
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('loads the first project with the dashboard default scope and lists its places', async () => {
    renderPage()
    expect(await screen.findByText('Haddah, Sanaa')).toBeInTheDocument()
    const params = mapRequests[0]
    expect([params.get('period'), params.get('roles'), params.get('locale')]).toEqual(['30d', 'event_site', 'en'])
    expect(screen.getByText('3 of 5 articles placed on the map')).toBeInTheDocument()
    expect(screen.getByText('Approximate')).toBeInTheDocument()
    expect(screen.getByText('Wadi Nowhere')).toBeInTheDocument()
    expect(screen.getByText(/Not in the gazetteer/)).toBeInTheDocument()
  })

  it('opens a clicked point with its articles and an evidence link for all of them', async () => {
    renderPage()
    fireEvent.click(await screen.findByText('pin:osm:n200'))
    const heading = await screen.findByRole('heading', { name: 'Haddah, Sanaa' })
    const panel = heading.closest('.news-map-selected')
    expect(within(panel).getByText('Airstrike hits Hadda').closest('a')).toHaveAttribute('href', '/articles/11')
    expect(within(panel).getByText('An airstrike hit Hadda')).toBeInTheDocument()
    expect(within(panel).getByText('View all 2 articles').closest('a')).toHaveAttribute(
      'href',
      '/articles?project_id=1&period=30d&place=osm%3An200&place_roles=event_site&place_label=Haddah%2C+Sanaa',
    )
    expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-selected', 'osm:n200')
    fireEvent.click(within(panel).getByText('Back to all places'))
    expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-selected', '')
  })

  it('refetches for another period and role set, and switches view mode without refetching', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    fireEvent.click(screen.getByRole('button', { name: 'Last 7 days' }))
    await waitFor(() => expect(mapRequests.at(-1).get('period')).toBe('7d'))
    fireEvent.click(screen.getByRole('button', { name: 'All places mentioned' }))
    await waitFor(() => expect(mapRequests.at(-1).get('roles')).toBe('all'))
    const requests = mapRequests.length
    fireEvent.click(screen.getByRole('button', { name: 'Heatmap' }))
    expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-mode', 'heatmap')
    expect(screen.getByText('Article density')).toBeInTheDocument()
    expect(mapRequests).toHaveLength(requests)
  })

  it('offers to locate the articles that have no locations yet', async () => {
    renderPage()
    expect(await screen.findByText("2 articles haven't been located yet")).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Locate articles/ }))
    expect(await screen.findByText('Locating 0 of 2…')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Stop/ })).toBeInTheDocument()
  })

  it('hides the locate button from users who may not run analysis', async () => {
    useAuth.mockReturnValue({ hasPermission: (key) => key !== 'pipeline.run' })
    renderPage()
    expect(await screen.findByText("2 articles haven't been located yet")).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Locate articles/ })).not.toBeInTheDocument()
  })

  it('explains a missing gazetteer instead of offering to locate', async () => {
    fetchMock.mockImplementation(async (url) => (
      String(url).startsWith('/api/projects/1/map')
        ? jsonResponse({ ...MAP, gazetteer_ready: false, points: [], unplaced: [] })
        : jsonResponse({}, false, 404)
    ))
    renderPage()
    expect(await screen.findByText('No place-name gazetteer installed')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Locate articles/ })).not.toBeInTheDocument()
  })

  it('reads its scope from the URL', async () => {
    renderPage('/map?project_id=1&period=all&roles=all&mode=heatmap')
    await screen.findByText('Haddah, Sanaa')
    expect([mapRequests[0].get('period'), mapRequests[0].get('roles')]).toEqual(['all', 'all'])
    expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-mode', 'heatmap')
  })

  it('tells the canvas how to word its tooltips', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    expect(canvasProps.current.tooltipText({ label: 'Haddah, Sanaa', article_count: 2 })).toBe('Haddah, Sanaa · 2 articles')
    expect(canvasProps.current.clusterTooltipText({ article_count: 1 })).toBe('1 article here - click to zoom in')
  })

  it('keeps the filters and the locate banner inside the map card', async () => {
    renderPage()
    const banner = (await screen.findByText("2 articles haven't been located yet")).closest('.news-map-banner')
    const frame = screen.getByTestId('map-canvas').closest('.news-map-frame')
    expect(frame).toContainElement(banner)
    expect(frame).toContainElement(screen.getByRole('group', { name: 'Period' }))
  })

  it('expands the map card to fullscreen and back', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    const frame = screen.getByTestId('map-canvas').closest('.news-map-frame')
    fireEvent.click(screen.getByRole('button', { name: 'Fullscreen' }))
    expect(frame).toHaveClass('is-expanded')
    // The side column is out of view in fullscreen: a selected place opens over the map.
    fireEvent.click(screen.getByText('pin:osm:n200'))
    expect((await screen.findByRole('heading', { name: 'Haddah, Sanaa' })).closest('.news-map-selected')).toHaveClass('news-map-sheet')
    fireEvent.click(screen.getByRole('button', { name: 'Exit fullscreen' }))
    expect(frame).not.toHaveClass('is-expanded')
    expect(screen.getByRole('heading', { name: 'Haddah, Sanaa' }).closest('.news-map-selected')).not.toHaveClass('news-map-sheet')
  })

  it('collapses the legend card', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    const toggle = screen.getByRole('button', { name: 'Legend' })
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Size: number of articles')).not.toBeInTheDocument()
  })

  describe('with places grouped by city', () => {
    const GROUPED = {
      ...MAP,
      points: [
        { ...MAP.points[0], city_key: 'geonames:71137', city_label: 'Sanaa' },
        { ...MAP.points[1], city_key: 'geonames:71137', city_label: 'Sanaa' },
      ],
    }

    beforeEach(() => {
      fetchMock.mockImplementation(async (url) => {
        const href = String(url)
        if (href.startsWith('/api/projects/1/map')) {
          mapRequests.push(new URL(href, 'http://x').searchParams)
          return jsonResponse(GROUPED)
        }
        return jsonResponse({}, false, 404)
      })
    })

    it('lists neighborhoods under their city, and zooms to a city or a country in one click', async () => {
      renderPage()
      const country = (await screen.findByRole('heading', { name: 'Yemen' })).closest('section')
      const hadda = within(country).getByText('Haddah')
      expect(hadda.closest('.news-map-children')).toBeInTheDocument()
      expect(within(country).getByText('Sanaa').closest('.news-map-city-head')).toBeInTheDocument()

      fireEvent.click(within(country).getByRole('button', { name: 'Zoom to Sanaa' }))
      expect(canvasProps.current.focus).toMatchObject({ bounds: [[44.186, 15.315], [44.2, 15.35]], maxZoom: 13 })
      const firstId = canvasProps.current.focus.id
      fireEvent.click(within(country).getByRole('button', { name: 'Zoom to Yemen' }))
      expect(canvasProps.current.focus.maxZoom).toBe(8)
      expect(canvasProps.current.focus.id).toBeGreaterThan(firstId)

      fireEvent.click(within(country).getByRole('button', { name: 'Hide places in Sanaa' }))
      expect(within(country).queryByText('Haddah')).not.toBeInTheDocument()
      // A point hovered on the map whose row is folded away lights up its city.
      act(() => canvasProps.current.onHover('osm:n200'))
      expect(country.querySelector('.news-map-city-head')).toHaveClass('is-hovered')
    })

    it('keeps the hovered place in sync between the list and the map', async () => {
      renderPage()
      const row = (await screen.findByText('Haddah')).closest('button')
      fireEvent.mouseEnter(row)
      expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-hovered', 'osm:n200')
      fireEvent.mouseLeave(row)
      expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-hovered', '')

      act(() => canvasProps.current.onHover('geonames:71137'))
      expect(screen.getByText('Sanaa').closest('button')).toHaveClass('is-hovered')
      expect(row).not.toHaveClass('is-hovered')
      act(() => canvasProps.current.onHover(null))
      expect(screen.getByText('Sanaa').closest('button')).not.toHaveClass('is-hovered')
    })
  })

  it('searches the places on the map and flies to the one picked', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    const input = screen.getByRole('combobox', { name: 'Search places on the map' })
    fireEvent.change(input, { target: { value: 'hadda' } })
    const options = within(screen.getByRole('listbox')).getAllByRole('option')
    expect(options.map((option) => option.textContent)).toEqual(['Haddah, Sanaa2'])
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-selected', 'osm:n200')
    expect(canvasProps.current.focus).toMatchObject({ bounds: [[44.186, 15.315], [44.186, 15.315]], maxZoom: 12 })
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()

    fireEvent.change(input, { target: { value: 'nowhere' } })
    expect(screen.getByText('No place on the map matches')).toBeInTheDocument()
  })

  it('filters by sentiment and category from chips, and carries them into the evidence link', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    const sentiment = screen.getByRole('group', { name: 'Sentiment' })
    fireEvent.click(within(sentiment).getByRole('button', { name: 'Negative' }))
    await waitFor(() => expect(mapRequests.at(-1).get('sentiment')).toBe('negative'))
    fireEvent.click(within(screen.getByRole('group', { name: 'Category' })).getByRole('button', { name: 'Opinion' }))
    await waitFor(() => expect(mapRequests.at(-1).get('category')).toBe('opinion'))
    expect(within(sentiment).getByRole('button', { name: 'Negative' })).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(screen.getByText('pin:osm:n200'))
    const panel = (await screen.findByRole('heading', { name: 'Haddah, Sanaa' })).closest('.news-map-selected')
    const href = within(panel).getByText('View all 2 articles').closest('a').getAttribute('href')
    const params = new URL(href, 'http://x').searchParams
    expect([params.get('sentiment'), params.get('category'), params.get('place')]).toEqual(['negative', 'opinion', 'osm:n200'])

    // A second click on the active chip removes it; "Clear filters" removes both.
    fireEvent.click(within(sentiment).getByRole('button', { name: 'Negative' }))
    await waitFor(() => expect(mapRequests.at(-1).get('sentiment')).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    await waitFor(() => expect(mapRequests.at(-1).get('category')).toBeNull())
  })

  it('reads its filters from the URL', async () => {
    renderPage('/map?project_id=1&sentiment=negative&category=review')
    await screen.findByText('Haddah, Sanaa')
    expect([mapRequests[0].get('sentiment'), mapRequests[0].get('category')]).toEqual(['negative', 'review'])
    // A category outside the news chips still shows, so it can be removed.
    expect(within(screen.getByRole('group', { name: 'Category' })).getByRole('button', { name: 'Review' }))
      .toHaveAttribute('aria-pressed', 'true')
  })

  it('on a phone, opens a selected place as a bottom sheet and starts with the legend folded', async () => {
    vi.stubGlobal('matchMedia', vi.fn((query) => ({
      matches: query === '(max-width: 700px)', addEventListener: vi.fn(), removeEventListener: vi.fn(),
    })))
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    expect(screen.getByRole('button', { name: 'Legend' })).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(screen.getByText('pin:osm:n200'))
    const panel = (await screen.findByRole('heading', { name: 'Haddah, Sanaa' })).closest('.news-map-selected')
    expect(panel).toHaveClass('news-map-sheet')
    // The places list stays below the map meanwhile.
    expect(screen.getByRole('heading', { name: 'Places' })).toBeInTheDocument()
  })
})

describe('NewsMapPage - approximate points, precision and corrections', () => {
  const APPROX_MAP = {
    ...MAP,
    points: MAP.points.map((point) => (point.place_key === 'geonames:71137'
      ? { ...point, approximate_names: [{ name: 'Shumaila', article_count: 1 }] }
      : point)),
  }
  let mapRequests
  let calls

  beforeEach(() => {
    useAuth.mockReturnValue({ hasPermission: () => true })
    mapRequests = []
    calls = []
    vi.stubGlobal('fetch', vi.fn(async (url, options) => {
      const href = String(url)
      calls.push({ href, method: options?.method || 'GET', body: options?.body ? JSON.parse(options.body) : null })
      if (href.startsWith('/api/projects/1/map')) {
        mapRequests.push(new URL(href, 'http://x').searchParams)
        return jsonResponse(APPROX_MAP)
      }
      // A click far from any gazetteer place.
      if (href.startsWith('/api/projects/1/locations/nearby') && href.includes('lat=15.6&')) {
        return jsonResponse({ places: [] })
      }
      if (href.startsWith('/api/projects/1/locations/nearby')) {
        return jsonResponse({ places: [
          { place_key: 'osm:n9', label: 'Wadi Nowhere, Sanaa', level: 'village', distance_km: 0.4, same_name: true, lat: 15.3, lon: 44.1 },
          { place_key: 'geonames:71137', label: 'Sanaa', level: 'city', distance_km: 6.2, same_name: false, lat: 15.35, lon: 44.2 },
        ] })
      }
      if (href.startsWith('/api/projects/1/places?')) {
        return jsonResponse({ places: [
          { place_key: 'geonames:703448', label: 'Kyiv', label_ar: 'كييف', level: 'city', country_code: 'UA', lat: 50.45, lon: 30.52 },
        ] })
      }
      if (href === '/api/projects/1/locations/overrides' && options?.method === 'POST') {
        const body = JSON.parse(options.body)
        return jsonResponse({
          override_id: 41, created: true, version: '2026-11-12T10:00:00.123456+00:00', articles: 1,
          reresolved: { articles: 3, project_ids: [1] },
          place: body.custom_place
            ? { place_key: 'custom:abc', label: body.custom_place.name, label_ar: 'x' }
            : (body.place_key ? { place_key: body.place_key, label: 'Wadi Nowhere, Sanaa', label_ar: 'x' } : null),
        })
      }
      if (href.startsWith('/api/projects/1/locations/overrides/41?') && options?.method === 'DELETE') {
        return jsonResponse({ override_id: 41, reresolved: {} })
      }
      return jsonResponse({}, false, 404)
    }))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('says what an approximate point stands for, on hover and in its panel', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    const text = canvasProps.current.tooltipText({ place_key: 'geonames:71137', label: 'Sanaa', article_count: 1 })
    expect(text).toBe('Sanaa · 1 article\n1 article names Shumaila - not in the gazetteer, so placed at Sanaa')
    expect(canvasProps.current.tooltipText({ place_key: 'osm:n200', label: 'Haddah, Sanaa', article_count: 2 }))
      .toBe('Haddah, Sanaa · 2 articles')
    fireEvent.click(screen.getByText('pin:geonames:71137'))
    const heading = await screen.findByRole('heading', { name: 'Sanaa' })
    expect(within(heading.closest('.news-map-selected'))
      .getByText('1 article names Shumaila - not in the gazetteer, so placed at Sanaa')).toBeInTheDocument()
  })

  it('can show only exact matches, and its evidence link says so', async () => {
    renderPage()
    await screen.findByText('Haddah, Sanaa')
    expect(mapRequests[0].get('precision')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Only exact matches' }))
    await waitFor(() => expect(mapRequests.at(-1).get('precision')).toBe('exact'))
    fireEvent.click(await screen.findByText('pin:osm:n200'))
    const link = (await screen.findByText('View all 2 articles')).closest('a')
    expect(link.getAttribute('href')).toContain('place_precision=exact')
  })

  it('picks where an unplaced mention is on the map, then can undo it', async () => {
    renderPage()
    await screen.findByText('Wadi Nowhere')
    fireEvent.click(screen.getByRole('button', { name: /Pick location/ }))
    expect(canvasProps.current.pickActive).toBe(true)
    expect(screen.getByRole('dialog', { name: 'Where is Wadi Nowhere?' })).toBeInTheDocument()
    await act(async () => { canvasProps.current.onPick({ lat: 15.3, lon: 44.1 }) })
    const nearby = calls.find((call) => call.href.startsWith('/api/projects/1/locations/nearby'))
    const params = new URL(nearby.href, 'http://x').searchParams
    expect([params.get('lat'), params.get('lon'), params.get('mention')]).toEqual(['15.3', '44.1', 'Wadi Nowhere'])
    expect(canvasProps.current.pickMarker).toEqual({ lat: 15.3, lon: 44.1 })
    expect(await screen.findByText('Same name')).toBeInTheDocument()
    const requestsBefore = mapRequests.length
    fireEvent.click(screen.getByText('Wadi Nowhere, Sanaa'))
    expect(await screen.findByText('Wadi Nowhere is now placed at Wadi Nowhere, Sanaa (1 article updated).')).toBeInTheDocument()
    const saved = calls.find((call) => call.method === 'POST' && call.href.endsWith('/locations/overrides'))
    expect(saved.body).toEqual({ mention: 'Wadi Nowhere', parent_hint: null, country_hint: 'Yemen', place_key: 'osm:n9' })
    expect(canvasProps.current.pickActive).toBe(false)
    await waitFor(() => expect(mapRequests.length).toBeGreaterThan(requestsBefore))
    fireEvent.click(screen.getByRole('button', { name: /Undo/ }))
    expect(await screen.findByText('Correction for Wadi Nowhere undone.')).toBeInTheDocument()
    const undone = calls.find((call) => call.method === 'DELETE' && call.href.includes('/locations/overrides/41?'))
    expect(new URL(undone.href, 'http://x').searchParams.get('version')).toBe('2026-11-12T10:00:00.123456+00:00')
  })

  it('while picking, searches the whole gazetteer and offers the place found first', async () => {
    renderPage()
    await screen.findByText('Wadi Nowhere')
    const input = screen.getByRole('combobox', { name: 'Search places on the map' })
    // Not picking: only the map's own places, no gazetteer request.
    fireEvent.change(input, { target: { value: 'kyiv' } })
    expect(screen.getByText('No place on the map matches')).toBeInTheDocument()
    fireEvent.change(input, { target: { value: '' } })

    fireEvent.click(screen.getByRole('button', { name: /Pick location/ }))
    fireEvent.change(input, { target: { value: 'kyiv' } })
    expect(input).toHaveAttribute('placeholder', 'Search any place…')
    expect(await screen.findByText('In the gazetteer')).toBeInTheDocument()
    const search = calls.find((call) => call.href.startsWith('/api/projects/1/places?'))
    expect(new URL(search.href, 'http://x').searchParams.get('q')).toBe('kyiv')
    // The list opens under the search box, not over it.
    expect(screen.getByRole('listbox').style.top).not.toBe('')

    await act(async () => { fireEvent.keyDown(input, { key: 'Enter' }) })
    expect(canvasProps.current.focus).toMatchObject({ bounds: [[30.52, 50.45], [30.52, 50.45]] })
    expect(canvasProps.current.pickMarker).toEqual({ lat: 50.45, lon: 30.52 })
    const panel = screen.getByRole('dialog', { name: 'Where is Wadi Nowhere?' })
    const choices = await within(panel).findAllByRole('button', { name: /,|Kyiv/ })
    expect(choices[0]).toHaveTextContent('Kyiv')
    fireEvent.click(choices[0])
    await waitFor(() => {
      const saved = calls.find((call) => call.method === 'POST' && call.href.endsWith('/locations/overrides'))
      expect(saved?.body.place_key).toBe('geonames:703448')
    })
  })

  it('Escape in the search box closes the results without cancelling the pick', async () => {
    renderPage()
    await screen.findByText('Wadi Nowhere')
    fireEvent.click(screen.getByRole('button', { name: /Pick location/ }))
    const input = screen.getByRole('combobox', { name: 'Search places on the map' })
    fireEvent.change(input, { target: { value: 'kyiv' } })
    expect(await screen.findByText('In the gazetteer')).toBeInTheDocument()

    fireEvent.keyDown(input, { key: 'Escape' })
    expect(input).toHaveValue('')
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: 'Where is Wadi Nowhere?' })).toBeInTheDocument()

    // With nothing left to clear, Escape cancels picking as before.
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(screen.queryByRole('dialog', { name: 'Where is Wadi Nowhere?' })).not.toBeInTheDocument()
  })

  it('places a mention exactly where clicked when no gazetteer place is near', async () => {
    renderPage()
    await screen.findByText('Wadi Nowhere')
    fireEvent.click(screen.getByRole('button', { name: /Pick location/ }))
    await act(async () => { canvasProps.current.onPick({ lat: 15.6, lon: 32.5 }) })
    const form = await screen.findByRole('form', { name: 'Place it exactly here' })
    const name = within(form).getByRole('textbox', { name: 'Name' })
    expect(name).toHaveValue('Wadi Nowhere')
    fireEvent.change(name, { target: { value: 'Wadi Nowhere East' } })
    fireEvent.change(within(form).getByRole('combobox', { name: 'Kind of place' }), { target: { value: 'village' } })
    fireEvent.click(within(form).getByRole('button', { name: 'Place it here' }))
    expect(await screen.findByText('Wadi Nowhere is now placed at Wadi Nowhere East (1 article updated).')).toBeInTheDocument()
    const saved = calls.find((call) => call.method === 'POST' && call.href.endsWith('/locations/overrides'))
    expect(saved.body).toEqual({
      mention: 'Wadi Nowhere', parent_hint: null, country_hint: 'Yemen', place_key: null,
      custom_place: { name: 'Wadi Nowhere East', level: 'village', lat: 15.6, lon: 32.5 },
    })
    expect(screen.getByTestId('map-canvas')).toHaveAttribute('data-selected', 'custom:abc')
  })

  it('keeps the exact-spot form folded when gazetteer places are offered', async () => {
    renderPage()
    await screen.findByText('Wadi Nowhere')
    fireEvent.click(screen.getByRole('button', { name: /Pick location/ }))
    await act(async () => { canvasProps.current.onPick({ lat: 15.3, lon: 44.1 }) })
    await screen.findByText('Same name')
    expect(screen.queryByRole('form', { name: 'Place it exactly here' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Not in the list\? Place it exactly here/ }))
    expect(screen.getByRole('form', { name: 'Place it exactly here' })).toBeInTheDocument()
  })

  it('marks an unplaced mention as not a place in one click', async () => {
    renderPage()
    await screen.findByText('Wadi Nowhere')
    fireEvent.click(screen.getByRole('button', { name: /Not a place/ }))
    expect(await screen.findByText(/Wadi Nowhere is marked as not a place/)).toBeInTheDocument()
    const saved = calls.find((call) => call.method === 'POST' && call.href.endsWith('/locations/overrides'))
    expect(saved.body.place_key).toBeNull()
  })

  it('offers no corrections to users who may not change projects', async () => {
    useAuth.mockReturnValue({ hasPermission: (key) => key !== 'projects.update' })
    renderPage()
    await screen.findByText('Wadi Nowhere')
    expect(screen.queryByRole('button', { name: /Pick location/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Not a place/ })).not.toBeInTheDocument()
  })
})
