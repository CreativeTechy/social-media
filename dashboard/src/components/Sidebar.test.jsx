import { act, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import '../i18n/index.js';
import { useAuth } from '../auth/useAuth.js';
import { getPageVisibility } from '../api/adminApi.js';
import { loadPageVisibility, setPageVisible } from '../lib/pageVisibility.js';
import Sidebar from './Sidebar.jsx';

vi.mock('../auth/useAuth.js', () => ({ useAuth: vi.fn() }));
vi.mock('../api/adminApi.js', () => ({ getPageVisibility: vi.fn() }));

const OPTIONAL = ['Newspaper', 'Sunday Report', 'Incidents', 'Events', 'Event types', 'Scheduled reports'];

function renderSidebar() {
  useAuth.mockReturnValue({ user: { username: 'admin' }, hasPermission: () => true, logout: vi.fn() });
  return render(<MemoryRouter><Sidebar /></MemoryRouter>);
}

describe('Sidebar - optional pages', () => {
  beforeEach(() => {
    getPageVisibility.mockReset();
  });

  it('hides every optional page by default', async () => {
    getPageVisibility.mockResolvedValue({ pages: {} });
    await act(async () => { await loadPageVisibility({ force: true }); });
    renderSidebar();
    for (const label of OPTIONAL) {
      expect(screen.queryByRole('link', { name: label })).toBeNull();
    }
    expect(screen.getByRole('link', { name: 'News map' })).toBeInTheDocument();
  });

  it('shows the pages the settings turn on, and follows a save', async () => {
    getPageVisibility.mockResolvedValue({ pages: { newspaper: true, incidents: true } });
    await act(async () => { await loadPageVisibility({ force: true }); });
    renderSidebar();
    expect(screen.getByRole('link', { name: 'Newspaper' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Incidents' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Events' })).toBeNull();

    act(() => { setPageVisible('events', true); });
    expect(screen.getByRole('link', { name: 'Events' })).toBeInTheDocument();
    act(() => { setPageVisible('newspaper', false); });
    expect(screen.queryByRole('link', { name: 'Newspaper' })).toBeNull();
  });

  it('keeps the pages hidden when the visibility request fails', async () => {
    getPageVisibility.mockRejectedValue(new Error('offline'));
    act(() => { setPageVisible('incidents', false); });
    await act(async () => { await loadPageVisibility({ force: true }); });
    renderSidebar();
    expect(screen.queryByRole('link', { name: 'Incidents' })).toBeNull();
  });
});
