"""The Incidents and Events pages' PDF builders, shared by their export
routes in main.py and by the scheduled reports (services/reports/
scheduled_reports.py). Each returns (pdf_bytes, filename); `progress(stage,
done, total)` is summary_export_jobs.py's stage reporter; a `stats` dict
gets `count` (how many incidents/event articles the PDF covers)."""

from __future__ import annotations

import re

from services.incidents import incidents as project_incidents
from services.projects.project_name_translations import localize_project_names


def build_incidents_pdf(project: dict, filters: dict, locale: str, type_labels: dict[str, str],
                        progress=None, stats: dict | None = None) -> tuple[bytes, str]:
    """(pdf_bytes, filename) for the Incidents page's export: the incidents
    its filters list, their titles, article headlines, actor and place names
    put in `locale` (services/incidents/translation.py - the same cached
    translations the page shows), then rendered. `progress(stage, done,
    total)` is summary_export_jobs.py's stage reporter."""
    from services.incidents.translation import localize_incidents
    from services.reports.pdf_renderer import render_incidents_pdf

    def report(stage, done=None, total=None):
        if progress:
            progress(stage, done, total)

    project_id = int(project["id"])
    incidents = project_incidents.incidents_for_export(project_id, **filters)
    total = project_incidents.count_matching_incidents(project_id, **filters)
    if stats is not None:
        stats["count"] = total
    report("translating_incidents")
    translation = localize_incidents(
        project_id, incidents, locale, progress=lambda done, all_: report("translating_incidents", done, all_),
    )
    shown_project = {**project, "name": localize_project_names([project], locale=locale)[0]["display_name"]
                     or project.get("name")}
    report("rendering")
    pdf_bytes = render_incidents_pdf(shown_project, incidents, total=total, filters=filters, locale=locale,
                                     event_type_labels=type_labels, untranslated=translation["untranslated"])
    safe_project = re.sub(r"[^A-Za-z0-9_-]+", "-", project.get("name") or "").strip("-") or f"project-{project_id}"
    date_from, date_to = filters.get("date_from"), filters.get("date_to")
    scope_label = f"{date_from or 'start'}_to_{date_to or 'now'}" if (date_from or date_to) else "all-time"
    return pdf_bytes, f"{safe_project}-incidents-{scope_label}-{locale}.pdf"


def build_newspaper_pdf(project: dict, locale: str, *, edition_id: int | None = None, period=None,
                        progress=None, stats: dict | None = None) -> tuple[bytes, str]:
    """(pdf_bytes, filename) for the Newspaper page's export. With
    `edition_id` (the page's export) that saved edition is rendered; with
    `period` (the scheduled report; a newspaper.Period, or a date for that
    day) the period's current edition is used, written
    first when there is none or it is stale (newspaper.ensure_edition - this
    can hold the model for several minutes). Raises NewspaperError when there
    is no edition to render."""
    from services.reports import newspaper
    from services.reports.pdf_renderer import render_newspaper_pdf

    def report(stage, done=None, total=None):
        if progress:
            progress(stage, done, total)

    project_id = int(project["id"])
    if edition_id is None:
        report("generating")
        row = newspaper.ensure_edition(project, period, locale)
        if not row:
            raise newspaper.NewspaperError("The edition could not be written.")
        edition_id = row["id"]
    report("translating")
    edition = newspaper.edition_for_export(project, edition_id, locale)
    if stats is not None:
        stats["count"] = int((edition.get("coverage") or {}).get("day_articles") or 0)
    shown_project = {**project, "name": localize_project_names([project], locale=locale)[0]["display_name"]
                     or project.get("name")}
    report("rendering")
    pdf_bytes = render_newspaper_pdf(shown_project, edition, locale=locale)
    safe_project = re.sub(r"[^A-Za-z0-9_-]+", "-", project.get("name") or "").strip("-") or f"project-{project_id}"
    kind = "weekly-newspaper" if edition.get("period") == "week" else "newspaper"
    return pdf_bytes, f"{safe_project}-{kind}-{edition.get('edition_date')}-{locale}.pdf"


def build_events_pdf(project: dict, filters: dict, locale: str, type_labels: dict[str, str],
                     map_images: dict[str, bytes], progress=None, stats: dict | None = None) -> tuple[bytes, str]:
    """(pdf_bytes, filename) for the Events page's export: the event
    articles and map its filters show (services/events/events_export.py),
    their titles, "what happened" and place names put in `locale` first."""
    from services.events.events_export import collect_events, date_bounds, localize_events
    from services.reports.pdf_renderer import render_events_pdf

    def report(stage, done=None, total=None):
        if progress:
            progress(stage, done, total)

    project_id = int(project["id"])
    export = collect_events(project_id, filters, locale)
    if stats is not None:
        stats["count"] = int(export.get("total") or 0)
    report("translating_events")
    translation = localize_events(
        project_id, export, locale, progress=lambda done, all_: report("translating_events", done, all_),
    )
    shown_project = {**project, "name": localize_project_names([project], locale=locale)[0]["display_name"]
                     or project.get("name")}
    date_from, date_to = date_bounds(filters.get("date"))
    report("rendering")
    pdf_bytes = render_events_pdf(
        shown_project, export, locale=locale, event_type_labels=type_labels, map_images=map_images,
        filters={**filters, "date_from": date_from, "date_to": date_to}, untranslated=translation["untranslated"],
    )
    safe_project = re.sub(r"[^A-Za-z0-9_-]+", "-", project.get("name") or "").strip("-") or f"project-{project_id}"
    scope_label = f"{date_from or 'start'}_to_{date_to or 'now'}" if (date_from or date_to) else "all-time"
    type_label = filters.get("event_type") or "all-types"
    return pdf_bytes, f"{safe_project}-events-{type_label}-{scope_label}-{locale}.pdf"


def build_sunday_report_pdf(project: dict, locale: str, *, report_id: int | None = None, week=None,
                            progress=None, stats: dict | None = None) -> tuple[bytes, str]:
    """(pdf_bytes, filename) for the Sunday Report page's export. With
    `report_id` (the page's export) that saved report is rendered; with
    `week` (the scheduled report; a newspaper.Period of kind week) the week's
    current report is used, written first - the week's missing daily
    editions included - when there is none or it is stale
    (sunday_report.ensure_report; this can hold the model for a long time).
    Raises SundayReportError when there is no report to render."""
    from services.reports import sunday_report
    from services.reports.pdf_renderer import render_sunday_report_pdf

    def step(stage, done=None, total=None):
        if progress:
            progress(stage, done, total)

    project_id = int(project["id"])
    if report_id is None:
        step("generating")
        row = sunday_report.ensure_report(project, week, locale)
        if not row:
            raise sunday_report.SundayReportError("The Sunday Report could not be written.")
        report_id = row["id"]
    step("translating")
    report = sunday_report.report_for_export(project, report_id, locale)
    if stats is not None:
        stats["count"] = int(report.get("articles_in_week") or 0)
    shown_project = {**project, "name": localize_project_names([project], locale=locale)[0]["display_name"]
                     or project.get("name")}
    step("rendering")
    pdf_bytes = render_sunday_report_pdf(shown_project, report, locale=locale)
    safe_project = re.sub(r"[^A-Za-z0-9_-]+", "-", project.get("name") or "").strip("-") or f"project-{project_id}"
    return pdf_bytes, f"{safe_project}-sunday-report-{report.get('week_start')}-{locale}.pdf"
