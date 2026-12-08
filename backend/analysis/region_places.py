"""Place names region_detection.py scans article text for, beyond the
country names and capitals in services/competitors/countries.py.

The content this product analyzes is mostly Middle East news, which names
a city or district ("Aden", "Khan Younis", "صنعاء") far more often than the
country - and much of it is in Arabic. This is a bounded table of the
region's major cities and areas, not a gazetteer: the location stage
(services/geo/) does the real geoparsing when one is imported, and its
event sites override this scan's answer (see article_locations.py).

Two kinds of entry:
- plain: the name votes for its country.
- ambiguous: the name is also another place or an everyday word ("Tripoli"
  is in Libya and Lebanon, "جنين" also means "fetus", "مسقط" also means
  "birthplace"). It votes only for a listed candidate the same article
  already names some other way, and is dropped otherwise.

Keys are lowercase (English) or as written (Arabic); region_detection.py
folds Arabic keys with services.geo.names.name_key, so spelling variants of
alef/taa marbuta and the definite article need not be listed.
"""

from __future__ import annotations

# Middle East cities and areas that aren't national capitals (those are in
# countries.CITY_ALIASES), plus the romanizations news actually uses.
# Jerusalem stays out for the same reason as in CITY_ALIASES.
ENGLISH_PLACES: dict[str, str] = {
    # Palestine
    "gaza": "PS", "gaza city": "PS", "gaza strip": "PS", "khan younis": "PS", "khan yunis": "PS",
    "jabalia": "PS", "deir al-balah": "PS", "deir el-balah": "PS", "nuseirat": "PS",
    "west bank": "PS", "nablus": "PS", "jenin": "PS", "hebron": "PS", "bethlehem": "PS",
    "jericho": "PS", "tulkarm": "PS", "qalqilya": "PS",
    # Israel
    "tel aviv": "IL", "haifa": "IL", "eilat": "IL", "ashkelon": "IL", "ashdod": "IL",
    "beersheba": "IL", "netanya": "IL",
    # Lebanon
    "sidon": "LB", "saida": "LB", "baalbek": "LB", "nabatieh": "LB", "byblos": "LB",
    "jounieh": "LB", "zahle": "LB", "dahieh": "LB", "dahiyeh": "LB", "bekaa": "LB",
    # Syria
    "aleppo": "SY", "homs": "SY", "hama": "SY", "latakia": "SY", "idlib": "SY",
    "deir ez-zor": "SY", "deir ezzor": "SY", "deir el-zour": "SY", "raqqa": "SY",
    "daraa": "SY", "tartus": "SY", "qamishli": "SY", "suwayda": "SY", "sweida": "SY",
    # Iraq
    "mosul": "IQ", "basra": "IQ", "erbil": "IQ", "kirkuk": "IQ", "najaf": "IQ",
    "karbala": "IQ", "fallujah": "IQ", "ramadi": "IQ", "sulaymaniyah": "IQ", "tikrit": "IQ",
    # Yemen
    "sana'a": "YE", "sana’a": "YE", "aden": "YE", "hodeidah": "YE", "hudaydah": "YE",
    "taiz": "YE", "ta'iz": "YE", "marib": "YE", "ma'rib": "YE", "mukalla": "YE",
    "saada": "YE", "sa'dah": "YE", "dhamar": "YE", "hadramout": "YE", "hadramawt": "YE",
    "hadhramaut": "YE", "shabwa": "YE", "abyan": "YE", "lahj": "YE", "al-mahra": "YE",
    # Saudi Arabia
    "jeddah": "SA", "jiddah": "SA", "mecca": "SA", "makkah": "SA", "medina": "SA",
    "madinah": "SA", "dammam": "SA", "khobar": "SA", "taif": "SA", "tabuk": "SA",
    "abha": "SA", "jizan": "SA", "jazan": "SA", "najran": "SA", "neom": "SA",
    # Gulf
    "dubai": "AE", "sharjah": "AE", "ajman": "AE", "fujairah": "AE", "ras al khaimah": "AE",
    "salalah": "OM", "sohar": "OM",
    # Egypt
    "alexandria": "EG", "giza": "EG", "port said": "EG", "suez": "EG", "luxor": "EG",
    "aswan": "EG", "sinai": "EG", "sharm el-sheikh": "EG", "sharm el sheikh": "EG",
    # Jordan
    "aqaba": "JO", "zarqa": "JO", "irbid": "JO",
    # Iran
    "isfahan": "IR", "shiraz": "IR", "tabriz": "IR", "mashhad": "IR", "qom": "IR",
    "bandar abbas": "IR",
    # Turkey
    "istanbul": "TR", "izmir": "TR", "antalya": "TR", "gaziantep": "TR",
    # North Africa / Sudan
    "benghazi": "LY", "misrata": "LY", "omdurman": "SD", "port sudan": "SD", "darfur": "SD",
    "el fasher": "SD", "casablanca": "MA", "marrakesh": "MA", "oran": "DZ", "sfax": "TN",
}

