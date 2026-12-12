"""Song catalog helpers for section-based hymn library storage."""

from __future__ import annotations

import copy
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from services.gospel_mood import gospel_moods_for_song, normalize_gospel_moods
from services.hymn_catalog_store import (
    catalog_library_path,
    catalog_revision,
    catalog_sections,
    load_catalog_dict,
    save_catalog_dict,
)
from services.hymn_library import invalidate_library_cache
from services.platform_cache import cache_delete, cache_get_json, cache_set_json

logger = logging.getLogger(__name__)

# Undo window for bulk TXT/RTF imports (overwrite + newly created songs).
_IMPORT_UNDO_TTL_S = 30 * 60
_IMPORT_UNDO_KEY_PREFIX = "verbum:song_import_undo:"
_IMPORT_UNDO_LATEST_PREFIX = "verbum:song_import_undo_latest:"

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_LIBRARY_PATH = catalog_library_path()
_SECTIONS = catalog_sections()
_PART_MAP = {
    "entrance": "entrance",
    "offertory": "offertory",
    "communion": "communion",
    "recessional": "recessional",
    "meditation": "meditation",
    "psalms": "psalms",
}

# Cache key: include_inferred_moods → (monotonic_ts, revision, payload)
_catalog_api_cache: dict[bool, tuple[float, str, dict[str, list[dict[str, Any]]]]] = {}
_CATALOG_API_TTL_S = 120.0
_catalog_lite_bytes: Optional[bytes] = None
_catalog_lite_etag: str = ""
_catalog_lite_mtime: float = 0.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_HOSTS = frozenset({
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
})


def parse_youtube_video_id(value: str) -> Optional[str]:
    """Extract an 11-character YouTube video id from a URL, yt: prefix, or bare id."""
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.lower().startswith("yt:"):
        raw = raw[3:].strip()
    if _YT_ID_RE.fullmatch(raw):
        return raw
    lowered = raw.lower()
    if "://" not in raw and (
        lowered.startswith("youtube.com")
        or lowered.startswith("youtu.be")
        or lowered.startswith("m.youtube.com")
        or lowered.startswith("music.youtube.com")
        or lowered.startswith("www.youtube.com")
    ):
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = str(parsed.hostname or "").lower()
    if host not in _YT_HOSTS:
        return None
    if host.endswith("youtu.be"):
        cand = parsed.path.strip("/").split("/", 1)[0]
        return cand if _YT_ID_RE.fullmatch(cand) else None
    qs = parse_qs(parsed.query)
    vid = (qs.get("v") or [""])[0].strip()
    if _YT_ID_RE.fullmatch(vid):
        return vid
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0] in {"embed", "shorts", "live", "v"}:
        cand = parts[1]
        return cand if _YT_ID_RE.fullmatch(cand) else None
    return None


def _media_basename_is_file(basename: str) -> bool:
    base = str(basename or "").strip()
    if not base or base.lower().startswith("yt:"):
        return False
    # Real library uploads / downloads — never collapse these into a YouTube-only ref.
    return "." in base.split("/")[-1]


