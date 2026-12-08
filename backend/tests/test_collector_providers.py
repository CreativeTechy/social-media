"""Collection providers (collector/providers/) against recorded responses:
parse paths, credential/enable gates, date and timezone handling, and that
no credential leaks into a failure reason. Never touches the network."""

from __future__ import annotations

import pytest

import config
from collector.providers import (
    apify_common,
    apify_facebook,
    apify_instagram,
    apify_linkedin,
    apify_reddit,
    apify_threads,
    apify_twitter,
    common,
    gdelt,
    google_news,
    social_sources,
    x_twitter,
)
from collector_fakes import fake_http, fixture_json, fixture_text, providers_off  # noqa: F401 (fixtures)
from timestamps import parse_published

TOKEN = "apify_api_SECRETtoken1234567890"
DATASETS = fixture_json("apify_datasets.json")


def _apify_routes(fake, items, *, start_status="SUCCEEDED", poll=None, status_message=None):
    run = {"id": "run1", "status": start_status, "defaultDatasetId": "ds1", "statusMessage": status_message}
    fake.add("POST", "https://api.apify.com/v2/acts/", json_body={"data": run})
    if poll is not None:
        fake.add("GET", "https://api.apify.com/v2/actor-runs/run1", json_body={"data": poll})
    fake.add("GET", "https://api.apify.com/v2/datasets/ds1/items", json_body=items)


# --- dates and timezones -------------------------------------------------------

class TestPublishedNormalization:
    def test_rfc822_with_offset_is_kept_as_written(self):
        assert common.normalize_published("Mon, 30 Nov 2026 08:15:00 +0200") == (
            "Mon, 30 Nov 2026 08:15:00 +0200", "+02:00")

    def test_iso_zulu_and_gmt_are_utc(self):
        assert common.normalize_published("2026-11-30T06:15:00Z") == ("2026-11-30T06:15:00Z", "UTC")
        assert common.normalize_published("Mon, 30 Nov 2026 06:15:00 GMT")[1] == "UTC"

    def test_naive_date_has_no_timezone(self):
        assert common.normalize_published("2026-11-30 08:15:00") == ("2026-11-30 08:15:00", None)
        assert common.normalize_published("2026-11-30") == ("2026-11-30", None)

    def test_epochs_become_iso_utc(self):
        assert common.normalize_published(1796019300) == ("2026-11-30T06:15:00+00:00", "UTC")
        assert common.normalize_published("1796019300000") == ("2026-11-30T06:15:00+00:00", "UTC")

    def test_x_and_gdelt_formats_become_iso(self):
        published, tz = common.normalize_published("Mon Nov 30 06:15:00 +0000 2026")
        assert (published, tz) == ("2026-11-30T06:15:00+00:00", "UTC")
        assert common.normalize_published("20261130T081500Z") == ("2026-11-30T08:15:00+00:00", "UTC")

    def test_arabic_dates_pass_through_for_ingestion_to_parse(self):
        published, tz = common.normalize_published("30 تشرين الثاني 2026")
        assert published == "30 تشرين الثاني 2026" and tz is None
        assert parse_published(published)[0] is not None

    def test_empty(self):
        assert common.normalize_published(None) == (None, None)
        assert common.normalize_published("  ") == (None, None)

    def test_every_normalized_shape_parses(self):
        for raw in ("Mon Nov 30 06:15:00 +0000 2026", 1796019300, "20261130T081500Z",
                    "Mon, 30 Nov 2026 08:15:00 +0200", "2026-11-30T09:00:00.000Z"):
            parsed, precision = parse_published(common.normalize_published(raw)[0])
            assert parsed is not None and precision == "exact", raw


