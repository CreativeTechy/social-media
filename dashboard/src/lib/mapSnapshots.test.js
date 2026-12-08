import { describe, it, expect, vi } from 'vitest'

vi.mock('maplibre-gl', () => ({}))
vi.mock('./maplibreSetup.js', () => ({ ensureMapGlobals: vi.fn() }))
vi.mock('../api/mapApi.js', () => ({ getProjectMap: vi.fn() }))

const {
  areaGroups, areaKey, captureMapSnapshots, groupByRegion, regionKey, spreadCircles, RADIUS_SCALE, SNAPSHOT_WIDTH, SNAPSHOT_HEIGHT,
} = await import('./mapSnapshots.js')
const { circleRadius } = await import('./newsMap.js')
const { getProjectMap } = await import('../api/mapApi.js')

describe('captureMapSnapshots', () => {
  it('asks for the place names in the export language', async () => {
    getProjectMap.mockResolvedValue({ gazetteer_ready: false, points: [] })
    await expect(captureMapSnapshots(7, { period: '30d' }, { locale: 'ar' })).resolves.toEqual({})
    expect(getProjectMap).toHaveBeenCalledWith(7, { period: '30d', locale: 'ar' }, undefined)
  })
})

describe('regionKey / groupByRegion', () => {
  it('groups by country code like the PDF does, with "other" for none', () => {
    const points = [
      { place_key: 'a', country_code: 'ye' },
      { place_key: 'b', country_code: 'LB' },
      { place_key: 'c', country_code: 'YE ' },
      { place_key: 'd' },
    ]
    expect(regionKey(points[0])).toBe('YE')
    expect(regionKey(points[3])).toBe('other')
    const groups = groupByRegion(points)
    expect([...groups.keys()]).toEqual(['YE', 'LB', 'other'])
    expect(groups.get('YE').map((point) => point.place_key)).toEqual(['a', 'c'])
  })
})

describe('areaGroups / areaKey', () => {
  // The same places as test_map_snapshot.py's AreaGroupsTests, which must
  // split them the same way.
  const points = [
    { place_key: 'geonames:sanaa', lat: 15.35, lon: 44.21, article_count: 4 },
    { place_key: 'osm:hadda', lat: 15.31, lon: 44.19, article_count: 1 },
    { place_key: 'osm:far-edge', lat: 15.52, lon: 44.25, article_count: 1 },
    { place_key: 'geonames:aden', lat: 12.78, lon: 45.04, article_count: 6 },
    { place_key: 'geonames:taiz', lat: 13.58, lon: 44.02, article_count: 2 },
    { place_key: 'nowhere', article_count: 9 },
  ]

  it('chains nearby places into one area, busiest area and place first', () => {
    const areas = areaGroups(points)
    expect(areas.map((area) => area.map((point) => point.place_key))).toEqual([
      ['nowhere'],
      ['geonames:aden'],
      ['geonames:sanaa', 'osm:far-edge', 'osm:hadda'],
      ['geonames:taiz'],
    ])
    expect(areaKey('YE', areas[2])).toBe('YE~geonames:sanaa')
  })

  it('does not depend on the order of the points', () => {
    const keys = (list) => areaGroups(list).map((area) => areaKey('YE', area))
    expect(keys([...points].reverse())).toEqual(keys(points))
  })
})

describe('spreadCircles', () => {
  const apart = (items) => items.every((a, i) => items.slice(i + 1).every((b) => (
    Math.hypot(a.x - b.x, a.y - b.y) >= circleRadius(a.count, RADIUS_SCALE) + circleRadius(b.count, RADIUS_SCALE) - 0.01
  )))

  it('pushes overlapping circles apart, the smaller one further', () => {
    const items = [{ count: 25, x: 200, y: 200 }, { count: 1, x: 203, y: 200 }]
    spreadCircles(items)
    expect(apart(items)).toBe(true)
    expect(Math.abs(items[1].x - 203)).toBeGreaterThan(Math.abs(items[0].x - 200))
  })

  it('separates places on the very same spot and keeps everything in the picture', () => {
    const items = Array.from({ length: 6 }, () => ({ count: 4, x: 3, y: 3 }))
    spreadCircles(items)
    expect(apart(items)).toBe(true)
    items.forEach((item) => {
      expect(item.x).toBeGreaterThanOrEqual(circleRadius(4, RADIUS_SCALE))
      expect(item.x).toBeLessThanOrEqual(SNAPSHOT_WIDTH - circleRadius(4, RADIUS_SCALE))
      expect(item.y).toBeLessThanOrEqual(SNAPSHOT_HEIGHT - circleRadius(4, RADIUS_SCALE))
    })
  })

  it('leaves circles that already stand apart where they are', () => {
    const items = [{ count: 1, x: 100, y: 100 }, { count: 1, x: 300, y: 100 }]
    spreadCircles(items)
    expect(items).toEqual([{ count: 1, x: 100, y: 100 }, { count: 1, x: 300, y: 100 }])
  })
})
