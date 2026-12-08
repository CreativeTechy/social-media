-- Arabic publish dates are stored in English: once timestamps.parse_published
-- has read one, `published` holds its ISO 8601 spelling (`2026-11-03`, or
-- `2026-11-03T22:30:00+00:00` when it carried a time) and the string as the
-- input wrote it moves here. Null for every date that was already in Latin
-- script or couldn't be read (those stay in `published` as written).
alter table public.articles add column if not exists published_original text;

-- Existing rows: published_at already holds the parsed value, so the English
-- spelling comes straight from it, the same format store.py writes.
update public.articles
set published_original = published,
    published = case
        when published_precision = 'day'
            then to_char(published_at at time zone 'UTC', 'YYYY-MM-DD')
        else to_char(published_at at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS') || '+00:00'
    end
where published ~ '[؀-ۿ]'
  and published_at is not null
  and published_precision in ('exact', 'day');
