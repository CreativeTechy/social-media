"""services/reports/sunday_report.py and sunday_indicators.py - the
indicators counted in code, validating each section's reply, judging the
editions' scenarios, the generation lifecycle (missing editions written
first, a section failure contained, a provider failure failing the report),
translation paths and the PDF. Every model call and database read is
mocked; the reports table is a small in-memory store."""

import json
import os
import re
import unittest
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from llm_client import LLMConnectionError
from services.actors import registry as actor_registry
from services.actors.resolver import ActorResolver
from services.reports import newspaper as N
from services.reports import pdf_renderer
from services.reports import sunday_indicators as IND
from services.reports import sunday_report as R

PROJECT = {"id": 1, "name": "Region Watch", "keywords": []}
WEEK = N.Period("week", date(2026, 11, 9))
TODAY = date(2026, 11, 16)
NOW = datetime(2026, 11, 16, 18, 0, tzinfo=timezone.utc)

_SEED_ACTORS = patch("services.actors.resolver.shared_resolver",
                     side_effect=lambda: ActorResolver(actor_registry.load_registry()[1]))
# No database here: no focus nation configured, no gazetteer imported.
_NO_NATION = patch.object(N, "get_nation", return_value={"configured": False})
_NO_GAZETTEER = patch.object(R, "_place_geocoder", return_value=None)
_MODULE_PATCHES = (_SEED_ACTORS, _NO_NATION, _NO_GAZETTEER)


def setUpModule():
    for p in _MODULE_PATCHES:
        p.start()


def tearDownModule():
    for p in _MODULE_PATCHES:
        p.stop()


def row(article_id, title, summary, *, day="2026-11-10", region=None, figures=None, event=None):
    insight = {"actors": []}
    if figures is not None:
        insight["figures"] = figures
    if event is not None:
        insight["event"] = event
    return {
        "id": article_id, "title": title, "summary": summary, "region": region, "insight_json": insight,
        "published": f"{day}T10:00:00+00:00", "published_at": None, "created_at": f"{day}T12:00:00+00:00",
        "sentiment": "negative", "analysis_status": "success", "source": f"doc-{article_id}.pdf",
        "source_url": f"document://project-document/{article_id}",
    }


def day_of(r):
    return date.fromisoformat(r["published"][:10])


# --- indicators ------------------------------------------------------------------------


class MarketIndicatorTests(unittest.TestCase):
    def test_prices_are_read_from_figures_by_kind_or_label(self):
        read = lambda label, value, kind=None: IND.read_market_figure({"label": label, "value": value, "kind": kind})  # noqa: E731
        self.assertEqual(read("dollar exchange rate", "89,500 LBP", "exchange_rate")["number"], 89500)
        self.assertEqual(read("سعر صرف الدولار", "٨٩٥٠٠ ليرة", "other")["key"], "usd_lbp")
        self.assertEqual(read("gasoline 95 octane (20 litres)", "95 octane: 1,447,000 LBP", "fuel_price")["number"],
                         1447000)
        self.assertEqual(read("gasoline 98", "1.49 million LBP")["key"], "gasoline_98")
        self.assertEqual(read("Brent crude price", "$98 per barrel", "fuel_price")["currency"], "USD")
        self.assertEqual(read("gold price per ounce", "$2,650", "gold_price")["key"], "gold")

    def test_structured_extraction_keeps_the_market_kinds(self):
        from analysis.structured_extraction import normalize_figure
        figure = normalize_figure({"label": "dollar exchange rate", "value": "89,500 LBP", "kind": "exchange_rate"})
        self.assertEqual((figure["kind"], figure["min"]), ("exchange_rate", None))
        self.assertEqual(normalize_figure(figure), figure)

    def test_what_isnt_a_readable_price_is_left_out(self):
        read = lambda label, value, kind=None: IND.read_market_figure({"label": label, "value": value, "kind": kind})  # noqa: E731
        self.assertIsNone(read("gold price per gram", "$85", "gold_price"))
        self.assertIsNone(read("fuel prices", "up 5%", "fuel_price"))
        self.assertIsNone(read("Iranian rial exchange rate", "1,050,000 rials", "exchange_rate"))
        self.assertIsNone(read("killed", "12", "killed"))
        self.assertIsNone(read("Brent crude price", "$9,800", "fuel_price"))  # outside the plausible range

    def test_wider_indicators_are_read_in_their_own_units(self):
        def read(label, value, kind=None):
            got = IND.read_market_figure({"label": label, "value": value, "kind": kind})
            return got and (got["key"], got["number"], got["currency"], got["unit"])
        self.assertEqual(read("S&P 500 index level", "S&P 500 at 5,912 points", "market_index"),
                         ("sp500", 5912, "", "index_points"))
        self.assertEqual(read("مؤشر السوق السعودي (تاسي)", "11,850 نقطة"), ("tasi", 11850, "", "index_points"))
        self.assertEqual(read("US 10-year Treasury yield", "4.25%", "bond_yield"), ("us_10y", 4.25, "%", "percent_yield"))
        self.assertEqual(read("euro exchange rate (EUR/USD)", "$1.0853", "exchange_rate"),
                         ("eur_usd", 1.0853, "USD", "usd_per_eur"))
        self.assertEqual(read("dollar index (DXY)", "104.2", "market_index"), ("dxy", 104.2, "", "index_points"))
        # Copper per pound and grains per bushel (or in cents) become USD per tonne.
        self.assertEqual(read("copper price (COMEX)", "$4.45 per pound", "commodity_price"),
                         ("copper", 9810.56, "USD", "per_tonne"))
        self.assertEqual(read("wheat futures", "550 cents per bushel", "commodity_price"),
                         ("wheat", 202.09, "USD", "per_tonne"))
        self.assertEqual(read("سعر طن القمح", "270 دولارا للطن", "commodity_price"), ("wheat", 270, "USD", "per_tonne"))
        # Henry Hub and TTF are different benchmarks: the currency picks the unit.
        self.assertEqual(read("Henry Hub natural gas price", "$3.20 per MMBtu"), ("natural_gas", 3.2, "USD", "per_mmbtu"))
        self.assertEqual(read("TTF natural gas price", "€38 per MWh"), ("natural_gas", 38, "EUR", "per_mwh"))
        self.assertEqual(read("bitcoin price", "$96,500", "crypto_price"), ("bitcoin", 96500, "USD", "per_bitcoin"))
        self.assertEqual(read("Baltic Dry Index", "1,650 points", "freight_rate"), ("baltic_dry", 1650, "", "index_points"))
        self.assertEqual(read("container freight rate Asia-Europe", "$4,200 per 40-foot container", "freight_rate"),
                         ("container_freight", 4200, "USD", "per_feu"))

    def test_moves_and_combined_figures_are_not_levels(self):
        read = lambda label, value, kind=None: IND.read_market_figure({"label": label, "value": value, "kind": kind})  # noqa: E731
        self.assertIsNone(read("bitcoin gains", "$2,000", "crypto_price"))
        self.assertIsNone(read("S&P 500", "-2.1%", "market_index"))
        self.assertIsNone(read("Dow Jones", "up 450 points", "market_index"))
        self.assertIsNone(read("US 10-year Treasury yield", "10 basis points", "bond_yield"))
        self.assertIsNone(read("gold and silver prices", "$2,650", "commodity_price"))
        self.assertIsNone(read("silver price per gram", "$1.05", "commodity_price"))
        self.assertIsNone(read("euro rate in Lebanese pounds", "97,000 ل.ل", "exchange_rate"))
        self.assertIsNone(read("wheat price in Egyptian pounds", "15,000", "commodity_price"))

    def test_counts_of_the_thing_are_not_its_price(self):
        # Extraction didn't mark these as market values and nothing in them
        # reads as a quote: a count of containers or tonnes of wheat.
        read = lambda label, value, kind=None: IND.read_market_figure({"label": label, "value": value, "kind": kind})  # noqa: E731
        self.assertIsNone(read("aid containers entered Gaza", "500", "other"))
        self.assertIsNone(read("trucks carrying freight crossed", "450", "other"))
        self.assertIsNone(read("wheat delivered to Lebanon (tonnes)", "1,200 tonnes", "other"))
        self.assertIsNone(read("شحنة قمح وصلت إلى مرفأ بيروت", "800 طن", "other"))
        self.assertIsNone(read("steel workers laid off", "500", "other"))
        self.assertIsNone(read("silver medals won", "12"))
        # The same names quoted as a level still count without a market kind.
        self.assertEqual(read("wheat price", "$5.50 a bushel", "other")["key"], "wheat")
        self.assertEqual(read("S&P 500 index", "5,912", "other")["key"], "sp500")

    def test_first_indicators_keep_their_figures(self):
        def read(label, value, kind=None):
            got = IND.read_market_figure({"label": label, "value": value, "kind": kind})
            return got and (got["key"], got["number"], got["currency"])
        # A newer indicator's word in the label doesn't take a pump price away.
        self.assertEqual(read("gasoline 95 price (20-litre container)", "1,447,000 LBP", "fuel_price"),
                         ("gasoline_95", 1447000, "LBP"))
        self.assertEqual(read("diesel price (Saudi market)", "$20", "fuel_price"), ("diesel", 20, "USD"))
        # Where the first match was only a hint, the more specific name wins.
        self.assertEqual(read("EUR/USD", "1.0853", "exchange_rate"), ("eur_usd", 1.0853, "USD"))
        self.assertEqual(read("dollar index (DXY)", "104.2", "exchange_rate"), ("dxy", 104.2, ""))
        self.assertEqual(read("سعر أونصة الفضة", "$32", "commodity_price"), ("silver", 32, "USD"))
        self.assertEqual(read("Henry Hub natural gas price", "$3.20 per MMBtu", "fuel_price"),
                         ("natural_gas", 3.2, "USD"))

    def test_an_exchange_rate_label_doesnt_override_another_market_kind(self):
        def read(label, value, kind=None):
            got = IND.read_market_figure({"label": label, "value": value, "kind": kind})
            return got and (got["key"], got["number"], got["currency"])
        # Bitcoin's price called its exchange rate is bitcoin, never USD/LBP.
        self.assertEqual(read("سعر صرف البيتكوين", "95,000 دولار", "crypto_price"), ("bitcoin", 95000, "USD"))
        self.assertEqual(read("bitcoin exchange rate", "$95,000", "crypto_price"), ("bitcoin", 95000, "USD"))
        self.assertEqual(read("Bitcoin exchange rate", "95,000 dollars"), ("bitcoin", 95000, "USD"))
        # A commodity in Lebanese pounds on the black market is neither.
        self.assertIsNone(read("سعر القمح في السوق السوداء", "500,000 ليرة", "commodity_price"))
        self.assertIsNone(read("bread price on the black market", "50,000 LBP", "commodity_price"))
        # An index level mis-marked as an exchange rate is the index.
        self.assertEqual(read("TASI", "11,800", "exchange_rate"), ("tasi", 11800, ""))
        # The pound rate itself, and the first indicators under a
        # compatible kind, are unchanged.
        self.assertEqual(read("dollar exchange rate (parallel market)", "89,500 LBP", "exchange_rate"),
                         ("usd_lbp", 89500, "LBP"))
        self.assertEqual(read("سعر صرف الدولار", "89,500 ليرة"), ("usd_lbp", 89500, "LBP"))
        self.assertEqual(read("crude oil (Brent)", "$80", "commodity_price"), ("brent", 80, "USD"))
        self.assertEqual(read("gold price", "$2,400 an ounce", "commodity_price"), ("gold", 2400, "USD"))
        self.assertIsNone(read("gold price", "$2,400 an ounce", "crypto_price"))

    def test_a_euro_quote_is_not_the_euro_rate(self):
        def read(label, value, kind=None):
            got = IND.read_market_figure({"label": label, "value": value, "kind": kind})
            return got and (got["key"], got["number"], got["currency"])
        self.assertEqual(read("TTF natural gas price (euros per MWh)", "38 euros per MWh", "commodity_price"),
                         ("natural_gas", 38, "EUR"))
        self.assertEqual(read("سعر الغاز الطبيعي في أوروبا (يورو لكل ميغاواط ساعة)", "38", "commodity_price"),
                         ("natural_gas", 38, "EUR"))
        self.assertEqual(read("سعر صرف اليورو مقابل الدولار", "1.08"), ("eur_usd", 1.08, "USD"))
        # Gold in euros is neither EUR/USD nor a dollar gold price.
        self.assertIsNone(read("gold price (euros)", "€2,400 an ounce", "gold_price"))
        self.assertIsNone(read("سعر الذهب باليورو", "2,400 يورو", "gold_price"))

    def test_every_indicator_is_listed_with_its_group_and_precision(self):
        rows = [row(1, "a", "s", figures=[{"label": "EUR/USD", "value": "1.0853", "kind": "exchange_rate"}])]
        market = IND.market_indicators(rows, day_of)
        self.assertEqual([m["key"] for m in market], list(IND.MARKET_KEYS))
        eur = next(m for m in market if m["key"] == "eur_usd")
        self.assertEqual((eur["group"], eur["value"], eur["decimals"]), ("currencies", 1.0853, 4))
        self.assertEqual(IND.MARKET_GROUPS,
                         ("lebanon", "energy", "metals", "agriculture", "currencies", "markets", "shipping"))

    def test_latest_mention_wins_and_disagreement_shows_a_range(self):
        rows = [
            row(1, "a", "s", day="2026-11-10", figures=[{"label": "dollar rate", "value": "89,500 LBP",
                                                         "kind": "exchange_rate"}]),
            row(2, "b", "s", day="2026-11-13", figures=[{"label": "dollar rate", "value": "92,000 LBP",
                                                         "kind": "exchange_rate"}]),
        ]
        market = {m["key"]: m for m in IND.market_indicators(rows, day_of)}
        usd = market["usd_lbp"]
        self.assertEqual((usd["status"], usd["value"], usd["as_of"], usd["article_id"]),
                         ("reported", 92000, "2026-11-13", 2))
        self.assertEqual((usd["low"], usd["high"], usd["agree"], usd["mentions"]), (89500, 92000, False, 2))
        self.assertEqual(market["gold"]["status"], "not_reported")

    def test_change_against_last_weeks_report(self):
        current = [{"key": "usd_lbp", "status": "reported", "value": 90000, "currency": "LBP"},
                   {"key": "gold", "status": "not_reported"}]
        previous = [{"key": "usd_lbp", "status": "reported", "value": 89500, "currency": "LBP", "as_of": "2026-11-07"}]
        out = {m["key"]: m for m in IND.attach_previous(current, previous)}
        self.assertEqual((out["usd_lbp"]["change"], out["usd_lbp"]["change_pct"]), (500, 0.6))
        self.assertNotIn("previous", out["gold"])


