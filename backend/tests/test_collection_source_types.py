"""services/collection/source_types.py: per-type URL derivation, type
resolution and settings validation, plus its hook into sources_store.
No database and no network: create/update are checked to fail before any
query runs."""

from unittest import mock

import pytest

from services.collection import source_types, sources_store
from services.collection.source_types import normalize_source, prepare, validate_settings


@pytest.mark.parametrize(
    "source_type, raw, kind, expected_url, expected_type",
    [
        ("rss", "https://example.org/feed.xml", None, "https://example.org/feed.xml", "rss"),
        ("web", "https://example.org/news", None, "https://example.org/news", "web"),
        ("keyword", "northern port", None, "https://news.google.com/rss/search?q=northern+port", "keyword"),
        ("keyword", "https://news.google.com/rss/search?q=port+strike&hl=en", None,
         "https://news.google.com/rss/search?q=port+strike", "keyword"),
        ("hashtag", "#Beirut", None, "https://x.com/hashtag/Beirut", "hashtag"),
        ("hashtag", "https://twitter.com/hashtag/Beirut/", None, "https://x.com/hashtag/Beirut", "hashtag"),
        ("username", "@some_outlet", None, "https://x.com/some_outlet", "username"),
        ("username", "https://x.com/some_outlet/media", None, "https://x.com/some_outlet", "username"),
        ("tweet", "https://twitter.com/outlet/status/123456?s=20", None, "https://x.com/outlet/status/123456", "tweet"),
        ("reddit", "r/lebanon", None, "https://www.reddit.com/r/lebanon", "reddit"),
        ("reddit", "u/someone", None, "https://www.reddit.com/user/someone", "reddit"),
        ("reddit", "someone", "user", "https://www.reddit.com/user/someone", "reddit"),
        ("reddit", "port strike", "search", "https://www.reddit.com/search?q=port+strike", "reddit"),
        ("reddit", "lebanon port strike", "subreddit_search",
         "https://www.reddit.com/search?q=subreddit%3Alebanon+port+strike", "reddit"),
        ("reddit", "https://old.reddit.com/r/lebanon/search?q=port", None,
         "https://www.reddit.com/search?q=subreddit%3Alebanon+port", "reddit"),
        ("telegram", "@channel_name", None, "https://t.me/s/channel_name", "telegram"),
        ("telegram", "https://t.me/channel_name", None, "https://t.me/s/channel_name", "telegram"),
        ("telegram", "https://t.me/s/channel_name", None, "https://t.me/s/channel_name", "telegram"),
        ("linkedin", "acme", None, "https://www.linkedin.com/company/acme", "linkedin"),
        ("linkedin", "jane-doe", "profile", "https://www.linkedin.com/in/jane-doe", "linkedin"),
        ("linkedin", "port strike", "search",
         "https://www.linkedin.com/search/results/content/?keywords=port+strike", "linkedin"),
        ("threads", "@outlet", None, "https://www.threads.com/@outlet", "threads"),
        ("threads", "port", "search", "https://www.threads.com/search?q=port", "threads"),
        ("facebook", "outlet", None, "https://www.facebook.com/outlet", "facebook"),
        ("facebook", "jane.doe", "profile", "https://www.facebook.com/jane.doe?fb_kind=profile", "facebook"),
        ("facebook", "groupname", "group", "https://www.facebook.com/groups/groupname", "facebook"),
        ("facebook", "https://m.facebook.com/profile.php?id=1234", None,
         "https://www.facebook.com/profile.php?id=1234", "facebook"),
        ("instagram", "@outlet", None, "https://www.instagram.com/outlet/", "instagram"),
        ("instagram", "#beirut", "hashtag", "https://www.instagram.com/explore/tags/beirut/", "instagram"),
        ("instagram", "port", "search", "https://www.instagram.com/explore/search/keyword/?q=port", "instagram"),
    ],
)
def test_derivation_per_type(source_type, raw, kind, expected_url, expected_type):
    assert normalize_source(source_type, raw, kind=kind) == (expected_url, expected_type)


@pytest.mark.parametrize(
    "picked, url, expected_type",
    [
        ("web", "https://www.reddit.com/r/lebanon", "reddit"),
        ("rss", "https://t.me/channel_name", "telegram"),
        ("web", "https://x.com/outlet/status/42", "tweet"),
        ("tweet", "https://x.com/outlet", "username"),
        ("social", "https://www.instagram.com/outlet/", "instagram"),
        ("social", "https://x.com/hashtag/Beirut", "hashtag"),
        ("social", "https://www.tiktok.com/@outlet", "web"),
    ],
)
def test_a_platform_url_is_stored_as_its_platform(picked, url, expected_type):
    assert normalize_source(picked, url)[1] == expected_type


def test_a_term_type_is_never_retyped():
    assert source_types.resolve_source_type("keyword", "https://www.reddit.com/r/x") == "keyword"


