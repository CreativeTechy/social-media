"""Actor registry (services/actors/): spelling-insensitive resolution of
structured extraction's actor names, operator merges/splits, and the
Actors page's per-project summary. Pure - resolvers are built directly
with in-memory overrides, no database."""

import unittest

from services.actors import project_actors, registry
from services.actors.registry import Actor, actor_name_key, raw_key
from services.actors.resolver import ActorResolver


def seed_resolver(overrides=None):
    _, actors = registry.load_registry()
    return ActorResolver(actors, overrides)


class RegistryTests(unittest.TestCase):
    def test_the_ticket_variants_resolve_to_one_actor_each(self):
        resolver = seed_resolver()
        groups = {
            "hezbollah": ["Hezbollah", "Hizbullah", "Hizballah", "حزب الله", "Hezbollah fighters"],
            "idf": ["IDF", "Israeli army", "the Israeli military", "الجيش الإسرائيلي", "جيش الاحتلال"],
            "houthis": ["Houthis", "Houthi rebels", "Ansar Allah", "Ansarallah", "أنصار الله", "الحوثيين", "جماعة الحوثي"],
        }
        for actor_key, spellings in groups.items():
            for spelling in spellings:
                with self.subTest(spelling=spelling):
                    self.assertEqual(resolver.resolve(spelling).actor_key, actor_key)

    def test_no_name_in_the_seed_belongs_to_two_actors(self):
        resolver = seed_resolver()
        self.assertEqual({key: keys for key, keys in resolver._by_name.items() if len(keys) > 1}, {})

    def test_resolution_carries_the_canonical_names(self):
        resolution = seed_resolver().resolve("Hizbullah")
        self.assertEqual((resolution.label, resolution.name_en, resolution.name_ar, resolution.type),
                         ("Hezbollah", "Hezbollah", "حزب الله", "armed_group"))
        self.assertEqual(resolution.method, "registry")

    def test_related_but_different_actors_stay_apart(self):
        resolver = seed_resolver()
        self.assertEqual(resolver.resolve("Kataib Hizbullah").actor_key, "kataib_hezbollah")
        self.assertEqual(resolver.resolve("Lebanese Forces").actor_key, "lebanese_forces_party")
        self.assertEqual(resolver.resolve("Lebanese Armed Forces").actor_key, "lebanese_army")
        # Hamas' full name without "movement" is not Hamas.
        self.assertTrue(resolver.resolve("Islamic Resistance").actor_key.startswith("raw:"))

    def test_unknown_actors_keep_their_own_name(self):
        resolution = seed_resolver().resolve("Tribal Elders of Marib")
        self.assertEqual(resolution.actor_key, raw_key("Tribal Elders of Marib"))
        self.assertEqual((resolution.label, resolution.name_en, resolution.method),
                         ("Tribal Elders of Marib", None, "unknown"))
        self.assertEqual(seed_resolver().resolve("tribal elders of marib").actor_key, resolution.actor_key)

    def test_a_name_two_actors_share_resolves_to_neither(self):
        actors = [Actor("a", "other", "Alpha Front", "", None, ("The Front",)),
                  Actor("b", "other", "Beta Front", "", None, ("The Front",))]
        resolution = ActorResolver(actors).resolve("The Front")
        self.assertEqual(resolution.actor_key, raw_key("The Front"))

    def test_fuzzy_skeleton_match_only_when_exact_fails(self):
        actors = [Actor("hezbollah", "armed_group", "Hezbollah", "حزب الله", "LB", ())]
        resolution = ActorResolver(actors).resolve("Hizbollah")
        self.assertEqual((resolution.actor_key, resolution.method), ("hezbollah", "registry_fuzzy"))

    def test_fuzzy_match_against_the_seed_still_finds_spelling_variants(self):
        resolver = seed_resolver()
        for spelling, actor_key in [("Hezbullah", "hezbollah"), ("Islamic Jehad", "islamic_jihad"),
                                    ("Israeli Defence Forces", "idf"), ("Emirates government", "uae_government"),
                                    ("Ansarullah", "houthis"), ("Kataeb Hezbollah", "kataib_hezbollah")]:
            with self.subTest(spelling=spelling):
                self.assertEqual(resolver.resolve(spelling).actor_key, actor_key)

    def test_generic_words_and_people_are_not_fuzzy_matched_to_the_seed(self):
        # "UAE government"'s skeleton once lost its all-vowel "uae" and took
        # every bare "government"; "Nasrallah" shared "Ansarallah"'s "nsrl";
        # "Israelis" shared the alias "Israel"'s "isrl".
        resolver = seed_resolver()
        for name in ["government", "the government", "army", "ministry", "police", "military",
                     "Nasrallah", "Netanyahu", "Sinwar",
                     "Israeli", "Israelis", "the Israelis", "Jordanian", "Jordanians", "Bahrainis", "Lebanese"]:
            with self.subTest(name=name):
                resolution = resolver.resolve(name)
                self.assertEqual((resolution.actor_key, resolution.method), (raw_key(name), "unknown"))

    def test_key_folding(self):
        self.assertEqual(actor_name_key("The Houthis"), actor_name_key("Houthi"))
        self.assertEqual(actor_name_key("Houthi rebels"), actor_name_key("Houthi"))
        self.assertEqual(actor_name_key("Hamas"), "hamas")
        self.assertEqual(actor_name_key("الحزب"), actor_name_key("حزب"))

    def test_annotate_dedupes_one_actor_named_twice(self):
        annotated = seed_resolver().annotate([
            {"name": "Hezbollah", "type": "political_party", "role": "fired rockets"},
            {"name": "حزب الله", "type": "armed_group", "role": "claimed the attack"},
            {"name": "Local council", "type": "government", "role": "asked for aid"},
            "not an actor",
        ])
        self.assertEqual([a["actor_key"] for a in annotated], ["hezbollah", raw_key("Local council")])
        self.assertEqual(annotated[0]["name"], "Hezbollah")
        self.assertEqual(annotated[0]["type"], "armed_group")  # the registry's type wins
        self.assertEqual(annotated[0]["role"], "fired rockets")
        self.assertEqual(annotated[1]["type"], "government")


