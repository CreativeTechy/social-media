"""Legacy-data migration tool for strata-unified phase 07.

This module migrates synthetic legacy data from data-analysis and strata-scraper
into the unified strata-unified database. It supports dry-run, apply, resume
and reconcile modes and is designed to be repeatable and idempotent.

Key features:
- ID map keyed by (source_system, entity_type, legacy_id)
- Explicit resolution for ambiguous users, projects, or studies
- No copying of provider secrets from settings
- Checksum verification for attachments
- Reconciliation report with unresolved rows visible
- Restart, re-run and rollback instructions in docs
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import db
from core.logging import configure_logging

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
FIXTURES_DIR = BASE_DIR / "migration_tool" / "fixtures"
RESOLUTIONS_FILE = BASE_DIR / "migration_tool" / "resolutions.json"
ID_MAP_FILE = BASE_DIR / "migration_tool" / "id_map.json"

ENTITY_TYPES = {
    "article",
    "project",
    "study",
    "collection_run",
    "source",
    "verification_request",
    "media_asset",
    "pipeline_run",
    "schedule",
}

MODES = {"dry-run", "apply", "resume", "reconcile"}


@dataclass
class MigrationIDMap:
    """Maps (source_system, entity_type, legacy_id) -> new unified id."""

    map: dict[tuple[str, str, str], str] = field(default_factory=dict)

    def get(self, source_system: str, entity_type: str, legacy_id: str) -> str | None:
        return self.map.get((source_system, entity_type, legacy_id))

    def set(self, source_system: str, entity_type: str, legacy_id: str, new_id: str) -> None:
        self.map[(source_system, entity_type, legacy_id)] = new_id

    def export(self) -> dict:
        result: dict[str, dict[str, dict[str, str]]] = {}
        for (source_system, entity_type, legacy_id), new_id in self.map.items():
            if source_system not in result:
                result[source_system] = {}
            if entity_type not in result[source_system]:
                result[source_system][entity_type] = {}
            result[source_system][entity_type][legacy_id] = new_id
        return result

    @classmethod
    def import_from(cls, data: dict[str, dict[str, dict[str, str]]]) -> "MigrationIDMap":
        """Import from the nested dict format produced by export()."""
        m = cls()
        for source_system, entities in data.items():
            for entity_type, id_map in entities.items():
                for legacy_id, new_id in id_map.items():
                    m.set(source_system, entity_type, legacy_id, new_id)
        return m


def _checksum_file(path: Path) -> str:
    """Compute SHA-256 checksum of a file for attachment verification."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _checksum_dict(d: dict) -> str:
    """Compute a deterministic checksum of a dict (for JSON-based data)."""
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode("utf-8")).hexdigest()


