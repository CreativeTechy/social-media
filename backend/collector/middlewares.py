"""Downloader middleware: refuse private/loopback/link-local fetch targets.

Ported from strata-scraper's scraper/middlewares.py. Checked right before
every request - feed item links and redirects were never validated when the
source was created. COLLECTION_ALLOW_PRIVATE_HOSTS exists only for the local
test harness's controlled feed on 127.0.0.1.
"""

from __future__ import annotations

from scrapy.exceptions import IgnoreRequest

import config
from ssrf_guard import UnsafeUrlError, check_url_is_safe


class SsrfProtectionMiddleware:
    def process_request(self, request, spider=None):
        if config.COLLECTION_ALLOW_PRIVATE_HOSTS:
            return None
        try:
            check_url_is_safe(request.url)
        except UnsafeUrlError as exc:
            if spider is not None:
                spider.logger.warning("Blocked unsafe fetch target %s: %s", request.url, exc)
            raise IgnoreRequest(str(exc)) from exc
        return None
