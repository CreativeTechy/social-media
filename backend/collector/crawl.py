"""One collection run's crawl: `python -m collector.crawl <run_id>`.

Run as a subprocess of the worker (a Twisted reactor can't be restarted in
one process, and killing the process tree is the only cancellation that
lands mid-request). Every item goes through the ingestion contract; per-source
outcomes are written when the crawl closes. Exit code 0 = crawl finished
(whatever the per-source outcomes), 3 = the run stopped being active
(cancelled) while crawling.
"""

from __future__ import annotations

import logging
import sys

from scrapy.crawler import CrawlerProcess

import config
import db
from collector.spiders import RssSpider
from core.logging import configure_logging
from services.collection import runs_store
from services.collection.ingest import IngestionError, ingest_article

logger = logging.getLogger(__name__)
EXIT_CANCELLED = 3


class IngestPipeline:
    """Scrapy item pipeline: hand each item to ingest_article()."""

    def __init__(self, crawler):
        self.crawler = crawler

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    def process_item(self, item, spider=None):
        spider = self.crawler.spider
        source = item.pop("_source")
        try:
            ingest_article(spider.project_id, spider.run_id, source, item)
        except IngestionError as exc:
            if exc.code == "run_not_active":
                # Cancelled (or finished elsewhere): stop crawling; ingestion
                # already refused the write atomically.
                spider.cancelled = True
                self.crawler.engine.close_spider(spider, "run_not_active")
            else:
                spider.stats_by_source[source["source_key"]]["rejected"] += 1
                logger.warning("Ingestion rejected %s: %s", item.get("url"), exc.code)
        return item


def _sources_for(run_id: str) -> list[dict]:
    rows = runs_store.get_run_sources(run_id)
    return [
        {"source_key": r["source_key"], "id": r["source_id"], "url": r["source_url"], "name": r["source_name"],
         "source_type": r["source_type"]}
        for r in rows if r.get("source_url")
    ]


def finalize_sources(run_id: str, spider: RssSpider) -> None:
    """Write each source's outcome from what the crawl saw and what
    ingestion recorded (observations counted inside ingest_article)."""
    recorded = {row["source_key"]: row for row in runs_store.get_run_sources(run_id)}
    for key, row in recorded.items():
        note = spider.status_by_source.get(key, {})
        stats = spider.stats_by_source.get(key, {})
        status = note.get("status")
        if status not in ("failed", "skipped"):
            status = "success" if row.get("observations") else "empty"
        if getattr(spider, "cancelled", False) and status == "empty":
            status = "cancelled"
        runs_store.update_run_source(
            run_id, key,
            status=status,
            http_status=note.get("http_status"),
            network_blocked=bool(note.get("network_blocked")),
            fetch_note=note.get("fetch_note"),
            error=note.get("error"),
            duplicate=int(stats.get("duplicate", 0)),
            content_filtered=int(stats.get("content_filtered", 0)),
        )
    db.execute("update collection_run_sources set finished_at = now() where run_id = %s and finished_at is null", (run_id,))


def crawl(run_id: str) -> int:
    run = runs_store.get_run(run_id)
    if not run or run["status"] != "running":
        logger.warning("Run %s is not running; nothing to crawl.", run_id)
        return EXIT_CANCELLED
    sources = _sources_for(run_id)
    process = CrawlerProcess(settings={
        "ROBOTSTXT_OBEY": config.COLLECTION_ROBOTSTXT_OBEY,
        "DOWNLOAD_DELAY": config.COLLECTION_DOWNLOAD_DELAY,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
        "USER_AGENT": config.COLLECTION_USER_AGENT,
        "LOG_LEVEL": "WARNING",
        "TELNETCONSOLE_ENABLED": False,
        "DOWNLOADER_MIDDLEWARES": {"collector.middlewares.SsrfProtectionMiddleware": 100},
        "ITEM_PIPELINES": {"collector.crawl.IngestPipeline": 300},
        "REQUEST_FINGERPRINTER_IMPLEMENTATION": "2.7",
    })
    crawler = process.create_crawler(RssSpider)
    process.crawl(crawler, run_id=run_id, project_id=run["project_id"], sources=sources)
    process.start()
    spider = crawler.spider
    finalize_sources(run_id, spider)
    return EXIT_CANCELLED if getattr(spider, "cancelled", False) else 0


def main(argv: list[str]) -> int:
    configure_logging()
    if not config.COLLECTION_ENABLED:
        logger.error("COLLECTION_ENABLED is false; refusing to crawl.")
        return 2
    return crawl(argv[1])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