def normalize_song_media_ref(raw: Any) -> Optional[dict[str, str]]:
    """Normalize a catalog media link (library file or YouTube URL).

    File refs (mp3/mp4/…) may include optional youtube_id provenance without
    becoming a YouTube practice link. YouTube-only refs use source=youtube /
    basename yt:<id>.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        yt = parse_youtube_video_id(raw)
        if yt:
            return {
                "basename": "yt:" + yt,
                "display_name": "YouTube",
                "source": "youtube",
                "youtube_id": yt,
                "youtube_url": "https://www.youtube.com/watch?v=" + yt,
            }
        basename = raw.strip()
        if not basename:
            return None
        return {"basename": basename[:180], "display_name": basename[:240]}
    if not isinstance(raw, dict):
        return None

    source = str(raw.get("source") or "").strip().lower()
    basename = str(raw.get("basename") or "").strip()
    if source == "preview" or _media_basename_is_file(basename):
        display = str(raw.get("display_name") or "").strip() or basename
        out: dict[str, str] = {
            "basename": basename[:180],
            "display_name": display[:240],
        }
        if source == "preview":
            out["source"] = "preview"
        yt = parse_youtube_video_id(
            str(raw.get("youtube_id") or "") or str(raw.get("youtube_url") or "")
        )
        if yt:
            out["youtube_id"] = yt
            out["youtube_url"] = "https://www.youtube.com/watch?v=" + yt
        return out

    yt = parse_youtube_video_id(
        str(raw.get("youtube_id") or "")
        or str(raw.get("youtube_url") or "")
        or str(raw.get("url") or "")
        or (basename if source == "youtube" else "")
    )
    if not yt and basename.lower().startswith("yt:"):
        yt = parse_youtube_video_id(basename[3:])
    if yt and (source == "youtube" or basename.lower().startswith("yt:") or not basename):
        display = str(raw.get("display_name") or "").strip() or "YouTube"
        return {
            "basename": "yt:" + yt,
            "display_name": display[:240],
            "source": "youtube",
            "youtube_id": yt,
            "youtube_url": "https://www.youtube.com/watch?v=" + yt,
        }
    if not basename:
        return None
    display = str(raw.get("display_name") or "").strip() or basename
    return {"basename": basename[:180], "display_name": display[:240]}


def normalize_audio_preview_ref(raw: Any) -> Optional[dict[str, Any]]:
    """Normalize a short practice clip attached to a catalog song."""
    if not isinstance(raw, dict):
        return None
    basename = str(raw.get("basename") or "").strip()
    if not basename or basename.lower().startswith("yt:"):
        return None
    try:
        duration = int(round(float(raw.get("duration_sec") or 10)))
    except (TypeError, ValueError):
        duration = 10
    duration = max(5, min(10, duration))
    try:
        start = float(raw.get("start_sec") or 0)
    except (TypeError, ValueError):
        start = 0.0
    display = str(raw.get("display_name") or "").strip() or f"{duration}s preview"
    out: dict[str, Any] = {
        "basename": basename[:180],
        "display_name": display[:240],
        "duration_sec": duration,
        "start_sec": round(max(0.0, start), 2),
        "source": "preview",
    }
    method = str(raw.get("method") or "").strip()
    if method:
        out["method"] = method[:40]
    yt = parse_youtube_video_id(str(raw.get("youtube_id") or raw.get("youtube_url") or ""))
    if yt:
        out["youtube_id"] = yt
        out["youtube_url"] = "https://www.youtube.com/watch?v=" + yt
    return out


def _apply_song_media_fields(
    target: dict[str, Any],
    *,
    audio_media: Any = ...,
    video_media: Any = ...,
    audio_preview: Any = ...,
) -> None:
    if audio_media is not ...:
        ref = normalize_song_media_ref(audio_media)
        if ref:
            target["audio_media"] = ref
        elif "audio_media" in target:
            del target["audio_media"]
    if video_media is not ...:
        ref = normalize_song_media_ref(video_media)
        if ref:
            target["video_media"] = ref
        elif "video_media" in target:
            del target["video_media"]
    if audio_preview is not ...:
        ref = normalize_audio_preview_ref(audio_preview)
        if ref:
            target["audio_preview"] = ref
        elif "audio_preview" in target:
            del target["audio_preview"]


def _stamp_song_timestamps(row: dict[str, Any], *, is_new: bool) -> None:
    """Set added_at (create) and updated_at (always) on a catalog song row."""
    now = _now_iso()
    if is_new or not str(row.get("added_at") or "").strip():
        row["added_at"] = now
    row["updated_at"] = now


def _invalidate_catalog_api_cache() -> None:
    global _catalog_lite_bytes, _catalog_lite_etag, _catalog_lite_mtime
    _catalog_api_cache.clear()
    _catalog_lite_bytes = None
    _catalog_lite_etag = ""
    _catalog_lite_mtime = 0.0


def _explicit_gospel_moods(item: dict[str, Any]) -> list[str]:
    return normalize_gospel_moods(item.get("gospel_moods"))


def _blank_library() -> dict[str, list[dict[str, Any]]]:
    return {k: [] for k in _SECTIONS}


def load_catalog() -> dict[str, list[dict[str, Any]]]:
    return load_catalog_dict()


def save_catalog(
    data: dict[str, list[dict[str, Any]]],
    *,
    updated_by: str | None = None,
    sync_song_ids: set[str] | frozenset[str] | None = None,
    sync_lyrics: bool = True,
    delete_song_ids: set[str] | frozenset[str] | None = None,
) -> None:
    save_catalog_dict(
        data,
        updated_by=updated_by,
        sync_song_ids=sync_song_ids,
        sync_lyrics=sync_lyrics,
        delete_song_ids=delete_song_ids,
    )
    invalidate_library_cache()
    _invalidate_catalog_api_cache()


def make_song_id(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (title or "").strip().lower()).strip("_")
    if not slug:
        slug = "song"
    return slug[:72]


def format_song_title_case(title: str) -> str:
    text = " ".join(str(title or "").split())
    if not text:
        return ""
    return " ".join(part.capitalize() for part in text.split(" "))


def _capitalize_first_alpha(token: str) -> str:
    """Uppercase the first alphabetic character of an already-lowercased token."""
    if not token:
        return token
    for i, ch in enumerate(token):
        if ch.isalpha():
            return token[:i] + ch.upper() + token[i + 1 :]
    return token


def format_lyrics_first_letters(lyrics: str) -> str:
    """
    Premiumize lyric text in two steps so nothing is left out:
      1) lowercase the entire text
      2) uppercase the first letter of every word on every line
    Preserves newlines and leading indent.
    """
    text = str(lyrics or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return text.strip()
    # Step 1 — lowercase everything first.
    text = text.lower()
    out_lines: list[str] = []
    for line in text.split("\n"):
        if not line.strip():
            out_lines.append("")
            continue
        lead_len = len(line) - len(line.lstrip(" \t"))
        lead = line[:lead_len]
        body = line[lead_len:]
        # Step 2 — uppercase the first letter of each word.
        parts = body.split(" ")
        out_lines.append(lead + " ".join(_capitalize_first_alpha(p) for p in parts))
    return "\n".join(out_lines).strip()


_CHORUS_HEADER_RE = re.compile(
    r"^([\[(]?\s*)chorus(\s*[\w\d.-]*)?(\s*[\])]?\s*[:.)-]?)\s*$",
    re.IGNORECASE,
)


def normalize_lyric_section_headers(lyrics: str) -> str:
    """Keep Verse 1/2/3; collapse Chorus 1/2/3 (and Refrain N) to plain Chorus/Refrain."""
    text = str(lyrics or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return text.strip()
    out: list[str] = []
    for line in text.split("\n"):
        stripped = line.strip()
        m = _CHORUS_HEADER_RE.match(stripped)
        if m:
            # Preserve bracket style if present: [Chorus] / (Chorus) / Chorus
            open_b = (m.group(1) or "").strip()
            close_b = (m.group(3) or "").strip()
            if open_b.startswith("[") or close_b.startswith("]"):
                out.append("[Chorus]")
            elif open_b.startswith("(") or close_b.startswith(")"):
                out.append("(Chorus)")
            else:
                out.append("Chorus")
            continue
        out.append(line.rstrip())
    return "\n".join(out).replace("\n\n\n", "\n\n").strip()


def polish_lyrics_text(lyrics: str) -> str:
    """Section breaks + header cleanup + first-letter capitalization for saved lyrics."""
    from services.mass_text_format import ensure_lyric_section_breaks

    spaced = ensure_lyric_section_breaks(lyrics)
    return format_lyrics_first_letters(normalize_lyric_section_headers(spaced))


def reformat_all_catalog_lyrics(*, updated_by: str | None = None) -> dict[str, Any]:
    """
    Scan every catalog song and rewrite lyrics with polished casing / chorus headers.
    Persists via save_catalog (local + Supabase when configured).
    """
    data = load_catalog()
    changed_ids: set[str] = set()
    scanned = 0
    updated = 0
    skipped_empty = 0
    per_section: dict[str, int] = {}

    for sec in _SECTIONS:
        rows = data.get(sec) or []
        local = 0
        for item in rows:
            if not isinstance(item, dict):
                continue
            hid = str(item.get("id") or "").strip()
            raw = str(item.get("lyrics") or "")
            if not raw.strip():
                skipped_empty += 1
                continue
            scanned += 1
            polished = polish_lyrics_text(raw)
            if polished == raw.replace("\r\n", "\n").replace("\r", "\n").strip():
                continue
            item["lyrics"] = polished
            updated += 1
            local += 1
            if hid:
                changed_ids.add(hid)
        if local:
            per_section[sec] = local

    if changed_ids:
        # updated_by must be a UUID when set (Supabase column); omit for batch jobs.
        save_catalog(data, updated_by=updated_by, sync_song_ids=changed_ids)

    return {
        "ok": True,
        "scanned": scanned,
        "updated": updated,
        "skipped_empty": skipped_empty,
        "per_section": per_section,
        "song_ids": sorted(changed_ids),
    }


def import_titles(grouped_titles: dict[str, list[str]]) -> dict[str, Any]:
    """Upsert section-grouped song titles into the local hymn catalog."""
    data = load_catalog()
    added = 0
    existing = 0
    per_section: dict[str, int] = {}
    for sec, titles in grouped_titles.items():
        section = str(sec).strip().lower()
        if section not in _SECTIONS:
            continue
        rows = data[section]
        by_title = {str(r.get("title") or "").strip().lower(): r for r in rows}
        by_id = {str(r.get("id") or "").strip(): r for r in rows}
        local_added = 0
        for t in titles or []:
            title = str(t).strip()
            if not title:
                continue
            ttl = title.lower()
            if ttl in by_title:
                existing += 1
                continue
            hid_base = make_song_id(title)
            hid = hid_base
            n = 2
            while hid in by_id:
                hid = f"{hid_base}_{n}"
                n += 1
            row = {
                "id": hid,
                "title": title,
                "author": "",
                "language": "English",
                "seasons": ["all"],
                "lyrics": "",
            }
            rows.append(row)
            by_title[ttl] = row
            by_id[hid] = row
            added += 1
            local_added += 1
        per_section[section] = local_added
    save_catalog(data)
    return {"added": added, "existing": existing, "per_section": per_section}


def import_song_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Import rows in the shape:
      {"title": str, "language": str, "mass_part": [str, ...]}
    Ignore duplicates by title (global, case-insensitive).
    """
    data = load_catalog()
    all_titles = set()
    for sec in _SECTIONS:
        for item in data.get(sec, []):
            all_titles.add(str(item.get("title") or "").strip().lower())

    added = 0
    existing = 0
    per_section: dict[str, int] = {k: 0 for k in _SECTIONS}

    # id index for uniqueness
    by_id = set()
    for sec in _SECTIONS:
        for item in data.get(sec, []):
            by_id.add(str(item.get("id") or "").strip())

    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        ttl = title.lower()
        if ttl in all_titles:
            existing += 1
            continue
        language = str(raw.get("language") or "English").strip() or "English"
        parts = raw.get("mass_part") or []
        if not isinstance(parts, list):
            parts = [parts]
        sections: list[str] = []
        for p in parts:
            key = str(p or "").strip().lower()
            sec = _PART_MAP.get(key)
            if sec and sec not in sections:
                sections.append(sec)
        if not sections:
            continue

        hid_base = make_song_id(title)
        hid = hid_base
        n = 2
        while hid in by_id:
            hid = f"{hid_base}_{n}"
            n += 1
        by_id.add(hid)

        row = {
            "id": hid,
            "title": title,
            "author": "",
            "language": language,
            "seasons": ["all"],
            "lyrics": "",
        }
        for sec in sections:
            data[sec].append(dict(row))
            per_section[sec] += 1
        all_titles.add(ttl)
        added += 1

    save_catalog(data)
    return {"added": added, "existing": existing, "per_section": per_section}