class TestRedaction:
    def test_masks_configured_credentials(self, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        monkeypatch.setattr(config, "SCRAPE_PROXY_URL", "http://user:pr0xyPass@proxy.example:8080")
        text = common.redact(f"failed for {TOKEN} via http://user:pr0xyPass@proxy.example:8080 ?token=abc&x=1")
        assert TOKEN not in text and "pr0xyPass" not in text and "token=abc" not in text

    def test_bearer_headers_are_masked(self):
        assert "abc.def" not in common.redact("Authorization: Bearer abc.def")


# --- Apify ------------------------------------------------------------------------

class TestApifyCommon:
    def test_not_configured_raises_without_calling(self, fake_http):
        with pytest.raises(apify_common.ApifyNotConfigured):
            apify_common.run_actor_sync("apify/x", {"startUrls": []})
        assert fake_http.calls == []

    def test_runs_polls_and_reads_the_dataset(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        _apify_routes(fake_http, [{"a": 1}, {"noResults": True}], start_status="RUNNING",
                      poll={"id": "run1", "status": "SUCCEEDED", "defaultDatasetId": "ds1"})
        assert apify_common.run_actor_sync("apidojo/tweet-scraper", {"searchTerms": ["x"]}) == [{"a": 1}]
        start = fake_http.calls[0]
        assert start["url"] == "https://api.apify.com/v2/acts/apidojo~tweet-scraper/runs"
        assert start["headers"]["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in start["url"]
        assert [c["method"] for c in fake_http.calls] == ["POST", "GET", "GET"]

    def test_billing_block_raises_without_the_token(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        _apify_routes(fake_http, [], status_message="Monthly run limit exceeded. Subscribe to a paid plan.")
        with pytest.raises(apify_common.ApifyBillingError) as info:
            apify_common.run_actor_sync("apify/x", {})
        assert "Monthly run limit" in str(info.value) and TOKEN not in str(info.value)

    def test_failed_start_is_an_empty_result_with_a_reason(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        fake_http.add("POST", "https://api.apify.com/v2/acts/", status=401, json_body={"error": "bad token"})
        assert apify_common.run_actor_sync("apify/x", {}) == []
        reason = apify_common.take_last_failure()
        assert "Could not start the Apify run" in reason and TOKEN not in reason
        assert apify_common.take_last_failure() is None

    def test_failed_run_status(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)
        _apify_routes(fake_http, [], start_status="FAILED")
        assert apify_common.run_actor_sync("apify/x", {}) == []
        assert "FAILED" in apify_common.take_last_failure()


class TestApifyProviders:
    @pytest.fixture(autouse=True)
    def _token(self, monkeypatch):
        monkeypatch.setattr(config, "APIFY_API_TOKEN", TOKEN)

    def _payload(self, fake_http):
        return fake_http.calls[0]["json"]

    def test_twitter_search(self, fake_http):
        _apify_routes(fake_http, DATASETS["twitter"])
        posts = apify_twitter.apify_twitter_search_posts("#BeirutPort", "https://x.com/hashtag/BeirutPort", "tag")
        assert len(posts) == 1
        post = posts[0]
        assert post["url"] == "https://x.com/portauthority/status/1863000000000000001"
        assert post["author"] == "portauthority" and post["source"] == "x.com/portauthority"
        assert common.normalize_published(post["published"]) == ("2026-11-30T06:15:00+00:00", "UTC")
        assert self._payload(fake_http)["searchTerms"] == ["#BeirutPort"]

    def test_reddit_subreddit_and_search_payloads(self, fake_http):
        _apify_routes(fake_http, DATASETS["reddit"])
        posts = apify_reddit.apify_reddit_posts("https://www.reddit.com/r/lebanon", "u", "n", max_items=5)
        assert [p["source"] for p in posts] == ["reddit.com/r/lebanon", "reddit.com/r/lebanon"]
        assert posts[1]["title"] == "Comment by u/commenter"
        assert self._payload(fake_http) == {"startUrls": [{"url": "https://www.reddit.com/r/lebanon"}], "maxItems": 5}
        search = apify_reddit.build_payload("https://www.reddit.com/search?q=subreddit%3Alebanon+port")
        assert search["searches"] == ["subreddit:lebanon port"] and "startUrls" not in search

    def test_facebook_kinds_and_epoch_dates(self, fake_http):
        assert apify_facebook.facebook_kind("https://www.facebook.com/groups/abc") == "group"
        assert apify_facebook.facebook_kind("https://www.facebook.com/share/g/xyz") == "group"
        assert apify_facebook.facebook_kind("https://www.facebook.com/search/top/?q=port") == "search"
        assert apify_facebook.facebook_kind("https://www.facebook.com/profile.php?id=42") == "profile"
        assert apify_facebook.facebook_kind("https://www.facebook.com/someone?fb_kind=profile") == "profile"
        assert apify_facebook.facebook_kind("https://www.facebook.com/portauthority") == "page"
        _apify_routes(fake_http, DATASETS["facebook_profile"])
        posts = apify_facebook.apify_facebook_profile_posts(
            "https://www.facebook.com/someone?fb_kind=profile", "u", "n")
        assert posts[0]["published"] == "2026-11-30T06:15:00+00:00"
        assert posts[0]["author"] == "Some One"
        assert self._payload(fake_http)["urls_text"] == "https://www.facebook.com/someone"

    def test_facebook_page_iso_dates(self, fake_http):
        _apify_routes(fake_http, DATASETS["facebook_pages"])
        posts = apify_facebook.apify_facebook_page_posts("https://www.facebook.com/portauthority", "u", "n")
        assert posts[0]["title"] == "Port Authority"
        assert common.normalize_published(posts[0]["published"]) == ("2026-11-30T06:30:00+02:00", "+02:00")

    def test_instagram(self, fake_http):
        assert apify_instagram.instagram_kind("https://www.instagram.com/explore/tags/beirut/") == "hashtag"
        assert apify_instagram.instagram_kind("https://www.instagram.com/explore/search/keyword/?q=port") == "search"
        assert apify_instagram.instagram_kind("https://www.instagram.com/harbourphotos/") == "profile"
        assert apify_instagram.instagram_kind("https://www.instagram.com/p/abc/") is None
        _apify_routes(fake_http, DATASETS["instagram"])
        posts = apify_instagram.apify_instagram_search_posts("beirut", "u", "n")
        assert [p["url"] for p in posts] == ["https://www.instagram.com/p/C0de123/"]
        assert self._payload(fake_http)["searchType"] == "hashtag"

    def test_linkedin(self, fake_http):
        assert apify_linkedin.linkedin_kind("https://www.linkedin.com/company/port-authority") == "company"
        assert apify_linkedin.linkedin_kind("https://www.linkedin.com/in/someone") == "profile"
        assert apify_linkedin.linkedin_search_query(
            "https://www.linkedin.com/search/results/content/?keywords=northern+port") == "northern port"
        _apify_routes(fake_http, DATASETS["linkedin"])
        posts = apify_linkedin.apify_linkedin_page_posts("https://www.linkedin.com/company/port-authority", "u", "n")
        assert posts[0]["published"] == "2026-11-30T06:15:00.000Z"
        assert self._payload(fake_http)["targetUrls"] == ["https://www.linkedin.com/company/port-authority"]

    def test_threads(self, fake_http):
        assert apify_threads.threads_kind("https://www.threads.com/@harbourwatch") == "profile"
        assert apify_threads.threads_handle("https://www.threads.com/@harbourwatch") == "harbourwatch"
        _apify_routes(fake_http, DATASETS["threads"])
        posts = apify_threads.apify_threads_profile_posts("harbourwatch", "u", "n")
        assert posts[0]["url"] == "https://www.threads.com/@harbourwatch/post/DAbc"
        assert common.normalize_published(posts[0]["published"]) == ("2026-11-30T04:30:00+00:00", "UTC")


# --- GDELT ------------------------------------------------------------------------

class TestGdelt:
    def test_disabled_never_calls(self, fake_http):
        assert gdelt.gdelt_search("northern port") == []
        assert fake_http.calls == []

    def test_query_uses_fips_codes(self):
        query = gdelt.build_query("northern port", countries=["LB", "PS", "xx1"], languages=["arabic", "bad lang"])
        assert query == '"northern port" (sourcecountry:LE OR sourcecountry:GZ OR sourcecountry:WE) sourcelang:arabic'

    def test_search_parses_the_artlist(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_GDELT_ENABLED", True)
        fake_http.add("GET", gdelt.GDELT_DOC_URL, json_body=fixture_json("gdelt_artlist.json"))
        results = gdelt.gdelt_search("northern port", max_records=5)
        assert [r["url"] for r in results] == ["https://coastnews.example/news/port-reopens", "https://other.example/ar/port"]
        assert results[1]["domain"] == "other.example"
        assert fake_http.calls[0]["params"]["query"] == '"northern port"'
        assert fake_http.calls[0]["params"]["maxrecords"] == 5

    def test_failed_request_raises(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_GDELT_ENABLED", True)
        fake_http.add("GET", gdelt.GDELT_DOC_URL, status=429, text="Please limit requests")
        with pytest.raises(gdelt.GdeltError):
            gdelt.gdelt_search("port")


# --- X (fxtwitter) -----------------------------------------------------------------

class TestFxtwitter:
    def test_disabled_never_calls(self, fake_http):
        assert x_twitter.hydrate_tweet("https://x.com/portauthority/status/1863000000000000001") is None
        assert fake_http.calls == []

    def test_hydrates_a_status(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_X_ENABLED", True)
        fake_http.add("GET", "https://api.fxtwitter.com/portauthority/status/", json_body=fixture_json("fxtwitter_status.json"))
        post = x_twitter.hydrate_tweet("https://x.com/portauthority/status/1863000000000000001")
        assert post["author"] == "portauthority" and post["title"] == "@portauthority"
        assert common.normalize_published(post["published"])[0] == "2026-11-30T06:15:00+00:00"

    def test_missing_post(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "COLLECTION_X_ENABLED", True)
        fake_http.add("GET", "https://api.fxtwitter.com/", status=404, json_body={"code": 404})
        assert x_twitter.hydrate_tweet("https://x.com/a/status/1") is None
        assert x_twitter.hydrate_tweet("https://x.com/not-a-status") is None


# --- Reddit and Telegram ---------------------------------------------------------------

class TestReddit:
    def test_listing(self):
        items, permalinks = social_sources.extract_reddit_listing(fixture_json("reddit_listing.json"))
        assert [i["url"] for i in items] == [
            "https://www.reddit.com/r/lebanon/comments/abc/port_reopens/",
            "https://www.reddit.com/r/lebanon/comments/ghi/link_post/",
        ]
        assert items[1]["text"] == "Link post with no body"
        assert items[0]["published"] == "2026-11-30T05:45:12+00:00"
        assert permalinks == ["/r/lebanon/comments/abc/port_reopens/", "/r/lebanon/comments/ghi/link_post/"]

    def test_comment_tree(self):
        items = social_sources.extract_reddit_comment_tree(fixture_json("reddit_comments.json"))
        assert [i["text"] for i in items] == ["Finally, the fuel queue might shrink.", "Not before next week."]
        assert items[1]["url"] == "https://www.reddit.com/r/lebanon/comments/abc/port_reopens/c2/"

    def test_blocked_payloads(self):
        assert social_sources.extract_reddit_listing({"reason": "private", "error": 403}) == ([], [])
        assert common.is_reddit_blocked_payload({"reason": "quarantined"})
        assert not common.is_reddit_blocked_payload({"kind": "Listing", "data": {}})

    def test_urls(self):
        assert social_sources.reddit_fetch_url("https://www.reddit.com/r/lebanon") == \
            "https://www.reddit.com/r/lebanon.json?limit=25"
        assert social_sources.reddit_fetch_url("https://www.reddit.com/search?q=port") == \
            "https://www.reddit.com/search.json?q=port&limit=25"
        assert social_sources.reddit_oauth_request_url("https://www.reddit.com/user/x") == \
            "https://oauth.reddit.com/user/x?limit=25"
        assert social_sources.reddit_oauth_headers("tok") == {"Authorization": "Bearer tok"}

    def test_oauth_token_gate(self, fake_http, monkeypatch):
        assert social_sources.fetch_reddit_oauth_token() is None
        assert fake_http.calls == []
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_ID", "client-id")
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_SECRET", "client-secret-value")
        fake_http.add("POST", social_sources.REDDIT_OAUTH_TOKEN_URL, json_body={"access_token": "tok123"})
        assert social_sources.fetch_reddit_oauth_token() == "tok123"
        assert fake_http.calls[0]["auth"] == ("client-id", "client-secret-value")

    def test_oauth_token_failure_is_none(self, fake_http, monkeypatch):
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_ID", "client-id")
        monkeypatch.setattr(config, "REDDIT_OAUTH_CLIENT_SECRET", "client-secret-value")
        fake_http.add("POST", social_sources.REDDIT_OAUTH_TOKEN_URL, status=401, json_body={"error": 401})
        assert social_sources.fetch_reddit_oauth_token() is None

    def test_proxy_meta(self, monkeypatch):
        assert social_sources.proxy_meta("reddit") == {}
        monkeypatch.setattr(config, "SCRAPE_PROXY_URL", "http://proxy.example:1")
        monkeypatch.setattr(config, "TELEGRAM_PROXY_URL", "http://tg.example:2")
        assert social_sources.proxy_meta("reddit") == {"proxy": "http://proxy.example:1"}
        assert social_sources.proxy_meta("telegram") == {"proxy": "http://tg.example:2"}


class TestTelegram:
    def test_channel_messages(self):
        messages = social_sources.extract_telegram_messages(fixture_text("telegram_channel.html"))
        assert [m["url"] for m in messages] == ["https://t.me/coastnews/1201", "https://t.me/coastnews/1202"]
        first = messages[0]
        assert first["channel"] == "coastnews" and first["msg_id"] == "1201"
        assert first["author"] == "Coast News"
        assert "Container traffic resumes gradually." in first["text"]
        assert common.normalize_published(first["published"]) == ("2026-11-30T08:15:00+02:00", "+02:00")

    def test_discussion(self):
        messages = social_sources.extract_telegram_messages(fixture_text("telegram_discussion.html"))
        assert messages[0]["author"] == "Rami" and messages[0]["channel"] == "coastnews_chat"

    def test_unavailable_status(self):
        assert common.is_telegram_channel_unavailable(302)
        assert not common.is_telegram_channel_unavailable(200)


# --- Google News -------------------------------------------------------------------

class TestGoogleNews:
    def test_decoded_url_shapes(self):
        assert google_news.decoded_url({"status": True, "decoded_url": "https://a.example/x"}) == "https://a.example/x"
        assert google_news.decoded_url({"success": True, "decoded_url": "https://a.example/y"}) == "https://a.example/y"
        assert google_news.decoded_url({"success": False, "message": "nope"}) is None
        assert google_news.decoded_url(None) is None

    def test_disabled_never_decodes(self, fake_http):
        assert google_news.resolve_link("https://news.google.com/rss/articles/CBMiAAA?oc=5") is None
        assert fake_http.calls == []

    def test_search_term(self):
        url = google_news.search_feed_url("northern port")
        assert url == "https://news.google.com/rss/search?q=northern+port"
        assert google_news.search_term(url) == "northern port"
        assert google_news.is_google_news_link("https://news.google.com/rss/articles/x")