class ConflictIndicatorTests(unittest.TestCase):
    def test_incidents_count_once_and_strikes_are_located(self):
        rows = [
            row(1, "Strike on south Lebanon", "An airstrike hit Nabatieh.", region="Lebanon",
                event={"what": "airstrike", "type": "airstrike_shelling"},
                figures=[{"label": "killed", "value": "3", "kind": "killed", "min": 3, "max": 3}]),
            row(2, "Health ministry toll", "The toll since the war began rose.", region="Lebanon",
                figures=[{"label": "killed", "value": "4,000", "kind": "killed", "min": 4000, "max": 4000}]),
            row(3, "Houthis attack ship", "A vessel was attacked in the Red Sea.", region="Yemen",
                event={"what": "attack", "type": "explosion_ied"}),
        ]
        incidents = [
            {"incident_key": "inc-1", "country_code": "LB", "event_type": "airstrike_shelling", "figures": [
                {"kind": "killed", "status": "changed_over_time", "values": [{"low": 2}, {"low": 3}]},
                {"kind": "injured", "status": "disagree", "values": [{"low": 5}, {"low": 9}]}]},
            {"incident_key": "inc-9", "country_code": "LB", "event_type": "armed_clash", "figures": []},
        ]
        out = {g["key"]: g for g in IND.conflict_indicators(rows, {}, incidents)}
        lebanon = out["lebanon"]
        self.assertEqual((lebanon["articles"], lebanon["strike_reports"], lebanon["incidents"],
                          lebanon["strike_incidents"]), (2, 1, 2, 1))
        self.assertEqual((lebanon["killed"], lebanon["injured"], lebanon["casualty_incidents"]), (3, 5, 1))
        self.assertEqual(lebanon["highest_killed"]["value"], 4000)
        self.assertEqual(out["bab_el_mandeb"]["violent_reports"], 1)
        self.assertNotIn("killed", out["hormuz"])

    def test_without_incidents_casualties_are_not_summed(self):
        out = {g["key"]: g for g in IND.conflict_indicators([], {}, [])}
        self.assertIsNone(out["lebanon"]["killed"])
        self.assertFalse(out["lebanon"]["incidents_available"])


# --- validation ------------------------------------------------------------------------


CANDIDATES = [{"id": "C1", "kind": "incident", "text": "x", "ids": [11, 12], "key": "inc-11"},
              {"id": "C2", "kind": "headline", "text": "y", "ids": [13]}]