def update_lyrics(section: str, hymn_id: str, lyrics: str, source_link: str = "") -> bool:
    """Store fetched lyrics for a section/id pair."""
    sec = (section or "").strip().lower()
    hid = (hymn_id or "").strip()
    lyr = (lyrics or "").strip()
    if sec not in _SECTIONS or not hid or not lyr:
        return False
    data = load_catalog()
    changed = False
    for item in data.get(sec) or []:
        if str(item.get("id") or "").strip() != hid:
            continue
        item["lyrics"] = polish_lyrics_text(lyr)
        if source_link:
            item["text_link"] = source_link
        changed = True
        break
    if changed:
        save_catalog(data)
    return changed


def _normalize_catalog_seasons(raw: list[str] | None) -> list[str]:
    allowed = {
        "all",
        "ordinary_time",
        "advent",
        "christmas",
        "lent",
        "easter",
        "pentecost",
    }
    aliases = {"ordinary": "ordinary_time", "ot": "ordinary_time"}
    out: list[str] = []
    for item in raw or []:
        key = re.sub(r"[\s-]+", "_", str(item or "").strip().lower())
        key = aliases.get(key, key)
        if key == "ordinary":
            key = "ordinary_time"
        if key in allowed and key not in out:
            out.append(key)
    return out or ["all"]


