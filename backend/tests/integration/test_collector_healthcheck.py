"""Phase 06: the collector container's healthcheck (collector/healthcheck.py)
reads the worker's own heartbeat rows, matched on hostname because the check
runs as a different process than the worker it vouches for."""

from __future__ import annotations

import os

import pytest

from collection_support import COLLECTION_TABLES, enable_collection

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not set"
)


@pytest.fixture
def cdb(clean_db):
    clean_db.execute(COLLECTION_TABLES)
    yield clean_db


def test_healthcheck_follows_the_worker_heartbeat(cdb, monkeypatch):
    from collector import healthcheck, worker

    enable_collection(monkeypatch)
    ok, message = healthcheck.check("box-a")
    assert not ok and "no running worker" in message

    worker.register_worker("box-a:123")
    cdb.execute("update collection_workers set hostname = 'box-a' where worker_id = 'box-a:123'")
    ok, _ = healthcheck.check("box-a")
    assert ok
    # Another container's worker does not vouch for this one.
    assert not healthcheck.check("box-b")[0]

    # Quiet past the limit: unhealthy...
    cdb.execute("update collection_workers set heartbeat_at = now() - interval '10 minutes'")
    assert not healthcheck.check("box-a")[0]
    # ...unless it is busy crawling and the run itself is beating.
    cdb.execute(
        "insert into collection_runs (id, status, heartbeat_at, claimed_by) "
        "values ('run-hc', 'running', now(), 'box-a:123')"
    )
    cdb.execute("update collection_workers set state = 'running', current_run_id = 'run-hc'")
    assert healthcheck.check("box-a")[0]

    # A worker that shut down cleanly is not healthy, however recent.
    worker.worker_beat("box-a:123", state="stopped")
    assert not healthcheck.check("box-a")[0]


def test_healthcheck_reports_collection_disabled(cdb, monkeypatch):
    import config
    from collector import healthcheck

    monkeypatch.setattr(config, "COLLECTION_ENABLED", False)
    ok, message = healthcheck.check("box-a")
    assert not ok and "COLLECTION_ENABLED" in message