# Names that need the article to corroborate one of their candidates.
ENGLISH_AMBIGUOUS_PLACES: dict[str, tuple[str, ...]] = {
    "tripoli": ("LY", "LB"),
    "rafah": ("PS", "EG"),
    "georgia": ("GE",),         # also the US state
    "san jose": ("CR",),        # also the US city
    "georgetown": ("GY",),
    "kingston": ("JM",),
    "santiago": ("CL",),
    "wellington": ("NZ",),
    "tyre": ("LB",),            # also an everyday word
}


ARABIC_PLACES: dict[str, str] = {
    # Capitals and major world cities
    "بيروت": "LB", "دمشق": "SY", "بغداد": "IQ", "صنعاء": "YE", "القاهرة": "EG",
    "الرياض": "SA", "الدوحة": "QA", "المنامة": "BH", "أبوظبي": "AE", "أبو ظبي": "AE",
    "طهران": "IR", "أنقرة": "TR", "الخرطوم": "SD", "واشنطن": "US", "نيويورك": "US",
    "موسكو": "RU", "لندن": "GB", "باريس": "FR", "بكين": "CN", "برلين": "DE",
    "كابول": "AF", "إسلام آباد": "PK", "رام الله": "PS", "كييف": "UA",
    # Palestine
    "غزة": "PS", "قطاع غزة": "PS", "خان يونس": "PS", "جباليا": "PS", "دير البلح": "PS",
    "النصيرات": "PS", "الضفة الغربية": "PS", "نابلس": "PS", "بيت لحم": "PS",
    "أريحا": "PS", "طولكرم": "PS", "قلقيلية": "PS",
    # Israel
    "تل أبيب": "IL", "حيفا": "IL", "إيلات": "IL", "عسقلان": "IL", "أسدود": "IL",
    "بئر السبع": "IL", "نتانيا": "IL",
    # Lebanon
    "صيدا": "LB", "بعلبك": "LB", "النبطية": "LB", "جبيل": "LB", "جونية": "LB",
    "زحلة": "LB", "الضاحية الجنوبية": "LB",
    # Syria
    "حلب": "SY", "اللاذقية": "SY", "إدلب": "SY", "دير الزور": "SY",
    "طرطوس": "SY", "القامشلي": "SY", "السويداء": "SY",
    # Iraq
    "الموصل": "IQ", "البصرة": "IQ", "أربيل": "IQ", "كركوك": "IQ", "النجف": "IQ",
    "كربلاء": "IQ", "الفلوجة": "IQ", "الرمادي": "IQ", "السليمانية": "IQ", "تكريت": "IQ",
    # Yemen
    "عدن": "YE", "الحديدة": "YE", "تعز": "YE", "المكلا": "YE", "صعدة": "YE",
    "ذمار": "YE", "حضرموت": "YE", "شبوة": "YE", "أبين": "YE", "لحج": "YE",
    # Saudi Arabia
    "مكة": "SA", "مكة المكرمة": "SA", "المدينة المنورة": "SA", "الدمام": "SA",
    "الطائف": "SA", "تبوك": "SA", "أبها": "SA", "جازان": "SA",
    "جيزان": "SA", "نجران": "SA", "نيوم": "SA",
    # Gulf
    "دبي": "AE", "الشارقة": "AE", "عجمان": "AE", "الفجيرة": "AE", "رأس الخيمة": "AE",
    "صلالة": "OM",
    # Egypt
    "الإسكندرية": "EG", "الجيزة": "EG", "بورسعيد": "EG", "بور سعيد": "EG",
    "السويس": "EG", "أسوان": "EG", "سيناء": "EG", "شرم الشيخ": "EG",
    # Jordan
    "إربد": "JO",
    # Iran / Turkey
    "أصفهان": "IR", "شيراز": "IR", "تبريز": "IR",
    "إسطنبول": "TR", "اسطنبول": "TR", "إزمير": "TR",
    # North Africa / Sudan
    "بنغازي": "LY", "مصراتة": "LY", "أم درمان": "SD", "بورتسودان": "SD", "دارفور": "SD",
    "الفاشر": "SD", "الدار البيضاء": "MA", "مراكش": "MA", "وهران": "DZ", "صفاقس": "TN",
}

