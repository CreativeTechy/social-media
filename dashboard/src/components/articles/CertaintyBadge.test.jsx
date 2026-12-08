import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import CertaintyBadge from './CertaintyBadge.jsx';
import '../../i18n/index.js';

describe('CertaintyBadge', () => {
  it('renders the level label with its explanation as the title', () => {
    render(<CertaintyBadge certainty={{ level: 'confirmed' }} />);
    const badge = screen.getByText('Confirmed').closest('span');
    expect(badge.className).toContain('certainty-badge');
    expect(badge.className).toContain('confirmed');
    expect(badge.getAttribute('title')).toMatch(/Independent sources agree/);
  });

  it('renders nothing before a label exists', () => {
    const { container } = render(<CertaintyBadge certainty={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('ignores an unknown level', () => {
    const { container } = render(<CertaintyBadge certainty={{ level: 'true' }} />);
    expect(container).toBeEmptyDOMElement();
  });
});
