import os
import unittest
from unittest.mock import patch

os.environ.setdefault("OPENAI_API_KEY", "test-key")

import config
import llm_client
from analysis import region_detection


class DetectRegionTests(unittest.TestCase):
    """detect_region() scans the dateline/title/body/entities and adds the
    quoted people's regions, and derives confidence from where the evidence
    came from and how much of it agrees - not a model's self-reported
    number. See analysis/region_detection.py's module docstring."""

    def test_no_signals_returns_unknown_with_zero_confidence(self):
        result = region_detection.detect_region(title="", text="Nothing region-specific here.")
        self.assertEqual(result["region"], "unknown")
        self.assertEqual(result["region_confidence"], 0.0)
        self.assertTrue(result["region_low_confidence"])

    def test_title_mention_backed_by_quoted_people_gives_high_confidence(self):
        result = region_detection.detect_region(
            title="Report from Japan",
            text="Sales in Japan grew steadily this quarter, dealers said.",
            people_opinions=[{"opinion": "Great value", "region": "Japan"}],
            entities=["Japan"],
            organizations=[],
        )
        self.assertEqual(result["region"], "Japan")
        # Title evidence plus the one independent signal (the quotes).
        self.assertAlmostEqual(result["region_confidence"], 0.85)
        self.assertFalse(result["region_low_confidence"])

    def test_single_firing_signal_gives_medium_confidence(self):
        result = region_detection.detect_region(
            title="",
            text="The keynote happened in Germany today.",
            people_opinions=[],
            entities=[],
            organizations=[],
        )
        self.assertEqual(result["region"], "Germany")
        self.assertAlmostEqual(result["region_confidence"], 0.55)
        self.assertFalse(result["region_low_confidence"])

    def test_conflicting_signals_lower_confidence_on_the_winner(self):
        result = region_detection.detect_region(
            title="",
            text="A dealer in France commented on pricing.",
            people_opinions=[{"opinion": "Too expensive", "region": "Germany"}],
            entities=[],
            organizations=[],
        )
        # Where the story happens (the text) outweighs where one quoted
        # speaker is from, but the two disagree, so the call is contested.
        self.assertEqual(result["region"], "France")
        self.assertLess(result["region_confidence"], 0.5)
        self.assertTrue(result["region_low_confidence"])

    def test_runs_with_no_extraction_data_using_text_scan_alone(self):
        """Must still produce a real answer when structured extraction
        failed outright (empty people_opinions/entities/organizations)."""
        result = region_detection.detect_region(
            title="Update from Brazil",
            text="",
            people_opinions=None,
            entities=None,
            organizations=None,
        )
        self.assertEqual(result["region"], "Brazil")
        self.assertGreater(result["region_confidence"], 0.0)

    def test_person_named_after_a_country_is_not_mistaken_for_a_region(self):
        """"Jordan"/"Chad"/"Georgia"/"Turkey"/"Niger" are also common personal
        names. When entity extraction already tagged the full multi-word
        name ("Jordan Peterson"), a bare word match on "Jordan" elsewhere -
        in the body text or in the same entity string - is someone's name,
        not a place, and must not be counted as a region signal."""
        result = region_detection.detect_region(
            title="Owner review: new SUV",
            text="Jordan said the ride quality impressed him but the infotainment lagged.",
            people_opinions=[{"opinion": "ride quality impressed him", "region": None}],
            entities=["Jordan Peterson"],
            organizations=[],
        )
        self.assertEqual(result["region"], "unknown")
        self.assertEqual(result["region_confidence"], 0.0)

    def test_standalone_country_entity_still_counts(self):
        """The name-collision guard only suppresses a word that's part of a
        longer extracted name - a country appearing as its own standalone
        entity (no collision risk) must still vote normally."""
        result = region_detection.detect_region(
            title="",
            text="",
            people_opinions=[],
            entities=["Turkey"],
            organizations=[],
        )
        self.assertEqual(result["region"], "Turkey")
        self.assertGreater(result["region_confidence"], 0.0)

    def test_abbreviation_with_trailing_periods_matches_as_a_standalone_word(self):
        """"U.S."/"U.K." (COUNTRY_ALIASES) end in a literal period - the most
        common way they appear in running news text is followed immediately
        by whitespace or another period, which must still count as a
        standalone match rather than being swallowed by a boundary check
        that never fires between two non-word characters."""
        result = region_detection.detect_region(
            title="",
            text="The U.S. economy grew again this quarter.",
            people_opinions=[],
            entities=[],
            organizations=[],
        )
        self.assertEqual(result["region"], "United States")
        self.assertGreater(result["region_confidence"], 0.0)

    def test_capital_city_mention_votes_for_its_country(self):
        """A story naming a capital ("Beirut") rather than the country
        itself ("Lebanon") must still resolve to that country - see
        CITY_ALIASES in services/competitors/countries.py."""
        result = region_detection.detect_region(
            title="Health forum opens in Beirut",
            text="The event was held at a university in Beirut.",
            people_opinions=[],
            entities=[],
            organizations=[],
        )
        self.assertEqual(result["region"], "Lebanon")
        self.assertGreater(result["region_confidence"], 0.0)

    def test_nationality_adjective_in_an_institution_name_is_not_a_region_vote(self):
        """"American University of Beirut" is a Lebanese institution's proper
        name - the leading "American" must not be counted as a United States
        vote, or it would outweigh (or hide) a real "Beirut"/"Lebanon"
        mention elsewhere in the same article."""
        result = region_detection.detect_region(
            title="Forum held at American University of Beirut",
            text="Officials inaugurated the forum in Beirut, Lebanon.",
            people_opinions=[],
            entities=[],
            organizations=["American University of Beirut"],
        )
        self.assertEqual(result["region"], "Lebanon")

    def test_organization_named_after_a_country_does_not_suppress_a_real_mention(self):
        """"Bank of America"/"University of Georgia"-style organization names
        are the documented normal shape of `organizations` (see
        structured_extraction's prompt: "organizations, products, or models
        mentioned") - unlike a multi-word `entities` value, they must NOT be
        treated as a suppressed person-name fragment, or a genuine,
        unrelated mention of that same country elsewhere in the article
        would be silently dropped."""
        result = region_detection.detect_region(
            title="Quarterly earnings roundup",
            text="Sales in America grew steadily this quarter, according to dealers.",
            people_opinions=[],
            entities=[],
            organizations=["Bank of America"],
        )
        self.assertEqual(result["region"], "United States")
        self.assertGreater(result["region_confidence"], 0.0)

    def test_demographic_word_male_is_not_mistaken_for_the_maldives_capital(self):
        """"Male" is the Maldives' capital, but it's also an ordinary
        demographic-descriptor word this product's own gender-tagged content
        uses constantly - see CITY_ALIASES in services/competitors/countries.py.
        It must not vote for a region."""
        result = region_detection.detect_region(
            title="",
            text="The survey found that male respondents were more optimistic than female respondents about the economy.",
        )
        self.assertEqual(result["region"], "unknown")
        self.assertEqual(result["region_confidence"], 0.0)