class ValidationTests(unittest.TestCase):
    def test_changes_need_a_candidate_and_fall_back_to_its_articles(self):
        out, validation = R.validate_changes({"changes": [
            {"title": "Strike wave", "what_changed": "Strikes spread north.", "significance": "high",
             "candidate_ids": ["C1"], "evidence_ids": [999]},
            {"title": "Invented", "what_changed": "Nothing.", "candidate_ids": ["C9"], "evidence_ids": [13]},
            {"title": "Cabinet", "what_changed": "A decision.", "candidate_ids": ["2"], "evidence_ids": ["E13"]},
        ]}, CANDIDATES, {11, 12, 13})
        self.assertEqual([c["title"] for c in out["items"]], ["Strike wave", "Cabinet"])
        self.assertEqual(out["items"][0]["evidence_ids"], [11, 12])
        self.assertEqual(out["items"][0]["incident_keys"], ["inc-11"])
        self.assertEqual(out["items"][1]["significance"], "medium")
        self.assertEqual(validation["dropped_changes"], 1)
        with self.assertRaises(R.SundayReportOutputError):
            R.validate_changes({"changes": []}, CANDIDATES, {11})

    def test_verdict_rules(self):
        kinds = ["baseline", "escalation", "de_escalation"]
        out, validation = R.validate_verdicts({"verdicts": [
            {"kind": "baseline", "verdict": "happened", "evidence_ids": []},
            {"kind": "escalation", "verdict": "not yet", "evidence_ids": []},
        ]}, kinds, {5}, closed=True)
        self.assertEqual(out["baseline"]["verdict"], "cannot_tell")
        self.assertEqual(out["escalation"]["verdict"], "did_not_happen")
        self.assertEqual(out["de_escalation"]["verdict"], "cannot_tell")
        self.assertEqual((validation["unsupported"], validation["missing"]), (1, 1))
        out, _ = R.validate_verdicts({"verdicts": [
            {"kind": "escalation", "verdict": "did_not_happen", "evidence_ids": []},
            {"kind": "baseline", "verdict": "partly", "evidence_ids": [5]},
        ]}, kinds, {5}, closed=False)
        self.assertEqual(out["escalation"]["verdict"], "not_yet")
        self.assertEqual((out["baseline"]["verdict"], out["baseline"]["evidence_ids"]), ("partly", [5]))

    def test_calendar_keeps_only_upcoming_cited_events(self):
        rows = [row(7, "Speaker to address parliament", "Talks will resume; the vote already happened.",
                    day="2026-11-14")]
        out, validation = R.validate_calendar({"events": [
            {"date": "2026-11-20", "title": "Speaker addresses parliament", "kind": "speech", "evidence_ids": [7]},
            {"date": "2026-11-12", "title": "Already happened", "evidence_ids": [7]},
            {"date": "", "date_text": "next week", "title": "Talks resume", "kind": "gathering", "evidence_ids": [7]},
            {"date": "", "title": "No timing", "evidence_ids": [7]},
            {"date": "2026-11-21", "title": "Uncited", "evidence_ids": [99]},
        ]}, rows, WEEK.end)
        self.assertEqual([e["title"] for e in out["events"]], ["Speaker addresses parliament", "Talks resume"])
        self.assertEqual(out["events"][1]["kind"], "other")
        self.assertEqual(out["after"], "2026-11-15")
        self.assertEqual(validation["dropped_events"], 3)

    def test_calendar_reads_relative_timing_against_the_citing_article(self):
        wednesday = row(7, "Cabinet news", "The cabinet will meet.", day="2026-11-11")
        sunday = row(8, "Cabinet news", "The cabinet will meet.", day="2026-11-15")

        def event(title, ids, date_text, day=""):
            return {"date": day, "date_text": date_text, "title": f"Cabinet {title}", "evidence_ids": ids}

        out, validation = R.validate_calendar({"events": [
            event("tomorrow (Wed)", [7], "tomorrow"),               # Thu 11-12: ran out before the cutoff
            event("within 48h", [7], "within 48 hours"),            # by Fri 11-13
            event("Thursday", [7], "on Thursday"),                  # Thu 11-12
            event("Arabic tomorrow", [7], "غداً"),                   # Thu 11-12
            event("next week", [7], "next week"),                   # by Sun 11-22: kept, undated
            event("corrected", [8], "tomorrow", day="2026-11-17"),  # Sunday's "tomorrow" is Mon 11-16
            event("filled", [8], "on Tuesday"),                     # Tue 11-17
            event("Arabic weekday", [8], "الثلاثاء المقبل"),          # Tue 11-17
            event("full date", [8], "Tuesday, December 8"),         # the model's to read: kept undated
            event("two anchors", [7, 8], "tomorrow"),               # 11-12 or 11-16: no single day, latest 11-16
        ]}, [wednesday, sunday], WEEK.end)
        by_title = {e["title"].removeprefix("Cabinet "): e for e in out["events"]}
        self.assertEqual(set(by_title), {"next week", "corrected", "filled", "Arabic weekday", "full date",
                                         "two anchors"})
        self.assertEqual(by_title["corrected"]["date"], "2026-11-16")
        self.assertEqual(by_title["filled"]["date"], "2026-11-17")
        self.assertEqual(by_title["Arabic weekday"]["date"], "2026-11-17")
        self.assertIsNone(by_title["next week"]["date"])
        self.assertIsNone(by_title["full date"]["date"])
        self.assertIsNone(by_title["two anchors"]["date"])
        self.assertEqual((validation["expired_events"], validation["dates_filled"], validation["dates_corrected"]),
                         (4, 2, 1))

    def test_calendar_cutoff_is_yesterday_while_the_week_runs(self):
        cutoff = R.judge_cutoff(WEEK, date(2026, 11, 12))
        self.assertEqual(cutoff, date(2026, 11, 11))
        rows = [row(7, "Cabinet to meet", "The cabinet will meet on Friday.", day="2026-11-10",
                    event={"what": "Cabinet meeting", "event_date": "2026-11-13"})]
        out, _ = R.validate_calendar({"events": [
            {"date": "2026-11-13", "title": "Cabinet meets", "evidence_ids": [7]},
            {"date": "2026-11-11", "title": "Cabinet met", "evidence_ids": [7]},
        ]}, rows, cutoff)
        self.assertEqual([e["title"] for e in out["events"]], ["Cabinet meets"])
        # An article with no forward wording whose event is dated later this week is a candidate for a
        # mid-week report (its event is after the cutoff), not for one written after the week.
        quiet = [row(8, "Cabinet", "Ministers named a committee.", day="2026-11-10",
                     event={"what": "Cabinet meeting", "event_date": "2026-11-13"})]
        self.assertEqual(R.calendar_articles(quiet, cutoff), quiet)
        self.assertEqual(R.calendar_articles(quiet, WEEK.end), [])

    def test_calendar_drops_citations_that_do_not_mention_the_event(self):
        rows = [
            row(7, "Pope to visit Beirut", "The Vatican said the pope will visit Beirut next week."),
            row(8, "Budget debate", "Ministers argued over fuel subsidies."),
            row(9, "زيارة البابا", "أعلن الفاتيكان أن البابا سيزور بيروت الأسبوع المقبل."),
            row(10, "نقاش الموازنة", "اختلف الوزراء حول دعم المحروقات."),
        ]
        out, validation = R.validate_calendar({"events": [
            {"date": "2026-11-20", "title": "Pope visits Beirut", "evidence_ids": [7, 8, 9]},
            {"date": "2026-11-21", "title": "Pope meets the president", "evidence_ids": [8]},
            {"date": "2026-11-22", "title": "Session", "evidence_ids": [8]},  # nothing distinctive to check
            {"date": "2026-11-23", "title": "زيارة البابا إلى بيروت", "evidence_ids": [8, 9, 10]},
        ]}, rows, WEEK.end)
        by_title = {e["title"]: e["evidence_ids"] for e in out["events"]}
        # An article in the other script can't be compared word for word, so it stays; the budget ones go.
        self.assertEqual(by_title["Pope visits Beirut"], [7, 9])
        self.assertNotIn("Pope meets the president", by_title)
        self.assertEqual(by_title["Session"], [8])
        self.assertEqual(by_title["زيارة البابا إلى بيروت"], [8, 9])
        self.assertEqual(validation["unsupported_ids"], 3)

    def test_calendar_articles_are_ranked_by_how_strongly_they_look_ahead(self):
        rows = [
            row(1, "Officials will discuss prices", "A routine statement.", day="2026-11-15"),
            row(2, "Parliament session", "Deputies will debate.", day="2026-11-14"),
            row(3, "Talks", "Talks are scheduled for next week.", day="2026-11-10"),
            row(4, "Summit", "Leaders gathered.", day="2026-11-11",
                event={"what": "Summit", "event_date": "2026-11-25"}),
            row(5, "مجلس الوزراء", "من المقرر أن يعقد مجلس الوزراء اجتماعه.", day="2026-11-12"),
            row(6, "وصول الوفد", "وصل الوفد إلى بغداد.", day="2026-11-15"),
            row(7, "Prices", "Prices rose due to the war.", day="2026-11-15"),
        ]
        picked = [int(r["id"]) for r in R.calendar_articles(rows, WEEK.end)]
        # A lone "will", "Baghdad" (not "غدا") and a causal "due to" don't qualify.
        self.assertEqual(picked, [4, 3, 5, 2])

    def test_upcoming_items_make_an_article_a_calendar_candidate(self):
        def with_upcoming(article_id, item, day="2026-11-12"):
            article = row(article_id, "Ministers met", "A routine meeting.", day=day)
            article["insight_json"]["upcoming"] = [item]
            return article
        rows = [
            with_upcoming(1, {"what": "Cabinet to vote on the budget", "date": "", "date_text": "next week",
                              "kind": "session"}),
            with_upcoming(2, {"what": "Envoy visit", "date": "2026-11-14", "date_text": "", "kind": "visit"}),
            with_upcoming(3, {"what": "Elections", "date": "2026-12", "date_text": "", "kind": "election"}),
            row(4, "Ministers met", "A routine meeting.", day="2026-11-15"),
        ]
        # Relative timing and a month not yet over count; a stated day before the cutoff doesn't.
        self.assertEqual([int(r["id"]) for r in R.calendar_articles(rows, WEEK.end)], [1, 3])
        rendered = R._render_calendar_article({**rows[0], "calendar_snippets": ["The vote is set for Monday."]})
        self.assertIn("Upcoming (session, next week): Cabinet to vote on the budget", rendered)
        self.assertIn("From the article: The vote is set for Monday.", rendered)

    def test_cue_sentences_pick_the_announcements_from_the_body(self):
        body = ("Strikes hit the south on Monday, killing three people. Residents fled north.\n"
                "Officials will review the damage. The parliament session is scheduled for next Tuesday. "
                "مصادر: من المقرر أن يزور المبعوث بيروت الأسبوع المقبل. " + "The envoy is expected to arrive " * 20)
        picked = R.CAL.cue_sentences(body, already_shown="The parliament session is scheduled for next Tuesday")
        # A bare "will" isn't enough, a sentence the summary already says is skipped, the long one is cut.
        self.assertEqual(picked[0], "مصادر: من المقرر أن يزور المبعوث بيروت الأسبوع المقبل.")
        self.assertTrue(picked[1].startswith("The envoy is expected to arrive") and picked[1].endswith("..."))
        self.assertLessEqual(len(picked[1]), R.CAL.SNIPPET_MAX_CHARS + 3)
        self.assertEqual(R.CAL.cue_sentences(None), [])
        self.assertEqual(R.CAL.cue_sentences("Officials will meet the delegation tomorrow.", limit=0), [])

    def test_the_calendar_input_stops_at_the_budget(self):
        rows = [row(i, f"Cabinet session {i}", "The cabinet session is scheduled for next week. " * 20)
                for i in range(1, 6)]
        plan = {"week": WEEK, "calendar_cutoff": WEEK.end, "calendar_articles": rows}
        prompts = []

        def model(messages, **kwargs):
            prompts.append(messages[1]["content"])
            return json.dumps({"events": []})
        with patch.object(R, "chat_completion", side_effect=model), \
             patch.object(R.config, "SUNDAY_REPORT_INPUT_TOKEN_BUDGET", 400):
            _, validation = R.write_calendar(PROJECT, plan)
        self.assertEqual((validation["articles_shown"], validation["articles_left_out"]), (2, 3))
        self.assertIn("[E2]", prompts[0])
        self.assertNotIn("[E3]", prompts[0])

    def test_timing_phrases(self):
        thursday = date(2026, 11, 26)
        latest = lambda text, anchor=thursday: R.CAL.resolve_timing(text, [anchor]).latest  # noqa: E731
        self.assertEqual(latest("within 2 weeks"), date(2026, 12, 10))
        self.assertEqual(latest("خلال الـ48 ساعة"), date(2026, 11, 28))
        self.assertEqual(latest("this weekend"), date(2026, 11, 29))
        self.assertEqual(latest("next month", date(2026, 12, 3)), date(2027, 1, 31))
        self.assertEqual(R.CAL.resolve_timing("in three days", [thursday]).exact, date(2026, 11, 29))
        # A named month: by its end at the latest, next year once it has passed.
        self.assertEqual(latest("early December"), date(2026, 12, 31))
        self.assertEqual(latest("\u0643\u0627\u0646\u0648\u0646 \u0627\u0644\u0623\u0648\u0644"), date(2026, 12, 31))
        self.assertEqual(latest("in March"), date(2027, 3, 31))
        self.assertEqual(latest("December 8, 2027"), date(2027, 12, 31))
        # ... but "may" and "march" as ordinary words are not months.
        self.assertIsNone(latest("talks may resume"))
        self.assertIsNone(latest("a protest march"))
        self.assertEqual(R.CAL.resolve_timing("Thursday", [thursday]).exact, date(2026, 12, 3))

    def test_today_or_tomorrow_as_the_start_of_a_count(self):
        thursday = date(2026, 11, 26)
        timing = lambda text: R.CAL.resolve_timing(text, [thursday])  # noqa: E731
        # The count runs from that day - the phrase never means the day itself.
        self.assertEqual(timing("30 days from today").exact, date(2026, 12, 26))
        self.assertEqual(timing("a week from today").exact, date(2026, 12, 3))
        self.assertEqual(timing("a week from tomorrow").exact, date(2026, 12, 4))
        self.assertEqual(timing("two days from now").exact, date(2026, 11, 28))
        self.assertEqual(timing("within 30 days from today").latest, date(2026, 12, 26))
        self.assertEqual(timing("بعد أسبوع من اليوم").exact, date(2026, 12, 3))
        self.assertEqual(timing("خلال 30 يوما من اليوم").latest, date(2026, 12, 26))
        self.assertEqual(timing("بعد يومين من الغد").exact, date(2026, 11, 29))
        # Counted from something in the story, not from the article: no reading.
        self.assertEqual(timing("the next day"), R.CAL.Timing())
        self.assertEqual(timing("اليوم التالي"), R.CAL.Timing())
        # With no count beside it, today/tomorrow is still that day.
        self.assertEqual(timing("starting from today").exact, thursday)
        self.assertEqual(timing("tomorrow").exact, date(2026, 11, 27))
        self.assertEqual(timing("the day after tomorrow").exact, date(2026, 11, 28))
        self.assertEqual(timing("a three-day strike starting from tomorrow").exact, date(2026, 11, 27))

    def test_counts_spelled_out_or_in_months_from_today(self):
        thursday = date(2026, 11, 26)
        timing = lambda text: R.CAL.resolve_timing(text, [thursday])  # noqa: E731
        # Months by the calendar, number words past seven, Arabic number words.
        self.assertEqual(timing("a month from today").exact, date(2026, 12, 26))
        self.assertEqual(timing("fourteen days from today").exact, date(2026, 12, 10))
        self.assertEqual(timing("30 days after today").exact, date(2026, 12, 26))
        self.assertEqual(timing("two days after tomorrow").exact, date(2026, 11, 29))
        self.assertEqual(timing("within 30 days of today").latest, date(2026, 12, 26))
        self.assertEqual(timing("بعد ثلاثة أيام من اليوم").exact, date(2026, 11, 29))
        self.assertEqual(timing("بعد عشرة أيام من اليوم").exact, date(2026, 12, 6))
        self.assertEqual(timing("بعد شهر من اليوم").exact, date(2026, 12, 26))
        self.assertEqual(timing("بعد 3 أشهر من اليوم").exact, date(2027, 2, 26))
        self.assertEqual(timing("بعد ثلاثة اسابيع من اليوم").exact, date(2026, 12, 17))
        self.assertEqual(timing("خلال ثلاثين يوما من تاريخ اليوم").latest, date(2026, 12, 26))
        self.assertEqual(timing("خلال شهر من الآن").latest, date(2026, 12, 26))
        self.assertEqual(timing("بعد ثلاثة أيام").exact, date(2026, 11, 29))
        # A count it can't read beside today: no reading at all, never today itself.
        for text in ("eighteen days from today", "a few days from today", "a year from today"):
            self.assertEqual(timing(text), R.CAL.Timing(), text)
        # "30-day" describes the truce, it isn't a count from today: the truce starts today.
        self.assertEqual(timing("a 30-day truce from today").exact, thursday)
        # Nor one that is only the end of a bigger number: 15 days is not 10, 21 is not 1.
        for text in ("بعد خمسة عشر يوما من اليوم", "خلال خمسة عشر يوما من اليوم", "بعد أحد عشر يوما من اليوم",
                     "بعد واحد وعشرين يوما من اليوم", "twenty-one days from today", "twenty one days from today",
                     "within twenty-one days of today", "thirty-five days from today", "72 hrs from now"):
            self.assertEqual(timing(text), R.CAL.Timing(), text)
        self.assertEqual(timing("forty-five days from today").exact, date(2027, 1, 10))
        self.assertEqual(timing("بعد عشرين يوما من اليوم").exact, date(2026, 12, 16))
        # A clock time beside the reference is not a count: still that day.
        self.assertEqual(timing("starting from tomorrow at 6 am").exact, date(2026, 11, 27))
        self.assertEqual(timing("starting from tonight at 8 pm").exact, thursday)
        self.assertEqual(timing("اعتبارا من الغد عند الساعة 6 صباحا").exact, date(2026, 11, 27))

    def test_compound_counts_and_clock_times_through_validation(self):
        rows = [row(7, "Armed groups and strike", "Armed groups must hand over weapons; a general strike begins.",
                    day="2026-11-11")]

        def validate(date_text, day=""):
            return R.validate_calendar({"events": [{"date": day, "date_text": date_text, "kind": "deadline",
                                                    "title": "Armed groups hand over weapons", "evidence_ids": [7]}]},
                                       rows, WEEK.end)
        # 15 days is not read as 10: the model's own day stands, uncorrected.
        for text in ("بعد خمسة عشر يوما من اليوم", "خلال خمسة عشر يوما من اليوم"):
            out, validation = validate(text, "2026-11-26")
            self.assertEqual([e["date"] for e in out["events"]], ["2026-11-26"], text)
            self.assertEqual(validation["dates_corrected"], 0, text)
        # "twenty-one days" left undated by the model is kept undated, not read as tomorrow and dropped.
        out, validation = validate("twenty-one days from today")
        self.assertEqual([e["date"] for e in out["events"]], [None])
        self.assertEqual(validation["expired_events"], 0)
        # A strike "from tomorrow at 6 am" in a Wednesday article was Thursday: past by the cutoff.
        out, validation = validate("starting from tomorrow at 6 am")
        self.assertEqual((out["events"], validation["expired_events"]), ([], 1))

    def test_a_duration_after_today_or_tomorrow_is_not_when_the_event_is(self):
        thursday = date(2026, 11, 26)
        timing = lambda text: R.CAL.resolve_timing(text, [thursday])  # noqa: E731
        # How long it lasts, not when: the strike starts tomorrow.
        for text in ("a general strike from tomorrow for three days", "إضراب عام اعتبارا من الغد لمدة ثلاثة أيام",
                     "a general strike from tomorrow for 48 hours", "a curfew from tomorrow for 3 nights"):
            self.assertEqual(timing(text).exact, date(2026, 11, 27), text)
        self.assertEqual(timing("هدنة من اليوم لمدة 30 يوما").exact, thursday)
        # ... wherever the duration sits: before the reference it is still how long, not when.
        for text in ("a strike for three days from tomorrow", "إضراب لمدة ثلاثة أيام اعتبارا من الغد",
                     "a strike lasting three days from tomorrow", "a three day strike from tomorrow",
                     "a week-long strike from tomorrow", "إضراب على مدى ثلاثة أيام اعتبارا من الغد",
                     "حظر تجول طوال ثلاثة أيام من الغد", "لمدة يومين من الغد"):
            self.assertEqual(timing(text).exact, date(2026, 11, 27), text)
        self.assertEqual(timing("a truce for 30 days from today").exact, thursday)
        # A bare count before the reference still counts from it, and so does one the event is moved by.
        self.assertEqual(timing("armed groups have 30 days from today").exact, date(2026, 12, 26))
        self.assertEqual(timing("the vote is set for 30 days from today").exact, date(2026, 12, 26))
        self.assertEqual(timing("talks postponed for three days from today").exact, date(2026, 11, 29))
        self.assertEqual(timing("بعد مدة ثلاثة أيام من اليوم").exact, date(2026, 11, 29))

        rows = [row(7, "General strike called", "Unions called a general strike across the country.",
                    day="2026-11-12")]

        def validate(date_text, day=""):
            return R.validate_calendar({"events": [{"date": day, "date_text": date_text, "kind": "other",
                                                    "title": "General strike across the country",
                                                    "evidence_ids": [7]}]}, rows, WEEK.end)
        # It began on Friday 11-13, before the cutoff: not moved past it, but dropped as no longer to come.
        for text in ("a general strike from tomorrow for three days", "إضراب عام اعتبارا من الغد لمدة ثلاثة أيام"):
            out, validation = validate(text, "2026-11-13")
            self.assertEqual((out["events"], validation["expired_events"], validation["dates_corrected"]),
                             ([], 1, 0), text)
        # Left undated, a strike that began before the cutoff is filled in and dropped, not listed as upcoming.
        out, validation = validate("a general strike from tomorrow for 48 hours")
        self.assertEqual((out["events"], validation["expired_events"]), ([], 1))
        # The duration before the reference: the model's 11-13 is not moved to 11-16 and listed as to come.
        for text in ("إضراب لمدة ثلاثة أيام اعتبارا من الغد", "a strike for three days from tomorrow"):
            out, validation = validate(text, "2026-11-13")
            self.assertEqual((out["events"], validation["expired_events"], validation["dates_corrected"]),
                             ([], 1, 0), text)

    def test_a_year_written_as_aam_from_today(self):
        thursday = date(2026, 11, 26)
        timing = lambda text: R.CAL.resolve_timing(text, [thursday])  # noqa: E731
        # "عام" used as a count it can't read: no reading, never today itself.
        for text in ("بعد عام من اليوم", "خلال عام من اليوم", "مهلة عام من اليوم", "عام واحد من اليوم",
                     "بعد عشرين عاما من اليوم"):
            self.assertEqual(timing(text), R.CAL.Timing(), text)
        # ... but "إضراب عام" is a general strike, not a year.
        self.assertEqual(timing("إضراب عام اعتبارا من الغد").exact, date(2026, 11, 27))
        self.assertEqual(timing("إضرابا عاما اعتبارا من الغد").exact, date(2026, 11, 27))

        rows = [row(7, "Weapons deadline", "Armed groups must hand over their weapons.", day="2026-11-12")]
        out, validation = R.validate_calendar({"events": [{"date": "", "date_text": "بعد عام من اليوم",
                                                           "kind": "deadline", "title": "Weapons handover deadline",
                                                           "evidence_ids": [7]}]}, rows, WEEK.end)
        # Left undated by the model, a year-out deadline is kept undated, not filled with today and dropped.
        self.assertEqual([e["date"] for e in out["events"]], [None])
        self.assertEqual(validation["expired_events"], 0)

    def test_a_count_that_measures_a_deadline_is_when_it_falls(self):
        thursday = date(2026, 11, 26)
        timing = lambda text, kind=None: R.CAL.resolve_timing(text, [thursday], kind=kind)  # noqa: E731
        # A deadline's day is the end of its count, not how long something lasts.
        for text, day in (("a deadline for 10 days from today", date(2026, 12, 6)),
                          ("an ultimatum for 30 days from today", date(2026, 12, 26)),
                          ("a grace period for 30 days from today", date(2026, 12, 26)),
                          ("deadline extended for 30 days from today", date(2026, 12, 26)),
                          ("a 30 day deadline from today", date(2026, 12, 26)),
                          ("a 30-day ultimatum from today", date(2026, 12, 26)),
                          ("a 2 week deadline from today", date(2026, 12, 10)),
                          ("منح مهلة لمدة 30 يوما اعتبارا من اليوم", date(2026, 12, 26)),
                          ("مهلة لمدة أسبوع اعتبارا من اليوم", date(2026, 12, 3)),
                          ("تمديد لمدة شهر من اليوم", date(2026, 12, 26))):
            self.assertEqual(timing(text).exact, day, text)
        # Only number words between "for" and the unit: this "for" is not a duration.
        self.assertEqual(timing("the plan calls for elections 30 days from today").exact, date(2026, 12, 26))
        # An event the model calls a deadline: a count before the reference is never how long it lasts.
        self.assertEqual(timing("the deal runs for 30 days from today", "deadline").exact, date(2026, 12, 26))
        self.assertEqual(timing("the deal runs for 30 days from today").exact, thursday)
        # Durations of the event itself still are: the strike starts tomorrow.
        for text in ("a strike for the next three days from tomorrow", "a strike for another two days from tomorrow",
                     "a strike for three consecutive days from tomorrow", "a strike for a full week from tomorrow",
                     "a one-day strike from tomorrow", "a 1-day strike from tomorrow",
                     "a one day strike from tomorrow"):
            self.assertEqual(timing(text).exact, date(2026, 11, 27), text)
        for text in ("a curfew for two whole weeks from today", "a one-week truce from today",
                     "a one-month curfew from today"):
            self.assertEqual(timing(text).exact, thursday, text)
        # ... but a one-week deadline is still when it falls.
        self.assertEqual(timing("a one-week deadline from today").exact, date(2026, 12, 3))
        self.assertEqual(timing("a one-week grace period from today").exact, date(2026, 12, 3))

        # A one-day strike dated on the cutoff by the model is not moved past it and listed as to come.
        strike = [row(8, "General strike called", "Unions called a one-day general strike.", day="2026-11-14")]
        out, validation = R.validate_calendar({"events": [{"date": "2026-11-15", "kind": "other",
                                                           "date_text": "a one-day general strike from tomorrow",
                                                           "title": "One-day general strike",
                                                           "evidence_ids": [8]}]}, strike, WEEK.end)
        self.assertEqual((out["events"], validation["expired_events"], validation["dates_corrected"]), ([], 1, 0))

        rows = [row(7, "Weapons deadline", "Armed groups were given a deadline to hand over their weapons.",
                    day="2026-11-12")]
        for text, kind, day in (("a deadline for 10 days from today", "deadline", "2026-11-22"),
                                ("منح مهلة لمدة 30 يوما اعتبارا من اليوم", "deadline", "2026-12-12"),
                                ("a 30 day deadline from today", "other", "2026-12-12"),
                                ("the plan calls for elections 30 days from today", "election", "2026-12-12")):
            out, validation = R.validate_calendar({"events": [{"date": "", "date_text": text, "kind": kind,
                                                               "title": "Weapons handover deadline",
                                                               "evidence_ids": [7]}]}, rows, WEEK.end)
            # Left undated by the model, filled with the deadline's own day and kept - not today, dropped.
            self.assertEqual([e["date"] for e in out["events"]], [day], text)
            self.assertEqual((validation["expired_events"], validation["dates_filled"]), (0, 1), text)

    def test_a_correction_never_moves_a_future_day_into_the_past(self):
        rows = [row(7, "Government sets deadline for armed groups",
                    "Armed groups have 30 days starting today to hand over their weapons.", day="2026-11-12")]
        previous = previous_with_calendar([cal_event("Weapons handover deadline for armed groups", [3],
                                                     day="2026-12-12", kind="deadline")])
        carried = R.carried_events(previous, WEEK.end)
        for date_text in ("30 days starting today", "a month from today", "بعد ثلاثة أيام من اليوم",
                          "fourteen days from today", "within 30 days of today", "eighteen days from today"):
            out, validation = R.validate_calendar({"events": [
                {"date": "2026-12-12", "date_text": date_text, "kind": "deadline", "previous_id": "P1",
                 "title": "Deadline for armed groups to hand over weapons", "evidence_ids": [7]},
            ]}, rows, WEEK.end, carried=carried)
            # Kept as the update of last week's entry, on a day still to come.
            self.assertEqual([(e["title"], e.get("carried")) for e in out["events"]],
                             [("Deadline for armed groups to hand over weapons", False)], date_text)
            self.assertGreater(out["events"][0]["date"], WEEK.end.isoformat(), date_text)
            self.assertEqual(validation["expired_events"], 0, date_text)
        # "30 days starting today" reads as the article's day: refused rather than applied.
        _, validation = R.validate_calendar({"events": [
            {"date": "2026-12-12", "date_text": "30 days starting today", "kind": "deadline",
             "title": "Deadline for armed groups to hand over weapons", "evidence_ids": [7]},
        ]}, rows, WEEK.end)
        self.assertEqual((validation["corrections_refused"], validation["dates_corrected"]), (1, 0))

    def test_calendar_keeps_events_counted_from_today(self):
        rows = [row(7, "Government sets deadline for armed groups",
                    "Armed groups have 30 days from today to hand over their weapons. The cabinet will discuss "
                    "the handover plan a week from today, and the army is to deploy to border crossings the next day.",
                    day="2026-11-12")]
        previous = previous_with_calendar([cal_event("Weapons handover deadline for armed groups", [3],
                                                     day="2026-12-12", kind="deadline")])
        carried = R.carried_events(previous, WEEK.end)
        out, validation = R.validate_calendar({"events": [
            {"date": "2026-12-12", "date_text": "30 days from today", "kind": "deadline", "previous_id": "P1",
             "title": "Deadline for armed groups to hand over weapons", "evidence_ids": [7]},
            {"date": "", "date_text": "a week from today", "kind": "session",
             "title": "Cabinet discusses the handover plan", "evidence_ids": [7]},
            {"date": "", "date_text": "اليوم التالي", "kind": "other",
             "title": "Army deploys to border crossings", "evidence_ids": [7]},
        ]}, rows, WEEK.end, carried=carried)
        by_title = {e["title"]: e for e in out["events"]}
        # Last week's entry is updated, not dropped as expired nor listed twice.
        self.assertEqual(set(by_title), {"Deadline for armed groups to hand over weapons",
                                         "Cabinet discusses the handover plan", "Army deploys to border crossings"})
        self.assertEqual(by_title["Deadline for armed groups to hand over weapons"]["date"], "2026-12-12")
        self.assertEqual(by_title["Cabinet discusses the handover plan"]["date"], "2026-11-19")
        self.assertIsNone(by_title["Army deploys to border crossings"]["date"])
        self.assertEqual((validation["expired_events"], validation["dates_corrected"], validation["carried_updated"],
                          validation["carried_kept"]), (0, 0, 1, 0))


