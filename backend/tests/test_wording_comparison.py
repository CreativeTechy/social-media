import os
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

from analysis import structured_extraction as SE
from services.actors import registry as actor_registry
from services.actors.resolver import ActorResolver
from services.articles import source_profile
from services.intelligence import evidence_links, intelligence, wording_comparison as WC


def _row(article_id, url, wording, event_type="airstrike_shelling"):
    return {
        "id": article_id, "url": url, "source": "x", "source_url": f"document://project-document/{article_id}",
        "sentiment": "negative", "sentiment_status": "ran",
        "insight_json": {"event": {"what": "A strike", "event_date": "", "type": event_type}, "wording": wording},
    }


VICTIMS_KILLED = [{"term": "killed", "neutral": "killed", "refers_to": "victims", "actor": ""}]
ROWS = [
    _row(1, "https://almanar.example/a", [
        {"term": "استُشهد", "neutral": "killed", "refers_to": "victims", "actor": ""},
        {"term": "resistance fighters", "neutral": "fighters", "refers_to": "actor", "actor": "Hezbollah"},
    ]),
    _row(2, "https://almanar.example/b", [
        {"term": "استشهد", "neutral": "Killed", "refers_to": "victims", "actor": ""},
    ]),
    _row(3, "https://gulfnews.example/a", [
        {"term": "killed", "neutral": "killed", "refers_to": "victims", "actor": ""},
        {"term": "militants", "neutral": "fighters", "refers_to": "actor", "actor": "حزب الله"},
    ]),
    _row(4, "https://indie.example/a", VICTIMS_KILLED),
    _row(5, "https://gulfnews.example/b", [], event_type="protest"),
]

PROFILES = {
    "real:almanar.example": {"source_key": "real:almanar.example", "source_type": "real", "owner_type": "party_affiliated",
                             "home_country": "LB", "alignment": "Iran-aligned", "project_id": 7},
    "real:gulfnews.example": {"source_key": "real:gulfnews.example", "source_type": "real", "owner_type": "state",
                              "home_country": "AE", "alignment": "Gulf aligned", "project_id": 7},
}


def _profiles_query(sql, params):
    return [PROFILES[key] for key in params[0] if key in PROFILES]


@contextmanager
def _scope():
    resolver = ActorResolver(actor_registry.load_registry()[1])
    with patch.object(intelligence, "_fetch_project_rows", return_value=[dict(row) for row in ROWS]), \
         patch.object(source_profile.db, "fetch_all", side_effect=_profiles_query), \
         patch("services.actors.resolver.shared_resolver", return_value=resolver):
        yield


class WordingNormalizationTests(unittest.TestCase):
    def test_keeps_the_term_as_written_and_lowercases_the_neutral_word(self):
        item = SE.normalize_wording_item({"term": "«استشهد»", "neutral": "Killed.", "refers_to": "Victim"})
        self.assertEqual(item, {"term": "استشهد", "neutral": "killed", "refers_to": "victims", "actor": ""})

    def test_drops_unusable_items(self):
        self.assertIsNone(SE.normalize_wording_item({"term": "x", "neutral": "", "refers_to": "event"}))
        self.assertIsNone(SE.normalize_wording_item({"term": "x", "neutral": "y", "refers_to": "mood"}))
        # An actor's wording without the actor can't be compared with anything.
        self.assertIsNone(SE.normalize_wording_item({"term": "militants", "neutral": "fighters", "refers_to": "actor"}))

    def test_dedupes_and_caps(self):
        items = [{"term": "Strike", "neutral": "strike", "refers_to": "event"},
                 {"term": "strike", "neutral": "strike", "refers_to": "event"}]
        items += [{"term": f"t{i}", "neutral": "n", "refers_to": "event"} for i in range(20)]
        result = SE._normalize_wording(items)
        self.assertEqual(len(result), SE.MAX_WORDING)
        self.assertEqual(result[0]["term"], "Strike")
        self.assertEqual(sum(1 for item in result if item["term"].casefold() == "strike"), 1)

    def test_payload_carries_wording(self):
        data = SE._normalize_payload({"summary": "s", "wording": VICTIMS_KILLED})
        self.assertEqual(data["wording"], VICTIMS_KILLED)