class RegionScanTests(unittest.TestCase):
    def detect(self, title="", text="", **kwargs):
        return region_detection.detect_region(title=title, text=text, **kwargs)

    def test_the_pronoun_us_is_not_the_united_states(self):
        result = self.detect("Residents speak out", "Residents told us the water was cut. Many of us cannot leave. Us too.")
        self.assertEqual(result["region"], "unknown")

    def test_capitalized_abbreviation_still_counts(self):
        self.assertEqual(self.detect("", "The US and the EU issued a joint statement.")["region"], "United States")

    def test_abbreviation_in_all_caps_text_is_not_trusted(self):
        self.assertEqual(self.detect("THEY TOLD US THE NEWS TODAY", "")["region"], "unknown")

    def test_lowercase_country_word_is_an_ordinary_word(self):
        self.assertEqual(self.detect("Holiday recipes", "Roast turkey with stuffing is a classic.")["region"], "unknown")

    def test_city_beyond_the_capitals(self):
        result = self.detect("Protests in Aden", "Hundreds protested in Aden and Mukalla over power cuts.")
        self.assertEqual(result["region"], "Yemen")

    def test_place_outweighs_a_nationality_word(self):
        result = self.detect("Israeli strikes kill 12 in Gaza",
                             "Israeli warplanes struck Khan Younis overnight, Gaza health officials said.")
        self.assertEqual(result["region"], "Palestine")

    def test_middle_east_demonym_alone_still_gives_a_region(self):
        self.assertEqual(self.detect("", "Yemeni officials met on Monday.")["region"], "Yemen")

    def test_ambiguous_city_follows_the_country_the_article_names(self):
        result = self.detect("Clashes in Tripoli", "Clashes erupted in Tripoli's old district in northern Lebanon.")
        self.assertEqual(result["region"], "Lebanon")

    def test_ambiguous_city_alone_votes_for_nothing(self):
        self.assertEqual(self.detect("Clashes in Tripoli", "Clashes erupted overnight.")["region"], "unknown")

    def test_single_candidate_ambiguity_does_not_spill_onto_other_names(self):
        """"Georgia" needs corroboration (it is also a US state); "Tbilisi"
        must not inherit that."""
        self.assertEqual(self.detect("", "Protests continued in Tbilisi.")["region"], "Georgia")
        self.assertEqual(self.detect("", "Voters in Georgia went to the polls.")["region"], "unknown")

    def test_dateline_outweighs_repeated_passing_mentions(self):
        result = self.detect(
            "U.S. envoy meets officials",
            "BEIRUT - The U.S. envoy said the United States backs the deal. "
            "American officials and U.S. diplomats welcomed it.",
        )
        self.assertEqual(result["region"], "Lebanon")

    def test_dateline_with_agency_and_country(self):
        result = self.detect("", "SANAA, Yemen (Reuters) - Officials said talks would resume.")
        self.assertEqual(result["region"], "Yemen")
        self.assertAlmostEqual(result["region_confidence"], 0.85)

    def test_a_lead_in_before_a_colon_is_not_a_dateline(self):
        """Only a span of place names is a dateline - "X said:" names who
        spoke, and must not outweigh where the story is."""
        cases = {
            "U.S. envoy Tom Barrack said: Lebanon must disarm Hezbollah. Talks in Beirut continue.": "Lebanon",
            "Iranian officials said: the strikes on Lebanon were unacceptable.": "Lebanon",
            "Update: Gaza ceasefire holds.": "Palestine",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.detect("", text)["region"], expected)

    def test_place_only_datelines(self):
        for text in ("Khan Younis, Gaza Strip - Residents fled.", "GAZA CITY: Residents fled."):
            with self.subTest(text=text):
                result = self.detect("", text)
                self.assertEqual(result["region"], "Palestine")
                self.assertAlmostEqual(result["region_confidence"], 0.85)

    def test_entities_alone_do_not_lift_confidence(self):
        """Entities are names taken from the same text, so their agreeing
        with the text scan is not corroboration."""
        result = self.detect("", "The keynote happened in Germany today.", entities=["Germany"])
        self.assertAlmostEqual(result["region_confidence"], 0.55)

    def test_quoted_people_alone_are_low_confidence(self):
        result = self.detect("", "Prices went up again.", people_opinions=[{"opinion": "x", "region": "Jordan"}])
        self.assertEqual(result["region"], "Jordan")
        self.assertTrue(result["region_low_confidence"])


