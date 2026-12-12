"""
GFCC-style full Mass deck (community footer, poster dividers). Readings from API/cache.

1920×1080 landscape. Slide fill uses the liturgical calendar color; body/muted/emphasis
text colors are chosen for contrast (never matching the background).
"""

from __future__ import annotations

import colorsys
import datetime as _dt
import json
import logging
import math
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Tuple

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_COLOR_TYPE
from pptx.enum.shapes import MSO_SHAPE, MSO_SHAPE_TYPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from services.community_config import get_community_name, get_logo_path
from services.hymn_library import get_hymn
from services.hymn_typography import HymnTypographySettings, typography_for_hymn_slide
from services.mass_text_format import (
    clean_lyrics_for_projection,
    ensure_lyric_section_breaks,
    parse_structured_lyric_sections_typed,
    pick_hymn_lyrics_for_slides,
    short_hymn_section_label,
    strip_reading_verse_markers,
)
from services.prayer_service import get_our_father, get_prayer
from services.prayer_templates import PENITENTIAL_ACT
from services.gospel_acclamation import (
    extract_gospel_acclamation_verse,
    wrap_gospel_acclamation_verse,
)
from services.mass_language import (
    gospel_acclamation_refrain,
    normalize_mass_language,
    reading_section_label,
)
from services.slide_kinds import normalize_slide_kinds
from services.mass_divider.fields import sunday_title_display
from services.mass_divider.templates import resolve_divider_template_id
from services.mass_divider.types import DIVIDER_TEMPLATE_DEFAULT, DIVIDER_TEMPLATE_IDS
from services.responsorial_reading import responsorial_section_title
from . import gfcc_flow_content as GFCC
from . import gfcc_flow_content_tagalog as GFCC_TL
from . import gfcc_flow_content_cebuano as GFCC_CEB
from .deck_template import (
    COLLECTION_FOOTER_TOP,
    COLLECTION_TITLE_H,
    CONTENT_BOTTOM_GAP,
    DIALOGUE_BOTTOM_GAP,
    FOOTER_HEIGHT,
    FOOTER_TOP_OFFSET,
    HYMN_BODY_TOP_OFFSET,
    HYMN_TITLE_BOX_H,
    LOGO_GAP,
    LOGO_TOP,
    MARGIN_SIDE,
    MARGIN_TOP,
    SLIDE_HEIGHT,
    SLIDE_WIDTH,
    _BRAND_BAND,
    _EMU_PER_INCH,
    _HYMN_DUAL_BOTTOM_CONT,
    _HYMN_DUAL_BOTTOM_FIRST,
    _HYMN_DUAL_CONT_BOX_H,
    _HYMN_DUAL_FIRST_BOX_H,
    _HYMN_DUAL_TOP_CONT,
    _HYMN_DUAL_TOP_FIRST,
    _HYMN_TITLE_TOP,
    _LYRIC_BODY_BOTTOM_MARGIN,
    _LOGO_MAX_H,
    _LOGO_MAX_W,
    _LYRIC_SAFE_SIDE_RATIO,
    _LYRIC_TEXTBOX_WIDTH_RATIO,
    _LYRIC_TF_SIDE_MARGIN,
)

logger = logging.getLogger(__name__)

_BG = RGBColor(18, 18, 22)
_GOLD_FALLBACK = RGBColor(220, 170, 90)
_BODY = RGBColor(245, 245, 245)
_MUTED = RGBColor(155, 155, 165)

# --- Theme 1 (the app's default deck theme — "LiturgyFlowTemplate1") -----------
# Built-in deck themes (selected via ``custom_theme.id`` from Mass Setup).
# Theme 1 keeps amber accents; Themes 2–3 are strict mono for readings/hymns.
# Mass dividers always use liturgical-season tint regardless of deck theme.
_THEME1_BG = RGBColor(0x00, 0x00, 0x00)        # black background (all non-divider slides)
_THEME1_PRIMARY = RGBColor(0xF0, 0xFD, 0xF4)   # off-white body text
_THEME1_MUTED = RGBColor(0xBC, 0xBA, 0xC6)     # muted secondary text
_THEME1_EMPHASIS = RGBColor(0xFF, 0xB8, 0x00)  # amber/gold accent / highlighted text
_THEME1_FONT = "Arial"                          # dialogue & reading body font

_THEME2_BG = RGBColor(0x00, 0x00, 0x00)        # Midnight — black bg
_THEME2_PRIMARY = RGBColor(0xFF, 0xFF, 0xFF)   # pure white text (titles + body)
_THEME2_MUTED = RGBColor(0xC8, 0xC8, 0xC8)
_THEME2_EMPHASIS = RGBColor(0xFF, 0xFF, 0xFF)

_THEME3_BG = RGBColor(0xFF, 0xFF, 0xFF)        # Paper — white bg
_THEME3_PRIMARY = RGBColor(0x00, 0x00, 0x00)   # pure black text (titles + body)
_THEME3_MUTED = RGBColor(0x4A, 0x4A, 0x4A)
_THEME3_EMPHASIS = RGBColor(0x00, 0x00, 0x00)

_DECK_THEME_IDS = frozenset({"theme1", "theme2", "theme3"})

_SLIDE_TEXT_PT = 55
_FOOTER_PT = 13

_MAX_CHARS_READING = 820
_MAX_MARKED_BODY = 2600
# Hymn / lyrics slides (black screen, gold title, white ALL CAPS body — projector style)
_LYRIC_MAX_LINES_PER_SLIDE = 6
_HYMN_DUAL_SOLO_PARAGRAPH_THRESHOLD = 6
_HYMN_TITLE_PT = 38.5
_HYMN_BODY_PT = 56.0
_HYMN_REF_TITLE_PT = 36.0
_HYMN_REF_BODY_PT = 75.0
_HYMN_REF_BODY_PT_MIN = 68.0
_HYMN_REF_BODY_FONT = "Poppins"
_HYMN_REF_LINE_SPACING = 0.7
_LYRIC_TITLE_DISPLAY_PT = _HYMN_TITLE_PT
_LYRIC_BODY_DISPLAY_PT = _HYMN_BODY_PT
_HYMN_BG = RGBColor(0, 0, 0)
_HYMN_GOLD_TITLE = RGBColor(255, 204, 77)
_HYMN_BODY_WHITE = RGBColor(255, 255, 255)
_HYMN_CHORUS_COLOR = RGBColor(0xFF, 0xB8, 0x00)
_HYMN_PAREN_COLOR = RGBColor(0x87, 0xCE, 0xEB)
_PAREN_IN_LYRICS_RE = re.compile(r"\([^)]*\)")
_HYMN_BRAND_WHITE = RGBColor(255, 255, 255)
_HYMN_FOOTER_MUTED = RGBColor(140, 140, 145)
_HYMN_TITLE_FONT = "Georgia"
_HYMN_BODY_FONT = "Poppins Bold"
# Section titles (LiturgyFlowTemplate1): Georgia bold underline, accent color, pinned
# to the top of the slide. Two sizes are used across the deck.
_SECTION_TITLE_FONT = "Georgia"
_SECTION_TITLE_TOP_IN = 0.12
_SECTION_TITLE_H_IN = 0.95
_SECTION_TITLE_PT_SMALL = 36.0
_SECTION_TITLE_PT_LARGE = 50.0
_GOSPEL_ACCLAMATION_BODY_PT = 69.0
_GOSPEL_ACCLAMATION_BODY_FONT = "Poppins Bold"
# Alleluya.Format.pptx sandwich (16:9 13.333×7.5 scaled onto the 20×11.25 canvas).
_GOSPEL_ACCLAMATION_PLATE_FONT = "Arial"
_GOSPEL_ACCLAMATION_PLATE_PT = 80.0
_GOSPEL_ACCLAMATION_VERSE_PT_MIN = 60.0
_GOSPEL_ACCLAMATION_VERSE_PT_MAX = 80.0
_GOSPEL_ACCLAMATION_REFRAIN_T = 1.2975
_GOSPEL_ACCLAMATION_REFRAIN_H = 1.508
_GOSPEL_ACCLAMATION_VERSE_T = 3.461
_GOSPEL_ACCLAMATION_VERSE_H = 4.328
_GOSPEL_ACCLAMATION_REFRAIN2_T = 8.444
_GOSPEL_ACCLAMATION_TL_PRIEST_PT = 88.0
_GOSPEL_ACCLAMATION_TL_ALL_PT = 96.0
# GospelAcclamationFormat.English.pptx — 20×11.25, no section title.
_COMMUNITY_HEADER_PT = 15
_LYRIC_MIN_WORDS_PER_LINE = 3
_LYRIC_MIN_PT = 40
_LYRIC_MAX_PT = int(_HYMN_REF_BODY_PT)
_LYRIC_SOFT_WRAP_CHARS = 46
_LYRIC_FIT_WIDTH_SAFETY = 0.96
_LYRIC_FIT_HEIGHT_SAFETY = 0.90
# Em->inch width fudge for Poppins Bold ALL CAPS on the projector surface. The
# previous 0.80 under-measured wide lines, so the auto-fit never shrank them and
# the text wrapped/overflowed the box (covering the title on dense slides). 0.92
# still under-measured a few long verse lines (e.g. Your Heart Today dual slide 2),
# so PowerPoint soft-wrapped one more visual line than the model predicted; with
# MIDDLE anchor on a top-flush dual box that spill reads as top overflow. 0.94
# matches observed Poppins Bold cap widths (manual 72 pt fit on that slide).
_LYRIC_WIDTH_CALIBRATION = 0.94
# Rendered line pitch vs. nominal at the configured line spacing (Poppins runs a
# little taller than the bare spacing factor implies).
_LYRIC_LINE_PITCH_FACTOR = 1.20
# Compact section markers (i / chor. / br.) when Music Ministry toggle is on.
_HYMN_SECTION_LABEL_PT = 28.0
# Reserve room for the marker row + breathing space before lyrics.
_HYMN_SECTION_LABEL_RESERVE_IN = 0.95
_HYMN_SECTION_LABEL_SPACE_AFTER_PT = 28.0
_SHOW_HYMN_SECTION_LABELS = False

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_REFERENCE_DECK_FILENAME = "GCCC24May2026_Eastertide.pptx"
_REFERENCE_SLIDE_PRE_MASS = 0
_REFERENCE_SLIDE_PENITENTIAL = (7, 8)
_REFERENCE_SLIDE_KYRIE = 9
_LAMB_OF_GOD_TEMPLATE_FILENAME = "lamb_of_god_slide.pptx"
_LAMB_OF_GOD_SLIDE_INDEX = 0
_SIGN_OF_PEACE_TEMPLATE_FILENAME = "sign_of_peace_slide.pptx"
_SIGN_OF_PEACE_SLIDE_INDEX = 0
_GLORIA_TEMPLATE_FILENAME = "gloria_slides.pptx"
_KYRIE_TEMPLATE_FILENAME = "kyrie_slide.pptx"
_KYRIE_SLIDE_INDEX = 0
_KYRIE_TAGALOG_TEMPLATE_FILENAME = "kyrie_tagalog_slides.pptx"
_LOTW_TITLE_IMAGE_FILENAME = "liturgy_of_the_word_title.png"
_LOTW_TITLE_TEMPLATE_FILENAME = "liturgy_of_the_word_title_slide.pptx"
_LOTW_TITLE_SLIDE_INDEX = 0

# Bundled full-bleed poster art for the Liturgy of the Word / Eucharist divider
# slides. Four selectable designs each; chosen in Mass setup, default to design 1.
_POSTER_REFERENCE_DIR = _PROJECT_ROOT / "data" / "reference" / "posters"
_LOTW_POSTER_IDS = ("lotw1", "lotw2", "lotw3", "lotw4")
_LOTE_POSTER_IDS = ("lote1", "lote2", "lote3", "lote4")
_LOTW_POSTER_DEFAULT = "lotw1"
_LOTE_POSTER_DEFAULT = "lote1"
_GOSPEL_ACCLAMATION_TEMPLATE_FILENAME = "gospel_acclamation_slides.pptx"
_APOSTLES_CREED_TEMPLATE_FILENAME = "apostles_creed_slides.pptx"
_APOSTLES_CREED_TITLE = "Apostles' Creed"
_NICENE_CREED_TEMPLATE_FILENAME = "nicene_creed_slides.pptx"
_NICENE_CREED_TITLE = "Nicene Creed"

# --- Master template (single source of truth for fixed liturgical slides) -----
# LiturgyFlowTemplate1.pptx: the user-authored deck whose layout/typography the
# generated deck mirrors 1:1. Fixed (week-invariant) slides are cloned verbatim
# from it by 0-based index; only color is remapped (template green -> #ffb800,
# background -> black) and the parish footer/branding swapped in. Dynamic slides
# (readings, collection, sponsors, gospel verse) clone the matching layout and
# inject text. Dividers, posters, hymns and Our Father keep their own builders.
_MASTER_TEMPLATE_FILENAME = "LFTemplate1.pptx"
_MASTER_SLIDE = {
    "pre_mass": 0,
    "introductory_rites": 6,
    "penitential": (8, 9, 10),
    "kyrie": 11,
    "gloria": (12, 13, 14, 15),
    "lotw_prayer": 16,
    "first_reading": 18,
    "psalm": 19,
    "second_reading": 20,
    "gospel_acclamation_alleluia": 21,
    "gospel_acclamation_dialogue": 22,
    "gospel_acclamation_end": 23,
    "nicene_creed": (25, 26, 27, 28),
    "prayer_faithful": (30, 31),
    "lote_pray_brethren": 36,
    "preface_dialogue": 38,
    # A "Liturgy of the Eucharist" poster slide was inserted before the Sanctus,
    # shifting every section from the Sanctus onward by +1.
    "sanctus": 40,
    "mystery_of_faith": 42,
    "great_amen": 44,
    "sign_of_peace": 49,
    "lamb_of_god": 50,
    "communion_rite": 51,
    "welcoming_newcomers": 60,
    "mass_collection": 61,
    "post_communion": 58,
    "confession": 62,
    "final_blessing": 63,
}
_master_template: Optional[Presentation] = None
# Parish Deck DNA overrides (per-generation). When set, clone from the parish
# master using label-derived indices instead of stock LFTemplate1 indices.
_dna_master_path: Optional[Path] = None
_dna_slide_map: Optional[dict[str, list[int]]] = None
_master_templates_by_path: dict[str, Presentation] = {}


@contextmanager
def parish_deck_dna_context(
    path: Optional[Path | str] = None,
    slide_map: Optional[Mapping[str, Any]] = None,
) -> Iterator[None]:
    """Temporarily use a parish DNA master + slide map for clone operations."""
    global _dna_master_path, _dna_slide_map, _master_template
    prev_path, prev_map, prev_tpl = _dna_master_path, _dna_slide_map, _master_template
    try:
        if path and slide_map:
            _dna_master_path = Path(path)
            normalized: dict[str, list[int]] = {}
            for key, val in dict(slide_map).items():
                if isinstance(val, (list, tuple)):
                    normalized[str(key)] = [int(i) for i in val]
                elif val is not None:
                    normalized[str(key)] = [int(val)]
            _dna_slide_map = normalized
            _master_template = None
        yield
    finally:
        _dna_master_path = prev_path
        _dna_slide_map = prev_map
        _master_template = prev_tpl


def _active_master_spec(key: str):
    """Resolve section → slide index or tuple, preferring parish DNA when active."""
    if _dna_slide_map and key in _dna_slide_map:
        idxs = _dna_slide_map.get(key) or []
        if not idxs:
            return None
        if len(idxs) == 1:
            return int(idxs[0])
        return tuple(int(i) for i in idxs)
    return _MASTER_SLIDE.get(key)

# The new master dropped the Food Sponsors slide; reuse the previous template's
# layout (same Georgia-underline title + Arial Black name style) as the donor.
_FOOD_SPONSORS_TEMPLATE_FILENAME = "food_sponsors_template.pptx"

# Placeholder strings baked into the welcoming / collection / sponsor cards,
# replaced in-place when cloning so the authored format is preserved 1:1.
_TPL_CHURCH_NAME = "[insert church name]"
_TPL_COLLECTION_AMOUNT = "[ENTER AMOUNT]"
_TPL_COLLECTION_DATE = "[DATE]"
_TPL_SPONSOR_EXAMPLE = "KESHI GONZALES"
_TPL_SPONSOR_PLACEHOLDER = "[insert sponsor name]"

# Per-language Our Father slide sets extracted from the authored templates. The
# language picker clones the matching deck verbatim (recolored to amber/black);
# languages without a bundled deck fall back to the procedural builder.
_OUR_FATHER_DECKS = {
    "english": "our_father_english.pptx",
    "tagalog": "our_father_tagalog.pptx",
}

# Placeholder strings baked into the master reading cards; replaced in-place with
# the week's dynamic references when cloning (layout/typography preserved 1:1).
_TPL_FIRST_CITATION = "Jeremiah 20:10-13"
_TPL_SECOND_CITATION = "Romans 5:12-15"
_TPL_PSALM_SECTION = "Responsorial Psalm"
_TPL_PSALM_REF = "Psalm 69:8-10, 14, 17, 33-35"
_TPL_PSALM_ANTIPHON = "LORD, IN YOUR GREAT LOVE, ANSWER ME."

_REFERENCE_FOOTER_ZONE_TOP = int(SLIDE_HEIGHT * 0.78)
# When cloning master/reference slides we only want to drop the very-bottom footer
# tag (parish/section label, anchored ~10.3in). Some templates place legitimate
# liturgical responses (e.g. "All: It is right and just.", "All: Thanks be to
# God.") as low as ~9.4in, so the clone uses this tighter band — anything at/above
# it is treated as footer, everything above is kept as real content.
_CLONE_FOOTER_ZONE_TOP = int(SLIDE_HEIGHT * 0.90)
_reference_mass_deck: Optional[Presentation] = None
_lamb_of_god_template: Optional[Presentation] = None
_sign_of_peace_template: Optional[Presentation] = None
_gloria_template: Optional[Presentation] = None
_kyrie_template: Optional[Presentation] = None
_kyrie_tagalog_template: Optional[Presentation] = None
_lotw_title_template: Optional[Presentation] = None
_gospel_acclamation_template: Optional[Presentation] = None
_apostles_creed_template: Optional[Presentation] = None
_nicene_creed_template: Optional[Presentation] = None
# Cap parish DNA Presentation cache — each entry can be tens of MiB in RAM.
_MASTER_TEMPLATES_BY_PATH_MAX = 1


def clear_presentation_caches() -> None:
    """Drop cached python-pptx Presentation objects so RSS can fall after generate.

    Templates are re-loaded on the next deck build. Holding every section template
    forever is the main reason small Render instances OOM → Bad Gateway.
    """
    global _master_template, _reference_mass_deck
    global _lamb_of_god_template, _sign_of_peace_template, _gloria_template
    global _kyrie_template, _kyrie_tagalog_template, _lotw_title_template
    global _gospel_acclamation_template, _apostles_creed_template, _nicene_creed_template
    _master_template = None
    _reference_mass_deck = None
    _lamb_of_god_template = None
    _sign_of_peace_template = None
    _gloria_template = None
    _kyrie_template = None
    _kyrie_tagalog_template = None
    _lotw_title_template = None
    _gospel_acclamation_template = None
    _apostles_creed_template = None
    _nicene_creed_template = None
    _master_templates_by_path.clear()


@dataclass(frozen=True)
class DeckBrandingOptions:
    include_logo: bool = True
    include_name: bool = True
    # Developer option: when False, the bottom community/section footer tag (the
    # small ~12pt line) is omitted from every slide. Off by default.
    include_footer: bool = False
    # When set (e.g. guest demo watermark), footer brand uses this instead of
    # the parish community name — without enabling parish logo/name branding.
    footer_brand: str = ""


_deck_branding = DeckBrandingOptions()
_ACTIVE_MASS_LANG = "english"
_ACTIVE_SEASON = "ordinary_time"
_ACTIVE_KYRIE_CHOICE = "english"
_ACTIVE_KYRIE_TAGALOG_SLIDE = 1


def _mass_lang() -> str:
    return _ACTIVE_MASS_LANG or "english"


def _mass_season() -> str:
    return _ACTIVE_SEASON or "ordinary_time"


@contextmanager
def _mass_lang_override(language: str | None) -> Iterator[None]:
    """Temporarily switch deck language for one rite (penitential / creed / sanctus)."""
    global _ACTIVE_MASS_LANG
    prev = _ACTIVE_MASS_LANG
    override = (language or "").strip()
    if override:
        _ACTIVE_MASS_LANG = normalize_mass_language(override)
    try:
        yield
    finally:
        _ACTIVE_MASS_LANG = prev


def _use_english_rite_templates() -> bool:
    """English-only reference PPT decks; skip when Mass language is vernacular."""
    return _mass_lang() == "english"


_FLOW_MODULES = {
    "english": GFCC,
    "tagalog": GFCC_TL,
    "cebuano": GFCC_CEB,
}


def _flow():
    """Order-of-Mass dialogue / cue text for the active Mass language."""
    return _FLOW_MODULES.get(_mass_lang(), GFCC)


def _prayer(name: str) -> str:
    return get_prayer(name, language=_mass_lang())


# Section / footer titles per Mass language. Missing keys fall back to English.
_SECTION_TITLES: Dict[str, Dict[str, str]] = {
    "english": {
        "intro_rites": "Introductory Rites",
        "penitential": "Penitential Act",
        "kyrie": "Kyrie Eleison",
        "gloria": "Gloria",
        "lotw": "Liturgy of the Word",
        "gospel_acclamation": "",
        "apostles_creed": "Apostles' Creed",
        "nicene_creed": "Nicene Creed",
        "prayer_faithful": "Prayer of the Faithful",
        "lote": "Liturgy of the Eucharist",
        "sanctus": "Sanctus",
        "mystery_of_faith": "The Mystery of Faith",
        "eucharistic_prayer": "The Eucharistic Prayer",
        "sign_of_peace": "Sign of Peace",
        "lamb_of_god": "Lamb of God",
        "communion_rite": "The Communion Rite",
        "final_blessing": "Final Blessing",
        "year_word": "YEAR",
    },
    "tagalog": {
        "intro_rites": "Pasimula",
        "penitential": "Pagsisisi",
        "kyrie": "Panginoon, Kaawaan Mo Kami",
        "gloria": "Papuri sa Diyos",
        "lotw": "Pagpapahayag ng Salita ng Diyos",
        "gospel_acclamation": "Aleluya",
        "apostles_creed": "Sumasampalataya Ako",
        "nicene_creed": "Sumasampalataya Ako (Nicea)",
        "prayer_faithful": "Panalangin ng Bayan",
        "lote": "Pagdiriwang ng Huling Hapunan",
        "sanctus": "Santo, Santo, Santo",
        "mystery_of_faith": "Misteryo ng Pananampalataya",
        "eucharistic_prayer": "Panalanging Eukaristiko",
        "sign_of_peace": "Tanda ng Kapayapaan",
        "lamb_of_god": "Kordero ng Diyos",
        "communion_rite": "Rito ng Pakikinabang",
        "final_blessing": "Pagbabasbas",
        "year_word": "TAON",
    },
    "cebuano": {
        "intro_rites": "Pasiunang Rito",
        "penitential": "Paghinulsol",
        "kyrie": "Ginoo, Kaloy-i Kami",
        "gloria": "Himaya sa Dios",
        "lotw": "Liturhiya sa Pulong sa Dios",
        "gospel_acclamation": "Aleluya",
        "apostles_creed": "Nagatoo Ako",
        "nicene_creed": "Nagatoo Ako (Nicea)",
        "prayer_faithful": "Pag-ampo sa Katawhan",
        "lote": "Liturhiya sa Eukaristiya",
        "sanctus": "Santos, Santos, Santos",
        "mystery_of_faith": "Misteryo sa Pagtoo",
        "eucharistic_prayer": "Pag-ampo sa Eukaristiya",
        "sign_of_peace": "Timaan sa Kalinaw",
        "lamb_of_god": "Kordero sa Dios",
        "communion_rite": "Rito sa Pagkalawat",
        "final_blessing": "Katapusang Panalangin",
        "year_word": "TUIG",
    },
}


def _section_title(key: str) -> str:
    """Localized section / footer title for the active Mass language."""
    table = _SECTION_TITLES.get(_mass_lang()) or _SECTION_TITLES["english"]
    value = table.get(key)
    if value is None:
        value = _SECTION_TITLES["english"].get(key, "")
    return value


# Dialogue speaker labels ("Priest: " / "All: ") for the generic gospel slides.
_DIALOGUE_LABELS: Dict[str, Tuple[str, str]] = {
    "english": ("Priest: ", "All: "),
    "tagalog": ("Pari: ", "Bayan: "),
    "cebuano": ("Pari: ", "Tanan: "),
}


def _dialogue_labels() -> Tuple[str, str]:
    return _DIALOGUE_LABELS.get(_mass_lang(), _DIALOGUE_LABELS["english"])

_OUTPUT_DIR = _PROJECT_ROOT / "outputs"
_CONFESSION_SLIDE_PNG = _PROJECT_ROOT / "static" / "images" / "sacrament-of-confession.png"


def _footer_brand_line() -> str:
    brand = (_deck_branding.footer_brand or "").strip()
    if brand:
        return brand
    if _deck_branding.include_name:
        return get_community_name()
    return ""


@dataclass(frozen=True)
class SlideTheme:
    """Single source of truth for every deck color.

    Two surfaces share one theme:
    - The *liturgical surface* (readings, prayers, dialogue, collection) is filled
      with ``bg``; its text uses ``primary``/``muted``/``emphasis``.
    - The *projector surface* (hymn, lyric, gospel-acclamation slides) uses the
      ``hymn_*``/``chorus_accent``/``paren_accent`` roles.

    Theme 1 tints only Mass dividers by liturgical season. Themes 2–3 set
    ``mono_surfaces=True`` for readings/hymns; Mass dividers still use season color.
    """

    bg: RGBColor
    primary: RGBColor
    muted: RGBColor
    emphasis: RGBColor
    font_name: str = "Calibri"
    # Projector surface (hymn / lyric / gospel-acclamation slides).
    hymn_bg: RGBColor = _HYMN_BG
    hymn_title: RGBColor = _HYMN_GOLD_TITLE
    hymn_body: RGBColor = _HYMN_BODY_WHITE
    chorus_accent: RGBColor = _HYMN_CHORUS_COLOR
    paren_accent: RGBColor = _HYMN_PAREN_COLOR
    hymn_brand: RGBColor = _HYMN_BRAND_WHITE
    footer_muted: RGBColor = _HYMN_FOOTER_MUTED
    # Mass-divider surface (season-tinted for Theme 1; mono for Themes 2–3).
    divider_bg: RGBColor = _BG
    divider_primary: RGBColor = _BODY
    divider_muted: RGBColor = _MUTED
    divider_emphasis: RGBColor = _GOLD_FALLBACK
    mono_surfaces: bool = False


_ACTIVE_FONT = "Calibri"


def _clamp_byte(x: float) -> int:
    return max(0, min(255, int(round(x))))