# --- calendar: status, continuity, merging, ranking, names ------------------------------


def cal_event(title, ids, *, day="2026-11-20", date_text="", kind="session", status="scheduled", **extra):
    return {"date": day, "date_text": date_text, "title": title, "kind": kind, "status": status,
            "evidence_ids": ids, **extra}


def previous_with_calendar(events, *, after="2026-11-08", articles=None):
    return {"id": 3, "output": {"calendar": {"status": "written", "after": after, "events": events},
                                "articles": articles or {}}}


class CalendarContinuityTests(unittest.TestCase):
    def test_status_is_normalized_and_a_condition_kept_only_where_it_applies(self):
        rows = [row(7, "Parliament session", "Parliament will meet on the budget and the electoral law.",
                    day="2026-11-12"),
                row(8, "Port strike threat", "Dockers threatened a strike on the port.", day="2026-11-12")]
        out, _ = R.validate_calendar({"events": [
            cal_event("Parliament budget session", [7], status="Planned", condition="if quorum"),
            cal_event("Strike on the port threatened", [8], day="2026-11-21", kind="other", status="threat",
                      condition="if the talks fail"),
            cal_event("Parliament vote on electoral law", [7], day="2026-11-22", status="maybe-later"),
        ]}, rows, WEEK.end)
        by_title = {e["title"]: e for e in out["events"]}
        self.assertEqual(by_title["Parliament budget session"]["status"], "scheduled")
        self.assertIsNone(by_title["Parliament budget session"]["condition"])
        self.assertEqual(by_title["Strike on the port threatened"]["status"], "threatened")
        self.assertEqual(by_title["Strike on the port threatened"]["condition"], "if the talks fail")
        self.assertEqual(by_title["Parliament vote on electoral law"]["status"], "expected")

    def test_last_weeks_events_still_to_come_are_carried(self):
        previous = previous_with_calendar([
            cal_event("Budget session", [1], day="2026-11-20"),                       # after the cutoff
            cal_event("Envoy visit", [1], day="2026-11-12", kind="visit"),            # inside the week: checked
            cal_event("Summit", [1], day="2026-11-25", kind="summit", status="cancelled"),
            cal_event("Elections", [2], day=None, date_text="next month", kind="election"),  # by 12-31
            cal_event("Talks", [2], day=None, date_text="soon", kind="talks"),         # no last day
            cal_event("Hearing", [2], day=None, date_text="this week", kind="court"),  # ran out 11-08
        ], articles={"1": {"published": "2026-11-05"}, "2": {"published": "2026-11-06"}})
        carried = R.carried_events(previous, WEEK.end)
        self.assertEqual([(e["previous_id"], e["title"]) for e in carried], [("P1", "Budget session"),
                                                                             ("P2", "Elections")])
        self.assertTrue(all(e["carried"] for e in carried))
        checked = R.check_back_events(previous, WEEK.end)
        self.assertEqual([e["title"] for e in checked], ["Envoy visit"])
        # A mid-week report: its cutoff is earlier, so an event later that week is still carried.
        self.assertEqual([e["title"] for e in R.carried_events(previous, date(2026, 11, 11))][:2],
                         ["Budget session", "Envoy visit"])

    def test_an_update_replaces_the_carried_event_and_the_rest_stay(self):
        carried = R.carried_events(previous_with_calendar([
            cal_event("Budget session in parliament", [1], day="2026-11-20", actor="Parliament"),
            cal_event("Envoy visit to Beirut", [2], day="2026-11-21", kind="visit"),
            cal_event("Cabinet meeting on wages", [3], day="2026-11-22"),
        ]), WEEK.end)
        rows = [row(7, "Budget session postponed", "The budget session was postponed a week.", day="2026-11-14"),
                row(8, "Cabinet wages", "The cabinet will no longer meet on wages.", day="2026-11-14")]
        out, validation = R.validate_calendar({"events": [
            cal_event("Budget session in parliament postponed", [7], day="2026-11-27", status="postponed",
                      previous_id="P1"),
            # Moved into the past by this week's news: the carried entry goes too.
            cal_event("Cabinet meeting on wages", [8], day="2026-11-13", previous_id="p3"),
        ]}, rows, WEEK.end, carried=carried)
        by_title = {e["title"]: e for e in out["events"]}
        self.assertEqual(set(by_title), {"Budget session in parliament postponed", "Envoy visit to Beirut"})
        updated = by_title["Budget session in parliament postponed"]
        self.assertEqual((updated["date"], updated["status"], updated["evidence_ids"]), ("2026-11-27", "postponed", [7, 1]))
        self.assertFalse(updated["carried"])
        self.assertEqual(updated["actor"], "Parliament")
        self.assertTrue(by_title["Envoy visit to Beirut"]["carried"])
        self.assertEqual((validation["carried_updated"], validation["carried_kept"]), (1, 1))

    def test_the_same_event_listed_twice_is_merged_in_code(self):
        rows = [row(7, "Aoun to visit Paris", "President Aoun will visit Paris.", day="2026-11-12"),
                row(8, "Aoun Paris trip", "Aoun travels to Paris on Friday.", day="2026-11-13")]
        out, validation = R.validate_calendar({"events": [
            cal_event("Aoun visits Paris", [7], kind="visit", actor="Joseph Aoun"),
            cal_event("President Aoun's Paris visit", [8], kind="visit", actor="Aoun"),
            cal_event("Aoun visits Cairo", [8], day="2026-11-21", kind="visit"),
        ]}, rows, WEEK.end)
        self.assertEqual(validation["merged_events"], 1)
        paris = [e for e in out["events"] if "Paris" in e["title"]]
        self.assertEqual(len(paris), 1)
        self.assertEqual(sorted(paris[0]["evidence_ids"]), [7, 8])
        self.assertEqual(paris[0]["outlets"], 2)  # two uploaded documents, no shared identity

    def test_the_most_important_events_are_kept_then_sorted_by_day(self):
        rows = [row(i, f"Minor item number{i}", f"Article {i} on major parliament election.", day="2026-11-12")
                for i in range(1, 16)]
        events = [cal_event(f"Minor item number{i} meeting", [i], day=f"2026-11-{15 + i}") for i in range(1, 15)]
        # The latest one is reported by three outlets and concerns Lebanon.
        events.append(cal_event("Major parliament election session", [13, 14, 15], day="2026-11-30"))
        out, validation = R.validate_calendar({"events": events}, rows, WEEK.end, focus_ids={15})
        titles = [e["title"] for e in out["events"]]
        self.assertEqual(len(titles), R.MAX_CALENDAR_EVENTS)
        self.assertIn("Major parliament election session", titles)
        self.assertEqual(validation["ranked_out"], len(events) - R.MAX_CALENDAR_EVENTS)
        days = [e["date"] for e in out["events"]]
        self.assertEqual(days, sorted(days))
        self.assertTrue(next(e for e in out["events"] if e["title"].startswith("Major"))["focus"])

    def test_check_back_verdicts_need_a_citation(self):
        out, validation = R.validate_checks({"checks": [
            {"id": "K1", "verdict": "took place", "evidence_ids": [5]},
            {"id": "K2", "verdict": "did_not_happen", "evidence_ids": []},   # silence isn't news
            {"id": "K3", "verdict": "postponed", "evidence_ids": [9]},       # not shown for K3
        ]}, ["K1", "K2", "K3", "K4"], {"K1": {5}, "K2": {6}, "K3": {7}, "K4": {8}})
        self.assertEqual(out["K1"]["verdict"], "happened")
        self.assertEqual(out["K2"]["verdict"], "cannot_tell")
        self.assertEqual(out["K3"]["verdict"], "cannot_tell")
        self.assertEqual(out["K4"]["verdict"], "cannot_tell")
        self.assertEqual((validation["unsupported"], validation["missing"]), (2, 1))

    def test_check_calendar_judges_due_events_against_later_articles(self):
        previous = previous_with_calendar([
            cal_event("Budget session in parliament", [1], day="2026-11-12", actor="Parliament"),
            cal_event("Envoy visit to Damascus", [2], day="2026-11-13", kind="visit"),
        ], articles={"1": {"title": "Budget session set", "published": "2026-11-05"},
                     "2": {"title": "Envoy to visit", "published": "2026-11-05"}})
        rows = [row(1, "Budget session set", "Parliament will debate the budget.", day="2026-11-05"),
                row(7, "Parliament holds budget session", "Parliament debated the budget session.",
                    day="2026-11-12"),
                row(8, "Football", "A match.", day="2026-11-13")]
        plan = {"calendar_check": R.check_back_events(previous, WEEK.end), "calendar_cutoff": WEEK.end,
                "previous": previous, "judge_rows": rows}
        prompts = []

        def model(system, user):
            prompts.append(user)
            return {"checks": [{"id": "K1", "verdict": "happened", "explanation": "It was held.",
                                "evidence_ids": [7]}]}

        with patch.object(R, "_call_model", side_effect=model):
            section, validation = R.check_calendar(plan)
        self.assertEqual(len(prompts), 1)
        self.assertNotIn("E1]", prompts[0])  # the announcing article is never shown as the outcome
        items = {item["title"]: item for item in section["items"]}
        self.assertEqual(items["Budget session in parliament"]["verdict"], "happened")
        self.assertEqual(items["Budget session in parliament"]["announced_ids"], [1])
        self.assertEqual(items["Envoy visit to Damascus"]["verdict"], "cannot_tell")  # nothing about it
        self.assertEqual(section["tally"]["happened"], 1)
        self.assertEqual(R._cited_ids({"calendar": {"check_back": section}}), {1, 2, 7})

    def test_no_due_events_makes_no_call(self):
        with patch.object(R, "_call_model", side_effect=AssertionError("no call")):
            section, _ = R.check_calendar({"calendar_check": [], "calendar_cutoff": WEEK.end, "judge_rows": []})
        self.assertEqual(section["status"], "no_coverage")

    def test_carried_events_alone_are_listed_without_a_call(self):
        carried = R.carried_events(previous_with_calendar([cal_event("Budget session", [1], day="2026-11-20")]),
                                   WEEK.end)
        plan = {"week": WEEK, "calendar_cutoff": WEEK.end, "calendar_articles": [], "calendar_carried": carried}
        with patch.object(R, "_call_model", side_effect=AssertionError("no call")):
            section, validation = R.write_calendar(PROJECT, plan)
        self.assertEqual(section["status"], "written")
        self.assertEqual([e["title"] for e in section["events"]], ["Budget session"])
        self.assertFalse(validation["model_called"])

    def test_canonical_names_come_from_the_registries(self):
        class Place:
            place_key = "geonames:1"

        class Geocoder:
            def resolve(self, name, parent_hint=None, country_hint=None):
                ok = name == "Baabda" and country_hint == "Lebanon"
                return SimpleNamespace(place=Place() if ok else None, confidence=0.9 if ok else 0.0)

            def display_label(self, place, locale):
                return "بعبدا" if locale == "ar" else "Baabda"

        events = [{"title": "Rally", "actor": "Hizbullah", "where": "Baabda, Lebanon"},
                  {"title": "Talks", "actor": "Some committee", "where": "Nowhere"}]
        with patch.object(R, "_place_geocoder", return_value=Geocoder()):
            counts = R.attach_canonical_names(events)
        self.assertEqual(counts, {"actors_resolved": 1, "places_resolved": 1})
        self.assertEqual((events[0]["actor"], events[0]["actor_written"], events[0]["actor_key"]),
                         ("Hezbollah", "Hizbullah", "hezbollah"))
        self.assertTrue(events[0]["actor_ar"])
        self.assertEqual((events[0]["where"], events[0]["where_ar"], events[0]["place_key"]),
                         ("Baabda", "بعبدا", "geonames:1"))
        self.assertEqual(events[1]["actor"], "Some committee")
        self.assertNotIn("actor_key", events[1])
        # Registry names are set in the locale, never sent to be translated.
        output = {"calendar": {"events": events}, "articles": {}}
        paths = R._text_paths(output, "ar")
        self.assertNotIn("calendar.events.0.actor", paths)
        self.assertNotIn("calendar.events.0.where", paths)
        self.assertIn("calendar.events.1.actor", paths)
        with patch.object(N, "translate_texts", side_effect=lambda paths, *a, **k: {p: f"AR {v}" for p, v in paths.items()}):
            translated = R.translate_output(output, "ar")
        self.assertEqual(translated["calendar"]["events"][0]["actor"], events[0]["actor_ar"])
        self.assertEqual(translated["calendar"]["events"][0]["where"], "بعبدا")
        self.assertEqual(translated["calendar"]["events"][1]["actor"], "AR Some committee")

    def test_the_articles_index_keeps_last_weeks_announcements(self):
        previous = previous_with_calendar([], articles={"1": {"id": 1, "title": "Old", "published": "2026-11-05"}})
        plan = {"editions": {}, "judge_rows": [], "previous": previous}
        output = {"calendar": {"events": [cal_event("Budget session", [1], carried=True)]}}
        self.assertEqual(R.articles_index(plan, output)["1"]["title"], "Old")