class ArabicRegionScanTests(unittest.TestCase):
    def detect(self, title="", text=""):
        return region_detection.detect_region(title=title, text=text)["region"]

    def test_country_and_cities(self):
        self.assertEqual(
            self.detect("غارات على صنعاء", "شنت طائرات غارات على العاصمة صنعاء ومدينة الحديدة، وفق مصادر في اليمن."),
            "Yemen",
        )

    def test_joined_prepositions_and_article(self):
        cases = {
            "وصل الوفد إلى بيروت.": "Lebanon",
            "تظاهرات واسعة بلبنان.": "Lebanon",
            "مساعدات إنسانية لليمن": "Yemen",
            "تضامن مع اليمن والعراق واليمن": "Yemen",
            "قصف عنيف بغزة": "Palestine",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.detect("", text), expected)

    def test_multi_word_names(self):
        self.assertEqual(self.detect("", "زيارة إلى المملكة العربية السعودية"), "Saudi Arabia")
        self.assertEqual(self.detect("", "اشتباكات في خان يونس"), "Palestine")

    def test_dateline(self):
        result = region_detection.detect_region(
            title="", text="صنعاء (رويترز) - قال مسؤولون أمريكيون إن الولايات المتحدة ستواصل دعمها.",
        )
        self.assertEqual(result["region"], "Yemen")
        self.assertAlmostEqual(result["region_confidence"], 0.85)

    def test_word_that_is_also_a_place_needs_corroboration(self):
        # "صور" is Tyre, but also "pictures".
        self.assertEqual(self.detect("", "نشرت الوزارة صور الاجتماع."), "unknown")
        self.assertEqual(self.detect("", "غارة على صور في جنوب لبنان."), "Lebanon")

    def test_a_lead_in_before_a_colon_is_not_a_dateline(self):
        result = region_detection.detect_region(title="", text="قال مسؤول إيراني: إن الغارات على لبنان مرفوضة")
        self.assertEqual(result["region"], "Lebanon")
        self.assertLess(result["region_confidence"], 0.85)

    def test_everyday_words_spelled_like_places(self):
        """"the news", "scene", "do", "chickpeas", "places", "shield",
        "tenderness", "the skilled" - each also a city or area, so each needs
        the article to name its country."""
        for text in (
            "وأكد مصدر مطلع صحة الخبر",
            "وتشير تفاصيل الخبر إلى أن الحكومة الفرنسية رفضت",
            "يعكس هذا المشهد السياسي حالة الانقسام",
            "قم بتحميل التطبيق",
            "أكل الطلاب الحمص في المدرسة",
            "انتشر الوباء في شتى بقاع الأرض",
            "اتهمت منظمات حقوقية الجيش باستخدام المدنيين درعاً بشرياً خلال العملية العسكرية",
            "تشكل القوات درعا واقيا للمدنيين",
            "تحدث بكل الرقة والهدوء",
            "تحتاج الشركات إلى العمال المهرة في قطاع البناء",
        ):
            with self.subTest(text=text):
                self.assertNotIn(self.detect("", text), {"Saudi Arabia", "Iran", "Syria", "Lebanon", "Yemen"})
        # "human shield" in the title must not outvote Gaza in the body.
        self.assertNotEqual(
            self.detect("الاحتلال يستخدم المدنيين درعاً بشرياً", "اتهامات للجيش باستخدام المدنيين درعاً بشرياً في غزة"),
            "Syria",
        )
        self.assertEqual(self.detect("", "انفجار في مدينة الخبر شرق السعودية"), "Saudi Arabia")
        self.assertEqual(self.detect("", "اشتباكات في حمص وسط سوريا"), "Syria")
        self.assertEqual(self.detect("", "قصف على درعا جنوب سوريا"), "Syria")
        self.assertEqual(self.detect("", "سيول في المهرة شرق اليمن"), "Yemen")

    def test_oman_and_amman_are_told_apart_by_context(self):
        self.assertEqual(self.detect("", "عقد الاجتماع في عمان بحضور وزير الخارجية الأردني."), "Jordan")
        self.assertEqual(self.detect("", "عقد الاجتماع في عمان بحضور مسؤولين عمانيين."), "Oman")


