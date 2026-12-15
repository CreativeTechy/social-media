// A competitor's channels (accounts): the platforms one can be added under,
// their icons, and request errors worded from their codes. Shared by the
// Competitors page and the online panel's channels card.

import {
  AtSign, Briefcase, Camera, FileText, Globe2, Hash, MessageCircle, Newspaper, Play, Search, Send, Users,
} from 'lucide-react';

export const PLATFORMS = ['website', 'news', 'blog', 'x', 'linkedin', 'facebook', 'instagram', 'threads', 'youtube',
  'reddit', 'telegram', 'hashtag', 'keyword'];

// Platforms whose channel is a site address rather than a handle.
const URL_PLATFORMS = new Set(['website', 'news', 'blog']);

export const PLATFORM_ICONS = {
  website: Globe2, news: Newspaper, blog: FileText, x: AtSign, threads: AtSign, linkedin: Briefcase,
  facebook: Users, instagram: Camera, youtube: Play, reddit: MessageCircle, telegram: Send,
  hashtag: Hash, keyword: Search,
};

const KNOWN_ERRORS = ['profile_required', 'target_countries_required', 'cultural_analysis_failed', 'website_required',
  'account_url_invalid', 'account_platform_invalid', 'account_duplicate', 'competitor_duplicate',
  'competitor_name_required', 'country_invalid'];

/** A competitor/channel request's error, worded from its code when known.
 *  `t` must read the `competitors` namespace. */
export function channelErrorText(t, error) {
  const code = typeof error?.detail === 'string' ? error.detail : '';
  if (code === 'collection_disabled') return t('online.errors.collection_disabled');
  const base = code.split(':')[0];
  if (KNOWN_ERRORS.includes(base)) return t(`online.errors.${base}`);
  if (error?.status === 403) return t('online.errors.forbidden');
  return error?.message || t('online.errors.generic');
}

/** The add/edit form's one "link or handle" box as an API body: a link (or
 *  any value on a site platform) is sent as `url`, anything else as `handle`. */
export function channelBody(platform, value) {
  const text = String(value || '').trim();
  const isUrl = /^https?:\/\//i.test(text) || URL_PLATFORMS.has(platform);
  return { platform, ...(isUrl ? { url: text } : { handle: text.replace(/^@/, '') }) };
}

/** What the edit form's box starts with: the handle when there is one (and
 *  the platform isn't a site), else the stored link. */
export function channelInputValue(account) {
  if (account?.handle && !URL_PLATFORMS.has(account.platform)) return `@${account.handle}`;
  return account?.url || '';
}
