/**
 * Actor names in the interface locale. An actor the backend's registry
 * knows (services/actors/) carries its own canonical `name_en`/`name_ar`,
 * so it needs no translation call; one it doesn't know is only its raw
 * name as the article wrote it, translated server-side like any other
 * free-text label (i18n/useTranslatedLabels.js) and shown as written
 * until that arrives.
 */
import { useCallback } from 'react';
import { useTranslation } from 'react-i18next';

import { useTranslatedLabels } from '../i18n/useTranslatedLabels.js';

function rawName(actor) {
  return String(actor?.label || actor?.name || '').trim();
}

/** The registry's name for `actor` in `locale`, or null for an actor it doesn't know. */
export function registryActorName(actor, locale) {
  if (!actor?.name_en) return null;
  if (String(locale || '').startsWith('ar') && actor.name_ar) return actor.name_ar;
  return actor.name_en;
}

/**
 * `nameFor(actor)` for a list of actors (each `{ name_en, name_ar, label }`
 * or an article's annotated `{ name, label, ... }`). Pass every actor the
 * component will name.
 */
export function useActorNames(actors, { projectId } = {}) {
  const { i18n } = useTranslation();
  const locale = i18n.language;
  const unknown = (actors || []).filter((actor) => !actor?.name_en).map(rawName);
  const translatedFor = useTranslatedLabels(unknown, { projectId });
  return useCallback(
    (actor) => registryActorName(actor, locale) || translatedFor(rawName(actor)) || rawName(actor),
    [locale, translatedFor],
  );
}
