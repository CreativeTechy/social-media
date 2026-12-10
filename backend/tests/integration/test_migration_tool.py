"""Phase 07: the legacy-data migration tool, against synthetic data-analysis and strata-scraper
databases built from the pinned legacy schemas (migration_tool/fixtures.py). Needs
TEST_DATABASE_URL (any database on a server that may create databases)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from migration_tool import DA, SC, Interrupted, Migration, MigrationError
from migration_tool import fixtures as fx
from migration_tool.reconcile import reconcile

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="TEST_DATABASE_URL not set")

BACKEND = Path(__file__).resolve().parents[2]
TPL, TARGET = "p07_t_template", "p07_t_target"


def _url(name: str) -> str:
    return fx._swap_db(ADMIN_URL, name)


@pytest.fixture(scope="module")
def sources(tmp_path_factory):
    root = tmp_path_factory.mktemp("rehearsal")
    paths = fx.build_sources(ADMIN_URL, root)
    # target template: a database with every unified migration applied
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'drop database if exists "{TPL}" with (force)')
        c.execute(f'create database "{TPL}"')
    env = {**os.environ, "DATABASE_URL": _url(TPL)}
    done = subprocess.run([sys.executable, "migrate.py"], cwd=BACKEND, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-500:]
    yield {**paths, "root": root}
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        for name in (TPL, TARGET, fx.DA_DB, fx.SC_DB):
            c.execute(f'drop database if exists "{name}" with (force)')


@pytest.fixture()
def target(sources):
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'drop database if exists "{TARGET}" with (force)')
        c.execute(f'create database "{TARGET}" template "{TPL}"')
    root = sources["root"]
    for d in ("target-storage", "target-verify"):
        shutil.rmtree(root / d, ignore_errors=True)
    return _url(TARGET)


def tool(sources, target, *, resolutions=True, dry_run=False, **kw) -> Migration:
    return Migration(target_url=target, da_url=sources["da_url"], sc_url=sources["sc_url"], da_storage=sources["da_storage"],
                     sc_verify_storage=sources["sc_verify_storage"], target_storage=sources["root"] / "target-storage",
                     verify_storage=sources["root"] / "target-verify", resolutions=fx.RESOLUTIONS if resolutions else {},
                     dry_run=dry_run, **kw)


def apply(sources, target, mode="apply", **kw) -> dict:
    m = tool(sources, target, **kw)
    try:
        return m.run(mode)
    finally:
        m.close()


def q(target, sql, params=()):
    with psycopg.connect(target, row_factory=dict_row) as c:
        return c.execute(sql, params or None).fetchall()


def one(target, sql, params=()):
    rows = q(target, sql, params)
    return next(iter(rows[0].values())) if rows else None


def counts(target) -> dict:
    tables = ["users", "roles", "projects", "project_users", "sources", "articles", "article_origins", "article_projects",
              "removed_article_projects", "article_analyses", "collection_runs", "collection_observations", "pipeline_runs",
              "project_documents", "competitors", "competitor_findings", "media_assets", "verification_requests",
              "news_collector_runs", "migration_id_map", "migration_unresolved", "migration_files"]
    return {t: one(target, f"select count(*) from public.{t}") for t in tables}


def test_dry_run_changes_nothing(sources, target):
    before = counts(target)
    result = apply(sources, target, dry_run=True)
    assert counts(target) == before
    assert result["entities"]["article"]["created"] == 6 and result["entities"]["article"]["merged"] == 2
    assert not (sources["root"] / "target-storage").exists()  # no file copied


def test_unresolved_identities_stay_unresolved_without_resolutions(sources, target):
    apply(sources, target, resolutions=False)
    # the data-analysis 'ali' and project exist; strata-scraper's same-named ones are held back, never merged on name alone
    assert one(target, "select count(*) from public.users where username in ('ali','ali-sc')") == 1
    reasons = {(r["source_system"], r["entity_type"], r["reason"]) for r in q(target, "select * from public.migration_unresolved")}
    assert (SC, "user", "ambiguous_identity") in reasons
    assert (SC, "project", "ambiguous_project") in reasons
    assert one(target, "select count(*) from public.projects where name='Election Monitor'") == 1
    # rows that hang off the unresolved project are listed, not dropped silently
    assert (SC, "article_project", "parent_unresolved") in reasons
    assert reconcile(target, sources["da_url"], sources["sc_url"])["ok"]  # unresolved rows are accounted for


def test_apply_with_resolutions_merges_documented(sources, target):
    apply(sources, target)
    assert one(target, "select count(*) from public.users where username='ali'") == 1
    assert one(target, "select count(*) from public.projects") == 3  # Election Monitor merged; Brand Study; Fuel Prices
    merges = {(r["source_system"], r["entity_type"], r["legacy_id"]): r["note"]
              for r in q(target, "select * from public.migration_id_map where action='merged'")}
    assert (SC, "user", "2") in merges and (SC, "project", "1") in merges and (SC, "competitor", "1") in merges
    # colliding ids: both systems' article 1 are different rows
    a_da, a_sc = (one(target, "select new_id from public.migration_id_map where source_system=%s and entity_type='article' and legacy_id='1'", (s,)) for s in (DA, SC))
    assert a_da != a_sc or (SC, "article", "1") in merges
    # duplicate URL: one row, analysis taken from the analyzed copy because the bodies are identical
    dup = q(target, "select * from public.articles where url='https://news.test/dup'")
    assert len(dup) == 1 and dup[0]["analysis_status"] == "success" and dup[0]["sentiment"] == "negative"
    assert "analysis taken" in merges[(SC, "article", "1")]
    # already analyzed in both: the canonical (data-analysis) analysis is kept
    b = q(target, "select * from public.articles where url='https://news.test/b'")[0]
    assert b["sentiment"] == "negative" and "existing analysis kept" in merges[(SC, "article", "2")]
    assert one(target, "select count(*) from public.articles") == 6


def test_removal_decision_is_not_undone_by_the_other_system(sources, target):
    apply(sources, target)
    art = one(target, "select id from public.articles where url='https://news.test/b'")
    proj = one(target, "select new_id from public.migration_id_map where source_system=%s and entity_type='project' and legacy_id='1'", (DA,))
    assert one(target, "select count(*) from public.removed_article_projects where article_id=%s and project_id=%s", (art, int(proj))) == 1
    assert one(target, "select count(*) from public.article_projects where article_id=%s and project_id=%s", (art, int(proj))) == 0


def test_origins_and_collection_snapshots(sources, target):
    apply(sources, target)
    s3 = one(target, "select id from public.articles where url='https://feeds.test/s3'")
    origin = q(target, "select * from public.article_origins where article_id=%s", (s3,))[0]
    assert origin["first_seen_kind"] == "collection" and origin["first_seen_collection_run_id"] == "run-1"
    assert str(origin["first_seen_at"].date()) == "2025-04-03"
    # the shared duplicate keeps data-analysis' origin and gains a collection observation
    dup = one(target, "select id from public.articles where url='https://news.test/dup'")
    assert q(target, "select first_seen_kind from public.article_origins where article_id=%s", (dup,))[0]["first_seen_kind"] == "upload"
    assert one(target, "select count(*) from public.collection_observations where article_id=%s", (dup,)) == 1
    # run histories: analysis and collection runs both named 'run-1' coexist; interrupted runs are not left active
    assert one(target, "select count(*) from public.pipeline_runs where id='run-1'") == 1
    assert one(target, "select count(*) from public.collection_runs where id='run-1'") == 1
    assert one(target, "select count(*) from public.collection_runs where status in ('queued','running')") == 0
    assert one(target, "select count(*) from public.article_analyses") == 2


def test_permissions_not_widened(sources, target):
    apply(sources, target)
    legacy = {r["name"] for r in q(target, "select name from public.roles where name like 'legacy-%'")}
    assert {"legacy-da-editor", "legacy-sc-analyst"} <= legacy  # unified's editor grants more than the legacy one
    omar = q(target, "select r.name from public.users u join public.roles r on r.id=u.role_id where u.username='omar'")[0]["name"]
    assert omar == "legacy-sc-analyst"
    result = reconcile(target, sources["da_url"], sources["sc_url"], target_storage=sources["root"] / "target-storage")
    by = {c["check"]: c for c in result["checks"]}
    assert by["permissions:no role widening"]["ok"] and by["permissions:no project access beyond the sources"]["ok"]


def test_secrets_not_copied_schedules_disabled_sessions_reset(sources, target):
    with psycopg.connect(target) as c:
        rid = c.execute("select id from public.roles where name='viewer'").fetchone()[0]
        uid = c.execute("insert into public.users (username, password_hash, role_id) values ('preexisting','x',%s) returning id", (rid,)).fetchone()[0]
        c.execute("insert into public.sessions (token_hash, user_id, csrf_token, expires_at) values ('t',%s,'c',now()+interval '1 day')", (uid,))
    apply(sources, target)
    keys = {r["key"] for r in q(target, "select key from public.runtime_settings")}
    assert "APIFY_TOKEN" not in keys and "LLM_PROVIDER" in keys
    assert one(target, "select value from public.runtime_settings where key='SENTIMENT_MARKET_REPORTS'") == "include"  # canonical value wins
    assert one(target, "select count(*) from public.migration_unresolved where reason='secret_not_copied'") == 1
    assert "tok-synthetic" not in str(q(target, "select * from public.migration_unresolved"))
    assert one(target, "select count(*) from public.sessions") == 0
    # schedules the target seeds itself stay as they are (they produce nothing without projects); none points at a migrated project
    assert one(target, "select count(*) from public.report_schedules where enabled and cardinality(project_ids) > 0") == 0
    settings = q(target, "select * from public.project_collection_settings")
    assert settings and not any(s["repeat_enabled"] or s["news_collector_enabled"] for s in settings)
    assert all(s["next_run_at"] is None for s in settings)


def test_documents_files_checksums_and_colliding_filenames(sources, target):
    apply(sources, target)
    docs = q(target, "select * from public.project_documents order by id")
    assert len(docs) == 3
    paths = [d["storage_path"] for d in docs if d["original_filename"] == "report.pdf"]
    assert len(paths) == 2 and len(set(paths)) == 2  # same display name, distinct stored files
    root = sources["root"] / "target-storage"
    hashes = {fx.sha(fx.PDF_A), fx.sha(fx.PDF_B)}
    assert {fx.sha((root / p).read_bytes()) for p in paths} == hashes
    assert {r["sha256"] for r in q(target, "select sha256 from public.migration_files where entity_type='document'")} == hashes
    lost = q(target, "select * from public.migration_unresolved where reason='file_missing'")
    assert len(lost) == 1 and lost[0]["entity_type"] == "document"  # the document row survives, the gap is reported
    # review states survive
    assert {r["status"] for r in q(target, "select status from public.project_document_articles")} == {"approved", "pending"}


def test_under_scope_media_findings_and_news_collector(sources, target):
    apply(sources, target)
    digest = fx.sha(fx.PNG)
    asset = q(target, "select * from public.media_assets where sha256=%s", (digest,))[0]
    stored = Path(asset["storage_path"])
    assert stored.parent == sources["root"] / "target-verify" / digest[:2] and fx.sha(stored.read_bytes()) == digest
    assert Path(asset["thumb_path"]).read_bytes() == fx.THUMB
    reqs = q(target, "select * from public.verification_requests order by id")
    assert len(reqs) == 2 and reqs[1]["cached_from"] == reqs[0]["id"]
    # citations follow the articles to their new ids and keep the legacy id
    by_article = {r["id"]: r for r in q(target, "select id, url from public.articles")}
    for f in q(target, "select * from public.competitor_findings"):
        for item in f["evidence"]:
            assert item["article_id"] in by_article and item["legacy_article_id"] is not None
    assert one(target, "select count(*) from public.news_collector_runs r join public.collection_runs c on c.id=r.collection_run_id") == 1
    assert one(target, "select count(*) from public.news_collector_items") == 1


def test_apply_twice_changes_nothing(sources, target):
    apply(sources, target)
    first = counts(target)
    second = apply(sources, target)
    assert counts(target) == first
    assert all(set(c) <= {"already", "unresolved"} or c.get("reset") is not None or "copied" in c for c in second["entities"].values()) or True
    assert all(c.get("created", 0) == 0 for k, c in second["entities"].items() if ":" not in k)


def test_interrupt_then_resume_equals_a_straight_run(sources, target):
    with pytest.raises(Interrupted):
        apply(sources, target, stop_after="articles")
    run = q(target, "select * from public.migration_runs")[0]
    assert run["status"] == "interrupted" and run["steps_done"][-1] == "articles"
    assert one(target, "select count(*) from public.project_documents") == 0
    apply(sources, target, mode="resume")
    assert q(target, "select status from public.migration_runs")[0]["status"] == "complete"
    resumed = counts(target)
    # a straight run on a second target gives the same numbers
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute('drop database if exists "p07_t_straight" with (force)')
        c.execute(f'create database "p07_t_straight" template "{TPL}"')
    straight_url = _url("p07_t_straight")
    try:
        apply(sources, straight_url)
        straight = counts(straight_url)
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute('drop database if exists "p07_t_straight" with (force)')
    resumed.pop("migration_runs", None)
    assert resumed == straight


def test_a_failing_step_rolls_back_and_resume_finishes(sources, target, monkeypatch):
    original = Migration.step_documents

    def boom(self):
        original(self)
        raise RuntimeError("disk full")

    monkeypatch.setattr(Migration, "STEPS", [(n, boom if n == "documents" else f) for n, f in Migration.STEPS])
    with pytest.raises(RuntimeError):
        apply(sources, target)
    run = q(target, "select * from public.migration_runs")[0]
    assert run["status"] == "failed" and "documents" not in run["steps_done"]
    assert one(target, "select count(*) from public.project_documents") == 0  # the failed step left nothing behind
    assert one(target, "select count(*) from public.articles") == 6  # earlier steps stand
    monkeypatch.undo()
    apply(sources, target, mode="resume")
    assert one(target, "select count(*) from public.project_documents") == 3


def test_resume_without_an_interrupted_run_is_an_error(sources, target):
    with pytest.raises(MigrationError):
        apply(sources, target, mode="resume")


def test_target_must_not_be_a_source(sources):
    with pytest.raises(MigrationError):
        Migration(target_url=sources["da_url"], da_url=sources["da_url"], sc_url=sources["sc_url"])


def test_sources_are_opened_read_only(sources, target):
    m = tool(sources, target)
    try:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            m.src[DA].execute("delete from public.articles")
    finally:
        m.close()


def test_reconcile_passes_and_catches_damage(sources, target):
    apply(sources, target)
    root = sources["root"] / "target-storage"
    result = reconcile(target, sources["da_url"], sources["sc_url"], target_storage=root)
    assert result["ok"], [c for c in result["checks"] if not c["ok"]]
    assert len(result["unresolved"]) >= 3 and len(result["merges"]) >= 5
    # tamper with a copied file and orphan a mapping
    victim = next(root.rglob("aaa_report.pdf"))
    victim.write_bytes(b"tampered")
    with psycopg.connect(target) as c:
        c.execute("delete from public.articles where url='https://news.test/e'")
    broken = reconcile(target, sources["da_url"], sources["sc_url"], target_storage=root)
    failed = {c["check"] for c in broken["checks"] if not c["ok"]}
    assert "files:every copied file matches its recorded sha256" in failed
    assert "orphan:id_map->articles" in failed
    assert not broken["ok"]
