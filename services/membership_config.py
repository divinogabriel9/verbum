"""Parish membership and superadmin configuration."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Optional

from services.auth_config import auth_enabled
from services.supabase_auth import AuthUser

# After an approved parish changes its name, block another change for this long.
PARISH_NAME_COOLDOWN_DAYS = 30


def _clean(value: str | None) -> str:
    return (value or "").strip()


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@lru_cache(maxsize=1)
def superadmin_emails() -> frozenset[str]:
    raw = _clean(os.environ.get("SUPERADMIN_EMAILS"))
    if not raw:
        return frozenset()
    return frozenset(e.lower() for e in raw.split(",") if e.strip())


def is_superadmin_user(user: Optional[AuthUser]) -> bool:
    if not user:
        return False
    return (user.role or "").strip() == "superadmin"


ACCOUNT_KIND_PARISH = "parish"
ACCOUNT_KIND_THEME_DESIGNER = "theme_designer"


def profile_account_kind(profile: Optional[dict[str, Any]]) -> str:
    kind = str((profile or {}).get("account_kind") or ACCOUNT_KIND_PARISH).strip().lower()
    if kind == ACCOUNT_KIND_THEME_DESIGNER:
        return ACCOUNT_KIND_THEME_DESIGNER
    return ACCOUNT_KIND_PARISH


def is_theme_designer_profile(profile: Optional[dict[str, Any]]) -> bool:
    return profile_account_kind(profile) == ACCOUNT_KIND_THEME_DESIGNER


def membership_allows_full_access(
    church_row: Optional[dict[str, Any]],
    *,
    user: Optional[AuthUser] = None,
    profile_role: Optional[str] = None,
) -> bool:
    if is_superadmin_user(user):
        return True
    if (profile_role or "").strip() == "superadmin":
        return True
    if not church_row:
        return False

    # Stripe pay-to-unlock (per parish). When billing is off, fall back to
    # manual membership_status approval.
    try:
        from services.stripe_billing import billing_enabled, parish_has_paid_access

        if billing_enabled():
            return parish_has_paid_access(church_row)
    except Exception:
        pass

    status = (church_row.get("membership_status") or "draft").strip().lower()
    return status == "approved"


def parish_name_locked_at(church_row: Optional[dict[str, Any]]) -> Optional[datetime]:
    if not church_row:
        return None
    return _parse_iso_dt(church_row.get("community_name_locked_at"))


def parish_name_last_changed_at(church_row: Optional[dict[str, Any]]) -> Optional[datetime]:
    """Timestamp of the last president/admin rename (not the initial submit lock)."""
    if not church_row:
        return None
    return _parse_iso_dt(church_row.get("community_name_changed_at"))


def parish_name_change_available_at(church_row: Optional[dict[str, Any]]) -> Optional[datetime]:
    """When an approved parish may change its name again (None = no rename cooldown yet)."""
    changed_at = parish_name_last_changed_at(church_row)
    if not changed_at:
        return None
    return changed_at + timedelta(days=PARISH_NAME_COOLDOWN_DAYS)


def parish_name_cooldown_active(church_row: Optional[dict[str, Any]]) -> bool:
    """True while an approved parish is inside the post-change cooldown window."""
    available = parish_name_change_available_at(church_row)
    if available is None:
        return False
    return datetime.now(timezone.utc) < available


def parish_name_is_locked(church_row: Optional[dict[str, Any]]) -> bool:
    """Name is not freely editable via the generic profile save.

    Once submitted (`community_name_locked_at` set), casual edits stay blocked.
    Approved presidents change the name through the dedicated change endpoint,
    which enforces the 30-day cooldown separately.
    """
    if not church_row:
        return False
    return bool(parish_name_locked_at(church_row))


def logo_is_locked(church_row: Optional[dict[str, Any]]) -> bool:
    if not church_row:
        return False
    return bool(church_row.get("logo_locked_at"))


def can_edit_logo(church_row: Optional[dict[str, Any]]) -> bool:
    if not church_row or logo_is_locked(church_row):
        return False
    if not parish_name_is_locked(church_row):
        return True
    status = (church_row.get("membership_status") or "draft").strip().lower()
    has_logo = bool((church_row.get("logo_path") or "").strip())
    return status == "approved" and not has_logo


def membership_payload(
    church_row: Optional[dict[str, Any]],
    *,
    user: Optional[AuthUser] = None,
    profile_role: Optional[str] = None,
    profile: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    row = church_row or {}
    status = (row.get("membership_status") or "draft").strip().lower()
    locked = parish_name_is_locked(row)
    logo_locked = logo_is_locked(row)
    superadmin = is_superadmin_user(user) or (profile_role or "").strip() == "superadmin"
    role = (user.role if user else None) or profile_role or "member"
    parish_role = (row.get("parish_role") or "").strip().lower() or None
    auth_on = auth_enabled()
    signed_in = user is not None
    account_kind = profile_account_kind(profile)
    is_designer = account_kind == ACCOUNT_KIND_THEME_DESIGNER and not superadmin
    full_access = membership_allows_full_access(row, user=user, profile_role=profile_role)
    can_use_full_app = (full_access or not auth_on) and not is_designer
    cooldown_active = parish_name_cooldown_active(row) if status == "approved" else False
    available_at = parish_name_change_available_at(row) if status == "approved" else None
    can_change_parish_name = (
        signed_in
        and auth_on
        and not superadmin
        and not is_designer
        and parish_role == "president"
        and status == "approved"
        and not cooldown_active
        and bool((row.get("community_name") or "").strip())
    )
    # Legacy alias: presidents change the name directly (30-day cooldown), not via request inbox.
    can_request_parish_rename = can_change_parish_name
    can_remove_celebrant = (
        signed_in
        and not is_designer
        and (superadmin or (parish_role == "president" and full_access))
    )
    billing: dict[str, Any] = {}
    try:
        from services.stripe_billing import billing_payload

        billing = billing_payload(row)
    except Exception:
        billing = {"billing_enabled": False}

    from services.free_mass_credit import free_mass_status_for_user
    from services.free_tier import (
        content_submit_quota_payload,
        is_free_tier_account,
        practice_share_quota_payload,
    )

    free_mass = free_mass_status_for_user(
        user.user_id if user else None,
        profile=profile,
        has_full_access=can_use_full_app or superadmin,
        billing_on=bool(billing.get("billing_enabled")),
    )
    can_generate_mass = bool(
        (not is_designer)
        and (can_use_full_app or superadmin or free_mass.get("can_generate_mass"))
    )
    free_tier = (not is_designer) and is_free_tier_account(
        row, user=user, profile_role=profile_role
    )

    # Songs/priests for the global catalog: paid/trial unlimited; free tier capped.
    can_submit_base = (
        signed_in and auth_on and not superadmin and not is_designer and (full_access or free_tier)
    )
    submit_quota = content_submit_quota_payload(
        is_free_tier=free_tier,
        user_id=user.user_id if user else None,
    )
    can_submit_song = bool(
        can_submit_base and (full_access or submit_quota.get("can_submit_song_quota_ok"))
    )
    can_submit_priest = bool(
        can_submit_base and (full_access or submit_quota.get("can_submit_priest_quota_ok"))
    )

    practice_active = 0
    if free_tier and user and user.user_id:
        try:
            from services.choir_practice_shares import count_active_practice_shares

            parish_id = str(row.get("parish_id") or row.get("id") or "").strip() or None
            practice_active = count_active_practice_shares(
                parish_id=parish_id,
                created_by_user_id=user.user_id,
            )
        except Exception:
            practice_active = 0
    practice_quota = practice_share_quota_payload(
        is_free_tier=free_tier,
        active_count=practice_active,
    )

    theme_seller_status: Optional[str] = None
    theme_seller_id: Optional[str] = None
    if is_designer and user and user.user_id:
        try:
            from services.theme_marketplace import get_seller_for_user

            seller = get_seller_for_user(user.user_id)
            if seller:
                theme_seller_status = str(seller.get("status") or "").strip().lower() or None
                theme_seller_id = str(seller.get("id") or "").strip() or None
        except Exception:
            pass

    return {
        "membership_status": status,
        "community_name_locked": locked,
        "logo_locked": logo_locked,
        "can_edit_parish_name": (
            not is_designer and not locked and status in {"draft", ""} and signed_in
        ),
        "can_change_parish_name": can_change_parish_name,
        "can_request_parish_rename": can_request_parish_rename,
        "parish_name_cooldown_days": PARISH_NAME_COOLDOWN_DAYS,
        "parish_name_cooldown_active": bool(cooldown_active),
        "parish_name_change_available_at": (
            available_at.isoformat() if available_at is not None else None
        ),
        "can_remove_celebrant": can_remove_celebrant,
        "can_edit_logo": signed_in and not is_designer and can_edit_logo(row),
        "can_edit_church_profile": can_use_full_app,
        "can_use_full_app": can_use_full_app,
        "can_generate_mass": can_generate_mass,
        "can_submit_song": can_submit_song,
        "can_submit_priest": can_submit_priest,
        "is_superadmin": superadmin,
        "is_free_tier": free_tier,
        "plan_tier": "free" if free_tier else ("paid" if can_use_full_app or superadmin else "none"),
        "role": (role or "member").strip().lower(),
        "parish_role": parish_role,
        "parish_id": None if is_designer else (row.get("parish_id") or row.get("id")),
        "user_id": user.user_id if user else None,
        "billing": billing,
        "account_kind": account_kind,
        "is_theme_designer": is_designer,
        "theme_seller_status": theme_seller_status,
        "theme_seller_id": theme_seller_id,
        "can_manage_theme_studio": is_designer and theme_seller_status == "approved",
        "default_route": "/themes" if is_designer else "/home",
        "premium_mass_limit": free_mass.get("premium_mass_limit", 0),
        "premium_mass_remaining": free_mass.get("premium_mass_remaining", 0),
        "premium_mass_used": bool(free_mass.get("premium_mass_used")),
        "free_tier_mass_limit": free_mass.get("free_tier_mass_limit", 0),
        "free_tier_mass_remaining": free_mass.get("free_tier_mass_remaining", 0),
        "free_tier_mass_used": bool(free_mass.get("free_tier_mass_used")),
        "next_generation_tier": free_mass.get("next_generation_tier") or "none",
        "can_use_premium_posters": bool(free_mass.get("can_use_premium_posters")),
        # Alias: free_mass_* = one-time premium tokens (legacy UI keys).
        "free_mass_limit": free_mass.get("free_mass_limit", 0),
        "free_mass_remaining": free_mass.get("free_mass_remaining", 0),
        "free_mass_used": bool(free_mass.get("free_mass_used")),
        **practice_quota,
        **submit_quota,
    }
