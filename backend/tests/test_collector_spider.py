"""The collection spider (collector/spiders.py) for every source type, driven
with recorded responses (Scrapy HtmlResponse/TextResponse objects, provider
calls through the fake `requests` transport). Also the per-source outcome
and note that crawl.finalize_sources() writes. Never touches the network."""

from __future__ import annotations

import asyncio
import importlib.util

import pytest

pytest.importorskip("scrapy")
pytest.importorskip("trafilatura")

import scrapy  # noqa: E402
from scrapy.http import HtmlResponse, TextResponse, XmlResponse  # noqa: E402

import config  # noqa: E402
from collector import diagnostics, spiders  # noqa: E402
from collector.crawl import source_outcome  # noqa: E402
from collector_fakes import ARTICLE_HTML, fake_http, fixture_json, fixture_text, providers_off  # noqa: E402,F401

TOKEN = "apify_api_SECRETtoken1234567890"
DATASETS = fixture_json("apify_datasets.json")


def _source(source_type, url, source_id=1, settings=None, name="Example"):
    return {"source_key": f"source:{source_id}", "id": source_id, "url": url, "name": name,
            "source_type": source_type, "settings": settings or {}}


def _spider(*sources, **kwargs):
    return spiders.SourceSpider(run_id="run-1", project_id=7, sources=list(sources), **kwargs)


def _collect(agen):
    async def run():
        return [x async for x in agen]
    return asyncio.run(run())


def _split(outputs):
    requests_ = [o for o in outputs if isinstance(o, scrapy.Request)]
    items = [o for o in outputs if isinstance(o, dict)]
    return requests_, items


def _response(url, body, source, *, cls=HtmlResponse, status=200, meta=None, headers=None):
    request = scrapy.Request(url, meta={"source": source, **(meta or {})})
    return cls(url=url, body=body.encode("utf-8") if isinstance(body, str) else body, status=status,
               request=request, encoding="utf-8", headers=headers)


def _apify_routes(fake, items):
    fake.add("POST", "https://api.apify.com/v2/acts/",
             json_body={"data": {"id": "run1", "status": "SUCCEEDED", "defaultDatasetId": "ds1"}})
    fake.add("GET", "https://api.apify.com/v2/datasets/ds1/items", json_body=items)


# --- gates ------------------------------------------------------------------------

GATED = [
    ("keyword", "https://news.google.com/rss/search?q=northern+port", "COLLECTION_GOOGLE_NEWS_ENABLED"),
    ("hashtag", "https://x.com/hashtag/BeirutPort", "APIFY_API_TOKEN"),
    ("username", "https://x.com/portauthority", "COLLECTION_X_ENABLED"),
    ("tweet", "https://x.com/portauthority/status/1863000000000000001", "COLLECTION_X_ENABLED"),
    ("reddit", "https://www.reddit.com/r/lebanon", "APIFY_API_TOKEN"),
    ("telegram", "https://t.me/s/coastnews", "COLLECTION_TELEGRAM_ENABLED"),
    ("facebook", "https://www.facebook.com/portauthority", "APIFY_API_TOKEN"),
    ("instagram", "https://www.instagram.com/harbourphotos/", "APIFY_API_TOKEN"),
    ("linkedin", "https://www.linkedin.com/company/port-authority", "APIFY_API_TOKEN"),
    ("threads", "https://www.threads.com/@harbourwatch", "APIFY_API_TOKEN"),
]


