import unittest

from analysis.figure_counts import figure_count, figure_kind, parse_count


def _count(text):
    parsed = parse_count(text)
    return None if parsed is None else (parsed["min"], parsed["max"], parsed["approximate"])


class ParseCountTests(unittest.TestCase):
    def test_english(self):
        cases = {
            "11": (11, 11, False),
            "11 people, including 3 children": (11, 11, False),
            "1,200": (1200, 1200, False),
            "at least 30": (30, None, True),
            "more than 1,200": (1200, None, True),
            "30+": (30, None, True),
            "up to 50": (None, 50, True),
            "about 40": (40, 40, True),
            "nearly 2,000": (2000, 2000, True),
            "10-15": (10, 15, False),
            "between 10 and 15": (10, 15, False),
            "twenty-five": (25, 25, False),
            "two hundred and five": (205, 205, False),
            "1.2 million": (1200000, 1200000, False),
            "a dozen": (12, 12, False),
            "about two dozen": (24, 24, True),
            "dozens": (24, None, True),
            "hundreds": (200, None, True),
            "tens of thousands": (20000, None, True),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_count(text), expected)

    def test_arabic_digits_and_words(self):
        cases = {
            "٢٣ شهيدا": (23, 23, False),
            "أكثر من ٥٠": (50, None, True),
            "نحو 300": (300, 300, True),
            "بين ١٠ و١٥": (10, 15, False),
            "من 10 إلى 20 شخصا": (10, 20, False),
            "خمسة وعشرون": (25, 25, False),
            "ثلاثة عشر": (13, 13, False),
            "مئة وخمسون": (150, 150, False),
            "ثلاثمئة": (300, 300, False),
            "ألفين": (2000, 2000, False),
            "ثلاثة آلاف": (3000, 3000, False),
            "عشرات": (20, None, True),
            "مئات": (200, None, True),
            "عشرات الآلاف": (20000, None, True),
            # A unit and a ten joined by و is a range, not 15 - Arabic
            # compounds put the unit before a tens word (خمسة وعشرون).
            "بين خمسة وعشرة": (5, 10, False),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_count(text), expected)

    def test_a_range_shares_its_scale_word(self):
        cases = {
            "10 to 12 thousand": (10000, 12000, False),
            "1-2 thousand": (1000, 2000, False),
            "1-2 million": (1000000, 2000000, False),
            "two to three hundred": (200, 300, False),
            "بين ١٠ و١٢ ألف": (10000, 12000, False),
            # Scaling the bare half would overshoot the other end: keep it.
            "500 to 2 thousand": (500, 2000, False),
            "1,200-1,500": (1200, 1500, False),
            "10 to 12": (10, 12, False),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_count(text), expected)

    def test_a_digit_after_a_scale_word_continues_the_number(self):
        cases = {
            "ألف و500": (1500, 1500, False),
            "two thousand and 50": (2050, 2050, False),
            "ألفين و300": (2300, 2300, False),
            "ألفين وخمسمئة": (2500, 2500, False),
            "مئتان وخمسون": (250, 250, False),
            # Larger than the scale: a second number, so still a range.
            "بين ألف و2000": (1000, 2000, False),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_count(text), expected)

    def test_a_trailing_lower_bound(self):
        cases = {
            "2 or more": (2, None, True),
            "30 or more people": (30, None, True),
            "100-plus": (100, None, True),
            "30 أو أكثر": (30, None, True),
            "٥٠ فأكثر": (50, None, True),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_count(text), expected)

    def test_no_one_is_zero_not_one(self):
        for text in ("no one", "No-one", "not one", "none", "nobody", "zero", "لا أحد", "لم يصب أحد"):
            with self.subTest(text=text):
                self.assertEqual(_count(text), (0, 0, False))
        # A lower bound with a negation in it is still that bound.
        self.assertEqual(_count("no fewer than one"), (1, None, True))
        self.assertEqual(_count("ما لا يقل عن واحد"), (1, None, True))
        self.assertEqual(_count("one"), (1, 1, False))

    def test_no_number_is_none(self):
        for text in ("several", "عدة", "", None):
            with self.subTest(text=text):
                self.assertIsNone(parse_count(text))


class FigureKindTests(unittest.TestCase):
    def test_label_decides_when_the_model_gave_no_kind(self):
        cases = {
            "killed": "killed", "death toll": "killed", "قتلى": "killed",
            "people injured": "injured", "جرحى": "injured",
            "displaced": "displaced", "نازحين": "displaced",
            "arrested": "arrested", "معتقلين": "arrested",
            "killed or injured": "other",  # combined - can't be split
            "fuel price": "other",
        }
        for label, expected in cases.items():
            with self.subTest(label=label):
                self.assertEqual(figure_kind(label), expected)

    def test_released_prisoners_are_not_arrests(self):
        for label in ("prisoners released", "Palestinian prisoners freed", "detainees exchanged",
                      "أسرى محررين", "الإفراج عن معتقلين"):
            with self.subTest(label=label):
                self.assertEqual(figure_kind(label), "other")
        self.assertEqual(figure_count("prisoners released", "90")["min"], None)
        self.assertEqual(figure_kind("prisoners"), "arrested")
        self.assertEqual(figure_kind("people detained"), "arrested")

    def test_a_valid_model_kind_wins(self):
        self.assertEqual(figure_kind("casualties", "injured"), "injured")
        self.assertEqual(figure_kind("killed", "other"), "other")
        self.assertEqual(figure_kind("killed", "nonsense"), "killed")

    def test_only_people_counts_are_parsed(self):
        self.assertEqual(figure_count("fuel price", "98"), {"kind": "other", "min": None, "max": None, "approximate": False})
        self.assertEqual(figure_count("killed", "11")["min"], 11)


if __name__ == "__main__":
    unittest.main()
