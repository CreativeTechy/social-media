"""Phase 02: migrating an *existing* analysis-baseline database forward.

A scratch database is created next to TEST_DATABASE_URL, migrated with only
the analysis lineage (0001..0074), filled with analysis data, then migrated
again with every migration - the shape a real data-analysis database takes on
its first start under the unified app. Runs in a subprocess so its own
connection pool never touches the session-wide one the other integration
tests share.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="Set TEST_DATABASE_URL to run integration tests")

BACKEND = Path(__file__).resolve().parents[2]

SCRIPT = r"""
import json, os, shutil, sys, tempfile
from pathlib import Path
import migrate, db

real_dir = migrate.MIGRATIONS_DIR
baseline_dir = Path(tempfile.mkdtemp())
for path in real_dir.iterdir():
    if path.suffix == ".sql" and int(path.name[:4]) <= 74:
        shutil.copy(path, baseline_dir / path.name)
migrate.MIGRATIONS_DIR = baseline_dir
first = migrate.run()
pid = db.fetch_one("insert into projects (name, mode) values ('Legacy', 'sentiment') returning id")["id"]
aid = db.fetch_one(
    "insert into articles (url, title, text, source_url, analysis_status, sentiment) "
    "values ('https://legacy.example/1', 'Legacy', 'Body', 'document://project-document/1', 'success', 'positive') returning id")["id"]
db.execute("insert into article_projects (article_id, project_id, manual_relevance_override) values (%s, %s, 'include')", (aid, pid))
db.execute("insert into pipeline_runs (id, project_id, status, stage) values ('legacy-run', %s, 'success', 'done')", (pid,))
db.execute("insert into article_analyses (run_id, article_id, sentiment) values ('legacy-run', %s, 'positive')", (aid,))
has_sources_before = db.fetch_one("select to_regclass('public.collection_runs') is not null as x")["x"]

migrate.MIGRATIONS_DIR = real_dir
second = migrate.run()
third = migrate.run()
out = {
    "first_last": first[-1] if first else None,
    "second": second,
    "third": third,
    "has_collection_before": has_sources_before,
    "origin": db.fetch_one("select first_seen_kind from article_origins where article_id = %s", (aid,)),
    "article": db.fetch_one("select analysis_status, sentiment from articles where id = %s", (aid,)),
    "link": db.fetch_one("select manual_relevance_override from article_projects where article_id = %s", (aid,)),
    "snapshot": db.fetch_all("select run_id, sentiment from article_analyses where article_id = %s", (aid,)),
    "perms": [r["key"] for r in db.fetch_all("select key from permissions where key like 'collection.%%' or key like 'sources.%%' order by key")],
    "operator_collection": [r["key"] for r in db.fetch_all(
        "select p.key from role_permissions rp join roles r on r.id = rp.role_id join permissions p on p.id = rp.permission_id "
        "where r.name = 'operator' and p.key like 'collection.%%' order by p.key")],
}
print("RESULT " + json.dumps(out, default=str))
"""


def _scratch_url(name):
    parts = urlsplit(TEST_DATABASE_URL)
    return urlunsplit(parts._replace(path="/" + name))


def test_analysis_baseline_database_migrates_forward():
    import psycopg

    name = "strata_unified_upgrade_test"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(f"drop database if exists {name} with (force)")
        conn.execute(f"create database {name}")
    try:
        env = {**os.environ, "DATABASE_URL": _scratch_url(name), "SCHEDULED_REPORTS_ENABLED": "false"}
        proc = subprocess.run([sys.executable, "-c", SCRIPT], cwd=BACKEND, env=env, capture_output=True,
                              text=True, timeout=600)
        assert proc.returncode == 0, proc.stderr[-4000:]
        line = next(l for l in proc.stdout.splitlines() if l.startswith("RESULT "))
        out = json.loads(line[len("RESULT "):])
    finally:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
            conn.execute(f"drop database if exists {name} with (force)")

    assert out["first_last"] == "0074_sentiment_point_of_view"
    assert out["has_collection_before"] is False
    # Every unified-repo migration (0075 onwards) applies on top of the analysis
    # lineage, in order, starting with the collection contract.
    assert out["second"][0] == "0075_collection_contract"
    assert out["second"] == sorted(out["second"])
    assert all(name >= "0075" for name in out["second"])
    assert out["third"] == []
    assert out["origin"] == {"first_seen_kind": "legacy"}
    assert out["article"] == {"analysis_status": "success", "sentiment": "positive"}
    assert out["link"] == {"manual_relevance_override": "include"}
    assert out["snapshot"] == [{"run_id": "legacy-run", "sentiment": "positive"}]
    assert out["perms"] == [
        "collection.run", "collection.stop", "collection.view",
        "sources.create", "sources.delete", "sources.update", "sources.view",
    ]
    assert out["operator_collection"] == ["collection.run", "collection.stop", "collection.view"]
