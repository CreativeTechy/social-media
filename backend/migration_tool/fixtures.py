"""Synthetic rehearsal sources for the migration tool - no real data, no credentials.

`build_sources()` creates two empty databases from the pinned legacy schemas
(`legacy_schemas/`), seeds them with a small cast that exercises the hard cases
(colliding ids, duplicate URLs, already-analyzed articles, an unresolved identity,
colliding filenames, a removal decision, a missing file, secret-like settings)
and writes the matching document / media files under `root`.

    python -m migration_tool.fixtures build --admin-url postgresql://u:p@host/db --root ./rehearsal
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

HERE = Path(__file__).resolve().parent / "legacy_schemas"
DA_DB, SC_DB = "p07_src_da", "p07_src_sc"

# an explicit resolution set: 'ali' is one person, 'Election Monitor' is one project
RESOLUTIONS = {
    "users": [{"da": 2, "sc": 2, "decision": "merge"}],
    "projects": [{"da": 1, "sc": 1, "decision": "merge"}],
}

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-image-bytes" * 8
THUMB = b"\xff\xd8\xff\xe0synthetic-thumb"
PDF_A = b"%PDF-1.4 synthetic report A\n" * 20
PDF_B = b"%PDF-1.4 synthetic report B (same filename, other project)\n" * 20


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _swap_db(url: str, name: str) -> str:
    return url.rsplit("/", 1)[0] + "/" + name


def _build_schema(admin_url: str, name: str, schema_dir: Path) -> str:
    with psycopg.connect(admin_url, autocommit=True) as c:
        c.execute(f'drop database if exists "{name}" with (force)')
        c.execute(f'create database "{name}"')
    url = _swap_db(admin_url, name)
    with psycopg.connect(url, autocommit=True) as c:
        c.execute((schema_dir / "schema.sql").read_text(encoding="utf-8"))
        for f in sorted((schema_dir / "migrations").glob("[0-9]*.sql")):
            c.execute(f.read_text(encoding="utf-8"))
    return url


def _roles(c: psycopg.Connection) -> dict[str, int]:
    return {r[1]: r[0] for r in c.execute("select id, name from public.roles").fetchall()}


def seed_da(url: str, root: Path) -> None:
    storage = root / "da-storage"
    (storage / "project_documents/1").mkdir(parents=True, exist_ok=True)
    (storage / "project_documents/2").mkdir(parents=True, exist_ok=True)
    (storage / "project_documents/1/aaa_report.pdf").write_bytes(PDF_A)
    (storage / "project_documents/2/bbb_report.pdf").write_bytes(PDF_B)  # same display name, other content
    # document 3's file is deliberately absent (a real backup is never complete)
    with psycopg.connect(url, autocommit=False) as c:
        roles = _roles(c)
        c.execute("insert into public.users (id, username, email, password_hash, role_id, status) overriding system value values "
                  "(1,'admin','admin@da.test','hash-admin',%s,'active'),(2,'ali','ali@da.test','hash-ali',%s,'active'),"
                  "(3,'dana','dana@da.test','hash-dana',%s,'active')", (roles["admin"], roles["editor"], roles["viewer"]))
        c.execute("insert into public.projects (id, name, status, mode) overriding system value values "
                  "(1,'Election Monitor','active','sentiment'),(2,'Brand Study','active','competitor')")
        c.execute("insert into public.project_users (project_id, user_id) values (1,2),(1,3),(2,2)")
        c.execute("insert into public.pipeline_runs (id, pipeline, status, stage, project_id, articles_selected, articles_analyzed) "
                  "values ('run-1','analysis','success','done',1,3,3),('run-9','analysis','running','analyze',2,1,0)")
        arts = [
            (1, "https://news.test/a", "Article A", "Body of A", "document://project-document/1", "h-a", "success", "positive"),
            (2, "https://news.test/b", "Article B", "Body of B", "document://project-document/1", "h-b", "success", "negative"),
            (3, "https://news.test/dup", "Duplicate story", "Same body", "document://project-document/2", "h-dup", "pending", None),
            (4, "https://news.test/e", "Article E", "Body of E", "document://project-document/2", "h-e", "success", "neutral"),
        ]
        for aid, u, title, text, src, h, status, sent in arts:
            c.execute("insert into public.articles (id, url, title, text, source_url, content_hash, analysis_status, sentiment, summary, "
                      "pipeline_run_id, created_at, fetched_at) overriding system value values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                      (aid, u, title, text, src, h, status, sent, f"Summary of {title}" if status == "success" else None,
                       "run-1" if status == "success" else None, f"2025-03-0{aid} 10:00+00", f"2025-03-0{aid} 10:00+00"))
        c.execute("insert into public.article_projects (article_id, project_id) values (1,1),(2,1),(3,1),(4,2)")
        # removal decision: article B was removed from project 1 by an analyst
        c.execute("insert into public.removed_article_projects (article_id, project_id, removed_by) values (2,1,'dana')")
        c.execute("delete from public.article_projects where article_id=2 and project_id=1")
        c.execute("insert into public.article_analyses (run_id, article_id, summary, sentiment) values ('run-1',1,'Snapshot A','positive'),"
                  "('run-1',2,'Snapshot B','negative')")
        c.execute("insert into public.project_documents (id, project_id, original_filename, storage_path, size_bytes, status) "
                  "overriding system value values (1,1,'report.pdf','project_documents/1/aaa_report.pdf',%s,'processed'),"
                  "(2,2,'report.pdf','project_documents/2/bbb_report.pdf',%s,'processed'),(3,1,'lost.pdf','project_documents/1/lost.pdf',10,'processed')",
                  (len(PDF_A), len(PDF_B)))
        c.execute("insert into public.project_document_articles (id, document_id, project_id, title, body, status, article_id) "
                  "overriding system value values (1,1,1,'Article A','Body of A','approved',1),(2,2,2,'Article E','Body of E','approved',4),"
                  "(3,2,1,'Duplicate story','Same body','pending',3)")
        c.execute("insert into public.pipeline_run_documents (run_id, document, document_id, selected, analyzed) values ('run-1','report.pdf',1,2,2)")
        c.execute("insert into public.competitors (id, project_id, name, domain, status) overriding system value values (1,1,'Acme','acme.test','tracked')")
        c.execute("insert into public.competitor_findings (id, project_id, competitor_id, headline, whats_up, impact, impact_level, evidence, validation_status) "
                  "overriding system value values (1,1,1,'Acme expands','Acme opened','Moderate','medium',%s,'validated')",
                  (Jsonb([{"article_id": 1, "quote": "from DA article 1"}, {"article_id": 3, "quote": "from DA article 3"}]),))
        c.execute("insert into public.source_trust (source_key, source_type, tier, reason, set_by_name) values ('real:news.test','real','trusted','analyst call','dana')")
        c.execute("insert into public.evidence_provenance_reviews (project_id, article_id, reviewer_id, reviewer_name, status, reason) "
                  "values (1,1,2,'ali','verified','checked against the original')")
        c.execute("insert into public.runtime_settings (key, value) values ('SENTIMENT_MARKET_REPORTS','include'),('LLM_PROVIDER','ollama')")
        c.commit()


def seed_sc(url: str, root: Path) -> None:
    verify = root / "sc-verify"
    (verify / sha(PNG)[:2]).mkdir(parents=True, exist_ok=True)
    (verify / sha(PNG)[:2] / f"{sha(PNG)}.png").write_bytes(PNG)
    (verify / sha(PNG)[:2] / f"{sha(PNG)}_thumb.jpg").write_bytes(THUMB)
    with psycopg.connect(url, autocommit=False) as c:
        roles = _roles(c)
        # a custom legacy role with a permission set of its own
        analyst = c.execute("insert into public.roles (name, description, full_access) values ('analyst','scraper analyst',false) returning id").fetchone()[0]
        c.execute("insert into public.role_permissions (role_id, permission_id) select %s, id from public.permissions where key in ('articles.view','pipeline.view')", (analyst,))
        c.execute("insert into public.users (id, username, email, password_hash, role_id, status) overriding system value values "
                  "(1,'sc_admin','admin@sc.test','hash-sc-admin',%s,'active'),(2,'ali','ali@sc.test','hash-sc-ali',%s,'active'),"
                  "(3,'omar','omar@sc.test','hash-omar',%s,'active')", (roles["admin"], roles["editor"], analyst))
        c.execute("insert into public.projects (id, name, status, mode, repeat_enabled, repeat_interval_value, repeat_interval_unit, ai_briefing_enabled) "
                  "overriding system value values (1,'Election Monitor','active','sentiment',true,6,'hours',true),"
                  "(2,'Fuel Prices','active','sentiment',true,1,'days',false)")
        c.execute("insert into public.project_users (project_id, user_id) values (1,2),(2,3)")
        c.execute("insert into public.sources (id, url, name, source_type) overriding system value values "
                  "(1,'https://feeds.test/rss','Test feed','rss'),(2,'https://news.test/','News site','web')")
        c.execute("insert into public.project_sources (project_id, source_id) values (1,1),(2,2)")
        c.execute("insert into public.pipeline_runs (id, pipeline, status, stage, project_id, articles_scraped, articles_saved) values "
                  "('run-1','scrape','success','done',1,3,2),('run-2','scrape','running','scrape',2,1,0)")
        c.execute("insert into public.pipeline_run_sources (run_id, source, source_url, scraped, saved) values ('run-1','Test feed','https://feeds.test/rss',3,2)")
        arts = [
            (1, "https://news.test/dup", "Duplicate story (scraper copy)", "Same body", "h-dup", "success", "negative"),
            (2, "https://news.test/b", "Article B (scraper copy)", "Body of B", "h-b", "success", "positive"),
            (3, "https://feeds.test/s3", "Collected story three", "Fresh collected body three", "h-s3", "success", "neutral"),
            (4, "https://feeds.test/s4", "Collected story four", "Fresh collected body four", "h-s4", "pending", None),
        ]
        for aid, u, title, text, h, status, sent in arts:
            c.execute("insert into public.articles (id, url, title, text, source, source_url, content_hash, analysis_status, sentiment, summary, "
                      "pipeline_run_id, fetched_at, created_at) overriding system value values (%s,%s,%s,%s,'Test feed','https://feeds.test/rss',%s,%s,%s,%s,'run-1',%s,%s)",
                      (aid, u, title, text, h, status, sent, f"Summary of {title}" if status == "success" else None,
                       f"2025-04-0{aid} 08:00+00", f"2025-04-0{aid} 08:00+00"))
        # (2, 1) re-links the article an analyst removed from the project in data-analysis
        c.execute("insert into public.article_projects (article_id, project_id) values (1,1),(2,1),(3,1),(4,2)")
        c.execute("insert into public.competitors (id, project_id, name, domain, status) overriding system value values "
                  "(1,1,'Acme','acme.test','tracked'),(2,2,'Globex','globex.test','suggested')")
        c.execute("insert into public.competitor_accounts (competitor_id, platform, url, validation_status, source_id) values (1,'rss','https://feeds.test/rss','valid',1)")
        c.execute("insert into public.competitor_findings (id, project_id, competitor_id, headline, whats_up, impact, impact_level, evidence, validation_status) "
                  "overriding system value values (1,1,1,'Acme hires','Acme posted jobs','Low','low',%s,'validated')",
                  (Jsonb([{"article_id": 3, "quote": "from scraper article 3"}]),))
        digest = sha(PNG)
        c.execute("insert into public.media_assets (sha256, mime, media_type, size_bytes, storage_path, thumb_path) values (%s,'image/png','image',%s,%s,%s)",
                  (digest, len(PNG), f"/app/storage/verify/{digest[:2]}/{digest}.png", f"/app/storage/verify/{digest[:2]}/{digest}_thumb.jpg"))
        c.execute("insert into public.verification_requests (id, user_id, project_id, kind, input_type, media_sha256, media_type, language, status, verdict, result) "
                  "overriding system value values (1,3,2,'media','upload',%s,'image','en','success','likely_authentic',%s),"
                  "(2,3,2,'media','upload',%s,'image','en','success','likely_authentic',%s)",
                  (digest, Jsonb({"checks": ["exif", "hash"]}), digest, Jsonb({"checks": ["cache"]})))
        c.execute("update public.verification_requests set cached_from=1 where id=2")
        c.execute("insert into public.verification_usage (user_id, request_id) values (3,1)")
        c.execute("insert into public.briefing_runs (id, project_id, pipeline_run_id, target_date, language, requested_count, status) overriding system value "
                  "values (1,2,'run-2','2025-04-02','en',5,'success')")
        c.execute("insert into public.briefing_items (briefing_run_id, article_id, rank, topic, kind) values (1,3,1,'fuel','news')")
        c.execute("insert into public.app_settings (key, value) values ('APIFY_TOKEN','tok-synthetic-not-real'),('SENTIMENT_MARKET_REPORTS','exclude'),"
                  "('APIFY_TWITTER_MAX_TWEETS','50')")
        c.commit()


def build_sources(admin_url: str, root: Path) -> dict:
    """Create/overwrite both rehearsal source databases and their files. Returns the CLI arguments to use."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    da_url = _build_schema(admin_url, DA_DB, HERE / "da")
    sc_url = _build_schema(admin_url, SC_DB, HERE / "sc")
    seed_da(da_url, root)
    seed_sc(sc_url, root)
    return {"da_url": da_url, "sc_url": sc_url, "da_storage": root / "da-storage", "sc_verify_storage": root / "sc-verify"}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["build"])
    p.add_argument("--admin-url", required=True, help="any database on the PostgreSQL server that may create databases")
    p.add_argument("--root", type=Path, required=True)
    args = p.parse_args()
    out = build_sources(args.admin_url, args.root)
    (args.root / "resolutions.json").write_text(json.dumps(RESOLUTIONS, indent=2), encoding="utf-8")
    print(json.dumps({k: str(v) for k, v in out.items()}, indent=2))


if __name__ == "__main__":
    main()