class TestGates:
    @pytest.mark.parametrize("source_type,url,setting", GATED)
    def test_without_its_setting_a_source_is_skipped_and_nothing_is_called(self, source_type, url, setting, fake_http):
        spider = _spider(_source(source_type, url))
        assert _collect(spider.start()) == []
        note = spider.status_by_source["source:1"]
        assert note["status"] == "skipped"
        assert setting in " ".join(note["notes"])
        assert fake_http.calls == []
        assert source_outcome(note, 0, False) == "skipped"

    def test_rss_needs_only_collection_enabled(self):
        spider = _spider(_source("rss", "https://coast.example/feed.xml"))
        (request,) = _collect(spider.start())
        assert request.url == "https://coast.example/feed.xml" and request.meta["root"]
        assert "dont_obey_robotstxt" not in request.meta

    def test_a_legacy_social_source_is_collected_as_what_its_url_is(self):
        spider = _spider(_source("social", "https://t.me/s/coastnews"))
        assert _collect(spider.start()) == []
        assert "COLLECTION_TELEGRAM_ENABLED" in spider.status_by_source["source:1"]["notes"][0]

    def test_apify_failure_is_a_failed_source_without_the_token(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        fake_http.add("POST", "https://api.apify.com/v2/acts/", status=401, json_body={"error": "x"})
        spider = _spider(_source("linkedin", "https://www.linkedin.com/company/port-authority"))
        assert _collect(spider.start()) == []
        note = spider.status_by_source["source:1"]
        assert source_outcome(note, 0, False) == "failed"
        text = diagnostics.build_fetch_note(note, 0)
        assert "Apify run failed" in text and TOKEN not in text

    def test_apify_billing_block_is_reported(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        fake_http.add("POST", "https://api.apify.com/v2/acts/", json_body={"data": {
            "id": "r", "status": "SUCCEEDED", "statusMessage": "Monthly run limit exceeded", "defaultDatasetId": "d"}})
        spider = _spider(_source("instagram", "https://www.instagram.com/harbourphotos/"))
        _collect(spider.start())
        note = spider.status_by_source["source:1"]
        assert source_outcome(note, 0, False) == "failed"
        assert "Monthly run limit" in diagnostics.build_fetch_note(note, 0)


# --- Apify-backed types ---------------------------------------------------------------

class TestApifyTypes:
    @pytest.fixture(autouse=True)
    def _token(self, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)

    @pytest.mark.parametrize("source_type,url,dataset,actor", [
        ("facebook", "https://www.facebook.com/portauthority", "facebook_pages", "apify~facebook-posts-scraper"),
        ("facebook", "https://www.facebook.com/someone?fb_kind=profile", "facebook_profile",
         "cleansyntax~facebook-profile-posts-scraper"),
        ("instagram", "https://www.instagram.com/explore/tags/beirut/", "instagram", "apify~instagram-scraper"),
        ("linkedin", "https://www.linkedin.com/company/port-authority", "linkedin", "harvestapi~linkedin-company-posts"),
        ("linkedin", "https://www.linkedin.com/search/results/content/?keywords=port", "linkedin",
         "harvestapi~linkedin-post-search"),
        ("threads", "https://www.threads.com/@harbourwatch", "threads", "automation-lab~threads-scraper"),
        ("reddit", "https://www.reddit.com/r/lebanon", "reddit", "trudax~reddit-scraper-lite"),
    ])
    def test_posts_become_items(self, source_type, url, dataset, actor, fake_http):
        _apify_routes(fake_http, DATASETS[dataset])
        spider = _spider(_source(source_type, url))
        requests_, items = _split(_collect(spider.start()))
        assert requests_ == [] and items
        assert fake_http.calls[0]["url"] == f"https://api.apify.com/v2/acts/{actor}/runs"
        for item in items:
            assert item["_source"]["source_key"] == "source:1"
            assert item["url"].startswith("https://") and item["text"]
            assert item["published"] and item["published_timezone"]
            assert item["origin_metadata"]["provider"].startswith("apify_")
        assert spider.items_by_source["source:1"] == len(items)

    def test_the_actor_receives_only_the_source_url_or_term(self, fake_http):
        _apify_routes(fake_http, DATASETS["threads"])
        _collect(_spider(_source("threads", "https://www.threads.com/search?q=northern+port")).start())
        assert fake_http.calls[0]["json"] == {"mode": "search", "searchQueries": ["northern port"], "maxPosts": 20}

    def test_unrecognized_url_fails(self, fake_http):
        spider = _spider(_source("linkedin", "https://www.linkedin.com/feed/"))
        _collect(spider.start())
        assert spider.status_by_source["source:1"]["status"] == "failed"
        assert fake_http.calls == []

    def test_per_source_cap(self, fake_http):
        _apify_routes(fake_http, DATASETS["reddit"])
        spider = _spider(_source("reddit", "https://www.reddit.com/r/lebanon", settings={"max_items": 1}))
        _, items = _split(_collect(spider.start()))
        assert len(items) == 1
        assert fake_http.calls[0]["json"]["maxItems"] == 1

    def test_date_window(self, fake_http):
        _apify_routes(fake_http, DATASETS["reddit"])
        spider = _spider(_source("reddit", "https://www.reddit.com/r/lebanon"), date_window=("2026-12-01", None))
        _, items = _split(_collect(spider.start()))
        assert items == []
        assert spider.stats_by_source["source:1"]["date_filtered"] == 2
        assert "outside the project's dates" in diagnostics.build_fetch_note({}, 0, spider.stats_by_source["source:1"])

    def test_hashtag_searches_with_the_tag(self, fake_http):
        _apify_routes(fake_http, DATASETS["twitter"])
        spider = _spider(_source("hashtag", "https://x.com/hashtag/BeirutPort"))
        _, items = _split(_collect(spider.start()))
        assert fake_http.calls[0]["json"]["searchTerms"] == ["#BeirutPort"]
        assert items[0]["published"] == "2026-11-30T06:15:00+00:00" and items[0]["published_timezone"] == "UTC"
        assert spider.stats_by_source["source:1"]["item_errors"] == 0


# --- keyword ------------------------------------------------------------------------

class TestKeyword:
    URL = "https://news.google.com/rss/search?q=northern+port"

    def test_google_news_feed_request(self, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_GOOGLE_NEWS_ENABLED", True)
        (request,) = _collect(_spider(_source("keyword", self.URL)).start())
        assert request.url == self.URL and request.meta["dont_obey_robotstxt"]

    def test_gdelt_hits_become_article_requests(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_GDELT_ENABLED", True)
        from collector.providers import gdelt

        fake_http.add("GET", gdelt.GDELT_DOC_URL, json_body=fixture_json("gdelt_artlist.json"))
        spider = _spider(_source("keyword", self.URL, settings={"gdelt_countries": ["LB"]}))
        requests_, items = _split(_collect(spider.start()))
        assert items == []
        assert [r.url for r in requests_] == ["https://coastnews.example/news/port-reopens", "https://other.example/ar/port"]
        assert requests_[0].meta["feed_item"]["provider"] == "gdelt" and requests_[0].meta["counted"]
        assert "sourcecountry:LE" in fake_http.calls[0]["params"]["query"]

    def test_gdelt_failure_is_noted(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_GDELT_ENABLED", True)
        from collector.providers import gdelt

        fake_http.add("GET", gdelt.GDELT_DOC_URL, status=500, text="oops")
        spider = _spider(_source("keyword", self.URL))
        _collect(spider.start())
        note = spider.status_by_source["source:1"]
        assert source_outcome(note, 0, False) == "failed"
        assert source_outcome(note, 3, False) == "success"

    def test_apify_tweets_for_a_keyword(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        _apify_routes(fake_http, DATASETS["twitter"])
        spider = _spider(_source("keyword", self.URL, settings={"providers": ["apify"]}))
        _, items = _split(_collect(spider.start()))
        assert len(items) == 1 and fake_http.calls[0]["json"]["searchTerms"] == ["northern port"]

    def test_google_news_feed_links_are_decoded(self, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_GOOGLE_NEWS_ENABLED", True)
        decoded = {"https://news.google.com/rss/articles/CBMiAAA?oc=5": "https://coastnews.example/news/port-reopens"}
        monkeypatch.setattr(spiders.google_news, "resolve_link", lambda link: decoded.get(link))
        source = _source("keyword", self.URL)
        spider = _spider(source, date_window=("2026-11-01", "2026-12-31"))
        response = _response(self.URL, fixture_text("google_news_search.xml"), source, cls=XmlResponse,
                             headers={"Content-Type": "application/rss+xml"})
        requests_, items = _split(_collect(spider.parse_source(response)))
        assert [r.url for r in requests_] == ["https://coastnews.example/news/port-reopens"]
        feed_item = requests_[0].meta["feed_item"]
        assert feed_item["provider"] == "google_news" and feed_item["publisher"] == "Coast News"
        assert feed_item["published"] == "Mon, 30 Nov 2026 06:15:00 GMT"
        stats = spider.stats_by_source["source:1"]
        assert stats["date_filtered"] == 1 and stats["item_errors"] == 1

    def test_google_news_links_in_a_plain_feed_need_the_setting(self):
        source = _source("rss", "https://feeds.example/gn.xml")
        spider = _spider(source)
        response = _response(source["url"], fixture_text("google_news_search.xml"), source, cls=XmlResponse)
        assert _collect(spider.parse_source(response)) == []
        assert "COLLECTION_GOOGLE_NEWS_ENABLED" in spider.status_by_source["source:1"]["notes"][0]


# --- fetched types: status handling ------------------------------------------------------

class TestRootStatus:
    @pytest.mark.parametrize("status", [401, 403, 429])
    def test_blocked(self, status):
        source = _source("rss", "https://coast.example/feed.xml")
        spider = _spider(source)
        response = _response(source["url"], "<html>Access denied</html>", source, status=status,
                             headers={"Server": "cloudflare", "cf-mitigated": "challenge"})
        assert _collect(spider.parse_source(response)) == []
        note = spider.status_by_source["source:1"]
        assert note["network_blocked"] and note["http_status"] == status
        assert source_outcome(note, 0, False) == "failed"
        text = diagnostics.build_fetch_note(note, 0)
        assert text.startswith(f"Blocked (HTTP {status})")
        assert "Body preview" not in text and "cloudflare" not in text

    def test_http_error(self):
        source = _source("web", "https://coast.example/missing")
        spider = _spider(source)
        _collect(spider.parse_source(_response(source["url"], "nope", source, status=404)))
        note = spider.status_by_source["source:1"]
        assert source_outcome(note, 0, False) == "failed" and not note.get("network_blocked")
        assert diagnostics.build_fetch_note(note, 0).startswith("HTTP 404")

    def test_telegram_redirect_means_unavailable(self, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_TELEGRAM_ENABLED", True)
        source = _source("telegram", "https://t.me/s/privatechan")
        spider = _spider(source)
        (request,) = _collect(spider.start())
        assert request.meta["dont_redirect"] and 302 in request.meta["handle_httpstatus_list"]
        _collect(spider.parse_source(_response(source["url"], "", source, status=302,
                                               headers={"Location": "https://t.me/privatechan"})))
        note = spider.status_by_source["source:1"]
        assert source_outcome(note, 0, False) == "failed"
        assert "Telegram channel unavailable" in diagnostics.build_fetch_note(note, 0)

    def test_request_failure_without_response(self):
        source = _source("rss", "https://coast.example/feed.xml")
        spider = _spider(source)

        class Failure:
            request = scrapy.Request(source["url"], meta={"source": source, "root": True})
            value = ConnectionRefusedError("Connection was refused by other side")

            def getErrorMessage(self):
                return str(self.value)

        spider.on_error(Failure())
        note = spider.status_by_source["source:1"]
        assert source_outcome(note, 0, False) == "failed"
        assert "refused" in note["error"]


# --- reddit / telegram / X ------------------------------------------------------------

class TestReddit:
    def test_public_endpoint_needs_its_setting(self, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_REDDIT_PUBLIC_ENABLED", True)
        (request,) = _collect(_spider(_source("reddit", "https://www.reddit.com/r/lebanon")).start())
        assert request.url == "https://www.reddit.com/r/lebanon.json?limit=25"
        assert "Authorization" not in request.headers

    def test_oauth(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_ID", "cid")
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_SECRET", "csecret")
        from collector.providers import social_sources

        fake_http.add("POST", social_sources.REDDIT_OAUTH_TOKEN_URL, json_body={"access_token": "tok"})
        (request,) = _collect(_spider(_source("reddit", "https://www.reddit.com/r/lebanon")).start())
        assert request.url == "https://oauth.reddit.com/r/lebanon?limit=25"
        assert request.headers["Authorization"] == b"Bearer tok"

    def test_oauth_token_failure_without_public_fallback_fails(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_ID", "cid")
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_SECRET", "csecret")
        from collector.providers import social_sources

        fake_http.add("POST", social_sources.REDDIT_OAUTH_TOKEN_URL, status=401, json_body={})
        spider = _spider(_source("reddit", "https://www.reddit.com/r/lebanon"))
        assert _collect(spider.start()) == []
        note = spider.status_by_source["source:1"]
        assert note["status"] == "failed" and "csecret" not in " ".join(note["notes"])

    def test_listing_and_comments(self):
        source = _source("reddit", "https://www.reddit.com/r/lebanon")
        spider = _spider(source)
        listing = _response("https://www.reddit.com/r/lebanon.json?limit=25", fixture_text("reddit_listing.json"),
                            source, cls=TextResponse)
        requests_, items = _split(_collect(spider.parse_source(listing)))
        assert [i["url"] for i in items] == ["https://www.reddit.com/r/lebanon/comments/abc/port_reopens/",
                                             "https://www.reddit.com/r/lebanon/comments/ghi/link_post/"]
        assert items[0]["published"] == "2026-11-30T05:45:12+00:00" and items[0]["publisher"] == "reddit.com/r/lebanon"
        assert [r.url for r in requests_][0] == "https://www.reddit.com/r/lebanon/comments/abc/port_reopens/.json"
        comments = _response(requests_[0].url, fixture_text("reddit_comments.json"), source, cls=TextResponse)
        _, replies = _split(list(spider.parse_reddit_comments(comments)))
        assert len(replies) == 2

    def test_blocked_listing_payload(self):
        source = _source("reddit", "https://www.reddit.com/r/private")
        spider = _spider(source)
        response = _response("https://www.reddit.com/r/private.json", '{"reason": "private", "error": 403}',
                              source, cls=TextResponse)
        assert _collect(spider.parse_source(response)) == []
        assert spider.status_by_source["source:1"]["status"] == "failed"


class TestTelegram:
    def test_channel_messages_and_discussions(self):
        source = _source("telegram", "https://t.me/s/coastnews")
        spider = _spider(source)
        requests_, items = _split(_collect(spider.parse_source(
            _response(source["url"], fixture_text("telegram_channel.html"), source))))
        assert [i["url"] for i in items] == ["https://t.me/coastnews/1201", "https://t.me/coastnews/1202"]
        assert items[0]["title"] == "Telegram post from @coastnews"
        assert items[0]["published"] == "2026-11-30T08:15:00+02:00" and items[0]["published_timezone"] == "+02:00"
        assert requests_[0].url == "https://t.me/coastnews/1201?embed=1&discussion=1&comments_limit=50"
        discussion = _response(requests_[0].url, fixture_text("telegram_discussion.html"), source,
                               meta={"channel": "coastnews"})
        (reply,) = list(spider.parse_telegram_discussion(discussion))
        assert reply["title"] == "Reply in @coastnews discussion" and reply["author"] == "Rami"

    def test_empty_channel_is_empty_not_failed(self):
        source = _source("telegram", "https://t.me/s/quiet")
        spider = _spider(source)
        assert _collect(spider.parse_source(_response(source["url"], "<html><body></body></html>", source))) == []
        note = spider.status_by_source["source:1"]
        assert source_outcome(note, 0, False) == "empty"
        assert "no public messages" in diagnostics.build_fetch_note(note, 0)


class TestX:
    @pytest.fixture(autouse=True)
    def _x_on(self, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_X_ENABLED", True)

    def test_tweet_source(self, fake_http):
        fake_http.add("GET", "https://api.fxtwitter.com/", json_body=fixture_json("fxtwitter_status.json"))
        spider = _spider(_source("tweet", "https://x.com/portauthority/status/1863000000000000001"))
        (item,) = _collect(spider.start())
        assert item["author"] == "portauthority" and item["origin_metadata"]["provider"] == "fxtwitter"
        assert item["published_timezone"] == "UTC"

    def test_deleted_tweet_fails(self, fake_http):
        fake_http.add("GET", "https://api.fxtwitter.com/", status=404, json_body={})
        spider = _spider(_source("tweet", "https://x.com/a/status/1"))
        assert _collect(spider.start()) == []
        assert spider.status_by_source["source:1"]["status"] == "failed"

    def test_profile_page_links_are_hydrated(self, fake_http):
        fake_http.add("GET", "https://api.fxtwitter.com/", json_body=fixture_json("fxtwitter_status.json"))
        source = _source("username", "https://x.com/portauthority")
        spider = _spider(source)
        outputs = _collect(spider.parse_source(_response(source["url"], fixture_text("x_profile.html"), source)))
        _, items = _split(outputs)
        # Two distinct status links on x.com/twitter.com; both resolve to the
        # same recorded post, so the second is a duplicate.
        assert len(items) == 1 and spider.stats_by_source["source:1"]["duplicate"] == 1
        assert {c["url"].split("/status/")[1] for c in fake_http.calls} == {
            "1863000000000000001", "1863000000000000003"}


# --- rss / web pages ----------------------------------------------------------------

class TestPages:
    def test_feed_article_keeps_the_feed_date_and_timezone(self):
        source = _source("rss", "https://coast.example/feed.xml")
        spider = _spider(source)
        response = _response("https://coast.example/news/port", ARTICLE_HTML, source, meta={
            "counted": True,
            "feed_item": {"published": "Mon, 30 Nov 2026 08:15:00 +0200", "feed_url": source["url"], "title": "T"}})
        (item,) = _collect(spider.parse_article(response))
        assert item["published"] == "Mon, 30 Nov 2026 08:15:00 +0200" and item["published_timezone"] == "+02:00"
        assert item["origin_metadata"]["provider"] == "rss"

    def test_gdelt_article_prefers_the_page_date(self):
        source = _source("keyword", "https://news.google.com/rss/search?q=port")
        spider = _spider(source)
        response = _response("https://coast.example/news/port", ARTICLE_HTML, source, meta={
            "counted": True, "feed_item": {"provider": "gdelt", "seendate": "20261201T000000Z"}})
        (item,) = _collect(spider.parse_article(response))
        assert item["published"] == "2026-11-30"
        assert item["origin_metadata"]["gdelt_seendate"] == "20261201T000000Z"

    def test_homepage_feed_discovery_reads_the_response(self):
        source = _source("rss", "https://coast.example/")
        spider = _spider(source)
        html = ('<html><head><link rel="alternate" type="application/rss+xml" href="/feed.xml">'
                '</head><body>Home</body></html>')
        (request,) = _collect(spider.parse_source(_response(source["url"], html, source)))
        assert request.url == "https://coast.example/feed.xml"

    def test_web_page_follows_same_domain_links_up_to_the_cap(self):
        source = _source("web", "https://coast.example/", settings={"max_items": 2})
        spider = _spider(source)
        html = ('<html><body><a href="/2026/11/a">a</a><a href="/2026/11/b">b</a><a href="/2026/11/c">c</a>'
                '<a href="https://elsewhere.example/x">x</a></body></html>')
        requests_, items = _split(_collect(spider.parse_source(_response(source["url"], html, source))))
        assert [r.url for r in requests_] == ["https://coast.example/2026/11/a", "https://coast.example/2026/11/b"]
        assert spider.stats_by_source["source:1"]["content_filtered"] == 1  # the homepage itself


class TestOutcome:
    def test_outcomes(self):
        assert source_outcome({}, 2, False) == "success"
        assert source_outcome({}, 0, False) == "empty"
        assert source_outcome({}, 0, True) == "cancelled"
        assert source_outcome({"status": "failed"}, 0, True) == "failed"
        assert source_outcome({"status": "skipped"}, 0, False) == "skipped"

    def test_empty_note_explains_what_was_filtered(self):
        assert diagnostics.build_fetch_note({}, 0) == "Returned 0 articles."
        assert diagnostics.build_fetch_note({}, 0, {"duplicate": 2, "content_filtered": 1}) == \
            "Returned 0 articles (2 duplicate, 1 not an article)."
        assert diagnostics.build_fetch_note({}, 3) is None


def test_crawl_module_imports_without_a_reactor():
    assert importlib.util.find_spec("collector.crawl") is not None