def _hex_to_rgb(value: Any) -> Optional[RGBColor]:
    text = str(value or "").strip().lstrip("#")
    if len(text) != 6:
        return None
    try:
        return RGBColor(int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    except ValueError:
        return None


def _rel_lum(r: int, g: int, b: int) -> float:
    def lin(c: int) -> float:
        cs = c / 255.0
        return cs / 12.92 if cs <= 0.03928 else ((cs + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


def _accent_on_dark(rgb: RGBColor) -> RGBColor:
    """Brighten a season hue so it stays legible on the dark projector surface.

    Near-neutral seasons (white/cream) have no usable hue, so they fall back to
    the warm gold the projector slides have always used.
    """
    r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    h, _l, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    if s < 0.12:
        return _HYMN_GOLD_TITLE
    rr, gg, bb = colorsys.hls_to_rgb(h, 0.62, max(s, 0.55))
    return RGBColor(_clamp_byte(rr * 255), _clamp_byte(gg * 255), _clamp_byte(bb * 255))


def _projector_accent(emphasis: RGBColor, bg: RGBColor) -> RGBColor:
    """Season-aware accent for the dark projector surface (hymn titles, chorus).

    Reuses the theme ``emphasis`` when it is already bright enough for a black
    screen; otherwise derives a brightened version of the season color.
    """
    if _rel_lum(int(emphasis[0]), int(emphasis[1]), int(emphasis[2])) >= 0.32:
        return emphasis
    return _accent_on_dark(bg)


def _theme_with_roles(
    bg: RGBColor,
    primary: RGBColor,
    muted: RGBColor,
    emphasis: RGBColor,
    font_name: str = "Calibri",
) -> SlideTheme:
    """Build a SlideTheme, deriving the season-aware projector roles from the
    liturgical surface colors. The dark-screen body/paren/brand/footer tones stay
    at their proven projector defaults (white on black); only the accent shifts."""
    accent = _projector_accent(emphasis, bg)
    return SlideTheme(
        bg=bg,
        primary=primary,
        muted=muted,
        emphasis=emphasis,
        font_name=font_name,
        hymn_title=accent,
        chorus_accent=accent,
    )


def _mono_slide_theme(*, dark: bool) -> SlideTheme:
    """Strict black↔white palette for Themes 2–3 reading slides.

    Mass Divider colors are attached separately from the liturgical season —
    deck Midnight/Paper must not recolor divider backgrounds.
    """
    if dark:
        bg, primary, muted, emphasis = (
            _THEME2_BG,
            _THEME2_PRIMARY,
            _THEME2_MUTED,
            _THEME2_EMPHASIS,
        )
        footer = RGBColor(0xA0, 0xA0, 0xA0)
    else:
        bg, primary, muted, emphasis = (
            _THEME3_BG,
            _THEME3_PRIMARY,
            _THEME3_MUTED,
            _THEME3_EMPHASIS,
        )
        footer = RGBColor(0x6B, 0x6B, 0x6B)
    return SlideTheme(
        bg=bg,
        primary=primary,
        muted=muted,
        emphasis=emphasis,
        font_name=_THEME1_FONT,
        hymn_bg=bg,
        hymn_title=primary,
        hymn_body=primary,
        chorus_accent=primary,
        paren_accent=muted,
        hymn_brand=primary,
        footer_muted=footer,
        mono_surfaces=True,
    )


def _resolve_deck_theme_id(custom_theme: Optional[Mapping[str, Any]]) -> str:
    """Map ``custom_theme`` payload to a built-in deck theme id."""
    if not custom_theme:
        return "theme1"
    tid = str(custom_theme.get("id") or "").strip().lower()
    if tid in _DECK_THEME_IDS:
        return tid
    name = str(custom_theme.get("name") or "").strip().lower()
    if "midnight" in name or name in {"theme 2", "theme2", "black", "noir"}:
        return "theme2"
    if "paper" in name or name in {"theme 3", "theme3", "white", "daylight"}:
        return "theme3"
    if "liturgy" in name or name in {"theme 1", "theme1"}:
        return "theme1"
    return "theme1"


def _season_surface_roles(
    liturgical_color: Optional[Mapping[str, Any]],
) -> Tuple[RGBColor, RGBColor, RGBColor, RGBColor]:
    """Season-derived ``(bg, primary, muted, emphasis)`` for the Mass divider only.

    Cream/white seasons use near-black body text; darker greens/purples/reds use warm
    off-white and a gold emphasis so roles never mirror the fill. Falls back to the
    Theme 1 palette when no liturgical color is available.
    """
    if not (liturgical_color and "rgb" in liturgical_color):
        return _THEME1_BG, _THEME1_PRIMARY, _THEME1_MUTED, _THEME1_EMPHASIS
    r, g, b = (int(c) for c in liturgical_color["rgb"])
    bg = RGBColor(r, g, b)
    if _rel_lum(r, g, b) > 0.55:
        primary = RGBColor(26, 26, 30)
        muted = RGBColor(95, 93, 104)
        emphasis = RGBColor(
            _clamp_byte(r * 0.28 + 18),
            _clamp_byte(g * 0.27 + 16),
            _clamp_byte(b * 0.30 + 20),
        )
    else:
        primary = RGBColor(250, 248, 244)
        muted = RGBColor(188, 186, 198)
        emphasis = RGBColor(255, 218, 145)
    return bg, primary, muted, emphasis


def _build_slide_theme(
    liturgical_color: Optional[Mapping[str, Any]],
    custom_theme: Optional[Mapping[str, Any]] = None,
) -> SlideTheme:
    """Build the deck palette for the selected built-in theme.

    - ``theme1`` (Liturgy Flow): fixed black + amber readings; season color on Mass dividers.
    - ``theme2`` (Midnight): black readings, white text. Mass dividers still use season color.
    - ``theme3`` (Paper): white readings, black text. Mass dividers still use season color.

    Deck theme never recolors Mass Divider backgrounds — those always follow the
    liturgical season. ``custom_theme.id`` (preferred) or ``custom_theme.name``
    selects the deck theme.
    """
    d_bg, d_primary, d_muted, d_emphasis = _season_surface_roles(liturgical_color)
    theme_id = _resolve_deck_theme_id(custom_theme)
    if theme_id == "theme2":
        base = _mono_slide_theme(dark=True)
    elif theme_id == "theme3":
        base = _mono_slide_theme(dark=False)
    else:
        base = _theme_with_roles(
            _THEME1_BG, _THEME1_PRIMARY, _THEME1_MUTED, _THEME1_EMPHASIS, _THEME1_FONT
        )
    return replace(
        base,
        divider_bg=d_bg,
        divider_primary=d_primary,
        divider_muted=d_muted,
        divider_emphasis=d_emphasis,
    )


def _accent(liturgical_color: Optional[Mapping[str, Any]]) -> RGBColor:
    """Backward-compatible single accent RGB (emphasis tone for callers that only need one color)."""
    return _build_slide_theme(liturgical_color).emphasis


# Active per-deck theme. Set at the start of generate_mass_ppt so the projector
# helpers (hymn / lyric / gospel-acclamation) can read role colors without
# threading `theme` through every signature, mirroring the _ACTIVE_FONT pattern.
_ACTIVE_THEME: SlideTheme = _build_slide_theme(None)


def _content_top():
    """Vertical start for slide body text (below logo + parish name)."""
    if not (_deck_branding.include_logo or _deck_branding.include_name):
        return MARGIN_TOP
    return MARGIN_TOP + _BRAND_BAND


def _apply_slide_branding(slide, theme: SlideTheme) -> None:
    """Top-left logo and parish name (GFCC reference deck style)."""
    if not _deck_branding.include_logo and not _deck_branding.include_name:
        return
    logo = get_logo_path() if _deck_branding.include_logo else None
    name = get_community_name() if _deck_branding.include_name else ""
    top = LOGO_TOP
    cursor_left = MARGIN_SIDE
    if logo and logo.is_file():
        pic = slide.shapes.add_picture(str(logo), cursor_left, top, width=_LOGO_MAX_W)
        if pic.height > _LOGO_MAX_H:
            scale = _LOGO_MAX_H / pic.height
            pic.width = int(pic.width * scale)
            pic.height = int(pic.height * scale)
        cursor_left = pic.left + pic.width + LOGO_GAP

    if _deck_branding.include_name and name:
        name_w = SLIDE_WIDTH - cursor_left - MARGIN_SIDE
        nb = slide.shapes.add_textbox(cursor_left, top, name_w, _LOGO_MAX_H)
        tf = nb.text_frame
        _prep_tf(tf)
        tf.clear()
        tf.word_wrap = True
        tf.vertical_anchor = BODY_VERTICAL_ANCHOR
        p0 = tf.paragraphs[0]
        p0.text = name
        _style_para(p0, size_pt=_COMMUNITY_HEADER_PT, color=theme.primary, bold=True)
        p0.alignment = PP_ALIGN.LEFT


def _apply_hymn_branding(slide) -> None:
    """Top-left logo + parish name on black hymn slides (white text)."""
    if not _deck_branding.include_logo and not _deck_branding.include_name:
        return
    logo = get_logo_path() if _deck_branding.include_logo else None
    name = get_community_name() if _deck_branding.include_name else ""
    top = LOGO_TOP
    cursor_left = MARGIN_SIDE
    if logo and logo.is_file():
        pic = slide.shapes.add_picture(str(logo), cursor_left, top, width=_LOGO_MAX_W)
        if pic.height > _LOGO_MAX_H:
            scale = _LOGO_MAX_H / pic.height
            pic.width = int(pic.width * scale)
            pic.height = int(pic.height * scale)
        cursor_left = pic.left + pic.width + LOGO_GAP
    if _deck_branding.include_name and name:
        name_w = SLIDE_WIDTH - cursor_left - MARGIN_SIDE
        nb = slide.shapes.add_textbox(cursor_left, top, name_w, _LOGO_MAX_H)
        tf = nb.text_frame
        _prep_tf(tf)
        tf.clear()
        tf.word_wrap = True
        tf.vertical_anchor = BODY_VERTICAL_ANCHOR
        p0 = tf.paragraphs[0]
        p0.text = name
        _style_para(p0, size_pt=_COMMUNITY_HEADER_PT, color=_ACTIVE_THEME.hymn_brand, bold=True)
        p0.alignment = PP_ALIGN.LEFT


def _add_hymn_footer(slide, footer_section: str) -> None:
    if not _deck_branding.include_footer:
        return
    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    y = SLIDE_HEIGHT - FOOTER_TOP_OFFSET
    foot = slide.shapes.add_textbox(lx, y, w, FOOTER_HEIGHT)
    tf = foot.text_frame
    _prep_tf(tf)
    tf.clear()
    p0 = tf.paragraphs[0]
    brand = _footer_brand_line()
    if brand:
        p0.text = brand
        _style_para(p0, size_pt=_FOOTER_PT, color=_ACTIVE_THEME.footer_muted, bold=True)
    p1 = tf.add_paragraph()
    p1.text = footer_section
    _style_para(p1, size_pt=_FOOTER_PT - 1, color=_ACTIVE_THEME.hymn_title, bold=False)
    p1.space_before = Pt(2)


def _layout_blank(prs: Presentation):
    for layout in prs.slide_layouts:
        if "blank" in (layout.name or "").lower():
            return layout
    return prs.slide_layouts[-1]


_VIDEO_POSTER_FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial.ttf",
    "/Library/Fonts/Arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "C:\\Windows\\Fonts\\arialbd.ttf",
    "C:\\Windows\\Fonts\\arial.ttf",
)


def _load_video_poster_font(size: int):
    from PIL import ImageFont

    for path in _VIDEO_POSTER_FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _video_poster_from_mp4(video_path: Path) -> Optional[Path]:
    """Use the first decoded frame as the poster when ffmpeg is available."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    tmp = tempfile.NamedTemporaryFile(prefix="verbum_vid_poster_", suffix=".png", delete=False)
    tmp.close()
    out = Path(tmp.name)
    cmd = [
        ffmpeg,
        "-y",
        "-ss",
        "0.1",
        "-i",
        str(video_path.resolve()),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(out),
    ]
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=45)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    if out.is_file() and out.stat().st_size > 800:
        return out
    try:
        out.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def _video_poster_png(title: str, theme: Optional[SlideTheme] = None) -> Path:
    """Visible poster frame for embedded movies (python-pptx requires one)."""
    from PIL import Image, ImageDraw

    w, h = 1920, 1080
    bg = (16, 18, 22)
    if theme is not None:
        try:
            c = theme.bg
            bg = (int(c[0]), int(c[1]), int(c[2]))
        except Exception:
            pass
    if sum(bg) < 36:
        bg = (16, 18, 22)
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    accent = (255, 184, 0)
    if theme is not None:
        try:
            c = theme.emphasis
            accent = (int(c[0]), int(c[1]), int(c[2]))
        except Exception:
            pass
    cx, cy = w // 2, h // 2
    tri = [(cx - 52, cy - 72), (cx - 52, cy + 72), (cx + 78, cy)]
    draw.polygon(tri, fill=accent)
    draw.ellipse((cx - 118, cy - 118, cx + 118, cy + 118), outline=accent, width=8)
    label = (title or "Video").strip() or "Video"
    title_font = _load_video_poster_font(64)
    hint_font = _load_video_poster_font(34)
    bbox = draw.textbbox((0, 0), label, font=title_font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((w - tw) / 2, cy + 150), label, fill=(245, 245, 245), font=title_font)
    hint = "Video slide — plays in slideshow"
    bbox2 = draw.textbbox((0, 0), hint, font=hint_font)
    tw2 = bbox2[2] - bbox2[0]
    draw.text(((w - tw2) / 2, cy + 150 + th + 18), hint, fill=(196, 196, 196), font=hint_font)
    tmp = tempfile.NamedTemporaryFile(prefix="verbum_vid_poster_", suffix=".png", delete=False)
    img.save(tmp.name, format="PNG")
    tmp.close()
    return Path(tmp.name)


def _resolve_video_poster_png(
    video_path: Path,
    *,
    title: str,
    theme: Optional[SlideTheme] = None,
) -> Path:
    frame = _video_poster_from_mp4(video_path)
    if frame is not None:
        return frame
    return _video_poster_png(title, theme)


def _enable_embedded_movie_playback(movie, *, autoplay: bool = True) -> None:
    """Make python-pptx movies actually start in PowerPoint.

    ``add_movie`` writes ``<a:hlinkClick r:id="" action="ppaction://media"/>``.
    Desktop PowerPoint treats the empty relationship as a broken media action, so
    click-to-play and slideshow never start the file (the in-app HTML player is
    unaffected because it uses a separate MP4 copy).
    """
    pic = getattr(movie, "_element", None)
    if pic is None:
        return
    video_rid = ""
    for vf in pic.findall(".//" + qn("a:videoFile")):
        video_rid = (vf.get(qn("r:link")) or "").strip()
        if video_rid:
            break
    media_rid = ""
    p14_ns = "http://schemas.microsoft.com/office/powerpoint/2010/main"
    for node in pic.findall(f".//{{{p14_ns}}}media"):
        media_rid = (node.get(qn("r:embed")) or "").strip()
        if media_rid:
            break
    play_rid = media_rid or video_rid
    r_id_attr = qn("r:id")
    for hlink in pic.findall(".//" + qn("a:hlinkClick")):
        if play_rid:
            hlink.set(r_id_attr, play_rid)
        elif hlink.get(r_id_attr) == "":
            del hlink.attrib[r_id_attr]
    if not autoplay:
        return
    sld = pic.getroottree().getroot()
    for video in sld.findall(".//" + qn("p:video")):
        media_node = video.find(qn("p:cMediaNode"))
        if media_node is not None:
            media_node.set("showWhenStopped", "1")
        for cond in video.findall(".//" + qn("p:cond")):
            if cond.get("delay") == "indefinite":
                cond.set("delay", "0")


def _add_video_replacement_slide(
    prs: Presentation,
    video_path: Path | str,
    *,
    title: str,
    theme: Optional[SlideTheme] = None,
) -> bool:
    """Full-bleed single slide with an embedded MP4 (replaces lyric/prayer slides)."""
    p = Path(video_path)
    if not p.is_file():
        return False
    poster: Optional[Path] = None
    try:
        poster = _resolve_video_poster_png(p, title=title, theme=theme)
        slide = prs.slides.add_slide(_layout_blank(prs))
        movie = slide.shapes.add_movie(
            str(p.resolve()),
            left=0,
            top=0,
            width=prs.slide_width,
            height=prs.slide_height,
            poster_frame_image=str(poster),
            mime_type="video/mp4",
        )
        try:
            _enable_embedded_movie_playback(movie, autoplay=True)
        except Exception:
            logger.exception("Could not patch PowerPoint playback XML for %s", p)
        return True
    except Exception:
        logger.exception("Could not embed video slide from %s", p)
        return False
    finally:
        if poster is not None:
            try:
                poster.unlink(missing_ok=True)
            except Exception:
                pass


def _add_liturgical_poster_full_slide(prs: Presentation, png_path: Path) -> None:
    """
    Embed the 16×9 liturgical poster (PNG) as one full-bleed slide for projection.

    Expects ``png_path`` to match the slide aspect ratio (1920×1080 → 20″×11.25″ deck).
    """
    p = Path(png_path)
    if not p.is_file():
        return
    slide = prs.slides.add_slide(_layout_blank(prs))
    slide.shapes.add_picture(
        str(p.resolve()),
        left=0,
        top=0,
        width=prs.slide_width,
        height=prs.slide_height,
    )


def _set_slide_bg(slide, rgb: RGBColor):
    fi = slide.background.fill
    fi.solid()
    fi.fore_color.rgb = rgb


def _prep_tf(tf):
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = Inches(0.12)
    tf.margin_right = Inches(0.12)
    tf.margin_top = Inches(0.08)
    tf.margin_bottom = Inches(0.08)


# Deck-wide vertical anchor for body text. Every slide body centers its text
# block in the available space so short and long content sit consistently
# instead of some slides hugging the top and others centering.
BODY_VERTICAL_ANCHOR = MSO_ANCHOR.MIDDLE
BODY_PARAGRAPH_GAP_PT = 5


def _prep_body_tf(tf):
    """Prep + clear a body textframe and apply the deck-wide vertical anchor."""
    _prep_tf(tf)
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = BODY_VERTICAL_ANCHOR


def _fill_centered_box(
    tf,
    text: str,
    *,
    size_pt: int,
    color: RGBColor,
    bold: bool = False,
    space_after_pt: int = BODY_PARAGRAPH_GAP_PT,
) -> None:
    """Fill a textframe with centered paragraphs (split on blank lines).

    Single shared path so spacing and alignment are identical across reading,
    prayer, and other plain body slides. Does not set the vertical anchor; callers
    prep the box with ``_prep_body_tf`` so the anchor policy lives in one place.
    """
    tf.clear()
    raw = (text or "").strip()
    parts = [b.strip() for b in raw.split("\n\n") if b.strip()] or ([raw] if raw else [""])
    first = True
    for block in parts:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.text = block
        _style_para(p, size_pt=size_pt, color=color, bold=bold)
        p.alignment = PP_ALIGN.CENTER
        p.space_after = Pt(space_after_pt)


def _prep_hymn_lyric_tf(tf):
    """Full-width lyric textbox on title slides (side inset 0; vertical padding from _prep_tf)."""
    _prep_tf(tf)
    tf.margin_left = _LYRIC_TF_SIDE_MARGIN
    tf.margin_right = _LYRIC_TF_SIDE_MARGIN


def _prep_hymn_lyric_tf_full_bleed(tf):
    """Title-less lyric slides: textbox flush to all four slide edges."""
    _prep_tf(tf)
    tf.margin_left = _LYRIC_TF_SIDE_MARGIN
    tf.margin_right = _LYRIC_TF_SIDE_MARGIN
    tf.margin_top = Inches(0)
    tf.margin_bottom = Inches(0)


def _lyric_textbox_geometry(slide_width: int) -> Tuple[int, int]:
    """Return (left, width) so the textbox spans the full slide width."""
    width = int(slide_width * _LYRIC_TEXTBOX_WIDTH_RATIO)
    left = int(slide_width * _LYRIC_SAFE_SIDE_RATIO)
    return left, width


def _lyric_continuation_textbox_geometry(slide_width: int, slide_height: int) -> Tuple[int, int, int, int]:
    """Return (left, top, width, height) at 0% inset for title-less lyric slides."""
    return 0, 0, int(slide_width), int(slide_height)


def _word_count(line: str) -> int:
    return len((line or "").split())


def _paren_span_containing(text: str, idx: int) -> Optional[Tuple[int, int]]:
    """Return ``(start, end)`` of a ``(...)`` group that would be split at ``idx``."""
    depth = 0
    start: Optional[int] = None
    for i, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")":
            if depth <= 0:
                continue
            depth -= 1
            if depth == 0 and start is not None:
                end = i + 1
                if start < idx < end:
                    return (start, end)
                start = None
    return None


def _break_splits_parens(text: str, idx: int) -> bool:
    return _paren_span_containing(text, idx) is not None


def _split_line_preserving_parens(text: str, idx: int) -> Tuple[str, str]:
    """Split at ``idx``, moving any bracketed lyric entirely to the next line."""
    span = _paren_span_containing(text, idx)
    if span is None:
        return text[:idx].strip(), text[idx:].strip(" ,-;:.")
    start, _end = span
    return text[:start].strip(), text[start:].strip(" ,-;:.")


def _first_toplevel_paren_span(text: str) -> Optional[Tuple[int, int]]:
    """Return ``(start, end)`` of the first top-level ``(...)`` group, or None."""
    depth = 0
    start: Optional[int] = None
    for i, ch in enumerate(text):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")":
            if depth > 0:
                depth -= 1
                if depth == 0 and start is not None:
                    return (start, i + 1)
    return None


def _split_paren_echo_segments(line: str) -> List[Tuple[str, bool]]:
    """Peel a trailing parenthetical echo onto its own row.

    A line like ``main phrase (echo of the phrase)`` becomes two segments so the
    parenthetical always moves to the next row and is never broken mid-way. Short
    annotations (``(2x)``, ``(bis)``) and parentheticals with trailing text are
    left inline. Returns ``(segment, is_paren)`` pairs; ``is_paren`` segments must
    not be re-wrapped.
    """
    span = _first_toplevel_paren_span(line)
    if span is None:
        return [(line, False)]
    start, end = span
    before = line[:start].strip()
    inner = line[start + 1 : end - 1]
    # Only treat as an echo when there is lead-in text, the group runs to the end
    # of the line, and the parenthetical is a real phrase (not a tiny annotation).
    if not before or line[end:].strip() or len(inner.split()) < 2:
        return [(line, False)]
    return [(before, False), (line[start:end].strip(), True)]


def _lyric_paragraph_count(text: str) -> int:
    return len([ln for ln in (text or "").splitlines() if ln.strip()])


def _enforce_min_words_per_line(
    lines: List[str],
    min_words: int = _LYRIC_MIN_WORDS_PER_LINE,
) -> List[str]:
    """Merge orphan lines so each rendered line has at least ``min_words`` when possible."""
    if not lines:
        return lines
    merged: List[str] = []
    pending = ""
    for line in lines:
        text = (line or "").strip()
        if not text:
            continue
        if pending:
            text = f"{pending} {text}".strip()
            pending = ""
        while _word_count(text) < min_words:
            # keep short source lines intact if nothing else to merge with
            if not merged:
                break
            prev = merged.pop()
            text = f"{prev} {text}".strip()
        if _word_count(text) < min_words:
            pending = text
            continue
        merged.append(text)
    if pending:
        if merged:
            merged[-1] = f"{merged[-1]} {pending}".strip()
        else:
            merged.append(pending)
    return merged


def _style_para(
    p, *, size_pt, color, bold=False, italic=False, font_name=None, underline=False
):
    p.font.name = font_name or _ACTIVE_FONT
    p.font.size = Pt(size_pt)
    p.font.bold = bold
    p.font.italic = italic
    p.font.underline = underline
    p.font.color.rgb = color


def _font_rgb_or_none(font) -> Optional[RGBColor]:
    """Read a run/paragraph font's explicit RGB, or None when inherited/theme-based."""
    try:
        color = font.color
        if color is not None and color.type == MSO_COLOR_TYPE.RGB:
            return color.rgb
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return None


def _source_text_role(font) -> str:
    """Classify a cloned reference run as an accent (warm/gold) or body color.

    Reference decks bake warm-gold titles and light body text for their original
    (dark) background. We map those buckets onto the active liturgical roles so the
    cloned slide follows the season theme instead of the baked-in colors.
    """
    rgb = _font_rgb_or_none(font)
    if rgb is None:
        # Theme/scheme colors (e.g. BACKGROUND_1) have no usable RGB — treat as body
        # so Paper/Midnight themes don't leave white-on-white scheme text behind.
        return "primary"
    r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    h, lightness, s = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
    # A genuine accent color (the template's green highlight ~L0.73) maps to the
    # deck emphasis tone. Body text is either neutral (low saturation) or a
    # near-white off-white (e.g. #F0FDF4) that is technically saturated but very
    # light — those map to ``primary`` so only true highlights become amber.
    if s >= 0.25 and lightness <= 0.85:
        return "emphasis"
    return "primary"


def _recolor_cloned_text_to_theme(slide, theme: SlideTheme) -> None:
    """Re-theme a cloned reference slide's text to the active liturgical surface.

    Cloned rite slides sit on ``theme.bg`` but keep colors baked for the original
    (usually dark) deck. We remap each run to a theme role so rites stay legible
    on Theme 1, Midnight, and Paper alike.

    Only the true bottom footer band (``_CLONE_FOOTER_ZONE_TOP``, ~90%) is skipped —
    the wider ``_REFERENCE_FOOTER_ZONE_TOP`` (~78%) still holds real dialogue such as
    "All: Thanks be to God." that must be recolored (otherwise Paper keeps white text).
    """
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if shape.top is not None and int(shape.top) >= _CLONE_FOOTER_ZONE_TOP:
            continue
        for para in shape.text_frame.paragraphs:
            targets = list(para.runs) if para.runs else [para]
            for target in targets:
                # Underlined titles always render in the theme emphasis tone.
                if target.font.underline:
                    target.font.color.rgb = theme.emphasis
                    continue
                role = _source_text_role(target.font)
                target.font.color.rgb = theme.emphasis if role == "emphasis" else theme.primary
                # Keep the template's own fonts (Georgia titles, Arial body, etc.);
                # only the color is remapped to the active theme.


def _ensure_slide_text_contrast(slide, theme: SlideTheme) -> None:
    """Force any remaining low-contrast or scheme-colored text onto theme roles.

    Catches leftovers after clone/mutate (theme-linked colors like BACKGROUND_1,
    or late-injected runs that kept a baked white). Safe on every theme; critical
    for Paper (white bg) where white/off-white text disappears.
    """
    bg_lum = _rel_lum(int(theme.bg[0]), int(theme.bg[1]), int(theme.bg[2]))
    light_bg = bg_lum > 0.55
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if shape.top is not None and int(shape.top) >= _CLONE_FOOTER_ZONE_TOP:
            continue
        for para in shape.text_frame.paragraphs:
            targets = list(para.runs) if para.runs else [para]
            for target in targets:
                if not (getattr(target, "text", None) or "").strip() and target is not para:
                    # Keep empty runs; still fix paragraph-level defaults below.
                    pass
                rgb = _font_rgb_or_none(target.font)
                needs_fix = rgb is None
                if rgb is not None:
                    lum = _rel_lum(int(rgb[0]), int(rgb[1]), int(rgb[2]))
                    # Light text on light bg, or dark text on dark bg → illegible.
                    if light_bg and lum > 0.55:
                        needs_fix = True
                    elif (not light_bg) and lum < 0.28:
                        needs_fix = True
                if not needs_fix:
                    continue
                if target.font.underline:
                    target.font.color.rgb = theme.emphasis
                else:
                    target.font.color.rgb = theme.primary


def _style_shape_font(
    shape,
    *,
    font_name: str,
    size_pt: float,
    bold: Optional[bool] = None,
    italic: Optional[bool] = None,
    color: Optional[RGBColor] = None,
) -> None:
    """Apply font (and optional color) to every run (or paragraph) on a text shape."""
    if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
        return
    for para in shape.text_frame.paragraphs:
        if para.runs:
            for run in para.runs:
                run.font.name = font_name
                run.font.size = Pt(size_pt)
                if bold is not None:
                    run.font.bold = bold
                if italic is not None:
                    run.font.italic = italic
                if color is not None:
                    run.font.color.rgb = color
        else:
            para.font.name = font_name
            para.font.size = Pt(size_pt)
            if bold is not None:
                para.font.bold = bold
            if italic is not None:
                para.font.italic = italic
            if color is not None:
                para.font.color.rgb = color


def _normalize_rite_title(text: str) -> str:
    t = (text or "").strip().lower()
    return t.replace("\u2019", "'").replace("\u2018", "'").replace("'", "'")


def _is_rite_slide_title_text(text: str, title: str) -> bool:
    t = (text or "").strip()
    return "\n" not in t and _normalize_rite_title(t) == _normalize_rite_title(title or "")


def _is_apostles_creed_title_text(text: str) -> bool:
    n = _normalize_rite_title(text)
    return n == _normalize_rite_title(_APOSTLES_CREED_TITLE) or n == "apostles creed"


def _is_nicene_creed_title_text(text: str) -> bool:
    n = _normalize_rite_title(text)
    return n == _normalize_rite_title(_NICENE_CREED_TITLE) or n == "nicene creed"


def _style_section_title_shape(shape, size_pt: float) -> None:
    """Pin a title shape to the top and style it Georgia bold underline, accent color."""
    try:
        shape.left = 0
        shape.top = Inches(_SECTION_TITLE_TOP_IN)
        shape.width = SLIDE_WIDTH
        shape.height = Inches(_SECTION_TITLE_H_IN)
    except (AttributeError, TypeError, ValueError):
        pass
    try:
        shape.text_frame.word_wrap = True
        shape.text_frame.vertical_anchor = MSO_ANCHOR.TOP
    except (AttributeError, TypeError, ValueError):
        pass
    for para in shape.text_frame.paragraphs:
        para.alignment = PP_ALIGN.CENTER
        targets = list(para.runs) if para.runs else [para]
        for target in targets:
            target.font.name = _SECTION_TITLE_FONT
            target.font.size = Pt(size_pt)
            target.font.bold = True
            target.font.italic = False
            target.font.underline = True
            target.font.color.rgb = _ACTIVE_THEME.emphasis


def _add_section_title(slide, text: str, size_pt: float) -> None:
    """Add a top-of-slide Georgia bold underline section title (template style)."""
    box = slide.shapes.add_textbox(
        0, Inches(_SECTION_TITLE_TOP_IN), SLIDE_WIDTH, Inches(_SECTION_TITLE_H_IN)
    )
    tf = box.text_frame
    _prep_tf(tf)
    tf.clear()
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.TOP
    p = tf.paragraphs[0]
    p.text = text
    p.alignment = PP_ALIGN.CENTER
    _style_para(
        p,
        size_pt=size_pt,
        color=_ACTIVE_THEME.emphasis,
        bold=True,
        font_name=_SECTION_TITLE_FONT,
        underline=True,
    )


def _apply_rite_slide_title_typography(
    slide, section_title: str, *, size_pt: float = _SECTION_TITLE_PT_SMALL
) -> None:
    """Section header: Georgia bold underline, accent color, pinned to the slide top."""
    parish = get_community_name().strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if int(shape.top) >= _REFERENCE_FOOTER_ZONE_TOP:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or (parish and parish in text.lower()):
            continue
        if _is_rite_slide_title_text(text, section_title):
            _style_section_title_shape(shape, size_pt)


def _is_lamb_of_god_header_text(text: str) -> bool:
    return _is_rite_slide_title_text(text, "Lamb of God")


def _is_lamb_of_god_lyric_text(text: str) -> bool:
    """Main prayer blocks start with ALL CAPS ``LAMB OF GOD`` (not the footer tag line)."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return len(lines) >= 2 and lines[0].upper() == "LAMB OF GOD"


def _apply_lamb_of_god_typography(slide) -> None:
    """Match cloned Lamb slide to hymn title/body typography (Georgia 38.5 / Poppins Bold 56)."""
    _apply_rite_slide_title_typography(slide, "Lamb of God")
    parish = get_community_name().strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if int(shape.top) >= _REFERENCE_FOOTER_ZONE_TOP:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or (parish and parish in text.lower()):
            continue
        if _is_lamb_of_god_header_text(text) or _is_lamb_of_god_lyric_text(text):
            if _is_lamb_of_god_lyric_text(text):
                _style_shape_font(
                    shape, font_name=_ACTIVE_FONT, size_pt=_HYMN_BODY_PT, bold=True
                )


def _add_community_footer(slide, footer_section: str, theme: SlideTheme):
    if not _deck_branding.include_footer:
        return
    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    y = SLIDE_HEIGHT - FOOTER_TOP_OFFSET
    foot = slide.shapes.add_textbox(lx, y, w, FOOTER_HEIGHT)
    tf = foot.text_frame
    _prep_tf(tf)
    tf.clear()
    brand = _footer_brand_line()
    if brand:
        p0 = tf.paragraphs[0]
        p0.text = brand
        _style_para(p0, size_pt=_FOOTER_PT, color=theme.muted, bold=True)
        p0.alignment = PP_ALIGN.LEFT
    p1 = tf.add_paragraph()
    p1.text = footer_section
    _style_para(p1, size_pt=_FOOTER_PT - 1, color=theme.emphasis, bold=False)
    p1.alignment = PP_ALIGN.LEFT
    p1.space_before = Pt(2)


def _parse_marked_lines(marked: str) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for raw in (marked or "").split("\n"):
        raw = raw.strip()
        if not raw:
            continue
        role = "plain"
        if raw.startswith("<<P>>"):
            role, raw = "priest", raw[5:].strip()
        elif raw.startswith("<<A>>"):
            role, raw = "all", raw[5:].strip()
        elif raw.startswith("<<D>>"):
            role, raw = "direction", raw[5:].strip()
        elif raw.startswith("<<H>>"):
            role, raw = "hymn", raw[5:].strip()
        out.append((role, raw))
    return out


def _strip_marked_rubrics(marked: str) -> str:
    """Remove ``<<D>>`` liturgical rubrics before building projection slides."""
    kept: List[str] = []
    for raw in (marked or "").split("\n"):
        if raw.strip().startswith("<<D>>"):
            continue
        kept.append(raw.rstrip())
    return "\n".join(kept).strip()


def _marked_has_projectable_content(marked: str) -> bool:
    for role, line in _parse_marked_lines(_strip_marked_rubrics(marked)):
        if role != "direction" and (line or "").strip():
            return True
    return False


def _localized_titles(*keys: str) -> Tuple[str, ...]:
    """Lower-cased section titles for ``keys`` across every Mass language."""
    out: List[str] = []
    for table in _SECTION_TITLES.values():
        for key in keys:
            value = (table.get(key) or "").strip().lower()
            if value and value not in out:
                out.append(value)
    return tuple(out)


def _suppress_all_role_prefix(footer_section: str) -> bool:
    """Kyrie / Gloria / Sanctus / Our Father / Lamb: congregation lines without an ``All:`` prefix."""
    f = (footer_section or "").strip().lower()
    keys = ("kyrie eleison", "gloria", "sanctus", "our father", "lamb of god")
    keys += _localized_titles("kyrie", "gloria", "sanctus", "lamb_of_god")
    keys += tuple(v.lower() for v in _OUR_FATHER_TITLES.values())
    return any(f.startswith(k) for k in keys)


def _is_projection_dialogue_slide(footer_section: str) -> bool:
    """Priest/assembly dialogue: centered body, gold ``Priest:`` label, white text."""
    f = (footer_section or "").strip().lower()
    if (
        f.startswith("final blessing")
        or f.startswith("the communion rite")
        or f == "communion rite"
        or f.startswith("gospel acclamation")
        or f.startswith("aleluya")
    ):
        return True
    return any(
        f.startswith(k)
        for k in _localized_titles("final_blessing", "communion_rite", "gospel_acclamation")
    )


def _is_prayer_rite_slide(footer_section: str) -> bool:
    """Mass prayer rites rendered large for projection (Kyrie, Gloria, Creed, etc.)."""
    f = (footer_section or "").strip().lower()
    keys = (
        "kyrie",
        "gloria",
        "sanctus",
        "our father",
        "lamb of god",
        "penitential act",
        "nicene creed",
        "apostles' creed",
        "apostles creed",
    )
    keys += _localized_titles(
        "kyrie", "gloria", "sanctus", "lamb_of_god", "penitential",
        "nicene_creed", "apostles_creed",
    )
    keys += tuple(v.lower() for v in _OUR_FATHER_TITLES.values())
    return any(k in f for k in keys)


def _marked_body_height_inches() -> float:
    """Usable vertical space for marked prayer/body text (inches)."""
    top = _length_to_inches(_content_top())
    return float(SLIDE_HEIGHT.inches) - top - 1.1


def _rite_display_line(role: str, line: str, *, strip_all: bool) -> str:
    priest_label, all_label = _dialogue_labels()
    if role == "priest":
        return f"{priest_label}{line}"
    if role == "all":
        return line if strip_all else f"{all_label}{line}"
    return line


def _rite_wrapped_line_units(role: str, line: str, *, strip_all: bool) -> float:
    """Estimate how many slide lines one marked line consumes at rite font size."""
    text = _rite_display_line(role, line, strip_all=strip_all)
    chars_per_line = 24 if role in ("priest", "all", "plain") else 30
    if role == "direction":
        chars_per_line = 34
    wrapped = max(1, math.ceil(len(text) / chars_per_line))
    extra = 0.25 if role in ("priest", "all") else 0.12
    return wrapped + extra


def _rite_line_height_inches(font_pt: float = _SLIDE_TEXT_PT) -> float:
    return (font_pt * 1.22 + 8) / 72.0


def _serialize_marked_lines(items: List[Tuple[str, str]]) -> str:
    out: List[str] = []
    for role, line in items:
        if role == "priest":
            out.append(f"<<P>>{line}")
        elif role == "all":
            out.append(f"<<A>>{line}")
        elif role == "direction":
            out.append(f"<<D>>{line}")
        elif role == "hymn":
            out.append(f"<<H>>{line}")
        else:
            out.append(line)
    return "\n".join(out)


def _chunk_marked_rite_by_fit(
    marked: str,
    footer_section: str,
    body_h_inches: Optional[float] = None,
) -> List[str]:
    """Split prayer-rite marked text across slides when body text would overflow."""
    items = [(r, ln) for r, ln in _parse_marked_lines(marked) if r != "direction"]
    if not items:
        return [marked]

    strip_all = _suppress_all_role_prefix(footer_section)
    body_h = float(body_h_inches or _marked_body_height_inches())
    capacity = max(3.0, body_h / _rite_line_height_inches(_SLIDE_TEXT_PT))

    grouped: List[List[Tuple[str, str]]] = []
    current: List[Tuple[str, str]] = []
    used = 0.0

    for role, line in items:
        units = _rite_wrapped_line_units(role, line, strip_all=strip_all)
        if current and used + units > capacity:
            grouped.append(current)
            current = []
            used = 0.0
        current.append((role, line))
        used += units

    if current:
        grouped.append(current)

    if not grouped:
        return [marked]
    return [_serialize_marked_lines(part) for part in grouped]


def _render_templated_prayer_slide(
    prs: Presentation,
    template: Mapping[str, Any],
    slide_spec: Mapping[str, Any],
    theme: SlideTheme,
    *,
    footer_section: str,
    slide_index: int = 0,
    slide_total: int = 1,
) -> None:
    """Render one prayer-template slide (fixed line breaks and rite typography)."""
    footer = template.get("footer") or footer_section
    if slide_total > 1:
        footer = f"{footer} ({slide_index + 1}/{slide_total})"

    body_pt = _SLIDE_TEXT_PT

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _apply_slide_branding(slide, theme)
    lx, top, w = MARGIN_SIDE, _content_top(), SLIDE_WIDTH - 2 * MARGIN_SIDE
    body_h = SLIDE_HEIGHT - top - CONTENT_BOTTOM_GAP

    box = slide.shapes.add_textbox(lx, top, w, body_h)
    tf = box.text_frame
    _prep_tf(tf)
    tf.clear()
    tf.vertical_anchor = BODY_VERTICAL_ANCHOR

    first = True
    for line_spec in slide_spec.get("lines") or []:
        style = str(line_spec.get("style") or "plain").strip().lower()
        raw = str(line_spec.get("text") or "").strip()
        if not raw:
            continue
        # Skip sidenote-style directions (kept italic in the template) from projection.
        if style == "direction":
            continue
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False

        if style == "priest":
            p.text = f"Priest: {raw}"
            _style_para(p, size_pt=body_pt, color=theme.emphasis, bold=True)
            p.space_before = Pt(6)
        elif style == "all_lead":
            p.text = f"ALL: {raw}"
            _style_para(p, size_pt=body_pt, color=theme.primary, bold=True)
            p.space_before = Pt(6)
        elif style == "all_body":
            p.text = raw
            _style_para(p, size_pt=body_pt, color=theme.primary, bold=False)
            p.space_before = Pt(4)
        else:
            p.text = raw
            _style_para(p, size_pt=body_pt, color=theme.primary, bold=False)

        p.alignment = PP_ALIGN.CENTER
        p.space_after = Pt(8)

    _add_community_footer(slide, footer, theme)


def _add_templated_prayer(prs: Presentation, template: Mapping[str, Any], theme: SlideTheme) -> None:
    slides = list(template.get("slides") or [])
    total = len(slides)
    footer_base = str(template.get("footer") or "Prayer")
    for i, slide_spec in enumerate(slides):
        _render_templated_prayer_slide(
            prs,
            template,
            slide_spec,
            theme,
            footer_section=footer_base,
            slide_index=i,
            slide_total=total,
        )


def _reference_mass_deck_path() -> Optional[Path]:
    candidates = (
        _PROJECT_ROOT / "data" / "reference" / _REFERENCE_DECK_FILENAME,
        _PROJECT_ROOT / "outputs" / "GFCC24May2026_Eastertide.pptx",
        Path.home() / "Downloads" / _REFERENCE_DECK_FILENAME,
    )
    for path in candidates:
        if path.is_file():
            return path.resolve()
    return None


def _load_reference_mass_deck() -> Optional[Presentation]:
    global _reference_mass_deck
    if _reference_mass_deck is not None:
        return _reference_mass_deck
    ref_path = _reference_mass_deck_path()
    if not ref_path:
        return None
    _reference_mass_deck = Presentation(str(ref_path))
    return _reference_mass_deck


def _master_template_path() -> Optional[Path]:
    if _dna_master_path is not None and Path(_dna_master_path).is_file():
        return Path(_dna_master_path).resolve()
    path = _PROJECT_ROOT / "data" / "reference" / _MASTER_TEMPLATE_FILENAME
    return path.resolve() if path.is_file() else None


def _load_master_template() -> Optional[Presentation]:
    global _master_template
    ref_path = _master_template_path()
    if not ref_path:
        return None
    # Cache stock Theme 1 in the singleton; DNA masters are cached by path.
    if _dna_master_path is not None:
        key = str(ref_path)
        cached = _master_templates_by_path.get(key)
        if cached is not None:
            return cached
        tpl = Presentation(str(ref_path))
        if len(_master_templates_by_path) >= _MASTER_TEMPLATES_BY_PATH_MAX:
            _master_templates_by_path.clear()
        _master_templates_by_path[key] = tpl
        return tpl
    if _master_template is not None:
        return _master_template
    _master_template = Presentation(str(ref_path))
    return _master_template


def _master_slide_src(key: str, part: int = 0):
    """Resolve a master-template source slide for a section key (see ``_MASTER_SLIDE``)."""
    tpl = _load_master_template()
    if tpl is None:
        return None
    spec = _active_master_spec(key)
    if spec is None:
        return None
    idx = spec[part] if isinstance(spec, tuple) else spec
    if idx < 0 or idx >= len(tpl.slides):
        return None
    return tpl.slides[idx]


def _clone_master_section(
    prs: Presentation,
    key: str,
    theme: SlideTheme,
    footer_section: str,
    *,
    mutate=None,
) -> bool:
    """Clone every master slide for ``key`` (verbatim, recolored) into ``prs``.

    ``mutate(slide, part_index)`` runs after each clone for dynamic text injection.
    Italic rubric stripping is disabled because the template uses italics for real
    dialogue body text. Returns ``False`` if the master template is unavailable.
    """
    spec = _active_master_spec(key)
    if spec is None or _load_master_template() is None:
        return False
    parts = spec if isinstance(spec, tuple) else (spec,)
    total = len(parts)
    for part_i in range(total):
        src = _master_slide_src(key, part_i)
        if src is None:
            return False
        foot = footer_section if total == 1 else f"{footer_section} ({part_i + 1}/{total})"
        _copy_slide_into_presentation(
            prs, src, theme, foot, strip_italic_rubrics=False
        )
        if mutate is not None:
            mutate(prs.slides[-1], part_i)
            # Mutate may leave scheme/baked colors on injected runs — re-check contrast.
            _ensure_slide_text_contrast(prs.slides[-1], theme)
    return True


def _set_run_text_keep_format(slide, old: str, new: str) -> bool:
    """Replace the first run whose text equals ``old`` with ``new`` (keeps font/color)."""
    want = (old or "").strip()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        for para in shape.text_frame.paragraphs:
            for run in para.runs:
                if (run.text or "").strip() == want:
                    run.text = new
                    return True
    # Template labels can be split across runs ("Second" + " Reading").
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if (shape.text_frame.text or "").strip() != want:
            continue
        first = True
        for para in shape.text_frame.paragraphs:
            for run in para.runs:
                run.text = new if first else ""
                first = False
        return True
    return False


def _color_shapes(
    slide,
    color,
    *,
    exact: Optional[List[str]] = None,
    contains: Optional[str] = None,
    top_below: Optional[int] = None,
) -> None:
    """Recolor every run of shapes whose text matches ``exact``/``contains``.

    ``top_below`` (EMU) restricts the match to shapes above that vertical offset,
    used to target the header title without touching the footer tag.
    """
    exact_set = {(t or "").strip().lower() for t in (exact or []) if (t or "").strip()}
    sub = (contains or "").strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if top_below is not None and (shape.top is None or int(shape.top) >= int(top_below)):
            continue
        full = (shape.text_frame.text or "").strip().lower()
        if not full:
            continue
        if (exact_set and full in exact_set) or (sub and sub in full):
            for para in shape.text_frame.paragraphs:
                for run in para.runs:
                    run.font.color.rgb = color


def _amber_header_title(slide, band_in: float = 0.5) -> None:
    """Force a cloned slide's header title (the top ``band_in`` inches) into amber.

    Used for cloned decks whose title run is neither underlined nor saturated, so
    the standard recolor leaves it white (e.g. the Our Father language decks).
    Body/dialogue text sits well below the band and is left untouched.
    """
    limit = int(Inches(band_in))
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if shape.top is None or int(shape.top) >= limit:
            continue
        if not (shape.text_frame.text or "").strip():
            continue
        for para in shape.text_frame.paragraphs:
            for run in para.runs:
                run.font.color.rgb = _ACTIVE_THEME.emphasis


def _extract_psalm_response(psalm_text: str) -> str:
    """Refrain body for the psalm antiphon slide (uppercase).

    When the text is already a resolved slide line (``R. …``), keep the full
    body — including multiple sentences / paragraphs from a custom override.
    Otherwise fall back to the first sentence after a responsory marker.
    """
    text = (psalm_text or "").strip()
    if not text:
        return ""
    # Already resolved for projection: "R. Sentence one. Sentence two."
    leading = re.match(r"^R\.?\s+(.*)$", text, re.IGNORECASE | re.DOTALL)
    if leading:
        body = leading.group(1).strip()
        lines = [" ".join(ln.split()) for ln in body.splitlines()]
        body = "\n".join(ln for ln in lines if ln).strip()
        return body.upper() if body else ""
    # Responsory marker: "(R)", "R." / "R/" / "R:", or "R(14c)" / "R. (cf. 11)".
    marker = re.compile(
        r"(?:\(R\)|R\s*\([^)]*\)|R[.:/])\s*(?:\([^)]*\)\s*)?",
        re.IGNORECASE,
    )
    m = marker.search(text)
    body = text[m.end():] if m else text
    sent = re.search(r"(.+?[.!?])(?:\s|$)", body, re.S)
    response = (sent.group(1) if sent else body).strip()
    response = re.sub(r"\s+", " ", response)
    return response.upper()


def _color_psalm_antiphon_body(slide, color) -> None:
    """Force the psalm refrain/verse body to ``color`` (white on dark themes).

    Skips the LOTW header, the "Responsorial Psalm (…)" title block, and footer.
    """
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if shape.top is not None and int(shape.top) >= _CLONE_FOOTER_ZONE_TOP:
            continue
        full = (shape.text_frame.text or "").strip()
        if not full:
            continue
        low = full.lower()
        if low == "liturgy of the word" or "responsorial" in low:
            continue
        for para in shape.text_frame.paragraphs:
            for run in para.runs:
                if (run.text or "").strip():
                    run.font.color.rgb = color


def _add_our_father_from_deck(prs: Presentation, theme: SlideTheme, choice: str) -> bool:
    """Clone the bundled per-language Our Father slide set (recolored). False if none."""
    fname = _OUR_FATHER_DECKS.get(choice)
    if not fname:
        return False
    path = _PROJECT_ROOT / "data" / "reference" / fname
    if not path.is_file():
        return False
    try:
        tpl = Presentation(str(path))
    except Exception:
        return False
    if not tpl.slides:
        return False
    for src in tpl.slides:
        _copy_slide_into_presentation(prs, src, theme, "Our Father", strip_italic_rubrics=False)
        _amber_header_title(prs.slides[-1])
    return True


def _add_food_sponsors_from_template(
    prs: Presentation, theme: SlideTheme, names: List[str]
) -> bool:
    """Clone the authored Food Sponsors card (recolored) and inject sponsor names.

    All names are stacked into the primary name box; the spare placeholder box is
    cleared. Returns ``False`` if the donor deck is unavailable.
    """
    path = _PROJECT_ROOT / "data" / "reference" / _FOOD_SPONSORS_TEMPLATE_FILENAME
    if not path.is_file():
        return False
    try:
        tpl = Presentation(str(path))
    except Exception:
        return False
    if not tpl.slides:
        return False
    _copy_slide_into_presentation(
        prs, tpl.slides[0], theme, "Food Sponsors", strip_italic_rubrics=False
    )
    slide = prs.slides[-1]
    _set_run_text_keep_format(slide, _TPL_SPONSOR_PLACEHOLDER, "")
    _fill_lines_keep_format(slide, _TPL_SPONSOR_EXAMPLE, names)
    _color_shapes(slide, _ACTIVE_THEME.emphasis, exact=["food sponsors"], top_below=Inches(2))
    return True


def _fill_lines_keep_format(slide, anchor: str, lines: List[str]) -> bool:
    """Replace the text box containing ``anchor`` with one paragraph per line,
    reusing the anchor run's font/size/style/color and paragraph alignment."""
    want = (anchor or "").strip()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        tf = shape.text_frame
        if (tf.text or "").strip() != want:
            continue
        src = None
        for para in tf.paragraphs:
            if para.runs:
                src = para.runs[0]
                break
        font_name = src.font.name if src else None
        font_size = src.font.size if src else None
        font_bold = src.font.bold if src else None
        font_italic = src.font.italic if src else None
        try:
            font_color = src.font.color.rgb if src and src.font.color and src.font.color.type is not None else None
        except Exception:
            font_color = None
        align = tf.paragraphs[0].alignment if tf.paragraphs else None
        tf.clear()
        first = True
        for line in (lines or [""]):
            para = tf.paragraphs[0] if first else tf.add_paragraph()
            first = False
            if align is not None:
                para.alignment = align
            run = para.add_run()
            run.text = line
            if font_name:
                run.font.name = font_name
            if font_size:
                run.font.size = font_size
            run.font.bold = font_bold
            run.font.italic = font_italic
            if font_color is not None:
                run.font.color.rgb = font_color
        return True
    return False


def _lamb_of_god_template_path() -> Optional[Path]:
    candidates = (
        _PROJECT_ROOT / "data" / "reference" / _LAMB_OF_GOD_TEMPLATE_FILENAME,
        Path.home() / "Downloads" / "GFCC_26APRIL2026 (3).pptx",
    )
    for path in candidates:
        if path.is_file():
            return path.resolve()
    return None


def _load_lamb_of_god_template() -> Optional[Presentation]:
    global _lamb_of_god_template
    if _lamb_of_god_template is not None:
        return _lamb_of_god_template
    ref_path = _lamb_of_god_template_path()
    if not ref_path:
        return None
    _lamb_of_god_template = Presentation(str(ref_path))
    return _lamb_of_god_template


def _sign_of_peace_template_path() -> Optional[Path]:
    candidates = (
        _PROJECT_ROOT / "data" / "reference" / _SIGN_OF_PEACE_TEMPLATE_FILENAME,
        Path.home() / "Downloads" / "GFCC_26APRIL2026 (4).pptx",
    )
    for path in candidates:
        if path.is_file():
            return path.resolve()
    return None


def _load_sign_of_peace_template() -> Optional[Presentation]:
    global _sign_of_peace_template
    if _sign_of_peace_template is not None:
        return _sign_of_peace_template
    ref_path = _sign_of_peace_template_path()
    if not ref_path:
        return None
    _sign_of_peace_template = Presentation(str(ref_path))
    return _sign_of_peace_template


def _gloria_template_path() -> Optional[Path]:
    candidates = (
        _PROJECT_ROOT / "data" / "reference" / _GLORIA_TEMPLATE_FILENAME,
        Path.home() / "Downloads" / "Gloria.pptx",
    )
    for path in candidates:
        if path.is_file():
            return path.resolve()
    return None


def _load_gloria_template() -> Optional[Presentation]:
    global _gloria_template
    if _gloria_template is not None:
        return _gloria_template
    ref_path = _gloria_template_path()
    if not ref_path:
        return None
    _gloria_template = Presentation(str(ref_path))
    return _gloria_template


def _kyrie_template_path() -> Optional[Path]:
    candidates = (
        _PROJECT_ROOT / "data" / "reference" / _KYRIE_TEMPLATE_FILENAME,
        Path.home() / "Downloads" / "GFCC_26APRIL2026 (6).pptx",
    )
    for path in candidates:
        if path.is_file():
            return path.resolve()
    return None


def _load_kyrie_template() -> Optional[Presentation]:
    global _kyrie_template
    if _kyrie_template is not None:
        return _kyrie_template
    ref_path = _kyrie_template_path()
    if not ref_path:
        return None
    _kyrie_template = Presentation(str(ref_path))
    return _kyrie_template


def _kyrie_tagalog_template_path() -> Optional[Path]:
    path = _PROJECT_ROOT / "data" / "reference" / _KYRIE_TAGALOG_TEMPLATE_FILENAME
    if path.is_file():
        return path.resolve()
    return None


def _load_kyrie_tagalog_template() -> Optional[Presentation]:
    ref_path = _kyrie_tagalog_template_path()
    if not ref_path:
        return None
    try:
        return Presentation(str(ref_path))
    except Exception:
        return None


def _scale_cloned_shapes(slide, scale: float) -> None:
    """Keep authored 16:9 layout; only enlarge onto the Mass deck canvas."""
    if scale <= 0 or abs(scale - 1.0) < 1e-6:
        return
    for shape in slide.shapes:
        try:
            if shape.left is not None:
                shape.left = int(int(shape.left) * scale)
            if shape.top is not None:
                shape.top = int(int(shape.top) * scale)
            if shape.width is not None:
                shape.width = int(int(shape.width) * scale)
            if shape.height is not None:
                shape.height = int(int(shape.height) * scale)
        except (AttributeError, TypeError, ValueError):
            pass
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        for para in shape.text_frame.paragraphs:
            for run in para.runs:
                size = run.font.size
                if size is not None:
                    run.font.size = Pt(size.pt * scale)


def _copy_authored_slide_as_is(
    prs: Presentation,
    slide_src,
    src_width: int,
    src_height: int,
    theme: SlideTheme,
) -> None:
    """Clone a reference slide without restyling or stretching its orientation."""
    dest = prs.slides.add_slide(_layout_blank(prs))
    for shp in list(dest.shapes):
        el = shp.element
        el.getparent().remove(el)
    for shp in slide_src.shapes:
        dest.shapes._spTree.insert_element_before(deepcopy(shp.element), "p:extLst")
    src_w = int(src_width or 0)
    src_h = int(src_height or 0)
    dest_w = int(prs.slide_width)
    dest_h = int(prs.slide_height)
    if src_w > 0 and src_h > 0:
        _scale_cloned_shapes(dest, min(dest_w / src_w, dest_h / src_h))
    _set_slide_bg(dest, theme.bg)
    _recolor_cloned_text_to_theme(dest, theme)
    _ensure_slide_text_contrast(dest, theme)


def _normalize_kyrie_choice(choice: str) -> str:
    c = (choice or "").strip().lower().replace("-", "_")
    if c in ("english", "greek", "latin", "tagalog"):
        return c
    return "english"


def _normalize_kyrie_tagalog_slide(index: int | str) -> int:
    try:
        n = int(index)
    except (TypeError, ValueError):
        return 1
    return 2 if n == 2 else 1


def _is_kyrie_title_text(text: str) -> bool:
    return _is_rite_slide_title_text(text, "Kyrie Eleison") or _is_rite_slide_title_text(
        text, "Kyrie"
    )


def _is_kyrie_body_text(text: str) -> bool:
    """Main Kyrie blocks: LORD / CHRIST HAVE MERCY (all caps, not the section title)."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return False
    joined = " ".join(lines).upper()
    if _is_kyrie_title_text(text):
        return False
    return (
        "HAVE MERCY" in joined
        or joined.startswith("LORD,")
        or joined.startswith("CHRIST,")
        or "MAAWA" in joined
        or "KAAWAAN" in joined
        or joined.startswith("PANGINOON")
        or joined.startswith("KRISTO")
        or joined.startswith("PARI:")
    )


def _apply_kyrie_typography(slide) -> None:
    """Kyrie title Georgia 38.5 pt (same as Gloria); body Poppins Bold 56 pt ALL CAPS blocks."""
    _apply_rite_slide_title_typography(slide, "Kyrie Eleison")
    _apply_rite_slide_title_typography(slide, "Kyrie")
    parish = get_community_name().strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if int(shape.top) >= _REFERENCE_FOOTER_ZONE_TOP:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or (parish and parish in text.lower()):
            continue
        if _is_kyrie_title_text(text):
            continue
        if _is_kyrie_body_text(text):
            _style_shape_font(
                shape, font_name=_ACTIVE_FONT, size_pt=_HYMN_BODY_PT, bold=True
            )


def _gloria_source_slide_indices(slide_count: int) -> Tuple[int, ...]:
    """
    Map Gloria reference deck to four projection slides.

    The bundled deck has five slides; index 1 is a duplicate refrain-only slide
    between the opening and the Christ section, so we use 0, 2, 3, 4.
    """
    if slide_count >= 5:
        return (0, 2, 3, 4)
    if slide_count == 4:
        return (0, 1, 2, 3)
    return tuple(range(max(0, slide_count)))


def _is_reference_branding_shape(shape) -> bool:
    """Skip reference logo groups and baked-in parish footer text boxes."""
    if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
        return True
    if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
        return False
    if int(shape.top) >= _CLONE_FOOTER_ZONE_TOP:
        return True
    text = (shape.text_frame.text or "").strip().lower()
    parish = get_community_name().strip().lower()
    if parish and parish in text and int(shape.top) < _CLONE_FOOTER_ZONE_TOP:
        return True
    return False


def _strip_italic_rubric_paragraphs_on_slide(slide) -> None:
    """Remove italic rubric paragraphs from cloned reference-deck shapes."""
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        for para in shape.text_frame.paragraphs:
            text = (para.text or "").strip()
            if not text:
                continue
            try:
                if para.font.italic:
                    para.text = ""
            except (AttributeError, TypeError):
                continue


def _copy_slide_into_presentation(
    prs: Presentation,
    slide_src,
    theme: SlideTheme,
    footer_section: str,
    *,
    copy_groups: bool = False,
    strip_italic_rubrics: bool = True,
) -> None:
    """
    Clone prayer/body shapes from a reference slide.

    Uses liturgical ``theme`` background plus current logo and parish name;
    does not copy reference background, logo group, or footer text.
    """
    layout = _layout_blank(prs)
    dest = prs.slides.add_slide(layout)
    for shp in list(dest.shapes):
        el = shp.element
        el.getparent().remove(el)
    parish = get_community_name().strip().lower()
    for shp in slide_src.shapes:
        if copy_groups:
            if int(shp.top) >= _CLONE_FOOTER_ZONE_TOP:
                continue
            if (
                getattr(shp, "has_text_frame", False)
                and shp.has_text_frame
                and parish
            ):
                text = (shp.text_frame.text or "").strip().lower()
                if parish in text:
                    continue
        elif _is_reference_branding_shape(shp):
            continue
        newel = deepcopy(shp.element)
        dest.shapes._spTree.insert_element_before(newel, "p:extLst")
    _set_slide_bg(dest, theme.bg)
    _apply_slide_branding(dest, theme)
    _recolor_cloned_text_to_theme(dest, theme)
    if strip_italic_rubrics:
        _strip_italic_rubric_paragraphs_on_slide(dest)
    _add_community_footer(dest, footer_section, theme)
    _ensure_slide_text_contrast(dest, theme)


def _lotw_title_image_path() -> Optional[Path]:
    path = _PROJECT_ROOT / "data" / "reference" / _LOTW_TITLE_IMAGE_FILENAME
    if path.is_file():
        return path.resolve()
    return None


def _lotw_title_template_path() -> Optional[Path]:
    path = _PROJECT_ROOT / "data" / "reference" / _LOTW_TITLE_TEMPLATE_FILENAME
    if path.is_file():
        return path.resolve()
    return None


def _load_lotw_title_template() -> Optional[Presentation]:
    """Load LOTW title deck without permanent cache (file is ~8MB compressed)."""
    global _lotw_title_template
    ref_path = _lotw_title_template_path()
    if not ref_path:
        return None
    # Do not keep this Presentation around — it is the largest reference deck.
    _lotw_title_template = None
    return Presentation(str(ref_path))


def _resolve_bundled_poster(
    selection: Optional[str], valid_ids: Tuple[str, ...], default_id: str
) -> Optional[Path]:
    """Map a poster selection id (e.g. ``"lotw2"``) to a bundled PNG path.

    Unknown/empty selections fall back to the default design. Returns ``None`` when
    the file is missing so callers can use their non-poster fallback layout.
    """
    key = str(selection or "").strip().lower() or default_id
    if key not in valid_ids:
        key = default_id
    if _mass_lang() == "tagalog":
        localized = _POSTER_REFERENCE_DIR / f"{key}-tl.png"
        if localized.is_file():
            return localized
    path = _POSTER_REFERENCE_DIR / f"{key}.png"
    return path if path.is_file() else None


def _add_full_bleed_poster_slide(
    prs: Presentation, poster_path: Path, footer_section: str, theme: SlideTheme
) -> None:
    slide = prs.slides.add_slide(_layout_blank(prs))
    slide.shapes.add_picture(
        str(poster_path),
        left=0,
        top=0,
        width=prs.slide_width,
        height=prs.slide_height,
    )
    _add_community_footer(slide, footer_section, theme)


def _add_lotw_title_slide(
    prs: Presentation, theme: SlideTheme, poster_path: Optional[Path] = None
) -> None:
    """Liturgy of the Word divider: full-bleed poster art (replaces plain section card)."""
    footer_section = "Liturgy of the Word"
    if poster_path is not None and Path(poster_path).is_file():
        _add_full_bleed_poster_slide(prs, Path(poster_path), footer_section, theme)
        return
    image_path = _lotw_title_image_path()
    if image_path is not None:
        _add_full_bleed_poster_slide(prs, image_path, footer_section, theme)
        return
    tpl = _load_lotw_title_template()
    if tpl is not None and _LOTW_TITLE_SLIDE_INDEX < len(tpl.slides):
        _copy_slide_into_presentation(
            prs,
            tpl.slides[_LOTW_TITLE_SLIDE_INDEX],
            theme,
            footer_section,
            copy_groups=True,
        )
        return
    _add_section_card(prs, "LITURGY OF\nTHE WORD", footer_section, theme)


def _add_lote_poster_slide(
    prs: Presentation, theme: SlideTheme, poster_path: Optional[Path] = None
) -> None:
    """Liturgy of the Eucharist divider: full-bleed poster art (replaces section card)."""
    footer_section = "Liturgy of the Eucharist"
    if poster_path is not None and Path(poster_path).is_file():
        _add_full_bleed_poster_slide(prs, Path(poster_path), footer_section, theme)
        return
    _add_section_card(prs, "LITURGY OF\nTHE EUCHARIST", footer_section, theme)


def _copy_reference_slides(
    prs: Presentation,
    slide_specs: Tuple[Tuple[int, str], ...],
    theme: SlideTheme,
) -> bool:
    ref = _load_reference_mass_deck()
    if ref is None:
        return False
    for idx, _footer in slide_specs:
        if idx < 0 or idx >= len(ref.slides):
            return False
    total = len(slide_specs)
    for part_i, (idx, footer_base) in enumerate(slide_specs):
        footer = footer_base if total == 1 else f"{footer_base} ({part_i + 1}/{total})"
        _copy_slide_into_presentation(prs, ref.slides[idx], theme, footer)
    return True


def _add_pre_mass_slide(prs: Presentation, theme: SlideTheme) -> None:
    if _use_english_rite_templates() and _clone_master_section(prs, "pre_mass", theme, "Pre-Mass"):
        return
    if _use_english_rite_templates() and _copy_reference_slides(
        prs, ((_REFERENCE_SLIDE_PRE_MASS, "Pre-Mass"),), theme
    ):
        return
    _add_marked_slide(prs, "Pre-Mass", _flow().SILENT_REMINDER, theme)


def _add_penitential_act_slides(prs: Presentation, theme: SlideTheme) -> None:
    if _mass_lang() == "tagalog":
        _add_tagalog_penitential_act_slides(prs, theme)
        return
    if _use_english_rite_templates() and _clone_master_section(prs, "penitential", theme, "Penitential Act"):
        return
    if _use_english_rite_templates():
        specs = tuple((idx, "Penitential Act") for idx in _REFERENCE_SLIDE_PENITENTIAL)
        if _copy_reference_slides(prs, specs, theme):
            return
        _add_templated_prayer(prs, PENITENTIAL_ACT, theme)
        return
    _add_marked_chunked(prs, _section_title("penitential"), _prayer("penitential_act"), theme)


def _add_kyrie_from_tagalog_deck(prs: Presentation, theme: SlideTheme, slide_index: int) -> bool:
    """Clone one authored Tagalog Kyrie slide exactly as laid out. False if missing."""
    tpl = _load_kyrie_tagalog_template()
    if tpl is None or not tpl.slides:
        return False
    idx = 1 if _normalize_kyrie_tagalog_slide(slide_index) == 2 else 0
    if idx >= len(tpl.slides):
        idx = len(tpl.slides) - 1
    _copy_authored_slide_as_is(
        prs,
        tpl.slides[idx],
        int(tpl.slide_width),
        int(tpl.slide_height),
        theme,
    )
    return True


def _add_kyrie_slide(prs: Presentation, theme: SlideTheme) -> None:
    title = _section_title("kyrie")
    if _ACTIVE_KYRIE_CHOICE == "tagalog":
        if _add_kyrie_from_tagalog_deck(prs, theme, _ACTIVE_KYRIE_TAGALOG_SLIDE):
            return
        _add_marked_slide(prs, title, get_prayer("kyrie", "tagalog"), theme)
        return
    if _use_english_rite_templates() and _clone_master_section(prs, "kyrie", theme, "Kyrie Eleison"):
        return
    if _use_english_rite_templates():
        tpl = _load_kyrie_template()
        if tpl is not None and _KYRIE_SLIDE_INDEX < len(tpl.slides):
            _copy_slide_into_presentation(
                prs, tpl.slides[_KYRIE_SLIDE_INDEX], theme, "Kyrie Eleison"
            )
            _apply_kyrie_typography(prs.slides[-1])
            return
        if _copy_reference_slides(prs, ((_REFERENCE_SLIDE_KYRIE, "Kyrie Eleison"),), theme):
            _apply_kyrie_typography(prs.slides[-1])
            return
        _add_marked_slide(prs, "Kyrie Eleison", GFCC.KYRIE, theme)
        return
    _add_marked_slide(prs, title, _prayer("kyrie"), theme)


def _add_lamb_of_god_slide(prs: Presentation, theme: SlideTheme) -> None:
    title = _section_title("lamb_of_god")
    if _use_english_rite_templates() and _clone_master_section(prs, "lamb_of_god", theme, "Lamb of God"):
        return
    if _use_english_rite_templates():
        tpl = _load_lamb_of_god_template()
        if tpl is not None and _LAMB_OF_GOD_SLIDE_INDEX < len(tpl.slides):
            _copy_slide_into_presentation(
                prs, tpl.slides[_LAMB_OF_GOD_SLIDE_INDEX], theme, "Lamb of God"
            )
            _apply_lamb_of_god_typography(prs.slides[-1])
            return
        _add_marked_slide(prs, "Lamb of God", get_prayer("lamb_of_god"), theme)
        return
    _add_marked_slide(prs, title, _prayer("lamb_of_god"), theme)


def _apply_sign_of_peace_typography(slide) -> None:
    _apply_rite_slide_title_typography(
        slide, "Sign of Peace", size_pt=_SECTION_TITLE_PT_LARGE
    )


def _add_sign_of_peace_slide(prs: Presentation, theme: SlideTheme) -> None:
    title = _section_title("sign_of_peace")
    if _use_english_rite_templates() and _clone_master_section(prs, "sign_of_peace", theme, "Sign of Peace"):
        return
    if _use_english_rite_templates():
        tpl = _load_sign_of_peace_template()
        if tpl is not None and _SIGN_OF_PEACE_SLIDE_INDEX < len(tpl.slides):
            _copy_slide_into_presentation(
                prs, tpl.slides[_SIGN_OF_PEACE_SLIDE_INDEX], theme, "Sign of Peace"
            )
            _apply_sign_of_peace_typography(prs.slides[-1])
            return
        _add_marked_slide(prs, "Sign of Peace", GFCC.SIGN_PEACE, theme)
        return
    _add_marked_slide(prs, title, _flow().SIGN_PEACE, theme)


def _apply_gloria_typography(slide) -> None:
    _apply_rite_slide_title_typography(slide, "Gloria")


def _add_gloria_slides(prs: Presentation, theme: SlideTheme) -> None:
    title = _section_title("gloria")
    if _mass_lang() == "tagalog":
        _add_tagalog_gloria_slides(prs, theme)
        return
    if _use_english_rite_templates() and _clone_master_section(prs, "gloria", theme, "Gloria"):
        return
    if not _use_english_rite_templates():
        _add_marked_chunked(prs, title, _prayer("gloria"), theme)
        return
    tpl = _load_gloria_template()
    if tpl is None:
        _add_marked_chunked(prs, "Gloria", get_prayer("gloria"), theme)
        return
    indices = _gloria_source_slide_indices(len(tpl.slides))
    if not indices or any(i < 0 or i >= len(tpl.slides) for i in indices):
        _add_marked_chunked(prs, "Gloria", get_prayer("gloria"), theme)
        return
    total = len(indices)
    for part_i, idx in enumerate(indices):
        footer = "Gloria" if total == 1 else f"Gloria ({part_i + 1}/{total})"
        _copy_slide_into_presentation(prs, tpl.slides[idx], theme, footer)
        _apply_gloria_typography(prs.slides[-1])


def _gospel_acclamation_template_path() -> Optional[Path]:
    path = _PROJECT_ROOT / "data" / "reference" / _GOSPEL_ACCLAMATION_TEMPLATE_FILENAME
    if path.is_file():
        return path.resolve()
    return None


def _load_gospel_acclamation_template() -> Optional[Presentation]:
    global _gospel_acclamation_template
    if _gospel_acclamation_template is not None:
        return _gospel_acclamation_template
    ref_path = _gospel_acclamation_template_path()
    if not ref_path:
        return None
    _gospel_acclamation_template = Presentation(str(ref_path))
    return _gospel_acclamation_template


def _disable_cloned_slide_autofit(slide) -> None:
    """Stop PowerPoint from shrinking text to fit boxes (SHAPE_TO_FIT_TEXT on reference slides)."""
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        shape.text_frame.auto_size = MSO_AUTO_SIZE.NONE


def _gospel_acclamation_body_shape(slide):
    """Largest non-title text box on a Gospel Acclamation slide."""
    best = None
    best_len = 0
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or _is_rite_slide_title_text(text, "Gospel Acclamation"):
            continue
        if len(text) > best_len:
            best_len = len(text)
            best = shape
    return best


def _format_gospel_acclamation_projection_text(verse: str) -> str:
    """Alleluia + lectionary verse + Alleluia (one projection block, uniform sizing)."""
    core = extract_gospel_acclamation_verse(verse)
    if not core:
        return ""
    core = " ".join(ln.strip() for ln in re.split(r"\n+", core) if ln.strip())
    if not core:
        return ""
    return (
        "Alleluia, alleluia, alleluia!\n"
        f"{core}\n"
        "Alleluia, alleluia, alleluia!"
    )


def _replace_shape_text_preserve_runs(shape, old: str, new: str) -> bool:
    if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
        return False
    replaced = False
    for para in shape.text_frame.paragraphs:
        for run in para.runs:
            if old in (run.text or ""):
                run.text = (run.text or "").replace(old, new, 1)
                replaced = True
    if not replaced and old in (shape.text_frame.text or ""):
        shape.text_frame.text = (shape.text_frame.text or "").replace(old, new, 1)
        replaced = True
    return replaced


def _gospel_book_from_reference(gospel_reference: str) -> str:
    """Evangelist or book name for “Gospel according to …” (from lectionary citation)."""
    ref = (gospel_reference or "").strip()
    if not ref or ref.upper() == "N/A":
        return "John"
    low = ref.lower()
    if "according to" in low:
        return ref.split("according to", 1)[-1].strip().rstrip(".")
    if "ayon kay" in low:
        return ref.split("ayon kay", 1)[-1].strip().rstrip(".")
    m = re.match(r"^(?:\d+\s+)?([A-Za-z][A-Za-z]+)", ref)
    if m:
        return m.group(1)
    parts = ref.split()
    return parts[0] if parts else "John"


_GOSPEL_BOOK_TL = {
    "matthew": "San Mateo",
    "mateo": "San Mateo",
    "mt": "San Mateo",
    "mark": "San Marcos",
    "marcos": "San Marcos",
    "mk": "San Marcos",
    "luke": "San Lucas",
    "lucas": "San Lucas",
    "lk": "San Lucas",
    "john": "San Juan",
    "juan": "San Juan",
    "jn": "San Juan",
}


def _gospel_book_for_language(gospel_reference: str, language: str | None = None) -> str:
    book = _gospel_book_from_reference(gospel_reference)
    # Tagalog and Cebuano share the Spanish-derived evangelist names (San Mateo…).
    if (language or _mass_lang()) not in ("tagalog", "cebuano"):
        return book
    key = re.sub(r"^san\s+", "", (book or "").strip().lower())
    return _GOSPEL_BOOK_TL.get(key) or ("San " + book if book else "San Juan")


def _format_gospel_intro(
    marked: str, gospel_reference: str, language: str | None = None
) -> str:
    book = _gospel_book_for_language(gospel_reference, language)
    return (marked or "").replace("{gospel_book}", book)


def _gospel_acclamation_run_font(
    run,
    *,
    color: RGBColor,
    italic: bool = False,
) -> None:
    run.font.name = _ACTIVE_FONT
    run.font.size = Pt(_GOSPEL_ACCLAMATION_BODY_PT)
    run.font.bold = True
    run.font.italic = italic
    run.font.color.rgb = color


def _gospel_acclamation_role_line(
    tf,
    label: str,
    body: str,
    *,
    first: bool,
    label_color: RGBColor,
) -> None:
    if first:
        para = tf.paragraphs[0]
        para.text = ""
    else:
        para = tf.add_paragraph()
        para.text = ""
    label_run = para.add_run()
    label_run.text = label
    _gospel_acclamation_run_font(label_run, color=label_color)
    body_run = para.add_run()
    body_run.text = body
    _gospel_acclamation_run_font(body_run, color=_ACTIVE_THEME.primary)


def _gospel_acclamation_priest_line(tf, body: str, *, first: bool) -> None:
    _gospel_acclamation_role_line(
        tf,
        "Priest: ",
        body,
        first=first,
        label_color=_ACTIVE_THEME.emphasis,
    )


def _gospel_acclamation_all_line(tf, body: str, *, first: bool) -> None:
    _gospel_acclamation_role_line(
        tf,
        "All: ",
        body,
        first=first,
        label_color=_ACTIVE_THEME.primary,
    )


def _rebuild_gospel_acclamation_intro_shape(shape, gospel_book: str) -> None:
    """Priest label gold; All label and dialogue white; evangelist/book name in italic."""
    if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
        return
    raw = (shape.text_frame.text or "").strip()
    if not raw:
        return
    low = raw.lower()
    tf = shape.text_frame
    tf.clear()
    book = (gospel_book or "John").strip().rstrip(".")

    if "gospel according to" in low:
        _gospel_acclamation_priest_line(tf, "A reading from the holy", first=True)
        para = tf.add_paragraph()
        para.text = ""
        lead = para.add_run()
        lead.text = "Gospel according to "
        _gospel_acclamation_run_font(lead, color=_ACTIVE_THEME.primary)
        book_run = para.add_run()
        book_run.text = book
        _gospel_acclamation_run_font(
            book_run,
            color=_ACTIVE_THEME.primary,
            italic=True,
        )
        dot = para.add_run()
        dot.text = "."
        _gospel_acclamation_run_font(dot, color=_ACTIVE_THEME.primary)
        return

    if low.startswith("priest:"):
        body = raw.split(":", 1)[-1].strip()
        _gospel_acclamation_priest_line(tf, body, first=True)
        return

    if low.startswith("all:") or low.startswith("people:"):
        body = raw.split(":", 1)[-1].strip()
        _gospel_acclamation_all_line(tf, body, first=True)
        return


def _apply_gospel_acclamation_intro_typography(slide, gospel_reference: str) -> None:
    """Gospel Acclamation dialogue slide: gold Priest label, white All/dialogue, italic book."""
    _apply_rite_slide_title_typography(slide, "Gospel Acclamation", size_pt=_SECTION_TITLE_PT_LARGE)
    book = _gospel_book_from_reference(gospel_reference)
    parish = get_community_name().strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if int(shape.top) >= _REFERENCE_FOOTER_ZONE_TOP:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or (parish and parish in text.lower()):
            continue
        if _is_rite_slide_title_text(text, "Gospel Acclamation"):
            continue
        low = text.lower()
        if not (
            low.startswith("priest:")
            or low.startswith("all:")
            or low.startswith("people:")
            or "gospel according to" in low
        ):
            continue
        _rebuild_gospel_acclamation_intro_shape(shape, book)


def _patch_gospel_acclamation_alleluia_slide(slide, verse: str) -> None:
    body = _format_gospel_acclamation_projection_text(verse)
    if not body:
        return
    shape = _gospel_acclamation_body_shape(slide)
    if shape is None:
        return
    shape.text_frame.text = body


def _set_gospel_acclamation_alleluia_body(shape, verse: str) -> None:
    """Inject the week's acclamation verse while preserving the master body format.

    The master template's alleluia body (Arial 69 bold, centered, near-white) is
    mirrored exactly: we read the formatting off the existing first run and reuse
    it for every rebuilt line, instead of forcing a different deck font/alignment.
    """
    body = _format_gospel_acclamation_projection_text(verse)
    if not body:
        return
    tf = shape.text_frame
    ref_run = None
    for para in tf.paragraphs:
        if para.runs:
            ref_run = para.runs[0]
            break
    ref_align = tf.paragraphs[0].alignment if tf.paragraphs else None
    ref_name = ref_run.font.name if ref_run is not None else None
    ref_size = ref_run.font.size if ref_run is not None else None
    ref_bold = ref_run.font.bold if ref_run is not None else None
    ref_color = None
    if ref_run is not None:
        try:
            if ref_run.font.color is not None and ref_run.font.color.type is not None:
                ref_color = ref_run.font.color.rgb
        except (AttributeError, TypeError):
            ref_color = None

    lines = body.split("\n")
    tf.clear()
    for i, line in enumerate(lines):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        if ref_align is not None:
            para.alignment = ref_align
        run = para.add_run()
        run.text = line
        if ref_name:
            run.font.name = ref_name
        if ref_size is not None:
            run.font.size = ref_size
        if ref_bold is not None:
            run.font.bold = ref_bold
        if ref_color is not None:
            run.font.color.rgb = ref_color


def _apply_gospel_acclamation_typography(slide) -> None:
    """Title Georgia 50 pt; all body lines fixed 69 pt (no autofit shrink)."""
    _apply_rite_slide_title_typography(slide, "Gospel Acclamation", size_pt=_SECTION_TITLE_PT_LARGE)
    parish = get_community_name().strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if int(shape.top) >= _REFERENCE_FOOTER_ZONE_TOP:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or (parish and parish in text.lower()):
            continue
        if _is_rite_slide_title_text(text, "Gospel Acclamation"):
            continue
        _style_shape_font(
            shape,
            font_name=_ACTIVE_FONT,
            size_pt=_GOSPEL_ACCLAMATION_BODY_PT,
            bold=True,
            color=_ACTIVE_THEME.primary,
        )


def _gospel_acclamation_source_slide_indices(slide_count: int) -> Tuple[int, ...]:
    """Alleluia (one slide) + priest/assembly dialogue; skip duplicate alleluia in reference."""
    if slide_count >= 3:
        return (0, 2)
    if slide_count == 2:
        return (0, 1)
    if slide_count == 1:
        return (0,)
    return ()


def _gospel_acclamation_verse_pt(lines: List[str]) -> float:
    """Middle verse box: 80pt when short, easing to 60pt as the verse grows."""
    parts = [ln.strip() for ln in lines if (ln or "").strip()]
    if not parts:
        return _GOSPEL_ACCLAMATION_VERSE_PT_MAX
    chars = sum(len(ln) for ln in parts)
    score = float(chars + max(0, len(parts) - 1) * 28)
    lo, hi = 32.0, 120.0
    if score <= lo:
        return _GOSPEL_ACCLAMATION_VERSE_PT_MAX
    if score >= hi:
        return _GOSPEL_ACCLAMATION_VERSE_PT_MIN
    t = (score - lo) / (hi - lo)
    return round(
        _GOSPEL_ACCLAMATION_VERSE_PT_MAX
        - t * (_GOSPEL_ACCLAMATION_VERSE_PT_MAX - _GOSPEL_ACCLAMATION_VERSE_PT_MIN),
        1,
    )


def _add_gospel_acclamation_plate_box(
    slide,
    *,
    top_in: float,
    height_in: float,
    lines: List[str],
    color: RGBColor,
    size_pt: float = _GOSPEL_ACCLAMATION_PLATE_PT,
) -> None:
    """Full-width centered Arial plate from GospelAcclamationFormat.tagalog."""
    box = slide.shapes.add_textbox(
        Inches(0), Inches(top_in), SLIDE_WIDTH, Inches(height_in)
    )
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.08)
    tf.margin_right = Inches(0.08)
    tf.margin_top = Inches(0.05)
    tf.margin_bottom = Inches(0.05)
    tf.clear()
    parts = [ln.strip() for ln in lines if (ln or "").strip()] or [""]
    for i, line in enumerate(parts):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.text = ""
        para.alignment = PP_ALIGN.CENTER
        para.space_after = Pt(3)
        run = para.add_run()
        run.text = line
        run.font.name = _GOSPEL_ACCLAMATION_PLATE_FONT
        run.font.size = Pt(size_pt)
        run.font.bold = True
        run.font.color.rgb = color


def _add_gospel_acclamation_verse_slide(
    prs: Presentation,
    theme: SlideTheme,
    verse: str,
    footer_section: str,
) -> None:
    """Gold refrain / white verse / gold refrain — language-aware sandwich."""
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    refrain = gospel_acclamation_refrain(_mass_lang(), season=_mass_season())
    refrain_lines = [ln.strip() for ln in str(refrain).splitlines() if ln.strip()] or [refrain]
    # Two-line Lenten refrains need a slightly smaller plate size to fit.
    refrain_pt = (
        64.0
        if len(refrain_lines) > 1 and _GOSPEL_ACCLAMATION_PLATE_PT > 64
        else _GOSPEL_ACCLAMATION_PLATE_PT
    )
    lines = wrap_gospel_acclamation_verse(extract_gospel_acclamation_verse(verse))
    verse_pt = _gospel_acclamation_verse_pt(lines)
    _add_gospel_acclamation_plate_box(
        slide,
        top_in=_GOSPEL_ACCLAMATION_REFRAIN_T,
        height_in=_GOSPEL_ACCLAMATION_REFRAIN_H,
        lines=refrain_lines,
        color=theme.emphasis,
        size_pt=refrain_pt,
    )
    _add_gospel_acclamation_plate_box(
        slide,
        top_in=_GOSPEL_ACCLAMATION_VERSE_T,
        height_in=_GOSPEL_ACCLAMATION_VERSE_H,
        lines=lines,
        color=theme.primary,
        size_pt=verse_pt,
    )
    _add_gospel_acclamation_plate_box(
        slide,
        top_in=_GOSPEL_ACCLAMATION_REFRAIN2_T,
        height_in=_GOSPEL_ACCLAMATION_REFRAIN_H,
        lines=refrain_lines,
        color=theme.emphasis,
        size_pt=refrain_pt,
    )
    if footer_section:
        _add_community_footer(slide, footer_section, theme)


_TL_GOSPEL_DIALOGUE_LAYOUTS = {
    "greeting": {
        "priest": (0.0, 2.194, 20.0, 1.643),
        "assembly": (0.0, 6.596, 20.0, 1.777),
    },
    "announcement": {
        "priest": (0.0, 1.453, 20.0, 3.124),
        "assembly": (0.0, 5.789, 20.0, 3.393),
    },
    "end": {
        "priest": (1.0, 0.703, 18.0, 3.124),
        "assembly": (0.0, 5.490, 20.0, 3.393),
    },
}


def _tagalog_gospel_dialogue_pairs(marked: str) -> List[Tuple[str, str]]:
    """Group Tagalog gospel dialogue into priest/assembly pairs (one slide each)."""
    items = [
        (role, line)
        for role, line in _parse_marked_lines(marked)
        if role in ("priest", "all") and (line or "").strip()
    ]
    pairs: List[Tuple[str, str]] = []
    i = 0
    while i < len(items):
        priest = ""
        assembly = ""
        if items[i][0] == "priest":
            priest = items[i][1]
            i += 1
        if i < len(items) and items[i][0] == "all":
            assembly = items[i][1]
            i += 1
        if priest or assembly:
            pairs.append((priest, assembly))
    return pairs


def _style_tagalog_gospel_run(
    run,
    *,
    color: RGBColor,
    size_pt: float,
    italic: bool = False,
) -> None:
    run.font.name = _GOSPEL_ACCLAMATION_PLATE_FONT
    run.font.size = Pt(size_pt)
    run.font.bold = True
    run.font.italic = italic
    run.font.color.rgb = color


def _add_tagalog_gospel_dialogue_box(
    slide,
    *,
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    label: str,
    body: str,
    size_pt: float,
    label_color: RGBColor,
    body_color: RGBColor,
    italic_span: str = "",
) -> None:
    box = slide.shapes.add_textbox(
        Inches(left_in), Inches(top_in), Inches(width_in), Inches(height_in)
    )
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.12)
    tf.margin_right = Inches(0.12)
    tf.margin_top = Inches(0.08)
    tf.margin_bottom = Inches(0.08)
    tf.clear()
    para = tf.paragraphs[0]
    para.text = ""
    para.alignment = PP_ALIGN.CENTER

    label_run = para.add_run()
    label_run.text = label
    _style_tagalog_gospel_run(label_run, color=label_color, size_pt=size_pt)

    span = (italic_span or "").strip()
    if span and span in body:
        before, after = body.split(span, 1)
        if before:
            lead = para.add_run()
            lead.text = before
            _style_tagalog_gospel_run(lead, color=body_color, size_pt=size_pt)
        book_run = para.add_run()
        book_run.text = span
        _style_tagalog_gospel_run(
            book_run, color=body_color, size_pt=size_pt, italic=True
        )
        if after:
            trail = para.add_run()
            trail.text = after
            _style_tagalog_gospel_run(trail, color=body_color, size_pt=size_pt)
        return

    body_run = para.add_run()
    body_run.text = body
    _style_tagalog_gospel_run(body_run, color=body_color, size_pt=size_pt)


def _add_tagalog_gospel_dialogue_slide(
    prs: Presentation,
    theme: SlideTheme,
    *,
    priest_body: str,
    assembly_body: str,
    footer_section: str,
    layout: str,
    italic_span: str = "",
) -> None:
    """Two-box Pari / Bayan slide from GospelAcclamationFormat.tagalog."""
    geom = _TL_GOSPEL_DIALOGUE_LAYOUTS[layout]
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    if priest_body:
        l, t, w, h = geom["priest"]
        _add_tagalog_gospel_dialogue_box(
            slide,
            left_in=l,
            top_in=t,
            width_in=w,
            height_in=h,
            label="Pari: ",
            body=priest_body,
            size_pt=_GOSPEL_ACCLAMATION_TL_PRIEST_PT,
            label_color=theme.emphasis,
            body_color=theme.primary,
            italic_span=italic_span,
        )
    if assembly_body:
        l, t, w, h = geom["assembly"]
        _add_tagalog_gospel_dialogue_box(
            slide,
            left_in=l,
            top_in=t,
            width_in=w,
            height_in=h,
            label="Bayan: ",
            body=assembly_body,
            size_pt=_GOSPEL_ACCLAMATION_TL_ALL_PT,
            label_color=theme.primary,
            body_color=theme.emphasis,
        )
    _add_community_footer(slide, footer_section, theme)


def _add_tagalog_gospel_intro_slides(
    prs: Presentation,
    theme: SlideTheme,
    *,
    gospel_reference: str,
    footer_section: str,
) -> None:
    marked = _format_gospel_intro(
        _flow().GOSPEL_INTRO, gospel_reference, "tagalog"
    )
    book = _gospel_book_for_language(gospel_reference, "tagalog")
    pairs = _tagalog_gospel_dialogue_pairs(marked)
    layouts = ("greeting", "announcement")
    for i, (priest, assembly) in enumerate(pairs[:2]):
        layout = layouts[i] if i < len(layouts) else "announcement"
        italic = book if book and book in priest else ""
        _add_tagalog_gospel_dialogue_slide(
            prs,
            theme,
            priest_body=priest,
            assembly_body=assembly,
            footer_section=footer_section,
            layout=layout,
            italic_span=italic,
        )


def _add_tagalog_gospel_end_slide(
    prs: Presentation,
    theme: SlideTheme,
    marked: str,
    footer_section: str,
) -> None:
    pairs = _tagalog_gospel_dialogue_pairs(marked)
    if not pairs:
        return
    priest, assembly = pairs[0]
    _add_tagalog_gospel_dialogue_slide(
        prs,
        theme,
        priest_body=priest,
        assembly_body=assembly,
        footer_section=footer_section,
        layout="end",
    )


def _add_tl_intro_text_box(
    slide,
    *,
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    lines: List[Tuple[str, RGBColor, float, bool]],
    auto_size=MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT,
) -> None:
    """Centered Arial projection box from SignOfTheCross&PenitentialAct.pptx."""
    box = slide.shapes.add_textbox(
        Inches(left_in), Inches(top_in), Inches(width_in), Inches(height_in)
    )
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = auto_size
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.12)
    tf.margin_right = Inches(0.12)
    tf.margin_top = Inches(0.08)
    tf.margin_bottom = Inches(0.08)
    tf.clear()
    for i, (text, color, size_pt, italic) in enumerate(lines):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.text = ""
        para.alignment = PP_ALIGN.CENTER
        run = para.add_run()
        run.text = text
        _style_tagalog_gospel_run(
            run, color=color, size_pt=size_pt, italic=italic
        )


def _add_tl_intro_mixed_box(
    slide,
    *,
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    paragraphs: List[List[Tuple[str, RGBColor, float, bool]]],
    auto_size=MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT,
) -> None:
    box = slide.shapes.add_textbox(
        Inches(left_in), Inches(top_in), Inches(width_in), Inches(height_in)
    )
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = auto_size
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.12)
    tf.margin_right = Inches(0.12)
    tf.margin_top = Inches(0.08)
    tf.margin_bottom = Inches(0.08)
    tf.clear()
    for i, runs in enumerate(paragraphs):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.text = ""
        para.alignment = PP_ALIGN.CENTER
        for text, color, size_pt, italic in runs:
            run = para.add_run()
            run.text = text
            _style_tagalog_gospel_run(
                run, color=color, size_pt=size_pt, italic=italic
            )


def _add_tagalog_sign_of_the_cross_slides(
    prs: Presentation, theme: SlideTheme
) -> None:
    """Two-slide Sign of the Cross from SignOfTheCross&PenitentialAct.pptx."""
    gold, white = theme.emphasis, theme.primary

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _add_tl_intro_text_box(
        slide,
        left_in=0.0,
        top_in=0.8436,
        width_in=20.0,
        height_in=4.857,
        lines=[
            ("Pari:", gold, 88.0, False),
            ("Sa Ngalan Ng Ama, At Anak, At", white, 88.0, True),
            ("Ng Espiritu Santo.", white, 88.0, True),
        ],
    )
    _add_tl_intro_mixed_box(
        slide,
        left_in=0.0,
        top_in=6.4635,
        width_in=20.0,
        height_in=2.0969,
        paragraphs=[[
            ("Bayan: ", white, 115.0, False),
            ("Amen", gold, 115.0, False),
            (".", white, 115.0, False),
        ]],
    )

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _add_tl_intro_text_box(
        slide,
        left_in=0.0,
        top_in=0.9278,
        width_in=20.0,
        height_in=3.1235,
        lines=[
            ("Pari:", gold, 88.0, False),
            ("Sumainyo Ang Panginoon.", white, 88.0, True),
        ],
    )
    _add_tl_intro_mixed_box(
        slide,
        left_in=0.0,
        top_in=6.3057,
        width_in=20.0,
        height_in=2.0969,
        paragraphs=[[
            ("Bayan: ", white, 115.0, False),
            ("At Sumainyo Rin", gold, 115.0, False),
            (".", white, 115.0, False),
        ]],
    )


def _add_tagalog_penitential_act_slides(
    prs: Presentation, theme: SlideTheme
) -> None:
    """Four-slide Penitential Act from SignOfTheCross&PenitentialAct.pptx."""
    gold, white = theme.emphasis, theme.primary

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _add_tl_intro_text_box(
        slide,
        left_in=0.0,
        top_in=2.0471,
        width_in=20.0,
        height_in=6.3904,
        lines=[
            ("Pari:", gold, 70.0, False),
            (
                "Mga Kapatid, Aminin Natin Ang Ating Mga Kasalanan "
                "Upang Tayo’y Maging Marapat Sa Pagdiriwang Ng Banal Na Misteryo...",
                white,
                72.0,
                True,
            ),
        ],
        auto_size=MSO_AUTO_SIZE.NONE,
    )

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _add_tl_intro_text_box(
        slide,
        left_in=0.0,
        top_in=0.1605,
        width_in=20.0,
        height_in=6.0855,
        lines=[
            ("Inaamin ko", white, 88.0, True),
            ("sa Makapangyarihang Diyos,", white, 88.0, False),
            ("at sa inyo, mga kapatid,", white, 88.0, False),
            ("na lubha akong nagkasala..", white, 88.0, False),
        ],
    )
    _add_tl_intro_mixed_box(
        slide,
        left_in=0.0,
        top_in=6.7423,
        width_in=20.0,
        height_in=4.2006,
        paragraphs=[
            [
                ("(", white, 80.0, True),
                ("dadagok sa dibdib", gold, 80.0, True),
                (")", white, 80.0, True),
            ],
            [("sa isip, sa salita,", white, 80.0, True)],
            [("sa gawa at sa aking pagkukulang.", white, 80.0, True)],
        ],
    )

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _add_tl_intro_text_box(
        slide,
        left_in=0.0,
        top_in=0.0,
        width_in=20.0,
        height_in=11.25,
        lines=[
            ("Kaya isinasamo ko sa mahal na", white, 88.0, False),
            ("Birheng Maria, sa lahat ng", white, 88.0, False),
            ("mga anghel at mga banal", white, 88.0, False),
            ("at sa inyo, mga kapatid,", white, 88.0, False),
            ("na ako’y ipanalangin sa", white, 88.0, False),
            ("Panginoong ating Diyos.", white, 88.0, False),
        ],
        auto_size=MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE,
    )

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _add_tl_intro_text_box(
        slide,
        left_in=0.0,
        top_in=0.6535,
        width_in=20.0,
        height_in=5.6143,
        lines=[
            ("Pari:", gold, 60.0, False),
            ("Kaawaan Tayo Ng Makapangyarihang Diyos,", white, 66.0, True),
            ("Patawarin Tayo Sa Ating Mga Kasalanan,", white, 66.0, False),
            ("At Patnubayan Tayo", white, 66.0, False),
            ("Sa Buhay Na Walang Hanggan.", white, 66.0, False),
        ],
    )
    _add_tl_intro_mixed_box(
        slide,
        left_in=0.0,
        top_in=6.5241,
        width_in=20.0,
        height_in=2.2512,
        paragraphs=[[
            ("Bayan: ", white, 115.0, False),
            ("Amen", gold, 115.0, False),
            (".", white, 115.0, False),
        ]],
    )


def _add_tagalog_section_title(
    slide, text: str, *, size_pt: float, top_in: float = 0.12, height_in: float = 0.95
) -> None:
    """Georgia gold underline title that stays on one line (Pagpapahayag / Papuri)."""
    box = slide.shapes.add_textbox(
        Inches(0), Inches(top_in), SLIDE_WIDTH, Inches(height_in)
    )
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.12)
    tf.margin_right = Inches(0.12)
    tf.margin_top = Inches(0.04)
    tf.margin_bottom = Inches(0.04)
    tf.clear()
    para = tf.paragraphs[0]
    para.text = ""
    para.alignment = PP_ALIGN.CENTER
    run = para.add_run()
    run.text = text
    run.font.name = _SECTION_TITLE_FONT
    run.font.size = Pt(size_pt)
    run.font.bold = True
    run.font.underline = True
    run.font.color.rgb = _ACTIVE_THEME.emphasis


def _add_tagalog_gloria_slides(prs: Presentation, theme: SlideTheme) -> None:
    """Three Gloria slides from GloriaandPagpahayag.tagalog.pptx, scaled to 20×11.25."""
    white, gold = theme.primary, theme.emphasis
    pages = [
        [
            "Papuri sa Diyos sa kaitaasan",
            "at sa lupa'y kapayapaan",
            "sa mga taong kinalulugdan niya.",
            "Pinupuri ka namin, dinarangal ka namin,",
            "sinasamba ka namin,",
            "ipinagbubunyi ka namin,",
            "pinagsasalamatan ka namin dahil sa",
            "dakila mong angking kapurihan",
        ],
        [
            "Panginoong Hesukristo, Bugtong na Anak,",
            "Panginoong Diyos, Kordero ng Diyos,",
            "Anak ng Ama. Ikaw na nag-aalis ng mga",
            "kasalanan ng sanlibutan,",
            "maawa ka sa amin.",
            "Ikaw na nag-aalis ng mga",
            "kasalanan ng sanlibutan,",
            "tanggapin mo ang aming kahilingan.",
        ],
        [
            "Ikaw na naluluklok sa kanan ng Ama,",
            "maawa ka sa amin.",
            "Sapagkat ikaw lamang ang Banal,",
            "ikaw lamang ang Panginoon,",
            "ikaw lamang, O Hesukristo,",
            "ang Kataas-taasan,",
            "kasama ng Espiritu Santo",
            "sa kadakilaan ng Diyos Ama.",
        ],
    ]
    sizes = (72.0, 66.0, 72.0)
    for i, lines in enumerate(pages):
        slide = prs.slides.add_slide(_layout_blank(prs))
        _set_slide_bg(slide, theme.bg)
        if i == 0:
            _add_tagalog_section_title(slide, "Papuri", size_pt=36.0)
            _add_tl_intro_text_box(
                slide,
                left_in=0.0,
                top_in=0.80,
                width_in=20.0,
                height_in=10.18,
                lines=[(ln, white, sizes[i], False) for ln in lines],
                auto_size=MSO_AUTO_SIZE.NONE,
            )
            continue
        if i == 2:
            _add_tl_intro_mixed_box(
                slide,
                left_in=0.0,
                top_in=0.0,
                width_in=20.0,
                height_in=11.25,
                paragraphs=[
                    *[[(ln, white, sizes[i], False)] for ln in lines],
                    [("Amen", gold, 88.0, False), (".", white, 88.0, False)],
                ],
                auto_size=MSO_AUTO_SIZE.NONE,
            )
            continue
        _add_tl_intro_text_box(
            slide,
            left_in=0.0,
            top_in=0.0,
            width_in=20.0,
            height_in=11.25,
            lines=[(ln, white, sizes[i], False) for ln in lines],
            auto_size=MSO_AUTO_SIZE.NONE,
        )


def _add_tagalog_opening_prayer_slide(prs: Presentation, theme: SlideTheme) -> None:
    """Pagpapahayag title + Collect cue from GloriaandPagpahayag.tagalog.pptx."""
    gold, white = theme.emphasis, theme.primary
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _add_tagalog_section_title(
        slide, "Pagpapahayag ng Salita ng Diyos", size_pt=36.0
    )
    _add_tl_intro_text_box(
        slide,
        left_in=0.0,
        top_in=2.126,
        width_in=20.0,
        height_in=3.124,
        lines=[
            ("Pari:", gold, 88.0, False),
            ("Manalangin Tayo.", white, 88.0, True),
        ],
    )
    _add_tl_intro_mixed_box(
        slide,
        left_in=0.0,
        top_in=6.456,
        width_in=20.0,
        height_in=2.097,
        paragraphs=[[
            ("Bayan: ", white, 115.0, False),
            ("Amen", gold, 115.0, False),
            (".", white, 115.0, False),
        ]],
    )


_EN_GOSPEL_DIALOGUE_LAYOUTS = {
    "greeting": {
        "priest": (0.0, 2.2681, 20.0, 1.4939, 88.0),
        "assembly": (0.0, 6.717, 20.0, 1.536, 96.0),
    },
    "announcement": {
        "priest": (0.0, 1.7099, 20.0, 2.6102, 88.0),
        "assembly": (0.0, 6.717, 20.0, 1.536, 96.0),
    },
    "end": {
        "priest": (0.0, 2.1775, 20.0, 1.1756, 80.0),
        "assembly": (0.0, 5.4567, 20.0, 3.028, 100.0),
    },
}


def _split_trailing_punct(text: str) -> Tuple[str, str]:
    raw = text or ""
    m = re.search(r"([.!?]+)$", raw)
    if not m:
        return raw, ""
    return raw[: m.start()], m.group(1)


def _english_priest_announcement_lines(body: str) -> List[str]:
    m = re.search(r"(Gospel according to\s+.+)$", body or "", flags=re.I)
    if not m:
        return [body] if body else []
    lead = (body or "")[: m.start()].strip()
    tail = m.group(1).strip()
    return [ln for ln in (lead, tail) if ln]


def _english_assembly_end_lines(body: str) -> List[str]:
    raw = (body or "").strip()
    marker = "Jesus Christ"
    idx = raw.find(marker)
    if idx <= 0:
        return [raw] if raw else []
    return [raw[:idx].strip(), raw[idx:].strip()]


def _add_english_gospel_dialogue_box(
    slide,
    *,
    left_in: float,
    top_in: float,
    width_in: float,
    height_in: float,
    label: str,
    lines: List[str],
    size_pt: float,
    label_color: RGBColor,
    body_color: RGBColor,
    highlight_body: bool = False,
    italic_span: str = "",
    italic_body: bool = False,
) -> None:
    """Priest / All plate from GospelAcclamationFormat.English.pptx."""
    box = slide.shapes.add_textbox(
        Inches(left_in), Inches(top_in), Inches(width_in), Inches(height_in)
    )
    tf = box.text_frame
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = Inches(0.12)
    tf.margin_right = Inches(0.12)
    tf.margin_top = Inches(0.08)
    tf.margin_bottom = Inches(0.08)
    tf.clear()
    parts = [ln.strip() for ln in lines if (ln or "").strip()] or [""]
    for i, line in enumerate(parts):
        para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        para.text = ""
        para.alignment = PP_ALIGN.CENTER
        if i == 0 and label:
            label_run = para.add_run()
            label_run.text = label
            _style_tagalog_gospel_run(label_run, color=label_color, size_pt=size_pt)

        core, punct = _split_trailing_punct(line)
        paint = body_color
        if highlight_body:
            paint = body_color
        span = (italic_span or "").strip()
        if span and span in core:
            before, after = core.split(span, 1)
            if before:
                lead = para.add_run()
                lead.text = before
                _style_tagalog_gospel_run(lead, color=paint, size_pt=size_pt)
            book_run = para.add_run()
            book_run.text = span
            _style_tagalog_gospel_run(
                book_run, color=paint, size_pt=size_pt, italic=True
            )
            if after:
                trail = para.add_run()
                trail.text = after
                _style_tagalog_gospel_run(
                    trail, color=paint, size_pt=size_pt, italic=italic_body
                )
        elif core:
            body_run = para.add_run()
            body_run.text = core
            _style_tagalog_gospel_run(
                body_run, color=paint, size_pt=size_pt, italic=italic_body
            )
        if punct:
            punct_run = para.add_run()
            punct_run.text = punct
            _style_tagalog_gospel_run(
                punct_run,
                color=label_color if highlight_body else paint,
                size_pt=size_pt,
                italic=italic_body,
            )


def _add_english_gospel_dialogue_slide(
    prs: Presentation,
    theme: SlideTheme,
    *,
    priest_body: str,
    assembly_body: str,
    layout: str,
    italic_span: str = "",
    italic_priest: bool = False,
    wrap_priest=None,
    wrap_assembly=None,
) -> None:
    geom = _EN_GOSPEL_DIALOGUE_LAYOUTS[layout]
    priest_label, assembly_label = _dialogue_labels()
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    if priest_body:
        l, t, w, h, pt = geom["priest"]
        priest_lines = wrap_priest(priest_body) if wrap_priest else [priest_body]
        _add_english_gospel_dialogue_box(
            slide,
            left_in=l,
            top_in=t,
            width_in=w,
            height_in=h,
            label=priest_label,
            lines=priest_lines,
            size_pt=pt,
            label_color=theme.emphasis,
            body_color=theme.primary,
            italic_span=italic_span,
            italic_body=italic_priest,
        )
    if assembly_body:
        l, t, w, h, pt = geom["assembly"]
        assembly_lines = wrap_assembly(assembly_body) if wrap_assembly else [assembly_body]
        _add_english_gospel_dialogue_box(
            slide,
            left_in=l,
            top_in=t,
            width_in=w,
            height_in=h,
            label=assembly_label,
            lines=assembly_lines,
            size_pt=pt,
            label_color=theme.primary,
            body_color=theme.emphasis,
            highlight_body=True,
        )


def _add_english_gospel_intro_slides(
    prs: Presentation,
    theme: SlideTheme,
    *,
    gospel_reference: str,
) -> None:
    lang = _mass_lang()
    marked = _format_gospel_intro(_flow().GOSPEL_INTRO, gospel_reference, lang)
    book = _gospel_book_for_language(gospel_reference, lang)
    pairs = _tagalog_gospel_dialogue_pairs(marked)
    layouts = ("greeting", "announcement")
    wraps = (None, _english_priest_announcement_lines)
    for i, (priest, assembly) in enumerate(pairs[:2]):
        layout = layouts[i] if i < len(layouts) else "announcement"
        italic = book if layout == "announcement" and book and book in priest else ""
        _add_english_gospel_dialogue_slide(
            prs,
            theme,
            priest_body=priest,
            assembly_body=assembly,
            layout=layout,
            italic_span=italic,
            wrap_priest=wraps[i] if i < len(wraps) else None,
        )


def _add_english_gospel_end_slide(
    prs: Presentation,
    theme: SlideTheme,
    marked: str,
) -> None:
    pairs = _tagalog_gospel_dialogue_pairs(marked)
    if not pairs:
        return
    priest, assembly = pairs[0]
    _add_english_gospel_dialogue_slide(
        prs,
        theme,
        priest_body=priest,
        assembly_body=assembly,
        layout="end",
        italic_priest=True,
        wrap_assembly=_english_assembly_end_lines,
    )


def _add_gospel_acclamation_slides(
    prs: Presentation,
    theme: SlideTheme,
    *,
    gospel_reference: str = "",
    gospel_acclamation_verse: str = "",
) -> None:
    """Gospel Acclamation: Alleluia sandwich + priest/assembly dialogue."""
    title = _section_title("gospel_acclamation")
    _add_gospel_acclamation_verse_slide(
        prs, theme, gospel_acclamation_verse or "", title
    )
    if _mass_lang() == "tagalog":
        _add_tagalog_gospel_intro_slides(
            prs,
            theme,
            gospel_reference=gospel_reference,
            footer_section=title,
        )
        return
    _add_english_gospel_intro_slides(
        prs,
        theme,
        gospel_reference=gospel_reference,
    )


def _normalize_creed_choice(choice: str) -> str:
    c = (choice or "").strip().lower().replace("-", "_")
    if c in ("none", "omit", "skip", "no", "no_creed", "off"):
        return "none"
    if c in ("apostles", "apostles_creed", "apostle"):
        return "apostles"
    return "nicene"


def _normalize_gloria_choice(choice: str) -> str:
    c = (choice or "").strip().lower().replace("-", "_")
    if c in ("none", "omit", "skip", "no", "no_gloria", "off"):
        return "none"
    if c == "latin":
        return "latin"
    return "english"


def _normalize_our_father_choice(choice: str) -> str:
    c = (choice or "").strip().lower().replace("-", "_").replace(" ", "_")
    if c in ("cebuano", "bisaya"):
        return "visaya"
    if c in ("english", "malay", "tagalog", "visaya", "korean"):
        return c
    return "english"


def _apostles_creed_template_path() -> Optional[Path]:
    path = _PROJECT_ROOT / "data" / "reference" / _APOSTLES_CREED_TEMPLATE_FILENAME
    if path.is_file():
        return path.resolve()
    return None


def _load_apostles_creed_template() -> Optional[Presentation]:
    global _apostles_creed_template
    if _apostles_creed_template is not None:
        return _apostles_creed_template
    ref_path = _apostles_creed_template_path()
    if not ref_path:
        return None
    _apostles_creed_template = Presentation(str(ref_path))
    return _apostles_creed_template


def _apply_apostles_creed_typography(slide) -> None:
    """Section title Georgia 38.5 pt; leave body fonts from reference deck."""
    parish = get_community_name().strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if int(shape.top) >= _REFERENCE_FOOTER_ZONE_TOP:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or (parish and parish in text.lower()):
            continue
        if _is_apostles_creed_title_text(text):
            _style_section_title_shape(shape, _SECTION_TITLE_PT_SMALL)


def _add_apostles_creed_slides(prs: Presentation, theme: SlideTheme) -> None:
    title = _section_title("apostles_creed")
    if not _use_english_rite_templates():
        _add_marked_chunked(prs, title, _prayer("apostles_creed"), theme)
        return
    tpl = _load_apostles_creed_template()
    if tpl is None or not tpl.slides:
        _add_marked_slide(
            prs,
            _APOSTLES_CREED_TITLE,
            "<<D>>Apostles' Creed reference slides not found. Add data/reference/apostles_creed_slides.pptx.",
            theme,
        )
        return
    total = len(tpl.slides)
    footer_base = _APOSTLES_CREED_TITLE
    for part_i in range(total):
        footer = footer_base if total == 1 else f"{footer_base} ({part_i + 1}/{total})"
        _copy_slide_into_presentation(prs, tpl.slides[part_i], theme, footer)
        slide = prs.slides[-1]
        _disable_cloned_slide_autofit(slide)
        _apply_apostles_creed_typography(slide)


def _nicene_creed_template_path() -> Optional[Path]:
    path = _PROJECT_ROOT / "data" / "reference" / _NICENE_CREED_TEMPLATE_FILENAME
    if path.is_file():
        return path.resolve()
    return None


def _load_nicene_creed_template() -> Optional[Presentation]:
    global _nicene_creed_template
    if _nicene_creed_template is not None:
        return _nicene_creed_template
    ref_path = _nicene_creed_template_path()
    if not ref_path:
        return None
    _nicene_creed_template = Presentation(str(ref_path))
    return _nicene_creed_template


def _apply_nicene_creed_typography(slide) -> None:
    """Section title Georgia 38.5 pt; leave body fonts from reference deck."""
    parish = get_community_name().strip().lower()
    for shape in slide.shapes:
        if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
            continue
        if int(shape.top) >= _REFERENCE_FOOTER_ZONE_TOP:
            continue
        text = (shape.text_frame.text or "").strip()
        if not text or (parish and parish in text.lower()):
            continue
        if _is_nicene_creed_title_text(text):
            _style_section_title_shape(shape, _SECTION_TITLE_PT_SMALL)


def _add_nicene_creed_slides(prs: Presentation, theme: SlideTheme) -> None:
    title = _section_title("nicene_creed")
    if not _use_english_rite_templates():
        _add_marked_chunked(prs, title, _prayer("nicene_creed"), theme)
        return
    if _clone_master_section(prs, "nicene_creed", theme, _NICENE_CREED_TITLE):
        return
    tpl = _load_nicene_creed_template()
    if tpl is None or not tpl.slides:
        _add_marked_chunked(prs, _NICENE_CREED_TITLE, get_prayer("nicene_creed"), theme)
        return
    total = len(tpl.slides)
    footer_base = _NICENE_CREED_TITLE
    for part_i in range(total):
        footer = footer_base if total == 1 else f"{footer_base} ({part_i + 1}/{total})"
        _copy_slide_into_presentation(
            prs,
            tpl.slides[part_i],
            theme,
            footer,
            strip_italic_rubrics=False,
        )
        slide = prs.slides[-1]
        _disable_cloned_slide_autofit(slide)
        _apply_nicene_creed_typography(slide)


def _add_creed_slides(prs: Presentation, theme: SlideTheme, *, creed_choice: str = "nicene") -> None:
    """Nicene or Apostles' Creed — same place in the Mass, never both. ``none`` omits."""
    choice = _normalize_creed_choice(creed_choice)
    if choice == "none":
        return
    if choice == "apostles":
        _add_apostles_creed_slides(prs, theme)
        return
    _add_nicene_creed_slides(prs, theme)


def _style_dialogue_run(
    run,
    *,
    color: RGBColor,
    size_pt: float = _SLIDE_TEXT_PT,
    bold: bool = True,
) -> None:
    run.font.name = _ACTIVE_FONT
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.color.rgb = color


def _append_projection_dialogue_paragraph(
    tf,
    role: str,
    line: str,
    *,
    first: bool,
    strip_all: bool,
    size_pt: float = _SLIDE_TEXT_PT,
) -> None:
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.text = ""
    p.alignment = PP_ALIGN.CENTER
    p.space_before = Pt(6)
    p.space_after = Pt(8)
    priest_label, all_label = _dialogue_labels()

    if role == "priest":
        label = p.add_run()
        label.text = priest_label
        _style_dialogue_run(label, color=_ACTIVE_THEME.emphasis, size_pt=size_pt)
        body = p.add_run()
        body.text = line
        _style_dialogue_run(body, color=_ACTIVE_THEME.primary, size_pt=size_pt, bold=True)
        return

    if role == "all":
        if not strip_all:
            label = p.add_run()
            label.text = all_label
            _style_dialogue_run(label, color=_ACTIVE_THEME.primary, size_pt=size_pt)
        body = p.add_run()
        body.text = line
        _style_dialogue_run(body, color=_ACTIVE_THEME.primary, size_pt=size_pt, bold=True)
        return

    body = p.add_run()
    body.text = line
    _style_dialogue_run(
        body,
        color=_ACTIVE_THEME.primary,
        size_pt=size_pt,
        bold=(role == "hymn"),
    )


def _render_projection_dialogue_slide(
    prs: Presentation,
    footer_section: str,
    marked_text: str,
    theme: SlideTheme,
) -> None:
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _apply_slide_branding(slide, theme)
    lx, w = MARGIN_SIDE, SLIDE_WIDTH - 2 * MARGIN_SIDE
    zone_top = _content_top()
    zone_bottom = SLIDE_HEIGHT - DIALOGUE_BOTTOM_GAP
    body_h = zone_bottom - zone_top

    box = slide.shapes.add_textbox(lx, zone_top, w, body_h)
    tf = box.text_frame
    _prep_tf(tf)
    tf.clear()
    tf.vertical_anchor = BODY_VERTICAL_ANCHOR

    strip_all = _suppress_all_role_prefix(footer_section)
    first = True
    for role, line in _parse_marked_lines(marked_text):
        if role == "direction":
            continue
        _append_projection_dialogue_paragraph(
            tf,
            role,
            line,
            first=first,
            strip_all=strip_all,
        )
        first = False

    _add_community_footer(slide, footer_section, theme)


def _render_marked_slide(
    prs: Presentation,
    footer_section: str,
    marked_text: str,
    theme: SlideTheme,
    *,
    title: Optional[str] = None,
    title_pt: float = _SECTION_TITLE_PT_LARGE,
) -> None:
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _apply_slide_branding(slide, theme)
    if title:
        _add_section_title(slide, title, title_pt)
    lx, top, w = MARGIN_SIDE, _content_top(), SLIDE_WIDTH - 2 * MARGIN_SIDE
    body_h = SLIDE_HEIGHT - top - CONTENT_BOTTOM_GAP

    box = slide.shapes.add_textbox(lx, top, w, body_h)
    tf = box.text_frame
    _prep_body_tf(tf)
    first = True
    strip_all = _suppress_all_role_prefix(footer_section)
    rite_slide = _is_prayer_rite_slide(footer_section)
    for role, line in _parse_marked_lines(marked_text):
        if role == "direction":
            continue
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        if role == "priest":
            p.text = _rite_display_line(role, line, strip_all=strip_all)
            _style_para(p, size_pt=_SLIDE_TEXT_PT, color=theme.emphasis, bold=True)
            p.space_before = Pt(4)
        elif role == "all":
            p.text = _rite_display_line(role, line, strip_all=strip_all)
            _style_para(p, size_pt=_SLIDE_TEXT_PT, color=theme.primary, bold=True)
            p.space_before = Pt(4)
        elif role == "hymn":
            p.text = line
            _style_para(p, size_pt=_SLIDE_TEXT_PT, color=theme.primary, bold=True)
        else:
            p.text = line
            _style_para(p, size_pt=_SLIDE_TEXT_PT, color=theme.primary, bold=False)
        p.alignment = PP_ALIGN.CENTER
        p.space_after = Pt(8 if rite_slide else 5)

    _add_community_footer(slide, footer_section, theme)


def _add_marked_slide(
    prs: Presentation,
    footer_section: str,
    marked_text: str,
    theme: SlideTheme,
    *,
    title: Optional[str] = None,
    title_pt: float = _SECTION_TITLE_PT_LARGE,
) -> None:
    marked_text = _strip_marked_rubrics(marked_text)
    if not _marked_has_projectable_content(marked_text):
        return
    if _is_projection_dialogue_slide(footer_section):
        _render_projection_dialogue_slide(prs, footer_section, marked_text, theme)
        return
    if _is_prayer_rite_slide(footer_section):
        chunks = _chunk_marked_rite_by_fit(marked_text, footer_section)
        total = len(chunks)
        for i, ch in enumerate(chunks):
            foot = footer_section if total == 1 else f"{footer_section} ({i + 1}/{total})"
            _render_marked_slide(prs, foot, ch, theme, title=title, title_pt=title_pt)
        return
    _render_marked_slide(prs, footer_section, marked_text, theme, title=title, title_pt=title_pt)


def _chunk_marked_body(marked: str, limit: int = _MAX_MARKED_BODY) -> List[str]:
    if len(marked) <= limit:
        return [marked]
    parts, buf, n = [], [], 0
    for line in marked.split("\n"):
        line_len = len(line) + 1
        if n + line_len > limit and buf:
            parts.append("\n".join(buf))
            buf, n = [line], line_len
        else:
            buf.append(line)
            n += line_len
    if buf:
        parts.append("\n".join(buf))
    return parts if parts else [marked[:limit]]


def _add_marked_chunked(prs: Presentation, footer: str, marked: str, theme: SlideTheme) -> None:
    marked = _strip_marked_rubrics(marked)
    if not _marked_has_projectable_content(marked):
        return
    if _is_prayer_rite_slide(footer):
        chunks = _chunk_marked_rite_by_fit(marked, footer)
    else:
        chunks = _chunk_marked_body(marked)
    for i, ch in enumerate(chunks):
        foot = footer if len(chunks) == 1 else f"{footer} ({i + 1}/{len(chunks)})"
        _add_marked_slide(prs, foot, ch, theme)


def _is_wide_char(ch: str) -> bool:
    """True for CJK / fullwidth glyphs that occupy roughly double Latin width."""
    o = ord(ch)
    return (
        0x1100 <= o <= 0x115F  # Hangul Jamo
        or 0x2E80 <= o <= 0xA4CF  # CJK radicals .. Yi
        or 0xAC00 <= o <= 0xD7A3  # Hangul syllables
        or 0xF900 <= o <= 0xFAFF  # CJK compatibility ideographs
        or 0xFF00 <= o <= 0xFF60  # fullwidth forms
    )


def _rite_text_width_units(text: str) -> float:
    return float(sum(2 if _is_wide_char(c) else 1 for c in text))


def _fit_rite_font_pt(
    items: List[Tuple[str, str]],
    *,
    strip_all: bool,
    body_h: float,
    max_pt: float = _SLIDE_TEXT_PT,
    min_pt: float = 20.0,
) -> float:
    """Largest font (<= rite default) that fits all lines on one slide.

    Width model: a glyph advances ~0.55 em on average; CJK glyphs count as
    two width units (see ``_rite_text_width_units``). Wide-format slides are
    20in across, so this avoids over-shrinking text into a narrow column.
    """
    usable_w_in = _length_to_inches(SLIDE_WIDTH - 2 * MARGIN_SIDE) * 0.96
    for font_pt in range(int(max_pt), int(min_pt) - 1, -1):
        line_h = _rite_line_height_inches(font_pt)
        spacing = (font_pt * 0.14 + 4) / 72.0
        em_in = font_pt / 72.0
        cpl = max(1.0, usable_w_in / (em_in * 0.55))
        total = 0.0
        for role, line in items:
            text = _rite_display_line(role, line, strip_all=strip_all)
            wrapped = max(1, math.ceil(_rite_text_width_units(text) / cpl))
            total += wrapped * line_h + spacing
        if total <= body_h:
            return float(font_pt)
    return float(min_pt)


_OUR_FATHER_TITLES = {
    "english": "Our Father",
    "tagalog": "Ama Namin",
    "visaya": "Amahan Namo",
    "malay": "Bapa Kami",
    "korean": "주님의 기도",
}


def _add_our_father_slide(
    prs: Presentation,
    footer: str,
    marked: str,
    theme: SlideTheme,
    *,
    title: Optional[str] = None,
) -> None:
    """Render the complete Our Father on a single slide, auto-fitting the font."""
    marked = _strip_marked_rubrics(marked)
    if not _marked_has_projectable_content(marked):
        return
    items = [(r, ln) for r, ln in _parse_marked_lines(marked) if r != "direction"]
    if not items:
        return

    strip_all = _suppress_all_role_prefix(footer)
    body_h = _marked_body_height_inches()
    font_pt = _fit_rite_font_pt(items, strip_all=strip_all, body_h=body_h)

    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _apply_slide_branding(slide, theme)
    if title:
        _add_section_title(slide, title, _SECTION_TITLE_PT_SMALL)
    lx, top, w = MARGIN_SIDE, _content_top(), SLIDE_WIDTH - 2 * MARGIN_SIDE
    box_h = SLIDE_HEIGHT - top - CONTENT_BOTTOM_GAP

    box = slide.shapes.add_textbox(lx, top, w, box_h)
    tf = box.text_frame
    _prep_tf(tf)
    tf.clear()
    tf.vertical_anchor = BODY_VERTICAL_ANCHOR

    space_after = Pt(max(2.0, font_pt * 0.14))
    first = True
    for role, line in items:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        if role == "priest":
            p.text = _rite_display_line(role, line, strip_all=strip_all)
            _style_para(p, size_pt=font_pt, color=theme.emphasis, bold=True)
            p.space_before = Pt(4)
        elif role == "all":
            p.text = _rite_display_line(role, line, strip_all=strip_all)
            _style_para(p, size_pt=font_pt, color=theme.primary, bold=True)
            p.space_before = Pt(4)
        elif role == "hymn":
            p.text = line
            _style_para(p, size_pt=font_pt, color=theme.primary, bold=True)
        else:
            p.text = line
            _style_para(p, size_pt=font_pt, color=theme.primary, bold=False)
        p.alignment = PP_ALIGN.CENTER
        p.space_after = space_after

    _add_community_footer(slide, footer, theme)


# Mass divider poster (GFCC layout — rounded panels, season-themed palette)
_DIVIDER_FONT = "Arial"
_DIVIDER_CORNER_ADJ = 0.1667  # matches reference freeform corner radius (~16.67% of height)
_DIVIDER_PANEL_ALPHA = 44706  # ~44.7% opaque (reference right panel)
_DIVIDER_BAR_ALPHA = 60784  # ~60.8% opaque (reference bottom bar)
_DIVIDER_LINE_W = 14299  # reference outline weight (EMU)
_DIVIDER_STYLE_IDS = frozenset(DIVIDER_TEMPLATE_IDS)
_DIVIDER_STYLE_DEFAULT = DIVIDER_TEMPLATE_DEFAULT
_DIVIDER2_PLATE_FILENAME = "divider2_plate.png"


def _resolve_divider_style(
    selection: Optional[str],
    *,
    gospel_quote: str = "",
    mass_title: str = "",
) -> str:
    return resolve_divider_template_id(
        selection, gospel_quote=gospel_quote, sunday_title=mass_title
    )


def _apply_divider_artwork(
    slide,
    prs: Presentation,
    theme: SlideTheme,
    *,
    background_image_path: Optional[Path] = None,
    static_plate: Optional[Path] = None,
    ai_poster_transparency_pct: float = 0.0,
) -> str:
    """Place AI artwork, static plate, or theme fill. Returns surface kind."""
    bg = Path(background_image_path).resolve() if background_image_path else None
    if bg is not None and bg.is_file():
        pic = slide.shapes.add_picture(
            str(bg),
            left=0,
            top=0,
            width=prs.slide_width,
            height=prs.slide_height,
        )
        alpha_mod = _ai_poster_alpha_mod_from_pct(ai_poster_transparency_pct)
        if alpha_mod is not None:
            _set_picture_alpha_mod_fix(pic, alpha_mod)
        return "photo"
    plate = Path(static_plate).resolve() if static_plate else None
    # Stone & Light plate is Theme 1 only; Midnight/Paper still use season fill.
    if plate is not None and plate.is_file() and not theme.mono_surfaces:
        slide.shapes.add_picture(
            str(plate),
            left=0,
            top=0,
            width=prs.slide_width,
            height=prs.slide_height,
        )
        return "plate"
    pal = _divider_palette(theme)
    # Mass Divider fill always follows liturgical season — never deck Midnight/Paper.
    _set_divider_gradient_bg(slide, pal.grad_start, pal.grad_end)
    return "gradient"


def _divider2_plate_path() -> Optional[Path]:
    path = _PROJECT_ROOT / "data" / "reference" / "dividers" / _DIVIDER2_PLATE_FILENAME
    return path.resolve() if path.is_file() else None


@dataclass(frozen=True)
class _DividerPalette:
    grad_start: RGBColor
    grad_end: RGBColor
    panel_fill: RGBColor
    panel_border: RGBColor
    bar_fill: RGBColor
    bar_border: RGBColor
    label: RGBColor
    primary: RGBColor
    quote: RGBColor
    gospel_label: RGBColor


def _rgb_channels(color: RGBColor) -> tuple[int, int, int]:
    return int(color[0]), int(color[1]), int(color[2])


def _rgb_from_channels(r: int, g: int, b: int) -> RGBColor:
    return RGBColor(_clamp_byte(r), _clamp_byte(g), _clamp_byte(b))


def _mix_rgb(a: RGBColor, b: RGBColor, t: float) -> RGBColor:
    ar, ag, ab = _rgb_channels(a)
    br, bg, bb = _rgb_channels(b)
    t = max(0.0, min(1.0, t))
    return _rgb_from_channels(
        ar + (br - ar) * t,
        ag + (bg - ag) * t,
        ab + (bb - ab) * t,
    )


def _divider_palette(theme: SlideTheme) -> _DividerPalette:
    """Season-derived colors for Mass Divider cards.

    Always reads ``divider_*`` (liturgical season). Deck Midnight/Paper themes
    do not supply divider fills — those roles are season-tinted for every theme.
    """
    bg = theme.divider_bg
    black = RGBColor(8, 8, 10)
    white = RGBColor(255, 255, 255)
    grad_start = _mix_rgb(bg, black, 0.82)
    grad_end = _mix_rgb(bg, white, 0.28)
    panel_fill = bg
    panel_border = _mix_rgb(bg, white, 0.34)
    bar_fill = _mix_rgb(bg, black, 0.42)
    bar_border = bar_fill
    label = _mix_rgb(theme.divider_emphasis, white, 0.42)
    quote = _mix_rgb(theme.divider_primary, theme.divider_muted, 0.18)
    gospel_label = _mix_rgb(theme.divider_emphasis, white, 0.12)
    return _DividerPalette(
        grad_start=grad_start,
        grad_end=grad_end,
        panel_fill=panel_fill,
        panel_border=panel_border,
        bar_fill=bar_fill,
        bar_border=bar_border,
        label=label,
        primary=theme.divider_primary,
        quote=quote,
        gospel_label=gospel_label,
    )


def _apply_solid_fill_alpha(shape, rgb: RGBColor, alpha_val: int) -> None:
    shape.fill.solid()
    shape.fill.fore_color.rgb = rgb
    sp_pr = shape._element.spPr
    solid = sp_pr.find(qn("a:solidFill"))
    if solid is None:
        return
    srgb = solid.find(qn("a:srgbClr"))
    if srgb is None:
        return
    for old in srgb.findall(qn("a:alpha")):
        srgb.remove(old)
    alpha = etree.SubElement(srgb, qn("a:alpha"))
    alpha.set("val", str(alpha_val))


def _apply_line_alpha(shape, rgb: RGBColor, alpha_val: int, *, width_emu: int = _DIVIDER_LINE_W) -> None:
    sp_pr = shape._element.spPr
    ln = sp_pr.find(qn("a:ln"))
    if ln is None:
        ln = etree.SubElement(sp_pr, qn("a:ln"))
    ln.set("w", str(width_emu))
    ln.set("cap", "sq")
    for child in list(ln):
        ln.remove(child)
    solid_fill = etree.SubElement(ln, qn("a:solidFill"))
    r, g, b = _rgb_channels(rgb)
    srgb = etree.SubElement(solid_fill, qn("a:srgbClr"))
    srgb.set("val", f"{r:02X}{g:02X}{b:02X}")
    alpha = etree.SubElement(srgb, qn("a:alpha"))
    alpha.set("val", str(alpha_val))


def _apply_no_line(shape) -> None:
    sp_pr = shape._element.spPr
    ln = sp_pr.find(qn("a:ln"))
    if ln is None:
        ln = etree.SubElement(sp_pr, qn("a:ln"))
    for child in list(ln):
        ln.remove(child)
    etree.SubElement(ln, qn("a:noFill"))


# AI Mass-divider poster: alphaModFix 100000 = opaque; 90000 ≈ 10% transparent.
_DIVIDER_AI_POSTER_ALPHA_MOD = 90000


def _ai_poster_alpha_mod_from_pct(transparency_pct: float) -> Optional[int]:
    """Map UI 0–10% transparency to OOXML alphaModFix amt, or None when opaque."""
    try:
        pct = float(transparency_pct)
    except (TypeError, ValueError):
        pct = 0.0
    pct = max(0.0, min(10.0, pct))
    if pct <= 0.0:
        return None
    return int(round(100000 - pct * 1000))


def _set_picture_alpha_mod_fix(picture, amt: int = _DIVIDER_AI_POSTER_ALPHA_MOD) -> None:
    """Set ``a:alphaModFix`` on a picture blip (100000 = opaque)."""
    blip_fill = picture._element.find(qn("p:blipFill"))
    if blip_fill is None:
        return
    blip = blip_fill.find(qn("a:blip"))
    if blip is None:
        return
    for old_el in blip.findall(qn("a:alphaModFix")):
        blip.remove(old_el)
    fix = etree.SubElement(blip, qn("a:alphaModFix"))
    fix.set("amt", str(int(amt)))


def _divider_add_rounded_panel(
    slide,
    left,
    top,
    width,
    height,
    *,
    fill_rgb: RGBColor,
    border_rgb: RGBColor,
    alpha_val: int,
    no_line: bool = False,
    corner_adj: float | None = None,
) -> None:
    shp = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, width, height)
    shp.adjustments[0] = _DIVIDER_CORNER_ADJ if corner_adj is None else float(corner_adj)
    _apply_solid_fill_alpha(shp, fill_rgb, alpha_val)
    if no_line:
        _apply_no_line(shp)
    else:
        _apply_line_alpha(shp, border_rgb, alpha_val)


def _set_divider_gradient_bg(slide, start: RGBColor, end: RGBColor) -> None:
    fill = slide.background.fill
    fill.gradient()
    fill.gradient_angle = 0.0
    stops = fill.gradient_stops
    stops[0].color.rgb = start
    stops[1].color.rgb = end


def _divider_date_display(date: str) -> str:
    raw = (date or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y"):
        try:
            d = _dt.datetime.strptime(raw, fmt).date()
            return f"{d.day} {d.strftime('%B').upper()} {d.year}"
        except ValueError:
            continue
    return raw.upper()


def _divider_year_word() -> str:
    return _section_title("year_word") or "YEAR"


def _divider_year_date_line(lectionary_cycle: str, date: str) -> str:
    cycle = (lectionary_cycle or "—").strip().upper()
    date_line = _divider_date_display(date)
    word = _divider_year_word()
    if date_line:
        return f"{word} {cycle} · {date_line}"
    return f"{word} {cycle}"


def _divider2_date_display(date: str) -> str:
    """Compact date for Divider 2: ``AUG 2, 2026``."""
    raw = (date or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y"):
        try:
            d = _dt.datetime.strptime(raw, fmt).date()
            return f"{d.strftime('%b').upper()} {d.day}, {d.year}"
        except ValueError:
            continue
    return raw.upper()


def _divider2_year_date_line(lectionary_cycle: str, date: str) -> str:
    cycle = (lectionary_cycle or "—").strip().upper()
    date_line = _divider2_date_display(date)
    word = _divider_year_word()
    if date_line:
        return f"{word} {cycle} | {date_line}"
    return f"{word} {cycle}"


def _divider_gospel_heading(gospel_reference: str) -> str:
    ref = (gospel_reference or "").strip() or "—"
    ref = ref.replace("–", "–").replace("-", "–")
    return f"GOSPEL ({ref.upper()})"


def _divider2_gospel_citation(gospel_reference: str) -> str:
    """Verse citation for Divider 2 (inside the quote panel), e.g. ``JOHN 8:12``."""
    ref = (gospel_reference or "").strip() or "—"
    ref = re.sub(r"(?i)^gospel\s*[:(]?\s*", "", ref).strip().rstrip(")")
    ref = ref.replace("–", "–").replace("-", "–")
    return (ref or "—").upper()


def _divider3_date_display(date: str) -> str:
    """Full-month date for Divider 3: ``AUGUST 16, 2026`` / ``AGOSTO 16, 2026``."""
    raw = (date or "").strip()
    if not raw:
        return ""
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%d %B %Y"):
        try:
            d = _dt.datetime.strptime(raw, fmt).date()
            months = _LOCAL_MONTHS.get(_mass_lang())
            if months:
                return f"{months[d.month - 1]} {d.day}, {d.year}"
            return f"{d.strftime('%B').upper()} {d.day}, {d.year}"
        except ValueError:
            continue
    return raw.upper()


def _divider3_year_date_line(lectionary_cycle: str, date: str) -> str:
    """Single-line fallback (PNG / legacy). Prefer ``_divider3_year_date_lines``."""
    lines = _divider3_year_date_lines(lectionary_cycle, date)
    return " | ".join(lines)


def _divider3_year_date_lines(lectionary_cycle: str, date: str) -> List[str]:
    """Two-line year/date: ``YEAR A`` / ``SEPTEMBER 20, 2026`` (or ``TAON`` + Tagalog month)."""
    cycle = (lectionary_cycle or "—").strip().upper()
    date_line = _divider3_date_display(date)
    word = _divider_year_word()
    lines = [f"{word} {cycle}"]
    if date_line:
        lines.append(date_line)
    return lines


def _divider3_title_lines(mass_title: str, season: str) -> List[str]:
    """Two-line Sunday title.

    English: ``25th Sunday`` / ``in Ordinary Time``.
    Tagalog: ``Ika-27 Linggo sa`` / ``Karaniwang Panahon``.
    """
    title = sunday_title_display(mass_title, season)
    if _mass_lang() == "tagalog":
        # Keep ``sa`` on the first line (TagalogMassDivider.pptx).
        m = re.match(r"^(.*?\ssa)\s+(.+)$", title, flags=re.IGNORECASE)
        if m and m.group(1).strip() and m.group(2).strip():
            return [m.group(1).strip(), m.group(2).strip()]
        return [title] if title else []
    m = re.match(r"^(.*?)\s+(in\s+.+)$", title, flags=re.IGNORECASE)
    if m and m.group(1).strip() and m.group(2).strip():
        return [m.group(1).strip(), m.group(2).strip()]
    return [title] if title else []


def _divider3_gospel_citation_lines(gospel_reference: str) -> List[str]:
    """Two-line citation: ``GOSPEL`` then ``(MATTHEW 21:28–32)``."""
    cite = _divider2_gospel_citation(gospel_reference)
    return ["GOSPEL", f"({cite})"]


def _apply_divider_run_glow_shadow(
    run,
    *,
    glow_rad: int,
    glow_alpha: int,
    shadow_alpha: int = 40000,
) -> None:
    """Match NewAiPosterFormat.pptx glow + soft outer shadow on verse/gospel runs."""
    r_pr = run._r.get_or_add_rPr()
    for old in r_pr.findall(qn("a:effectLst")):
        r_pr.remove(old)
    effect_lst = etree.SubElement(r_pr, qn("a:effectLst"))
    glow = etree.SubElement(effect_lst, qn("a:glow"))
    glow.set("rad", str(int(glow_rad)))
    scheme = etree.SubElement(glow, qn("a:schemeClr"))
    scheme.set("val", "tx1")
    g_alpha = etree.SubElement(scheme, qn("a:alpha"))
    g_alpha.set("val", str(int(glow_alpha)))
    outer = etree.SubElement(effect_lst, qn("a:outerShdw"))
    outer.set("blurRad", "50800")
    outer.set("dist", "38100")
    outer.set("dir", "2700000")
    outer.set("algn", "tl")
    outer.set("rotWithShape", "0")
    prst = etree.SubElement(outer, qn("a:prstClr"))
    prst.set("val", "black")
    s_alpha = etree.SubElement(prst, qn("a:alpha"))
    s_alpha.set("val", str(int(shadow_alpha)))


def _divider_quote_lines(quote: str) -> List[str]:
    q = (quote or "").strip()
    if not q:
        return []
    if q[0] not in "\"“‘":
        q = f"\u201c{q}"
    if q[-1] not in "\"”’":
        q = f"{q}\u201d"
    parts = re.split(r"(?<=[;.])\s+", q)
    return [p.strip() for p in parts if p.strip()]


def _divider_est_lines(text: str, width_in: float, pt: float) -> int:
    plain = (text or "").strip()
    if not plain:
        return 0
    # ~0.56×pt average glyph width for Arial (autofit height estimates).
    chars_per_line = max(6, int(width_in * 72 / max(pt * 0.56, 1)))
    return max(1, math.ceil(len(plain) / chars_per_line))


def _divider_estimate_autofit_height_in(
    lines: List[Tuple[str, dict]],
    *,
    width_in: float,
    margin_top_in: float = 0.08,
    margin_bottom_in: float = 0.08,
) -> float:
    """Estimate content height so baked ``xfrm`` matches Resize-shape-to-fit-text.

    PowerPoint keeps the stored shape height on open even when ``a:spAutoFit`` is
    set — it only recalculates after an in-app edit. We write the fitted height.
    """
    usable_w = max(0.5, width_in - 0.24)  # match _prep_tf side margins
    total = margin_top_in + margin_bottom_in
    for text, style in lines:
        plain = (text or "").strip()
        if not plain:
            continue
        pt = float(style.get("size_pt") or _SLIDE_TEXT_PT)
        spacing = float(style.get("line_spacing") or 1.08)
        n_lines = _divider_est_lines(plain, usable_w, pt)
        total += n_lines * (pt * spacing / 72.0)
        space_after = style.get("space_after")
        if space_after:
            try:
                total += float(space_after) / 72.0
            except (TypeError, ValueError):
                pass
    return total


def _divider_apply_sp_autofit(tf) -> None:
    """Force ``a:spAutoFit`` (Resize shape to fit text), clearing other autofit modes."""
    body_pr = tf._txBody.bodyPr
    for tag in ("a:noAutofit", "a:normAutofit", "a:spAutoFit"):
        for old in body_pr.findall(qn(tag)):
            body_pr.remove(old)
    etree.SubElement(body_pr, qn("a:spAutoFit"))
    try:
        tf.auto_size = MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT
    except (AttributeError, ValueError, TypeError):
        pass


def _divider_fit_font_pt(
    chunks: List[str],
    *,
    width_in: float,
    height_in: float,
    max_pt: float,
    min_pt: float,
) -> float:
    lines = [c for c in chunks if (c or "").strip()]
    if not lines:
        return max_pt
    pt = max_pt
    while pt > min_pt:
        total_lines = sum(_divider_est_lines(line, width_in, pt) for line in lines)
        line_h = (pt * 1.14) / 72.0
        if total_lines * line_h <= height_in * 0.92:
            break
        pt -= 1
    return max(min_pt, pt)


def _divider_fit_single_line_pt(
    text: str,
    *,
    width_in: float,
    max_pt: float,
    min_pt: float,
) -> float:
    """Largest point size at which ``text`` fits on a single line within ``width_in``."""
    plain = (text or "").strip()
    if not plain:
        return max_pt
    pt = max_pt
    while pt > min_pt and _divider_est_lines(plain, width_in, pt) > 1:
        pt -= 1
    return max(min_pt, pt)


def _divider_add_textbox(
    slide,
    *,
    left,
    top,
    width,
    height,
    lines: List[Tuple[str, dict]],
    anchor_middle: bool = False,
    anchor_top: bool = False,
    no_wrap: bool = False,
    fill_rgb: Optional[RGBColor] = None,
    fill_alpha: Optional[int] = None,
    resize_shape_to_fit_text: bool = False,
) -> None:
    """Add a textbox; each item is (text, style kwargs for _style_para).

    ``resize_shape_to_fit_text`` writes OOXML ``a:spAutoFit`` and shrinks the
    shape height to the estimated text size. PowerPoint does not recalc ``xfrm``
    from ``spAutoFit`` alone when opening a generated file.
    """
    if not any((t or "").strip() for t, _ in lines):
        return
    box = slide.shapes.add_textbox(left, top, width, height)
    if fill_rgb is not None and fill_alpha is not None:
        _apply_solid_fill_alpha(box, fill_rgb, int(fill_alpha))
        _apply_no_line(box)
    tf = box.text_frame
    _prep_tf(tf)
    tf.clear()
    if no_wrap:
        tf.word_wrap = False
    if anchor_top:
        tf.vertical_anchor = MSO_ANCHOR.TOP
    elif anchor_middle:
        tf.vertical_anchor = BODY_VERTICAL_ANCHOR
    first = True
    for text, style in lines:
        if not (text or "").strip():
            continue
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.text = text.strip()
        _style_para(
            p,
            size_pt=style.get("size_pt", _SLIDE_TEXT_PT),
            color=style.get("color", RGBColor(255, 255, 255)),
            bold=style.get("bold", False),
            italic=style.get("italic", False),
            font_name=style.get("font_name", _DIVIDER_FONT),
        )
        p.alignment = style.get("align", PP_ALIGN.CENTER)
        p.line_spacing = style.get("line_spacing", 1.08)
        if style.get("space_after"):
            p.space_after = Pt(style["space_after"])
        effect = str(style.get("effect") or "").strip().lower()
        if effect in {"quote", "gospel"}:
            glow_rad = int(style.get("glow_rad") or (101600 if effect == "quote" else 254000))
            glow_alpha = int(style.get("glow_alpha") or (16507 if effect == "quote" else 40000))
            for run in p.runs:
                _apply_divider_run_glow_shadow(
                    run, glow_rad=glow_rad, glow_alpha=glow_alpha
                )
    if resize_shape_to_fit_text:
        try:
            width_in = float(width.inches) if hasattr(width, "inches") else float(width)
        except (TypeError, ValueError):
            width_in = 5.0
        try:
            max_h_in = float(height.inches) if hasattr(height, "inches") else float(height)
        except (TypeError, ValueError):
            max_h_in = 3.0
        fitted = _divider_estimate_autofit_height_in(lines, width_in=width_in)
        # Pad so descenders/glow aren't clipped; never exceed the caller ceiling.
        fitted = min(max_h_in, max(0.35, fitted + 0.06))
        box.height = Inches(fitted)
        _divider_apply_sp_autofit(tf)


def _render_default_divider_cover(
    slide,
    *,
    celebrant: str,
    co_celebrant: str = "",
    date: str,
    mass_title: str,
    season: str,
    lectionary_cycle: str,
    gospel_reference: str,
    gospel_quote: str,
    quote_max_chars: int,
    theme: SlideTheme,
    prs: Presentation,
    background_image_path: Optional[Path] = None,
    ai_poster_transparency_pct: float = 0.0,
) -> None:
    pal = _divider_palette(theme)
    surface = _apply_divider_artwork(
        slide,
        prs,
        theme,
        background_image_path=background_image_path,
        ai_poster_transparency_pct=ai_poster_transparency_pct,
    )
    if surface in {"photo", "plate"}:
        quote_color = _D2_INK_QUOTE
        label_color = _D2_INK_LABEL
        primary_color = _D2_INK_PRIMARY
        gospel_color = _D2_INK_LABEL
        co_label_color = _D2_INK_CO_LABEL
        co_name_color = _D2_INK_CO_NAME
    else:
        quote_color = pal.quote
        label_color = pal.label
        primary_color = pal.primary
        gospel_color = pal.gospel_label
        co_label_color = label_color
        co_name_color = primary_color

    _divider_add_rounded_panel(
        slide,
        Inches(7.498),
        Inches(1.388),
        Inches(11.968),
        Inches(6.702),
        fill_rgb=pal.panel_fill,
        border_rgb=pal.panel_border,
        alpha_val=_DIVIDER_PANEL_ALPHA,
    )
    _divider_add_rounded_panel(
        slide,
        Inches(0.985),
        Inches(9.299),
        Inches(18.03),
        Inches(1.217),
        fill_rgb=pal.bar_fill,
        border_rgb=pal.bar_border,
        alpha_val=_DIVIDER_BAR_ALPHA,
    )

    celebrant_name = (celebrant or "").strip() or "—"
    celebrant_pt = _divider_fit_single_line_pt(
        celebrant_name,
        width_in=7.206,
        max_pt=61,
        min_pt=20,
    )
    _divider_add_textbox(
        slide,
        left=Inches(1.405),
        top=Inches(2.614),
        width=Inches(4.604),
        height=Inches(0.698),
        lines=[("MASS CELEBRANT:", {"size_pt": 37, "color": label_color, "bold": True})],
        anchor_middle=True,
    )
    _divider_add_textbox(
        slide,
        left=Inches(0.292),
        top=Inches(3.339),
        width=Inches(7.206),
        height=Inches(1.156),
        lines=[(celebrant_name, {"size_pt": celebrant_pt, "color": primary_color, "bold": True})],
        anchor_middle=True,
        no_wrap=True,
    )

    year_date_line = _divider_year_date_line(lectionary_cycle, date)
    year_date_pt = _divider_fit_font_pt(
        [year_date_line],
        width_in=7.206,
        height_in=0.95,
        max_pt=49,
        min_pt=28,
    )
    _divider_add_textbox(
        slide,
        left=Inches(0.292),
        top=Inches(4.844),
        width=Inches(7.206),
        height=Inches(0.95),
        lines=[
            (
                year_date_line,
                {"size_pt": year_date_pt, "color": primary_color, "bold": True, "italic": True},
            )
        ],
        anchor_middle=True,
    )

    # Optional co-celebrant block (template TextBox 9 + 10). Only rendered when a
    # co-celebrant name is supplied; otherwise the placeholder is omitted entirely.
    co_name = (co_celebrant or "").strip()
    if co_name:
        _divider_add_textbox(
            slide,
            left=Inches(1.405),
            top=Inches(6.208),
            width=Inches(4.604),
            height=Inches(0.698),
            lines=[("CO-CELEBRANT:", {"size_pt": 37, "color": co_label_color, "bold": True})],
            anchor_middle=True,
        )
        co_pt = _divider_fit_single_line_pt(
            co_name,
            width_in=7.206,
            max_pt=52,
            min_pt=20,
        )
        _divider_add_textbox(
            slide,
            left=Inches(0.104),
            top=Inches(6.966),
            width=Inches(7.206),
            height=Inches(1.156),
            lines=[(co_name, {"size_pt": co_pt, "color": co_name_color, "bold": True})],
            anchor_middle=True,
            no_wrap=True,
        )

    g_line = (gospel_quote or "").strip()
    if quote_max_chars and len(g_line) > quote_max_chars:
        g_line = g_line[: quote_max_chars - 1].rstrip() + "\u2026"
    quote_parts = _divider_quote_lines(g_line)
    quote_w_in = 11.784
    quote_h_in = 2.649
    quote_pt = _divider_fit_font_pt(
        quote_parts or [g_line],
        width_in=quote_w_in,
        height_in=quote_h_in,
        max_pt=39,
        min_pt=22,
    )
    quote_style = {"size_pt": quote_pt, "color": quote_color, "bold": False}
    _divider_add_textbox(
        slide,
        left=Inches(7.546),
        top=Inches(2.614),
        width=Inches(quote_w_in),
        height=Inches(quote_h_in),
        lines=[(part, quote_style) for part in (quote_parts or ([g_line] if g_line else []))],
        anchor_middle=True,
    )

    g_heading = _divider_gospel_heading(gospel_reference)
    g_head_pt = _divider_fit_font_pt(
        [g_heading],
        width_in=6.364,
        height_in=0.771,
        max_pt=41,
        min_pt=24,
    )
    _divider_add_textbox(
        slide,
        left=Inches(10.256),
        top=Inches(6.345),
        width=Inches(6.364),
        height=Inches(0.771),
        lines=[(g_heading, {"size_pt": g_head_pt, "color": gospel_color, "bold": True})],
        anchor_middle=True,
    )

    bottom_title = sunday_title_display(mass_title, season)
    bottom_pt = _divider_fit_font_pt(
        [bottom_title],
        width_in=13.52,
        height_in=1.271,
        max_pt=68,
        min_pt=32,
    )
    _divider_add_textbox(
        slide,
        left=Inches(3.495),
        top=Inches(9.199),
        width=Inches(13.52),
        height=Inches(1.271),
        lines=[(bottom_title, {"size_pt": bottom_pt, "color": primary_color, "bold": True})],
        anchor_middle=True,
    )


# Divider 2 text geometry — truth source: polished 13.333×7.5 plate layout
# scaled ×1.5 onto the Verbum 20×11.25 canvas (divider2 repolish.pptx).
_D2_QUOTE_L, _D2_QUOTE_T = 1.924, 1.936
_D2_QUOTE_W, _D2_QUOTE_H = 8.714, 4.05
_D2_CITE_T, _D2_CITE_H = 6.10, 0.72
_D2_LABEL_L, _D2_LABEL_T = 13.0725, 1.6547
_D2_LABEL_W, _D2_LABEL_H = 5.575, 0.653
_D2_NAME_L, _D2_NAME_T = 12.252, 2.093
_D2_NAME_W, _D2_NAME_H = 7.216, 1.868
_D2_YEAR_L, _D2_YEAR_T = 11.6262, 4.558
_D2_YEAR_W, _D2_YEAR_H = 8.4677, 0.984
_D2_CO_LABEL_L, _D2_CO_LABEL_T = 13.227, 6.10
_D2_CO_LABEL_W, _D2_CO_LABEL_H = 5.575, 0.45
_D2_CO_NAME_L, _D2_CO_NAME_T = 12.252, 6.55
_D2_CO_NAME_W, _D2_CO_NAME_H = 7.216, 0.90
_D2_TITLE_L, _D2_TITLE_T = 0.136, 9.248
_D2_TITLE_W, _D2_TITLE_H = 19.728, 1.713
# Plate ink from the polished PPTX (srgbClr on defRPr).
_D2_INK_QUOTE = RGBColor(0xEF, 0xED, 0xEC)
_D2_INK_LABEL = RGBColor(0xFF, 0xEA, 0xBF)
_D2_INK_PRIMARY = RGBColor(0xFA, 0xF8, 0xF4)
_D2_INK_CO_LABEL = RGBColor(0xEB, 0xCE, 0x9F)
_D2_INK_CO_NAME = RGBColor(0xF5, 0xF5, 0xF5)


def _render_divider2_cover(
    slide,
    *,
    celebrant: str,
    co_celebrant: str = "",
    date: str,
    mass_title: str,
    season: str,
    lectionary_cycle: str,
    gospel_reference: str,
    gospel_quote: str,
    quote_max_chars: int,
    theme: SlideTheme,
    prs: Presentation,
    background_image_path: Optional[Path] = None,
    ai_poster_transparency_pct: float = 0.0,
) -> None:
    """Quote-forward Mass divider.

    Theme 1 uses the Stone & Light photographic plate. Themes 2–3 keep the same
    text layout on a liturgical-season gradient (never Midnight/Paper fill).
    AI artwork, when present, replaces the plate without moving any text boxes.
    """
    pal = _divider_palette(theme)
    surface = _apply_divider_artwork(
        slide,
        prs,
        theme,
        background_image_path=background_image_path,
        static_plate=_divider2_plate_path(),
        ai_poster_transparency_pct=ai_poster_transparency_pct,
    )
    if surface in {"photo", "plate"}:
        quote_color = _D2_INK_QUOTE
        label_color = _D2_INK_LABEL
        primary_color = _D2_INK_PRIMARY
        gospel_color = _D2_INK_LABEL
        co_label_color = _D2_INK_CO_LABEL
        co_name_color = _D2_INK_CO_NAME
    else:
        quote_color = pal.quote
        label_color = pal.label
        primary_color = pal.primary
        gospel_color = pal.gospel_label
        co_label_color = label_color
        co_name_color = primary_color

    g_line = (gospel_quote or "").strip()
    if quote_max_chars and len(g_line) > quote_max_chars:
        g_line = g_line[: quote_max_chars - 1].rstrip() + "\u2026"
    quote_parts = _divider_quote_lines(g_line)
    quote_pt = _divider_fit_font_pt(
        quote_parts or [g_line],
        width_in=_D2_QUOTE_W,
        height_in=_D2_QUOTE_H,
        max_pt=62,
        min_pt=28,
    )
    quote_style = {
        "size_pt": quote_pt,
        "color": quote_color,
        "bold": True,
        "italic": True,
        "align": PP_ALIGN.CENTER,
    }
    _divider_add_textbox(
        slide,
        left=Inches(_D2_QUOTE_L),
        top=Inches(_D2_QUOTE_T),
        width=Inches(_D2_QUOTE_W),
        height=Inches(_D2_QUOTE_H),
        lines=[(part, quote_style) for part in (quote_parts or ([g_line] if g_line else []))],
        anchor_middle=True,
    )

    g_citation = _divider2_gospel_citation(gospel_reference)
    g_cite_pt = _divider_fit_font_pt(
        [g_citation],
        width_in=_D2_QUOTE_W,
        height_in=_D2_CITE_H,
        max_pt=28,
        min_pt=18,
    )
    _divider_add_textbox(
        slide,
        left=Inches(_D2_QUOTE_L),
        top=Inches(_D2_CITE_T),
        width=Inches(_D2_QUOTE_W),
        height=Inches(_D2_CITE_H),
        lines=[
            (
                g_citation,
                {
                    "size_pt": g_cite_pt,
                    "color": gospel_color,
                    "bold": True,
                    "align": PP_ALIGN.CENTER,
                },
            )
        ],
        anchor_middle=True,
    )

    celebrant_name = (celebrant or "").strip() or "—"
    co_name = (co_celebrant or "").strip()
    _divider_add_textbox(
        slide,
        left=Inches(_D2_LABEL_L),
        top=Inches(_D2_LABEL_T),
        width=Inches(_D2_LABEL_W),
        height=Inches(_D2_LABEL_H),
        lines=[("MASS CELEBRANT:", {"size_pt": 35, "color": label_color, "bold": True})],
        anchor_middle=True,
    )
    # Primary celebrant box keeps the polished solo-slide geometry whether or not
    # a co-celebrant is present (truth slide 2 still uses the full name box).
    celeb_pt = _divider_fit_single_line_pt(
        celebrant_name, width_in=_D2_NAME_W, max_pt=71, min_pt=28
    )
    _divider_add_textbox(
        slide,
        left=Inches(_D2_NAME_L),
        top=Inches(_D2_NAME_T),
        width=Inches(_D2_NAME_W),
        height=Inches(_D2_NAME_H),
        lines=[(celebrant_name, {"size_pt": celeb_pt, "color": primary_color, "bold": True})],
        anchor_middle=True,
        no_wrap=True,
    )

    year_date_line = _divider2_year_date_line(lectionary_cycle, date)
    year_pt = _divider_fit_font_pt(
        [year_date_line],
        width_in=_D2_YEAR_W,
        height_in=_D2_YEAR_H,
        max_pt=51,
        min_pt=26,
    )
    _divider_add_textbox(
        slide,
        left=Inches(_D2_YEAR_L),
        top=Inches(_D2_YEAR_T),
        width=Inches(_D2_YEAR_W),
        height=Inches(_D2_YEAR_H),
        lines=[
            (
                year_date_line,
                {"size_pt": year_pt, "color": primary_color, "bold": True},
            )
        ],
        anchor_middle=True,
    )

    if co_name:
        # Truth slide 2: co-celebrant sits below the year/date line.
        _divider_add_textbox(
            slide,
            left=Inches(_D2_CO_LABEL_L),
            top=Inches(_D2_CO_LABEL_T),
            width=Inches(_D2_CO_LABEL_W),
            height=Inches(_D2_CO_LABEL_H),
            lines=[("CO-CELEBRANT:", {"size_pt": 28, "color": co_label_color, "bold": True})],
            anchor_middle=True,
        )
        co_pt = _divider_fit_single_line_pt(
            co_name, width_in=_D2_CO_NAME_W, max_pt=52, min_pt=18
        )
        _divider_add_textbox(
            slide,
            left=Inches(_D2_CO_NAME_L),
            top=Inches(_D2_CO_NAME_T),
            width=Inches(_D2_CO_NAME_W),
            height=Inches(_D2_CO_NAME_H),
            lines=[(co_name, {"size_pt": co_pt, "color": co_name_color, "bold": True})],
            anchor_middle=True,
            no_wrap=True,
        )

    bottom_title = sunday_title_display(mass_title, season)
    bottom_pt = _divider_fit_font_pt(
        [bottom_title],
        width_in=_D2_TITLE_W,
        height_in=_D2_TITLE_H,
        max_pt=70,
        min_pt=36,
    )
    _divider_add_textbox(
        slide,
        left=Inches(_D2_TITLE_L),
        top=Inches(_D2_TITLE_T),
        width=Inches(_D2_TITLE_W),
        height=Inches(_D2_TITLE_H),
        lines=[(bottom_title, {"size_pt": bottom_pt, "color": primary_color, "bold": True})],
        anchor_middle=True,
    )


# Divider 3 geometry — truth source: MassDividerUpdate26Sept.pptx (20×11.25).
# Two left rounded panels (kicker + title block); quote + gospel on the right.
# Top kicker panel (covers "HOLY EUCHARISTIC CELEBRATION").
_D3_TOP_PANEL_L, _D3_TOP_PANEL_T = 0.5636, 0.4605
_D3_TOP_PANEL_W, _D3_TOP_PANEL_H = 10.1891, 1.2744
_D3_TOP_PANEL_ALPHA = 38995  # ~39% opaque black
_D3_TOP_PANEL_CORNER_ADJ = 0.12815
# Main title / year / celebrant panel (left-aligned with kicker).
_D3_PANEL_L, _D3_PANEL_T = 0.5636, 2.0417
_D3_PANEL_W, _D3_PANEL_H = 10.1891, 7.6657
_D3_PANEL_ALPHA = 20000  # 20% opaque black
_D3_PANEL_CORNER_ADJ = 0.05159
# Non-AI right panel (MassDividerUpdate26Sept slide2).
_D3_RIGHT_PANEL_L, _D3_RIGHT_PANEL_T = 11.3584, 2.0417
_D3_RIGHT_PANEL_W, _D3_RIGHT_PANEL_H = 8.5455, 7.4182
_D3_RIGHT_PANEL_ALPHA = 30000  # 30% opaque black
_D3_RIGHT_PANEL_CORNER_ADJ = 0.16670
_D3_KICKER_L, _D3_KICKER_T = 0.7151, 0.7157
_D3_KICKER_W, _D3_KICKER_H = 9.8861, 0.8345
_D3_TITLE_L, _D3_TITLE_T = 0.3054, 1.8015
_D3_TITLE_W, _D3_TITLE_H = 10.7055, 3.2565
_D3_YEAR_L, _D3_YEAR_T = 1.4314, 4.7497
_D3_YEAR_W, _D3_YEAR_H = 8.4535, 1.8416
# TagalogMassDivider.pptx — title + year move together (wider/lower title, lower year).
_D3_TL_TITLE_L, _D3_TL_TITLE_T = 0.0381, 2.0085
_D3_TL_TITLE_W, _D3_TL_TITLE_H = 11.2401, 3.2565
_D3_TL_YEAR_L, _D3_TL_YEAR_T = 1.4314, 5.0952
_D3_TL_YEAR_W, _D3_TL_YEAR_H = 8.4535, 1.8416
_D3_TL_TITLE_MAX_PT = 70
_D3_TL_YEAR_MAX_PT = 44
_D3_LABEL_L, _D3_LABEL_T = 2.0551, 6.8596
_D3_LABEL_W, _D3_LABEL_H = 7.2060, 0.7678
_D3_NAME_L, _D3_NAME_T = 1.0763, 7.4732
_D3_NAME_W, _D3_NAME_H = 9.1636, 1.1560
_D3_QUOTE_L, _D3_QUOTE_T = 12.0039, 2.8173
_D3_QUOTE_W, _D3_QUOTE_H = 7.2545, 3.3845
_D3_GOSPEL_L, _D3_GOSPEL_T = 12.4491, 7.4732
_D3_GOSPEL_W, _D3_GOSPEL_H = 6.3640, 1.4000
# AI-poster textbox fills (10% black) — no separate rounded squares behind verse/citation.
_D3_QUOTE_FILL_ALPHA = 10000
_D3_GOSPEL_FILL_ALPHA = 10000
_D3_CO_LABEL_L, _D3_CO_LABEL_T = 1.5835, 8.8415
_D3_CO_LABEL_W, _D3_CO_LABEL_H = 7.206, 0.7678
_D3_CO_NAME_L, _D3_CO_NAME_T = 0.7054, 9.3838
_D3_CO_NAME_W, _D3_CO_NAME_H = 9.1636, 1.156
_D3_KICKER_TEXT = "HOLY EUCHARISTIC CELEBRATION"
_D3_CO_LABEL_TEXT = "CO - CELEBRANT:"
_D3_INK_GOSPEL = RGBColor(0xFF, 0xC0, 0x00)
_D3_PANEL_FILL = RGBColor(0, 0, 0)
_D3_PANEL_PAD_X = 0.35
_D3_PANEL_PAD_TOP = 0.38
_D3_PANEL_PAD_BOTTOM = 0.35
# Gap between quote box bottom and citation top in MassDividerUpdate26Sept (long verse).
_D3_PANEL_QUOTE_GAP = 1.2714
_D3_QUOTE_MIN_PT = 36
_D3_QUOTE_MAX_PT = 39
_D3_CITE_H = 1.40
_D3_TITLE_MAX_PT = 80
_D3_YEAR_MAX_PT = 48
# Glow: AI poster (slide1) gospel rad 254000; non-AI (slide2) gospel rad 63500.
_D3_QUOTE_GLOW_RAD = 101600
_D3_QUOTE_GLOW_ALPHA = 16507
_D3_GOSPEL_GLOW_RAD_PHOTO = 254000
_D3_GOSPEL_GLOW_RAD_PLAIN = 63500
_D3_GOSPEL_GLOW_ALPHA = 40000
_TAGALOG_MONTHS = (
    "ENERO",
    "PEBRERO",
    "MARSO",
    "ABRIL",
    "MAYO",
    "HUNYO",
    "HULYO",
    "AGOSTO",
    "SETYEMBRE",
    "OKTUBRE",
    "NOBYEMBRE",
    "DISYEMBRE",
)
_CEBUANO_MONTHS = (
    "ENERO",
    "PEBRERO",
    "MARSO",
    "ABRIL",
    "MAYO",
    "HUNYO",
    "HULYO",
    "AGOSTO",
    "SEPTYEMBRE",
    "OKTUBRE",
    "NOBYEMBRE",
    "DISYEMBRE",
)
_LOCAL_MONTHS = {
    "tagalog": _TAGALOG_MONTHS,
    "cebuano": _CEBUANO_MONTHS,
}


def _divider3_panel_inner_width() -> float:
    """Quote column width on the right (no panel behind quote/gospel)."""
    return _D3_QUOTE_W


def _divider3_panel_bottom() -> float:
    return _D3_PANEL_T + _D3_PANEL_H


def _divider3_quote_content_height(
    quote_parts: List[str],
    *,
    width_in: float,
    pt: float,
) -> float:
    lines = [p for p in quote_parts if (p or "").strip()]
    if not lines:
        return 0.0
    total_lines = sum(_divider_est_lines(line, width_in, pt) for line in lines)
    line_h = (pt * 1.14) / 72.0
    # Small safety margin — Arial wraps slightly earlier than the estimate.
    return total_lines * line_h * 1.08


def _divider3_panel_quote_layout(
    quote_parts: List[str],
    *,
    fallback_line: str,
) -> tuple[float, float, float, float, float, float, float, float, float, bool]:
    """Gospel quote + citation boxes from MassDividerUpdate26Sept (long-verse).

    Fixed placement leaves ~1.27\" clear between quote bottom and citation top so
    they never overlap. ``spAutoFit`` resizes each shape to its text; font size
    is still fitted within the reserved quote height.
    """
    quote_l, quote_t = _D3_QUOTE_L, _D3_QUOTE_T
    quote_w, quote_h = _D3_QUOTE_W, _D3_QUOTE_H
    cite_l, cite_t = _D3_GOSPEL_L, _D3_GOSPEL_T
    cite_w, cite_h = _D3_GOSPEL_W, _D3_GOSPEL_H

    chunks = quote_parts or ([fallback_line] if fallback_line else [])
    quote_pt = _divider_fit_font_pt(
        chunks,
        width_in=quote_w,
        height_in=quote_h * 0.92,
        max_pt=_D3_QUOTE_MAX_PT,
        min_pt=_D3_QUOTE_MIN_PT,
    )
    quote_pt = max(_D3_QUOTE_MIN_PT, quote_pt)
    return (
        quote_l,
        quote_t,
        quote_w,
        quote_h,
        cite_l,
        cite_t,
        cite_w,
        cite_h,
        quote_pt,
        False,
    )


def _render_divider3_cover(
    slide,
    *,
    celebrant: str,
    co_celebrant: str = "",
    date: str,
    mass_title: str,
    season: str,
    lectionary_cycle: str,
    gospel_reference: str,
    gospel_quote: str,
    quote_max_chars: int,
    theme: SlideTheme,
    prs: Presentation,
    background_image_path: Optional[Path] = None,
    ai_poster_transparency_pct: float = 0.0,
) -> None:
    """Title-left Mass divider (MassDividerUpdate26Sept).

    Two left translucent rounded panels (kicker + title block). On AI poster,
    gospel quote/citation textboxes carry their own 10% fill (no right panel).
    On gradient/plate, a right rounded panel sits behind the verse column.
    """
    pal = _divider_palette(theme)
    surface = _apply_divider_artwork(
        slide,
        prs,
        theme,
        background_image_path=background_image_path,
        ai_poster_transparency_pct=ai_poster_transparency_pct,
    )
    is_photo = surface == "photo"
    if surface in {"photo", "plate", "gradient"}:
        quote_color = _D2_INK_QUOTE
        label_color = _D3_INK_GOSPEL
        primary_color = _D2_INK_PRIMARY
        gospel_color = _D3_INK_GOSPEL
        kicker_color = _D2_INK_PRIMARY
        co_label_color = _D3_INK_GOSPEL
        co_name_color = _D2_INK_CO_NAME
    else:
        quote_color = pal.quote
        label_color = pal.label
        primary_color = pal.primary
        gospel_color = pal.gospel_label
        kicker_color = pal.primary
        co_label_color = label_color
        co_name_color = primary_color

    # Top kicker panel + main title panel (MassDividerUpdate26Sept).
    _divider_add_rounded_panel(
        slide,
        Inches(_D3_TOP_PANEL_L),
        Inches(_D3_TOP_PANEL_T),
        Inches(_D3_TOP_PANEL_W),
        Inches(_D3_TOP_PANEL_H),
        fill_rgb=_D3_PANEL_FILL,
        border_rgb=pal.panel_border,
        alpha_val=_D3_TOP_PANEL_ALPHA,
        no_line=True,
        corner_adj=_D3_TOP_PANEL_CORNER_ADJ,
    )
    _divider_add_rounded_panel(
        slide,
        Inches(_D3_PANEL_L),
        Inches(_D3_PANEL_T),
        Inches(_D3_PANEL_W),
        Inches(_D3_PANEL_H),
        fill_rgb=_D3_PANEL_FILL,
        border_rgb=pal.panel_border,
        alpha_val=_D3_PANEL_ALPHA,
        no_line=True,
        corner_adj=_D3_PANEL_CORNER_ADJ,
    )
    if not is_photo:
        _divider_add_rounded_panel(
            slide,
            Inches(_D3_RIGHT_PANEL_L),
            Inches(_D3_RIGHT_PANEL_T),
            Inches(_D3_RIGHT_PANEL_W),
            Inches(_D3_RIGHT_PANEL_H),
            fill_rgb=_D3_PANEL_FILL,
            border_rgb=pal.panel_border,
            alpha_val=_D3_RIGHT_PANEL_ALPHA,
            no_line=True,
            corner_adj=_D3_RIGHT_PANEL_CORNER_ADJ,
        )

    kicker_pt = _divider_fit_single_line_pt(
        _D3_KICKER_TEXT, width_in=_D3_KICKER_W - 0.4, max_pt=40, min_pt=22
    )
    _divider_add_textbox(
        slide,
        left=Inches(_D3_KICKER_L),
        top=Inches(_D3_KICKER_T),
        width=Inches(_D3_KICKER_W),
        height=Inches(_D3_KICKER_H),
        lines=[(_D3_KICKER_TEXT, {"size_pt": kicker_pt, "color": kicker_color, "bold": True})],
        anchor_middle=True,
        no_wrap=True,
    )

    title_lines = _divider3_title_lines(mass_title, season)
    is_tl = _mass_lang() == "tagalog"
    title_l = _D3_TL_TITLE_L if is_tl else _D3_TITLE_L
    title_t = _D3_TL_TITLE_T if is_tl else _D3_TITLE_T
    title_w = _D3_TL_TITLE_W if is_tl else _D3_TITLE_W
    title_h = _D3_TL_TITLE_H if is_tl else _D3_TITLE_H
    title_max_pt = _D3_TL_TITLE_MAX_PT if is_tl else _D3_TITLE_MAX_PT
    year_l = _D3_TL_YEAR_L if is_tl else _D3_YEAR_L
    year_t = _D3_TL_YEAR_T if is_tl else _D3_YEAR_T
    year_w = _D3_TL_YEAR_W if is_tl else _D3_YEAR_W
    year_h = _D3_TL_YEAR_H if is_tl else _D3_YEAR_H
    year_max_pt = _D3_TL_YEAR_MAX_PT if is_tl else _D3_YEAR_MAX_PT
    title_pt = _divider_fit_font_pt(
        title_lines,
        width_in=title_w,
        height_in=title_h,
        max_pt=title_max_pt,
        min_pt=36 if is_tl else 40,
    )
    title_style = {
        "size_pt": title_pt,
        "color": primary_color,
        "bold": True,
        "line_spacing": 0.9,
        "space_after": 0,
    }
    title_line_styles = []
    for i, line in enumerate(title_lines):
        st = dict(title_style)
        if i == len(title_lines) - 1:
            st["space_after"] = 6
        title_line_styles.append((line, st))
    _divider_add_textbox(
        slide,
        left=Inches(title_l),
        top=Inches(title_t),
        width=Inches(title_w),
        height=Inches(title_h),
        lines=title_line_styles,
        anchor_middle=True,
    )

    year_lines = _divider3_year_date_lines(lectionary_cycle, date)
    year_pt = _divider_fit_font_pt(
        year_lines,
        width_in=year_w,
        height_in=year_h,
        max_pt=year_max_pt,
        min_pt=24,
    )
    year_style = {
        "size_pt": year_pt,
        "color": primary_color,
        "bold": True,
        "italic": True,
    }
    _divider_add_textbox(
        slide,
        left=Inches(year_l),
        top=Inches(year_t),
        width=Inches(year_w),
        height=Inches(year_h),
        lines=[(line, year_style) for line in year_lines],
        anchor_middle=True,
    )

    celebrant_name = (celebrant or "").strip() or "—"
    co_name = (co_celebrant or "").strip()
    _divider_add_textbox(
        slide,
        left=Inches(_D3_LABEL_L),
        top=Inches(_D3_LABEL_T),
        width=Inches(_D3_LABEL_W),
        height=Inches(_D3_LABEL_H),
        lines=[("HOLY MASS CELEBRANT:", {"size_pt": 37, "color": label_color, "bold": True})],
        anchor_middle=True,
    )
    celeb_pt = _divider_fit_single_line_pt(
        celebrant_name, width_in=_D3_NAME_W, max_pt=61, min_pt=22
    )
    _divider_add_textbox(
        slide,
        left=Inches(_D3_NAME_L),
        top=Inches(_D3_NAME_T),
        width=Inches(_D3_NAME_W),
        height=Inches(_D3_NAME_H),
        lines=[(celebrant_name, {"size_pt": celeb_pt, "color": primary_color, "bold": True})],
        anchor_middle=True,
        no_wrap=True,
    )

    if co_name:
        _divider_add_textbox(
            slide,
            left=Inches(_D3_CO_LABEL_L),
            top=Inches(_D3_CO_LABEL_T),
            width=Inches(_D3_CO_LABEL_W),
            height=Inches(_D3_CO_LABEL_H),
            lines=[(_D3_CO_LABEL_TEXT, {"size_pt": 37, "color": co_label_color, "bold": True})],
            anchor_middle=True,
        )
        co_pt = _divider_fit_single_line_pt(
            co_name, width_in=_D3_CO_NAME_W, max_pt=61, min_pt=18
        )
        _divider_add_textbox(
            slide,
            left=Inches(_D3_CO_NAME_L),
            top=Inches(_D3_CO_NAME_T),
            width=Inches(_D3_CO_NAME_W),
            height=Inches(_D3_CO_NAME_H),
            lines=[(co_name, {"size_pt": co_pt, "color": co_name_color, "bold": True})],
            anchor_middle=True,
            no_wrap=True,
        )

    g_line = (gospel_quote or "").strip()
    if quote_max_chars and len(g_line) > quote_max_chars:
        g_line = g_line[: quote_max_chars - 1].rstrip() + "\u2026"
    quote_parts = _divider_quote_lines(g_line)
    (
        quote_l,
        quote_t,
        quote_w,
        quote_h,
        cite_l,
        cite_t,
        cite_w,
        cite_h,
        quote_pt,
        quote_top_anchor,
    ) = _divider3_panel_quote_layout(quote_parts, fallback_line=g_line)
    quote_style = {
        "size_pt": quote_pt,
        "color": quote_color,
        "bold": False,
        "line_spacing": 1.08,
        "effect": "quote",
        "glow_rad": _D3_QUOTE_GLOW_RAD,
        "glow_alpha": _D3_QUOTE_GLOW_ALPHA,
    }
    quote_fill_rgb = _D3_PANEL_FILL if is_photo else None
    quote_fill_alpha = _D3_QUOTE_FILL_ALPHA if is_photo else None
    _divider_add_textbox(
        slide,
        left=Inches(quote_l),
        top=Inches(quote_t),
        width=Inches(quote_w),
        height=Inches(quote_h),
        lines=[(part, quote_style) for part in (quote_parts or ([g_line] if g_line else []))],
        # Reference MassDividerUpdate26Sept: quote bodyPr anchor="t" + spAutoFit.
        anchor_top=True,
        fill_rgb=quote_fill_rgb,
        fill_alpha=quote_fill_alpha,
        resize_shape_to_fit_text=True,
    )

    gospel_lines = _divider3_gospel_citation_lines(gospel_reference)
    g_head_pt = _divider_fit_font_pt(
        gospel_lines,
        width_in=cite_w,
        height_in=cite_h,
        max_pt=35,
        min_pt=22,
    )
    gospel_style = {
        "size_pt": g_head_pt,
        "color": gospel_color,
        "bold": True,
        "line_spacing": 1.08,
        "effect": "gospel",
        "glow_rad": _D3_GOSPEL_GLOW_RAD_PHOTO if is_photo else _D3_GOSPEL_GLOW_RAD_PLAIN,
        "glow_alpha": _D3_GOSPEL_GLOW_ALPHA,
    }
    gospel_fill_rgb = _D3_PANEL_FILL if is_photo else None
    gospel_fill_alpha = _D3_GOSPEL_FILL_ALPHA if is_photo else None
    _divider_add_textbox(
        slide,
        left=Inches(cite_l),
        top=Inches(cite_t),
        width=Inches(cite_w),
        height=Inches(cite_h),
        lines=[(line, gospel_style) for line in gospel_lines],
        anchor_middle=True,
        fill_rgb=gospel_fill_rgb,
        fill_alpha=gospel_fill_alpha,
        resize_shape_to_fit_text=True,
    )


def _add_divider_cover(
    prs: Presentation,
    *,
    celebrant: str,
    co_celebrant: str = "",
    date: str,
    season: str,
    lectionary_cycle: str,
    gospel_reference: str,
    gospel_quote: str,
    quote_max_chars: int,
    theme: SlideTheme,
    mass_title: str = "",
    background_image_path: Optional[Path] = None,
    divider_poster_path: Optional[Path] = None,
    divider_style: str = _DIVIDER_STYLE_DEFAULT,
    ai_poster_transparency_pct: float = 0.0,
) -> None:
    slide = prs.slides.add_slide(_layout_blank(prs))

    image_divider = bool(
        divider_poster_path and Path(divider_poster_path).is_file()
    )
    if image_divider:
        cover = Path(divider_poster_path).resolve()
        slide.shapes.add_picture(
            str(cover),
            left=0,
            top=0,
            width=prs.slide_width,
            height=prs.slide_height,
        )
        return

    bg_path: Optional[Path] = None
    if background_image_path and Path(background_image_path).is_file():
        bg_path = Path(background_image_path).resolve()

    style = _resolve_divider_style(
        divider_style, gospel_quote=gospel_quote, mass_title=mass_title
    )
    if style == "divider2":
        _render_divider2_cover(
            slide,
            celebrant=celebrant,
            co_celebrant=co_celebrant,
            date=date,
            mass_title=mass_title,
            season=season,
            lectionary_cycle=lectionary_cycle,
            gospel_reference=gospel_reference,
            gospel_quote=gospel_quote,
            quote_max_chars=quote_max_chars,
            theme=theme,
            prs=prs,
            background_image_path=bg_path,
            ai_poster_transparency_pct=ai_poster_transparency_pct,
        )
        return
    if style == "divider3":
        _render_divider3_cover(
            slide,
            celebrant=celebrant,
            co_celebrant=co_celebrant,
            date=date,
            mass_title=mass_title,
            season=season,
            lectionary_cycle=lectionary_cycle,
            gospel_reference=gospel_reference,
            gospel_quote=gospel_quote,
            quote_max_chars=quote_max_chars,
            theme=theme,
            prs=prs,
            background_image_path=bg_path,
            ai_poster_transparency_pct=ai_poster_transparency_pct,
        )
        return

    # Legacy divider1 (Classic) and unknown ids → Gospel layout (divider3).
    _render_divider3_cover(
        slide,
        celebrant=celebrant,
        co_celebrant=co_celebrant,
        date=date,
        mass_title=mass_title,
        season=season,
        lectionary_cycle=lectionary_cycle,
        gospel_reference=gospel_reference,
        gospel_quote=gospel_quote,
        quote_max_chars=quote_max_chars,
        theme=theme,
        prs=prs,
        background_image_path=bg_path,
        ai_poster_transparency_pct=ai_poster_transparency_pct,
    )


def _add_section_card(prs: Presentation, big_lines: str, footer_section: str, theme: SlideTheme) -> None:
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _apply_slide_branding(slide, theme)
    lx, top, w = MARGIN_SIDE, _content_top() + Inches(0.25), SLIDE_WIDTH - 2 * MARGIN_SIDE
    box = slide.shapes.add_textbox(lx, top, w, Inches(4.5))
    tf = box.text_frame
    _prep_tf(tf)
    tf.clear()
    p = tf.paragraphs[0]
    p.text = big_lines
    _style_para(p, size_pt=_SLIDE_TEXT_PT, color=theme.emphasis, bold=True)
    p.alignment = PP_ALIGN.CENTER
    _add_community_footer(slide, footer_section, theme)


def _length_to_inches(value: Any) -> float:
    """Convert python-pptx Length or raw EMU int to inches."""
    if hasattr(value, "inches"):
        return float(value.inches)
    return float(value) / _EMU_PER_INCH


def _lyric_fit_height_inches(box_height_inches: float) -> float:
    """Usable lyric height after text-frame top/bottom padding from ``_prep_tf``."""
    pad = _length_to_inches(Inches(0.08)) * 2
    return max(0.5, float(box_height_inches) - pad)


def split_lyrics(lines: List[str], max_lines: int = _LYRIC_MAX_LINES_PER_SLIDE) -> List[str]:
    """Group lyric lines into slide blocks (each block is lines joined with newlines)."""
    if not lines:
        return []
    blocks: List[str] = []
    for i in range(0, len(lines), max_lines):
        blocks.append("\n".join(lines[i : i + max_lines]))
    return blocks


def _token_width_units(token: str) -> float:
    """Approximate rendered token width in relative units."""
    if not token:
        return 0.0
    narrow = set(".,:;!'|ijlIt`")
    wide = set("MW@#%&QGOD")
    units = 0.0
    for ch in token:
        if ch == " ":
            units += 0.33
        elif ch in narrow:
            units += 0.38
        elif ch in wide:
            units += 0.9
        else:
            units += 0.62
    return units


def measureRenderedText(lines: List[str], font_size_pt: float) -> Mapping[str, float]:
    """
    Estimate text footprint for full-width lyric fitting.

    Uses a conservative width model to keep projector readability.
    """
    safe_width_inches = float(SLIDE_WIDTH.inches) * _LYRIC_TEXTBOX_WIDTH_RATIO
    line_height_inches = (
        font_size_pt * _HYMN_REF_LINE_SPACING * _LYRIC_LINE_PITCH_FACTOR
    ) / 72.0
    avail_width_inches = safe_width_inches * _LYRIC_FIT_WIDTH_SAFETY
    max_line_inches = 0.0
    visual_line_count = 0
    for line in lines:
        units = _token_width_units(line.strip().upper())
        estimated = (units * font_size_pt * _LYRIC_WIDTH_CALIBRATION) / 72.0
        if estimated > max_line_inches:
            max_line_inches = estimated
        # Account for soft word-wrap: a line wider than the box becomes multiple
        # visual lines, which is what actually pushes text past the box bounds.
        if avail_width_inches > 0 and estimated > avail_width_inches:
            visual_line_count += int(math.ceil(estimated / avail_width_inches))
        else:
            visual_line_count += 1
    return {
        "max_line_width_inches": max_line_inches,
        "text_height_inches": visual_line_count * line_height_inches,
        "available_width_inches": safe_width_inches,
    }


def detectOverflow(lines: List[str], font_size_pt: float, box_height_inches: float) -> bool:
    measured = measureRenderedText(lines, font_size_pt)
    max_w = measured["available_width_inches"] * _LYRIC_FIT_WIDTH_SAFETY
    max_h = box_height_inches * _LYRIC_FIT_HEIGHT_SAFETY
    return bool(
        measured["max_line_width_inches"] > max_w
        or measured["text_height_inches"] > max_h
    )


def _lyric_lines_from_chunk(lyrics_text: str) -> List[str]:
    """
    Preserve line breaks from Lyrics Studio / saved hymn blocks.

    Only re-wraps individual lines that exceed the soft character limit.
    """
    raw_lines = [ln.strip() for ln in (lyrics_text or "").splitlines() if ln.strip()]
    if not raw_lines:
        return []
    out: List[str] = []
    for raw in raw_lines:
        for seg, is_paren in _split_paren_echo_segments(raw):
            # A parenthetical echo always occupies its own row and is never broken,
            # regardless of length (the auto-fit shrinks the font instead).
            if is_paren or len(seg) <= _LYRIC_SOFT_WRAP_CHARS:
                out.append(seg)
                continue
            wrapped = optimizeLineBreaks(seg)
            out.extend(wrapped if wrapped else [seg])
    return out


def optimizeLineBreaks(lyrics_text: str) -> List[str]:
    """
    Phrase-aware line optimizer for worship lyrics.

    Prefers natural breathing punctuation and conjunction boundaries.
    Each line keeps at least ``_LYRIC_MIN_WORDS_PER_LINE`` words when split.
    """
    min_words = _LYRIC_MIN_WORDS_PER_LINE
    raw_lines = [ln.strip() for ln in (lyrics_text or "").splitlines() if ln.strip()]
    out: List[str] = []
    break_re = re.compile(r"\s+(,|;|:|\.|—|-|and|but|for|that|with|to)\s+", flags=re.IGNORECASE)
    for raw in raw_lines:
        words = raw.split()
        if len(words) <= (min_words * 2 - 1):
            out.append(raw)
            continue
        candidate = None
        midpoint = len(raw) // 2
        for m in break_re.finditer(raw):
            idx = m.start()
            if _break_splits_parens(raw, idx):
                continue
            left_n = _word_count(raw[:idx])
            right_n = _word_count(raw[idx:])
            if left_n < min_words or right_n < min_words:
                continue
            if candidate is None or abs(idx - midpoint) < abs(candidate - midpoint):
                candidate = idx
        if candidate is not None:
            first, second = _split_line_preserving_parens(raw, candidate)
            if first and second and _word_count(first) >= min_words and _word_count(second) >= min_words:
                out.extend([first, second])
                continue
        # Balanced split with minimum words on each line.
        cut = max(min_words, min(len(words) - min_words, len(words) // 2))
        if cut < min_words or len(words) - cut < min_words:
            out.append(raw)
            continue
        prefix = " ".join(words[:cut])
        idx = raw.find(prefix)
        split_at = idx + len(prefix) if idx >= 0 else len(prefix)
        first, second = _split_line_preserving_parens(raw, split_at)
        if first and second and _word_count(first) >= min_words and _word_count(second) >= min_words:
            out.extend([first, second])
        else:
            out.append(raw)
    return _enforce_min_words_per_line(out)


def calculateOptimalFontSize(lines: List[str], box_height_inches: float) -> int:
    """Choose largest lyric size in 68–75 pt that fits the textbox (reference hymn slides)."""
    line_count = len(lines)
    height_cap = _LYRIC_MAX_PT
    if line_count >= 8:
        height_cap = min(height_cap, int(_HYMN_REF_BODY_PT_MIN))
    elif line_count >= 6:
        height_cap = min(height_cap, 72)
    elif line_count >= 5:
        height_cap = min(height_cap, 74)
    floor_pt = int(_HYMN_REF_BODY_PT_MIN)
    for pt in range(height_cap, floor_pt - 1, -1):
        if not detectOverflow(lines, float(pt), box_height_inches):
            return pt
    for pt in range(floor_pt - 1, _LYRIC_MIN_PT - 1, -1):
        if not detectOverflow(lines, float(pt), box_height_inches):
            return pt
    return _LYRIC_MIN_PT


def fitLyricsToFullWidthTextbox(lyrics_text: str, box_height_inches: float) -> Tuple[List[str], int]:
    """
    Fit lyrics into fixed near-edge-to-edge textbox.

    Keeps constant width and adjusts font size; preserves structured block line breaks.
    """
    lines = _lyric_lines_from_chunk(lyrics_text)
    if not lines:
        return [""], _LYRIC_MIN_PT

    fitted = lines
    size_pt = calculateOptimalFontSize(fitted, box_height_inches)
    while size_pt > _LYRIC_MIN_PT and detectOverflow(fitted, float(size_pt), box_height_inches):
        size_pt -= 2
    return fitted, size_pt


def _chunk_section_for_slides(section_text: str, max_lines: int = _LYRIC_MAX_LINES_PER_SLIDE) -> List[str]:
    """One structured block (verse/chorus); sub-chunk only when that block exceeds line budget."""
    cleaned = clean_lyrics_for_projection(section_text)
    if not cleaned:
        return []
    line_list = [ln for ln in cleaned.splitlines() if ln.strip()]
    if not line_list:
        return [cleaned]
    if len(line_list) > _HYMN_DUAL_SOLO_PARAGRAPH_THRESHOLD:
        return ["\n".join(line_list)]
    if len(line_list) <= max_lines:
        return ["\n".join(line_list)]
    return split_lyrics(line_list, max_lines=max_lines)


def _chunk_lyrics_display(text: str, max_lines: int = _LYRIC_MAX_LINES_PER_SLIDE) -> List[Tuple[str, str]]:
    """
    Split lyrics for hymn slides by structured-editor blocks (verse, chorus, bridge, etc.).

    Each blank-line-separated section from Lyrics Studio becomes its own slide group.
    Long sections may span multiple slides, but chunks never cross section boundaries.
    Returns ``(chunk_text, block_kind)`` pairs (``block_kind`` is verse|chorus|…).
    """
    t = ensure_lyric_section_breaks((text or "").strip())
    if not t:
        return []

    chunks: List[Tuple[str, str]] = []
    for block_kind, section in parse_structured_lyric_sections_typed(t):
        for chunk in _chunk_section_for_slides(section, max_lines=max_lines):
            chunks.append((chunk, block_kind))

    return chunks if chunks else [(t, "verse")]


def _pp_align(name: str) -> PP_ALIGN:
    key = (name or "center").strip().lower()
    if key == "middle":
        key = "center"
    return {
        "left": PP_ALIGN.LEFT,
        "center": PP_ALIGN.CENTER,
        "right": PP_ALIGN.RIGHT,
        "justify": PP_ALIGN.JUSTIFY,
    }.get(key, PP_ALIGN.CENTER)


def _auto_body_pt(line_count: int, longest: int, base_pt: float) -> float:
    size_pt = base_pt
    if line_count >= 8 or longest >= 40:
        size_pt = min(size_pt, 50.0)
    if line_count >= 10 or longest >= 48:
        size_pt = min(size_pt, 44.0)
    if line_count >= 12 or longest >= 56:
        size_pt = min(size_pt, 38.0)
    if line_count >= 14 or longest >= 64:
        size_pt = min(size_pt, 34.0)
    return size_pt


def _is_chorus_block_kind(block_kind: str) -> bool:
    kind = (block_kind or "").strip().lower().replace("_", "-")
    return kind in ("chorus", "refrain", "post-chorus", "hook", "tag")


def _dual_second_verse_italic(
    group: List[Tuple[str, str]],
    block_index: int,
) -> bool:
    """Italicize the lower block when a dual slide pairs two non-chorus verses."""
    if len(group) != 2 or block_index != 1:
        return False
    return all(not _is_chorus_block_kind(kind) for _text, kind in group)


def _fill_hymn_body_caps(
    tf,
    chunk: str,
    *,
    typography: Optional[HymnTypographySettings] = None,
    box_height_inches: Optional[float] = None,
    block_kind: str = "verse",
    italic_body: bool = False,
    section_label: Optional[str] = None,
) -> None:
    """ALL CAPS Poppins on black; reference deck uses 75 pt and 0.7 line spacing."""
    box_h = float(box_height_inches or 0.0) or float(SLIDE_HEIGHT.inches * 0.72)
    fit_h = _lyric_fit_height_inches(box_h)
    label = (section_label or "").strip() if _SHOW_HYMN_SECTION_LABELS else ""
    if label:
        fit_h = max(0.5, fit_h - _HYMN_SECTION_LABEL_RESERVE_IN)
    lines, auto_fit_pt = fitLyricsToFullWidthTextbox(chunk, fit_h)
    size_pt = int(max(_HYMN_REF_BODY_PT_MIN, min(_LYRIC_MAX_PT, auto_fit_pt)))
    if typography:
        requested = int(round(typography.body_pt))
        if requested >= _HYMN_REF_BODY_PT_MIN:
            size_pt = min(size_pt, requested)
    while size_pt > _LYRIC_MIN_PT and detectOverflow(lines, float(size_pt), fit_h):
        size_pt -= 2
    align = _pp_align(typography.body_align if typography else "center")
    is_chorus = _is_chorus_block_kind(block_kind)
    body_color = _ACTIVE_THEME.chorus_accent if is_chorus else _ACTIVE_THEME.hymn_body
    use_italic = is_chorus or italic_body
    label_pt = int(min(_HYMN_SECTION_LABEL_PT, max(22, size_pt * 0.42)))
    label_color = _ACTIVE_THEME.hymn_title if not is_chorus else _ACTIVE_THEME.chorus_accent

    def _style_hymn_body_run(run, *, is_paren: bool) -> None:
        font = run.font
        font.name = _HYMN_REF_BODY_FONT
        font.size = Pt(size_pt)
        font.bold = True
        font.italic = use_italic or is_paren
        font.color.rgb = _ACTIVE_THEME.paren_accent if is_paren else body_color

    def _apply_label_para(p, text: str) -> None:
        p.alignment = PP_ALIGN.CENTER
        p.line_spacing = 1.0
        p.space_after = Pt(_HYMN_SECTION_LABEL_SPACE_AFTER_PT)
        p.space_before = Pt(0)
        p.text = text
        if p.runs:
            font = p.runs[0].font
            font.name = _HYMN_TITLE_FONT
            font.size = Pt(label_pt)
            font.bold = True
            font.italic = False
            font.underline = True
            font.color.rgb = label_color

    def _apply_body_para(p, text: str) -> None:
        p.alignment = align
        p.line_spacing = _HYMN_REF_LINE_SPACING
        p.space_before = Pt(0)
        segments: List[Tuple[str, bool]] = []
        last = 0
        for match in _PAREN_IN_LYRICS_RE.finditer(text):
            if match.start() > last:
                segments.append((text[last : match.start()], False))
            segments.append((match.group(0), True))
            last = match.end()
        if last < len(text):
            segments.append((text[last:], False))
        if not segments:
            segments = [(text, False)]

        first_seg, first_paren = segments[0]
        p.text = first_seg
        if p.runs:
            _style_hymn_body_run(p.runs[0], is_paren=first_paren)
        for seg, is_paren in segments[1:]:
            run = p.add_run()
            run.text = seg
            _style_hymn_body_run(run, is_paren=is_paren)

    tf.clear()
    first = True
    if label:
        p = tf.paragraphs[0]
        first = False
        _apply_label_para(p, label.lower())
    for raw in lines:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        _apply_body_para(p, raw.upper())
    if first:
        _apply_body_para(tf.paragraphs[0], (chunk or "").strip().upper())


def _normalize_hymn_lyrics_layout(layout: str) -> str:
    key = (layout or "").strip().lower().replace("-", "_")
    if key in ("dual", "two", "2", "double", "pair", "pairs"):
        return "dual"
    return "single"


def _lyric_blocks_for_slides(text: str) -> List[Tuple[str, str]]:
    """Structured lyric blocks (verse, chorus, …) for slide pairing."""
    return [(chunk, kind) for chunk, kind, _label in _lyric_blocks_labeled(text)]


def _lyric_blocks_labeled(text: str) -> List[Tuple[str, str, str]]:
    """Structured blocks with short projector labels (I / Chor. / Br. …)."""
    t = ensure_lyric_section_breaks((text or "").strip())
    if not t:
        return []
    blocks: List[Tuple[str, str, str]] = []
    verse_n = 0
    for block_kind, section in parse_structured_lyric_sections_typed(t):
        kind = (block_kind or "verse").strip().lower().replace("_", "-")
        if kind in ("verse", "stanza"):
            verse_n += 1
            label = short_hymn_section_label(kind, verse_index=verse_n)
        else:
            label = short_hymn_section_label(kind)
        for chunk in _chunk_section_for_slides(section):
            blocks.append((chunk, block_kind, label))
    return blocks if blocks else [(t, "verse", short_hymn_section_label("verse", verse_index=1))]


def _pair_blocks_for_dual_slides(
    blocks: List[Tuple[str, str]],
) -> List[List[Tuple[str, str]]]:
    """Pair two blocks per slide unless a block exceeds the solo paragraph threshold."""
    slides: List[List[Tuple[str, str]]] = []
    i = 0
    n = len(blocks)
    while i < n:
        if _lyric_paragraph_count(blocks[i][0]) > _HYMN_DUAL_SOLO_PARAGRAPH_THRESHOLD:
            slides.append([blocks[i]])
            i += 1
            continue
        if (
            i + 1 < n
            and _lyric_paragraph_count(blocks[i + 1][0]) <= _HYMN_DUAL_SOLO_PARAGRAPH_THRESHOLD
        ):
            slides.append([blocks[i], blocks[i + 1]])
            i += 2
        else:
            slides.append([blocks[i]])
            i += 1
    return slides


def _pair_labeled_blocks_for_dual_slides(
    blocks: List[Tuple[str, str, str]],
) -> List[List[Tuple[str, str, str]]]:
    """Dual pairing that preserves section labels alongside chunk/kind."""
    plain = [(c, k) for c, k, _lab in blocks]
    paired = _pair_blocks_for_dual_slides(plain)
    out: List[List[Tuple[str, str, str]]] = []
    cursor = 0
    for group in paired:
        row: List[Tuple[str, str, str]] = []
        for _ in group:
            if cursor < len(blocks):
                row.append(blocks[cursor])
                cursor += 1
        if row:
            out.append(row)
    return out


def _apply_hymn_song_title(
    para,
    title: str,
    *,
    title_pt: float,
    title_align: PP_ALIGN,
) -> None:
    para.text = title
    para.alignment = title_align
    targets = list(para.runs) if para.runs else [para]
    for target in targets:
        font = target.font
        font.name = _HYMN_TITLE_FONT
        font.size = Pt(title_pt)
        font.bold = True
        font.underline = True
        font.color.rgb = _ACTIVE_THEME.hymn_title


def _add_hymn_lyric_box(
    slide,
    left: int,
    top: int,
    width: int,
    height: int,
    chunk: str,
    block_kind: str,
    *,
    typography: Optional[HymnTypographySettings] = None,
    italic_body: bool = False,
    section_label: Optional[str] = None,
) -> None:
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    _prep_hymn_lyric_tf(tf)
    tf.word_wrap = True
    tf.vertical_anchor = BODY_VERTICAL_ANCHOR
    _fill_hymn_body_caps(
        tf,
        chunk,
        typography=typography,
        box_height_inches=_length_to_inches(height),
        block_kind=block_kind,
        italic_body=italic_body,
        section_label=section_label,
    )


def _add_hymn_lyric_slides_single(
    prs: Presentation,
    footer_section: str,
    hymn_title: str,
    lyrics: str,
    *,
    hymn_typography: Optional[Mapping[str, Any]] = None,
    section: str = "",
) -> None:
    """One structured block per slide."""
    title = (hymn_title or "Hymn").strip()
    raw_lyrics = (lyrics or "").strip() or "(No lyrics in library for this hymn.)"
    chunks = _lyric_blocks_labeled(raw_lyrics)
    if not chunks:
        chunks = [(raw_lyrics, "verse", short_hymn_section_label("verse", verse_index=1))]

    first_chunk, first_kind, first_label = chunks[0]
    rest_chunks = chunks[1:]

    slide0 = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide0, _ACTIVE_THEME.hymn_bg)
    _apply_hymn_branding(slide0)

    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    title_top = _HYMN_TITLE_TOP
    title_box = slide0.shapes.add_textbox(MARGIN_SIDE, title_top, w, HYMN_TITLE_BOX_H)
    tft = title_box.text_frame
    _prep_tf(tft)
    tft.clear()
    typo0 = typography_for_hymn_slide(hymn_typography, section, 0)
    title_pt = max(typo0.title_pt, _HYMN_REF_TITLE_PT)
    _apply_hymn_song_title(
        tft.paragraphs[0],
        title,
        title_pt=title_pt,
        title_align=_pp_align(typo0.title_align),
    )

    body_top = title_top + HYMN_BODY_TOP_OFFSET
    body_h = SLIDE_HEIGHT - body_top - _LYRIC_BODY_BOTTOM_MARGIN
    lyric_left, lyric_w = _lyric_textbox_geometry(prs.slide_width)
    _add_hymn_lyric_box(
        slide0,
        lyric_left,
        body_top,
        lyric_w,
        body_h,
        first_chunk,
        first_kind,
        typography=typo0,
        section_label=first_label,
    )
    _add_hymn_footer(slide0, footer_section)

    for slide_idx, (chunk, block_kind, label) in enumerate(rest_chunks, start=1):
        typo_n = typography_for_hymn_slide(hymn_typography, section, slide_idx)
        slide = prs.slides.add_slide(_layout_blank(prs))
        _set_slide_bg(slide, _ACTIVE_THEME.hymn_bg)
        _apply_hymn_branding(slide)
        cont_left, cont_top, cont_w, cont_h = _lyric_continuation_textbox_geometry(
            prs.slide_width, prs.slide_height
        )
        _add_hymn_lyric_box(
            slide,
            cont_left,
            cont_top,
            cont_w,
            cont_h,
            chunk,
            block_kind,
            typography=typo_n,
            section_label=label,
        )
        _add_hymn_footer(slide, footer_section)


def _add_hymn_lyric_slides_dual(
    prs: Presentation,
    footer_section: str,
    hymn_title: str,
    lyrics: str,
    *,
    hymn_typography: Optional[Mapping[str, Any]] = None,
    section: str = "",
) -> None:
    """Two blocks per slide (reference slides 3–5); odd remainder is full-bleed."""
    title = (hymn_title or "Hymn").strip()
    raw_lyrics = (lyrics or "").strip() or "(No lyrics in library for this hymn.)"
    blocks = _lyric_blocks_labeled(raw_lyrics)
    slide_groups = _pair_labeled_blocks_for_dual_slides(blocks)
    full_w = int(prs.slide_width)

    for group_i, group in enumerate(slide_groups):
        typo = typography_for_hymn_slide(hymn_typography, section, group_i)
        slide = prs.slides.add_slide(_layout_blank(prs))
        _set_slide_bg(slide, _ACTIVE_THEME.hymn_bg)
        _apply_hymn_branding(slide)
        italic_kinds = [(text, kind) for text, kind, _label in group]

        if len(group) == 1 and group_i == 0:
            title_top = _HYMN_TITLE_TOP
            w = SLIDE_WIDTH - 2 * MARGIN_SIDE
            title_box = slide.shapes.add_textbox(MARGIN_SIDE, title_top, w, HYMN_TITLE_BOX_H)
            tft = title_box.text_frame
            _prep_tf(tft)
            tft.clear()
            title_pt = max(typo.title_pt, _HYMN_REF_TITLE_PT)
            _apply_hymn_song_title(
                tft.paragraphs[0],
                title,
                title_pt=title_pt,
                title_align=_pp_align(typo.title_align),
            )
            body_top = title_top + HYMN_BODY_TOP_OFFSET
            body_h = SLIDE_HEIGHT - body_top - _LYRIC_BODY_BOTTOM_MARGIN
            lyric_left, lyric_w = _lyric_textbox_geometry(prs.slide_width)
            _add_hymn_lyric_box(
                slide,
                lyric_left,
                body_top,
                lyric_w,
                body_h,
                group[0][0],
                group[0][1],
                typography=typo,
                section_label=group[0][2],
            )
        elif len(group) == 1:
            _add_hymn_lyric_box(
                slide,
                0,
                0,
                full_w,
                int(SLIDE_HEIGHT),
                group[0][0],
                group[0][1],
                typography=typo,
                section_label=group[0][2],
            )
        elif group_i == 0:
            w = SLIDE_WIDTH - 2 * MARGIN_SIDE
            title_box = slide.shapes.add_textbox(MARGIN_SIDE, _HYMN_TITLE_TOP, w, HYMN_TITLE_BOX_H)
            tft = title_box.text_frame
            _prep_tf(tft)
            tft.clear()
            title_pt = max(typo.title_pt, _HYMN_REF_TITLE_PT)
            _apply_hymn_song_title(
                tft.paragraphs[0],
                title,
                title_pt=title_pt,
                title_align=_pp_align(typo.title_align),
            )
            _add_hymn_lyric_box(
                slide,
                0,
                int(_HYMN_DUAL_TOP_FIRST),
                full_w,
                int(_HYMN_DUAL_FIRST_BOX_H),
                group[0][0],
                group[0][1],
                typography=typo,
                section_label=group[0][2],
            )
            _add_hymn_lyric_box(
                slide,
                0,
                int(_HYMN_DUAL_BOTTOM_FIRST),
                full_w,
                int(_HYMN_DUAL_FIRST_BOX_H),
                group[1][0],
                group[1][1],
                typography=typo,
                italic_body=_dual_second_verse_italic(italic_kinds, 1),
                section_label=group[1][2],
            )
        else:
            _add_hymn_lyric_box(
                slide,
                0,
                int(_HYMN_DUAL_TOP_CONT),
                full_w,
                int(_HYMN_DUAL_CONT_BOX_H),
                group[0][0],
                group[0][1],
                typography=typo,
                section_label=group[0][2],
            )
            _add_hymn_lyric_box(
                slide,
                0,
                int(_HYMN_DUAL_BOTTOM_CONT),
                full_w,
                int(_HYMN_DUAL_CONT_BOX_H),
                group[1][0],
                group[1][1],
                typography=typo,
                italic_body=_dual_second_verse_italic(italic_kinds, 1),
                section_label=group[1][2],
            )

        _add_hymn_footer(slide, footer_section)


def _add_hymn_lyric_slides(
    prs: Presentation,
    footer_section: str,
    hymn_title: str,
    lyrics: str,
    theme: SlideTheme,
    *,
    hymn_typography: Optional[Mapping[str, Any]] = None,
    section: str = "",
    hymn_lyrics_layout: str = "dual",
) -> None:
    del theme  # hymn slides use fixed projector palette, not liturgical theme
    if _normalize_hymn_lyrics_layout(hymn_lyrics_layout) == "dual":
        _add_hymn_lyric_slides_dual(
            prs,
            footer_section,
            hymn_title,
            lyrics,
            hymn_typography=hymn_typography,
            section=section,
        )
        return
    _add_hymn_lyric_slides_single(
        prs,
        footer_section,
        hymn_title,
        lyrics,
        hymn_typography=hymn_typography,
        section=section,
    )


def _try_library_hymn(
    prs: Presentation,
    section: str,
    hymn_id: str,
    footer: str,
    theme: SlideTheme,
    *,
    hymn_typography: Optional[Mapping[str, Any]] = None,
    hymn_lyric_overrides: Optional[Mapping[str, Any]] = None,
    hymn_lyrics_layout: str = "dual",
    hymn_layout_overrides: Optional[Mapping[str, Any]] = None,
) -> bool:
    h = get_hymn(section, hymn_id)
    if not h:
        return False
    title = str(h.get("title") or "Hymn")
    library_lyrics = str(h.get("lyrics") or "")
    lyrics = library_lyrics
    if hymn_lyric_overrides:
        sec_block = hymn_lyric_overrides.get(section)
        if isinstance(sec_block, Mapping):
            ov = sec_block.get(hymn_id) or sec_block.get(str(hymn_id))
            if ov:
                lyrics = pick_hymn_lyrics_for_slides(library_lyrics, str(ov))
    layout = hymn_lyrics_layout
    if hymn_layout_overrides:
        layout_block = hymn_layout_overrides.get(section)
        if isinstance(layout_block, Mapping):
            ov_layout = layout_block.get(hymn_id) or layout_block.get(str(hymn_id))
            if ov_layout:
                layout = str(ov_layout)
    _add_hymn_lyric_slides(
        prs,
        footer,
        title,
        lyrics,
        theme,
        hymn_typography=hymn_typography,
        section=section,
        hymn_lyrics_layout=layout,
    )
    return True


def chunk_plain_text(text: str, limit: int = _MAX_CHARS_READING) -> List[str]:
    if not (text or "").strip():
        return []
    norm = " ".join(text.split())
    if len(norm) <= limit:
        return [norm]
    sentences = re.split(r"(?<=[.!?])\s+", norm)
    out: List[str] = []
    buf = ""
    for s in sentences:
        w = s.strip()
        if not w:
            continue
        spacer = " " if buf else ""
        if len(buf) + len(spacer) + len(w) <= limit:
            buf += spacer + w
        else:
            if buf:
                out.append(buf.strip())
            if len(w) <= limit:
                buf = w
            else:
                for i in range(0, len(w), limit):
                    piece = w[i : i + limit].strip()
                    if piece:
                        out.append(piece)
                buf = ""
    if buf:
        out.append(buf.strip())
    return out if out else [norm[:limit]]


def _paragraphs(tf, *, size_pt, color, bold=False):
    tf.clear()
    p = tf.paragraphs[0]
    _style_para(p, size_pt=size_pt, color=color, bold=bold)
    p.alignment = PP_ALIGN.CENTER


def _fill_multipara(tf, text: str, *, size_pt: int, color: RGBColor):
    _fill_centered_box(tf, text, size_pt=size_pt, color=color)


def _add_reading_block(
    prs: Presentation,
    *,
    section: str,
    reference: str,
    body: str,
    unavailable_note: str,
    lotw_banner: bool,
    footer_tag: str,
    theme: SlideTheme,
) -> None:
    ref = (reference or "").strip() or "—"
    body = strip_reading_verse_markers((body or "").strip())

    def one_slide(head: str, sub: str, main: str):
        slide = prs.slides.add_slide(_layout_blank(prs))
        _set_slide_bg(slide, theme.bg)
        _apply_slide_branding(slide, theme)
        lx, top, w = MARGIN_SIDE, _content_top(), SLIDE_WIDTH - 2 * MARGIN_SIDE
        title_h = Inches(1.12) if lotw_banner else Inches(0.92)
        title_box = slide.shapes.add_textbox(lx, top, w, title_h)
        tf_t = title_box.text_frame
        _prep_tf(tf_t)
        tf_t.clear()
        if lotw_banner:
            p0 = tf_t.paragraphs[0]
            p0.text = "Liturgy of the Word"
            _style_para(p0, size_pt=_SLIDE_TEXT_PT, color=theme.emphasis, bold=True)
            p0.alignment = PP_ALIGN.CENTER
            p1 = tf_t.add_paragraph()
            p1.text = head if "continued" in head.lower() else f"{section} ({ref})"
            _style_para(p1, size_pt=_SLIDE_TEXT_PT, color=theme.muted, bold=False)
            p1.alignment = PP_ALIGN.CENTER
        else:
            _paragraphs(tf_t, size_pt=_SLIDE_TEXT_PT, color=theme.emphasis, bold=True)
            tf_t.paragraphs[0].text = head

        sub_top = top + title_h + Inches(0.06)
        sub_h = Inches(0.48)
        sub_box = slide.shapes.add_textbox(lx, sub_top, w, sub_h)
        _prep_tf(sub_box.text_frame)
        _paragraphs(sub_box.text_frame, size_pt=_SLIDE_TEXT_PT, color=theme.muted)
        sub_box.text_frame.paragraphs[0].text = sub

        body_top = sub_top + sub_h + Inches(0.12)
        body_h = SLIDE_HEIGHT - body_top - Inches(1.0)
        bsh = slide.shapes.add_textbox(lx, body_top, w, body_h)
        _prep_tf(bsh.text_frame)
        bsh.text_frame.vertical_anchor = BODY_VERTICAL_ANCHOR
        _paragraphs(bsh.text_frame, size_pt=_SLIDE_TEXT_PT, color=theme.primary)
        _fill_multipara(bsh.text_frame, main, size_pt=_SLIDE_TEXT_PT, color=theme.primary)
        _add_community_footer(slide, footer_tag, theme)

    if not body:
        one_slide(section, ref, unavailable_note)
        return
    chunks = chunk_plain_text(body)
    total = len(chunks)
    for i, chunk in enumerate(chunks):
        head = section if i == 0 else f"{section} (continued)"
        if lotw_banner:
            sub = "" if total <= 1 else f"Slide {i + 1} of {total}"
        else:
            sub = ref if total <= 1 else f"{ref}  ·  slide {i + 1} of {total}"
        one_slide(head, sub, chunk)


def _add_lotw_reading_slide(
    prs: Presentation,
    *,
    section: str,
    reference: str,
    full_text: str,
    theme: SlideTheme,
    reference_only: bool = False,
) -> None:
    """Liturgy of the Word: full text for psalm/canticle; citation only for other readings."""
    ref = (reference or "").strip() or "—"

    if reference_only:
        slide = prs.slides.add_slide(_layout_blank(prs))
        _set_slide_bg(slide, theme.bg)
        _apply_slide_branding(slide, theme)
        _add_section_title(slide, "Liturgy of the Word", _SECTION_TITLE_PT_LARGE)
        lx, top, w = MARGIN_SIDE, _content_top(), SLIDE_WIDTH - 2 * MARGIN_SIDE
        body_h = SLIDE_HEIGHT - top - CONTENT_BOTTOM_GAP
        box = slide.shapes.add_textbox(lx, top, w, body_h)
        tf = box.text_frame
        _prep_tf(tf)
        tf.clear()
        tf.vertical_anchor = BODY_VERTICAL_ANCHOR

        p1 = tf.paragraphs[0]
        p1.text = section
        _style_para(p1, size_pt=_SLIDE_TEXT_PT, color=theme.emphasis, bold=True)
        p1.alignment = PP_ALIGN.CENTER
        p1.space_after = Pt(16)

        p2 = tf.add_paragraph()
        p2.text = ref
        _style_para(p2, size_pt=_SLIDE_TEXT_PT, color=theme.primary, bold=False)
        p2.alignment = PP_ALIGN.CENTER

        _add_community_footer(slide, "Liturgy of the Word", theme)
        return

    body = (full_text or "").strip()
    chunks = chunk_plain_text(body, limit=220) if body else []
    total = max(1, len(chunks))

    for i in range(total):
        chunk = chunks[i] if chunks else ""
        slide = prs.slides.add_slide(_layout_blank(prs))
        _set_slide_bg(slide, theme.bg)
        _apply_slide_branding(slide, theme)
        _add_section_title(slide, "Liturgy of the Word", _SECTION_TITLE_PT_LARGE)
        lx, top, w = MARGIN_SIDE, _content_top(), SLIDE_WIDTH - 2 * MARGIN_SIDE
        body_h = SLIDE_HEIGHT - top - CONTENT_BOTTOM_GAP
        box = slide.shapes.add_textbox(lx, top, w, body_h)
        tf = box.text_frame
        _prep_tf(tf)
        tf.clear()
        tf.vertical_anchor = BODY_VERTICAL_ANCHOR

        head = section if i == 0 else f"{section} (continued)"
        p1 = tf.paragraphs[0]
        p1.text = f"{head}\n({ref})"
        _style_para(p1, size_pt=_SLIDE_TEXT_PT, color=theme.emphasis, bold=True)
        p1.alignment = PP_ALIGN.CENTER
        p1.space_after = Pt(12)

        if total > 1:
            p_cnt = tf.add_paragraph()
            p_cnt.text = f"Slide {i + 1} of {total}"
            _style_para(p_cnt, size_pt=_SLIDE_TEXT_PT, color=theme.muted, bold=False)
            p_cnt.alignment = PP_ALIGN.CENTER
            p_cnt.space_after = Pt(10)

        if chunk:
            p2 = tf.add_paragraph()
            p2.text = chunk
            _style_para(p2, size_pt=_SLIDE_TEXT_PT, color=theme.primary, bold=False)
            p2.alignment = PP_ALIGN.CENTER
            p2.space_after = Pt(8)

        foot = "Liturgy of the Word" if total == 1 else f"Liturgy of the Word ({i + 1}/{total})"
        _add_community_footer(slide, foot, theme)


def _add_full_bleed_png_slides(prs: Presentation, paths: List[Optional[Path]]) -> None:
    for raw in paths or []:
        if not raw:
            continue
        p = Path(raw)
        if not p.is_file():
            continue
        slide = prs.slides.add_slide(_layout_blank(prs))
        slide.shapes.add_picture(
            str(p.resolve()),
            left=0,
            top=0,
            width=prs.slide_width,
            height=prs.slide_height,
        )


_COLLECTION_CURRENCY_SPECS: dict[str, dict[str, Any]] = {
    "PHP": {"symbol": "₱", "prefix": True, "space": False},
    "KRW": {"symbol": "₩", "prefix": True, "space": False},
    "MYR": {"symbol": "RM", "prefix": True, "space": True},
}


def _normalize_collection_currency(code: str) -> str:
    cur = (code or "PHP").strip().upper()
    return cur if cur in _COLLECTION_CURRENCY_SPECS else "PHP"


def _format_collection_amount(amount: str, currency: str = "PHP") -> str:
    """Apply currency symbol placement for the Mass Collection slide."""
    raw = (amount or "").strip()
    if not raw:
        return ""
    cur = _normalize_collection_currency(currency)
    spec = _COLLECTION_CURRENCY_SPECS[cur]
    sym = spec["symbol"]
    gap = " " if spec.get("space") else ""
    if raw.startswith(sym) or (gap and raw.startswith(sym + gap)):
        return raw
    digits = re.sub(r"[^\d]", "", raw)
    if not digits:
        return raw
    formatted_num = f"{int(digits):,}"
    if spec.get("prefix", True):
        return f"{sym}{gap}{formatted_num}"
    return f"{formatted_num}{gap}{sym}"




# --- Color-coded community announcement slides (Mass Builder step 6) ----------
_ANN_GOLD = RGBColor(0xFF, 0xCC, 0x4D)
_ANN_WHITE = RGBColor(0xFF, 0xFF, 0xFF)
_ANN_BLACK = RGBColor(0x00, 0x00, 0x00)
_ANN_BG_COLLECTION = RGBColor(0x22, 0x37, 0x23)
_ANN_BG_FOOD_SPONSOR = RGBColor(0x39, 0x4F, 0x80)
_ANN_BG_CONTACT = RGBColor(0xA7, 0x70, 0x26)
_ANN_BG_MERIENDA = RGBColor(0xFB, 0x5F, 0x54)


def _ann_resolve_bg(value: Any, fallback: RGBColor) -> RGBColor:
    parsed = _hex_to_rgb(value)
    return parsed if parsed is not None else fallback


def _ann_title_color_for_bg(bg: RGBColor) -> RGBColor:
    """Gold on dark backgrounds; near-black on bright ones (e.g. coral merienda)."""
    try:
        lum = _rel_lum(int(bg[0]), int(bg[1]), int(bg[2]))
    except Exception:
        return _ANN_GOLD
    return _ANN_BLACK if lum > 0.55 else _ANN_GOLD


def _ann_body_color_for_bg(bg: RGBColor) -> RGBColor:
    try:
        lum = _rel_lum(int(bg[0]), int(bg[1]), int(bg[2]))
    except Exception:
        return _ANN_WHITE
    return _ANN_BLACK if lum > 0.62 else _ANN_WHITE


def _add_solid_bg_slide(prs: Presentation, bg: RGBColor):
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, bg)
    return slide


def _ann_style_run(run, *, size_pt, color, bold=False, italic=False, font_name=None):
    run.font.name = font_name or _ACTIVE_FONT
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = color


def _ann_add_centered_textbox(slide, left, top, width, height):
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    _prep_tf(tf)
    tf.clear()
    tf.word_wrap = True
    return box, tf


def _ann_add_title(slide, text: str, *, color: RGBColor, size_pt: float = 44):
    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    box, tf = _ann_add_centered_textbox(slide, lx, Inches(0.85), w, Inches(0.95))
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = text
    _ann_style_run(run, size_pt=size_pt, color=color, bold=True, font_name="Georgia")


def _ann_add_date_line(slide, date_label: str):
    label = (date_label or "").strip()
    if not label:
        return
    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    box, tf = _ann_add_centered_textbox(slide, lx, Inches(1.75), w, Inches(0.45))
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = label
    _ann_style_run(run, size_pt=20, color=_ANN_WHITE, bold=True)


def _ann_add_scripture_pill(slide, reference: str, *, top_in: float = 9.55):
    ref = (reference or "").strip()
    if not ref:
        return
    pill_w = Inches(3.4)
    pill_h = Inches(0.48)
    left = (SLIDE_WIDTH - pill_w) // 2
    top = Inches(top_in)
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, left, top, pill_w, pill_h)
    try:
        shape.adjustments[0] = 0.2
    except Exception:
        pass
    shape.fill.solid()
    shape.fill.fore_color.rgb = _ANN_GOLD
    shape.line.fill.background()
    tf = shape.text_frame
    _prep_tf(tf)
    tf.clear()
    tf.word_wrap = False
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    run = p.add_run()
    run.text = ref
    _ann_style_run(run, size_pt=16, color=_ANN_BLACK, bold=True, italic=True, font_name="Georgia")


def _add_color_mass_collection_slide(
    prs: Presentation,
    *,
    amount: str,
    date_label: str,
    currency: str = "PHP",
    theme: Optional[SlideTheme] = None,
    bg_color: Any = None,
) -> None:
    """Dark-green Mass Collection slide matching the parish announcement template."""
    bg = _ann_resolve_bg(bg_color, _ANN_BG_COLLECTION)
    slide = _add_solid_bg_slide(prs, bg)
    if theme is not None:
        _apply_slide_branding(slide, theme)
    title_color = _ann_title_color_for_bg(bg)
    body_color = _ann_body_color_for_bg(bg)
    _ann_add_title(slide, "Mass Collection", color=title_color, size_pt=46)
    _ann_add_date_line(slide, date_label)

    formatted = _format_collection_amount(amount, currency) or "(Enter collection amount)"
    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    box, tf = _ann_add_centered_textbox(slide, lx, Inches(3.1), w, Inches(2.4))
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    # Prefer white currency symbol + gold digits when we can split cleanly.
    m = re.match(r"^([^\d]*)([\d,]+.*)$", formatted)
    if m and m.group(1).strip() and m.group(2).strip():
        r0 = p.add_run()
        r0.text = m.group(1)
        _ann_style_run(r0, size_pt=72, color=body_color, bold=True)
        r1 = p.add_run()
        r1.text = m.group(2)
        _ann_style_run(r1, size_pt=72, color=title_color if title_color != body_color else _ANN_GOLD, bold=True)
    else:
        r = p.add_run()
        r.text = formatted
        _ann_style_run(r, size_pt=72, color=title_color if title_color != _ANN_BLACK else _ANN_GOLD, bold=True)

    foot, ftf = _ann_add_centered_textbox(slide, lx, Inches(7.6), w, Inches(1.4))
    fp = ftf.paragraphs[0]
    fp.alignment = PP_ALIGN.CENTER
    fr = fp.add_run()
    fr.text = 'Thank you for your donation. "for God loves a cheerful giver."'
    _ann_style_run(fr, size_pt=18, color=body_color, italic=True)
    _ann_add_scripture_pill(slide, "2 Corinthians 9:7", top_in=9.2)


def _add_color_food_sponsor_slide(
    prs: Presentation,
    *,
    sponsors: List[str],
    date_label: str = "",
    theme: Optional[SlideTheme] = None,
    bg_color: Any = None,
) -> None:
    names = [(s or "").strip() for s in (sponsors or []) if (s or "").strip()]
    if not names:
        return
    bg = _ann_resolve_bg(bg_color, _ANN_BG_FOOD_SPONSOR)
    slide = _add_solid_bg_slide(prs, bg)
    if theme is not None:
        _apply_slide_branding(slide, theme)
    title_color = _ann_title_color_for_bg(bg)
    body_color = _ann_body_color_for_bg(bg)
    _ann_add_title(slide, "Today's Food Sponsor", color=title_color, size_pt=42)
    _ann_add_date_line(slide, date_label)

    hero = "\n".join(names) if len(names) > 1 else names[0]
    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    box, tf = _ann_add_centered_textbox(slide, lx, Inches(2.9), w, Inches(2.6))
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    first = True
    for line in hero.split("\n"):
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.alignment = PP_ALIGN.CENTER
        run = p.add_run()
        run.text = line
        _ann_style_run(run, size_pt=48 if len(names) == 1 else 36, color=body_color, bold=True)

    msg, mtf = _ann_add_centered_textbox(slide, lx, Inches(6.5), w, Inches(1.1))
    mp = mtf.paragraphs[0]
    mp.alignment = PP_ALIGN.CENTER
    mr = mp.add_run()
    mr.text = "Your generosity nourished more than just our meal today. Thank You."
    _ann_style_run(mr, size_pt=17, color=body_color, italic=True)

    quote, qtf = _ann_add_centered_textbox(slide, lx, Inches(7.7), w, Inches(0.5))
    qp = qtf.paragraphs[0]
    qp.alignment = PP_ALIGN.CENTER
    qr = qp.add_run()
    qr.text = '"..The Lord will provide"'
    _ann_style_run(qr, size_pt=18, color=title_color if title_color != body_color else _ANN_GOLD, bold=False)
    _ann_add_scripture_pill(slide, "Genesis 22:14", top_in=8.45)


def _add_color_sponsorship_contact_slide(
    prs: Presentation,
    *,
    contact_text: str,
    theme: Optional[SlideTheme] = None,
    bg_color: Any = None,
) -> None:
    raw = (contact_text or "").strip() or "Look For Ms. Rica Norba\nor\nAny GFCC Volunteers"
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) == 1 and " or " in lines[0].lower():
        # Allow a single-line "Name or Helpers" entry.
        parts = re.split(r"\s+or\s+", lines[0], maxsplit=1, flags=re.I)
        if len(parts) == 2:
            lines = [f"Look For {parts[0].strip()}", "or", parts[1].strip()]
        else:
            lines = [f"Look For {lines[0]}", "or", "Any GFCC Volunteers"]
    elif len(lines) == 1:
        lines = [f"Look For {lines[0]}", "or", "Any GFCC Volunteers"]

    bg = _ann_resolve_bg(bg_color, _ANN_BG_CONTACT)
    slide = _add_solid_bg_slide(prs, bg)
    if theme is not None:
        _apply_slide_branding(slide, theme)
    title_color = _ann_title_color_for_bg(bg)
    body_color = _ann_body_color_for_bg(bg)
    _ann_add_title(slide, "Food or Mass Sponsorship", color=title_color, size_pt=40)

    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    box, tf = _ann_add_centered_textbox(slide, lx, Inches(3.0), w, Inches(3.2))
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    first = True
    for line in lines:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.alignment = PP_ALIGN.CENTER
        run = p.add_run()
        run.text = line
        _ann_style_run(run, size_pt=40, color=body_color, bold=True)

    foot, ftf = _ann_add_centered_textbox(slide, lx, Inches(8.4), w, Inches(0.8))
    fp = ftf.paragraphs[0]
    fp.alignment = PP_ALIGN.CENTER
    fr = fp.add_run()
    fr.text = "Food sponsorships and donations are welcome! Thank You."
    _ann_style_run(fr, size_pt=17, color=body_color, italic=True)


def _add_color_merienda_location_slide(
    prs: Presentation,
    *,
    location_text: str,
    theme: Optional[SlideTheme] = None,
    bg_color: Any = None,
) -> None:
    raw = (location_text or "").strip() or "We will be having a\nMERIENDA at the 3rd Floor."
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if len(lines) == 1:
        loc = lines[0]
        if not loc.lower().startswith("we will"):
            lines = ["We will be having a", f"MERIENDA at the {loc}."]

    bg = _ann_resolve_bg(bg_color, _ANN_BG_MERIENDA)
    slide = _add_solid_bg_slide(prs, bg)
    if theme is not None:
        _apply_slide_branding(slide, theme)
    # Dark title on the bright coral background (matches the parish template).
    title_color = _ann_title_color_for_bg(bg)
    body_color = _ann_body_color_for_bg(bg)
    _ann_add_title(slide, "Food or Mass Sponsorship", color=title_color, size_pt=40)

    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    box, tf = _ann_add_centered_textbox(slide, lx, Inches(3.2), w, Inches(3.0))
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    first = True
    for line in lines:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.alignment = PP_ALIGN.CENTER
        run = p.add_run()
        run.text = line
        _ann_style_run(run, size_pt=40, color=body_color, bold=True)

    foot, ftf = _ann_add_centered_textbox(slide, lx, Inches(8.2), w, Inches(1.0))
    fp = ftf.paragraphs[0]
    fp.alignment = PP_ALIGN.CENTER
    fr = fp.add_run()
    fr.text = "Food sponsorships and donations are welcome!"
    _ann_style_run(fr, size_pt=17, color=body_color, italic=True)
    fp2 = ftf.add_paragraph()
    fp2.alignment = PP_ALIGN.CENTER
    fr2 = fp2.add_run()
    fr2.text = "Thank You."
    _ann_style_run(fr2, size_pt=17, color=body_color, italic=True)


def _add_color_custom_announcement_slide(
    prs: Presentation,
    *,
    title: str,
    content: str,
    bg_color: Any = None,
    theme: Optional[SlideTheme] = None,
) -> None:
    """User-authored announcement slide; content uses food-sponsor hero text style."""
    heading = (title or "").strip() or "Announcement"
    lines = [ln.strip() for ln in str(content or "").splitlines() if ln.strip()]
    if not lines and not heading:
        return
    bg = _ann_resolve_bg(bg_color, _ANN_BG_FOOD_SPONSOR)
    slide = _add_solid_bg_slide(prs, bg)
    if theme is not None:
        _apply_slide_branding(slide, theme)
    title_color = _ann_title_color_for_bg(bg)
    body_color = _ann_body_color_for_bg(bg)
    _ann_add_title(slide, heading, color=title_color, size_pt=42)

    if not lines:
        return
    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    box, tf = _ann_add_centered_textbox(slide, lx, Inches(2.9), w, Inches(4.8))
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    first = True
    size_pt = 48 if len(lines) == 1 else (36 if len(lines) <= 4 else 28)
    for line in lines:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        p.alignment = PP_ALIGN.CENTER
        run = p.add_run()
        run.text = line
        _ann_style_run(run, size_pt=size_pt, color=body_color, bold=True)



def _add_mass_collection_slide(
    prs: Presentation,
    theme: SlideTheme,
    *,
    amount: str,
    date_label: str,
    currency: str = "PHP",
) -> None:
    """Title at top, amount centered, date + thank-you above the deck footer."""
    slide = prs.slides.add_slide(_layout_blank(prs))
    _set_slide_bg(slide, theme.bg)
    _apply_slide_branding(slide, theme)

    lx = MARGIN_SIDE
    w = SLIDE_WIDTH - 2 * MARGIN_SIDE
    title_top = _content_top()
    title_h = COLLECTION_TITLE_H

    _add_section_title(slide, "Mass Collection", _SECTION_TITLE_PT_LARGE)

    foot_top = SLIDE_HEIGHT - COLLECTION_FOOTER_TOP
    mid_top = title_top + title_h
    mid_h = foot_top - mid_top - Inches(0.2)
    formatted_amount = _format_collection_amount(amount, currency)
    amount_text = formatted_amount or "(Enter collection amount in Mass Builder.)"
    mid_box = slide.shapes.add_textbox(lx, mid_top, w, mid_h)
    mid_tf = mid_box.text_frame
    _prep_tf(mid_tf)
    mid_tf.clear()
    mid_tf.vertical_anchor = BODY_VERTICAL_ANCHOR
    mid_p = mid_tf.paragraphs[0]
    mid_p.text = amount_text
    _style_para(mid_p, size_pt=_SLIDE_TEXT_PT, color=theme.primary, bold=True)
    mid_p.alignment = PP_ALIGN.CENTER

    foot_box = slide.shapes.add_textbox(lx, foot_top, w, Inches(0.95))
    foot_tf = foot_box.text_frame
    _prep_tf(foot_tf)
    foot_tf.clear()
    foot_lines: List[str] = []
    if (date_label or "").strip():
        foot_lines.append(date_label.strip())
    foot_lines.append("Thank you for your generosity.")
    first_foot = True
    for line in foot_lines:
        fp = foot_tf.paragraphs[0] if first_foot else foot_tf.add_paragraph()
        first_foot = False
        fp.text = line
        _style_para(fp, size_pt=_FOOTER_PT + 2, color=theme.muted, bold=False)
        fp.alignment = PP_ALIGN.CENTER
        fp.space_after = Pt(2)

    _add_community_footer(slide, "Mass Collection", theme)


def _add_food_sponsors_slide(prs: Presentation, theme: SlideTheme, sponsors: List[str]) -> None:
    names = [(s or "").strip() for s in (sponsors or [])]
    names = [n for n in names if n]
    if not names:
        return
    lines: List[str] = ["The community thanks our food sponsors."]
    for ss in names:
        lines.append(f"• {ss}")
    _add_marked_slide(
        prs, "Food Sponsors", "\n".join(lines), theme,
        title="Food Sponsors", title_pt=_SECTION_TITLE_PT_LARGE,
    )


def generate_mass_ppt(
    title: str,
    gospel_reference: str,
    gospel_quote: str,
    season: str,
    lectionary_cycle: str,
    celebrant: str,
    date: str,
    *,
    co_celebrant: str = "",
    gospel_full_text: str = "",
    first_reading_ref: str = "",
    first_reading_text: str = "",
    psalm_ref: str = "",
    psalm_text: str = "",
    second_reading_ref: str = "",
    second_reading_text: str = "",
    quote_attribution=None,
    quote_max_chars: int = 400,
    liturgical_color: Optional[Mapping[str, Any]] = None,
    custom_theme: Optional[Mapping[str, Any]] = None,
    song_selections: Optional[Mapping[str, Any]] = None,
    output_stem: str = "mass_presentation",
    liturgical_poster_png: Optional[Path] = None,
    divider_poster_png: Optional[Path] = None,
    divider_style: str = _DIVIDER_STYLE_DEFAULT,
    ai_poster_transparency_pct: float = 0.0,
    lotw_poster: str = _LOTW_POSTER_DEFAULT,
    lote_poster: str = _LOTE_POSTER_DEFAULT,
    announcement_image_paths: Optional[List[Path]] = None,
    mass_collection_amount: str = "",
    mass_collection_date_label: str = "",
    mass_collection_currency: str = "PHP",
    food_sponsors: Optional[List[str]] = None,
    include_mass_collection_slide: bool = False,
    include_food_sponsor_slide: bool = False,
    include_sponsorship_contact_slide: bool = False,
    include_merienda_location_slide: bool = False,
    include_welcoming_newcomers_slide: bool = False,
    sponsorship_contact: str = "",
    merienda_location: str = "",
    announcement_bg_colors: Optional[Mapping[str, Any]] = None,
    custom_announcement_slides: Optional[List[Mapping[str, Any]]] = None,
    hymn_typography: Optional[Mapping[str, Any]] = None,
    include_church_logo: bool = False,
    include_church_name: bool = False,
    include_footer: bool = False,
    footer_brand: str = "",
    hymn_lyric_overrides: Optional[Mapping[str, Any]] = None,
    gospel_acclamation_verse: str = "",
    creed_choice: str = "nicene",
    creed_language: str = "",
    penitential_language: str = "",
    sanctus_language: str = "",
    gloria_choice: str = "english",
    our_father_choice: str = "english",
    kyrie_choice: str = "english",
    kyrie_tagalog_slide: int = 1,
    hymn_lyrics_layout: str = "dual",
    hymn_layout_overrides: Optional[Mapping[str, Any]] = None,
    video_replacements: Optional[Mapping[str, Any]] = None,
    mass_language: str = "english",
    show_hymn_section_labels: bool = False,
    slide_kinds: Optional[list[str]] = None,
    parish_deck_dna: Optional[Mapping[str, Any]] = None,
) -> tuple[int, Path, list[dict[str, Any]]]:
    global _ACTIVE_FONT, _ACTIVE_THEME, _deck_branding, _ACTIVE_MASS_LANG, _ACTIVE_SEASON
    global _SHOW_HYMN_SECTION_LABELS, _ACTIVE_KYRIE_CHOICE, _ACTIVE_KYRIE_TAGALOG_SLIDE
    from services.mass_season_defaults import normalize_season_key

    _ACTIVE_MASS_LANG = normalize_mass_language(mass_language)
    _ACTIVE_SEASON = normalize_season_key(season)
    _ACTIVE_KYRIE_CHOICE = _normalize_kyrie_choice(kyrie_choice)
    _ACTIVE_KYRIE_TAGALOG_SLIDE = _normalize_kyrie_tagalog_slide(kyrie_tagalog_slide)
    _SHOW_HYMN_SECTION_LABELS = bool(show_hymn_section_labels)
    _deck_branding = DeckBrandingOptions(
        include_logo=bool(include_church_logo),
        include_name=bool(include_church_name),
        include_footer=bool(include_footer) or bool(str(footer_brand or "").strip()),
        footer_brand=str(footer_brand or "").strip(),
    )
    dna = parish_deck_dna or {}
    _dna_cm = parish_deck_dna_context(dna.get("path"), dna.get("slide_map"))
    _dna_cm.__enter__()
    try:
        return _generate_mass_ppt_inner(
            title=title,
            gospel_reference=gospel_reference,
            gospel_quote=gospel_quote,
            season=season,
            lectionary_cycle=lectionary_cycle,
            celebrant=celebrant,
            date=date,
            co_celebrant=co_celebrant,
            gospel_full_text=gospel_full_text,
            first_reading_ref=first_reading_ref,
            first_reading_text=first_reading_text,
            psalm_ref=psalm_ref,
            psalm_text=psalm_text,
            second_reading_ref=second_reading_ref,
            second_reading_text=second_reading_text,
            quote_attribution=quote_attribution,
            quote_max_chars=quote_max_chars,
            liturgical_color=liturgical_color,
            custom_theme=custom_theme,
            song_selections=song_selections,
            output_stem=output_stem,
            liturgical_poster_png=liturgical_poster_png,
            divider_poster_png=divider_poster_png,
            divider_style=divider_style,
            ai_poster_transparency_pct=ai_poster_transparency_pct,
            lotw_poster=lotw_poster,
            lote_poster=lote_poster,
            announcement_image_paths=announcement_image_paths,
            mass_collection_amount=mass_collection_amount,
            mass_collection_date_label=mass_collection_date_label,
            mass_collection_currency=mass_collection_currency,
            food_sponsors=food_sponsors,
            include_mass_collection_slide=include_mass_collection_slide,
            include_food_sponsor_slide=include_food_sponsor_slide,
            include_sponsorship_contact_slide=include_sponsorship_contact_slide,
            include_merienda_location_slide=include_merienda_location_slide,
            include_welcoming_newcomers_slide=include_welcoming_newcomers_slide,
            sponsorship_contact=sponsorship_contact,
            merienda_location=merienda_location,
            announcement_bg_colors=announcement_bg_colors,
            custom_announcement_slides=custom_announcement_slides,
            hymn_typography=hymn_typography,
            hymn_lyric_overrides=hymn_lyric_overrides,
            gospel_acclamation_verse=gospel_acclamation_verse,
            creed_choice=creed_choice,
            creed_language=creed_language,
            penitential_language=penitential_language,
            sanctus_language=sanctus_language,
            gloria_choice=gloria_choice,
            our_father_choice=our_father_choice,
            kyrie_choice=kyrie_choice,
            kyrie_tagalog_slide=kyrie_tagalog_slide,
            hymn_lyrics_layout=hymn_lyrics_layout,
            hymn_layout_overrides=hymn_layout_overrides,
            video_replacements=video_replacements,
            mass_language=mass_language,
            slide_kinds=slide_kinds,
        )
    finally:
        _dna_cm.__exit__(None, None, None)


def _generate_mass_ppt_inner(
    title: str,
    gospel_reference: str,
    gospel_quote: str,
    season: str,
    lectionary_cycle: str,
    celebrant: str,
    date: str,
    *,
    co_celebrant: str = "",
    gospel_full_text: str = "",
    first_reading_ref: str = "",
    first_reading_text: str = "",
    psalm_ref: str = "",
    psalm_text: str = "",
    second_reading_ref: str = "",
    second_reading_text: str = "",
    quote_attribution=None,
    quote_max_chars: int = 400,
    liturgical_color: Optional[Mapping[str, Any]] = None,
    custom_theme: Optional[Mapping[str, Any]] = None,
    song_selections: Optional[Mapping[str, Any]] = None,
    output_stem: str = "mass_presentation",
    liturgical_poster_png: Optional[Path] = None,
    divider_poster_png: Optional[Path] = None,
    divider_style: str = _DIVIDER_STYLE_DEFAULT,
    ai_poster_transparency_pct: float = 0.0,
    lotw_poster: str = _LOTW_POSTER_DEFAULT,
    lote_poster: str = _LOTE_POSTER_DEFAULT,
    announcement_image_paths: Optional[List[Path]] = None,
    mass_collection_amount: str = "",
    mass_collection_date_label: str = "",
    mass_collection_currency: str = "PHP",
    food_sponsors: Optional[List[str]] = None,
    include_mass_collection_slide: bool = False,
    include_food_sponsor_slide: bool = False,
    include_sponsorship_contact_slide: bool = False,
    include_merienda_location_slide: bool = False,
    include_welcoming_newcomers_slide: bool = False,
    sponsorship_contact: str = "",
    merienda_location: str = "",
    announcement_bg_colors: Optional[Mapping[str, Any]] = None,
    custom_announcement_slides: Optional[List[Mapping[str, Any]]] = None,
    hymn_typography: Optional[Mapping[str, Any]] = None,
    hymn_lyric_overrides: Optional[Mapping[str, Any]] = None,
    gospel_acclamation_verse: str = "",
    creed_choice: str = "nicene",
    creed_language: str = "",
    penitential_language: str = "",
    sanctus_language: str = "",
    gloria_choice: str = "english",
    our_father_choice: str = "english",
    kyrie_choice: str = "english",
    kyrie_tagalog_slide: int = 1,
    hymn_lyrics_layout: str = "dual",
    hymn_layout_overrides: Optional[Mapping[str, Any]] = None,
    video_replacements: Optional[Mapping[str, Any]] = None,
    mass_language: str = "english",
    slide_kinds: Optional[list[str]] = None,
) -> tuple[int, Path, list[dict[str, Any]]]:
    global _ACTIVE_FONT, _ACTIVE_THEME
    prs = Presentation()
    prs.slide_width = SLIDE_WIDTH
    prs.slide_height = SLIDE_HEIGHT
    theme = _build_slide_theme(liturgical_color, custom_theme)
    _ACTIVE_FONT = theme.font_name
    _ACTIVE_THEME = theme
    flow = _flow()

    lotw_poster_path = _resolve_bundled_poster(
        lotw_poster, _LOTW_POSTER_IDS, _LOTW_POSTER_DEFAULT
    )
    lote_poster_path = _resolve_bundled_poster(
        lote_poster, _LOTE_POSTER_IDS, _LOTE_POSTER_DEFAULT
    )

    g_line = (gospel_quote or "").strip()
    if quote_max_chars and len(g_line) > quote_max_chars:
        g_line = g_line[: quote_max_chars - 1].rstrip() + "\u2026"

    unavail = (
        "Full reading text was not loaded for this date. "
        "Open today’s readings and paste if needed."
    )

    ctx = dict(
        celebrant=celebrant,
        co_celebrant=co_celebrant,
        date=date,
        season=season,
        lectionary_cycle=lectionary_cycle,
        gospel_reference=gospel_reference or "",
        gospel_quote=g_line,
        quote_max_chars=quote_max_chars,
        theme=theme,
        mass_title=title,
        background_image_path=liturgical_poster_png,
        divider_poster_path=divider_poster_png,
        divider_style=_resolve_divider_style(
            divider_style, gospel_quote=g_line, mass_title=title
        ),
        ai_poster_transparency_pct=ai_poster_transparency_pct,
    )

    sel = song_selections or {}
    videos: dict[str, Path] = {}
    video_basenames: dict[str, str] = {}
    if isinstance(video_replacements, Mapping):
        for key, val in video_replacements.items():
            k = str(key or "").strip().lower()
            if not k:
                continue
            basename = ""
            if isinstance(val, Path):
                path = val
                basename = path.name
            elif isinstance(val, Mapping):
                path = Path(str(val.get("path") or val.get("file") or "").strip())
                basename = Path(str(val.get("basename") or path.name)).name
            else:
                path = Path(str(val or "").strip())
                basename = path.name
            if path.is_file():
                videos[k] = path
                video_basenames[k] = basename or path.name

    video_cues: list[dict[str, Any]] = []
    wanted_kinds = normalize_slide_kinds(slide_kinds)
    omit_gloria = _normalize_gloria_choice(gloria_choice) == "none"
    omit_creed = _normalize_creed_choice(creed_choice) == "none"

    def _want(kind: str) -> bool:
        return wanted_kinds is None or kind in wanted_kinds

    def _use_video(slot: str, label: str) -> bool:
        path = videos.get(slot)
        if not path:
            return False
        before = len(prs.slides)
        if not _add_video_replacement_slide(prs, path, title=label, theme=theme):
            return False
        video_cues.append(
            {
                "index": before + 1,  # 1-based, matches preview / slideshow
                "slot": slot,
                "title": label,
                "basename": video_basenames.get(slot) or path.name,
                "source_path": str(path.resolve()),
                "kind": "video",
            }
        )
        return True

    # --- Pre-Mass (reference deck slide) ---
    if _want("pre_mass"):
        _add_pre_mass_slide(prs, theme)

    if wanted_kinds is not None and (_want("cover") or _want("cover_ai")):
        if _want("cover"):
            plain_ctx = dict(ctx)
            plain_ctx["background_image_path"] = None
            _add_divider_cover(prs, **plain_ctx)
        if _want("cover_ai"):
            _add_divider_cover(prs, **ctx)
    elif _want("cover"):
        _add_divider_cover(prs, **ctx)

    if _want("entrance"):
        ent_id = str(sel.get("entrance") or "").strip()
        if _use_video("entrance", "Entrance"):
            pass
        elif not ent_id or not _try_library_hymn(
            prs, "entrance", ent_id, "Entrance", theme, hymn_typography=hymn_typography, hymn_lyric_overrides=hymn_lyric_overrides, hymn_lyrics_layout=hymn_lyrics_layout, hymn_layout_overrides=hymn_layout_overrides
        ):
            _add_marked_slide(
                prs,
                "Entrance",
                "No Entrance hymn lyrics were selected. Choose one Entrance song in Mass Flow or save lyrics in Lyrics Studio before generating.",
                theme,
            )
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)

    # --- Introductory Rites ---
    intro_title = _section_title("intro_rites")
    if _want("intro_rites"):
        if _mass_lang() == "tagalog":
            _add_tagalog_sign_of_the_cross_slides(prs, theme)
            if _want("dividers"):
                _add_divider_cover(prs, **ctx)
        elif _use_english_rite_templates() and _clone_master_section(
            prs, "introductory_rites", theme, "Introductory Rites"
        ):
            pass
        else:
            _add_marked_slide(prs, intro_title, flow.SIGN_CROSS, theme)
    if _want("penitential"):
        with _mass_lang_override(penitential_language or None):
            _add_penitential_act_slides(prs, theme)
    if _want("kyrie") and not _use_video("kyrie", "Kyrie"):
        _add_kyrie_slide(prs, theme)
    if _want("gloria") and not omit_gloria and not _use_video("gloria", "Gloria"):
        _add_gloria_slides(prs, theme)
    lotw_label = _section_title("lotw")
    if _want("opening_prayer"):
        if _mass_lang() == "tagalog":
            _add_tagalog_opening_prayer_slide(prs, theme)
        elif _use_english_rite_templates() and _clone_master_section(
            prs, "lotw_prayer", theme, "Liturgy of the Word"
        ):
            pass
        else:
            _add_marked_slide(
                prs, lotw_label, flow.OPENING_PRAYER, theme,
                title=lotw_label, title_pt=_SECTION_TITLE_PT_LARGE,
            )

    # --- Liturgy of the Word ---
    if _want("lotw_title"):
        _add_lotw_title_slide(prs, theme, lotw_poster_path)

    # --- Readings: citation-only cards cloned 1:1 from the master template.
    # Scripture bodies are intentionally dropped (matches the template card).
    # Reading cards: "Liturgy of the Word" header + section label render amber;
    # the scripture citation (verse number) stays white. The psalm keeps section
    # + verse number amber, with only the responsory refrain in white.
    def _color_reading_card(slide, label: str) -> None:
        _color_shapes(
            slide, _ACTIVE_THEME.emphasis,
            exact=["liturgy of the word"], top_below=Inches(2),
        )
        _color_shapes(slide, _ACTIVE_THEME.emphasis, exact=[label])

    first_ref = (first_reading_ref or "—").strip() or "—"
    first_label = reading_section_label("first", _mass_lang())
    second_label = reading_section_label("second", _mass_lang())

    def _inject_first(slide, _i):
        _set_run_text_keep_format(slide, _TPL_FIRST_CITATION, first_ref)
        if first_label != "First Reading":
            _set_run_text_keep_format(slide, "First Reading", first_label)
        _color_reading_card(slide, first_label)

    if _want("first_reading") and not _clone_master_section(
        prs, "first_reading", theme, "Liturgy of the Word", mutate=_inject_first,
    ):
        _add_lotw_reading_slide(
            prs, section=first_label, reference=first_ref,
            full_text="", theme=theme, reference_only=True,
        )

    psalm_section = (responsorial_section_title(psalm_ref or "") or _TPL_PSALM_SECTION).strip()
    psalm_ref_clean = (psalm_ref or "").strip()
    psalm_response = _extract_psalm_response(psalm_text)

    def _inject_psalm(slide, _i):
        _set_run_text_keep_format(slide, _TPL_PSALM_SECTION, psalm_section)
        if psalm_ref_clean:
            _set_run_text_keep_format(slide, _TPL_PSALM_REF, psalm_ref_clean)
        # Never replace the antiphon with "" — that wipes the template verse body.
        if psalm_response:
            _set_run_text_keep_format(slide, _TPL_PSALM_ANTIPHON, psalm_response)
        _color_shapes(
            slide, _ACTIVE_THEME.emphasis,
            exact=["liturgy of the word"], top_below=Inches(2),
        )
        # Section title + verse number (the "Responsorial Psalm (…)" block) render amber.
        _color_shapes(
            slide, _ACTIVE_THEME.emphasis,
            contains="responsorial", top_below=Inches(5),
        )
        # Refrain / verse body stays primary (white on Theme 1 & Midnight).
        _color_psalm_antiphon_body(slide, theme.primary)

    if _want("psalm") and not _clone_master_section(prs, "psalm", theme, "Liturgy of the Word", mutate=_inject_psalm):
        _add_lotw_reading_slide(
            prs, section=psalm_section, reference=psalm_ref_clean or "—",
            full_text="", theme=theme, reference_only=True,
        )

    if _want("second_reading") and (second_reading_ref or "").strip():
        second_ref = second_reading_ref.strip()

        def _inject_second(slide, _i):
            _set_run_text_keep_format(slide, _TPL_SECOND_CITATION, second_ref)
            if second_label != "Second Reading":
                _set_run_text_keep_format(slide, "Second Reading", second_label)
            _color_reading_card(slide, second_label)

        if not _clone_master_section(
            prs, "second_reading", theme, "Liturgy of the Word", mutate=_inject_second,
        ):
            _add_lotw_reading_slide(
                prs, section=second_label, reference=second_ref,
                full_text="", theme=theme, reference_only=True,
            )

    if _want("gospel_acclamation"):
        _add_gospel_acclamation_slides(
            prs,
            theme,
            gospel_reference=gospel_reference or "",
            gospel_acclamation_verse=gospel_acclamation_verse or "",
        )

        gospel_end_title = _section_title("gospel_acclamation")
        if _want("dividers"):
            _add_divider_cover(prs, **ctx)
        if _mass_lang() == "tagalog":
            _add_tagalog_gospel_end_slide(prs, theme, flow.GOSPEL_END, gospel_end_title)
        else:
            _add_english_gospel_end_slide(prs, theme, flow.GOSPEL_END)
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)

    # --- Creed (Nicene or Apostles' — never both) ---
    if _want("creed") and not omit_creed:
        with _mass_lang_override(creed_language or None):
            _add_creed_slides(prs, theme, creed_choice=creed_choice)
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)

    # --- Prayer of the Faithful ---
    pof_title = _section_title("prayer_faithful")
    if _want("prayer_faithful"):
        if _use_english_rite_templates() and _clone_master_section(
            prs, "prayer_faithful", theme, "Prayer of the Faithful"
        ):
            pass
        else:
            _add_marked_slide(
                prs, pof_title, flow.PRAYER_FAITHFUL_1, theme,
                title=pof_title, title_pt=_SECTION_TITLE_PT_LARGE,
            )
            _add_marked_slide(
                prs, pof_title, flow.PRAYER_FAITHFUL_2, theme,
                title=pof_title, title_pt=_SECTION_TITLE_PT_LARGE,
            )
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)

    # --- Liturgy of the Eucharist ---
    if _want("offertory"):
        off_id = str(sel.get("offertory") or "").strip()
        if _use_video("offertory", "Offertory"):
            pass
        elif not off_id or not _try_library_hymn(
            prs, "offertory", off_id, "Offertory", theme, hymn_typography=hymn_typography, hymn_lyric_overrides=hymn_lyric_overrides, hymn_lyrics_layout=hymn_lyrics_layout, hymn_layout_overrides=hymn_layout_overrides
        ):
            _add_marked_slide(
                prs,
                "Offertory",
                "No Offertory hymn lyrics were selected. Choose one Offertory song in Mass Flow or save lyrics in Lyrics Studio before generating.",
                theme,
            )
    if _want("lote_poster"):
        _add_lote_poster_slide(prs, theme, lote_poster_path)
    lote_title = _section_title("lote")
    if _want("pray_brethren"):
        if _use_english_rite_templates() and _clone_master_section(
            prs, "lote_pray_brethren", theme, "Liturgy of the Eucharist"
        ):
            pass
        else:
            _add_marked_slide(prs, lote_title, flow.PRAY_BRETHREN, theme)
    if _want("lote_poster"):
        _add_lote_poster_slide(prs, theme, lote_poster_path)
    if _want("preface"):
        if _use_english_rite_templates() and _clone_master_section(
            prs, "preface_dialogue", theme, "Liturgy of the Eucharist"
        ):
            pass
        else:
            _add_marked_slide(prs, lote_title, flow.PREFACE_DIALOGUE, theme)
            _add_marked_slide(prs, lote_title, flow.PREFACE_ACCLAIM, theme)
    if _want("lote_poster"):
        _add_lote_poster_slide(prs, theme, lote_poster_path)
    if _want("sanctus") and not _use_video("sanctus", "Sanctus"):
        with _mass_lang_override(sanctus_language or None):
            sanctus_title = _section_title("sanctus")
            if _use_english_rite_templates() and _clone_master_section(prs, "sanctus", theme, "Sanctus"):
                pass
            else:
                _add_marked_chunked(prs, sanctus_title, _prayer("holy_holy"), theme)
    if _want("lote_poster"):
        _add_lote_poster_slide(prs, theme, lote_poster_path)
    mystery_title = _section_title("mystery_of_faith")
    ep_footer = _section_title("eucharistic_prayer")
    if _want("mystery_of_faith"):
        if _use_english_rite_templates() and _clone_master_section(
            prs, "mystery_of_faith", theme, "The Eucharistic Prayer"
        ):
            pass
        else:
            _add_marked_slide(
                prs, ep_footer, _prayer("mystery_of_faith"), theme,
                title=mystery_title, title_pt=_SECTION_TITLE_PT_LARGE,
            )
    if _want("lote_poster"):
        _add_lote_poster_slide(prs, theme, lote_poster_path)
    if _want("great_amen"):
        if _use_english_rite_templates() and _clone_master_section(prs, "great_amen", theme, "Great Amen"):
            pass
        else:
            _add_marked_slide(prs, "Great Amen", flow.GREAT_AMEN, theme)
    _of_choice = _normalize_our_father_choice(our_father_choice)
    of_video_label = _OUR_FATHER_TITLES.get(_of_choice, "Our Father")
    if _want("our_father") and not _use_video("our_father", of_video_label):
        if not _add_our_father_from_deck(prs, theme, _of_choice):
            _add_our_father_slide(
                prs,
                of_video_label,
                get_our_father(_of_choice),
                theme,
                title=of_video_label,
            )
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)
    if _want("sign_of_peace"):
        _add_sign_of_peace_slide(prs, theme)
    if _want("lamb_of_god") and not _use_video("lamb_of_god", "Lamb of God"):
        _add_lamb_of_god_slide(prs, theme)
    communion_rite_title = _section_title("communion_rite")
    if _want("communion_rite"):
        if _use_english_rite_templates() and _clone_master_section(
            prs, "communion_rite", theme, "The Communion Rite"
        ):
            pass
        else:
            _add_marked_slide(prs, communion_rite_title, flow.COMMUNION_DIALOGUE, theme)
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)
    if _want("communion"):
        comm_ok = False
        for i in range(1, 6):
            key = f"communion_{i}"
            cid = str(sel.get(key) or "").strip()
            label = f"Communion ({i})"
            if _use_video(key, label):
                comm_ok = True
            elif cid and _try_library_hymn(
                prs,
                "communion",
                cid,
                label,
                theme,
                hymn_typography=hymn_typography,
                hymn_lyric_overrides=hymn_lyric_overrides,
                hymn_lyrics_layout=hymn_lyrics_layout,
                hymn_layout_overrides=hymn_layout_overrides,
            ):
                comm_ok = True
        if not comm_ok:
            _add_marked_slide(
                prs,
                "Communion",
                "No Communion hymn lyrics were selected. Choose Communion songs in Mass Flow or save lyrics in Lyrics Studio before generating.",
                theme,
            )
    if _want("meditation"):
        med_id = str(sel.get("meditation") or "").strip()
        if med_id:
            _try_library_hymn(
                prs, "meditation", med_id, "Meditation", theme, hymn_typography=hymn_typography, hymn_lyric_overrides=hymn_lyric_overrides, hymn_lyrics_layout=hymn_lyrics_layout, hymn_layout_overrides=hymn_layout_overrides
            )
        extra_sections = sel.get("extra_sections") or []
        if isinstance(extra_sections, list):
            for item in extra_sections:
                if not isinstance(item, dict):
                    continue
                label = str(item.get("label") or "Custom").strip() or "Custom"
                song_id = str(item.get("song_id") or "").strip()
                if song_id:
                    _try_library_hymn(
                        prs,
                        "meditation",
                        song_id,
                        label,
                        theme,
                        hymn_typography=hymn_typography,
                        hymn_lyric_overrides=hymn_lyric_overrides,
                        hymn_lyrics_layout=hymn_lyrics_layout,
                        hymn_layout_overrides=hymn_layout_overrides,
                    )
    if _want("post_communion"):
        if _use_english_rite_templates() and _clone_master_section(
            prs, "post_communion", theme, "The Communion Rite"
        ):
            pass
        else:
            _add_marked_slide(prs, communion_rite_title, flow.POST_COMMUNION, theme)
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)

    # --- Stewardship, sponsors, announcements (before final blessing) ---
    # Template order: Welcoming Newcomers -> Mass Collection -> Food Sponsors ->
    # Confession. The "Church Announcements" title and "Updates" slides were removed
    # from the template, so they are no longer generated.
    ann_paths: List[Optional[Path]] = list(announcement_image_paths or [])
    if include_welcoming_newcomers_slide and _want("welcoming"):
        church_name = (get_community_name() or "").strip() or _TPL_CHURCH_NAME
        if not _clone_master_section(
            prs, "welcoming_newcomers", theme, "Welcoming Newcomers",
            mutate=lambda s, _i: _set_run_text_keep_format(s, _TPL_CHURCH_NAME, church_name),
        ):
            _add_marked_slide(prs, "Welcoming Newcomers", flow.WELCOME_NEWCOMERS, theme)

    collection_amount = _format_collection_amount(
        mass_collection_amount or "", mass_collection_currency or "PHP"
    )
    collection_date = (mass_collection_date_label or "").strip()

    def _inject_collection(slide, _i):
        _set_run_text_keep_format(slide, _TPL_COLLECTION_AMOUNT, collection_amount)
        _set_run_text_keep_format(slide, _TPL_COLLECTION_DATE, collection_date)
        _color_shapes(
            slide, _ACTIVE_THEME.emphasis,
            exact=["mass collection"], top_below=Inches(2),
        )

    _has_collection_amount = bool((mass_collection_amount or "").strip())
    if include_mass_collection_slide and _has_collection_amount and _want("collection"):
        _add_color_mass_collection_slide(
            prs,
            amount=mass_collection_amount or "",
            date_label=mass_collection_date_label or "",
            currency=mass_collection_currency or "PHP",
            theme=theme,
            bg_color=(announcement_bg_colors or {}).get("collection"),
        )
    elif _has_collection_amount and _want("collection"):
        # Legacy path: amount filled without the new checkbox still get a slide.
        if not _clone_master_section(prs, "mass_collection", theme, "Mass Collection", mutate=_inject_collection):
            _add_mass_collection_slide(
                prs,
                theme,
                amount=mass_collection_amount or "",
                date_label=mass_collection_date_label or "",
                currency=mass_collection_currency or "PHP",
            )

    _sponsor_names = [(s or "").strip() for s in (food_sponsors or []) if (s or "").strip()]
    if include_food_sponsor_slide and _sponsor_names and _want("food_sponsors"):
        _add_color_food_sponsor_slide(
            prs,
            sponsors=_sponsor_names,
            date_label=mass_collection_date_label or "",
            theme=theme,
            bg_color=(announcement_bg_colors or {}).get("food"),
        )
    elif _sponsor_names and not include_food_sponsor_slide and _want("food_sponsors"):
        upper_names = [n.upper() for n in _sponsor_names]
        if not _add_food_sponsors_from_template(prs, theme, upper_names):
            _add_food_sponsors_slide(prs, theme, upper_names)

    if include_sponsorship_contact_slide and _want("sponsorship_contact"):
        _add_color_sponsorship_contact_slide(
            prs,
            contact_text=sponsorship_contact or "",
            theme=theme,
            bg_color=(announcement_bg_colors or {}).get("contact"),
        )
    if include_merienda_location_slide and _want("merienda"):
        _add_color_merienda_location_slide(
            prs,
            location_text=merienda_location or "",
            theme=theme,
            bg_color=(announcement_bg_colors or {}).get("merienda"),
        )

    for raw_custom in (custom_announcement_slides or []) if _want("custom_announcements") else []:
        if not isinstance(raw_custom, Mapping):
            continue
        c_title = str(raw_custom.get("title") or "").strip()
        c_content = str(raw_custom.get("content") or "").strip()
        if not c_title and not c_content:
            continue
        _add_color_custom_announcement_slide(
            prs,
            title=c_title,
            content=c_content,
            bg_color=raw_custom.get("bg_color") or raw_custom.get("bgColor"),
            theme=theme,
        )

    if _want("confession"):
        if ann_paths:
            _add_full_bleed_png_slides(prs, ann_paths)
        elif _CONFESSION_SLIDE_PNG.is_file():
            _add_full_bleed_png_slides(prs, [_CONFESSION_SLIDE_PNG])
        elif not _clone_master_section(prs, "confession", theme, "Announcements"):
            _add_marked_slide(
                prs,
                "Announcements",
                "The Lord never tires of forgiving us; we are the ones who tire of seeking his mercy.\n— Pope Francis",
                theme,
                title="Sacrament of Confession",
                title_pt=_SECTION_TITLE_PT_LARGE,
            )

    blessing_title = _section_title("final_blessing")
    if _want("final_blessing"):
        if _use_english_rite_templates() and _clone_master_section(
            prs, "final_blessing", theme, "Final Blessing"
        ):
            pass
        else:
            _add_marked_slide(prs, blessing_title, flow.FINAL_BLESSING, theme)
    if _want("recessional"):
        rec_id = str(sel.get("recessional") or "").strip()
        if _use_video("recessional", "Recessional"):
            pass
        elif not rec_id or not _try_library_hymn(
            prs, "recessional", rec_id, "Recessional", theme, hymn_typography=hymn_typography, hymn_lyric_overrides=hymn_lyric_overrides, hymn_lyrics_layout=hymn_lyrics_layout, hymn_layout_overrides=hymn_layout_overrides
        ):
            _add_marked_slide(
                prs,
                "Recessional",
                "No Recessional hymn lyrics were selected. Choose one Recessional song in Mass Flow or save lyrics in Lyrics Studio before generating.",
                theme,
            )
    if _want("dividers"):
        _add_divider_cover(prs, **ctx)

    if len(prs.slides) == 0:
        _add_marked_slide(
            prs,
            "Preview",
            "No slides were selected for this partial generate.",
            theme,
        )

    _OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stem = (output_stem or "mass_presentation").strip() or "mass_presentation"
    out = _OUTPUT_DIR / f"{stem}.pptx"
    n_slides = len(prs.slides)
    prs.save(out)

    # Stage embedded videos for the in-app slideshow (PDF rasterization cannot play movies).
    staged_cues: list[dict[str, Any]] = []
    if video_cues:
        media_dir = _OUTPUT_DIR / "slideshow_media" / stem
        media_dir.mkdir(parents=True, exist_ok=True)
        for cue in video_cues:
            src = Path(str(cue.get("source_path") or ""))
            idx = int(cue.get("index") or 0)
            if not src.is_file() or idx < 1:
                continue
            dest_name = f"slide_{idx:04d}.mp4"
            dest = media_dir / dest_name
            try:
                if dest.exists():
                    dest.unlink(missing_ok=True)
                try:
                    dest.hardlink_to(src)
                except OSError:
                    shutil.copy2(src, dest)
            except OSError:
                continue
            staged_cues.append(
                {
                    "index": idx,
                    "slot": cue.get("slot") or "",
                    "title": cue.get("title") or "",
                    "basename": cue.get("basename") or src.name,
                    "kind": "video",
                    "rel_path": f"slideshow_media/{stem}/{dest_name}",
                }
            )
        cues_path = _OUTPUT_DIR / f"{stem}_slideshow_cues.json"
        try:
            cues_path.write_text(
                json.dumps({"videos": staged_cues, "slide_count": n_slides}, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    print(f"✅ PowerPoint created: {out} ({n_slides} slides)")
    _SHOW_HYMN_SECTION_LABELS = False
    # Drop the in-memory deck tree before returning (save already flushed to disk).
    try:
        del prs
    except Exception:
        pass
    return n_slides, out, staged_cues