# --- scenarios -------------------------------------------------------------------------


def scenarios_section(day: date):
    return {"status": "written", "window_start": (day + timedelta(days=1)).isoformat(),
            "window_end": (day + timedelta(days=7)).isoformat(), "outlook": "Tense.", "scenarios": [
                {"kind": kind, "title": f"{kind} title", "narrative": "Strikes on the south continue.",
                 "likelihood": "strong" if kind == "baseline" else "moderate", "triggers": ["strike"],
                 "indicators": ["casualties"], "evidence_ids": [1]}
                for kind in N.SCENARIO_KINDS]}


def edition(edition_id: int, day: date, *, ids=(1,)):
    point = {"aspect": "security", "text": "Strikes hit the south.", "evidence_ids": list(ids)}
    written = {"status": "written", "headline": f"Headline {day}", "summary": "Summary.", "points": [point]}
    return {
        "id": edition_id, "project_id": 1, "edition_date": day, "period": "day", "status": "success",
        "finished_at": NOW, "input_provenance": {"coverage": {"day_articles": 3}},
        "output": {"nation": None, "sections": {
            "nation": {"status": "not_configured"}, "lebanon": dict(written),
            "regional": {"status": "written", "subsections": [{"key": "yemen", "label": "Yemen", **written}]},
            "lebanon_impact": {"status": "no_coverage"}, "scenarios": scenarios_section(day)},
            "articles": {str(i): {"id": i, "title": f"Article {i}", "summary": "s", "published": day.isoformat()}
                         for i in ids}},
    }


