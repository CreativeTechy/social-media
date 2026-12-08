import unittest
from datetime import date, datetime, timezone

from arabic_dates import ARABIC_DIGITS, gregorian_month, hijri_month, hijri_to_gregorian
from services.evidence import workspace
from timestamps import PRECISION_DAY, PRECISION_EXACT, PRECISION_UNKNOWN, parse_published


NOW = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)


def _parsed(raw):
    parsed, precision = parse_published(raw, now=NOW)
    return (parsed.replace(tzinfo=None) if parsed else None), precision


class ArabicGregorianTests(unittest.TestCase):
    def test_levantine_month_with_arabic_indic_digits(self):
        self.assertEqual(_parsed("٣ تشرين الثاني ٢٠٢٦"), (datetime(2026, 11, 3), PRECISION_DAY))

    def test_every_levantine_month(self):
        names = ["كانون الثاني", "شباط", "آذار", "نيسان", "أيار", "حزيران",
                 "تموز", "آب", "أيلول", "تشرين الأول", "تشرين الثاني", "كانون الأول"]
        for month, name in enumerate(names, start=1):
            self.assertEqual(_parsed(f"1 {name} 2025"), (datetime(2025, month, 1), PRECISION_DAY), name)

    def test_every_egyptian_gulf_month(self):
        names = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
                 "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
        for month, name in enumerate(names, start=1):
            self.assertEqual(_parsed(f"1 {name} 2025"), (datetime(2025, month, 1), PRECISION_DAY), name)

    def test_maghrebi_months(self):
        self.assertEqual(_parsed("3 شتنبر 2026"), (datetime(2026, 9, 3), PRECISION_DAY))
        self.assertEqual(_parsed("3 جويلية 2026"), (datetime(2026, 7, 3), PRECISION_DAY))

    def test_spelling_variants_without_hamza(self):
        self.assertEqual(_parsed("4 تشرين الاول 2026"), (datetime(2026, 10, 4), PRECISION_DAY))
        self.assertEqual(_parsed("4 ابريل 2026"), (datetime(2026, 4, 4), PRECISION_DAY))
        self.assertEqual(_parsed("4 اذار 2026"), (datetime(2026, 3, 4), PRECISION_DAY))

    def test_persian_digits(self):
        self.assertEqual(_parsed("۳ نوفمبر ۲۰۲۶"), (datetime(2026, 11, 3), PRECISION_DAY))

    def test_weekday_label_and_time_with_pm_marker(self):
        self.assertEqual(
            _parsed("نشر في: الثلاثاء، ٣ نوفمبر ٢٠٢٦ - ١٠:٣٠ م"),
            (datetime(2026, 11, 3, 22, 30), PRECISION_EXACT),
        )

    def test_midnight_am_marker(self):
        self.assertEqual(_parsed("3 نوفمبر 2026 12:05 ص"), (datetime(2026, 11, 3, 0, 5), PRECISION_EXACT))

    def test_era_marker_after_year_is_not_a_time(self):
        self.assertEqual(_parsed("3 نوفمبر 2026 م"), (datetime(2026, 11, 3), PRECISION_DAY))

    def test_double_month_name_style(self):
        self.assertEqual(_parsed("3 تشرين الثاني/نوفمبر 2026"), (datetime(2026, 11, 3), PRECISION_DAY))
        self.assertEqual(_parsed("3 تشرين الثاني (نوفمبر) 2026"), (datetime(2026, 11, 3), PRECISION_DAY))

    def test_mixed_arabic_digits_with_latin_month(self):
        self.assertEqual(_parsed("٣ November ٢٠٢٦"), (datetime(2026, 11, 3), PRECISION_DAY))
        self.assertEqual(_parsed("٢٠٢٦-١١-٠٣T٠٨:١٥:٠٠Z"), (datetime(2026, 11, 3, 8, 15), PRECISION_EXACT))

    def test_bidi_marks_are_ignored(self):
        self.assertEqual(_parsed("‏3 أكتوبر 2026‏"), (datetime(2026, 10, 3), PRECISION_DAY))

    def test_invalid_or_partial_dates_stay_unknown(self):
        for raw in ("30 فبراير 2026", "نوفمبر 2026", "3 نوفمبر 1970", "3 نوفمبر 2030"):
            self.assertEqual(_parsed(raw), (None, PRECISION_UNKNOWN), raw)

    def test_leading_iso_date_beats_a_later_arabic_date(self):
        for raw in ("2026-11-02 | 3 نوفمبر 2020", "2026-11-02 تحديث 3 نوفمبر 1990"):
            self.assertEqual(_parsed(raw), (datetime(2026, 11, 2), PRECISION_DAY), raw)

    def test_relative_dates_are_not_guessed(self):
        for raw in ("منذ ساعتين", "أمس", "اليوم", "قبل 3 أيام"):
            self.assertEqual(_parsed(raw), (None, PRECISION_UNKNOWN), raw)


