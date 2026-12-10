"""Project-visibility scoping, shared by every router that takes a project id.

Distinct from services/auth/auth.py's require_permission(): that answers "is
this user allowed to perform this *kind* of action at all" (RBAC), while this
answers "can this specific user see *this* project" (per-user linkage via
project_users). A route needs both - permission alone lets any user with,
say, articles.view read any project's data regardless of which projects they
are actually linked to.

Originally lived as two private functions in main.py; pulled out so
services/projects/project_documents_api.py and
services/competitors/competitor_api.py - routers main.py mounts but does not
otherwise share code with - can apply the same check instead of skipping it.
"""

from __future__ import annotations

from fastapi import HTTPException

from services.auth import permissions_store
from services.projects.projects_store import list_project_ids_for_user


def visible_project_ids_or_none(user: dict):
    """None means "no restriction" (admin/full_access); otherwise the list of
    project ids this user is linked to via project_users."""
    if permissions_store.user_is_full_access(user):
        return None
    return list_project_ids_for_user(user["id"])


def ensure_project_visible(project_id: int, user: dict) -> None:
    """Defense-in-depth for project-scoped mutations: a non-admin acting on a
    project they can't see gets a 404, same as if it didn't exist."""
    if permissions_store.user_is_full_access(user):
        return
    if int(project_id) not in set(list_project_ids_for_user(user["id"])):
        raise HTTPException(status_code=404, detail="Project not found.")


# --- Articles ---------------------------------------------------------------
# An article is visible through any project it is linked to (article_projects).
# One with no project link at all is visible to full access only. These back
# the article routes that take no project_id (the unscoped list/export, an
# article's analysis, re-analysis), which before phase 06 answered for every
# project regardless of the caller's links.

def article_visible(article_id: int, user: dict) -> bool:
    import db

    visible = visible_project_ids_or_none(user)
    if visible is None:
        return True
    if not visible:
        return False
    row = db.fetch_one(
        "select 1 from article_projects where article_id = %s and project_id = any(%s) limit 1",
        (int(article_id), [int(p) for p in visible]),
    )
    return bool(row)


def ensure_article_visible(article_id: int, user: dict) -> None:
    if not article_visible(article_id, user):
        raise HTTPException(status_code=404, detail="Article not found.")


def visible_article_ids(user: dict) -> list[int] | None:
    """Every article id in the caller's visible projects; None = no
    restriction (full access)."""
    import db

    visible = visible_project_ids_or_none(user)
    if visible is None:
        return None
    if not visible:
        return []
    rows = db.fetch_all(
        "select distinct article_id from article_projects where project_id = any(%s)",
        ([int(p) for p in visible],),
    ) or []
    return [int(row["article_id"]) for row in rows]


def filter_visible_article_ids(user: dict, article_ids) -> list[int]:
    ids = [int(i) for i in article_ids]
    allowed = visible_article_ids(user)
    if allowed is None:
        return ids
    allowed_set = set(allowed)
    return [i for i in ids if i in allowed_set]
