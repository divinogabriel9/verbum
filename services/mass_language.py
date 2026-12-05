"""Mass surface language for Order of Mass slide texts.

English remains the default. Tagalog uses Filipino Ordo wording as printed in
common Philippine missalettes (e.g. Sambuhay / Aklat ng Pagmimisa sa Roma).
Cebuano (Bisaya) uses the Misa Bisaya Ordo and Sulugoon daily readings.
"""

from __future__ import annotations

from typing import Final

ALLOWED_MASS_LANGUAGES: Final[frozenset[str]] = frozenset({"english", "tagalog", "cebuano"})

# Mass languages that have their own daily readings source.
READINGS_LANGUAGES: Final[frozenset[str]] = frozenset({"english", "tagalog", "cebuano"})

# When the user picks a mass language, apply these rite defaults unless they
# explicitly override later in the wizard.
MASS_LANGUAGE_DEFAULTS: Final[dict[str, dict[str, str]]] = {
    "english": {
        "creed_choice": "nicene",
        "our_father_choice": "english",
    },
    "tagalog": {
        "creed_choice": "apostles",
        "our_father_choice": "tagalog",
    },
    "cebuano": {
        "creed_choice": "apostles",
        "our_father_choice": "visaya",
    },
}

_MASS_LANGUAGE_ALIASES: Final[dict[str, str]] = {
    "filipino": "tagalog",
    "fil": "tagalog",
    "tl": "tagalog",
    "tgl": "tagalog",
    "visaya": "cebuano",
    "bisaya": "cebuano",
    "binisaya": "cebuano",
    "sugbuanon": "cebuano",
    "ceb": "cebuano",
}


def normalize_mass_language(value: str | None) -> str:
    lang = (value or "english").strip().lower().replace("-", "_").replace(" ", "_")
    lang = _MASS_LANGUAGE_ALIASES.get(lang, lang)
    if lang not in ALLOWED_MASS_LANGUAGES:
        return "english"
    return lang


def readings_language_for(language: str | None) -> str:
    """Lectionary source language for a Mass language."""
    lang = normalize_mass_language(language)
    return lang if lang in READINGS_LANGUAGES else "english"


def defaults_for_mass_language(language: str | None) -> dict[str, str]:
    lang = normalize_mass_language(language)
    return dict(MASS_LANGUAGE_DEFAULTS.get(lang, MASS_LANGUAGE_DEFAULTS["english"]))


# Gospel Acclamation sandwich refrain. Unknown / future Mass languages fall
# back to the Latin-rite English spelling so new languages stay formatted.
GOSPEL_ACCLAMATION_REFRAIN: Final[dict[str, str]] = {
    "english": "Alleluia! Alleluia!",
    "tagalog": "Aleluya! Aleluya!",
    "visaya": "Aleluya! Aleluya!",
    "cebuano": "Aleluya! Aleluya!",
    "malay": "Alleluya! Alleluya!",
    "korean": "알렐루야! 알렐루야!",
    "chinese": "阿肋路亚！阿肋路亚！",
}

# Lent replaces Alleluia with a Gospel acclamation (one common option per language).
GOSPEL_ACCLAMATION_REFRAIN_LENTEN: Final[dict[str, str]] = {
    "english": "Praise to you, Lord Jesus Christ,\nKing of endless glory!",
    "tagalog": "Pinupuri ka namin,\nPanginoong Hesukristo!",
    "visaya": "Daygon ka, Ginoong Hesukristo,\nHari sa himaya nga walay katapusan!",
    "cebuano": "Daygon ka, Ginoong Hesukristo,\nHari sa himaya nga walay katapusan!",
    "malay": "Terpujilah Engkau, Tuhan Yesus Kristus,\nRaja kemuliaan yang kekal!",
    "korean": "찬미받으소서, 주 예수 그리스도님,\n영원한 영광의 왕이시여!",
    "chinese": "基督，我们赞美你，\n永存荣耀的君王！",
}

_LANGUAGE_ALIASES: Final[dict[str, str]] = {
    "filipino": "tagalog",
    "fil": "tagalog",
    "tl": "tagalog",
    "tgl": "tagalog",
    "bisaya": "cebuano",
    "visaya": "cebuano",
    "binisaya": "cebuano",
    "ceb": "cebuano",
    "en": "english",
    "bm": "malay",
    "ms": "malay",
    "ko": "korean",
    "zh": "chinese",
    "zh_cn": "chinese",
    "zh_tw": "chinese",
}


READING_SECTION_LABELS: Final[dict[str, dict[str, str]]] = {
    "english": {
        "first": "First Reading",
        "second": "Second Reading",
    },
    "tagalog": {
        "first": "Unang Pagbasa",
        "second": "Ikalawang Pagbasa",
    },
    "cebuano": {
        "first": "Unang Pagbasa",
        "second": "Ikaduhang Pagbasa",
    },
}


def reading_section_label(which: str, language: str | None) -> str:
    """Localized First / Second Reading heading for LOTW cards."""
    lang = (language or "english").strip().lower().replace("-", "_").replace(" ", "_")
    lang = _LANGUAGE_ALIASES.get(lang, lang)
    labels = READING_SECTION_LABELS.get(lang) or READING_SECTION_LABELS["english"]
    key = "second" if (which or "").strip().lower() in {"second", "2", "ii"} else "first"
    return labels.get(key) or READING_SECTION_LABELS["english"][key]


def gospel_acclamation_refrain(
    language: str | None,
    *,
    season: str | None = None,
    style: str | None = None,
) -> str:
    """Localized Gospel acclamation plate refrain (Alleluia or Lenten)."""
    lang = (language or "english").strip().lower().replace("-", "_").replace(" ", "_")
    lang = _LANGUAGE_ALIASES.get(lang, lang)
    style_key = (style or "").strip().lower()
    if not style_key:
        from services.mass_season_defaults import normalize_season_key

        style_key = "lenten" if normalize_season_key(season) == "lent" else "alleluia"
    if style_key == "lenten":
        return GOSPEL_ACCLAMATION_REFRAIN_LENTEN.get(
            lang, GOSPEL_ACCLAMATION_REFRAIN_LENTEN["english"]
        )
    return GOSPEL_ACCLAMATION_REFRAIN.get(lang, GOSPEL_ACCLAMATION_REFRAIN["english"])