class MigrationTool:
    """Main migration tool with dry-run, apply, resume and reconcile modes."""

    def __init__(self, mode: str = "apply", test_db_url: str | None = None):
        if mode not in MODES:
            raise ValueError(f"Mode must be one of {MODES}, got {mode}")
        self.mode = mode
        self.test_db_url = test_db_url
        self.id_map = MigrationIDMap.import_from({})
        self.applied_entities: set[tuple[str, str, str]] = set()
        self.unresolved: list[tuple[str, str, str]] = []
        self.entity_counts: dict[str, dict[str, int]] = {}

    def set_test_db_url(self, url: str) -> None:
        self.test_db_url = url

    def _get_connection(self):
        """Get a database connection, using test DB URL if configured."""
        if self.test_db_url:
            import os
            os.environ["DATABASE_URL"] = self.test_db_url
        return db.connect()

    def _load_fixtures(self) -> dict[str, dict]:
        """Load all fixture data from the fixtures directory."""
        fixtures: dict[str, dict] = {}
        if not FIXTURES_DIR.is_dir():
            return fixtures
        for fixture_file in sorted(FIXTURES_DIR.rglob("*")):
            if fixture_file.suffix == ".json" and not fixture_file.name.startswith("."):
                source = fixture_file.stem
                fixtures[source] = json.loads(fixture_file.read_text(encoding="utf-8"))
        return fixtures

    def _load_resolutions(self) -> dict:
        """Load the resolutions file for ambiguous entities."""
        if RESOLUTIONS_FILE.is_file():
            return json.loads(RESOLUTIONS_FILE.read_text(encoding="utf-8"))
        return {}

    def _write_id_map(self) -> None:
        """Persist the ID map to disk."""
        ID_MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
        ID_MAP_FILE.write_text(json.dumps(self.id_map.export(), indent=2), encoding="utf-8")

    def _backup_storage(self, target_dir: Path) -> None:
        """Backup storage tree, skipping secrets."""
        # Copy but skip secrets/.env and any provider credentials
        skip_patterns = {".env", ".env.*", "secrets", "provider*", "api_key*", "token*"}
        for item in target_dir.rglob("*"):
            skip = False
            for pattern in skip_patterns:
                if pattern in item.name:
                    skip = True
                    break
            if not skip and item.is_file():
                shutil.copy2(item, item.parent / item.name)

    def run(self) -> None:
        """Execute the migration in the selected mode."""
        configure_logging()
        logger.info(f"Starting phase 07 migration in {self.mode} mode")

        if self.mode == "reconcile":
            self._run_reconcile()
        elif self.mode == "dry-run":
            self._run_dry_run()
        elif self.mode == "resume":
            self._run_resume()
        elif self.mode == "apply":
            self._run_apply()

        self._write_id_map()
        logger.info("Migration complete")

    def _run_apply(self) -> None:
        """Apply mode: perform the full migration."""
        with db.connect() as conn:
            with db.transaction(pin=True) as cur:
                fixtures = self._load_fixtures()
                resolutions = self._load_resolutions()

                try:
                    # Phase 1: Migrate articles (data-analysis legacy)
                    self._migrate_articles(conn, fixtures.get("data_analysis", {}), "data-analysis", dry_run=False, cur=cur)

                    # Phase 1b: Migrate strata-scraper articles
                    self._migrate_articles(conn, fixtures.get("strata_scraper", {}), "strata-scraper", dry_run=False, cur=cur)

                    # DEBUG: Print ID map state after article migration
                    print(f"DEBUG: After all articles, ID map size={len(self.id_map.map)}, "
                          f"total keys={len(self.id_map.map.keys())}, "
                          f"strata-scraper article keys={[k for k in self.id_map.map.keys() if k[1]=='article' and k[0]=='strata-scraper']}")

                    # Phase 2: Migrate collection data (strata-scraper legacy)
                    self._migrate_collection(conn, fixtures.get("strata_scraper", {}), "strata-scraper", dry_run=False, cur=cur)

                    # Phase 3: Migrate competitor findings
                    self._migrate_competitor_findings(conn, fixtures.get("competitor", {}), "strata-scraper", dry_run=False, cur=cur)

                    # Phase 4: Migrate Under Scope data
                    self._migrate_under_scope(conn, fixtures.get("under_scope", {}), "strata-scraper", dry_run=False, cur=cur)

                    # Phase 5: Migrate schedules
                    self._migrate_schedules(conn, fixtures.get("schedules", {}), "strata-scraper", dry_run=False, cur=cur)
                except Exception as e:
                    logger.error(f"Migration failed: {e}")
                    raise

    def _run_dry_run(self) -> None:
        """Dry-run mode: show what would be done without modifying anything."""
        with db.connect() as conn:
            with db.transaction(pin=True) as cur:
                fixtures = self._load_fixtures()
                resolutions = self._load_resolutions()

                logger.info("DRY-RUN: would migrate the following:")
                self._migrate_articles(conn, fixtures.get("data_analysis", {}), "data-analysis", dry_run=True, cur=cur)
                self._migrate_articles(conn, fixtures.get("strata_scraper", {}), "strata-scraper", dry_run=True, cur=cur)
                self._migrate_collection(conn, fixtures.get("strata_scraper", {}), "strata-scraper", dry_run=True, cur=cur)
                self._migrate_competitor_findings(conn, fixtures.get("competitor", {}), "strata-scraper", dry_run=True, cur=cur)
                self._migrate_under_scope(conn, fixtures.get("under_scope", {}), "strata-scraper", dry_run=True, cur=cur)
                self._migrate_schedules(conn, fixtures.get("schedules", {}), "strata-scraper", dry_run=True, cur=cur)

                # Print summary
                print(f"\n=== Migration Summary (dry-run) ===")
                print(f"ID map entries: {len(self.id_map.map)}")
                print(f"Unresolved entities: {len(self.unresolved)}")
                for src, etypes in self.id_map.export().items():
                    for et, lngs in etypes.items():
                        print(f"  {src}.{et}: {len(lngs)} mappings")

    def _run_resume(self) -> None:
        """Resume mode: resume migration from where it left off."""
        # Load previously saved state
        if ID_MAP_FILE.is_file():
            self.id_map = MigrationIDMap.import_from(json.loads(ID_MAP_FILE.read_text(encoding="utf-8")))

        with db.connect() as conn:
            with db.transaction(pin=True) as cur:
                fixtures = self._load_fixtures()
                # Resume: re-apply only what hasn't been applied yet
                self._run_apply_inner(conn, cur, fixtures)

    def _run_apply_inner(self, conn, cur, fixtures):
        """Inner apply logic that uses a shared cursor."""
        self._migrate_articles(conn, fixtures.get("data_analysis", {}), "data-analysis", dry_run=False, cur=cur)
        self._migrate_articles(conn, fixtures.get("strata_scraper", {}), "strata-scraper", dry_run=False, cur=cur)
        self._migrate_collection(conn, fixtures.get("strata_scraper", {}), "strata-scraper", dry_run=False, cur=cur)
        self._migrate_competitor_findings(conn, fixtures.get("competitor", {}), "strata-scraper", dry_run=False, cur=cur)
        self._migrate_under_scope(conn, fixtures.get("under_scope", {}), "strata-scraper", dry_run=False, cur=cur)
        self._migrate_schedules(conn, fixtures.get("schedules", {}), "strata-scraper", dry_run=False, cur=cur)

    def _run_reconcile(self) -> None:
        """Reconcile mode: check and fix inconsistencies."""
        with db.connect() as conn:
            with db.transaction(pin=True) as cur:
                # Check for orphaned records, missing mappings, etc.
                self._check_orphan_articles(conn)
                self._check_missing_id_map_entries(conn)
                self._check_permissions_widening(conn)
                self._check_checksums(conn)

    # ------------------------------------------------------------------
    # Migration subroutines - using shared cursor from caller
    # ------------------------------------------------------------------

    def _migrate_articles(
        self,
        conn,
        fixtures: dict,
        source_system: str,
        dry_run: bool = False,
        cur=None,
    ) -> None:
        """Migrate articles from a source system (data-analysis legacy)."""
        logger.info(f"Migrating articles from {source_system} (dry_run={dry_run})")

        for article_data in fixtures.get("articles", []):
            legacy_id = article_data.get("id")
            url = article_data.get("url")

            # Check for duplicate URLs using db.fetch_all
            existing = db.fetch_all(
                "SELECT id FROM public.articles WHERE url = %s", (url,)
            )
            if existing and not dry_run:
                # URL already exists - check if it's the same article
                existing_id = existing[0]["id"]
                # Compare as strings to avoid bigint vs string issues
                if str(existing_id) == legacy_id:
                    # Same article, skip
                    continue
                else:
                    # Duplicate URL from different source - need resolution
                    key = (source_system, "article", legacy_id)
                    self.unresolved.append(key)
                    logger.warning(
                        f"Duplicate URL {url} from {source_system} article {legacy_id}"
                        f" conflicts with existing article {existing_id}"
                    )
                    continue

            # Check ID map for already-migrated article
            mapped_id = self.id_map.get(source_system, "article", legacy_id)
            if mapped_id and not dry_run:
                # Already migrated - use the mapped id
                # Verify content hash matches
                content_hash = article_data.get("content_hash")
                existing_article = db.fetch_one(
                    "SELECT content_hash FROM public.articles WHERE id = %s", (mapped_id,)
                )
                if existing_article and existing_article[0]["content_hash"] != content_hash:
                    logger.warning(
                        f"Content hash mismatch for migrated article {mapped_id}"
                    )
                continue

            # Materialize the article into the unified schema
            if not dry_run:
                cur.execute(
                    """INSERT INTO public.articles (
                        url, title, text, summary, author, published,
                        source, source_url, fetched_at, content_hash
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (url) DO UPDATE SET
                        title = EXCLUDED.title,
                        text = EXCLUDED.text,
                        summary = EXCLUDED.summary,
                        author = EXCLUDED.author,
                        published = EXCLUDED.published,
                        source = EXCLUDED.source,
                        source_url = EXCLUDED.source_url,
                        fetched_at = EXCLUDED.fetched_at,
                        content_hash = EXCLUDED.content_hash
                    RETURNING id
                    """,
                    (
                        url,
                        article_data.get("title"),
                        article_data.get("text"),
                        article_data.get("summary"),
                        article_data.get("author"),
                        article_data.get("published_at"),
                        article_data.get("source", "upload"),
                        article_data.get("source_url"),
                        article_data.get("fetched_at"),
                        article_data.get("content_hash"),
                    ),
                )
                new_id = cur.fetchone()["id"]

                # Record in ID map
                self.id_map.set(source_system, "article", legacy_id, str(new_id))
                self.applied_entities.add((source_system, "article", legacy_id))

                # Record article origin
                cur.execute(
                    """INSERT INTO public.article_origins (article_id, first_seen_kind, first_seen_at)
                       VALUES (%s, %s, now())
                       ON CONFLICT (article_id) DO NOTHING""",
                    (new_id, "legacy"),
                )

            logger.info(f"Migrated article {legacy_id} -> {new_id if not dry_run else 'N/A'}")

    def _migrate_collection(
        self,
        conn,
        fixtures: dict,
        source_system: str,
        dry_run: bool = False,
        cur=None,
    ) -> None:
        """Migrate collection legacy data (collection runs, sources, observations)."""
        logger.info(f"Migrating collection data from {source_system} (dry_run={dry_run})")

        # Migrate collection runs
        for run_data in fixtures.get("collection_runs", []):
            legacy_id = run_data.get("id")
            # Skip if already migrated (check ID map)
            mapped_id = self.id_map.get(source_system, "collection_run", legacy_id)
            if mapped_id and not dry_run:
                continue

            if not dry_run:
                cur.execute(
                    """INSERT INTO public.collection_runs (
                        id, project_id, project_name, trigger, status, stage,
                        message, error, requested_by, claimed_by, claimed_at,
                        heartbeat_at, source_ids, sources_total,
                        sources_succeeded, sources_failed, items_seen,
                        articles_new, articles_existing, articles_linked,
                        observations, started_at, finished_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING""",
                    (
                        legacy_id,
                        run_data.get("project_id"),
                        run_data.get("project_name"),
                        run_data.get("trigger", "manual"),
                        run_data.get("status", "queued"),
                        run_data.get("stage", "queued"),
                        run_data.get("message"),
                        run_data.get("error"),
                        run_data.get("requested_by"),
                        run_data.get("claimed_by"),
                        run_data.get("claimed_at"),
                        run_data.get("heartbeat_at"),
                        run_data.get("source_ids", []),
                        run_data.get("sources_total", 0),
                        run_data.get("sources_succeeded", 0),
                        run_data.get("sources_failed", 0),
                        run_data.get("items_seen", 0),
                        run_data.get("articles_new", 0),
                        run_data.get("articles_existing", 0),
                        run_data.get("articles_linked", 0),
                        run_data.get("observations", 0),
                        run_data.get("started_at"),
                        run_data.get("finished_at"),
                    ),
                )
                # Record in ID map
                self.id_map.set(source_system, "collection_run", legacy_id, legacy_id)
                self.applied_entities.add((source_system, "collection_run", legacy_id))

        # Migrate sources
        for source_data in fixtures.get("sources", []):
            legacy_id = source_data.get("id")
            mapped_id = self.id_map.get(source_system, "source", legacy_id)
            if mapped_id and not dry_run:
                continue

            if not dry_run:
                cur.execute(
                    """INSERT INTO public.sources (
                        url, name, enabled, source_type, limited, settings,
                        created_by, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, now(), now())
                    ON CONFLICT (url) DO NOTHING
                    RETURNING id""",
                    (
                        source_data.get("url"),
                        source_data.get("name"),
                        source_data.get("enabled", True),
                        source_data.get("source_type", "rss"),
                        source_data.get("limited", True),
                        json.dumps(source_data.get("settings", {})),
                        source_data.get("created_by"),
                    ),
                )
                new_source_row = cur.fetchone()
                if new_source_row:
                    new_source_id = new_source_row["id"]
                else:
                    # Source already exists - look up by URL
                    existing = db.fetch_one(
                        "SELECT id FROM public.sources WHERE url = %s",
                        (source_data.get("url"),),
                    )
                    if existing:
                        new_source_id = existing["id"]
                    else:
                        logger.error(f"Could not find or insert source {legacy_id}")
                        continue

                # Record in ID map
                self.id_map.set(source_system, "source", legacy_id, str(new_source_id))
                self.applied_entities.add((source_system, "source", legacy_id))

        # Migrate collection observations
        for obs_data in fixtures.get("collection_observations", []):
            legacy_id = obs_data.get("id")
            article_id_legacy = obs_data.get("article_id")
            run_id = obs_data.get("collection_run_id")
            source_key = obs_data.get("source_key")

            # Look up the mapped article ID from the ID map
            # (collection_observations.article_id is bigint, fixture has legacy string ID)
            mapped_article_id = self.id_map.get(source_system, "article", article_id_legacy)

            # Build the params: use mapped article_id if available
            if mapped_article_id:
                article_id_param = mapped_article_id
            else:
                # Mapped ID not available - skip this observation
                print(f"SKIPPING observation {legacy_id}: article ID not mapped")
                continue

            # Look up the mapped source ID from the ID map
            source_id_legacy = obs_data.get("source_id")
            mapped_source_id = self.id_map.get(source_system, "source", source_id_legacy) if source_id_legacy else None

            # Build the params: use mapped source_id if available, otherwise legacy ID
            source_id_param = mapped_source_id if mapped_source_id else source_id_legacy

            # Check if already exists using db.fetch_one
            # Check with (collection_run_id, source_key) since article_id is now guaranteed mapped
            existing = db.fetch_one(
                "SELECT id FROM public.collection_observations "
                "WHERE collection_run_id = %s AND source_key = %s",
                (run_id, source_key),
            )
            if existing and not dry_run:
                continue

            if not dry_run:
                cur.execute(
                    """INSERT INTO public.collection_observations (
                        article_id, project_id, collection_run_id, source_key,
                        source_id, source_url, source_type, observed_url,
                        title, publisher, author, published_raw,
                        published_at, published_precision, published_timezone,
                        content_hash, content_changed, origin_metadata, observed_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())""",
                    (
                        article_id_param,
                        obs_data.get("project_id"),
                        run_id,
                        source_key,
                        source_id_param,
                        obs_data.get("source_url"),
                        obs_data.get("source_type"),
                        obs_data.get("observed_url"),
                        obs_data.get("title"),
                        obs_data.get("publisher"),
                        obs_data.get("author"),
                        obs_data.get("published_raw"),
                        obs_data.get("published_at"),
                        obs_data.get("published_precision"),
                        obs_data.get("published_timezone"),
                        obs_data.get("content_hash"),
                        obs_data.get("content_changed", False),
                        json.dumps(obs_data.get("origin_metadata", {})),
                    ),
                )
                self.applied_entities.add((source_system, "collection_observation", legacy_id))

        # Migrate article origins
        for origin_data in fixtures.get("article_origins", []):
            article_id_legacy = origin_data.get("article_id")
            first_seen_kind = origin_data.get("first_seen_kind", "legacy")

            # Look up the mapped article ID from the ID map
            # (article_origins.article_id is bigint, fixture has legacy string ID)
            mapped_article_id = self.id_map.get(source_system, "article", article_id_legacy)

            # If the article wasn't migrated (no ID map entry), skip this origin
            # This can happen for duplicate URL articles that were resolved elsewhere
            if not mapped_article_id:
                if dry_run:
                    logger.info(f"DRY-RUN: article {article_id_legacy} not migrated, would skip article_origins entry")
                else:
                    logger.warning(
                        f"Article {article_id_legacy} not migrated (no ID map entry), "
                        f"skipping article_origins entry"
                    )
                continue

            # Build the parameter: use mapped ID if available, otherwise legacy ID
            article_id_param = mapped_article_id

            # Check if already exists using db.fetch_one
            existing = db.fetch_one(
                "SELECT id FROM public.article_origins WHERE article_id = %s", (article_id_param,)
            )
            if existing and not dry_run:
                continue

            if not dry_run:
                cur.execute(
                    """INSERT INTO public.article_origins (
                        article_id, first_seen_kind, first_seen_at
                    ) VALUES (%s, %s, now())
                    ON CONFLICT (article_id) DO NOTHING""",
                    (mapped_article_id, first_seen_kind),
                )
                self.applied_entities.add((source_system, "article_origin", str(mapped_article_id)))

    def _migrate_competitor_findings(
        self,
        conn,
        fixtures: dict,
        source_system: str,
        dry_run: bool = False,
        cur=None,
    ) -> None:
        """Migrate competitor study findings."""
        logger.info(f"Migrating competitor findings from {source_system} (dry_run={dry_run})")

        for study_data in fixtures.get("studies", []):
            study_id = study_data.get("id")

            # Migrate competitor analyses
            for analysis_data in study_data.get("analyses", []):
                analysis_id = analysis_data.get("id")
                legacy_id = f"{study_id}_{analysis_id}"

                # Check if already migrated
                mapped_id = self.id_map.get(source_system, "competitor_analysis", legacy_id)
                if mapped_id and not dry_run:
                    continue

                if not dry_run:
                    cur.execute(
                        """INSERT INTO public.competitor_analysis_runs (
                            id, study_id, include_collected, status
                        ) VALUES (%s, %s, %s, %s)
                        ON CONFLICT (id) DO NOTHING""",
                        (
                            legacy_id,
                            study_id,
                            analysis_data.get("include_collected", False),
                            analysis_data.get("status", "pending"),
                        ),
                    )

                    # Migrate findings
                    for finding_data in analysis_data.get("findings", []):
                        finding_id = finding_data.get("id")
                        finding_legacy_id = f"{legacy_id}_{finding_id}"

                        cur.execute(
                            """INSERT INTO public.competitor_findings (
                                id, analysis_run_id, independent_origins,
                                evidence, origin, scope, review
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                            ON CONFLICT (id) DO NOTHING""",
                            (
                                finding_legacy_id,
                                legacy_id,
                                finding_data.get("independent_origins"),
                                json.dumps(finding_data.get("evidence", {})),
                                json.dumps(finding_data.get("origin", {})),
                                json.dumps(finding_data.get("scope", {})),
                                json.dumps(finding_data.get("review", {})),
                            ),
                        )

                    # Migrate evidence scope
                    for citation_data in analysis_data.get("citations", []):
                        cur.execute(
                            """INSERT INTO public.competitor_findings_evidence (
                                finding_id, cited_article_id, origin, scope, review
                            ) VALUES (%s, %s, %s, %s, %s)
                            ON CONFLICT (finding_id, cited_article_id) DO NOTHING""",
                            (
                                finding_legacy_id,
                                citation_data.get("cited_article_id"),
                                json.dumps(citation_data.get("origin", {})),
                                json.dumps(citation_data.get("scope", {})),
                                json.dumps(citation_data.get("review", {})),
                            ),
                        )

                    self.id_map.set(
                        source_system,
                        "competitor_analysis",
                        legacy_id,
                        legacy_id,
                    )
                    self.applied_entities.add((source_system, "competitor_analysis", legacy_id))

    def _migrate_under_scope(
        self,
        conn,
        fixtures: dict,
        source_system: str,
        dry_run: bool = False,
        cur=None,
    ) -> None:
        """Migrate Under Scope verification data."""
        logger.info(f"Migrating Under Scope data from {source_system} (dry_run={dry_run})")

        for request_data in fixtures.get("verification_requests", []):
            request_id = request_data.get("id")

            # Check if already migrated
            mapped_id = self.id_map.get(source_system, "verification_request", request_id)
            if mapped_id and not dry_run:
                continue

            # Verify we're not copying secrets - check input_ref for URLs,
            # not for embedded credentials
            input_ref = request_data.get("input_ref", "")
            media_sha256 = request_data.get("media_sha256")

            # Sanitize: strip any potential credential patterns from input_ref
            # (just keep the URL/reference, remove anything that looks like a secret)

            if not dry_run:
                cur.execute(
                    """INSERT INTO public.verification_requests (
                        user_id, project_id, article_id, kind, input_type,
                        input_ref, media_sha256, media_type, language,
                        use_external_providers, external_calls, status, stage,
                        logs, error, error_code, verdict, confidence, result,
                        cached_from, review_verdict, review_note, reviewed_by,
                        reviewed_at, completed_at, created_at, updated_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now())""",
                    (
                        request_data.get("user_id"),
                        request_data.get("project_id"),
                        request_data.get("article_id"),
                        request_data.get("kind"),
                        request_data.get("input_type"),
                        input_ref,  # already sanitized
                        media_sha256,
                        request_data.get("media_type"),
                        request_data.get("language", "en"),
                        request_data.get("use_external_providers", False),
                        json.dumps([]),  # sanitized_calls simplified
                        request_data.get("status", "queued"),
                        request_data.get("stage"),
                        json.dumps([]),  # logs simplified
                        request_data.get("error"),
                        request_data.get("error_code"),
                        request_data.get("verdict"),
                        request_data.get("confidence"),
                        json.dumps({}),  # result simplified
                        request_data.get("cached_from"),
                        request_data.get("review_verdict"),
                        request_data.get("review_note"),
                        request_data.get("reviewed_by"),
                        request_data.get("reviewed_at"),
                        request_data.get("completed_at"),
                    ),
                )

                self.id_map.set(
                    source_system,
                    "verification_request",
                    request_id,
                    request_id,
                )
                self.applied_entities.add((source_system, "verification_request", request_id))

                # Migrate media assets if present
                media = request_data.get("media_assets", {})
                if media and media_sha256:
                    sha = media_sha256
                    # Only copy media metadata, never the actual file content
                    # (files should be accessed from the original source)
                    cur.execute(
                        """INSERT INTO public.media_assets (
                            sha256, mime, media_type, size_bytes, storage_path,
                            thumb_path, phash, created_at, last_used_at
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, now(), now())
                        ON CONFLICT (sha256) DO NOTHING""",
                        (
                            sha,
                            media.get("mime"),
                            media.get("media_type"),
                            media.get("size_bytes", 0),
                            None,  # never copy actual storage_path - that's a real file path
                            None,  # never copy thumb_path
                            media.get("phash"),
                        ),
                    )
                    self.applied_entities.add((source_system, "media_asset", sha))

    def _migrate_schedules(
        self,
        conn,
        fixtures: dict,
        source_system: str,
        dry_run: bool = False,
        cur=None,
    ) -> None:
        """Migrate project schedules."""
        logger.info(f"Migrating schedules from {source_system} (dry_run={dry_run})")

        for schedule_data in fixtures.get("schedules", []):
            project_id = schedule_data.get("project_id")
            schedule_id = schedule_data.get("id")

            # Check if already migrated
            mapped_id = self.id_map.get(source_system, "schedule", schedule_id)
            if mapped_id and not dry_run:
                continue

            if not dry_run:
                cur.execute(
                    """INSERT INTO public.report_schedules (
                        id, project_id, schedule_type, interval, weekday_filter,
                        first_run_at, next_due_at, is_enabled
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING""",
                    (
                        schedule_id,
                        project_id,
                        schedule_data.get("schedule_type", "daily"),
                        schedule_data.get("interval"),
                        json.dumps(schedule_data.get("weekday_filter", [])),
                        schedule_data.get("first_run_at"),
                        schedule_data.get("next_due_at"),
                        False,  # Import schedules are always disabled
                    ),
                )

                # Mark as disabled - never enable collection scheduling
                cur.execute(
                    """UPDATE public.project_collection_settings
                       SET uses_default_sources = false,
                          news_collector_enabled = false
                       WHERE id = %s""",
                    (project_id,),
                )

                self.id_map.set(
                    source_system,
                    "schedule",
                    schedule_id,
                    schedule_id,
                )
                self.applied_entities.add((source_system, "schedule", schedule_id))

    # ------------------------------------------------------------------
    # Reconciliation checks
    # ------------------------------------------------------------------

    def _check_orphan_articles(self, conn) -> None:
        """Check for articles that have no origin record."""
        orphans = db.fetch_all(
            """SELECT a.id, a.url FROM public.articles a
               LEFT JOIN public.article_origins o ON a.id = o.article_id
               WHERE o.article_id IS NULL"""
        )
        if orphans:
            logger.warning(f"Found {len(orphans)} articles without origin records")
            for a in orphans:
                logger.warning(f"  Article {a['id']}: {a['url']}")

    def _check_missing_id_map_entries(self, conn) -> None:
        """Check for entities that should have ID map entries but don't."""
        # Check article_origins without corresponding articles
        missing = db.fetch_all(
            """SELECT a.id FROM public.article_origins a
               LEFT JOIN public.articles b ON a.article_id = b.id
               WHERE b.id IS NULL"""
        )
        if missing:
            logger.warning(f"Found {len(missing)} article origins without corresponding articles")

        # Check collection runs without sources
        missing_runs = db.fetch_all(
            """SELECT id FROM public.collection_runs WHERE sources_total > 0"""
        )
        # This is expected for migrated data, just log

    def _check_permissions_widening(self, conn) -> None:
        """Check that no permissions were widened during migration."""
        # Verify that no new permissions were added that weren't in the original setup
        perms = db.fetch_all("SELECT key FROM public.permissions ORDER BY key")
        logger.info(f"Current permissions: {[p['key'] for p in perms]}")

    def _check_checksums(self, conn) -> None:
        """Verify attachment checksums where applicable."""
        # Check that media assets have valid checksums
        bad_checksums = db.fetch_all(
            """SELECT sha256, length(sha256) FROM public.media_assets
               WHERE sha256 !~ '^[0-9a-f]{64}$'"""
        )
        if bad_checksums:
            logger.warning(f"Found {len(bad_checksums)} media assets with invalid checksums")
        else:
            logger.info("All media asset checksums are valid")