class RegionFromEventSitesTests(unittest.TestCase):
    def test_no_sites_keeps_the_existing_region(self):
        self.assertIsNone(region_detection.region_from_event_sites([]))
        self.assertIsNone(region_detection.region_from_event_sites([("XX", 0.9)]))

    def test_agreeing_sites_are_high_confidence(self):
        result = region_detection.region_from_event_sites([("YE", 0.95), ("YE", 0.4)])
        self.assertEqual(result["region"], "Yemen")
        self.assertAlmostEqual(result["region_confidence"], 0.9)

    def test_one_weak_site_is_medium(self):
        result = region_detection.region_from_event_sites([("YE", 0.4)])
        self.assertAlmostEqual(result["region_confidence"], 0.75)

    def test_contested_sites_are_low_and_ties_keep_the_current_region(self):
        result = region_detection.region_from_event_sites(
            [("YE", 0.9), ("IL", 0.9), ("LB", 0.9)], current_region="Israel",
        )
        self.assertEqual(result["region"], "Israel")
        self.assertTrue(result["region_low_confidence"])


class LlmOnlyRegionModeTests(unittest.TestCase):
    """config.REGION_DETECTION_LLM_FALLBACK == "on" bypasses the rule-based
    scan entirely - see region_detection.py's _llm_only_region()."""

    def setUp(self):
        patcher = patch.object(config, "REGION_DETECTION_LLM_FALLBACK", "on")
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("analysis.llm_fallback.llm_client.chat_completion")
    def test_llm_answer_is_used_even_when_rule_based_signals_would_disagree(self, mock_chat):
        mock_chat.return_value = '{"country": "Lebanon"}'
        result = region_detection.detect_region(
            title="Forum held at American University of Beirut",
            text="Officials in Beirut, Lebanon inaugurated the event.",
            people_opinions=[{"opinion": "great event", "region": "Germany"}],
            entities=[],
            organizations=["American University of Beirut"],
        )
        self.assertEqual(result["region"], "Lebanon")
        self.assertAlmostEqual(result["region_confidence"], 0.7)
        self.assertFalse(result["region_low_confidence"])
        mock_chat.assert_called_once()

    @patch("analysis.llm_fallback.llm_client.chat_completion")
    def test_rule_based_scan_never_runs_in_this_mode(self, mock_chat):
        """A body that would trivially resolve via the rule-based scan alone
        (a bare, unambiguous country mention) must still go through the LLM
        call rather than being shortcut by the scan."""
        mock_chat.return_value = '{"country": "unknown"}'
        result = region_detection.detect_region(title="", text="A dealer in France commented on pricing.")
        mock_chat.assert_called_once()
        self.assertEqual(result["region"], "unknown")
        self.assertEqual(result["region_confidence"], 0.0)

    @patch("analysis.llm_fallback.llm_client.chat_completion")
    def test_unparseable_json_returns_unknown_rather_than_falling_back_to_the_scan(self, mock_chat):
        """The model's own response being unusable (not the provider call
        itself failing) is this function's problem to handle - see
        test_provider_failure_propagates_instead_of_being_swallowed below
        for the opposite case."""
        mock_chat.return_value = "not json at all"
        result = region_detection.detect_region(title="", text="A dealer in France commented on pricing.")
        self.assertEqual(result["region"], "unknown")
        self.assertEqual(result["region_confidence"], 0.0)
        self.assertTrue(result["region_low_confidence"])

    @patch("analysis.llm_fallback.llm_client.chat_completion")
    def test_non_object_json_returns_unknown_rather_than_crashing(self, mock_chat):
        """llm_client.chat_completion's json_mode only guarantees well-formed
        JSON syntax, not a particular shape - a bare array/string is valid
        JSON but not the {"country": ...} object this call expects, and
        must not crash with an AttributeError on a missing .get()."""
        mock_chat.return_value = '["Lebanon"]'
        result = region_detection.detect_region(title="", text="A dealer in France commented on pricing.")
        self.assertEqual(result["region"], "unknown")
        self.assertEqual(result["region_confidence"], 0.0)
        self.assertTrue(result["region_low_confidence"])

    @patch(
        "analysis.llm_fallback.llm_client.chat_completion",
        side_effect=llm_client.LLMConnectionError("ollama unreachable"),
    )
    def test_provider_failure_propagates_instead_of_being_swallowed(self, mock_chat):
        """A provider-level failure (bad credentials, no quota, unreachable
        host - anything in services/articles/analysis_defaults.py's
        FATAL_ANALYSIS_ERRORS, or any other llm_client error) must propagate
        out of detect_region() rather than being caught here and reported as
        an ordinary "unknown" result - same contract as every other
        LLM-calling stage (see structured_extraction.py's _run_generation()).
        Swallowing it here would hide a provider outage behind a
        low-confidence region instead of letting reanalyze_article() /
        pipeline.py stop the run."""
        with self.assertRaises(llm_client.LLMConnectionError):
            region_detection.detect_region(title="", text="A dealer in France commented on pricing.")


if __name__ == "__main__":
    unittest.main()
