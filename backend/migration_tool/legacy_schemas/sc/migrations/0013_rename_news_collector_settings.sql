-- The AI briefing was renamed to the AI News Collector, and its dashboard-
-- editable relevance screening settings with it: BRIEFING_RELEVANCE_* became
-- NEWS_COLLECTOR_RELEVANCE_* (app.core.settings.SCREENING_EDITABLE_KEYS).
-- Carry any saved override over to its new name, so a value someone set on
-- the Settings page stays in force. Where both names somehow exist, the new
-- one wins and the old one is dropped.

delete from public.app_settings old
where old.key like 'BRIEFING\_RELEVANCE\_%'
  and exists (
    select 1 from public.app_settings new
    where new.key = 'NEWS_COLLECTOR_' || substr(old.key, length('BRIEFING_') + 1)
  );

update public.app_settings
set key = 'NEWS_COLLECTOR_' || substr(key, length('BRIEFING_') + 1)
where key like 'BRIEFING\_RELEVANCE\_%';
