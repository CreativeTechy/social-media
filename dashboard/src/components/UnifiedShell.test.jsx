// Phase 06: the unified shell - the combined Runs view with colliding ids,
// the untyped run link, permission-hidden navigation, and Arabic RTL
// navigation through the new entries.
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../i18n/index.js';
import { useAuth } from '../auth/useAuth.js';
import AppShell from './AppShell.jsx';
import RunsPage from './RunsPage.jsx';
import RunLookupPage from './RunLookupPage.jsx';
import { RequirePermission } from '../routes/RouteGuards.jsx';

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }));

const SAME_ID = 'c0ffee00c0ffee00c0ffee00c0ffee00';

function run(kind, extra = {}) {
  return {
    kind,
    id: SAME_ID,
    pipeline: kind,
    project_id: 1,
    project_name: 'Port watch',
    status: 'running',
    stage: kind === 'collection' ? 'collect' : 'analyze',
    message: '',
    trigger: 'manual',
    created_at: '2026-12-01T10:00:00Z',
    counts: kind === 'collection' ? { sources: 2, sources_failed: 0, articles_new: 3, articles_linked: 1 } : { selected: 4, analyzed: 1, failed: 0 },
    detail_path: kind === 'collection' ? `/collection-runs/${SAME_ID}` : `/pipeline-runs/${SAME_ID}`,
    can_stop: true,
    ...extra,
  };
}

function jsonResponse(body, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } }));
}

function Where() {
  const location = useLocation();
  return <output aria-label="location">{location.pathname}</output>;
}

function allow(keys) {
  const granted = new Set(keys);
  useAuth.mockReturnValue({
    user: { username: 'analyst', role: 'custom', permissions: keys },
    hasPermission: (...perms) => perms.every((p) => granted.has(p)),
    logout: vi.fn(),
  });
}

describe('Runs view', () => {
  let calls;
  beforeEach(() => {
    calls = [];
    allow(['pipeline.view', 'pipeline.stop', 'collection.view', 'collection.stop']);
    vi.stubGlobal('fetch', vi.fn((url, init = {}) => {
      calls.push({ url: String(url), method: init.method || 'GET' });
      if (String(url).startsWith('/api/runs?')) {
        return jsonResponse({ runs: [run('analysis'), run('collection')], kinds: ['analysis', 'collection'] });
      }
      return jsonResponse({ run: {} });
    }));
  });
  afterEach(() => vi.unstubAllGlobals());

  it('lists both runs sharing an id, each labelled and linked to its own kind', async () => {
    render(<MemoryRouter><RunsPage projects={[{ id: 1, name: 'Port watch' }]} /></MemoryRouter>);
    const rows = await screen.findAllByRole('listitem');
    const byKind = Object.fromEntries(rows.map((row) => [row.dataset.kind, row]));
    expect(within(byKind.analysis).getByText('Analysis')).toBeInTheDocument();
    expect(within(byKind.collection).getByText('Collection')).toBeInTheDocument();
    expect(within(byKind.analysis).getByRole('link', { name: 'View' })).toHaveAttribute('href', `/pipeline-runs/${SAME_ID}`);
    expect(within(byKind.collection).getByRole('link', { name: 'View' })).toHaveAttribute('href', `/collection-runs/${SAME_ID}`);
  });

  it('stops a collection run through the collection route only', async () => {
    const user = userEvent.setup();
    render(<MemoryRouter><RunsPage projects={[]} /></MemoryRouter>);
    const rows = await screen.findAllByRole('listitem');
    const collectionRow = rows.find((row) => row.dataset.kind === 'collection');
    await user.click(within(collectionRow).getByRole('button', { name: /Stop the Collection run/ }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const posts = calls.filter((c) => c.method === 'POST').map((c) => c.url);
    expect(posts).toEqual([`/api/collection-runs/${SAME_ID}/stop`]);
  });
});

describe('Untyped run link', () => {
  afterEach(() => vi.unstubAllGlobals());

  function renderLookup() {
    return render(
      <MemoryRouter initialEntries={[`/runs/${SAME_ID}`]}>
        <Routes>
          <Route path="/runs/:runId" element={<RunLookupPage />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    );
  }

  it('asks which run was meant when the id names both kinds', async () => {
    vi.stubGlobal('fetch', vi.fn(() => jsonResponse({ matches: [run('analysis'), run('collection')], ambiguous: true })));
    renderLookup();
    expect(await screen.findByText('Two runs share this ID')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open the analysis run' })).toHaveAttribute('href', `/pipeline-runs/${SAME_ID}`);
    expect(screen.getByRole('link', { name: 'Open the collection run' })).toHaveAttribute('href', `/collection-runs/${SAME_ID}`);
  });

  it('opens the only match directly', async () => {
    vi.stubGlobal('fetch', vi.fn(() => jsonResponse({ matches: [run('collection')], ambiguous: false })));
    renderLookup();
    expect(await screen.findByLabelText('location')).toHaveTextContent(`/collection-runs/${SAME_ID}`);
  });
});

function renderShell(path = '/dashboard') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route element={<AppShell />}>
          <Route path="/dashboard" element={<div>Dashboard page</div>} />
          <Route path="/runs" element={<RequirePermission anyOf={['pipeline.view', 'collection.view']}><div>Runs page</div></RequirePermission>} />
          <Route path="/collection" element={<RequirePermission permissions={['collection.view']}><div>Collection page</div></RequirePermission>} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe('Permission-hidden navigation', () => {
  afterEach(async () => {
    await act(async () => { await i18n.changeLanguage('en'); });
    document.documentElement.dir = 'ltr';
  });

  it('shows only the modules a role opens', () => {
    allow(['articles.view', 'pipeline.view']);
    renderShell();
    const nav = screen.getByRole('navigation');
    expect(within(nav).getByRole('link', { name: 'Articles' })).toBeInTheDocument();
    expect(within(nav).getByRole('link', { name: 'Runs' })).toBeInTheDocument();
    for (const hidden of ['Collection', 'Collection sources', 'News Collector', 'Under Scope', 'Users', 'Settings', 'Competitor analysis']) {
      expect(within(nav).queryByRole('link', { name: hidden })).not.toBeInTheDocument();
    }
  });

  it('a deep link to a hidden module shows Access denied, not the page', () => {
    allow(['articles.view']);
    renderShell('/collection');
    expect(screen.getByText('Access denied')).toBeInTheDocument();
    expect(screen.queryByText('Collection page')).not.toBeInTheDocument();
  });

  it('navigates in Arabic through the new entries under RTL', async () => {
    allow(['articles.view', 'pipeline.view', 'collection.view', 'sources.view']);
    await act(async () => { await i18n.changeLanguage('ar'); });
    document.documentElement.dir = 'rtl';
    const user = userEvent.setup();
    renderShell();
    const nav = screen.getByRole('navigation');
    expect(within(nav).getByRole('link', { name: 'مصادر الجمع' })).toHaveAttribute('href', '/collection/sources');
    await user.click(within(nav).getByRole('link', { name: 'عمليات التشغيل' }));
    expect(screen.getByText('Runs page')).toBeInTheDocument();
    expect(document.documentElement.dir).toBe('rtl');
  });
});