class HijriTests(unittest.TestCase):
    def test_known_conversions(self):
        self.assertEqual(hijri_to_gregorian(1, 1, 1), date(622, 7, 19))
        self.assertEqual(hijri_to_gregorian(1447, 9, 1), date(2026, 2, 18))  # 1 Ramadan 1447
        self.assertEqual(hijri_to_gregorian(1447, 10, 1), date(2026, 3, 20))  # Eid al-Fitr 1447

    def test_out_of_range_raises(self):
        for args in ((1447, 13, 1), (1447, 2, 30), (1447, 1, 0)):
            with self.assertRaises(ValueError):
                hijri_to_gregorian(*args)

    def test_named_hijri_month(self):
        self.assertEqual(_parsed("١٥ جمادى الأولى ١٤٤٨ هـ"), (datetime(2026, 10, 27), PRECISION_DAY))
        self.assertEqual(_parsed("12 ذي الحجة 1447هـ"), (datetime(2026, 5, 29), PRECISION_DAY))

    def test_numeric_hijri_needs_era_marker(self):
        self.assertEqual(_parsed("1448/05/15 هـ"), (datetime(2026, 10, 27), PRECISION_DAY))
        self.assertEqual(_parsed("15-05-1448 هجري"), (datetime(2026, 10, 27), PRECISION_DAY))
        self.assertEqual(_parsed("1448/05/15"), (None, PRECISION_UNKNOWN))

    def test_leading_iso_date_beats_a_hijri_date(self):
        # 20 Jumada al-Ula 1448 converts arithmetically to 2026-11-01.
        self.assertEqual(_parsed("2026-11-02 - 20 جمادى الأولى 1448 هـ"), (datetime(2026, 11, 2), PRECISION_DAY))

    def test_gregorian_equivalent_wins(self):
        self.assertEqual(
            _parsed("15 جمادى الأولى 1448 هـ الموافق 6 نوفمبر 2026 م"),
            (datetime(2026, 11, 6), PRECISION_DAY),
        )


class SharedTableTests(unittest.TestCase):
    def test_month_lookup_is_spelling_insensitive(self):
        self.assertEqual(gregorian_month("كانون  الاول"), 12)
        self.assertEqual(hijri_month("جمادى الاولي"), 5)
        self.assertEqual(hijri_month("ذو الحجه"), 12)
        self.assertIsNone(gregorian_month("رمضان"))

    def test_workspace_claim_dates_use_the_shared_table(self):
        claim = "أعلن في 3 نوفمبر 2026 بعد اجتماع 4 تشرين الاول 2025".translate(ARABIC_DIGITS)
        self.assertEqual(workspace._AR_DATE.findall(claim), ["3 نوفمبر 2026", "4 تشرين الاول 2025"])


if __name__ == "__main__":
    unittest.main()


class EnglishPublishedTests(unittest.TestCase):
    def test_arabic_day_becomes_iso_date(self):
        from timestamps import english_published
        self.assertEqual(english_published("٣ تشرين الثاني ٢٠٢٦", now=NOW), "2026-11-03")

    def test_arabic_time_becomes_iso_timestamp(self):
        from timestamps import english_published
        self.assertEqual(english_published("3 نوفمبر 2026 10:30 م", now=NOW), "2026-11-03T22:30:00+00:00")

    def test_hijri_becomes_gregorian_iso(self):
        from timestamps import english_published
        english = english_published("15 جمادى الأولى 1448", now=NOW)
        self.assertEqual(english, _parsed("15 جمادى الأولى 1448")[0].date().isoformat())

    def test_english_round_trips_to_the_same_parse(self):
        from timestamps import english_published
        for raw in ("3 نوفمبر 2026", "3 نوفمبر 2026 10:30 م", "1448/05/15 هـ"):
            self.assertEqual(_parsed(english_published(raw, now=NOW)), _parsed(raw), raw)

    def test_latin_and_unreadable_dates_are_left_alone(self):
        from timestamps import english_published
        self.assertIsNone(english_published("2026-11-03", now=NOW))
        self.assertIsNone(english_published("Nov 3, 2026", now=NOW))
        self.assertIsNone(english_published("أمس", now=NOW))
        self.assertIsNone(english_published(None, now=NOW))


class StoreRowEnglishDateTests(unittest.TestCase):
    def test_row_stores_english_and_keeps_the_arabic_original(self):
        from services.articles import store
        row = store._row({"url": "u", "published": "٣ نوفمبر ٢٠٢٦"})
        self.assertEqual(row["published"], "2026-11-03")
        self.assertEqual(row["published_original"], "٣ نوفمبر ٢٠٢٦")
        self.assertEqual(row["published_precision"], PRECISION_DAY)

    def test_row_leaves_latin_dates_untouched(self):
        from services.articles import store
        row = store._row({"url": "u", "published": "2026-11-03"})
        self.assertEqual(row["published"], "2026-11-03")
        self.assertIsNone(row["published_original"])


class ArticleDateTests(unittest.TestCase):
    """QA: Arabic and invalid dates fell back to the import date."""

    CREATED = datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)

    def _date(self, **row):
        from services.intelligence.intelligence import article_date
        return article_date({"created_at": self.CREATED, **row})

    def test_arabic_published_counts_on_its_own_day(self):
        self.assertEqual(self._date(published="٢٠ تشرين الأول ٢٠٢٦").date(), date(2026, 10, 20))

    def test_parsed_published_at_wins(self):
        stored = datetime(2026, 10, 20, tzinfo=timezone.utc)
        self.assertEqual(self._date(published="whatever", published_at=stored), stored)

    def test_invalid_day_has_no_date(self):
        self.assertIsNone(self._date(published="32 نوفمبر 2026"))
        self.assertIsNone(self._date(published="2026-11-32"))

    def test_month_only_has_no_date(self):
        self.assertIsNone(self._date(published="كانون الأول 2025"))

    def test_no_publish_date_at_all_keeps_the_import_date(self):
        self.assertEqual(self._date(published=None), self.CREATED)
        self.assertEqual(self._date(published="  "), self.CREATED)


class PublishedSortTests(unittest.TestCase):
    """QA: "Newest first" sorted the date text alphabetically."""

    def test_published_sorts_on_the_parsed_timestamp(self):
        from services.articles.articles_query import _order_sql
        self.assertEqual(_order_sql("published", "desc"), "published_at desc nulls last, id desc")
        self.assertEqual(_order_sql("title", "asc"), "title asc, id asc")