class FoldTermTests(unittest.TestCase):
    def test_arabic_diacritics_and_alef_forms_fold_together(self):
        self.assertEqual(WC.fold_term("استُشهد"), WC.fold_term("استشهد"))
        self.assertEqual(WC.fold_term("إرهابيون"), WC.fold_term("ارهابيون"))
        self.assertEqual(WC.fold_term(" Martyred. "), "martyred")


class AlignmentKeyTests(unittest.TestCase):
    def test_spelling_variants_are_one_group(self):
        self.assertEqual(source_profile.alignment_key("Gulf-aligned"), source_profile.alignment_key("gulf  ALIGNED"))
        self.assertEqual(source_profile.alignment_key("  "), "")


class CompareWordingTests(unittest.TestCase):
    def _compare(self, **filters):
        with _scope():
            return WC.get_wording_comparison(7, filters=filters)

    def _concept(self, result, refers_to, neutral):
        return next(c for c in result["concepts"] if c["refers_to"] == refers_to and c["neutral"] == neutral)

    def test_groups_each_concepts_terms_by_source_alignment(self):
        result = self._compare()
        killed = self._concept(result, "victims", "killed")
        cells = {cell["alignment"]: cell for cell in killed["by_alignment"]}
        self.assertEqual(set(cells), {"iran-aligned", "gulf-aligned", source_profile.UNASSIGNED})
        # Both Arabic spellings are one term, counted in two articles.
        self.assertEqual([(t["term"], t["articles"]) for t in cells["iran-aligned"]["terms"]], [("استُشهد", 2)])
        self.assertEqual([t["term"] for t in cells["gulf-aligned"]["terms"]], ["killed"])
        self.assertTrue(killed["divergent"])
        self.assertEqual(killed["alignment_count"], 2)
        # Unassigned sources are shown, last, but never make a concept "comparable".
        self.assertEqual(killed["by_alignment"][-1]["alignment"], source_profile.UNASSIGNED)

    def test_actor_spellings_resolve_to_one_actor(self):
        result = self._compare()
        fighters = self._concept(result, "actor", "fighters")
        self.assertEqual(fighters["actor_key"], "hezbollah")
        terms = {cell["alignment"]: [t["term"] for t in cell["terms"]] for cell in fighters["by_alignment"]}
        self.assertEqual(terms, {"iran-aligned": ["resistance fighters"], "gulf-aligned": ["militants"]})

    def test_alignments_and_summary(self):
        result = self._compare()
        labels = {item["key"]: item["label"] for item in result["alignments"]}
        self.assertEqual(labels["gulf-aligned"], "Gulf aligned")
        self.assertIsNone(labels[source_profile.UNASSIGNED])
        self.assertEqual(result["alignments"][-1]["key"], source_profile.UNASSIGNED)
        self.assertEqual(result["summary"]["articles"], 5)
        self.assertEqual(result["summary"]["articles_with_wording"], 4)
        self.assertEqual(result["summary"]["alignments_assessed"], 2)

    def test_concepts_come_a_page_at_a_time_in_one_fixed_order(self):
        everything = self._compare()
        total = everything["summary"]["concepts_total"]
        self.assertEqual(total, 2)
        with _scope():
            first = WC.get_wording_comparison(7, limit=1)
            rest = WC.get_wording_comparison(7, limit=1, offset=1)
            beyond = WC.get_wording_comparison(7, limit=1, offset=total)
        self.assertEqual(len(first["concepts"]), 1)
        self.assertEqual([c["key"] for c in first["concepts"] + rest["concepts"]],
                         [c["key"] for c in everything["concepts"]])
        self.assertEqual(beyond["concepts"], [])
        # The rest of the payload doesn't depend on the page.
        self.assertEqual(rest["summary"], everything["summary"])
        self.assertEqual(rest["alignments"], everything["alignments"])

    def test_dashboard_filters_narrow_the_rows(self):
        result = self._compare(event_type="protest")
        self.assertEqual(result["summary"]["articles"], 1)
        self.assertEqual(result["concepts"], [])

    def test_every_cell_and_term_opens_exactly_the_articles_it_counted(self):
        result = self._compare()
        checked = 0
        with _scope():
            for concept in result["concepts"]:
                for cell in concept["by_alignment"]:
                    ids = evidence_links.resolve_evidence(
                        7, filters={"wording": concept["key"], "alignment": cell["alignment"]},
                    ).article_ids
                    self.assertEqual(len(ids), cell["articles"], (concept["key"], cell["alignment"]))
                    for term in cell["terms"]:
                        ids = evidence_links.resolve_evidence(7, filters={
                            "wording": concept["key"], "alignment": cell["alignment"], "wording_term": term["key"],
                        }).article_ids
                        self.assertEqual(len(ids), term["articles"])
                        checked += 1
            for alignment in result["alignments"]:
                ids = evidence_links.resolve_evidence(7, filters={"alignment": alignment["key"]}).article_ids
                self.assertEqual(len(ids), alignment["articles"])
        self.assertGreater(checked, 4)


