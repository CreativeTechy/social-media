"""English and Arabic names of the built-in event types, for PDFs generated
without a browser (services/reports/scheduled_reports.py). The dashboard
names them from its own catalogs (common.json `eventTypes`) and sends those
names with an export; the backend image holds only backend/, so a scheduled
run can't read them. tests/test_scheduled_reports.py keeps the two in step.
Custom types are named from their own label_en/label_ar."""

from __future__ import annotations

from services.events import event_types

BUILTIN_EVENT_TYPE_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "airstrike_shelling": "Airstrike / shelling",
        "armed_clash": "Armed clash",
        "explosion_ied": "Explosion / IED",
        "protest": "Protest",
        "arrest_detention": "Arrest / detention",
        "displacement": "Displacement",
        "ceasefire_negotiation": "Ceasefire / negotiation",
        "humanitarian_aid": "Humanitarian aid",
        "economic_measure": "Economic measure",
        "political_decision": "Political / official decision",
        "diplomacy": "Diplomacy",
        "election": "Election",
        "legal_court": "Court / legal",
        "crime": "Crime",
        "health": "Health",
        "natural_disaster": "Natural disaster",
        "infrastructure_accident": "Accident / infrastructure failure",
        "other": "Other event",
    },
    "ar": {
        "airstrike_shelling": "غارة جوية / قصف",
        "armed_clash": "اشتباك مسلح",
        "explosion_ied": "انفجار / عبوة ناسفة",
        "protest": "احتجاج",
        "arrest_detention": "اعتقال / احتجاز",
        "displacement": "نزوح",
        "ceasefire_negotiation": "وقف إطلاق نار / مفاوضات",
        "humanitarian_aid": "مساعدات إنسانية",
        "economic_measure": "إجراء اقتصادي",
        "political_decision": "قرار سياسي / رسمي",
        "diplomacy": "دبلوماسية",
        "election": "انتخابات",
        "legal_court": "قضاء / محاكم",
        "crime": "جريمة",
        "health": "صحة",
        "natural_disaster": "كارثة طبيعية",
        "infrastructure_accident": "حادث / عطل في البنية التحتية",
        "other": "حدث آخر",
    },
}


def event_type_labels(locale: str) -> dict[str, str]:
    """{key: name} for every built-in and custom (archived included) event
    type in `locale` - what an export's `event_type_labels` carries. A
    custom type with no Arabic label keeps its English one."""
    labels = dict(BUILTIN_EVENT_TYPE_LABELS.get(locale) or BUILTIN_EVENT_TYPE_LABELS["en"])
    for item in event_types.custom_types():
        name = (item.get("label_ar") if locale == "ar" else "") or item.get("label_en") or item["key"]
        labels[item["key"]] = name
    return labels
