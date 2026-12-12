"""Choir practice share links — frozen song lyrics for non-users."""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from services.auth_config import supabase_enabled
from services.practice_access import hash_pin, pin_required, verify_pin
from services.song_catalog import (
    format_song_title_case,
    normalize_song_media_ref,
    parse_youtube_video_id,
    polish_lyrics_text,
)

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_LOCAL_PATH = _PROJECT_ROOT / "data" / "choir_practice_shares.json"
_DEFAULT_TTL_HOURS = 24  # legacy fallback only
_MAX_SHARE_TTL_DAYS = 7
_MAX_SONGS = 24
_MAX_LYRICS_LEN = 12000

# Hot-path caches: many choir phones hit the same token during rehearsal.
_ROW_CACHE_TTL_S = 45.0
_SHAPE_CACHE_TTL_S = 45.0
_row_cache: Dict[str, Tuple[Optional[dict[str, Any]], float]] = {}
_shape_cache: Dict[str, Tuple[dict[str, Any], float]] = {}
_cache_lock = threading.Lock()


def invalidate_practice_cache(token: Optional[str] = None) -> None:
    """Drop row/shape caches for one token, or all practice caches."""
    tok = (token or "").strip()
    with _cache_lock:
        if not tok:
            _row_cache.clear()
            _shape_cache.clear()
            return
        _row_cache.pop(tok, None)
        dead = [k for k in _shape_cache if k.startswith(f"{tok}|")]
        for k in dead:
            _shape_cache.pop(k, None)


def _cache_get_row(tok: str) -> Tuple[bool, Optional[dict[str, Any]]]:
    now = time.time()
    with _cache_lock:
        hit = _row_cache.get(tok)
        if not hit:
            return False, None
        row, exp = hit
        if exp <= now:
            _row_cache.pop(tok, None)
            return False, None
        return True, row


def _cache_set_row(tok: str, row: Optional[dict[str, Any]]) -> None:
    with _cache_lock:
        if len(_row_cache) > 2048:
            _row_cache.clear()
        _row_cache[tok] = (row, time.time() + _ROW_CACHE_TTL_S)


def _shape_cache_key(tok: str, *, unlocked: bool, can_edit: bool) -> str:
    return f"{tok}|{'1' if unlocked else '0'}|{'1' if can_edit else '0'}"


def _cache_get_shape(key: str) -> Optional[dict[str, Any]]:
    now = time.time()
    with _cache_lock:
        hit = _shape_cache.get(key)
        if not hit:
            return None
        payload, exp = hit
        if exp <= now:
            _shape_cache.pop(key, None)
            return None
        return dict(payload)


def _cache_set_shape(key: str, payload: dict[str, Any]) -> None:
    with _cache_lock:
        if len(_shape_cache) > 4096:
            _shape_cache.clear()
        _shape_cache[key] = (dict(payload), time.time() + _SHAPE_CACHE_TTL_S)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().isoformat()


