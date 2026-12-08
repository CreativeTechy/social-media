import threading
import unittest
from unittest.mock import patch

from services.articles import certainty


def _row(id_, url, *, title="", publisher=None, story_id=None, body_hash=None, author=None,
         status="success", source_url="document://project-document/1"):
    provenance = {"publisher": publisher} if publisher else {}
    return {
        "id": id_, "url": url, "source": "articles.jsonl", "source_url": source_url,
        "source_provenance": provenance, "author": author, "story_id": story_id,
        "title": title, "analysis_status": status, "body_hash": body_hash or f"hash-{id_}",
    }


def _cluster(id_, idea, members, type_="issue"):
    return {"id": id_, "idea": idea, "type": type_,
            "members": [{"article_id": a, "value": v} for a, v in members]}


def _assess(rows, clusters, tiers=None, llm=None):
    """tiers: {host: tier}; anything else resolves to 'unknown'."""
    tiers = tiers or {}

    def fake_tiers(rows, project_id=None):
        result = {}
        for row in rows:
            key = certainty.source_group_identity(
                row.get("url"), row.get("source"), row.get("source_url"), row.get("source_provenance"),
            )[0]
            result[key] = tiers.get(key.removeprefix("real:"), "unknown")
        return result

    with patch.object(certainty, "trust_tier_by_source_key", side_effect=fake_tiers):
        results = certainty.assess_project(1, rows, {c["id"]: c for c in clusters}, llm or {})
    return {item["article_id"]: item for item in results}


class OriginTests(unittest.TestCase):
    def test_same_domain_is_one_origin(self):
        origins = certainty.origin_components([
            _row(1, "https://www.reuters.com/a"), _row(2, "https://reuters.com/b"),
        ])
        self.assertEqual(origins[1], origins[2])

    def test_shared_story_or_body_joins_different_outlets(self):
        origins = certainty.origin_components([
            _row(1, "https://a.com/x", story_id=7), _row(2, "https://b.com/y", story_id=7),
            _row(3, "https://c.com/z", body_hash="same"), _row(4, "https://d.com/w", body_hash="same"),
        ])
        self.assertEqual(origins[1], origins[2])
        self.assertEqual(origins[3], origins[4])
        self.assertNotEqual(origins[1], origins[3])

    def test_one_jsonl_file_of_many_outlets_is_not_one_origin(self):
        # Every row shares the uploaded file's document:// source_url.
        origins = certainty.origin_components([_row(1, "https://a.com/x"), _row(2, "https://b.com/y")])
        self.assertNotEqual(origins[1], origins[2])

    def test_collection_source_url_separates_records_with_synthetic_urls(self):
        rows = [_row(1, "document://project-document/1/article/1"), _row(2, "document://project-document/1/article/2")]
        rows[0]["source_provenance"] = {"collection_source_url": "https://www.reuters.com/a"}
        rows[1]["source_provenance"] = {"collection_source_url": "https://www.lebanon24.com/b"}
        origins = certainty.origin_components(rows)
        self.assertNotEqual(origins[1], origins[2])

    def test_social_accounts_on_one_platform_are_separate_origins(self):
        origins = certainty.origin_components([
            _row(1, "https://x.com/alice/status/1"), _row(2, "https://x.com/bob/status/2"),
            _row(3, "https://x.com/alice/status/3"),
        ])
        self.assertNotEqual(origins[1], origins[2])
        self.assertEqual(origins[1], origins[3])


