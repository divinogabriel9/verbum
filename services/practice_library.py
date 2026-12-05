"""Push choir-practice lyric edits into the song library.

SA: writes the global catalog immediately.
Choir / parish members: create a pending submission for SA or parish-president approval.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from services.api_security import AuthSession
from services.auth_config import supabase_enabled
from services.choir_practice_shares import (
    _lyrics_from_blocks,
    _normalize_practice_blocks,
    update_practice_share_lyrics,
)
from services.membership_config import is_superadmin_user
from services.pending_submissions import _alert_song, _insert_submission_db, _membership_blocks_content_submit
from services.song_catalog import format_song_title_case, polish_lyrics_text, save_lyrics_song, update_lyrics

logger = logging.getLogger(__name__)


def _song_plain_lyrics(raw: dict[str, Any]) -> str:
    blocks = _normalize_practice_blocks(raw.get("blocks"))
    if blocks:
        # Library save keeps only enabled blocks (choir-facing cut).
        text = _lyrics_from_blocks(blocks, include_disabled=False)
        if text.strip():
            return polish_lyrics_text(text)
    return polish_lyrics_text(str(raw.get("lyrics") or ""))


def _apply_global_library_update(song: dict[str, Any], *, acting_user_id: str | None) -> dict[str, Any]:
    hymn_id = str(song.get("hymn_id") or "").strip()
    title = format_song_title_case(str(song.get("title") or "").strip())
    lyrics = _song_plain_lyrics(song)
    section = str(song.get("section") or "meditation").strip().lower() or "meditation"
    language = str(song.get("language") or "English").strip() or "English"
    author = str(song.get("author") or "").strip()
    if not lyrics:
        return {"ok": False, "error": "Lyrics are empty.", "hymn_id": hymn_id, "title": title}
    if not title and not hymn_id:
        return {"ok": False, "error": "Song title is required.", "hymn_id": hymn_id, "title": title}

    if hymn_id:
        if update_lyrics(section, hymn_id, lyrics):
            return {
                "ok": True,
                "mode": "updated",
                "hymn_id": hymn_id,
                "title": title or hymn_id,
                "section": section,
            }
        # Fall through to upsert by title if id/section pair was missing.

    result = save_lyrics_song(
        title=title or "Untitled",
        lyrics=lyrics,
        sections=[section],
        language=language,
        author=author,
        updated_by=acting_user_id,
    )
    if not result.get("ok"):
        return {
            "ok": False,
            "error": result.get("error") or "Could not save to catalog.",
            "hymn_id": hymn_id,
            "title": title,
        }
    return {
        "ok": True,
        "mode": "upserted",
        "hymn_id": str(result.get("id") or hymn_id or ""),
        "title": str(result.get("title") or title),
        "section": section,
    }


def _submit_library_update(
    session: AuthSession,
    song: dict[str, Any],
    *,
    practice_token: str,
) -> dict[str, Any]:
    blocked = _membership_blocks_content_submit(session)
    if blocked:
        return blocked

    hymn_id = str(song.get("hymn_id") or "").strip()
    title = format_song_title_case(str(song.get("title") or "").strip())
    lyrics = _song_plain_lyrics(song)
    section = str(song.get("section") or "meditation").strip().lower() or "meditation"
    language = str(song.get("language") or "English").strip() or "English"
    author = str(song.get("author") or "").strip()
    if not lyrics:
        return {"ok": False, "error": "Lyrics are empty.", "hymn_id": hymn_id, "title": title}
    if not title:
        return {"ok": False, "error": "Song title is required.", "hymn_id": hymn_id, "title": title}
    if not hymn_id:
        return {
            "ok": False,
            "error": "Only catalog-linked songs can be submitted to the library from practice.",
            "title": title,
        }

    payload = {
        "title": title,
        "lyrics": lyrics,
        "sections": [section],
        "language": language,
        "author": author,
        "gospel_moods": [],
        "hymn_id": hymn_id,
        "update_existing": True,
        "source": "practice_edit",
        "practice_token": (practice_token or "")[:80],
        "possible_matches": [],
    }
    if supabase_enabled():
        row = _insert_submission_db(session, kind="song", payload=payload)
    else:
        import uuid

        from services.pending_submissions import _SONGS_PATH, _now_iso, _read_rows, _write_rows

        row = {
            "id": uuid.uuid4().hex,
            "status": "pending",
            "created_at": _now_iso(),
            "submitted_by_user_id": session.user.user_id,
            "submitted_by_email": session.user.email or "",
            "payload": payload,
            "parish_id": None,
        }
        rows = _read_rows(_SONGS_PATH)
        rows.append(row)
        _write_rows(_SONGS_PATH, rows)
    try:
        _alert_song(session, payload, [])
    except Exception:
        logger.warning("practice library submit alert failed", exc_info=True)
    return {
        "ok": True,
        "pending": True,
        "mode": "pending",
        "submission_id": row.get("id"),
        "hymn_id": hymn_id,
        "title": title,
        "message": (
            "Submitted for approval. A superadmin or your parish president can "
            "approve this library update."
        ),
    }


def save_practice_lyrics_to_library(
    *,
    token: str,
    songs_update: list[dict[str, Any]],
    session: Optional[AuthSession],
    confirm: str = "",
) -> dict[str, Any]:
    """Save practice snapshot, then push catalog-linked songs to the library."""
    if not session:
        return {
            "ok": False,
            "error": "Sign in to LiturgyFlow to save lyrics to the library.",
            "requires_auth": True,
        }

    practice = update_practice_share_lyrics(token, songs_update=songs_update)
    if not practice.get("ok"):
        return practice

    is_sa = is_superadmin_user(session.user)
    if not is_sa and str(confirm or "").strip().lower() != "confirm":
        return {
            "ok": False,
            "error": 'Type "confirm" to submit library updates for approval.',
            "requires_confirm": True,
        }

    results: list[dict[str, Any]] = []
    for raw in songs_update:
        if not isinstance(raw, dict):
            continue
        if not str(raw.get("hymn_id") or "").strip():
            continue
        if is_sa:
            results.append(
                _apply_global_library_update(
                    raw, acting_user_id=session.user.user_id
                )
            )
        else:
            results.append(
                _submit_library_update(session, raw, practice_token=token)
            )

    if not results:
        out = dict(practice)
        out["library"] = {
            "ok": False,
            "error": "No catalog-linked songs to update. Pick a library song first.",
            "results": [],
        }
        return out

    ok_count = sum(1 for r in results if r.get("ok"))
    pending_count = sum(1 for r in results if r.get("pending"))
    out = dict(practice)
    out["library"] = {
        "ok": ok_count > 0,
        "is_superadmin": is_sa,
        "updated": ok_count - pending_count if is_sa else 0,
        "pending": pending_count,
        "results": results,
        "message": (
            f"Updated {ok_count} song(s) in the global library."
            if is_sa and ok_count
            else (
                f"Submitted {pending_count} song(s) for approval."
                if pending_count
                else (results[0].get("error") if results else "Nothing saved.")
            )
        ),
    }
    if ok_count < 1:
        out["library"]["ok"] = False
        out["library"]["error"] = out["library"]["message"]
    return out