class ScenarioTests(unittest.TestCase):
    def test_jobs_include_last_weeks_open_scenarios(self):
        editions = {date(2026, 11, 10): edition(5, date(2026, 11, 10))}
        previous = {"id": 3, "output": {"scenario_review": {"items": [
            {"edition_id": 2, "edition_date": "2026-11-06", "window_start": "2026-11-07", "window_end": "2026-11-13",
             "scenarios": [{"kind": "baseline", "title": "t", "verdict": "not_yet"},
                           {"kind": "escalation", "title": "e", "verdict": "happened"}]},
            {"edition_id": 1, "edition_date": "2026-11-01", "window_start": "2026-11-02", "window_end": "2026-11-08",
             "scenarios": [{"kind": "baseline", "title": "old", "verdict": "not_yet"}]},
        ]}}}
        jobs = R.judge_jobs(WEEK, editions, previous)
        self.assertEqual([(j["edition_id"], j["carried"]) for j in jobs], [(2, True), (5, False)])
        self.assertEqual([s["kind"] for s in jobs[0]["scenarios"]], ["baseline"])

    def test_a_scenario_window_not_started_is_pending(self):
        job = R.judge_jobs(WEEK, {date(2026, 11, 15): edition(9, date(2026, 11, 15))}, None)[0]
        start, last, closed = R.judge_window(job, WEEK.end)
        self.assertGreater(start, last)
        self.assertFalse(closed)

    def test_a_running_week_never_closes_a_window_that_hasnt_ended(self):
        # Thursday of the running week: a carried scenario whose window ends
        # on Saturday is still open, with or without articles.
        previous = {"id": 3, "output": {"scenario_review": {"items": [
            {"edition_id": 2, "edition_date": "2026-11-07", "window_start": "2026-11-08", "window_end": "2026-11-14",
             "scenarios": [{"kind": "escalation", "title": "e", "likelihood": "strong", "verdict": "not_yet"}]},
        ]}}}
        today = date(2026, 11, 12)
        self.assertEqual(R.judge_cutoff(WEEK, today), date(2026, 11, 11))
        self.assertEqual(R.judge_cutoff(WEEK, WEEK.end + timedelta(days=1)), WEEK.end)
        plan = {"week": WEEK, "today": today, "judge_jobs": R.judge_jobs(WEEK, {}, previous), "judge_rows": []}
        review, _ = R.judge_scenarios(plan)
        item = review["items"][0]
        self.assertFalse(item["window_closed"])
        self.assertEqual(item["scenarios"][0]["verdict"], "not_yet")
        self.assertEqual(review["cutoff"], "2026-11-11")
        self.assertEqual(R.misses(review)["items"], [])

    def test_a_scenario_left_open_mid_week_is_carried_and_settled_next_week(self):
        # A report written on Thursday leaves Tuesday's scenario (window ends
        # Saturday, inside the week) not_yet; next week's report must judge
        # it again - closed by then - rather than drop it.
        ed = edition(5, date(2026, 11, 10))
        ed["output"]["sections"]["scenarios"].update(window_start="2026-11-11", window_end="2026-11-14")
        plan = {"week": WEEK, "today": date(2026, 11, 12),
                "judge_jobs": R.judge_jobs(WEEK, {date(2026, 11, 10): ed}, None), "judge_rows": []}
        review, _ = R.judge_scenarios(plan)
        self.assertEqual(review["cutoff"], "2026-11-11")
        self.assertTrue(all(s["verdict"] == "not_yet" for s in review["items"][0]["scenarios"]))

        previous = {"id": 9, "output": {"scenario_review": review}}
        nxt = N.Period("week", WEEK.start + timedelta(days=7))
        jobs = R.judge_jobs(nxt, {}, previous)
        self.assertEqual([(j["window_end"], j["carried"]) for j in jobs], [("2026-11-14", True)])
        later, _ = R.judge_scenarios({"week": nxt, "today": nxt.end + timedelta(days=1),
                                      "judge_jobs": jobs, "judge_rows": []})
        self.assertTrue(later["items"][0]["window_closed"])
        self.assertTrue(all(s["verdict"] == "did_not_happen" for s in later["items"][0]["scenarios"]))

    def test_a_full_week_report_does_not_carry_windows_it_already_closed(self):
        previous = {"id": 3, "output": {"scenario_review": {"cutoff": WEEK.end.isoformat(), "items": [
            {"edition_id": 2, "edition_date": "2026-11-10", "window_start": "2026-11-11", "window_end": "2026-11-14",
             "scenarios": [{"kind": "baseline", "title": "b", "likelihood": "limited", "verdict": "not_yet"}]},
            {"edition_id": 4, "edition_date": "2026-11-14", "window_start": "2026-11-15", "window_end": "2026-11-21",
             "scenarios": [{"kind": "baseline", "title": "b", "likelihood": "limited", "verdict": "not_yet"}]},
        ]}}}
        jobs = R.judge_jobs(N.Period("week", WEEK.start + timedelta(days=7)), {}, previous)
        self.assertEqual([j["edition_id"] for j in jobs], [4])

    def test_a_carried_window_reads_articles_from_its_own_start(self):
        # Last week's report was written on its Monday (cutoff Sunday 11-08)
        # and left open a window that began 11-07 - before the usual
        # week.start - 7 read; that window's early articles must still count.
        nxt = N.Period("week", WEEK.start + timedelta(days=7))
        previous = {"id": 3, "output": {"scenario_review": {"cutoff": "2026-11-08", "items": [
            {"edition_id": 2, "edition_date": "2026-11-06", "window_start": "2026-11-07", "window_end": "2026-11-13",
             "scenarios": [{"kind": "escalation", "title": "Strikes on the south", "likelihood": "strong",
                            "verdict": "not_yet"}]}]}}}
        stored = [row(1, "Strikes on the south begin", "Strikes hit southern villages.", day="2026-11-07"),
                  row(2, "Too early", "Strikes on the south.", day="2026-11-06")]
        reads = []

        def rows_between(project_id, start, end):
            reads.append((start, end))
            return [r for r in stored if start <= day_of(r) <= end]

        with patch.object(R, "fetch_week_editions", return_value={}), \
             patch.object(R, "previous_report", return_value=previous), \
             patch.object(R, "usable_rows_between", side_effect=rows_between), \
             patch.object(R, "fetch_article_texts", return_value={}), \
             patch.object(R.S, "fetch_event_site_countries", return_value={}), \
             patch.object(R.IND, "fetch_week_incidents", return_value=[]), \
             patch.object(R.N, "fetch_incidents", return_value={}):
            plan = R.build_plan(PROJECT["id"], nxt, today=nxt.end + timedelta(days=1))
        self.assertEqual(reads[0], (date(2026, 11, 7), nxt.end))
        job = plan["judge_jobs"][0]
        self.assertTrue(job["carried"])
        picked = [r["id"] for r in R.judge_articles(job, plan["judge_rows"], nxt.end)]
        self.assertEqual(picked, [1])

    def test_a_mid_week_report_turns_stale_once_its_open_windows_can_be_judged(self):
        row = {"output": {"scenario_review": {"cutoff": "2026-11-11", "items": [
            {"window_end": "2026-11-14", "scenarios": [{"kind": "baseline", "verdict": "not_yet"}]}]}}}
        self.assertFalse(R.cutoff_advanced(row, WEEK, date(2026, 11, 12)))
        self.assertTrue(R.cutoff_advanced(row, WEEK, date(2026, 11, 13)))
        # Nothing left open past the cutoff: no reason to redo it.
        settled = {"output": {"scenario_review": {"cutoff": "2026-11-11", "items": [
            {"window_end": "2026-11-14", "scenarios": [{"kind": "baseline", "verdict": "happened"}]}]}}}
        self.assertFalse(R.cutoff_advanced(settled, WEEK, date(2026, 11, 20)))
        self.assertFalse(R.cutoff_advanced({"output": {}}, WEEK, date(2026, 11, 20)))

    def test_judge_articles_prefers_related_ones_inside_the_window(self):
        job = R.judge_jobs(WEEK, {date(2026, 11, 10): edition(5, date(2026, 11, 10))}, None)[0]
        rows = [row(1, "Strikes on the south continue", "More strikes hit southern villages.", day="2026-11-12"),
                row(2, "Before the window", "Strikes on the south.", day="2026-11-10"),
                row(3, "Football", "A match was played.", day="2026-11-13")]
        picked = [r["id"] for r in R.judge_articles(job, rows, WEEK.end)]
        self.assertIn(1, picked)
        self.assertNotIn(2, picked)

    def test_misses_and_scorecard(self):
        review = {"items": [{"scenarios": [
            {"kind": "baseline", "likelihood": "strong", "verdict": "partly"},
            {"kind": "escalation", "likelihood": "moderate", "verdict": "did_not_happen"},
            {"kind": "de_escalation", "likelihood": "limited", "verdict": "happened"},
        ]}]}
        review["scorecard"] = R.scorecard(review["items"])
        self.assertEqual(review["scorecard"]["score"], 0.5)
        out = R.misses(review)
        self.assertEqual([(m["scenario"], m["reason"]) for m in out["items"]],
                         [(0, "overstated"), (1, "did_not_happen")])