def save_lyrics_song(
    *,
    title: str,
    lyrics: str,
    sections: list[str],
    language: str = "English",
    author: str = "",
    gospel_moods: list[str] | None = None,
    seasons: list[str] | None = None,
    audio_media: Any = ...,
    video_media: Any = ...,
    audio_preview: Any = ...,
    updated_by: str | None = None,
) -> dict[str, Any]:
    """Upsert a full lyric text into one or more local hymn catalog sections."""
    clean_title = format_song_title_case(str(title or ""))
    clean_lyrics = polish_lyrics_text(str(lyrics or ""))
    if not clean_title or not clean_lyrics:
        return {"ok": False, "error": "Song title and lyrics are required."}

    wanted = []
    for raw in sections or []:
        sec = str(raw or "").strip().lower()
        if sec in _SECTIONS and sec not in wanted:
            wanted.append(sec)
    if not wanted:
        wanted = ["meditation"]

    season_tags = _normalize_catalog_seasons(seasons) if seasons is not None else None

    data = load_catalog()
    hid_base = make_song_id(clean_title)
    updated: list[str] = []
    created: list[str] = []
    canonical_ids: set[str] = set()
    primary_row: dict[str, Any] | None = None

    for sec in wanted:
        rows = data[sec]
        target = None
        for row in rows:
            row_title = str(row.get("title") or "").strip().lower()
            row_id = str(row.get("id") or "").strip()
            if row_title == clean_title.lower() or row_id == hid_base:
                target = row
                break

        if target is None:
            existing_ids = {str(row.get("id") or "").strip() for row in rows}
            hid = hid_base
            n = 2
            while hid in existing_ids:
                hid = f"{hid_base}_{n}"
                n += 1
            target = {
                "id": hid,
                "title": clean_title,
                "author": "",
                "language": str(language or "English").strip() or "English",
                "seasons": season_tags if season_tags is not None else ["all"],
            }
            rows.append(target)
            created.append(sec)
        else:
            updated.append(sec)

        target["lyrics"] = clean_lyrics
        target["source"] = "lyrics_dashboard"
        _stamp_song_timestamps(target, is_new=(sec in created))
        auth = str(author or "").strip()
        if auth:
            target["author"] = auth
        lang = str(language or "").strip()
        if lang:
            target["language"] = lang
        if season_tags is not None:
            target["seasons"] = season_tags
        if gospel_moods is not None:
            moods = normalize_gospel_moods(gospel_moods)
            if moods:
                target["gospel_moods"] = moods
            elif "gospel_moods" in target:
                del target["gospel_moods"]
        _apply_song_media_fields(
            target,
            audio_media=audio_media,
            video_media=video_media,
            audio_preview=audio_preview,
        )
        row_id = str(target.get("id") or "").strip()
        if row_id:
            canonical_ids.add(row_id)
        if primary_row is None:
            primary_row = target

    title_key = clean_title.lower()
    for sec in _SECTIONS:
        if sec in wanted:
            continue
        kept: list[dict[str, Any]] = []
        for row in data.get(sec) or []:
            if not isinstance(row, dict):
                continue
            row_title = str(row.get("title") or "").strip().lower()
            row_id = str(row.get("id") or "").strip()
            if row_title == title_key or row_id in canonical_ids or row_id == hid_base:
                continue
            kept.append(row)
        data[sec] = kept

    save_catalog(data, updated_by=updated_by, sync_song_ids=canonical_ids)
    try:
        from services.parish_hymn_overrides import clear_stale_overrides_for_hymns

        stamp = ""
        if primary_row and isinstance(primary_row, dict):
            stamp = str(primary_row.get("updated_at") or "").strip()
        clear_stale_overrides_for_hymns(canonical_ids, newer_than=stamp or None)
    except Exception:
        pass
    first_id = ""
    primary_section = wanted[0] if wanted else ""
    primary: dict[str, Any] | None = primary_row
    for sec in wanted:
        for row in data.get(sec) or []:
            if str(row.get("title") or "").strip().lower() == clean_title.lower():
                first_id = str(row.get("id") or "")
                primary_section = sec
                primary = row
                break
        if first_id:
            break
    return {
        "ok": True,
        "title": clean_title,
        "id": first_id,
        "section": primary_section,
        "sections": wanted,
        "created": created,
        "updated": updated,
        "audio_media": normalize_song_media_ref((primary or {}).get("audio_media")),
        "video_media": normalize_song_media_ref((primary or {}).get("video_media")),
        "audio_preview": normalize_audio_preview_ref((primary or {}).get("audio_preview")),
    }


def find_catalog_row_by_id(hymn_id: str) -> tuple[Optional[str], Optional[dict[str, Any]]]:
    """Return (section, row) for the first catalog entry with this id, or (None, None)."""
    hid = str(hymn_id or "").strip()
    if not hid:
        return None, None
    data = load_catalog()
    for sec in _SECTIONS:
        for row in data.get(sec) or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("id") or "").strip() == hid:
                return sec, row
    return None, None


def find_catalog_matches_by_title(title: str, *, limit: int = 8) -> list[dict[str, Any]]:
    """Find global catalog songs whose title matches (exact, then fuzzy contains)."""
    clean = format_song_title_case(str(title or "")).strip()
    if not clean:
        return []
    key = clean.lower()
    slug = make_song_id(clean)
    data = load_catalog()
    exact: list[dict[str, Any]] = []
    fuzzy: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sec in _SECTIONS:
        for row in data.get(sec) or []:
            if not isinstance(row, dict):
                continue
            hid = str(row.get("id") or "").strip()
            row_title = str(row.get("title") or "").strip()
            if not hid or not row_title:
                continue
            dedupe = f"{sec}:{hid}"
            if dedupe in seen:
                continue
            row_key = row_title.lower()
            match_type = None
            if row_key == key or hid == slug:
                match_type = "exact"
            elif key in row_key or row_key in key:
                match_type = "similar"
            if not match_type:
                continue
            seen.add(dedupe)
            item = {
                "id": hid,
                "title": row_title,
                "section": sec,
                "match": match_type,
                "has_lyrics": bool(str(row.get("lyrics") or "").strip()),
            }
            if match_type == "exact":
                exact.append(item)
            else:
                fuzzy.append(item)
    return (exact + fuzzy)[: max(1, limit)]


def catalog_for_api(*, include_inferred_moods: bool = False) -> dict[str, list[dict[str, Any]]]:
    now = time.monotonic()
    revision = catalog_revision()
    cached = _catalog_api_cache.get(include_inferred_moods)
    if (
        cached
        and now - cached[0] < _CATALOG_API_TTL_S
        and cached[1] == revision
    ):
        return cached[2]

    data = load_catalog()
    out: dict[str, list[dict[str, Any]]] = {}
    for sec in _SECTIONS:
        rows: list[dict[str, Any]] = []
        for item in data.get(sec) or []:
            if not isinstance(item, dict):
                continue
            hid = str(item.get("id") or "").strip()
            title = str(item.get("title") or "").strip()
            if not hid or not title:
                continue
            moods = (
                gospel_moods_for_song(item)
                if include_inferred_moods
                else _explicit_gospel_moods(item)
            )
            seasons_raw = item.get("seasons") if isinstance(item.get("seasons"), list) else ["all"]
            seasons = _normalize_catalog_seasons([str(s) for s in seasons_raw])
            rows.append(
                {
                    "id": hid,
                    "title": title,
                    "author": str(item.get("author") or "").strip(),
                    "language": str(item.get("language") or "").strip(),
                    "has_lyrics": bool(str(item.get("lyrics") or "").strip()),
                    "updated_at": str(item.get("updated_at") or "").strip(),
                    "gospel_moods": moods,
                    "seasons": seasons,
                    "audio_media": normalize_song_media_ref(item.get("audio_media")),
                    "video_media": normalize_song_media_ref(item.get("video_media")),
                    "audio_preview": normalize_audio_preview_ref(item.get("audio_preview")),
                }
            )
        out[sec] = rows
    _catalog_api_cache[include_inferred_moods] = (now, revision, out)
    return out


