"""The optional collection worker (integration phase 03).

A separate process from the API (`python -m collector.worker`, the compose
`collector` service under the `online` profile). It claims queued
`collection_runs` rows from the database, crawls each in a Scrapy subprocess,
and writes every item through services.collection.ingest.ingest_article().
Nothing here runs, or is importable without Scrapy installed, in a
document-only deployment.
"""