class LevelTests(unittest.TestCase):
    def test_two_independent_sources_one_trusted_is_confirmed(self):
        rows = [_row(1, "https://reuters.com/a"), _row(2, "https://blog.example/b")]
        result = _assess(rows, [_cluster(10, "Fuel shortage in Sanaa", [(1, ""), (2, "")])],
                         tiers={"reuters.com": "trusted"})
        self.assertEqual(result[1]["level"], "confirmed")
        self.assertEqual(result[2]["level"], "confirmed")
        self.assertEqual(result[1]["independent_sources"], 2)

    def test_single_untrusted_source_is_unverified(self):
        rows = [_row(1, "https://rumor.example/a")]
        result = _assess(rows, [_cluster(10, "Fuel shortage", [(1, "")])], tiers={"rumor.example": "untrusted"})
        self.assertEqual(result[1]["level"], "unverified")

    def test_single_trusted_source_is_likely(self):
        rows = [_row(1, "https://reuters.com/a")]
        result = _assess(rows, [_cluster(10, "Fuel shortage", [(1, "")])], tiers={"reuters.com": "trusted"})
        self.assertEqual(result[1]["level"], "likely")

    def test_same_publisher_repeating_itself_does_not_corroborate(self):
        rows = [_row(1, "https://rumor.example/a"), _row(2, "https://rumor.example/b")]
        result = _assess(rows, [_cluster(10, "Fuel shortage", [(1, ""), (2, "")])], tiers={"rumor.example": "untrusted"})
        self.assertEqual(result[1]["level"], "unverified")
        self.assertEqual(result[1]["independent_sources"], 1)

    def test_only_untrusted_sources_agreeing_stays_unverified(self):
        rows = [_row(1, "https://a.example/x"), _row(2, "https://b.example/y")]
        result = _assess(rows, [_cluster(10, "Fuel shortage", [(1, ""), (2, "")])],
                         tiers={"a.example": "untrusted", "b.example": "untrusted"})
        self.assertEqual(result[1]["level"], "unverified")

    def test_two_unknown_sources_are_likely(self):
        rows = [_row(1, "https://a.example/x"), _row(2, "https://b.example/y")]
        result = _assess(rows, [_cluster(10, "Fuel shortage", [(1, ""), (2, "")])])
        self.assertEqual(result[1]["level"], "likely")

    def test_different_values_from_different_sources_are_disputed(self):
        rows = [_row(1, "https://reuters.com/a"), _row(2, "https://b.example/y")]
        result = _assess(rows, [_cluster(10, "Petrol price", [(1, "$98"), (2, "$120")])],
                         tiers={"reuters.com": "trusted"})
        self.assertEqual(result[1]["level"], "disputed")

    def test_llm_comparison_verdict_overrides_the_string_check(self):
        rows = [_row(1, "https://reuters.com/a"), _row(2, "https://b.example/y")]
        clusters = [_cluster(10, "Petrol price", [(1, "$98"), (2, "98 dollars")])]
        result = _assess(rows, clusters, tiers={"reuters.com": "trusted"}, llm={10: False})
        self.assertEqual(result[1]["level"], "confirmed")

    def test_opinion_is_not_checkable(self):
        rows = [_row(1, "https://a.example/x")]
        result = _assess(rows, [_cluster(10, "The government should resign", [(1, "")])])
        self.assertEqual(result[1]["level"], "not_checkable")

    def test_article_takes_its_weakest_checkable_idea(self):
        rows = [_row(1, "https://reuters.com/a"), _row(2, "https://b.example/y")]
        clusters = [
            _cluster(10, "Fuel shortage", [(1, ""), (2, "")]),
            _cluster(11, "Port closed", [(1, "")]),
            _cluster(12, "People think prices will rise", [(1, "")]),
        ]
        result = _assess(rows, clusters, tiers={"reuters.com": "trusted"})
        self.assertEqual(result[1]["level"], "likely")
        self.assertEqual(result[1]["ideas"][0]["idea"], "Port closed")

    def test_hedged_title_caps_at_unverified(self):
        rows = [_row(1, "https://reuters.com/a", title="Port reportedly closed"), _row(2, "https://b.example/y")]
        result = _assess(rows, [_cluster(10, "Port closed", [(1, ""), (2, "")])], tiers={"reuters.com": "trusted"})
        self.assertEqual(result[1]["level"], "unverified")
        self.assertIn("hedged_wording", result[1]["reasons"])
        self.assertEqual(result[2]["level"], "confirmed")

    def test_each_idea_lists_every_source_stating_it(self):
        rows = [
            _row(1, "https://www.reuters.com/a", title="Port closed"),
            _row(2, "https://blog.example/b", title="Port shut"),
            _row(3, "https://blog.example/c", title="Port shut again"),
        ]
        result = _assess(rows, [_cluster(10, "Port closed", [(1, ""), (2, ""), (3, "")])],
                         tiers={"www.reuters.com": "trusted"})
        sources = result[2]["ideas"][0]["sources"]
        # Own source first; one entry per independent source, its articles grouped under it.
        self.assertEqual([(s["label"], s["is_own"], s["tier"]) for s in sources],
                         [("blog.example", True, "unknown"), ("reuters.com", False, "trusted")])
        self.assertEqual([a["id"] for a in sources[0]["articles"]], [2, 3])
        self.assertEqual(sources[1]["articles"][0]["title"], "Port closed")

    def test_hedged_cluster_text_does_not_cap_other_members(self):
        # The cluster's text is the first member's wording; the trusted
        # outlets stating it plainly must not inherit its "reportedly".
        rows = [
            _row(1, "https://rumors.example/a", title="Airport seized?"),
            _row(2, "https://reuters.com/b", title="Militants seize airport"),
            _row(3, "https://apnews.com/c", title="Airport taken"),
        ]
        rows[0]["frequent_ideas"] = [{"idea": "Militants reportedly seized the airport", "value": ""}]
        result = _assess(rows, [_cluster(10, "Militants reportedly seized the airport", [(1, ""), (2, ""), (3, "")])],
                         tiers={"reuters.com": "trusted", "apnews.com": "trusted"})
        self.assertTrue(result[1]["hedged"])
        self.assertEqual(result[1]["level"], "unverified")
        self.assertFalse(result[2]["hedged"])
        self.assertEqual(result[2]["level"], "confirmed")
        self.assertEqual(result[3]["level"], "confirmed")

    def test_hedging_in_the_articles_own_idea_counts(self):
        rows = [_row(1, "https://reuters.com/a", title="Port closed"), _row(2, "https://b.example/y")]
        rows[0]["frequent_ideas"] = [{"idea": "The port was allegedly closed", "value": ""}]
        result = _assess(rows, [_cluster(10, "Port closed", [(1, ""), (2, "")])], tiers={"reuters.com": "trusted"})
        self.assertTrue(result[1]["hedged"])
        self.assertEqual(result[1]["level"], "unverified")

    def test_arabic_hedge(self):
        self.assertTrue(certainty._is_hedged("أفادت مصادر بإغلاق الميناء"))

    def test_article_without_ideas_is_judged_by_its_source(self):
        rows = [_row(1, "https://reuters.com/a"), _row(2, "https://b.example/y")]
        result = _assess(rows, [], tiers={"reuters.com": "trusted"})
        self.assertEqual(result[1]["level"], "likely")
        self.assertEqual(result[2]["level"], "unverified")

    def test_unanalyzed_articles_get_no_label_and_do_not_corroborate(self):
        rows = [_row(1, "https://a.example/x"), _row(2, "https://b.example/y", status="pending")]
        result = _assess(rows, [_cluster(10, "Fuel shortage", [(1, ""), (2, "")])])
        self.assertNotIn(2, result)
        self.assertEqual(result[1]["independent_sources"], 1)