def catalog_lite_response() -> tuple[bytes, str]:
    """Pre-serialized lite catalog JSON + weak ETag (by catalog revision)."""
    global _catalog_lite_bytes, _catalog_lite_etag, _catalog_lite_mtime
    revision = catalog_revision()
    revision_key = hash(revision)
    if _catalog_lite_bytes is not None and revision_key == _catalog_lite_mtime:
        return _catalog_lite_bytes, _catalog_lite_etag
    payload = {"ok": True, "catalog": catalog_for_api(include_inferred_moods=True)}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # v4: lite catalog includes seasons for liturgical client ranking
    etag = f'W/"cat-lite-v4-{revision_key}-{len(body)}"'
    _catalog_lite_bytes = body
    _catalog_lite_etag = etag
    _catalog_lite_mtime = revision_key
    return body, etag


def update_catalog_song(
    *,
    section: str,
    hymn_id: str,
    title: Optional[str] = None,
    author: Optional[str] = None,
    lyrics: Optional[str] = None,
    language: Optional[str] = None,
    gospel_moods: Optional[list[str]] = None,
    audio_media: Any = ...,
    video_media: Any = ...,
    audio_preview: Any = ...,
    new_section: Optional[str] = None,
    updated_by: str | None = None,
) -> dict[str, Any]:
    sec = (section or "").strip().lower()
    hid = (hymn_id or "").strip()
    target_sec = (new_section or sec).strip().lower()
    if hid and sec not in _SECTIONS:
        # Allow callers that only know the id — resolve section from catalog.
        found_sec, _found = find_catalog_row_by_id(hid)
        if found_sec:
            sec = found_sec
    if sec not in _SECTIONS or not hid:
        return {"ok": False, "error": "Invalid section or id."}
    if target_sec not in _SECTIONS:
        return {"ok": False, "error": "Invalid target section."}
    data = load_catalog()
    item: dict[str, Any] | None = None
    source_sec = sec
    for candidate in data.get(sec) or []:
        if str(candidate.get("id") or "").strip() == hid:
            item = candidate
            break
    if item is None:
        found_sec, found_row = find_catalog_row_by_id(hid)
        if found_sec and found_row:
            item = found_row
            source_sec = found_sec
    if item is None:
        return {"ok": False, "error": "Song not found."}

    if title is not None:
        nt = format_song_title_case(str(title))
        if nt:
            item["title"] = nt
    if author is not None:
        item["author"] = str(author).strip()
    if lyrics is not None:
        item["lyrics"] = polish_lyrics_text(str(lyrics))
    if language is not None and str(language).strip():
        item["language"] = str(language).strip()
    if gospel_moods is not None:
        moods = normalize_gospel_moods(gospel_moods)
        if moods:
            item["gospel_moods"] = moods
        elif "gospel_moods" in item:
            del item["gospel_moods"]
    _apply_song_media_fields(
        item,
        audio_media=audio_media,
        video_media=video_media,
        audio_preview=audio_preview,
    )
    _stamp_song_timestamps(item, is_new=False)

    moved = False
    if target_sec != source_sec:
        # Remove from every section (dedupe), then place in target.
        for s in _SECTIONS:
            rows = data.get(s) or []
            data[s] = [r for r in rows if str(r.get("id") or "").strip() != hid]
        data.setdefault(target_sec, []).append(item)
        moved = True
    else:
        # Ensure the mutated dict is the one sitting in the catalog list.
        rows = data.get(source_sec) or []
        for idx, row in enumerate(rows):
            if str(row.get("id") or "").strip() == hid:
                rows[idx] = item
                break

    save_catalog(
        data,
        updated_by=updated_by,
        sync_song_ids={hid},
        sync_lyrics=lyrics is not None,
    )
    if lyrics is not None:
        try:
            from services.parish_hymn_overrides import clear_stale_overrides_for_hymns

            clear_stale_overrides_for_hymns(
                {hid},
                newer_than=str(item.get("updated_at") or "").strip() or None,
            )
        except Exception:
            pass
    return {
        "ok": True,
        "section": target_sec,
        "moved": moved,
        "audio_media": normalize_song_media_ref(item.get("audio_media")),
        "video_media": normalize_song_media_ref(item.get("video_media")),
        "audio_preview": normalize_audio_preview_ref(item.get("audio_preview")),
    }


def move_catalog_songs(
    items: list[dict[str, Any]],
    *,
    target_section: str,
    updated_by: str | None = None,
) -> dict[str, Any]:
    """Move many catalog songs into ``target_section`` (superadmin bulk action)."""
    target = (target_section or "").strip().lower()
    if target not in _SECTIONS:
        return {"ok": False, "error": "Invalid target section."}
    wanted: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        hid = str(raw.get("id") or "").strip()
        if not hid or hid in seen:
            continue
        seen.add(hid)
        wanted.append(hid)
    if not wanted:
        return {"ok": False, "error": "No songs selected."}

    data = load_catalog()
    moved: list[dict[str, str]] = []
    missing: list[str] = []
    for hid in wanted:
        found_sec: str | None = None
        found_row: dict[str, Any] | None = None
        for sec in _SECTIONS:
            for row in data.get(sec) or []:
                if isinstance(row, dict) and str(row.get("id") or "").strip() == hid:
                    found_sec = sec
                    found_row = row
                    break
            if found_row is not None:
                break
        if not found_row or not found_sec:
            missing.append(hid)
            continue
        if found_sec == target:
            continue
        for sec in _SECTIONS:
            rows = data.get(sec) or []
            data[sec] = [r for r in rows if str(r.get("id") or "").strip() != hid]
        _stamp_song_timestamps(found_row, is_new=False)
        data.setdefault(target, []).append(found_row)
        moved.append({"id": hid, "from": found_sec, "to": target})

    if not moved and missing and len(missing) == len(wanted):
        return {"ok": False, "error": "Songs not found.", "missing": missing}

    if moved:
        save_catalog(
            data,
            updated_by=updated_by,
            sync_song_ids={m["id"] for m in moved},
            sync_lyrics=False,
        )
    return {
        "ok": True,
        "moved": moved,
        "missing": missing,
        "target_section": target,
        "count": len(moved),
    }