# Also an everyday Arabic word, a common personal name, or a second place.
ARABIC_AMBIGUOUS_PLACES: dict[str, tuple[str, ...]] = {
    "طرابلس": ("LY", "LB"),
    "عمان": ("OM", "JO"),       # Oman and Amman are spelled alike
    "رفح": ("PS", "EG"),
    "جنين": ("PS",),            # "fetus"
    "الخليل": ("PS",),          # "close friend", and the name Khalil
    "صور": ("LB",),             # "pictures"
    "حماة": ("SY",),            # "protectors"
    "مأرب": ("YE",),            # "مآرب" (aims) folds to the same letters
    "جدة": ("SA",),             # "grandmother"
    "الأقصر": ("EG",),          # "the shortest"
    "العقبة": ("JO",),          # "the obstacle"
    "الزرقاء": ("JO",),         # "blue"
    "مسقط": ("OM",),            # "birthplace" (مسقط رأسه)
    "الرباط": ("MA",),          # "the bond"
    "جورجيا": ("GE",),          # also the US state
    "الخبر": ("SA",),           # "the news"
    "مشهد": ("IR",),            # "scene" (المشهد السياسي)
    "قم": ("IR",),              # "do / stand up" (قم بتحميل)
    "حمص": ("SY",),             # "chickpeas"
    "البقاع": ("LB",),          # "places" (في شتى بقاع الأرض)
    "درعا": ("SY",),            # "shield" (درعاً بشرياً, "human shield")
    "الرقة": ("SY",),           # "tenderness"
    "المهرة": ("YE",),          # "the skilled" (العمال المهرة)
}

# Arabic nationality words, as the masculine singular; region_detection.py
# expands each into its feminine and plural forms.
ARABIC_DEMONYMS: dict[str, str] = {
    "إسرائيلي": "IL", "أمريكي": "US", "أميركي": "US", "يمني": "YE", "سعودي": "SA",
    "لبناني": "LB", "سوري": "SY", "عراقي": "IQ", "أردني": "JO", "مصري": "EG",
    "إيراني": "IR", "فلسطيني": "PS", "قطري": "QA", "كويتي": "KW", "بحريني": "BH",
    "عماني": "OM", "إماراتي": "AE", "روسي": "RU", "ليبي": "LY", "تونسي": "TN",
    "جزائري": "DZ", "مغربي": "MA", "سوداني": "SD", "بريطاني": "GB", "فرنسي": "FR",
    "ألماني": "DE", "صيني": "CN", "تركي": "TR", "أوكراني": "UA", "باكستاني": "PK",
    "أفغاني": "AF",
}

# Feminine (ة, folded to ه), plural and dual endings on a demonym.
ARABIC_DEMONYM_SUFFIXES = ("", "ة", "ين", "ون", "ان")