class RecomputeSerializationTests(unittest.TestCase):
    """compute_project_certainty() serializes per project before it touches
    the pool, and a burst of calls collapses into at most one more pass."""

    def _run(self, project_id, fake_recompute, calls):
        threads = [threading.Thread(target=call) for call in calls]
        with patch.object(certainty.config, "DATABASE_URL", "postgresql://fake"), \
                patch.object(certainty, "_table_exists", return_value=True), \
                patch.object(certainty, "_recompute", side_effect=fake_recompute):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)

    def test_burst_collapses_into_one_follow_up_pass(self):
        project_id = 9001
        first_started, release = threading.Event(), threading.Event()
        passes, results = [], []

        def fake_recompute(pid, run_id):
            passes.append(run_id)
            if len(passes) == 1:
                first_started.set()
                release.wait(5)
            return 7

        def first():
            results.append(certainty.compute_project_certainty(project_id))

        def queued(run_id=None):
            def call():
                first_started.wait(5)
                results.append(certainty.compute_project_certainty(project_id, run_id=run_id))
            return call

        def releaser():
            first_started.wait(5)
            # Let every queued caller register before the first pass ends.
            while certainty._recomputes[project_id].requested < 6:
                threading.Event().wait(0.01)
            release.set()

        self._run(project_id, fake_recompute,
                  [first, queued(), queued("run-a"), queued(), queued(), queued(), releaser])

        self.assertEqual(len(passes), 2)
        self.assertEqual(passes[1], "run-a")  # a queued run's id is not dropped
        self.assertEqual(results, [7] * 6)

    def test_failed_pass_leaves_waiters_to_retry(self):
        project_id = 9002
        attempts = []

        def fake_recompute(pid, run_id):
            attempts.append(run_id)
            if len(attempts) == 1:
                raise RuntimeError("db down")
            return 3

        errors, results = [], []

        def call():
            try:
                results.append(certainty.compute_project_certainty(project_id, run_id="run-b"))
            except RuntimeError as exc:
                errors.append(exc)

        self._run(project_id, fake_recompute, [call])
        self._run(project_id, fake_recompute, [call])
        self.assertEqual(len(errors), 1)
        self.assertEqual(results, [3])
        self.assertEqual(attempts, ["run-b", "run-b"])


if __name__ == "__main__":
    unittest.main()