def delete_catalog_songs(
    items: list[dict[str, Any]],
    *,
    updated_by: str | None = None,
) -> dict[str, Any]:
    """Delete many catalog songs by id (superadmin bulk action)."""
    wanted: list[str] = []
    seen: set[str] = set()
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        hid = str(raw.get("id") or "").strip()
        if not hid or hid in seen:
            continue
        seen.add(hid)
        wanted.append(hid)
    if not wanted:
        return {"ok": False, "error": "No songs selected."}

    data = load_catalog()
    removed: list[str] = []
    for hid in wanted:
        hit = False
        for sec in _SECTIONS:
            rows = data.get(sec) or []
            kept = [r for r in rows if str(r.get("id") or "").strip() != hid]
            if len(kept) != len(rows):
                data[sec] = kept
                hit = True
        if hit:
            removed.append(hid)
    if not removed:
        return {"ok": False, "error": "Songs not found."}
    save_catalog(
        data,
        updated_by=updated_by,
        sync_song_ids=set(),
        delete_song_ids=set(removed),
    )
    return {"ok": True, "removed": removed, "count": len(removed)}


def delete_catalog_song(
    *,
    section: str,
    hymn_id: str,
    updated_by: str | None = None,
) -> dict[str, Any]:
    sec = (section or "").strip().lower()
    hid = (hymn_id or "").strip()
    if not hid:
        return {"ok": False, "error": "Invalid section or id."}
    data = load_catalog()
    removed_from: list[str] = []
    sections = [sec] if sec in _SECTIONS else []
    for other in _SECTIONS:
        if other not in sections:
            sections.append(other)
    for s in sections:
        rows = data.get(s) or []
        new_rows = [r for r in rows if str(r.get("id") or "").strip() != hid]
        if len(new_rows) != len(rows):
            data[s] = new_rows
            removed_from.append(s)
    if not removed_from:
        return {"ok": False, "error": "Song not found."}
    save_catalog(
        data,
        updated_by=updated_by,
        sync_song_ids=set(),
        delete_song_ids={hid},
    )
    return {"ok": True, "removed_from": removed_from}


def import_verbum_songs_from_txt(
    text: str,
    *,
    save: bool = False,
    on_duplicate: str = "overwrite",
    updated_by: str | None = None,
) -> dict[str, Any]:
    """Parse Verbum .txt song catalog; optionally upsert each song into the library.

    ``on_duplicate``: ``overwrite`` (default) updates matching title/id;
    ``skip`` leaves existing catalog rows unchanged.
    """
    from services.verbum_song_txt import parse_verbum_song_txt

    dup_mode = str(on_duplicate or "overwrite").strip().lower()
    if dup_mode not in {"overwrite", "skip"}:
        dup_mode = "overwrite"

    parsed = parse_verbum_song_txt(text)
    if not parsed.get("ok"):
        return {
            "ok": False,
            "error": (parsed.get("errors") or ["Could not parse Verbum song .txt."])[0],
            "errors": parsed.get("errors") or [],
            "songs": [],
            "saved": 0,
            "created": 0,
            "updated": 0,
            "skipped": 0,
            "duplicates": 0,
            "failed": [],
        }

    data = load_catalog()
    songs = list(parsed.get("songs") or [])

    def _find_existing(title: str, hid: str) -> tuple[str, dict[str, Any]] | None:
        title_key = title.strip().lower()
        for sec in _SECTIONS:
            for row in data.get(sec) or []:
                if not isinstance(row, dict):
                    continue
                row_title = str(row.get("title") or "").strip().lower()
                row_id = str(row.get("id") or "").strip()
                if (title_key and row_title == title_key) or (hid and row_id == hid):
                    return sec, row
        return None

    annotated: list[dict[str, Any]] = []
    duplicate_titles: list[str] = []
    for song in songs:
        clean_title = format_song_title_case(str(song.get("title") or ""))
        hid_base = make_song_id(clean_title) if clean_title else ""
        hit = _find_existing(clean_title, hid_base) if clean_title else None
        row = dict(song)
        row["title"] = clean_title or str(song.get("title") or "")
        if hit:
            exist_sec, exist_row = hit
            row["exists"] = True
            row["existing_section"] = exist_sec
            row["existing_id"] = str(exist_row.get("id") or "")
            duplicate_titles.append(row["title"])
        else:
            row["exists"] = False
            row["existing_section"] = ""
            row["existing_id"] = ""
        annotated.append(row)

    out: dict[str, Any] = {
        "ok": True,
        "format": "verbum",
        "count": len(annotated),
        "songs": annotated,
        "errors": list(parsed.get("errors") or []),
        "duplicates": len(duplicate_titles),
        "duplicate_titles": duplicate_titles[:40],
        "on_duplicate": dup_mode,
        "saved": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "failed": [],
        "results": [],
    }
    if not save:
        return out

    created = 0
    updated = 0
    skipped = 0
    results: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    sync_ids: set[str] = set()
    undo_items: list[dict[str, Any]] = []

    for song in annotated:
        clean_title = format_song_title_case(str(song.get("title") or ""))
        clean_lyrics = polish_lyrics_text(str(song.get("lyrics") or ""))
        if not clean_title or not clean_lyrics:
            failed.append(
                {
                    "title": song.get("title"),
                    "error": "Song title and lyrics are required.",
                }
            )
            continue

        section = str(song.get("section") or "meditation").strip().lower()
        if section not in _SECTIONS:
            section = "meditation"
        language = str(song.get("language") or "Tagalog").strip() or "Tagalog"
        author = str(song.get("author") or "").strip()
        moods = normalize_gospel_moods(song.get("gospel_moods"))
        season_tags = _normalize_catalog_seasons(list(song.get("seasons") or ["all"]))

        hid_base = make_song_id(clean_title)
        hit = _find_existing(clean_title, hid_base)

        if hit and dup_mode == "skip":
            exist_sec, exist_row = hit
            skipped += 1
            results.append(
                {
                    "title": clean_title,
                    "id": str(exist_row.get("id") or ""),
                    "section": exist_sec,
                    "created": False,
                    "updated": False,
                    "skipped": True,
                }
            )
            continue

        # Snapshot existing row before overwrite/move so Undo can restore it.
        prior_snapshot: dict[str, Any] | None = None
        prior_section = ""
        if hit:
            exist_sec, exist_row = hit
            prior_section = exist_sec
            prior_snapshot = copy.deepcopy(exist_row)

        rows = data[section]
        target = None
        if hit:
            exist_sec, exist_row = hit
            if exist_sec == section:
                target = exist_row
            else:
                # Move: drop from old section, reuse id in new section.
                old_id = str(exist_row.get("id") or "").strip()
                data[exist_sec] = [
                    r
                    for r in (data.get(exist_sec) or [])
                    if not isinstance(r, dict)
                    or str(r.get("id") or "").strip() != old_id
                ]
                target = dict(exist_row)
                rows.append(target)

        is_new = target is None
        if target is None:
            existing_ids = {str(row.get("id") or "").strip() for row in rows}
            hid = hid_base
            n = 2
            while hid in existing_ids:
                hid = f"{hid_base}_{n}"
                n += 1
            target = {
                "id": hid,
                "title": clean_title,
                "author": author,
                "language": language,
                "seasons": season_tags,
            }
            rows.append(target)
            created += 1
        else:
            updated += 1

        target["title"] = clean_title
        target["lyrics"] = clean_lyrics
        target["source"] = "verbum_txt_import"
        _stamp_song_timestamps(target, is_new=is_new)
        if author:
            target["author"] = author
        target["language"] = language
        target["seasons"] = season_tags
        if moods:
            target["gospel_moods"] = moods
        elif "gospel_moods" in target:
            del target["gospel_moods"]

        title_key = clean_title.lower()
        row_id = str(target.get("id") or "").strip()
        if row_id:
            sync_ids.add(row_id)
        for sec in _SECTIONS:
            if sec == section:
                continue
            data[sec] = [
                r
                for r in (data.get(sec) or [])
                if not isinstance(r, dict)
                or (
                    str(r.get("title") or "").strip().lower() != title_key
                    and str(r.get("id") or "").strip() not in {row_id, hid_base}
                )
            ]

        if is_new and row_id:
            undo_items.append(
                {
                    "op": "delete",
                    "section": section,
                    "id": row_id,
                    "title": clean_title,
                }
            )
        elif prior_snapshot is not None and row_id:
            undo_items.append(
                {
                    "op": "restore",
                    "section": prior_section or section,
                    "id": row_id,
                    "title": clean_title,
                    "song": prior_snapshot,
                }
            )

        results.append(
            {
                "title": clean_title,
                "id": row_id,
                "section": section,
                "created": is_new,
                "updated": not is_new,
                "skipped": False,
            }
        )

    if sync_ids:
        save_catalog(data, updated_by=updated_by, sync_song_ids=sync_ids)

    out["saved"] = created + updated
    out["created"] = created
    out["updated"] = updated
    out["skipped"] = skipped
    out["failed"] = failed
    out["results"] = results
    if undo_items and (created or updated):
        undo_meta = _store_import_undo_packet(
            items=undo_items,
            updated_by=updated_by,
            created=created,
            updated=updated,
        )
        out["undo_token"] = undo_meta["token"]
        out["undo_expires_at"] = undo_meta["expires_at"]
        out["undo_ttl_s"] = _IMPORT_UNDO_TTL_S
        out["undo_counts"] = {
            "created": created,
            "updated": updated,
            "items": len(undo_items),
        }
    if failed and not results and not skipped:
        out["ok"] = False
        out["error"] = "No songs could be saved."
    return out


