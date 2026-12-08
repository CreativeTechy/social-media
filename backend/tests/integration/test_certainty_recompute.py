"""Real-Postgres coverage for compute_project_certainty()'s per-project lock -
see README.md for setup. Skipped entirely unless TEST_DATABASE_URL is set.

A run ending, each Sources-tab trust change and the manual endpoint can all
start a recompute for the same project at once. Each one deletes the
project's labels and inserts a fresh set, so without serialization the later
one collides on the primary key and rolls back.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)


def _project_with_articles(db, count):
    from services.articles.analysis_defaults import DEFAULT_ENRICHMENT
    from services.articles.store import save_articles

    project_id = int(db.fetch_one(
        "insert into projects (name, mode) values ('certainty', 'sentiment') returning id",
    )["id"])
    save_articles(
        [
            {**DEFAULT_ENRICHMENT, "url": f"https://outlet{i}.example/a", "title": f"Article {i}",
             "text": f"Body {i}", "analysis_status": "success"}
            for i in range(count)
        ],
        project_id=project_id,
    )
    return project_id


def test_overlapping_recomputes_both_succeed(clean_db):
    from services.articles import certainty

    clean_db.execute("truncate table article_certainty")
    project_id = _project_with_articles(clean_db, 30)

    barrier = threading.Barrier(4)
    results, errors = [], []

    def recompute():
        barrier.wait()
        try:
            results.append(certainty.compute_project_certainty(project_id))
        except Exception as exc:  # noqa: BLE001 - the assertion below reports it
            errors.append(exc)

    threads = [threading.Thread(target=recompute) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert errors == []
    assert results == [30, 30, 30, 30]
    row = clean_db.fetch_one("select count(*) as n from article_certainty where project_id = %s", (project_id,))
    assert int(row["n"]) == 30


@contextmanager
def _pool_of(size):
    import db

    if db._pool is not None:
        db._pool.close()
    default_size, db.DB_POOL_MAX_SIZE, db._pool = db.DB_POOL_MAX_SIZE, size, None
    try:
        yield
    finally:
        if db._pool is not None:
            db._pool.close()
        db.DB_POOL_MAX_SIZE, db._pool = default_size, None


def _recompute_concurrently(project_ids):
    from services.articles import certainty

    barrier = threading.Barrier(len(project_ids))
    results, errors = [], []

    def recompute(project_id):
        barrier.wait()
        try:
            results.append(certainty.compute_project_certainty(project_id))
        except Exception as exc:  # noqa: BLE001 - the assertion below reports it
            errors.append(exc)

    threads = [threading.Thread(target=recompute, args=(project_id,)) for project_id in project_ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results, errors


def test_more_recomputes_than_pool_connections(clean_db):
    # Waiters must not park pooled connections: with every connection held
    # by a waiter, the pass holding the lock could not read its inputs, and
    # every other DB user stalled until the pool timed out.
    clean_db.execute("truncate table article_certainty")
    project_id = _project_with_articles(clean_db, 30)

    with _pool_of(3):
        results, errors = _recompute_concurrently([project_id] * 8)

    assert errors == []
    assert results == [30] * 8


def test_more_projects_recomputing_than_pool_connections(clean_db):
    # A pass reads its inputs on its own transaction's connection: needing a
    # second one while holding the first let passes for different projects
    # (which the per-project lock doesn't serialize) take every connection
    # and wait on each other until the pool timed out.
    clean_db.execute("truncate table article_certainty")
    project_ids = [_project_with_articles(clean_db, 10) for _ in range(6)]

    with _pool_of(3):
        results, errors = _recompute_concurrently(project_ids)

    assert errors == []
    assert results == [10] * 6