@pytest.mark.parametrize(
    "source_type, raw, kind, code",
    [
        ("rss", "", None, "source_url_required"),
        ("gopher", "https://example.org", None, "source_type_invalid"),
        ("rss", "example.org/feed", None, "source_url_invalid"),
        ("social", "not a url", None, "source_url_invalid"),
        ("keyword", "https://example.org/?q=port", None, "source_keyword_invalid"),
        ("hashtag", "###", None, "source_hashtag_invalid"),
        ("username", "https://x.com/search?q=port", None, "source_username_invalid"),
        ("tweet", "https://example.org/outlet/status/42", None, "source_tweet_invalid"),
        ("tweet", "outlet 42", None, "source_tweet_invalid"),
        ("reddit", "lebanon", "subreddit_search", "source_reddit_invalid"),
        ("reddit", "lebanon", "everything", "source_kind_invalid"),
        ("telegram", "https://t.me/", None, "source_telegram_invalid"),
        ("linkedin", "https://www.linkedin.com/feed/", None, "source_linkedin_invalid"),
        ("instagram", "https://www.instagram.com/explore/", None, "source_instagram_invalid"),
    ],
)
def test_invalid_input_raises_a_stable_code(source_type, raw, kind, code):
    with pytest.raises(ValueError) as excinfo:
        normalize_source(source_type, raw, kind=kind)
    assert str(excinfo.value) == code


def test_a_term_type_falls_back_to_the_name():
    assert normalize_source("keyword", "", name="port strike")[0] == "https://news.google.com/rss/search?q=port+strike"


class TestSettings:
    def test_known_settings_are_normalized_and_unknown_ones_kept(self):
        out = validate_settings("keyword", {
            "max_items": "25", "providers": ["gdelt", "google_news"],
            "gdelt_countries": ["lb", "SY"], "gdelt_languages": ["Arabic"], "note": "x",
        })
        assert out == {
            "max_items": 25, "providers": ["google_news", "gdelt"],
            "gdelt_countries": ["LB", "SY"], "gdelt_languages": ["arabic"], "note": "x",
        }

    @pytest.mark.parametrize(
        "source_type, settings, code",
        [
            ("rss", "max_items=3", "source_settings_invalid"),
            ("rss", {"max_items": 0}, "source_settings_invalid:max_items"),
            ("rss", {"max_items": 1001}, "source_settings_invalid:max_items"),
            ("rss", {"max_items": True}, "source_settings_invalid:max_items"),
            ("rss", {"max_items": "ten"}, "source_settings_invalid:max_items"),
            ("rss", {"kind": "user"}, "source_settings_invalid:kind"),
            ("reddit", {"kind": "page"}, "source_settings_invalid:kind"),
            ("rss", {"providers": ["gdelt"]}, "source_settings_invalid:providers"),
            ("keyword", {"providers": []}, "source_settings_invalid:providers"),
            ("keyword", {"providers": ["bing"]}, "source_settings_invalid:providers"),
            ("keyword", {"gdelt_countries": ["LBN"]}, "source_settings_invalid:gdelt_countries"),
            ("keyword", {"gdelt_languages": ["ar-LB"]}, "source_settings_invalid:gdelt_languages"),
        ],
    )
    def test_invalid_settings(self, source_type, settings, code):
        with pytest.raises(ValueError) as excinfo:
            validate_settings(source_type, settings)
        assert str(excinfo.value) == code


class TestPrepare:
    def test_create_normalizes_url_type_and_kind(self):
        out = prepare({"url": "someone", "source_type": "reddit", "reddit_kind": "user", "name": "R"})
        assert out == {
            "url": "https://www.reddit.com/user/someone", "source_type": "reddit",
            "name": "R", "settings": {"kind": "user"},
        }

    def test_an_update_that_touches_nothing_collected_is_passed_through(self):
        existing = {"url": "https://x.com/hashtag/A", "source_type": "hashtag", "settings": {}}
        assert prepare({"name": "Renamed", "enabled": False}, existing=existing) == {"name": "Renamed", "enabled": False}

    def test_an_update_revalidates_against_the_stored_source(self):
        existing = {"url": "https://www.reddit.com/r/lebanon", "source_type": "reddit", "settings": {"max_items": 5}}
        out = prepare({"settings": {"max_items": 7}}, existing=existing)
        assert out["url"] == "https://www.reddit.com/r/lebanon"
        assert out["settings"] == {"max_items": 7}
        with pytest.raises(ValueError, match="source_settings_invalid:max_items"):
            prepare({"settings": {"max_items": 0}}, existing=existing)

    def test_changing_the_type_rederives_the_stored_term(self):
        existing = {"url": "beirut", "name": "beirut", "source_type": "keyword", "settings": {}}
        out = prepare({"source_type": "telegram", "url": "@beirut_news"}, existing=existing)
        assert (out["url"], out["source_type"]) == ("https://t.me/s/beirut_news", "telegram")


class TestStoreHook:
    def test_create_rejects_before_any_query(self):
        with mock.patch.object(sources_store, "get_connection", side_effect=AssertionError("no db"), create=True):
            with pytest.raises(ValueError, match="source_reddit_invalid"):
                sources_store.create_source({"url": "lebanon", "source_type": "reddit", "reddit_kind": "subreddit_search"})

    def test_update_of_a_missing_source_is_none(self):
        with mock.patch.object(sources_store, "get_source", return_value=None):
            assert sources_store.update_source(99, {"url": "https://example.org/feed"}) is None

    def test_update_validates_against_the_stored_row(self):
        stored = {"id": 3, "url": "https://t.me/s/chan", "source_type": "telegram", "settings": {}}
        with mock.patch.object(sources_store, "get_source", return_value=stored):
            with pytest.raises(ValueError, match="source_settings_invalid:providers"):
                sources_store.update_source(3, {"settings": {"providers": ["gdelt"]}})
