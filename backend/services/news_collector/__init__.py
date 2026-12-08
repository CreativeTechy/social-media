"""AI News Collector (strata-scraper SM-218, integration phase 04).

A per-project collector that produces a ranked set of short summaries for one
day, as one step of a collection run (`collection_runs.options.news_collector`)
next to (not instead of) the RSS crawl. The large single briefing prompt is
split into small steps, each answering with a short JSON object, so a small
local model can run them:

    indicators -> plan -> retrieve (+ discover) -> screen -> triage -> select
    -> fetch -> write -> validate -> save

Our code does every search and every fetch. The LLM only ever chooses among
candidates it was shown (by numeric id) and writes prose about pages this app
downloaded - so a saved item's URL is always one we fetched, never one a model
produced. `collection_step.run_news_collector_step` is the worker's entry
point; `runner.py` holds the orchestration; saved items go through the
collection ingestion contract (services/collection/ingest.py).

Online-only: nothing here runs unless COLLECTION_ENABLED is true and the
project turned the News Collector on. It sends search queries built from the
project's News Collector topics, fetches public pages, and sends those pages'
text to the configured LLM - never uploaded documents, evidence or private
prompts.
"""
