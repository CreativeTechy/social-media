import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CertaintyPanel from './CertaintyPanel.jsx';
import '../../i18n/index.js';

vi.mock('../../auth/useAuth.js', () => ({ useAuth: () => ({ hasPermission: () => true }) }));
vi.mock('../../api/articlesApi.js', () => ({
  recomputeProjectCertainty: vi.fn(),
  getArticleCertainty: vi.fn(() => Promise.resolve({
    certainty: {
      level: 'confirmed',
      reasons: ['weakest_idea'],
      ideas: [{
        idea_cluster_id: 10,
        idea: 'The port was closed for three days',
        level: 'confirmed',
        sources: [
          { label: 'lebanon24.com', tier: 'unknown', is_own: true, articles: [{ id: 9, title: 'Port shut' }] },
          { label: 'reuters.com', tier: 'trusted', is_own: false,
            articles: [{ id: 4, title: 'Port closed' }, { id: 5, title: 'Port reopens' }] },
        ],
      }],
    },
  })),
}));

describe('CertaintyPanel', () => {
  it('shows the level, one reason, the recalculate button and the sources per idea', async () => {
    render(<MemoryRouter><CertaintyPanel projectId="1" articleId="9" /></MemoryRouter>);
    expect(await screen.findByText('The port was closed for three days')).toBeInTheDocument();
    expect(screen.getByText('Independent sources agree, at least one of them trusted.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Recalculate/ })).toBeInTheDocument();
    // Another source links to its article; the article's own source is not a link to itself.
    expect(screen.getByText('reuters.com').closest('a').getAttribute('href')).toBe('/articles/4');
    expect(screen.getByText('×2')).toBeInTheDocument();
    expect(screen.getByText('lebanon24.com').closest('a')).toBeNull();
  });
});