def _import_undo_cache_key(token: str) -> str:
    return f"{_IMPORT_UNDO_KEY_PREFIX}{token}"


def _import_undo_latest_key(user_id: str | None) -> str:
    uid = (user_id or "anon").strip() or "anon"
    return f"{_IMPORT_UNDO_LATEST_PREFIX}{uid}"


def _store_import_undo_packet(
    *,
    items: list[dict[str, Any]],
    updated_by: str | None,
    created: int,
    updated: int,
) -> dict[str, str]:
    """Persist one-shot undo snapshot (Redis or in-process). New import replaces prior."""
    token = uuid.uuid4().hex
    now = datetime.now(timezone.utc)
    expires = now + timedelta(seconds=_IMPORT_UNDO_TTL_S)
    packet = {
        "token": token,
        "created_at": now.isoformat(),
        "expires_at": expires.isoformat(),
        "updated_by": updated_by or "",
        "created": int(created),
        "updated": int(updated),
        "items": items,
    }
    latest_key = _import_undo_latest_key(updated_by)
    prev = cache_get_json(latest_key)
    if isinstance(prev, dict):
        old_token = str(prev.get("token") or "").strip()
        if old_token and old_token != token:
            cache_delete(_import_undo_cache_key(old_token))
    cache_set_json(_import_undo_cache_key(token), packet, ttl_s=_IMPORT_UNDO_TTL_S)
    cache_set_json(latest_key, {"token": token, "expires_at": expires.isoformat()}, ttl_s=_IMPORT_UNDO_TTL_S)
    return {"token": token, "expires_at": expires.isoformat()}


def undo_verbum_song_import(
    token: str,
    *,
    updated_by: str | None = None,
) -> dict[str, Any]:
    """Reverse the last TXT/RTF import identified by ``undo_token`` (30-minute window)."""
    tid = str(token or "").strip()
    if not tid or len(tid) > 80:
        return {"ok": False, "error": "Invalid undo token."}

    key = _import_undo_cache_key(tid)
    packet = cache_get_json(key)
    if not isinstance(packet, dict) or not packet.get("items"):
        return {"ok": False, "error": "Undo expired or already used."}

    # One-shot: consume before mutating so a double-click can't apply twice.
    cache_delete(key)
    latest_key = _import_undo_latest_key(updated_by or str(packet.get("updated_by") or "") or None)
    latest = cache_get_json(latest_key)
    if isinstance(latest, dict) and str(latest.get("token") or "").strip() == tid:
        cache_delete(latest_key)

    data = load_catalog()
    restored = 0
    removed = 0
    sync_ids: set[str] = set()
    details: list[dict[str, Any]] = []

    for item in reversed(list(packet.get("items") or [])):
        if not isinstance(item, dict):
            continue
        op = str(item.get("op") or "").strip().lower()
        if op == "delete":
            sec = str(item.get("section") or "").strip().lower()
            hid = str(item.get("id") or "").strip()
            if sec not in _SECTIONS or not hid:
                continue
            rows = data.get(sec) or []
            new_rows = [r for r in rows if not isinstance(r, dict) or str(r.get("id") or "").strip() != hid]
            if len(new_rows) != len(rows):
                data[sec] = new_rows
                removed += 1
                sync_ids.add(hid)
                details.append(
                    {
                        "op": "delete",
                        "section": sec,
                        "id": hid,
                        "title": str(item.get("title") or ""),
                    }
                )
        elif op == "restore":
            song = item.get("song")
            if not isinstance(song, dict):
                continue
            hid = str(song.get("id") or item.get("id") or "").strip()
            target_sec = str(item.get("section") or song.get("section") or "meditation").strip().lower()
            if target_sec not in _SECTIONS:
                target_sec = "meditation"
            if not hid:
                continue
            # Remove current id from every section, then put the pre-import row back.
            for sec in _SECTIONS:
                data[sec] = [
                    r
                    for r in (data.get(sec) or [])
                    if not isinstance(r, dict) or str(r.get("id") or "").strip() != hid
                ]
            restored_row = copy.deepcopy(song)
            restored_row["id"] = hid
            data.setdefault(target_sec, []).append(restored_row)
            restored += 1
            sync_ids.add(hid)
            details.append(
                {
                    "op": "restore",
                    "section": target_sec,
                    "id": hid,
                    "title": str(restored_row.get("title") or item.get("title") or ""),
                }
            )

    if sync_ids:
        save_catalog(data, updated_by=updated_by, sync_song_ids=sync_ids)

    return {
        "ok": True,
        "restored": restored,
        "removed": removed,
        "total": restored + removed,
        "results": details,
        "message": (
            f"Undid last import · restored {restored}, removed {removed} newly added."
            if restored or removed
            else "Nothing to undo."
        ),
    }