# --- generation ------------------------------------------------------------------------


class FakeStore:
    def __init__(self):
        self.rows, self.translations, self.next_id = {}, {}, 1

    def insert(self, project_id, week, locale, user_id, trigger):
        if any(r["status"] == "running" and r["week_start"] == week.start for r in self.rows.values()):
            return None
        r = {"id": self.next_id, "project_id": project_id, "week_start": week.start, "status": "running",
             "stage": "queued", "trigger": trigger, "created_at": NOW, "started_at": NOW, "heartbeat_at": NOW,
             "finished_at": None}
        self.rows[r["id"]] = r
        self.next_id += 1
        return dict(r)

    def update(self, report_id, **fields):
        if self.rows[report_id]["status"] != "running":
            return False
        for key in R._JSON_COLUMNS:
            if fields.get(key) is not None:
                fields[key] = json.loads(json.dumps(fields[key], default=str))
        self.rows[report_id].update(fields)
        return True

    def find(self, project_id, week, status):
        matches = [r for r in self.rows.values() if r["status"] == status and r["week_start"] == week.start]
        return dict(matches[-1]) if matches else None

    def patches(self):
        return [
            patch.object(R, "_expire_abandoned"),
            patch.object(R, "_insert_running", side_effect=self.insert),
            patch.object(R, "_update", side_effect=self.update),
            patch.object(R, "_fetch_running", side_effect=lambda p, w: self.find(p, w, "running")),
            patch.object(R, "_fetch_latest", side_effect=self.find),
            patch.object(R, "_fetch_by_id", side_effect=lambda p, i: dict(self.rows[i]) if i in self.rows else None),
            patch.object(R, "_load_translation", side_effect=lambda r, l: self.translations.get((r, l))),
            patch.object(R, "_save_translation", side_effect=lambda r, l, c: self.translations.__setitem__((r, l), c)),
            patch.object(R, "_spawn", side_effect=lambda target, name: target()),
            patch.object(R, "_Ticker", side_effect=lambda beat: ExitStack()),
        ]


WEEK_ROWS = [
    row(1, "Strikes hit south Lebanon", "Strikes on the south continue near the border.", day="2026-11-11",
        region="Lebanon", event={"what": "strike", "type": "airstrike_shelling"},
        figures=[{"label": "dollar rate", "value": "89,500 LBP", "kind": "exchange_rate"}]),
    row(2, "Parliament session next week", "The speaker said parliament will hold a session on 2026-11-20.",
        day="2026-11-14", region="Lebanon"),
    row(3, "Houthis target a ship", "A cargo vessel was attacked near Bab el-Mandeb.", day="2026-11-12"),
]