class SetProfileTests(unittest.TestCase):
    def _set(self, **overrides):
        args = {"owner_type": "state", "home_country": "lb", "alignment": "  Iran-aligned ", "reason": "Owned by the ministry."}
        args.update(overrides)
        cursor = MagicMock()
        cursor.fetchone.return_value = {
            "source_key": "real:a.example", "source_type": "real", "owner_type": args["owner_type"],
            "home_country": "LB", "alignment": "Iran-aligned", "reason": args["reason"], "set_by_name": "alice",
            "updated_at": None, "project_id": 7,
        }
        transaction = MagicMock()
        transaction.__enter__.return_value = cursor
        with patch.object(source_profile.db, "transaction", return_value=transaction):
            result = source_profile.set_profile("real:a.example", "real", user={"id": 1, "username": "alice"},
                                                project_id=7, **args)
        return result, cursor

    def test_writes_the_audit_row_and_the_current_row_together(self):
        result, cursor = self._set()
        self.assertEqual(cursor.execute.call_count, 2)
        audit_sql, audit_values = cursor.execute.call_args_list[0][0]
        self.assertIn("source_profile_reviews", audit_sql)
        self.assertEqual(audit_values[2:5], ("state", "LB", "Iran-aligned"))
        self.assertEqual(result["alignment_key"], "iran-aligned")
        self.assertFalse(result["is_default"])

    def test_rejects_bad_input(self):
        for overrides in ({"reason": " "}, {"owner_type": "secret"}, {"home_country": "Lebanon"},
                          {"alignment": "x" * 81}, {"alignment": "Unassigned"}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self._set(**overrides)


class ResolveProfilesTests(unittest.TestCase):
    def test_unset_sources_get_an_empty_profile_and_cross_project_reasons_are_redacted(self):
        row = dict(PROFILES["real:almanar.example"], reason="Flagged for Acme.", set_by_name="alice")
        with patch.object(source_profile.db, "fetch_all", return_value=[row]):
            result = source_profile.resolve_many(
                [{"key": "real:almanar.example"}, {"key": "real:other.example"}], project_id=8,
            )
        self.assertEqual(result["real:almanar.example"]["alignment"], "Iran-aligned")
        self.assertIsNone(result["real:almanar.example"]["reason"])
        self.assertIsNone(result["real:almanar.example"]["set_by"])
        self.assertEqual(result["real:other.example"], source_profile.empty_profile())


if __name__ == "__main__":
    unittest.main()
