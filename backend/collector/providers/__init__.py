"""strata-scraper's collection providers, ported for the collector (phase 04).

One module per external service, each free of Scrapy so it can be unit tested
with recorded responses:

* `social_sources` - Reddit (public `.json` and OAuth API) and Telegram
  (`t.me/s` previews) response parsing, plus the optional proxies;
* `google_news` - Google News redirect-link decoding;
* `gdelt` - GDELT DOC 2.0 news search;
* `x_twitter` - single-post hydration through api.fxtwitter.com;
* `apify_common` + `apify_*` - Apify hosted actors (X search, Reddit,
  Facebook, Instagram, LinkedIn, Threads).

Every provider is gated twice: COLLECTION_ENABLED (the crawl refuses to start
without it) and the provider's own setting or credential (see config.py's
"Online collection providers (phase 04)" section). The spider checks the gate
before calling; the providers re-check it, so a provider without its
credential is never called. A provider only ever receives a source's own URL
or search term.
"""
