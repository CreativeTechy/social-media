"""GDELT DOC 2.0 API client - a free, no-key news-search tier for `keyword`
sources, queried alongside their Google News RSS feed. Ported from
strata-scraper's scraper/gdelt.py. Gated by COLLECTION_GDELT_ENABLED.

Only the search term (and the optional publisher country/language filters)
is sent. GDELT matches English keywords against its machine translations of
65 languages, so `sourcelang:`/`sourcecountry:` filters still find
non-English coverage of an English keyword.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import timezone

import requests

import config
from collector.providers.common import redact

logger = logging.getLogger(__name__)

GDELT_DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

# GDELT's stated limit is one request every 5 seconds, and it has been seen
# answering 429 at exactly that spacing.
MIN_REQUEST_INTERVAL_SECONDS = 8.0
_last_request_at = 0.0
_throttle_lock = threading.Lock()

# sourcecountry: takes FIPS 10-4 codes, not ISO 3166 (Lebanon is LB in ISO,
# LE in FIPS). ISO codes that differ, from GDELT's LOOKUP-COUNTRIES.TXT;
# Palestine has no single FIPS code - GDELT splits it into Gaza and West Bank.
_ISO_TO_FIPS = {
    "AD": "AN", "AG": "AC", "AT": "AU", "AU": "AS", "AZ": "AJ", "BA": "BK",
    "BD": "BG", "BF": "UV", "BG": "BU", "BH": "BA", "BI": "BY", "BJ": "BN",
    "BN": "BX", "BO": "BL", "BS": "BF", "BW": "BC", "BY": "BO", "BZ": "BH",
    "CD": "CG", "CF": "CT", "CG": "CF", "CH": "SZ", "CL": "CI", "CN": "CH",
    "CR": "CS", "CZ": "EZ", "DE": "GM", "DK": "DA", "DM": "DO", "DO": "DR",
    "DZ": "AG", "EE": "EN", "ES": "SP", "GA": "GB", "GB": "UK", "GD": "GJ",
    "GE": "GG", "GM": "GA", "GN": "GV", "GQ": "EK", "GW": "PU", "HN": "HO",
    "HT": "HA", "IE": "EI", "IL": "IS", "IQ": "IZ", "IS": "IC", "JP": "JA",
    "KH": "CB", "KI": "KR", "KM": "CN", "KN": "SC", "KR": "KS", "KW": "KU",
    "LB": "LE", "LC": "ST", "LI": "LS", "LK": "CE", "LR": "LI", "LS": "LT",
    "LT": "LH", "LV": "LG", "MA": "MO", "MC": "MN", "MG": "MA", "MH": "RM",
    "ME": "MJ", "MM": "BM", "MN": "MG", "MO": "MC", "MU": "MP", "MW": "MI",
    "NA": "WA", "NE": "NG", "NG": "NI", "NI": "NU", "OM": "MU", "PA": "PM",
    "PG": "PP", "PH": "RP", "PT": "PO", "PW": "PS", "PY": "PA", "RS": "RI",
    "RU": "RS", "SB": "BP", "SC": "SE", "SD": "SU", "SE": "SW", "SG": "SN",
    "SK": "LO", "SN": "SG", "SR": "NS", "SS": "OD", "ST": "TP", "SV": "ES",
    "SZ": "WZ", "TD": "CD", "TG": "TO", "TJ": "TI", "TL": "TT", "TM": "TX",
    "TN": "TS", "TO": "TN", "TR": "TU", "TT": "TD", "UA": "UP", "VA": "VT",
    "VN": "VM", "VU": "NH", "YE": "YM", "ZA": "SF", "ZM": "ZA", "ZW": "ZI",
    "PS": ("GZ", "WE"),
}

_LANGUAGE_RE = re.compile(r"^[a-z]+$")


class GdeltError(RuntimeError):
    """The GDELT request itself failed (HTTP error, bad JSON, network)."""


def _throttle():
    global _last_request_at
    with _throttle_lock:
        wait = MIN_REQUEST_INTERVAL_SECONDS - (time.monotonic() - _last_request_at)
        if wait > 0 and _last_request_at:
            time.sleep(wait)
        _last_request_at = time.monotonic()


def fips_country_codes(iso_codes) -> list[str]:
    out: list[str] = []
    for code in iso_codes or []:
        code = str(code or "").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", code):
            continue
        mapped = _ISO_TO_FIPS.get(code, code)
        for fips in mapped if isinstance(mapped, tuple) else (mapped,):
            if fips not in out:
                out.append(fips)
    return out


def _quote(term) -> str:
    term = str(term or "").replace('"', "").strip()
    return f'"{term}"' if " " in term else term


def _or_block(parts) -> str:
    parts = [p for p in parts if p]
    if len(parts) > 1:
        return "(" + " OR ".join(parts) + ")"
    return parts[0] if parts else ""


def build_query(terms, countries=None, languages=None) -> str:
    """GDELT query matching any of `terms`, limited to publishers in
    `countries` (ISO codes) writing in `languages`. "" without a term."""
    if isinstance(terms, str):
        terms = [terms]
    term_block = _or_block([_quote(t) for t in terms or [] if str(t or "").strip()])
    if not term_block:
        return ""
    country_block = _or_block([f"sourcecountry:{code}" for code in fips_country_codes(countries)])
    language_block = _or_block([
        f"sourcelang:{lang}"
        for lang in (str(lang or "").strip().lower() for lang in languages or [])
        if _LANGUAGE_RE.fullmatch(lang)
    ])
    return " ".join(part for part in (term_block, country_block, language_block) if part)


def _gdelt_datetime(value) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.strftime("%Y%m%d%H%M%S")


def parse_articles(data) -> list[dict]:
    """[{"url", "title", "seendate", "domain", "language", "sourcecountry"}]
    from an `artlist` JSON response."""
    results = []
    for item in (data or {}).get("articles") or []:
        link = (item.get("url") or "").strip()
        if not link:
            continue
        results.append({
            "url": link,
            "title": item.get("title") or "",
            "seendate": item.get("seendate") or "",
            "domain": (item.get("domain") or "").strip().lower(),
            "language": item.get("language") or "",
            "sourcecountry": item.get("sourcecountry") or "",
        })
    return results


def _request_articles(search_term, max_records, start=None, end=None) -> list[dict]:
    _throttle()
    params = {
        "query": search_term,
        "mode": "artlist",
        "format": "json",
        "maxrecords": max(1, min(int(max_records), 250)),
        "sort": "hybridrel",
    }
    if start is not None:
        params["startdatetime"] = _gdelt_datetime(start)
    if end is not None:
        params["enddatetime"] = _gdelt_datetime(end)
    try:
        resp = requests.get(
            GDELT_DOC_URL, params=params, timeout=20,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        raise GdeltError(redact(f"GDELT request failed: {exc}")) from exc
    return parse_articles(data)


def gdelt_search(query, max_records=None, countries=None, languages=None, start=None, end=None) -> list[dict]:
    """Up to `max_records` news hits for `query`. [] when disabled or the
    query is empty; raises GdeltError when the request fails (the spider
    records it as that source's note)."""
    if not config.COLLECTION_GDELT_ENABLED:
        return []
    search_term = build_query((query or "").strip(), countries, languages)
    if not search_term:
        return []
    return _request_articles(search_term, max_records or config.COLLECTION_GDELT_MAX_RECORDS, start=start, end=end)


def project_gdelt_filters(project_id=None) -> tuple[list[str], list[str]]:
    """(countries, languages) for one project: its business profile's target
    countries when it has any, else GDELT_SOURCE_COUNTRIES; languages are
    always GDELT_SOURCE_LANGUAGES."""
    countries = list(config.GDELT_SOURCE_COUNTRIES)
    if project_id:
        try:
            import db

            row = db.fetch_one(
                "select target_countries from public.business_profiles where project_id = %s",
                (int(project_id),),
            )
            target = (row or {}).get("target_countries") or []
            if isinstance(target, list) and target:
                countries = [str(code).upper() for code in target]
        except Exception as exc:
            logger.warning("Could not read project %s's GDELT country filter: %s", project_id, exc)
    return countries, list(config.GDELT_SOURCE_LANGUAGES)
