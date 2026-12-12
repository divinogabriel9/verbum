"""Load hymn library with full lyrics and per-Mass-section recommendations."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from services.gospel_mood import gospel_moods_for_song
from services.hymn_catalog_store import (
    catalog_library_path,
    load_catalog_dict,
)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_LIBRARY_PATH = catalog_library_path()
_WEB_CACHE_PATH = _PROJECT_ROOT / "data" / "web_hymn_cache.json"
_SECTIONS = ("entrance", "offertory", "communion", "recessional", "meditation", "psalms")

_EMPTY_LIBRARY: dict[str, list[dict[str, Any]]] = {k: [] for k in _SECTIONS}

_library_cache: Optional[dict[str, Any]] = None
_library_mtime: float = 0.0
_id_index: Optional[dict[str, dict[str, Any]]] = None


def _blank_library() -> dict[str, list[dict[str, Any]]]:
    return {k: [] for k in _SECTIONS}


def invalidate_library_cache() -> None:
    """Drop derived hymn-library indexes after catalog writes.

    Does not clear the hymn catalog cache — ``save_catalog_dict`` already
    stores the just-written catalog in memory.
    """
    global _library_cache, _library_mtime, _id_index
    _library_cache = None
    _library_mtime = 0.0
    _id_index = None


def load_library() -> dict[str, Any]:
    global _library_cache, _library_mtime, _id_index
    from services.hymn_catalog_store import catalog_revision

    revision = catalog_revision()
    revision_key = hash(revision)
    if _library_cache is not None and revision_key == _library_mtime:
        return _library_cache
    raw = load_catalog_dict()
    out = _blank_library()
    for sec in _SECTIONS:
        rows = raw.get(sec) or []
        out[sec] = [x for x in rows if isinstance(x, dict)]
    _library_cache = out
    _library_mtime = revision_key
    _id_index = None
    return _library_cache


def _build_id_index(lib: dict[str, Any]) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for sec in _SECTIONS:
        for item in lib.get(sec) or []:
            if not isinstance(item, dict):
                continue
            hid = str(item.get("id") or "").strip()
            if hid and hid not in index:
                index[hid] = item
    return index


def _id_index_for_library(lib: dict[str, Any]) -> dict[str, dict[str, Any]]:
    global _id_index
    if _id_index is None:
        _id_index = _build_id_index(lib)
    return _id_index


def _priority(item: dict[str, Any], season_key: str) -> int:
    raw = item.get("seasons") or ["all"]
    if not isinstance(raw, list):
        raw = [raw]
    tags = {str(x).strip().lower() for x in raw}
    sk = (season_key or "").strip().lower().replace(" ", "_")
    if sk in tags:
        return 3
    if "all" in tags:
        return 2
    return 1


def recommend_sections(
    *,
    season_key: str,
    per_section: int = 5,
    gospel_text: str = "",
    mood_key: str = "",
) -> dict[str, list[dict[str, Any]]]:
    """
    Return hymn suggestions per section (capped at ``per_section``) with id + title for UI.
    Ranked by liturgical fitness (season tags + lyric themes + optional Gospel overlap).
    """
    from services.liturgical_song_fit import rank_songs_for_liturgy

    lib = load_library()
    out: dict[str, list[dict[str, Any]]] = {}
    cap = max(3, min(per_section, 20))
    mk = (mood_key or "").strip().lower() or "reverent"

    for section in ("entrance", "offertory", "communion", "recessional"):
        items: list[dict[str, Any]] = [x for x in (lib.get(section) or []) if isinstance(x, dict)]
        ranked = rank_songs_for_liturgy(
            items,
            season_key=season_key,
            mood_key=mk,
            gospel_text=gospel_text,
            limit=cap,
        )
        picked: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item, _fit in ranked:
            hid = str(item.get("id") or "").strip()
            title = str(item.get("title") or "").strip()
            if not hid or not title or hid in seen:
                continue
            seen.add(hid)
            has_lyrics = bool(str(item.get("lyrics") or "").strip())
            seasons = item.get("seasons") if isinstance(item.get("seasons"), list) else ["all"]
            picked.append(
                {
                    "id": hid,
                    "title": title,
                    "author": str(item.get("author") or "").strip(),
                    "source": "local",
                    "language": str(item.get("language") or "English"),
                    "has_lyrics": has_lyrics,
                    "gospel_moods": gospel_moods_for_song(item),
                    "seasons": [str(s) for s in seasons],
                }
            )
            if len(picked) >= cap:
                break
        out[section] = picked
    # Meditation / Psalms stay in the catalog for explicit slots; never auto-suggest them.
    out["meditation"] = []
    out["psalms"] = []
    return out


def section_candidates(
    *,
    season_key: str,
    section: str,
    limit: int = 40,
    gospel_text: str = "",
    mood_key: str = "",
) -> list[dict[str, Any]]:
    """Return a larger ranked pool for one section (liturgical fitness)."""
    from services.liturgical_song_fit import rank_songs_for_liturgy

    sec = (section or "").strip().lower()
    if sec not in ("entrance", "offertory", "communion", "recessional", "meditation", "psalms"):
        return []
    if sec in ("meditation", "psalms"):
        return []
    items: list[dict[str, Any]] = [x for x in (load_library().get(sec) or []) if isinstance(x, dict)]
    mk = (mood_key or "").strip().lower() or "reverent"
    ranked = rank_songs_for_liturgy(
        items,
        season_key=season_key,
        mood_key=mk,
        gospel_text=gospel_text,
        limit=max(1, limit),
    )
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item, _fit in ranked:
        hid = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        if not hid or not title or hid in seen:
            continue
        seen.add(hid)
        has_lyrics = bool(str(item.get("lyrics") or "").strip())
        seasons = item.get("seasons") if isinstance(item.get("seasons"), list) else ["all"]
        out.append(
            {
                "id": hid,
                "title": title,
                "author": str(item.get("author") or "").strip(),
                "source": "local",
                "language": str(item.get("language") or "English"),
                "has_lyrics": has_lyrics,
                "gospel_moods": gospel_moods_for_song(item),
                "seasons": [str(s) for s in seasons],
                # Keep lyrics off the wire for candidates; fit already used full text.
            }
        )
        if len(out) >= max(1, limit):
            break
    return out


def web_cached_for_section(section: str, limit: int = 40) -> list[dict[str, Any]]:
    """Return cached web-discovered songs applicable to this section."""
    sec = (section or "").strip().lower()
    if sec not in ("entrance", "offertory", "communion", "recessional", "meditation", "psalms"):
        return []
    # Psalms are practice-only — never surface via web hymn cache into Mass suggestions.
    if sec == "psalms":
        return []
    if not _WEB_CACHE_PATH.is_file():
        return []
    try:
        data = json.loads(_WEB_CACHE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        sections = item.get("sections") or []
        if not isinstance(sections, list) or sec not in [str(x).strip().lower() for x in sections]:
            continue
        hid = str(item.get("id") or "").strip()
        title = str(item.get("title") or "").strip()
        if not hid or not title or hid in seen:
            continue
        seen.add(hid)
        out.append(
            {
                "id": hid,
                "title": title,
                "source": "web",
                "language": str(item.get("language") or ""),
                "has_lyrics": bool(str(item.get("lyrics") or "").strip()),
            }
        )
        if len(out) >= max(1, limit):
            break
    return out


def get_hymn(section: str, hymn_id: str) -> Optional[dict[str, Any]]:
    hid = (hymn_id or "").strip()
    sec = (section or "").strip().lower()
    if not hid or sec not in _SECTIONS:
        return None
    lib = load_library()
    indexed = _id_index_for_library(lib).get(hid)
    row: Optional[dict[str, Any]] = None
    if indexed is not None:
        row = indexed
    else:
        for item in lib.get(sec) or []:
            if isinstance(item, dict) and str(item.get("id") or "").strip() == hid:
                row = item
                break
    if row is not None:
        # Prefer live normalized lyrics so Render workers don't serve a stale
        # in-memory catalog blob after another instance updates Supabase.
        try:
            from services.hymn_normalized_store import fetch_lyrics_from_normalized

            live = fetch_lyrics_from_normalized(hid)
            if live is not None and str(live).strip():
                if str(row.get("lyrics") or "") != live:
                    refreshed = dict(row)
                    refreshed["lyrics"] = live
                    return refreshed
        except Exception:
            pass
        return row
    # Fallback: web-discovered hymns cached during preview.
    if hid.startswith("web_") and _WEB_CACHE_PATH.is_file():
        try:
            data = json.loads(_WEB_CACHE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
        for item in data.get("items") or []:
            if isinstance(item, dict) and str(item.get("id") or "").strip() == hid:
                if str(item.get("lyrics") or "").strip():
                    return item
                return None
    return None
