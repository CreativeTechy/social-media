"""Shared helpers for the collection integration tests: a local HTTP server
that serves feeds and article pages (nothing leaves the machine), and small
database helpers. Not a test module."""

from __future__ import annotations

import http.server
import socketserver
import threading
import time
from contextlib import contextmanager

PARAGRAPHS = [
    "The harbour authority reopened the northern port on Monday morning after a three-day closure "
    "caused by the storm that swept the coast late last week.",
    "Officials said container traffic would resume gradually, with priority given to vessels carrying "
    "fuel and grain that had been waiting at anchor outside the breakwater since Friday.",
    "Dock workers spent the weekend clearing debris from the quays, and engineers inspected the cranes "
    "before the first ship was allowed to berth shortly after dawn.",
    "The authority expects normal operations to return by the end of the week if the weather holds.",
]


def article_html(title: str, extra: str = "") -> str:
    body = "".join(f"<p>{p}</p>" for p in PARAGRAPHS)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{title}</title></head>'
            f"<body><article><h1>{title}</h1>{body}<p>{extra}</p></article></body></html>")


def feed_xml(base: str, items: list[tuple[str, str]], title: str = "Example Coast News") -> str:
    entries = "".join(
        f"<item><title>{t}</title><link>{base}{path}</link><guid>{base}{path}</guid>"
        f"<pubDate>Mon, 30 Nov 2026 08:15:00 +0200</pubDate></item>"
        for path, t in items
    )
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>{title}</title>'
            f"<link>{base}/</link><description>x</description>{entries}</channel></rss>")


class Site:
    """Routes: path -> (status, content_type, body_fn, delay_seconds)."""

    def __init__(self):
        self.routes: dict[str, tuple] = {}
        self.base = ""
        self.hits: list[str] = []

    def add(self, path, body, *, status=200, ctype="text/html; charset=utf-8", delay=0.0):
        self.routes[path] = (status, ctype, body, delay)

    def add_feed(self, path, items, **kw):
        self.add(path, lambda: feed_xml(self.base, items, **kw), ctype="application/rss+xml")

    def add_article(self, path, title, *, delay=0.0, extra=""):
        self.add(path, lambda: article_html(title, extra), delay=delay)


@contextmanager
def serve(site: Site):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            site.hits.append(self.path)
            route = site.routes.get(self.path)
            if route is None:
                self.send_response(404)
                self.end_headers()
                return
            status, ctype, body, delay = route
            if delay:
                time.sleep(delay)
            payload = (body() if callable(body) else body).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, *args):
            pass

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    site.base = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield site
    finally:
        server.shutdown()
        server.server_close()


def enable_collection(monkeypatch, *, screening="off"):
    """Collection on for this process (config) and the crawl subprocess (env)."""
    import config

    env = {
        "COLLECTION_ENABLED": "true",
        "COLLECTION_ALLOW_PRIVATE_HOSTS": "true",
        "COLLECTION_DOWNLOAD_DELAY": "0",
        "COLLECTION_ROBOTSTXT_OBEY": "false",
        "COLLECTION_MIN_TEXT_CHARS": "200",
        "COLLECTOR_HEARTBEAT_SECONDS": "1",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(config, "COLLECTION_ENABLED", True)
    monkeypatch.setattr(config, "COLLECTION_ALLOW_PRIVATE_HOSTS", True)
    monkeypatch.setattr(config, "COLLECTOR_HEARTBEAT_SECONDS", 1.0)
    monkeypatch.setattr(config, "COLLECTION_RELEVANCE_SCREENING_MODE", screening)


def project(db, name):
    return int(db.fetch_one("insert into projects (name, mode) values (%s, 'sentiment') returning id", (name,))["id"])


def feed_source(project_ids, url, name="Feed"):
    from services.collection import sources_store

    source = sources_store.create_source({"url": url, "name": name, "source_type": "rss"})
    for pid in project_ids:
        sources_store.link_source(pid, source["id"])
    return source


COLLECTION_TABLES = """
    truncate table sources, project_sources, collection_runs, collection_run_sources,
        collection_observations, article_origins, removed_article_projects,
        pipeline_runs, article_analyses, users, sessions, project_collection_settings,
        collection_run_screenings, collection_workers
    restart identity cascade
"""
