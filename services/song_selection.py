"""
Default Mass hymn picks ranked by liturgical fitness (season + lyrics + Gospel).

Uses the local hymn catalog via ``load_library`` (full lyrics) and
``services.liturgical_song_fit``.
"""

from __future__ import annotations

import random
import re
from typing import Any, Optional

from services.gospel_mood import GOSPEL_MOOD_KEYS, infer_gospel_mood_key_from_preview
from services.hymn_library import load_library
from services.liturgical_song_fit import (
    is_liturgically_acceptable,
    liturgical_fit_score,
    normalize_season_key,
    rank_songs_for_liturgy,
)

_SLOT_SECTIONS: tuple[tuple[str, str], ...] = (
    ("entrance", "entrance"),
    ("offertory", "offertory"),
    ("recessional", "recessional"),
)

_VALID_MOODS = set(GOSPEL_MOOD_KEYS) | {"waiting"}


def _lang_bucket(lang: str) -> Optional[str]:
    s = (lang or "").strip().lower()
    if not s:
        return "en"
    if any(x in s for x in ("tagalog", "filipino", "pilipino")) or s in {"tl", "tgl", "fil"}:
        return "tl"
    if "english" in s or s in {"en", "eng"}:
        return "en"
    if any(
        x in s
        for x in (
            "korean",
            "latin",
            "spanish",
            "french",
            "italian",
            "german",
            "chinese",
            "japanese",
        )
    ):
        return None
    return "en"


def _filter_en_tl(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows:
        b = _lang_bucket(str(row.get("language") or ""))
        if b is None:
            continue
        row = dict(row)
        row["_bucket"] = b
        out.append(row)
    return out


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _mark_used(used: set[str], row: dict[str, Any]) -> None:
    hid = str(row.get("id") or "").strip().lower()
    title = _norm_title(str(row.get("title") or ""))
    if hid:
        used.add("id:" + hid)
    if title:
        used.add("title:" + title)


def _is_used(used: set[str], row: dict[str, Any]) -> bool:
    hid = str(row.get("id") or "").strip().lower()
    title = _norm_title(str(row.get("title") or row.get("id") or ""))
    if hid and ("id:" + hid) in used:
        return True
    if title and ("title:" + title) in used:
        return True
    return False


def _section_pool(section: str) -> list[dict[str, Any]]:
    sec = (section or "").strip().lower()
    if sec in ("meditation", "psalms"):
        return []
    lib = load_library()
    return _filter_en_tl([x for x in (lib.get(sec) or []) if isinstance(x, dict)])


def _pick_liturgical_songs_for_section(
    section: str,
    mood_key: str,
    season_key: str,
    count: int,
    used: set[str],
    *,
    gospel_text: str = "",
) -> list[dict[str, Any]]:
    """Pick hymns by liturgical fitness. Never prefers catalog order alone."""
    sec = (section or "").strip().lower()
    if sec in ("meditation", "psalms"):
        return []
    rows = [r for r in _section_pool(sec) if not _is_used(used, r)]
    if not rows:
        return []

    ranked = rank_songs_for_liturgy(
        rows,
        season_key=season_key,
        mood_key=mood_key,
        gospel_text=gospel_text,
        limit=max(12, count * 8),
    )
    if not ranked:
        return []

    # Keep only liturgically acceptable when enough options exist.
    acceptable = [(r, f) for r, f in ranked if is_liturgically_acceptable(f, strict=True)]
    pool = acceptable if len(acceptable) >= count else ranked

    top_score = int(pool[0][1]["total"])
    # Shuffle within a close score band so preload varies without picking clashes.
    band_floor = top_score - 8
    top_band = [(r, f) for r, f in pool if int(f["total"]) >= band_floor]
    rest = [(r, f) for r, f in pool if int(f["total"]) < band_floor]
    random.shuffle(top_band)
    ordered = top_band + rest

    picked: list[dict[str, Any]] = []
    for row, _fit in ordered:
        if _is_used(used, row):
            continue
        picked.append(row)
        _mark_used(used, row)
        if len(picked) >= count:
            break
    return picked


def default_song_selections_for_gospel_mood(
    season_key: str,
    mood_key: str,
    *,
    gospel_text: str = "",
) -> dict[str, str]:
    """
    Return ids for entrance, offertory, communion_1, communion_2, recessional
    ranked by liturgical fitness to the season and Gospel.
    """
    sk = normalize_season_key(season_key or "ordinary_time")
    mk = (mood_key or "reverent").strip().lower()
    if mk not in _VALID_MOODS:
        mk = "reverent"

    used: set[str] = set()
    out: dict[str, str] = {}

    for slot, section in _SLOT_SECTIONS:
        rows = _pick_liturgical_songs_for_section(
            section, mk, sk, 1, used, gospel_text=gospel_text
        )
        if rows:
            out[slot] = str(rows[0]["id"]).strip()

    communion_rows = _pick_liturgical_songs_for_section(
        "communion", mk, sk, 2, used, gospel_text=gospel_text
    )
    if communion_rows:
        out["communion_1"] = str(communion_rows[0]["id"]).strip()
    if len(communion_rows) > 1:
        out["communion_2"] = str(communion_rows[1]["id"]).strip()

    return out


def default_song_selections_for_preview(season_key: str, preview: dict[str, Any]) -> dict[str, str]:
    """Liturgical defaults from season + Gospel text — never first-in-section order."""
    mood_key = infer_gospel_mood_key_from_preview(preview)
    gospel_text = " ".join(
        [
            str(preview.get("title") or ""),
            str(preview.get("gospel_reference") or ""),
            str(preview.get("gospel_quote") or ""),
            str(preview.get("gospel_text") or "")[:2500],
        ]
    )
    return default_song_selections_for_gospel_mood(
        season_key, mood_key, gospel_text=gospel_text
    )


def default_song_selections_for_date(season_key: str, mood_key: str = "reverent") -> dict[str, str]:
    """
    Season defaults for generation when no user picks exist.

    Historically this returned the first EN/TL hymn per section. That caused Music
    Ministry to preload catalog-head songs. It now uses liturgical fitness ranking.
    """
    return default_song_selections_for_gospel_mood(season_key, mood_key or "reverent")


def score_catalog_row_for_liturgy(
    row: dict[str, Any],
    *,
    season_key: str,
    mood_key: str = "reverent",
    gospel_text: str = "",
) -> dict[str, Any]:
    """Public helper for APIs / tests."""
    return liturgical_fit_score(
        row, season_key=season_key, mood_key=mood_key, gospel_text=gospel_text
    )


def filter_songs_rows_en_tl_only(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop non English/Tagalog rows (for preview lists when enforcing bilingual catalog)."""
    clean: list[dict[str, Any]] = []
    for row in rows:
        if _lang_bucket(str(row.get("language") or "")) is None:
            continue
        r = dict(row)
        r.pop("_bucket", None)
        clean.append(r)
    return clean