class OverrideTests(unittest.TestCase):
    def test_a_merge_redirects_every_spelling_of_the_source(self):
        resolver = seed_resolver({
            f"actor:{raw_key('Hizb')}": {"actor_key": "hezbollah", "display_name": None},
        })
        resolution = resolver.resolve("HIZB")
        self.assertEqual((resolution.actor_key, resolution.method, resolution.label), ("hezbollah", "merged", "Hezbollah"))

    def test_merging_two_unknown_actors_uses_the_targets_label(self):
        resolver = seed_resolver({
            f"actor:{raw_key('Southern Resistance')}": {"actor_key": raw_key("Southern Resistance Forces"),
                                                        "display_name": "Southern Resistance Forces"},
        })
        resolution = resolver.resolve("southern resistance")
        self.assertEqual(resolution.actor_key, raw_key("Southern Resistance Forces"))
        self.assertEqual(resolution.label, "Southern Resistance Forces")

    def test_a_split_name_override_takes_a_spelling_out_of_its_registry_actor(self):
        resolver = seed_resolver({
            f"name:{actor_name_key('Ansar Allah')}": {"actor_key": raw_key("Ansar Allah"), "display_name": "Ansar Allah"},
        })
        self.assertEqual(resolver.resolve("Ansar Allah").actor_key, raw_key("Ansar Allah"))
        self.assertEqual(resolver.resolve("Houthis").actor_key, "houthis")
        # What the registry alone says is still available for restoring.
        self.assertEqual(resolver.default_key("Ansar Allah")[0], "houthis")

    def test_merging_a_registry_actor_moves_all_its_aliases(self):
        resolver = seed_resolver({"actor:qassam_brigades": {"actor_key": "hamas", "display_name": None}})
        self.assertEqual(resolver.resolve("كتائب القسام").actor_key, "hamas")
        self.assertEqual(resolver.resolve("Al-Qassam Brigades").actor_key, "hamas")

    def test_a_redirect_cycle_does_not_loop(self):
        resolver = seed_resolver({
            "actor:hamas": {"actor_key": "fatah", "display_name": None},
            "actor:fatah": {"actor_key": "hamas", "display_name": None},
        })
        self.assertIn(resolver.resolve("Hamas").actor_key, {"hamas", "fatah"})


class ProjectSummaryTests(unittest.TestCase):
    ROWS = [
        {"id": 1, "actors": [{"name": "Hezbollah", "type": "armed_group"}, {"name": "Village elders"}]},
        {"id": 2, "actors": [{"name": "Hizbullah"}, {"name": "village elders"}]},
        {"id": 3, "actors": [{"name": "حزب الله"}, {"name": "حزب الله"}]},
        {"id": 4, "actors": "not a list"},
    ]

    def test_counts_distinct_articles_per_resolved_actor(self):
        actors = project_actors.summarize_actors(self.ROWS, seed_resolver())
        by_key = {a["actor_key"]: a for a in actors}
        self.assertEqual(actors[0]["actor_key"], "hezbollah")
        self.assertEqual(by_key["hezbollah"]["article_count"], 3)
        self.assertEqual(by_key["hezbollah"]["name_ar"], "حزب الله")
        elders = by_key[raw_key("Village elders")]
        self.assertEqual((elders["article_count"], elders["in_registry"]), (2, False))
        self.assertEqual(elders["variants"][0]["spellings"], ["Village elders", "village elders"])

    def test_variants_say_which_correction_they_allow(self):
        actors = project_actors.summarize_actors(self.ROWS, seed_resolver())
        by_key = {a["actor_key"]: a for a in actors}
        hezbollah_variants = {v["name"]: v for v in by_key["hezbollah"]["variants"]}
        self.assertTrue(hezbollah_variants["Hizbullah"]["can_split"])
        self.assertFalse(hezbollah_variants["Hizbullah"]["merged_from"])
        elders = by_key[raw_key("Village elders")]["variants"][0]
        self.assertFalse(elders["can_split"])  # it is its own actor already

    def test_a_merged_in_actor_is_listed_as_merged_from(self):
        resolver = seed_resolver({
            f"actor:{raw_key('Village elders')}": {"actor_key": "hezbollah", "display_name": None},
        })
        actors = project_actors.summarize_actors(self.ROWS, resolver)
        self.assertEqual([a["actor_key"] for a in actors], ["hezbollah"])
        self.assertEqual(actors[0]["article_count"], 3)
        self.assertEqual(actors[0]["merged_from"], [{"actor_key": raw_key("Village elders"), "label": "Village elders"}])


if __name__ == "__main__":
    unittest.main()
