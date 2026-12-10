"""Phase 06 outbound-inputs audit: what each online feature may send where.

- A hosted model for discovery (DISCOVERY_LLM_PROVIDER) never moves document
  analysis, competitor document work or the app provider off the local one.
- Redirect hops of the News Collector page fetch are checked before they
  are requested.
- Reddit URLs that carry the bearer token stay on reddit.com.
- The LLM client neither follows a redirect with the prompt nor echoes a
  URL's query into error text.

No network: every outbound call is stubbed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

BACKEND = Path(__file__).resolve().parents[1]


def _config_in_fresh_process(env: dict) -> dict:
    """config.py resolves providers at import: read it in a clean process
    with exactly these settings (and no backend/.env interference)."""
    code = (
        "import json, config, llm_client;"
        "print(json.dumps({"
        "'app': [config.LLM_PROVIDER, config.LLM_CHAT_BASE_URL],"
        "'competitor': [config.COMPETITOR_ANALYSIS_LLM_PROVIDER, config.COMPETITOR_LLM_CHAT_BASE_URL],"
        "'discovery': config.discovery_llm_overrides().get('base_url')}))"
    )
    base = {k: v for k, v in os.environ.items()
            if not k.endswith("_LLM_PROVIDER") and k not in ("LLM_PROVIDER", "OLLAMA_CHAT_BASE_URL")}
    base.update(env)
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=base, capture_output=True, text=True,
                         timeout=120, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_hosted_discovery_leaves_local_analysis_on_its_local_provider():
    resolved = _config_in_fresh_process({"LLM_PROVIDER": "ollama", "DISCOVERY_LLM_PROVIDER": "openai",
                                         "OLLAMA_CHAT_BASE_URL": "http://ollama:11434/v1/chat/completions"})
    assert resolved["app"] == ["ollama", "http://ollama:11434/v1/chat/completions"]
    assert resolved["competitor"] == ["ollama", "http://ollama:11434/v1/chat/completions"]
    assert resolved["discovery"].startswith("https://api.openai.com/")


def test_without_a_discovery_provider_nothing_changes():
    resolved = _config_in_fresh_process({"LLM_PROVIDER": "ollama"})
    assert resolved["discovery"] is None
    assert resolved["app"][0] == resolved["competitor"][0] == "ollama"


@pytest.fixture
def hosted_discovery(monkeypatch):
    import config

    monkeypatch.setattr(config, "DISCOVERY_LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "DISCOVERY_LLM_PROVIDER_EXPLICIT", True)
    monkeypatch.setattr(config, "COMPETITOR_LLM_CHAT_BASE_URL", "http://ollama:11434/v1/chat/completions")
    return config


def test_project_discovery_calls_the_discovery_provider(hosted_discovery):
    import llm_client
    from services.projects import project_discovery

    with mock.patch.object(llm_client, "chat_completion", return_value='{"ok": true}') as chat:
        project_discovery._ask_model("project_discovery_metadata_system_prompt.txt", "{}", "en", max_tokens=50)
    assert chat.call_args.kwargs["base_url"].startswith("https://api.openai.com/")


def test_competitor_online_steps_use_discovery_and_document_steps_do_not(hosted_discovery):
    import llm_client
    from services.competitors import competitor_llm

    with mock.patch.object(llm_client, "chat_completion", return_value="{}") as chat:
        competitor_llm.chat([{"role": "user", "content": "x"}], online=True)
        competitor_llm.chat([{"role": "user", "content": "document text"}])
    online_call, document_call = chat.call_args_list
    assert online_call.kwargs["base_url"].startswith("https://api.openai.com/")
    assert document_call.kwargs["base_url"] == "http://ollama:11434/v1/chat/completions"


def _response(status, location=None, text="<html></html>"):
    resp = mock.Mock()
    resp.status_code = status
    resp.ok = 200 <= status < 300
    resp.text = text
    resp.headers = {"Location": location} if location else {}
    return resp


def test_news_collector_does_not_request_an_internal_redirect_target():
    from services.news_collector import fetcher

    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs.get("allow_redirects")))
        return _response(302, "http://169.254.169.254/latest/meta-data/")

    with mock.patch.object(fetcher.requests, "get", side_effect=fake_get), \
            mock.patch.object(fetcher, "is_url_safe", side_effect=lambda u: "169.254" not in u):
        resp, final = fetcher._get_checked("https://news.example.com/story")
    assert resp is None and "169.254" in final
    assert calls == [("https://news.example.com/story", False)]


@pytest.mark.parametrize("stored", ["@evil.example/r/x", ".evil.example/r/x", "https://evil.example/r/x",
                                    "https://www.reddit.com.evil.example/r/x", "r/x"])
def test_reddit_urls_never_leave_reddit(stored):
    from collector.providers import social_sources

    assert social_sources.reddit_oauth_request_url(stored) is None
    assert social_sources.reddit_fetch_url(stored) is None


def test_reddit_urls_on_reddit_still_work():
    from collector.providers import social_sources

    assert social_sources.reddit_oauth_request_url("https://www.reddit.com/r/lebanon/") \
        == f"{social_sources.REDDIT_OAUTH_API_BASE}/r/lebanon?limit=25"
    assert social_sources.reddit_oauth_comments_url("//evil.example/x") is None
    assert social_sources.reddit_oauth_comments_url("/r/x/comments/1/").startswith(social_sources.REDDIT_OAUTH_API_BASE)


def test_llm_client_does_not_follow_redirects_or_echo_url_queries():
    import llm_client

    with mock.patch.object(llm_client.requests, "post", return_value=_response(200)) as post:
        llm_client._post_once("https://llm.example/v1/chat", {"messages": []}, 5, api_key="k")
    assert post.call_args.kwargs["allow_redirects"] is False

    failing = _response(500)
    failing.url = "https://llm.example/v1/chat?api-key=SECRET"
    failing.json = mock.Mock(return_value={"error": {"message": "boom"}})
    with pytest.raises(Exception) as excinfo:
        llm_client._raise_for_status(failing)
    assert "SECRET" not in str(excinfo.value) and "llm.example/v1/chat" in str(excinfo.value)
