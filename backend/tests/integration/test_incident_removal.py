"""Real-Postgres coverage: removing an article from a project (one, all of
them, or deleting it outright) must not leave an incident still describing
it. incident_articles cascades on a hard delete only, and the incident row
itself - title, first report, figures, certainty, article_count - would
otherwise keep the removed article until the next analysis run regroups.
Skipped unless TEST_DATABASE_URL is set - see README.md.
"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("TEST_DATABASE_URL", "").strip(),
    reason="Set TEST_DATABASE_URL to a scratch Postgres to run integration tests - see tests/integration/README.md",
)


def _create_project(db, name):
    row = db.fetch_one("insert into projects (name, mode) values (%s, 'sentiment') returning id", (name,))
    return int(row["id"])


def _save(url, project_id):
    from services.articles.analysis_defaults import DEFAULT_ENRICHMENT
    from services.articles.store import save_articles

    save_articles(
        [{**DEFAULT_ENRICHMENT, "url": url, "title": url, "text": f"Body of {url}", "analysis_status": "pending"}],
        project_id=project_id,
    )
    return int(db_fetch_id(url))


def db_fetch_id(url):
    import db

    return db.fetch_one("select id from articles where url = %s", (url,))["id"]


def _incident(db, project_id, key, article_ids):
    db.execute(
        """
        insert into incidents (project_id, incident_key, article_count, certainty_level, rules_version)
        values (%s, %s, %s, 'likely', 'test')
        """,
        (project_id, key, len(article_ids)),
    )
    for article_id in article_ids:
        db.execute(
            "insert into incident_articles (project_id, article_id, incident_key) values (%s, %s, %s)",
            (project_id, article_id, key),
        )


def _keys(db, project_id):
    rows = db.fetch_all("select incident_key from incidents where project_id = %s order by incident_key", (project_id,))
    return [row["incident_key"] for row in rows]


def _members(db, project_id):
    rows = db.fetch_all(
        "select article_id from incident_articles where project_id = %s order by article_id", (project_id,)
    )
    return [int(row["article_id"]) for row in rows]


@pytest.fixture
def grouped(clean_db):
    """Project A: incident inc-a1 = {a1, a2}, inc-a3 = {a3, a4}. Project B
    shares a1 in its own incident."""
    db = clean_db
    a = _create_project(db, "Project A")
    b = _create_project(db, "Project B")
    ids = {name: _save(f"https://example.com/{name}", a) for name in ("a1", "a2", "a3", "a4")}
    _save("https://example.com/a1", b)
    b_other = _save("https://example.com/b2", b)
    _incident(db, a, "inc-first", [ids["a1"], ids["a2"]])
    _incident(db, a, "inc-second", [ids["a3"], ids["a4"]])
    _incident(db, b, "inc-b", [ids["a1"], b_other])
    return db, a, b, ids


def test_removing_one_article_drops_only_its_incident_in_that_project(grouped):
    from services.articles.store import remove_article_from_project

    db, a, b, ids = grouped
    assert remove_article_from_project(a, ids["a1"], actor="tester") is not None

    assert _keys(db, a) == ["inc-second"]
    assert _members(db, a) == sorted([ids["a3"], ids["a4"]])
    # Still linked to B, so B's incident is untouched.
    assert _keys(db, b) == ["inc-b"]


def test_removing_every_project_article_clears_the_projects_incidents(grouped):
    from services.articles.store import remove_project_articles

    db, a, b, _ids = grouped
    assert remove_project_articles(a, actor="tester") is not None

    assert _keys(db, a) == []
    assert _members(db, a) == []
    assert _keys(db, b) == ["inc-b"]


def test_permanent_delete_drops_its_incidents_in_every_project(grouped):
    from services.articles.store import delete_article_permanently
    from services.incidents.incidents import project_ids_for_article

    db, a, b, ids = grouped
    assert project_ids_for_article(ids["a1"]) == sorted([a, b])

    assert delete_article_permanently(ids["a1"], actor="admin") is True

    assert _keys(db, a) == ["inc-second"]
    assert _keys(db, b) == []
    assert db.fetch_all("select 1 from articles where id = %s", (ids["a1"],)) == []


def test_permanent_delete_of_an_article_in_no_incident_keeps_them_all(grouped):
    from services.articles.store import delete_article_permanently

    db, a, b, _ids = grouped
    loose = _save("https://example.com/loose", a)

    assert delete_article_permanently(loose, actor="admin") is True
    assert _keys(db, a) == ["inc-first", "inc-second"]
    assert _keys(db, b) == ["inc-b"]


def test_conflicts_only_is_filtered_in_the_query(clean_db):
    from services.incidents.incidents import list_incidents

    db = clean_db
    project = _create_project(db, "Project C")
    first = _save("https://example.com/c1", project)
    second = _save("https://example.com/c2", project)
    _incident(db, project, "inc-big", [first])
    _incident(db, project, "inc-small", [second])
    db.execute("update incidents set article_count = 9 where incident_key = 'inc-big'")
    db.execute("update incidents set has_conflicts = true where incident_key = 'inc-small'")

    # The conflicting incident is below the size cut of a one-row page...
    assert [i["incident_key"] for i in list_incidents(project, limit=1)] == ["inc-big"]
    # ...and still found when the filter is asked of the query.
    assert [i["incident_key"] for i in list_incidents(project, limit=1, conflicts_only=True)] == ["inc-small"]
