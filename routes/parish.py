"""Parish team routes (president manages media teammates)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from services.api_security import AuthSession, require_approved_membership, require_session
from services.auth_config import app_public_url
from services.email_links import invite_signup_url
from services.email_notifications import notify_platform_invite, safe_send
from services.membership_config import is_superadmin_user
from services.platform_invites import create_invite, list_invites_for_parish
from services.parish_invites import (
    consume_parish_invite,
    validate_parish_invite_token,
)
from services.parish_store import (
    PARISH_MEMBER_LIMIT,
    get_user_parish_context,
    list_active_members,
    list_team_members,
    remove_parish_member,
)
from services.user_church_context import get_church_profile_context


class ParishInviteCreateBody(BaseModel):
    email: Optional[str] = Field(None, max_length=320)
    ttl_days: int = Field(7, ge=1, le=90)


class ParishInviteAcceptBody(BaseModel):
    token: str = Field(..., min_length=8, max_length=128)


class ParishHymnOverrideBody(BaseModel):
    lyrics: str = Field(..., min_length=1, max_length=50000)
    title: Optional[str] = Field(None, max_length=240)
    section: Optional[str] = Field(None, max_length=32)


async def require_parish_president(
    session: AuthSession = Depends(require_approved_membership),
) -> AuthSession:
    if is_superadmin_user(session.user):
        return session
    ctx = get_church_profile_context() or {}
    if (ctx.get("parish_role") or "").strip().lower() != "president":
        raise HTTPException(status_code=403, detail="Parish president access required.")
    return session


def register_parish_routes(app) -> None:
    @app.get("/api/parish/team")
    def api_parish_team(
        session: AuthSession = Depends(require_parish_president),
    ) -> dict[str, Any]:
        ctx = get_church_profile_context() or {}
        parish_id = str(ctx.get("parish_id") or "")
        if not parish_id:
            raise HTTPException(status_code=404, detail="Parish not found.")
        members = list_team_members(parish_id)
        invites = list_invites_for_parish(parish_id)
        base = app_public_url() or ""
        for row in invites:
            tok = row.get("token") or ""
            row["invite_url"] = (base + "/sign-up?invite=" + tok) if tok else ""
        return {
            "ok": True,
            "parish_id": parish_id,
            "members": members,
            "invites": invites,
            "member_limit": PARISH_MEMBER_LIMIT,
            "members_count": len(members),
        }

    @app.post("/api/parish/team/invites")
    def api_parish_create_invite(
        body: ParishInviteCreateBody,
        session: AuthSession = Depends(require_parish_president),
    ) -> dict[str, Any]:
        ctx = get_church_profile_context() or {}
        parish_id = str(ctx.get("parish_id") or "")
        parish_name = (ctx.get("community_name") or "").strip()
        if not parish_id:
            raise HTTPException(status_code=404, detail="Parish not found.")
        if not parish_name:
            raise HTTPException(
                status_code=400,
                detail="Your parish must have a name before inviting teammates.",
            )
        if len(list_active_members(parish_id)) >= PARISH_MEMBER_LIMIT:
            raise HTTPException(
                status_code=409,
                detail=f"Parish already has {PARISH_MEMBER_LIMIT} members.",
            )
        try:
            row = create_invite(
                created_by_user_id=session.user.user_id,
                email=body.email,
                community_name=parish_name,
                parish_id=parish_id,
                invite_role="media",
                ttl_days=body.ttl_days,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        tok = row.get("token") or ""
        invite_url = invite_signup_url(tok) if tok else ""
        emailed = False
        invite_email = (row.get("email") or body.email or "").strip().lower()
        if invite_email and invite_url:
            emailed = safe_send(
                "parish_invite",
                notify_platform_invite,
                email=invite_email,
                invite_url=invite_url,
                community_name=parish_name,
                invite_role="media",
                note="",
            ).ok
        return {"ok": True, "invite": row, "invite_url": invite_url, "emailed": emailed}

    @app.post("/api/parish/team/invites/accept")
    def api_parish_accept_invite(
        body: ParishInviteAcceptBody,
        session: AuthSession = Depends(require_session),
    ) -> dict[str, Any]:
        try:
            row = consume_parish_invite(body.token.strip(), accepted_by_user_id=session.user.user_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        ctx = get_user_parish_context(session.user.user_id)
        return {"ok": True, "invite": row, "parish": ctx}

    @app.get("/api/parish/team/invites/validate")
    def api_parish_validate_invite(token: str = "") -> dict[str, Any]:
        row = validate_parish_invite_token(token)
        if not row:
            return {"ok": False, "error": "Invalid or expired invite."}
        from services.parish_store import get_parish_by_id

        parish = get_parish_by_id(str(row.get("parish_id") or ""))
        email = (row.get("email") or "").strip()
        return {
            "ok": True,
            "parish_name": (parish or {}).get("community_name") or "",
            "email_locked": bool(email),
            "email": email or None,
        }

    @app.delete("/api/parish/team/members/{user_id}")
    def api_parish_remove_member(
        user_id: str,
        session: AuthSession = Depends(require_parish_president),
    ) -> dict[str, Any]:
        ctx = get_church_profile_context() or {}
        parish_id = str(ctx.get("parish_id") or "")
        from services.parish_store import get_member_for_user

        target = get_member_for_user(user_id)
        if not target or str(target.get("parish_id") or "") != parish_id:
            raise HTTPException(status_code=404, detail="Team member not found on your parish.")
        try:
            remove_parish_member(user_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @app.get("/api/parish/hymn-overrides")
    def api_parish_hymn_overrides(
        session: AuthSession = Depends(require_approved_membership),
    ) -> dict[str, Any]:
        from services.parish_hymn_overrides import list_overrides_for_parish

        ctx = get_user_parish_context(session.user.user_id) or {}
        parish_id = str(ctx.get("parish_id") or "").strip()
        if not parish_id:
            raise HTTPException(status_code=404, detail="Join a parish to manage parish lyrics.")
        return {"ok": True, "parish_id": parish_id, "items": list_overrides_for_parish(parish_id)}

    @app.put("/api/parish/hymn-overrides/{section}/{hymn_id:path}")
    def api_parish_save_hymn_override(
        section: str,
        hymn_id: str,
        body: ParishHymnOverrideBody,
        session: AuthSession = Depends(require_approved_membership),
    ) -> dict[str, Any]:
        from services.parish_hymn_overrides import save_override

        ctx = get_user_parish_context(session.user.user_id) or {}
        parish_id = str(ctx.get("parish_id") or "").strip()
        if not parish_id:
            raise HTTPException(status_code=404, detail="Join a parish to save parish lyrics.")
        sec = (body.section or section or "").strip().lower()
        result = save_override(
            parish_id,
            hymn_id=hymn_id,
            section=sec,
            lyrics=body.lyrics,
            title=body.title or "",
            updated_by=session.user.user_id,
        )
        if not result.get("ok"):
            raise HTTPException(status_code=400, detail=result.get("error") or "Save failed.")
        return result

    @app.delete("/api/parish/hymn-overrides/{section}/{hymn_id:path}")
    def api_parish_clear_hymn_override(
        section: str,
        hymn_id: str,
        session: AuthSession = Depends(require_approved_membership),
    ) -> dict[str, Any]:
        from services.parish_hymn_overrides import clear_override

        ctx = get_user_parish_context(session.user.user_id) or {}
        parish_id = str(ctx.get("parish_id") or "").strip()
        if not parish_id:
            raise HTTPException(status_code=404, detail="Join a parish to sync lyrics.")
        result = clear_override(parish_id, hymn_id=hymn_id, section=section)
        if not result.get("ok"):
            raise HTTPException(status_code=400, detail=result.get("error") or "Sync failed.")
        return result

    def _deck_dna_parish_id(session: Optional[AuthSession]) -> str:
        if session and session.user and session.user.user_id:
            try:
                ctx = get_user_parish_context(session.user.user_id) or {}
                pid = str(ctx.get("parish_id") or "").strip()
                if pid:
                    return pid
            except Exception:
                pass
        profile = get_church_profile_context() or {}
        return str(profile.get("parish_id") or "").strip() or "local"

    @app.get("/api/parish/deck-dna")
    def api_parish_deck_dna_status(
        session: Optional[AuthSession] = Depends(require_approved_membership),
    ) -> dict[str, Any]:
        from services.parish_deck_dna import get_dna_status

        return get_dna_status(_deck_dna_parish_id(session))

    @app.get("/api/parish/deck-dna/scaffold")
    def api_parish_deck_dna_scaffold(
        session: Optional[AuthSession] = Depends(require_approved_membership),
    ):
        from fastapi.responses import FileResponse

        from services.parish_deck_dna import ensure_scaffold_cached

        try:
            path = ensure_scaffold_cached()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not build scaffold: {exc}") from exc
        return FileResponse(
            path,
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            filename="ParishDeckDNA_scaffold.pptx",
        )

    @app.post("/api/parish/deck-dna")
    async def api_parish_deck_dna_upload(
        file: UploadFile = File(...),
        session: Optional[AuthSession] = Depends(require_approved_membership),
    ) -> dict[str, Any]:
        from services.parish_deck_dna import save_dna_supabase, scan_deck_dna

        name = (file.filename or "").lower()
        if not name.endswith(".pptx"):
            raise HTTPException(status_code=400, detail="Upload a .pptx Parish Deck DNA file.")
        raw = await file.read()
        if len(raw) < 1024:
            raise HTTPException(status_code=400, detail="File is too small to be a valid PPTX.")
        if len(raw) > 80 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="File must be at most 80 MB.")

        import tempfile
        from pathlib import Path

        with tempfile.NamedTemporaryFile(suffix=".pptx", delete=False) as tmp:
            tmp.write(raw)
            tmp_path = Path(tmp.name)
        try:
            scanned = scan_deck_dna(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)

        if not scanned.get("ok"):
            raise HTTPException(
                status_code=400,
                detail=scanned.get("error") or "DNA scan failed — check LFDNA footer labels.",
            )

        parish_id = _deck_dna_parish_id(session)
        saved = save_dna_supabase(parish_id, raw, scanned["slide_map"])
        return {
            "ok": True,
            "parish_id": parish_id,
            "slide_map": scanned["slide_map"],
            "slots_found": scanned.get("slots_found") or [],
            "slide_count": scanned.get("slide_count"),
            "notes": scanned.get("notes") or "",
            "updated_at": saved.get("updated_at") or "",
            "storage_path": saved.get("storage_path"),
            "warning": saved.get("warning"),
            "message": "Parish Deck DNA saved. New Mass decks will use your styled master.",
        }

    @app.delete("/api/parish/deck-dna")
    def api_parish_deck_dna_clear(
        session: Optional[AuthSession] = Depends(require_approved_membership),
    ) -> dict[str, Any]:
        from services.parish_deck_dna import clear_dna_supabase

        parish_id = _deck_dna_parish_id(session)
        clear_dna_supabase(parish_id)
        return {"ok": True, "parish_id": parish_id, "message": "Parish Deck DNA cleared. Theme 1 master restored."}

    @app.get("/api/parish/submissions/songs/pending")
    def api_parish_pending_songs(
        session: AuthSession = Depends(require_parish_president),
    ) -> dict[str, Any]:
        from services.pending_submissions import list_pending_songs_for_parish

        ctx = get_church_profile_context() or {}
        parish_id = str(ctx.get("parish_id") or "").strip()
        if not parish_id:
            raise HTTPException(status_code=404, detail="Parish not found.")
        return {"ok": True, "pending": list_pending_songs_for_parish(parish_id)}

    @app.post("/api/parish/submissions/songs/{submission_id}/approve")
    def api_parish_approve_song(
        submission_id: str,
        session: AuthSession = Depends(require_parish_president),
    ) -> dict[str, Any]:
        from services.pending_submissions import approve_practice_lyric_update_as_parish

        ctx = get_church_profile_context() or {}
        parish_id = str(ctx.get("parish_id") or "").strip()
        if not parish_id:
            raise HTTPException(status_code=404, detail="Parish not found.")
        result = approve_practice_lyric_update_as_parish(
            submission_id,
            parish_id=parish_id,
            acting_user_id=session.user.user_id,
        )
        if not result.get("ok"):
            raise HTTPException(status_code=400, detail=result.get("error") or "Could not approve.")
        return result