def _parse_iso_dt(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _activity_row(sec: str, row: dict[str, Any], *, kind: str, when: datetime) -> dict[str, Any]:
    return {
        "id": str(row.get("id") or "").strip(),
        "title": str(row.get("title") or "").strip(),
        "author": str(row.get("author") or "").strip(),
        "section": sec,
        "language": str(row.get("language") or "").strip(),
        "gospel_moods": gospel_moods_for_song(row),
        "kind": kind,
        "at": when.isoformat(),
        "date": when.date().isoformat(),
    }


def _backfill_missing_activity_timestamps(data: dict[str, list[dict[str, Any]]]) -> bool:
    """Stamp unstamped dashboard/import songs using catalog file mtime (once)."""
    path = catalog_library_path()
    try:
        stamp = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
    except OSError:
        stamp = _now_iso()
    changed = False
    for sec in _SECTIONS:
        for row in data.get(sec) or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("added_at") or "").strip() or str(row.get("updated_at") or "").strip():
                continue
            src = str(row.get("source") or "").strip()
            if src != "verbum_txt_import":
                continue
            row["added_at"] = stamp
            row["updated_at"] = stamp
            changed = True
    return changed


def catalog_whats_new(*, now: datetime | None = None) -> dict[str, Any]:
    """
    Songs added this calendar month + songs updated in the last 7 days (grouped by date).
    """
    data = load_catalog()
    if _backfill_missing_activity_timestamps(data):
        save_catalog(data)

    clock = now or datetime.now(timezone.utc)
    month_start = clock.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    week_start = (clock - timedelta(days=7)).replace(hour=0, minute=0, second=0, microsecond=0)

    month_added: list[dict[str, Any]] = []
    week_updated: list[dict[str, Any]] = []
    seen_month: set[str] = set()
    seen_week: set[str] = set()

    for sec in _SECTIONS:
        for row in data.get(sec) or []:
            if not isinstance(row, dict):
                continue
            hid = str(row.get("id") or "").strip()
            title = str(row.get("title") or "").strip()
            if not hid and not title:
                continue
            key = hid or title.lower()
            added = _parse_iso_dt(row.get("added_at"))
            updated = _parse_iso_dt(row.get("updated_at")) or added
            if added and added >= month_start and key not in seen_month:
                seen_month.add(key)
                month_added.append(_activity_row(sec, row, kind="added", when=added))
            if updated and updated >= week_start and key not in seen_week:
                seen_week.add(key)
                # Prefer "updated" unless it was added in the same window and never re-saved
                kind = "updated"
                if added and updated and abs((updated - added).total_seconds()) < 2:
                    kind = "added"
                week_updated.append(_activity_row(sec, row, kind=kind, when=updated))

    # Enrich / override from Supabase hymn_songs.updated_at when available.
    try:
        from services.auth_config import supabase_enabled
        from services.supabase_client import get_service_client

        if supabase_enabled():
            client = get_service_client()
            res = (
                client.table("hymn_songs")
                .select("id, section, title, author, language, gospel_moods, updated_at")
                .gte("updated_at", week_start.isoformat())
                .order("updated_at", desc=True)
                .limit(200)
                .execute()
            )
            for remote in res.data or []:
                if not isinstance(remote, dict):
                    continue
                when = _parse_iso_dt(remote.get("updated_at"))
                if not when:
                    continue
                hid = str(remote.get("id") or "").strip()
                sec = str(remote.get("section") or "meditation").strip().lower() or "meditation"
                key = hid or str(remote.get("title") or "").strip().lower()
                if not key:
                    continue
                row = {
                    "id": hid,
                    "title": remote.get("title") or "",
                    "author": remote.get("author") or "",
                    "language": remote.get("language") or "",
                    "gospel_moods": remote.get("gospel_moods") or [],
                }
                if when >= month_start and key not in seen_month:
                    seen_month.add(key)
                    month_added.append(_activity_row(sec, row, kind="added", when=when))
                if when >= week_start and key not in seen_week:
                    seen_week.add(key)
                    week_updated.append(_activity_row(sec, row, kind="updated", when=when))
    except Exception:
        pass

    month_added.sort(key=lambda r: str(r.get("at") or ""), reverse=True)
    week_updated.sort(key=lambda r: str(r.get("at") or ""), reverse=True)

    by_date: dict[str, list[dict[str, Any]]] = {}
    for row in week_updated:
        day = str(row.get("date") or "")
        by_date.setdefault(day, []).append(row)
    week_by_date = [
        {"date": day, "songs": by_date[day]}
        for day in sorted(by_date.keys(), reverse=True)
    ]

    return {
        "ok": True,
        "month_label": clock.strftime("%B %Y"),
        "month_added": month_added,
        "week_updated": week_updated,
        "week_by_date": week_by_date,
        "counts": {
            "month_added": len(month_added),
            "week_updated": len(week_updated),
        },
    }