def _read_local_rows() -> list[dict[str, Any]]:
    if not _LOCAL_PATH.is_file():
        return []
    try:
        raw = json.loads(_LOCAL_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    return [x for x in raw if isinstance(x, dict)]


def _write_local_rows(rows: list[dict[str, Any]]) -> None:
    _LOCAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    _LOCAL_PATH.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def _upsert_local_fields(
    tok: str,
    update_payload: dict[str, Any],
    *,
    base_row: Optional[dict[str, Any]] = None,
) -> None:
    """Merge fields into the local mirror, creating a row when the share lives only in Supabase."""
    rows = _read_local_rows()
    found = False
    for item in rows:
        if str(item.get("token") or "") == tok:
            item.update(update_payload)
            found = True
            break
    if not found:
        seed = dict(base_row or {})
        seed["token"] = tok
        seed.update(update_payload)
        rows.append(seed)
    _write_local_rows(rows)


def _parse_expires(expires: Any) -> Optional[datetime]:
    if not expires:
        return None
    try:
        exp = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return exp
    except ValueError:
        return None


def _row_live(row: Optional[dict[str, Any]]) -> bool:
    if not row:
        return False
    if row.get("revoked_at"):
        return False
    exp = _parse_expires(row.get("expires_at"))
    if not exp:
        return False
    return exp > _now()


def _normalize_pin(pin: Optional[str]) -> str:
    clean = (pin or "").strip()
    digits = "".join(ch for ch in clean if ch.isdigit())
    if len(digits) != 6:
        raise ValueError("A 6-digit PIN is required for practice shares.")
    return digits


def generate_practice_pin() -> str:
    """Cryptographically random 6-digit PIN (000000–999999)."""
    return f"{secrets.randbelow(1_000_000):06d}"


def generate_leader_pin(*, exclude: Optional[str] = None) -> str:
    """Random 6-digit leader password, never equal to the choir PIN."""
    banned = "".join(ch for ch in str(exclude or "") if ch.isdigit())
    for _ in range(32):
        pin = generate_practice_pin()
        if not banned or pin != banned:
            return pin
    # Extremely unlikely; flip last digit.
    alt = generate_practice_pin()
    if banned and alt == banned:
        last = (int(alt[-1]) + 1) % 10
        alt = alt[:-1] + str(last)
    return alt


def _song_title_summaries(row: dict[str, Any]) -> list[dict[str, str]]:
    snapshot = row.get("song_snapshot")
    songs = snapshot if isinstance(snapshot, list) else []
    out: list[dict[str, str]] = []
    for song in songs:
        if not isinstance(song, dict):
            continue
        title = str(song.get("title") or "").strip() or "Song"
        out.append(
            {
                "title": title,
                "slot_label": str(song.get("slot_label") or song.get("section") or "").strip(),
                "section": str(song.get("section") or "").strip(),
            }
        )
    return out


def _share_status(row: dict[str, Any]) -> str:
    if row.get("revoked_at"):
        return "revoked"
    if _row_live(row):
        return "active"
    return "expired"


def _seconds_remaining(row: dict[str, Any]) -> int:
    exp = _parse_expires(row.get("expires_at"))
    if not exp:
        return 0
    return max(0, int((exp - _now()).total_seconds()))


def _as_bool(value: Any, *, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    token = str(value).strip().lower()
    if token in {"0", "false", "off", "no"}:
        return False
    if token in {"1", "true", "on", "yes"}:
        return True
    return default


def leaflet_enabled_for_share(row: Optional[dict[str, Any]]) -> bool:
    """Default on when the flag was never set; leaders can turn guest A4 access off."""
    if not row:
        return True
    if "leaflet_enabled" not in row:
        return True
    return _as_bool(row.get("leaflet_enabled"), default=True)


def _leaflet_meta_rel(token: str) -> str:
    return f"practice-leaflets/{(token or '').strip()}/meta.json"


def _leaflet_meta_cache_key(token: str) -> str:
    return f"practice:leaflet-meta:{(token or '').strip()}"


def load_practice_leaflet_meta(token: str) -> dict[str, Any]:
    """Durable leaflet fields when DB columns are missing (Render-safe via Storage)."""
    tok = (token or "").strip()
    if not tok:
        return {}
    try:
        from services.platform_cache import cache_get_json

        cached = cache_get_json(_leaflet_meta_cache_key(tok))
        if isinstance(cached, dict):
            return dict(cached)
    except Exception:
        pass
    try:
        from services.storage_assets import download_service_asset, parish_storage_ready

        if not parish_storage_ready():
            return {}
        raw = download_service_asset(path=_leaflet_meta_rel(tok))
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return {}
        try:
            from services.platform_cache import cache_set_json

            cache_set_json(_leaflet_meta_cache_key(tok), data, ttl_s=300)
        except Exception:
            pass
        return data
    except Exception:
        return {}


def save_practice_leaflet_meta(
    token: str,
    *,
    leaflet_url: Optional[str] = None,
    leaflet_enabled: Optional[bool] = None,
    leaflet_filename: Optional[str] = None,
) -> None:
    """Upsert durable leaflet meta JSON next to the practice PDF in Storage."""
    tok = (token or "").strip()
    if not tok:
        return
    current = load_practice_leaflet_meta(tok)
    if leaflet_url is not None:
        current["leaflet_url"] = str(leaflet_url or "").strip()[:2000]
        # Prefer a real media filename when the URL is still a file path.
        name = Path(str(leaflet_url or "").split("?", 1)[0]).name
        if name.lower().endswith(".pdf"):
            current["leaflet_filename"] = name
    if leaflet_filename is not None:
        name = Path(str(leaflet_filename or "").strip()).name
        if name.lower().endswith(".pdf"):
            current["leaflet_filename"] = name
    if leaflet_enabled is not None:
        current["leaflet_enabled"] = bool(leaflet_enabled)
    current["updated_at"] = _now_iso()
    try:
        from services.storage_assets import parish_storage_ready, upload_shared_asset

        if not parish_storage_ready():
            return
        upload_shared_asset(
            relative_path=_leaflet_meta_rel(tok),
            raw=json.dumps(current, ensure_ascii=False).encode("utf-8"),
            content_type="application/json",
            upsert=True,
        )
        try:
            from services.platform_cache import cache_set_json

            cache_set_json(_leaflet_meta_cache_key(tok), current, ttl_s=300)
        except Exception:
            pass
    except Exception:
        logger.warning("Could not persist practice leaflet meta token=%s", tok[:8], exc_info=True)


def merge_practice_leaflet_meta(row: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Fill leaflet_url / leaflet_enabled / leaflet_filename from durable Storage meta."""
    if not row:
        return row
    tok = str(row.get("token") or "").strip()
    if not tok:
        return row
    meta = load_practice_leaflet_meta(tok)
    if not meta:
        return row
    out = dict(row)
    if not str(out.get("leaflet_url") or "").strip() and str(meta.get("leaflet_url") or "").strip():
        out["leaflet_url"] = str(meta.get("leaflet_url") or "").strip()
    if "leaflet_enabled" not in out and "leaflet_enabled" in meta:
        out["leaflet_enabled"] = bool(meta.get("leaflet_enabled"))
    elif "leaflet_enabled" in meta and out.get("leaflet_enabled") is None:
        out["leaflet_enabled"] = bool(meta.get("leaflet_enabled"))
    fname = str(meta.get("leaflet_filename") or "").strip()
    if fname:
        out["leaflet_filename"] = Path(fname).name
    return out


def _public_share_summary(row: dict[str, Any], *, include_songs: bool = True) -> dict[str, Any]:
    songs = _song_title_summaries(row)
    status = _share_status(row)
    enabled = leaflet_enabled_for_share(row)
    url = str(row.get("leaflet_url") or "").strip()
    payload: dict[str, Any] = {
        "ok": True,
        "token": str(row.get("token") or "").strip(),
        "status": status,
        "mass_date": str(row.get("mass_date") or "").strip(),
        "mass_title": str(row.get("mass_title") or "").strip(),
        "parish_name": str(row.get("parish_name") or "").strip(),
        "celebrant": str(row.get("celebrant") or "").strip(),
        "leaflet_url": url if enabled else "",
        "leaflet_enabled": enabled,
        "expires_at": row.get("expires_at"),
        "created_at": row.get("created_at"),
        "song_count": len(songs),
        "seconds_remaining": _seconds_remaining(row) if status == "active" else 0,
    }
    if include_songs:
        payload["songs"] = songs
    return payload


_STRUCTURE_LABEL_RE = (
    r"^\s*[\[(]?\s*(pre[- ]?chorus|post[- ]?chorus|pre[- ]?verse|post[- ]?verse|"
    r"middle[- ]?8|refrain|verse|chorus|stanza|bridge|response|coda|intro|vamp|"
    r"outro|interlude|instrumental|ending|finale|hook|breakdown|spoken|solo|"
    r"ad[- ]?lib|tag|turnaround|chant)(\s*[\w\d.-]*)?\s*[\])]?\s*[:.)-]?\s*$"
)
_STRUCTURE_INLINE_RE = (
    r"^\s*(pre[- ]?chorus|post[- ]?chorus|pre[- ]?verse|post[- ]?verse|"
    r"middle[- ]?8|refrain|verse|chorus|stanza|bridge|response|coda|intro|vamp|"
    r"outro|interlude|instrumental|ending|finale|hook|breakdown|spoken|solo|"
    r"ad[- ]?lib|tag|turnaround|chant)\s*:\s*(.*)$"
)


def _normalize_structure_kind(raw: str) -> str:
    kind = (raw or "").strip().lower().replace("_", "-").replace(" ", "-")
    while "--" in kind:
        kind = kind.replace("--", "-")
    aliases = {
        "refrain": "chorus",
        "prechorus": "pre-chorus",
        "postchorus": "post-chorus",
        "middle8": "bridge",
        "middle-8": "bridge",
        "adlib": "ad-lib",
    }
    return aliases.get(kind, kind) or "verse"


def _blocks_from_lyrics(lyrics: str) -> list[dict[str, Any]]:
    """Split plain lyrics into editable practice blocks (practice-only, not catalog)."""
    import re

    text = polish_lyrics_text(lyrics or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    label_re = re.compile(_STRUCTURE_LABEL_RE, re.I)
    inline_re = re.compile(_STRUCTURE_INLINE_RE, re.I)
    # Ensure blank line before structure headers so chunking works.
    lines = text.split("\n")
    normalized: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and normalized and normalized[-1] != "" and label_re.match(stripped):
            normalized.append("")
        normalized.append(line.rstrip())
    text = "\n".join(normalized).strip()
    chunks = re.split(r"\n\s*\n+", text)
    blocks: list[dict[str, Any]] = []
    for i, part in enumerate(chunks):
        part_lines = [ln.strip() for ln in part.split("\n") if ln.strip()]
        if not part_lines:
            continue
        first = part_lines[0]
        kind = "verse"
        label = "Verse"
        body_lines = part_lines
        m = label_re.match(first)
        if m:
            kind = _normalize_structure_kind(m.group(1) or "")
            label = re.sub(r"^\[|\]$", "", first).strip()
            label = re.sub(r"[:.)\-]+\s*$", "", label).strip() or kind.title()
            body_lines = part_lines[1:]
        else:
            inline = inline_re.match(first)
            if inline:
                kind = _normalize_structure_kind(inline.group(1) or "")
                label = (inline.group(1) or kind).strip()
                remainder = (inline.group(2) or "").strip()
                body_lines = ([remainder] if remainder else []) + part_lines[1:]
        body_lines = [ln for ln in body_lines if not label_re.match(ln)]
        body = "\n".join(body_lines).strip()
        if not body:
            continue
        clipped = body[:_MAX_LYRICS_LEN]
        blocks.append(
            {
                "id": f"b{i}-{uuid.uuid4().hex[:8]}",
                "kind": kind[:32],
                "label": label[:80],
                "body": clipped,
                "enabled": True,
                "voices": [""] * (len(clipped.split("\n")) if clipped else 0),
            }
        )
    if not blocks and text:
        clipped = text[:_MAX_LYRICS_LEN]
        blocks.append(
            {
                "id": f"b0-{uuid.uuid4().hex[:8]}",
                "kind": "verse",
                "label": "Lyrics",
                "body": clipped,
                "enabled": True,
                "voices": [""] * (len(clipped.split("\n")) if clipped else 0),
            }
        )
    return blocks[:48]


def _ensure_song_blocks(song: dict[str, Any]) -> dict[str, Any]:
    item = dict(song)
    blocks = item.get("blocks")
    if isinstance(blocks, list) and blocks:
        item["blocks"] = _normalize_practice_blocks(blocks)
        item["lyrics"] = _lyrics_from_blocks(item["blocks"], include_disabled=True)
        return item
    lyrics = str(item.get("lyrics") or "")
    item["blocks"] = _blocks_from_lyrics(lyrics)
    if item["blocks"]:
        item["lyrics"] = _lyrics_from_blocks(item["blocks"], include_disabled=True)
    return item


def _youtube_public_fields(*values: Any) -> dict[str, str]:
    """Return youtube_id + youtube_url from a URL, id, or audio_media ref."""
    for value in values:
        if value is None or value == "":
            continue
        yt = ""
        if isinstance(value, dict):
            ref = normalize_song_media_ref(value) or {}
            yt = str(ref.get("youtube_id") or "").strip()
            if not yt:
                yt = parse_youtube_video_id(
                    str(value.get("youtube_id") or "")
                    or str(value.get("youtube_url") or "")
                    or str(value.get("url") or "")
                ) or ""
        else:
            yt = parse_youtube_video_id(str(value)) or ""
        if yt:
            return {
                "youtube_id": yt,
                "youtube_url": "https://www.youtube.com/watch?v=" + yt,
            }
    return {}


def _normalize_songs(songs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in songs[:_MAX_SONGS]:
        if not isinstance(raw, dict):
            continue
        hymn_id = str(raw.get("hymn_id") or raw.get("id") or "").strip()
        title = format_song_title_case(str(raw.get("title") or "").strip())
        lyrics = polish_lyrics_text(str(raw.get("lyrics") or ""))
        if not hymn_id or not title or not lyrics:
            continue
        if len(lyrics) > _MAX_LYRICS_LEN:
            lyrics = lyrics[:_MAX_LYRICS_LEN]
        dedupe = hymn_id + "|" + str(raw.get("slot_key") or "")
        if dedupe in seen:
            continue
        seen.add(dedupe)
        song = {
            "slot_key": str(raw.get("slot_key") or "").strip(),
            "slot_label": str(raw.get("slot_label") or "").strip() or "Song",
            "section": str(raw.get("section") or "").strip().lower(),
            "hymn_id": hymn_id,
            "title": title,
            "author": str(raw.get("author") or "").strip(),
            "language": str(raw.get("language") or "").strip(),
            "lyrics": lyrics,
        }
        yt = _youtube_public_fields(
            raw.get("youtube_id"),
            raw.get("youtube_url"),
            raw.get("audio_media"),
        )
        if yt:
            song.update(yt)
        if isinstance(raw.get("blocks"), list) and raw.get("blocks"):
            song["blocks"] = raw["blocks"]
        out.append(_ensure_song_blocks(song))
    return out


def _enrich_songs_from_catalog(
    songs: list[dict[str, Any]],
    *,
    parish_id: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Fill missing lyrics from the catalog, then prefer parish overrides when available."""
    from services.song_catalog import load_catalog

    catalog = load_catalog()
    by_id: dict[str, tuple[str, dict[str, Any]]] = {}
    for sec, rows in (catalog or {}).items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            hid = str(row.get("id") or "").strip()
            if hid and hid not in by_id:
                by_id[hid] = (str(sec), row)

    pid = (parish_id or "").strip()
    overrides_by_key: dict[str, str] = {}
    if pid:
        try:
            from services.parish_hymn_overrides import get_override

            for raw in songs:
                if not isinstance(raw, dict):
                    continue
                hid = str(raw.get("hymn_id") or raw.get("id") or "").strip()
                if not hid:
                    continue
                sec = str(raw.get("section") or "").strip().lower()
                cache_key = f"{hid}|{sec}"
                if cache_key in overrides_by_key:
                    continue
                ov = get_override(pid, hymn_id=hid, section=sec or None)
                if not ov:
                    ov = get_override(pid, hymn_id=hid)
                lyr = str((ov or {}).get("lyrics") or "").strip()
                if lyr:
                    overrides_by_key[cache_key] = lyr
                    # Also key without section for later lookup fallback.
                    overrides_by_key.setdefault(f"{hid}|", lyr)
        except Exception as exc:
            logger.warning("practice share parish override enrich failed: %s", exc)

    out: list[dict[str, Any]] = []
    for raw in songs:
        item = dict(raw)
        lyrics = str(item.get("lyrics") or "").strip()
        hymn_id = str(item.get("hymn_id") or "").strip()
        section = str(item.get("section") or "").strip().lower()
        if not lyrics and hymn_id:
            hit = by_id.get(hymn_id)
            if hit:
                sec, row = hit
                lyrics = str(row.get("lyrics") or "").strip()
                if not item.get("title"):
                    item["title"] = str(row.get("title") or "").strip()
                if not item.get("author"):
                    item["author"] = str(row.get("author") or "").strip()
                if not item.get("language"):
                    item["language"] = str(row.get("language") or "").strip()
                if not item.get("section") and sec:
                    item["section"] = sec
                    section = str(sec).strip().lower()
        if hymn_id:
            parish_lyrics = overrides_by_key.get(f"{hymn_id}|{section}") or overrides_by_key.get(f"{hymn_id}|")
            if parish_lyrics:
                lyrics = parish_lyrics
            if not item.get("youtube_id"):
                hit = by_id.get(hymn_id)
                if hit:
                    _sec, row = hit
                    yt = _youtube_public_fields(
                        item.get("youtube_id"),
                        item.get("youtube_url"),
                        item.get("audio_media"),
                        row.get("audio_media"),
                        row.get("youtube_id"),
                        row.get("youtube_url"),
                    )
                    if yt:
                        item.update(yt)
        if not lyrics:
            continue
        item["lyrics"] = polish_lyrics_text(lyrics)
        out.append(item)
    return out


def _lyrics_from_blocks(blocks: list[Any], *, include_disabled: bool) -> str:
    parts: list[str] = []
    for raw in blocks:
        if not isinstance(raw, dict):
            continue
        if not include_disabled and not raw.get("enabled", True):
            continue
        label = str(raw.get("label") or raw.get("kind") or "Verse").strip()
        body = str(raw.get("body") or "").strip()
        if not body and not include_disabled:
            continue
        parts.append(f"{label}\n{body}".strip())
    return "\n\n".join(parts).strip()


def _snapshot_revision(songs: list[Any]) -> str:
    import hashlib

    try:
        payload = json.dumps(songs, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        payload = str(songs)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _shape_public(row: dict[str, Any], *, access_granted: bool, can_edit: bool = False) -> dict[str, Any]:
    snapshot = row.get("song_snapshot")
    songs = snapshot if isinstance(snapshot, list) else []
    mass_date = row.get("mass_date")
    needs_pin = pin_required(row.get("optional_pin"))
    public_songs: list[dict[str, Any]] = []
    if access_granted or not needs_pin:
        for song in songs:
            if not isinstance(song, dict):
                continue
            item = _ensure_song_blocks(dict(song))
            blocks = item.get("blocks")
            if isinstance(blocks, list) and blocks:
                if can_edit:
                    item["blocks"] = blocks
                    item["lyrics"] = _lyrics_from_blocks(blocks, include_disabled=True)
                else:
                    visible = [b for b in blocks if isinstance(b, dict) and b.get("enabled", True)]
                    item["blocks"] = visible
                    item["lyrics"] = _lyrics_from_blocks(visible, include_disabled=False)
            public_songs.append(item)
    enabled = leaflet_enabled_for_share(row)
    leaflet_url = str(row.get("leaflet_url") or "").strip()
    # Guests only receive the URL when the leader left A4 sharing on.
    public_leaflet = leaflet_url if (enabled or can_edit) else ""
    return {
        "ok": True,
        "requires_pin": needs_pin and not access_granted,
        "can_edit": bool(can_edit and access_granted),
        "revision": _snapshot_revision(songs),
        "mass_date": str(mass_date) if mass_date else "",
        "mass_title": str(row.get("mass_title") or "").strip(),
        "parish_name": str(row.get("parish_name") or "").strip(),
        "celebrant": str(row.get("celebrant") or "").strip(),
        "leaflet_url": public_leaflet,
        "leaflet_enabled": enabled,
        "expires_at": row.get("expires_at"),
        "songs": public_songs,
    }


def _service_client():
    from services.supabase_client import get_service_client

    return get_service_client()


def _compute_expires_at(*, ttl_hours: int = _DEFAULT_TTL_HOURS) -> datetime:
    """Legacy helper — prefer _compute_expires_at_for_mass."""
    hours = max(1, min(int(ttl_hours), 24))
    return _now() + timedelta(hours=hours)


def _sunday_on_or_after(day: date) -> date:
    """Return the Sunday on or after ``day`` (Mon=0 … Sun=6)."""
    return day + timedelta(days=(6 - day.weekday()) % 7)


def _compute_expires_at_for_mass(mass_date: date) -> datetime:
    """Expire at 23:59:59 UTC on the Mass week's Sunday, capped at 7 days from now.

    If that Sunday is already past, use the following Sunday. Always at least 1 hour out.
    """
    now = _now()
    sunday = _sunday_on_or_after(mass_date)
    exp = datetime(sunday.year, sunday.month, sunday.day, 23, 59, 59, tzinfo=timezone.utc)
    if exp <= now:
        sunday = sunday + timedelta(days=7)
        exp = datetime(sunday.year, sunday.month, sunday.day, 23, 59, 59, tzinfo=timezone.utc)
    max_exp = now + timedelta(days=_MAX_SHARE_TTL_DAYS)
    if exp > max_exp:
        exp = max_exp
    min_exp = now + timedelta(hours=1)
    if exp < min_exp:
        exp = min_exp
    return exp


def create_practice_share(
    *,
    created_by_user_id: Optional[str],
    parish_id: Optional[str],
    mass_date: str,
    mass_title: str = "",
    parish_name: str = "",
    celebrant: str = "",
    songs: list[dict[str, Any]],
    ttl_days: int = 0,
    optional_pin: Optional[str] = None,
    leaflet_url: str = "",
) -> dict[str, Any]:
    date_str = (mass_date or "").strip()
    try:
        parsed_date = date.fromisoformat(date_str)
    except ValueError as exc:
        raise ValueError("mass_date must be YYYY-MM-DD.") from exc

    normalized = _normalize_songs(_enrich_songs_from_catalog(songs, parish_id=parish_id))
    if not normalized:
        raise ValueError("At least one song with lyrics is required.")

    # No choir PIN — lyrics are open. Leader password is auto-generated for edit mode.
    pin_digits = "".join(ch for ch in str(optional_pin or "") if ch.isdigit())
    pin_stored = hash_pin(pin_digits) if len(pin_digits) == 6 else None
    leader_plain = generate_leader_pin(exclude=pin_digits if len(pin_digits) == 6 else None)
    leader_stored = hash_pin(leader_plain)
    token = secrets.token_urlsafe(24)
    # ttl_days ignored — expire Sunday 23:59 UTC of the Mass week (max 7 days).
    _ = ttl_days
    expires_at = _compute_expires_at_for_mass(parsed_date).isoformat()
    payload = {
        "token": token,
        "parish_id": (parish_id or "").strip() or None,
        "created_by": (created_by_user_id or "").strip() or None,
        "mass_date": parsed_date.isoformat(),
        "mass_title": (mass_title or "").strip(),
        "parish_name": (parish_name or "").strip(),
        "celebrant": (celebrant or "").strip(),
        "song_snapshot": normalized,
        "optional_pin": pin_stored,
        "leader_pin": leader_stored,
        "expires_at": expires_at,
        "leaflet_url": (leaflet_url or "").strip()[:2000],
        "leaflet_enabled": True,
    }

    if supabase_enabled():
        try:
            result = _service_client().table("choir_practice_shares").insert(payload).execute()
            rows = result.data or []
            if rows:
                row = rows[0]
            else:
                raise RuntimeError("Practice share create did not persist.")
        except Exception as exc:
            # Older DBs: drop unknown columns and retry.
            err = str(exc)
            drop: list[str] = []
            if "leaflet_url" in err:
                drop.append("leaflet_url")
            if "leaflet_enabled" in err:
                drop.append("leaflet_enabled")
            if "leader_pin" in err:
                drop.append("leader_pin")
            if drop and _supabase_unavailable(exc) is False:
                try:
                    slim = {k: v for k, v in payload.items() if k not in drop}
                    result = _service_client().table("choir_practice_shares").insert(slim).execute()
                    rows = result.data or []
                    if not rows:
                        raise RuntimeError("Practice share create did not persist.") from exc
                    row = dict(rows[0])
                    if "leader_pin" in drop:
                        row["leader_pin"] = leader_stored
                    if "leaflet_url" in drop:
                        row["leaflet_url"] = payload.get("leaflet_url") or ""
                    if "leaflet_enabled" in drop:
                        row["leaflet_enabled"] = True
                    logger.warning(
                        "choir_practice_shares missing columns %s; stored locally/extra fields only",
                        ",".join(drop),
                    )
                except Exception as inner:
                    if not _supabase_unavailable(inner):
                        raise
                    logger.warning("choir_practice_shares insert failed; using local store (%s)", inner)
                    row = None
            elif not _supabase_unavailable(exc):
                raise
            else:
                logger.warning("choir_practice_shares insert failed; using local store (%s)", exc)
                row = None
        if row is None:
            row = {
                "id": uuid.uuid4().hex,
                "created_at": _now_iso(),
                "revoked_at": None,
                **payload,
            }
            rows = _read_local_rows()
            rows.append(row)
            _write_local_rows(rows)
        else:
            row = dict(row)
            if not pin_required(row.get("leader_pin")):
                row["leader_pin"] = leader_stored
                local_rows = _read_local_rows()
                tok_out = str(row.get("token") or token)
                found = False
                for item in local_rows:
                    if str(item.get("token") or "") == tok_out:
                        item["leader_pin"] = leader_stored
                        item["optional_pin"] = pin_stored
                        found = True
                if not found:
                    local_rows.append(
                        {
                            "id": str(row.get("id") or uuid.uuid4().hex),
                            "created_at": str(row.get("created_at") or _now_iso()),
                            "revoked_at": row.get("revoked_at"),
                            **payload,
                        }
                    )
                _write_local_rows(local_rows)
    else:
        row = {
            "id": uuid.uuid4().hex,
            "created_at": _now_iso(),
            "revoked_at": None,
            **payload,
        }
        rows = _read_local_rows()
        rows.append(row)
        _write_local_rows(rows)

    out_token = str(row.get("token") or token)
    created_leaflet = str(row.get("leaflet_url") or payload.get("leaflet_url") or "").strip()
    if created_leaflet:
        save_practice_leaflet_meta(
            out_token,
            leaflet_url=created_leaflet,
            leaflet_enabled=True,
        )
    invalidate_practice_cache(out_token)
    return {
        "ok": True,
        "token": out_token,
        "expires_at": row.get("expires_at") or expires_at,
        "song_count": len(normalized),
        "pin": None,
        "leader_pin": leader_plain,
        "mass_date": parsed_date.isoformat(),
        "mass_title": (mass_title or "").strip(),
        "leaflet_url": created_leaflet,
        "status": "active",
        "seconds_remaining": _seconds_remaining({**row, "expires_at": row.get("expires_at") or expires_at}),
        "songs": _song_title_summaries({**row, "song_snapshot": normalized}),
    }


def _local_row_by_token(tok: str) -> Optional[dict[str, Any]]:
    return next((r for r in _read_local_rows() if str(r.get("token") or "") == tok), None)


def _supabase_unavailable(exc: BaseException) -> bool:
    msg = str(exc)
    return "choir_practice_shares" in msg or "PGRST205" in msg


def get_practice_share_by_token(token: str) -> Optional[dict[str, Any]]:
    tok = (token or "").strip()
    if not tok:
        return None
    hit, cached = _cache_get_row(tok)
    if hit:
        return dict(cached) if cached else None

    row: Optional[dict[str, Any]] = None
    if supabase_enabled():
        try:
            result = (
                _service_client()
                .table("choir_practice_shares")
                .select("*")
                .eq("token", tok)
                .limit(1)
                .execute()
            )
            rows = result.data or []
            row = rows[0] if rows else None
        except Exception as exc:
            if not _supabase_unavailable(exc):
                raise
            logger.warning("choir_practice_shares table unavailable; using local store (%s)", exc)
    if not row:
        row = _local_row_by_token(tok)
    else:
        local = _local_row_by_token(tok)
        if local:
            if not pin_required(row.get("leader_pin")) and pin_required(local.get("leader_pin")):
                row = {**row, "leader_pin": local.get("leader_pin")}
            # leaflet fields may live only on the local mirror when the DB column is missing
            if not str(row.get("leaflet_url") or "").strip() and str(local.get("leaflet_url") or "").strip():
                row = {**row, "leaflet_url": local.get("leaflet_url")}
            if "leaflet_enabled" not in row and "leaflet_enabled" in local:
                row = {**row, "leaflet_enabled": local.get("leaflet_enabled")}
            elif "leaflet_enabled" in local and local.get("leaflet_enabled") is False:
                row = {**row, "leaflet_enabled": False}
    row = merge_practice_leaflet_meta(row)
    if not _row_live(row):
        _cache_set_row(tok, None)
        return None
    _cache_set_row(tok, row)
    return dict(row)


def fetch_practice_share(
    token: str,
    *,
    unlocked: bool = False,
    can_edit: bool = False,
) -> dict[str, Any]:
    tok = (token or "").strip()
    shape_key = _shape_cache_key(tok, unlocked=unlocked, can_edit=can_edit)
    cached = _cache_get_shape(shape_key)
    if cached is not None:
        return cached

    row = get_practice_share_by_token(tok)
    if not row:
        return {"ok": False, "error": "This practice link is invalid or has expired."}
    # Lyrics are open to anyone with the link. Leader edit mode is password-gated separately.
    _ = unlocked
    shaped = _shape_public(row, access_granted=True, can_edit=can_edit)
    shaped["requires_pin"] = False
    shaped.pop("error", None)
    _cache_set_shape(shape_key, shaped)
    return shaped


def _normalize_voice_token(raw: Any) -> str:
    v = str(raw or "").strip().lower()
    if v in {"man", "m", "male", "men", "him"}:
        return "man"
    if v in {"woman", "w", "female", "women", "her", "lady"}:
        return "woman"
    return ""


def _normalize_block_voices(raw: Any, *, line_count: int) -> list[str]:
    """Align man/woman voice tags to lyric lines (practice leader color codes)."""
    count = max(0, min(int(line_count or 0), 400))
    src = raw if isinstance(raw, list) else []
    out: list[str] = []
    for i in range(count):
        token = _normalize_voice_token(src[i] if i < len(src) else "")
        out.append(token)
    return out


def _normalize_practice_blocks(blocks: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(blocks, list):
        return out
    for i, raw in enumerate(blocks[:48]):
        if not isinstance(raw, dict):
            continue
        body = str(raw.get("body") or "").strip()
        if len(body) > _MAX_LYRICS_LEN:
            body = body[:_MAX_LYRICS_LEN]
        kind = str(raw.get("kind") or "verse").strip().lower() or "verse"
        if kind == "refrain":
            kind = "chorus"
        label = str(raw.get("label") or kind.title()).strip()[:80] or kind.title()
        line_count = len(body.split("\n")) if body else 0
        out.append(
            {
                "id": str(raw.get("id") or f"b{i}"),
                "kind": kind[:32],
                "label": label,
                "body": body,
                "enabled": bool(raw.get("enabled", True)),
                "voices": _normalize_block_voices(raw.get("voices"), line_count=line_count),
            }
        )
    return out


def resolve_practice_song(
    *,
    parish_id: Optional[str],
    hymn_id: str,
    section: str = "",
) -> Optional[dict[str, Any]]:
    """Resolve a catalog song with parish lyric override for practice-only use."""
    from services.hymn_library import get_hymn
    from services.hymn_normalized_store import fetch_lyrics_from_normalized, fetch_song_from_normalized
    from services.song_catalog import find_catalog_row_by_id, format_song_title_case

    hid = (hymn_id or "").strip()
    if not hid:
        return None
    requested_sec = (section or "").strip().lower()
    resolved_section = requested_sec
    row: Optional[dict[str, Any]] = None
    if requested_sec:
        row = get_hymn(requested_sec, hid)
    by_id_sec, by_id_row = find_catalog_row_by_id(hid)
    if by_id_row is not None:
        row = by_id_row
        if by_id_sec:
            resolved_section = by_id_sec
    if not row:
        normalized = fetch_song_from_normalized(hid)
        if normalized:
            row = normalized
            resolved_section = str(normalized.get("section") or requested_sec).strip().lower() or requested_sec
    if not row:
        return None

    lyrics = fetch_lyrics_from_normalized(hid) or str(row.get("lyrics") or "")
    pid = (parish_id or "").strip()
    if pid:
        try:
            from services.parish_hymn_overrides import get_override, override_is_newer_than

            ov = get_override(pid, hymn_id=hid, section=resolved_section or None)
            if not ov:
                ov = get_override(pid, hymn_id=hid)
            catalog_updated = str(row.get("updated_at") or "").strip()
            if ov and override_is_newer_than(ov, catalog_updated):
                lyrics = str(ov.get("lyrics") or "")
                if ov.get("section"):
                    resolved_section = str(ov.get("section") or resolved_section).strip().lower()
        except Exception as exc:
            logger.warning("practice song parish resolve failed: %s", exc)

    lyrics = polish_lyrics_text(lyrics)
    if not lyrics.strip():
        return None
    title = format_song_title_case(str(row.get("title") or "").strip()) or "Song"
    song = {
        "hymn_id": hid,
        "title": title,
        "author": str(row.get("author") or "").strip(),
        "language": str(row.get("language") or "").strip(),
        "section": resolved_section,
        "lyrics": lyrics,
    }
    yt = _youtube_public_fields(
        row.get("audio_media"),
        row.get("youtube_id"),
        row.get("youtube_url"),
    )
    if yt:
        song.update(yt)
    return _ensure_song_blocks(song)


def practice_catalog_index() -> list[dict[str, Any]]:
    """Flat searchable catalog for practice leaders (no lyric bodies)."""
    from services.song_catalog import catalog_for_api

    catalog = catalog_for_api(include_inferred_moods=False)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for sec, rows in (catalog or {}).items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            if not row.get("has_lyrics"):
                continue
            hid = str(row.get("id") or "").strip()
            title = str(row.get("title") or "").strip()
            if not hid or not title:
                continue
            dedupe = f"{sec}:{hid}"
            if dedupe in seen:
                continue
            seen.add(dedupe)
            out.append(
                {
                    "id": hid,
                    "title": title,
                    "author": str(row.get("author") or "").strip(),
                    "language": str(row.get("language") or "").strip(),
                    "section": str(sec),
                }
            )
    return out


def update_practice_share_lyrics(
    token: str,
    *,
    songs_update: list[dict[str, Any]],
) -> dict[str, Any]:
    """Update practice-only songs/lyrics on a share. Does not touch the hymn catalog."""
    row = get_practice_share_by_token(token)
    if not row:
        return {"ok": False, "error": "This practice link is invalid or has expired."}
    snapshot = row.get("song_snapshot")
    if not isinstance(snapshot, list):
        return {"ok": False, "error": "No songs on this practice link."}

    parish_id = str(row.get("parish_id") or "").strip() or None
    by_slot: dict[str, dict[str, Any]] = {}
    slot_order: list[str] = []
    for raw in songs_update:
        if not isinstance(raw, dict):
            continue
        slot = str(raw.get("slot_key") or "").strip()
        if not slot:
            continue
        hymn_id = str(raw.get("hymn_id") or "").strip()
        blocks = _normalize_practice_blocks(raw.get("blocks"))
        title = str(raw.get("title") or "").strip()
        author = str(raw.get("author") or "").strip()
        language = str(raw.get("language") or "").strip()
        section = str(raw.get("section") or "").strip().lower()
        slot_label = str(raw.get("slot_label") or "").strip()[:120]

        # If hymn changed but blocks/lyrics missing, resolve from catalog + parish.
        if hymn_id and not blocks and not hymn_id.startswith("practice-"):
            resolved = resolve_practice_song(
                parish_id=parish_id,
                hymn_id=hymn_id,
                section=section,
            )
            if not resolved:
                continue
            by_slot[slot] = {
                "hymn_id": resolved["hymn_id"],
                "title": resolved["title"],
                "author": resolved.get("author") or "",
                "language": resolved.get("language") or "",
                "section": resolved.get("section") or section,
                "slot_label": slot_label,
                "blocks": resolved.get("blocks") or [],
                "lyrics": resolved.get("lyrics") or "",
            }
            yt = _youtube_public_fields(
                resolved.get("youtube_id"),
                resolved.get("youtube_url"),
                resolved.get("audio_media"),
            )
            if yt:
                by_slot[slot].update(yt)
            if slot not in slot_order:
                slot_order.append(slot)
            continue

        # Allow empty starter blocks for newly added practice sections.
        if not blocks:
            blocks = [
                {
                    "id": "b0",
                    "kind": "verse",
                    "label": "Verse",
                    "body": "",
                    "enabled": True,
                    "voices": [],
                }
            ]
        if not hymn_id:
            hymn_id = f"practice-{slot}"[:120]
        by_slot[slot] = {
            "hymn_id": hymn_id,
            "title": title or (slot_label or "New song"),
            "author": author,
            "language": language,
            "section": section,
            "slot_label": slot_label,
            "blocks": blocks,
            "lyrics": _lyrics_from_blocks(blocks, include_disabled=True) or "\n",
        }
        yt = _youtube_public_fields(
            raw.get("youtube_id"),
            raw.get("youtube_url"),
            raw.get("audio_media"),
        )
        if yt:
            by_slot[slot].update(yt)
        if slot not in slot_order:
            slot_order.append(slot)

    if not by_slot:
        return {"ok": False, "error": "No lyric blocks to save."}

    existing_slots = {
        str(song.get("slot_key") or "").strip()
        for song in snapshot
        if isinstance(song, dict) and str(song.get("slot_key") or "").strip()
    }

    new_snapshot: list[dict[str, Any]] = []
    for song in snapshot:
        if not isinstance(song, dict):
            continue
        item = dict(song)
        slot = str(item.get("slot_key") or "").strip()
        patch = by_slot.get(slot)
        if patch:
            old_hymn = str(item.get("hymn_id") or "")
            if patch.get("hymn_id"):
                item["hymn_id"] = patch["hymn_id"]
            if patch.get("title"):
                item["title"] = format_song_title_case(patch["title"])
            if "author" in patch:
                item["author"] = patch.get("author") or ""
            if "language" in patch:
                item["language"] = patch.get("language") or ""
            if patch.get("section"):
                item["section"] = patch["section"]
            if patch.get("slot_label"):
                item["slot_label"] = str(patch.get("slot_label") or "").strip()[:120]
            item["blocks"] = patch["blocks"]
            item["lyrics"] = patch["lyrics"] or "\n"
            new_hymn = str(patch.get("hymn_id") or item.get("hymn_id") or old_hymn)
            yt = _youtube_public_fields(
                patch.get("youtube_id"),
                patch.get("youtube_url"),
            )
            if yt:
                item.update(yt)
            elif new_hymn != old_hymn:
                item.pop("youtube_id", None)
                item.pop("youtube_url", None)
        new_snapshot.append(item)

    # Leaders may add new Mass sections (Communion, custom labels, etc.).
    for slot in slot_order:
        if slot in existing_slots:
            continue
        if len(new_snapshot) >= _MAX_SONGS:
            break
        patch = by_slot.get(slot)
        if not patch:
            continue
        label = str(patch.get("slot_label") or "").strip() or "Song"
        title = format_song_title_case(str(patch.get("title") or label).strip() or "New song")
        new_snapshot.append(
            _ensure_song_blocks(
                {
                    "slot_key": slot,
                    "slot_label": label,
                    "section": str(patch.get("section") or "").strip().lower(),
                    "hymn_id": str(patch.get("hymn_id") or f"practice-{slot}")[:120],
                    "title": title,
                    "author": str(patch.get("author") or "").strip(),
                    "language": str(patch.get("language") or "").strip(),
                    "blocks": patch.get("blocks") or [],
                    "lyrics": patch.get("lyrics") or "\n",
                    **(
                        {
                            "youtube_id": patch["youtube_id"],
                            "youtube_url": patch["youtube_url"],
                        }
                        if patch.get("youtube_id")
                        else {}
                    ),
                }
            )
        )

    tok = (token or "").strip()
    if supabase_enabled():
        try:
            _service_client().table("choir_practice_shares").update(
                {"song_snapshot": new_snapshot}
            ).eq("token", tok).execute()
        except Exception as exc:
            if not _supabase_unavailable(exc):
                raise
            logger.warning("choir_practice_shares lyrics update failed; using local store (%s)", exc)
            rows = _read_local_rows()
            for item in rows:
                if str(item.get("token") or "") == tok:
                    item["song_snapshot"] = new_snapshot
            _write_local_rows(rows)
        else:
            rows = _read_local_rows()
            changed = False
            for item in rows:
                if str(item.get("token") or "") == tok:
                    item["song_snapshot"] = new_snapshot
                    changed = True
            if changed:
                _write_local_rows(rows)
    else:
        rows = _read_local_rows()
        for item in rows:
            if str(item.get("token") or "") == tok:
                item["song_snapshot"] = new_snapshot
        _write_local_rows(rows)

    row = dict(row)
    row["song_snapshot"] = new_snapshot
    invalidate_practice_cache(tok)
    return _shape_public(row, access_granted=True, can_edit=True)


def verify_practice_share_pin(token: str, pin: str) -> dict[str, Any]:
    """Verify the leader password only (choir lyrics are open without a PIN)."""
    row = get_practice_share_by_token(token)
    if not row:
        return {"ok": False, "error": "This practice link is invalid or has expired."}
    stored_leader = row.get("leader_pin")
    # Prefer local mirror when remote row predates leader_pin column.
    if not pin_required(stored_leader):
        local = _local_row_by_token((token or "").strip())
        if local and pin_required(local.get("leader_pin")):
            stored_leader = local.get("leader_pin")
            row = {**row, "leader_pin": stored_leader}

    if not pin_required(stored_leader):
        return {
            "ok": False,
            "error": "This practice link has no leader password. Create a new share.",
            "requires_pin": True,
        }

    if verify_pin(stored_leader, pin):
        shaped = _shape_public(row, access_granted=True, can_edit=True)
        shaped["is_leader"] = True
        shaped["requires_pin"] = False
        _cache_set_shape(_shape_cache_key((token or "").strip(), unlocked=True, can_edit=True), shaped)
        return shaped

    return {"ok": False, "error": "Incorrect leader password.", "requires_pin": True}


def revoke_practice_share(token: str, *, actor_user_id: Optional[str] = None) -> dict[str, Any]:
    tok = (token or "").strip()
    if not tok:
        return {"ok": False, "error": "token is required."}
    row = get_practice_share_by_token(token)
    if not row:
        return {"ok": False, "error": "Share not found or already expired."}
    actor = (actor_user_id or "").strip()
    if actor and str(row.get("created_by") or "").strip() != actor:
        return {"ok": False, "error": "Only the creator can expire this share."}
    now = _now_iso()
    if supabase_enabled():
        try:
            _service_client().table("choir_practice_shares").update({"revoked_at": now}).eq("token", tok).execute()
        except Exception as exc:
            if not _supabase_unavailable(exc):
                raise
            logger.warning("choir_practice_shares revoke failed; using local store (%s)", exc)
            rows = _read_local_rows()
            for item in rows:
                if str(item.get("token") or "") == tok:
                    item["revoked_at"] = now
            _write_local_rows(rows)
        else:
            rows = _read_local_rows()
            changed = False
            for item in rows:
                if str(item.get("token") or "") == tok:
                    item["revoked_at"] = now
                    changed = True
            if changed:
                _write_local_rows(rows)
    else:
        rows = _read_local_rows()
        for item in rows:
            if str(item.get("token") or "") == tok:
                item["revoked_at"] = now
        _write_local_rows(rows)
    logger.info("Practice share revoked token=%s actor=%s", tok[:8], actor_user_id or "")
    invalidate_practice_cache(tok)
    return {"ok": True}


def count_active_practice_shares(
    *,
    parish_id: Optional[str] = None,
    created_by_user_id: Optional[str] = None,
) -> int:
    """Live (non-revoked, unexpired) practice shares for a parish or creator."""
    pid = (parish_id or "").strip() or None
    uid = (created_by_user_id or "").strip() or None
    if not pid and not uid:
        return 0

    rows: list[dict[str, Any]] = []
    if supabase_enabled():
        try:
            query = (
                _service_client()
                .table("choir_practice_shares")
                .select("token,expires_at,revoked_at,parish_id,created_by")
                .is_("revoked_at", "null")
                .order("created_at", desc=True)
                .limit(80)
            )
            if pid:
                query = query.eq("parish_id", pid)
            else:
                query = query.eq("created_by", uid)
            result = query.execute()
            rows = [r for r in (result.data or []) if isinstance(r, dict)]
        except Exception as exc:
            if not _supabase_unavailable(exc):
                raise
            logger.warning("choir_practice_shares active count failed; using local (%s)", exc)
            rows = []

    if not rows:
        for item in _read_local_rows():
            if not isinstance(item, dict):
                continue
            if pid and str(item.get("parish_id") or "").strip() != pid:
                continue
            if not pid and uid and str(item.get("created_by") or "").strip() != uid:
                continue
            rows.append(item)

    return sum(1 for row in rows if _row_live(row))


def list_recent_practice_shares(
    *,
    created_by_user_id: str,
    parish_id: Optional[str] = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Recent shares for the creator — active and expired (song titles only, no PIN)."""
    uid = (created_by_user_id or "").strip()
    if not uid:
        return []
    pid = (parish_id or "").strip() or None
    cap = max(1, min(int(limit or 40), 80))
    rows: list[dict[str, Any]] = []

    if supabase_enabled():
        try:
            query = (
                _service_client()
                .table("choir_practice_shares")
                .select(
                    "token,mass_date,mass_title,parish_name,celebrant,expires_at,created_at,"
                    "song_snapshot,revoked_at,created_by,parish_id"
                )
                .eq("created_by", uid)
                .order("created_at", desc=True)
                .limit(cap)
            )
            if pid:
                query = query.eq("parish_id", pid)
            result = query.execute()
            rows = [r for r in (result.data or []) if isinstance(r, dict)]
        except Exception as exc:
            if not _supabase_unavailable(exc):
                raise
            logger.warning("choir_practice_shares list failed; using local store (%s)", exc)
            rows = []

    if not rows:
        for item in _read_local_rows():
            if not isinstance(item, dict):
                continue
            if str(item.get("created_by") or "").strip() != uid:
                continue
            if pid and str(item.get("parish_id") or "").strip() != pid:
                continue
            rows.append(item)
        rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
        rows = rows[:cap]

    return [_public_share_summary(row) for row in rows if str(row.get("token") or "").strip()]


def update_practice_share_meta(
    token: str,
    *,
    parish_name: Optional[str] = None,
    celebrant: Optional[str] = None,
    mass_date: Optional[str] = None,
    mass_title: Optional[str] = None,
    leaflet_url: Optional[str] = None,
    leaflet_enabled: Optional[bool] = None,
) -> dict[str, Any]:
    """Leader/creator edit of church / priest / date / title / leaflet on a practice share."""
    tok = (token or "").strip()
    row = get_practice_share_by_token(tok)
    if not row:
        return {"ok": False, "error": "This practice link is invalid or has expired."}

    update_payload: dict[str, Any] = {}
    if parish_name is not None:
        update_payload["parish_name"] = str(parish_name or "").strip()[:240]
    if celebrant is not None:
        update_payload["celebrant"] = str(celebrant or "").strip()[:240]
    if mass_title is not None:
        update_payload["mass_title"] = str(mass_title or "").strip()[:240]
    if leaflet_url is not None:
        update_payload["leaflet_url"] = str(leaflet_url or "").strip()[:2000]
    if leaflet_enabled is not None:
        update_payload["leaflet_enabled"] = bool(leaflet_enabled)
    if mass_date is not None:
        date_str = str(mass_date or "").strip()
        if date_str:
            try:
                parsed = date.fromisoformat(date_str)
            except ValueError:
                return {"ok": False, "error": "mass_date must be YYYY-MM-DD."}
            update_payload["mass_date"] = parsed.isoformat()
            update_payload["expires_at"] = _compute_expires_at_for_mass(parsed).isoformat()

    if not update_payload:
        return _shape_public(row, access_granted=True, can_edit=True)

    optional_cols = ("leaflet_url", "leaflet_enabled")
    if supabase_enabled():
        try:
            _service_client().table("choir_practice_shares").update(update_payload).eq(
                "token", tok
            ).execute()
        except Exception as exc:
            err = str(exc)
            # PostgREST schema-cache misses often name one column; drop all optional
            # leaflet fields so the retry succeeds and Storage meta remains source of truth.
            drop = [col for col in optional_cols if col in update_payload and col in err]
            if not drop and any(col in update_payload for col in optional_cols) and (
                "PGRST204" in err or "schema cache" in err.lower()
            ):
                drop = [col for col in optional_cols if col in update_payload]
            if drop and _supabase_unavailable(exc) is False:
                try:
                    slim = {k: v for k, v in update_payload.items() if k not in drop}
                    if slim:
                        _service_client().table("choir_practice_shares").update(slim).eq(
                            "token", tok
                        ).execute()
                    logger.warning(
                        "choir_practice_shares missing columns %s; storing locally + storage meta",
                        ",".join(drop),
                    )
                except Exception as inner:
                    if not _supabase_unavailable(inner):
                        raise
                    logger.warning("choir_practice_shares meta update failed; using local (%s)", inner)
            elif not _supabase_unavailable(exc):
                raise
            else:
                logger.warning("choir_practice_shares meta update failed; using local (%s)", exc)
            _upsert_local_fields(tok, update_payload, base_row=row)
        else:
            _upsert_local_fields(tok, update_payload, base_row=row)
    else:
        _upsert_local_fields(tok, update_payload, base_row=row)

    # Durable Storage meta so A4 works on Render even when DB columns are missing.
    if "leaflet_url" in update_payload or "leaflet_enabled" in update_payload:
        save_practice_leaflet_meta(
            tok,
            leaflet_url=update_payload.get("leaflet_url"),
            leaflet_enabled=update_payload.get("leaflet_enabled"),
        )

    invalidate_practice_cache(tok)
    fresh = get_practice_share_by_token(tok) or {**row, **update_payload}
    if "leaflet_url" in update_payload and not str(fresh.get("leaflet_url") or "").strip():
        fresh = {**fresh, "leaflet_url": update_payload["leaflet_url"]}
    if "leaflet_enabled" in update_payload:
        fresh = {**fresh, "leaflet_enabled": update_payload["leaflet_enabled"]}
    return _shape_public(fresh, access_granted=True, can_edit=True)



def attach_practice_leaflet(
    token: str,
    *,
    leaflet_url: str,
    actor_user_id: str,
) -> dict[str, Any]:
    """Creator-only: attach (or replace) an A4 Mass leaflet URL on an active practice share."""
    tok = (token or "").strip()
    uid = (actor_user_id or "").strip()
    url = (leaflet_url or "").strip()
    if not tok or not uid:
        return {"ok": False, "error": "token and user are required."}
    if not url:
        return {"ok": False, "error": "leaflet_url is required."}
    if len(url) > 2000:
        return {"ok": False, "error": "leaflet_url is too long."}
    row = get_practice_share_by_token(tok)
    if not row:
        return {"ok": False, "error": "This practice link is invalid or has expired."}
    if str(row.get("created_by") or "").strip() != uid:
        return {"ok": False, "error": "Only the creator can attach a leaflet to this share."}
    if _share_status(row) != "active":
        return {"ok": False, "error": "Only active practice shares can receive a leaflet."}
    return update_practice_share_meta(tok, leaflet_url=url)


def reset_practice_leader_pin(
    token: str,
    *,
    actor_user_id: str,
) -> dict[str, Any]:
    """Creator-only: issue a new leader password (returned once in plaintext)."""
    tok = (token or "").strip()
    uid = (actor_user_id or "").strip()
    if not tok or not uid:
        return {"ok": False, "error": "token and user are required."}
    row = get_practice_share_by_token(tok)
    if not row:
        return {"ok": False, "error": "This practice link is invalid or has expired."}
    if str(row.get("created_by") or "").strip() != uid:
        return {"ok": False, "error": "Only the creator can reveal a new leader password."}

    leader_plain = generate_leader_pin()
    leader_stored = hash_pin(leader_plain)
    update_payload = {"leader_pin": leader_stored}

    def _write_local_leader() -> None:
        rows = _read_local_rows()
        for item in rows:
            if str(item.get("token") or "") == tok:
                item["leader_pin"] = leader_stored
        _write_local_rows(rows)

    if supabase_enabled():
        try:
            _service_client().table("choir_practice_shares").update(update_payload).eq(
                "token", tok
            ).execute()
        except Exception as exc:
            if not _supabase_unavailable(exc):
                raise
            logger.warning("choir_practice_shares leader pin reset failed; using local (%s)", exc)
            _write_local_leader()
        else:
            _write_local_leader()
    else:
        _write_local_leader()

    summary = _public_share_summary({**row, "leader_pin": leader_stored})
    summary["ok"] = True
    summary["leader_pin"] = leader_plain
    invalidate_practice_cache(tok)
    return summary


def reset_practice_share_pin(
    token: str,
    *,
    actor_user_id: str,
) -> dict[str, Any]:
    """Replace choir + leader PINs for a live share owned by actor. Returns plaintext once."""
    tok = (token or "").strip()
    uid = (actor_user_id or "").strip()
    if not tok or not uid:
        return {"ok": False, "error": "token and user are required."}
    row = get_practice_share_by_token(tok)
    if not row:
        return {"ok": False, "error": "This practice link is invalid or has expired."}
    if str(row.get("created_by") or "").strip() != uid:
        return {"ok": False, "error": "Only the creator can reset this PIN."}

    pin = generate_practice_pin()
    pin_stored = hash_pin(pin)
    leader_plain = generate_leader_pin(exclude=pin)
    leader_stored = hash_pin(leader_plain)
    update_payload = {"optional_pin": pin_stored, "leader_pin": leader_stored}

    def _write_local_pins() -> None:
        rows = _read_local_rows()
        for item in rows:
            if str(item.get("token") or "") == tok:
                item["optional_pin"] = pin_stored
                item["leader_pin"] = leader_stored
        _write_local_rows(rows)

    if supabase_enabled():
        try:
            _service_client().table("choir_practice_shares").update(update_payload).eq("token", tok).execute()
        except Exception as exc:
            if "leader_pin" in str(exc):
                try:
                    _service_client().table("choir_practice_shares").update(
                        {"optional_pin": pin_stored}
                    ).eq("token", tok).execute()
                except Exception as inner:
                    if not _supabase_unavailable(inner):
                        raise
                    logger.warning("choir_practice_shares pin reset failed; using local store (%s)", inner)
                _write_local_pins()
            elif not _supabase_unavailable(exc):
                raise
            else:
                logger.warning("choir_practice_shares pin reset failed; using local store (%s)", exc)
                _write_local_pins()
        else:
            _write_local_pins()
    else:
        _write_local_pins()

    summary = _public_share_summary({**row, "optional_pin": pin_stored, "leader_pin": leader_stored})
    summary["ok"] = True
    summary["pin"] = pin
    summary["leader_pin"] = leader_plain
    invalidate_practice_cache(tok)
    return summary