def fake_model(messages, **kwargs):
    system, user = messages[0]["content"], messages[1]["content"]
    if system.startswith(R.TRANSLATION_SYSTEM_PROMPT[:40]):
        batch = json.loads(user.split("\n\n")[0])
        return json.dumps({key: f"AR {value}" for key, value in batch.items()}, ensure_ascii=False)
    cited = [int(n) for n in re.findall(r"E(\d+)", user)] or [1]
    if system == R.SUMMARY_SYSTEM_PROMPT:
        return json.dumps({"headline": "A week of strikes", "summary": "Strikes continued.",
                           "points": [{"aspect": "security", "text": "Strikes hit the south.", "evidence_ids": [1]}]})
    if system == R.CHANGES_SYSTEM_PROMPT:
        candidate = re.search(r"\b(C\d+)\b", user).group(1)
        return json.dumps({"changes": [{"title": "Strikes intensified", "what_changed": "More strikes.",
                                        "why_it_matters": "Displacement.", "significance": "high",
                                        "candidate_ids": [candidate], "evidence_ids": [1]}]})
    if system == R.JUDGE_SYSTEM_PROMPT:
        return json.dumps({"verdicts": [
            {"kind": "baseline", "verdict": "happened", "explanation": "Strikes continued.", "evidence_ids": cited[:1]},
            {"kind": "escalation", "verdict": "did_not_happen", "explanation": "No wider war.", "evidence_ids": []},
            {"kind": "de_escalation", "verdict": "not_yet", "explanation": "No talks.", "evidence_ids": []}]})
    if system == R.CALENDAR_SYSTEM_PROMPT:
        return json.dumps({"events": [{"date": "2026-11-20", "date_text": "", "title": "Parliament session",
                                       "actor": "Speaker", "kind": "session", "where": "Beirut",
                                       "status": "scheduled", "evidence_ids": [2]}]})
    if system == R.CALENDAR_CHECK_SYSTEM_PROMPT:
        return json.dumps({"checks": [{"id": key, "verdict": "happened", "explanation": "It went ahead.",
                                       "evidence_ids": cited[:1]} for key in re.findall(r"\b(K\d+)\b", user)]})
    raise AssertionError(f"unexpected prompt {system[:60]}")


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.store = FakeStore()
        self.editions = {date(2026, 11, 10): edition(5, date(2026, 11, 10), ids=(1, 3)),
                         date(2026, 11, 11): edition(6, date(2026, 11, 11), ids=(1,))}
        self.stack = ExitStack()
        for p in self.store.patches():
            self.stack.enter_context(p)
        self.stack.enter_context(patch.object(R, "fetch_week_editions", side_effect=lambda p, w: dict(self.editions)))
        self.stack.enter_context(patch.object(R, "previous_report", return_value=None))
        self.stack.enter_context(patch.object(R, "usable_rows_between", return_value=WEEK_ROWS))
        self.stack.enter_context(patch.object(R, "fetch_article_texts", side_effect=lambda ids: {
            2: "The speaker said parliament will hold a session. The budget vote is scheduled for 2026-11-24 "
               "after the committee finishes its review."} if 2 in ids else {}))
        self.stack.enter_context(patch.object(R.S, "fetch_event_site_countries", return_value={}))
        self.stack.enter_context(patch.object(R.IND, "fetch_week_incidents", return_value=[]))
        self.stack.enter_context(patch.object(R.N, "fetch_incidents", return_value={}))
        self.stack.enter_context(patch.object(R.N, "today", return_value=TODAY))
        self.stack.enter_context(patch.dict(R._translation_jobs, clear=True))
        self.ensured = []
        self.stack.enter_context(patch.object(R.N, "ensure_edition",
                                              side_effect=lambda project, period, locale: self.ensured.append(period)))

    def tearDown(self):
        self.stack.close()

    def generate(self, locale="en", **kwargs):
        jobs = []
        with patch.object(R, "chat_completion", side_effect=fake_model), \
             patch.object(N, "chat_completion", side_effect=fake_model), \
             patch.object(R, "_spawn", side_effect=lambda target, name: jobs.append(target)):
            started = R.start_generation(PROJECT, week=WEEK, locale=locale, user_id=1, **kwargs)
            jobs.pop(0)()
            for job in jobs:
                job()
        return self.store.rows[started["generation"]["id"]]

    def test_writes_every_section_and_fills_missing_days_first(self):
        saved = self.generate()
        self.assertEqual(saved["status"], "success", saved.get("error"))
        # The five ended days without an edition were asked for (Mon and Tue have one).
        self.assertEqual([p.start for p in self.ensured],
                         [date(2026, 11, 9), date(2026, 11, 12), date(2026, 11, 13), date(2026, 11, 14),
                          date(2026, 11, 15)])
        self.assertEqual(saved["validation"]["unwritten_editions"],
                         ["2026-11-09", "2026-11-12", "2026-11-13", "2026-11-14", "2026-11-15"])
        output = saved["output"]
        self.assertEqual(output["summary"]["status"], "written")
        self.assertEqual(output["changes"]["items"][0]["title"], "Strikes intensified")
        market = {m["key"]: m for m in output["indicators"]["market"]}
        self.assertEqual(market["usd_lbp"]["value"], 89500)
        conflict = {g["key"]: g for g in output["indicators"]["conflict"]}
        self.assertEqual(conflict["lebanon"]["strike_reports"], 1)
        review = output["scenario_review"]
        self.assertEqual([i["edition_id"] for i in review["items"]], [5, 6])
        self.assertEqual(review["items"][0]["scenarios"][0]["verdict"], "happened")
        # Monday's window (11-11..11-17) is still open on Sunday: escalation's uncited miss stays open.
        self.assertEqual(review["items"][0]["scenarios"][1]["verdict"], "not_yet")
        self.assertEqual(output["calendar"]["events"][0]["title"], "Parliament session")
        self.assertEqual(output["missing_days"], ["2026-11-09", "2026-11-12", "2026-11-13", "2026-11-14",
                                                  "2026-11-15"])
        self.assertIn("1", output["articles"])
        self.assertIn("2", output["articles"])

    def test_without_filling_no_edition_is_written(self):
        saved = self.generate(fill_missing=False)
        self.assertEqual(saved["status"], "success")
        self.assertEqual(self.ensured, [])

    def test_a_section_failure_is_contained(self):
        def model(messages, **kwargs):
            if messages[0]["content"] == R.CALENDAR_SYSTEM_PROMPT:
                return "not json"
            return fake_model(messages, **kwargs)
        jobs = []
        with patch.object(R, "chat_completion", side_effect=model), \
             patch.object(R, "_spawn", side_effect=lambda target, name: jobs.append(target)):
            started = R.start_generation(PROJECT, week=WEEK, locale="en", user_id=1, fill_missing=False)
            jobs.pop(0)()
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual(saved["status"], "success")
        self.assertEqual(saved["output"]["calendar"]["status"], "failed")
        self.assertEqual(saved["output"]["summary"]["status"], "written")

    def test_last_weeks_calendar_is_carried_and_checked(self):
        previous = previous_with_calendar([
            cal_event("Strikes on the south near the border expected", [90], day="2026-11-11", kind="other"),
            cal_event("Donor conference for Lebanon", [91], day="2026-11-28", kind="summit"),
        ], articles={"90": {"id": 90, "title": "Strikes on the south border", "published": "2026-11-06"},
                     "91": {"id": 91, "title": "Donor conference", "published": "2026-11-06"}})
        prompts = []

        def model(messages, **kwargs):
            if messages[0]["content"] == R.CALENDAR_SYSTEM_PROMPT:
                prompts.append(messages[1]["content"])
            return fake_model(messages, **kwargs)
        jobs = []
        with patch.object(R, "previous_report", return_value=previous), \
             patch.object(R, "chat_completion", side_effect=model), \
             patch.object(R, "_spawn", side_effect=lambda target, name: jobs.append(target)):
            started = R.start_generation(PROJECT, week=WEEK, locale="en", user_id=1, fill_missing=False)
            jobs.pop(0)()
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual(saved["status"], "success", saved.get("error"))
        self.assertIn("P1 [scheduled, summit] 2026-11-28: Donor conference for Lebanon", prompts[0])
        calendar = saved["output"]["calendar"]
        self.assertEqual([(e["title"], e["carried"]) for e in calendar["events"]],
                         [("Parliament session", False), ("Donor conference for Lebanon", True)])
        checked = calendar["check_back"]["items"]
        self.assertEqual([(c["title"], c["verdict"], c["evidence_ids"]) for c in checked],
                         [("Strikes on the south near the border expected", "happened", [1])])
        # The announcing articles from last week's report are in this one's index.
        self.assertIn("90", saved["output"]["articles"])
        self.assertIn("91", saved["output"]["articles"])

    def test_the_calendar_call_sees_the_body_sentences_that_announce_something(self):
        prompts = []

        def model(messages, **kwargs):
            if messages[0]["content"] == R.CALENDAR_SYSTEM_PROMPT:
                prompts.append(messages[1]["content"])
            return fake_model(messages, **kwargs)
        jobs = []
        with patch.object(R, "chat_completion", side_effect=model), \
             patch.object(R, "_spawn", side_effect=lambda target, name: jobs.append(target)):
            started = R.start_generation(PROJECT, week=WEEK, locale="en", user_id=1, fill_missing=False)
            jobs.pop(0)()
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual(saved["status"], "success", saved.get("error"))
        self.assertIn("From the article: The budget vote is scheduled for 2026-11-24 after the committee finishes "
                      "its review.", prompts[0])
        # The body's first sentence is already in the summary, so it isn't repeated.
        self.assertEqual(prompts[0].count("From the article:"), 1)
        validation = saved["validation"]["sections"]["calendar"]
        self.assertEqual(validation["articles_left_out"], 0)
        self.assertGreater(validation["articles_shown"], 0)

    def test_an_unreachable_model_fails_the_report(self):
        with patch.object(R, "chat_completion", side_effect=LLMConnectionError("down")), \
             patch.object(R, "_spawn", side_effect=lambda target, name: target()):
            started = R.start_generation(PROJECT, week=WEEK, locale="en", user_id=1, fill_missing=False)
        saved = self.store.rows[started["generation"]["id"]]
        self.assertEqual((saved["status"], saved["error_code"]), ("failed", "llm_connection_error"))

    def test_arabic_generation_saves_a_translation_and_the_view_shows_it(self):
        saved = self.generate(locale="ar", fill_missing=False)
        content = self.store.translations[(saved["id"], "ar")]
        self.assertTrue(content["summary"]["headline"].startswith("AR "))
        self.assertTrue(content["scenario_review"]["items"][0]["scenarios"][0]["explanation"].startswith("AR "))
        # Numbers and ids are never sent for translation.
        self.assertEqual(content["indicators"], saved["output"]["indicators"])
        with patch.object(R, "freshness", return_value={"stale": False, "reasons": []}):
            view = R.get_view(PROJECT, week=WEEK, locale="ar")
        self.assertEqual(view["report"]["translation"]["status"], "translated")
        self.assertTrue(view["report"]["changes"]["items"][0]["title"].startswith("AR "))
        self.assertEqual([d["status"] for d in view["days"]],
                         ["missing", "present", "present", "missing", "missing", "missing", "missing"])

    def test_a_duplicate_request_reuses_the_running_generation(self):
        with patch.object(R, "_spawn"):
            first = R.start_generation(PROJECT, week=WEEK, locale="en", user_id=1)
            second = R.start_generation(PROJECT, week=WEEK, locale="en", user_id=1)
        self.assertFalse(first["deduplicated"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["generation"]["id"], second["generation"]["id"])


class TranslationPathTests(unittest.TestCase):
    def test_a_timed_out_translation_is_not_saved_as_translated(self):
        from llm_client import LLMTimeoutError
        output = {"summary": {"status": "written", "headline": "Strikes resume", "summary": "Text.",
                              "points": [{"text": "p"}]}, "articles": {}}
        with patch.object(N, "chat_completion", side_effect=LLMTimeoutError("slow")):
            with self.assertRaises(N.NewspaperOutputError):
                R.translate_output(output, "ar")

    def test_round_trip_keeps_structure(self):
        output = {
            "summary": {"status": "written", "headline": "H", "summary": "S", "points": [{"text": "P"}]},
            "changes": {"items": [{"title": "T", "what_changed": "W", "why_it_matters": "Y"}]},
            "scenario_review": {"items": [{"scenarios": [{"title": "ST", "explanation": "E", "verdict": "partly"}]}]},
            "calendar": {"events": [{"title": "C", "date_text": "next week", "actor": "A", "where": ""}]},
            "indicators": {"market": [{"key": "usd_lbp", "text": "89,500 LBP"}]},
            "articles": {"7": {"title": "Title", "summary": "Sum"}},
        }
        paths = R._text_paths(output)
        self.assertNotIn("indicators.market.0.text", paths)
        self.assertIn("calendar.events.0.date_text", paths)
        applied = R._apply_paths(output, {key: f"X{value}" for key, value in paths.items()})
        self.assertEqual(applied["scenario_review"]["items"][0]["scenarios"][0]["explanation"], "XE")
        self.assertEqual(applied["scenario_review"]["items"][0]["scenarios"][0]["verdict"], "partly")
        self.assertEqual(applied["articles"]["7"]["title"], "XTitle")
        self.assertEqual(applied["summary"]["points"][0]["text"], "XP")


class PdfTests(unittest.TestCase):
    REPORT = {
        "week_start": "2026-11-09", "week_end": "2026-11-15", "generated_at": "2026-11-16T16:00:00+00:00",
        "days": [{"date": "2026-11-09", "status": "present"}], "missing_days": ["2026-11-10"], "articles_in_week": 3,
        "summary": {"status": "written", "headline": "A week of strikes", "summary": "Strikes <continued>.",
                    "points": [{"aspect": "security", "text": "Point.", "evidence_ids": [1]}]},
        "changes": {"status": "written", "items": [{"title": "Strikes intensified", "what_changed": "More.",
                                                    "why_it_matters": "Why.", "significance": "high",
                                                    "evidence_ids": [1]}]},
        "indicators": {"market": [{"key": "usd_lbp", "group": "lebanon", "unit": "per_usd", "status": "reported",
                                   "value": 89500, "currency": "LBP", "low": 89500, "high": 89500, "agree": True,
                                   "as_of": "2026-11-11", "mentions": 1, "change_pct": 0.6},
                                  {"key": "gold", "group": "metals", "status": "not_reported"},
                                  {"key": "us_10y", "group": "markets", "unit": "percent_yield", "status": "reported",
                                   "value": 4.25, "currency": "%", "low": 4.25, "high": 4.25, "agree": True,
                                   "as_of": "2026-11-12", "mentions": 1, "change": 0.1, "change_pct": 2.4}],
                       "conflict": [{"key": "lebanon", "country": "LB", "articles": 2, "strike_reports": 1,
                                     "violent_reports": 1, "incidents": 0, "killed": None}],
                       "incidents_available": False},
        "scenario_review": {"status": "written", "items": [{"edition_date": "2026-11-10", "window_start": "2026-11-11",
                                                            "window_end": "2026-11-17", "scenarios": [
            {"kind": "escalation", "likelihood": "moderate", "verdict": "did_not_happen", "title": "Wider war",
             "explanation": "No.", "evidence_ids": []}]}]},
        "misses": {"status": "written", "items": [{"item": 0, "scenario": 0, "reason": "did_not_happen"}],
                   "scorecard": R.scorecard([])},
        "calendar": {"status": "written", "events": [
            {"date": "2026-11-20", "title": "Parliament session", "kind": "session", "status": "postponed",
             "outlets": 3, "evidence_ids": [2]},
            {"date": None, "date_text": "within 48 hours", "title": "Port strike", "kind": "other",
             "status": "threatened", "condition": "if the talks fail", "carried": True, "evidence_ids": [1]},
        ], "check_back": {"status": "written", "items": [
            {"date": "2026-11-12", "title": "Envoy visit", "kind": "visit", "status": "scheduled",
             "verdict": "happened", "explanation": "The envoy met the president.", "evidence_ids": [1],
             "announced_ids": [2]}]}},
        "articles": {"1": {"id": 1, "title": "Strikes hit south", "summary": "s", "published": "2026-11-11",
                           "certainty": "disputed"}},
    }

    def test_html_has_every_section_and_escapes_text(self):
        html = pdf_renderer._build_sunday_report_html(PROJECT, self.REPORT, locale="en", generated_at="2026-11-16")
        for title in ("Brief Summary", "What Changed This Week", "Indicators", "Scenarios and What Happened",
                      "Calendar", "What the Forecasts Got Wrong", "Parliament session", "Wider war", "89,500 LBP"):
            self.assertIn(title, html)
        self.assertIn("Strikes &lt;continued&gt;.", html)
        # The calendar: status, condition, outlets, carried, and last week's check back.
        for text in ("Postponed", "If: if the talks fail", "Reported by 3 outlets", "Announced earlier",
                     "Last week&#x27;s calendar: did it happen?", "Happened - The envoy met the president.",
                     "Announced in: #2"):
            self.assertIn(text, html)
        self.assertIn("Not reported this week: Gold", html)
        self.assertIn("US dollar (LBP per USD)", html)
        # A yield shows as a percentage and moves in percentage points.
        for text in ("Financial markets", "US 10-year yield", "4.25%", "+0.1 pp"):
            self.assertIn(text, html)
        # Like the newspaper: the point and the change take their cited
        # articles' certainty, and the article table has its own column.
        self.assertEqual(html.count("np-certainty-disputed"), 2)
        self.assertIn("<th style=\"width: 58px;\">Certainty</th>", html)

    def test_public_report_reads_each_articles_certainty(self):
        row = {"id": 4, "project_id": 3, "week_start": date(2026, 11, 9), "status": "success",
               "output": {"articles": {"1": {"id": 1, "title": "T"}}}}
        with patch("services.articles.certainty.certainty_by_article", return_value={1: {"level": "likely"}}):
            shown = R.public_report(row, None, {"status": "canonical"})
        self.assertEqual(shown["articles"]["1"]["certainty"], "likely")

    def test_renders_in_both_languages(self):
        for locale in ("en", "ar"):
            pdf = pdf_renderer.render_sunday_report_pdf(PROJECT, self.REPORT, locale=locale)
            self.assertTrue(pdf.startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
