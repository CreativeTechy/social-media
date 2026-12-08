import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  Bomb, CircleDot, CloudLightning, Coins, Construction, Flame, Gavel, Globe, HandHeart, Handshake, HeartPulse,
  Landmark, LockKeyhole, Megaphone, Siren, Swords, Tag, Tent, Vote,
} from 'lucide-react';
import { BUILTIN_EVENT_TYPES } from './eventTypes.js';

/**
 * One icon per built-in event type (lib/eventTypes.js' BUILTIN_EVENT_TYPES),
 * drawn on the news/events map's points and in their legends. A custom type
 * an operator added has no icon of its own and shares CUSTOM_EVENT_TYPE_ICON,
 * told apart by its own color.
 */
export const EVENT_TYPE_ICONS = {
  airstrike_shelling: Bomb,
  armed_clash: Swords,
  explosion_ied: Flame,
  protest: Megaphone,
  arrest_detention: LockKeyhole,
  displacement: Tent,
  ceasefire_negotiation: Handshake,
  humanitarian_aid: HandHeart,
  economic_measure: Coins,
  political_decision: Landmark,
  diplomacy: Globe,
  election: Vote,
  legal_court: Gavel,
  crime: Siren,
  health: HeartPulse,
  natural_disaster: CloudLightning,
  infrastructure_accident: Construction,
  other: CircleDot,
};
export const CUSTOM_EVENT_TYPE_ICON = Tag;

/** The icon component for an event type key; null for no type. */
export function eventTypeIcon(type) {
  if (!type) return null;
  return EVENT_TYPE_ICONS[type] || (BUILTIN_EVENT_TYPES.includes(type) ? CircleDot : CUSTOM_EVENT_TYPE_ICON);
}

const svgCache = new Map();

/**
 * The icon as an SVG string, for the map's imperative DOM markers (rendered
 * once per type and size, then cached). '' for no type.
 */
export function eventTypeIconSvg(type, size = 12) {
  const Icon = eventTypeIcon(type);
  if (!Icon) return '';
  const key = `${Icon.displayName}|${size}`;
  if (!svgCache.has(key)) {
    svgCache.set(key, renderToStaticMarkup(createElement(Icon, {
      size, color: 'currentColor', strokeWidth: 2.4, 'aria-hidden': 'true', focusable: 'false',
    })));
  }
  return svgCache.get(key);
}
