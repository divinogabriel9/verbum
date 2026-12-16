"""Persisted media links for Mass rite options (Our Father, Kyrie, ...).

Two scopes, both stored as small JSON documents:
  * parish   - links a parish leader made for their own parish
  * defaults - links a superadmin made; used when a parish has no link of its own
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional

from services.community_config import uploads_dir
from services.storage_assets import (
    download_service_asset,
    parish_storage_ready,
    upload_parish_asset,
    upload_shared_asset,
)

logger = logging.getLogger(__name__)

RITE_SECTIONS = frozenset(
    {"kyrie", "gloria", "sanctus", "our_father", "lamb_of_god", "penitential", "creed"}
)
_KINDS = {"audio": (".mp3", "music"), "video": (".mp4", "video")}
_SLOT_RE = re.compile(r"^[a-z_]+::[a-z0-9_-]{1,40}$")
_BASENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
_DEFAULTS_STORAGE = "shared/rite_media/defaults.json"
_PARISH_STORAGE = "rite_media.json"
_CACHE_TTL_SEC = 20.0

_lock = threading.Lock()
_cache: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}


def clean_kind(kind: str) -> Optional[str]:
    k = str(kind or "").strip().lower()
    return k if k in _KINDS else None


def clean_slot(slot: str) -> Optional[str]:
    key = str(slot or "").strip().lower()
    if not _SLOT_RE.match(key):
        return None
    section = key.split("::", 1)[0]
    return key if section in RITE_SECTIONS else None


def storage_folder(kind: str) -> str:
    return "saved_media/" + _KINDS[kind][1]


def clean_item(kind: str, item: Any) -> Optional[dict[str, str]]:
    if not isinstance(item, dict) or kind not in _KINDS:
        return None
    basename = Path(str(item.get("basename") or "").strip()).name
    if not basename or not _BASENAME_RE.match(basename):
        return None
    if not basename.lower().endswith(_KINDS[kind][0]):
        return None
    display = " ".join(str(item.get("display_name") or "").split())[:240] or basename
    return {"basename": basename, "display_name": display}


def _blank() -> dict[str, dict[str, Any]]:
    return {"audio": {}, "video": {}}


def _normalize(raw: Any) -> dict[str, dict[str, Any]]:
    out = _blank()
    if not isinstance(raw, dict):
        return out
    for kind in _KINDS:
        bucket = raw.get(kind)
        if not isinstance(bucket, dict):
            continue
        for slot, item in bucket.items():
            key = clean_slot(slot)
            ref = clean_item(kind, item)
            if key and ref:
                out[kind][key] = ref
    return out


def _local_path(scope: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", scope) or "_local"
    return uploads_dir() / "rite_media" / f"{safe}.json"


def _read(scope: str, storage_path: Optional[str]) -> dict[str, dict[str, Any]]:
    local = _blank()
    path = _local_path(scope)
    if path.is_file():
        try:
            local = _normalize(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            local = _blank()
    if storage_path and parish_storage_ready():
        try:
            raw = download_service_asset(path=storage_path)
            remote = _normalize(json.loads(raw.decode("utf-8")))
            return remote
        except Exception:
            pass
    return local


def _write(scope: str, storage_path: Optional[str], data: dict[str, dict[str, Any]], *, parish_id: str = "") -> None:
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    path = _local_path(scope)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")
    except OSError:
        logger.warning("Could not write rite media file for %s", scope, exc_info=True)
    if not parish_storage_ready():
        return
    try:
        if parish_id:
            upload_parish_asset(
                parish_id=parish_id,
                relative_path=_PARISH_STORAGE,
                raw=payload.encode("utf-8"),
                content_type="application/json",
                upsert=True,
            )
        elif storage_path:
            upload_shared_asset(
                relative_path=storage_path,
                raw=payload.encode("utf-8"),
                content_type="application/json",
                upsert=True,
            )
    except Exception:
        logger.warning("Could not upload rite media document for %s", scope, exc_info=True)


def _load(scope: str, storage_path: Optional[str]) -> dict[str, dict[str, Any]]:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(scope)
        if hit and now - hit[0] < _CACHE_TTL_SEC:
            return hit[1]
    data = _read(scope, storage_path)
    with _lock:
        _cache[scope] = (now, data)
    return data


def _scope_for_parish(parish_id: str, user_id: str) -> tuple[str, Optional[str], str]:
    pid = str(parish_id or "").strip()
    if pid:
        return f"parish_{pid}", f"parishes/{pid}/{_PARISH_STORAGE}", pid
    uid = str(user_id or "").strip()
    return (f"user_{uid}" if uid else "_local"), None, ""


def load_defaults() -> dict[str, dict[str, Any]]:
    return _load("defaults", _DEFAULTS_STORAGE)


def load_parish(parish_id: str, user_id: str = "") -> dict[str, dict[str, Any]]:
    scope, storage_path, _pid = _scope_for_parish(parish_id, user_id)
    return _load(scope, storage_path)


def set_link(
    *,
    scope_kind: str,
    kind: str,
    slot: str,
    item: Optional[dict[str, str]],
    parish_id: str = "",
    user_id: str = "",
) -> dict[str, dict[str, Any]]:
    """Set or clear (item=None) a link. ``scope_kind`` is 'default' or 'parish'."""
    if scope_kind == "default":
        scope, storage_path, pid = "defaults", _DEFAULTS_STORAGE, ""
    else:
        scope, storage_path, pid = _scope_for_parish(parish_id, user_id)
    with _lock:
        _cache.pop(scope, None)
    data = _read(scope, storage_path)
    if item:
        data[kind][slot] = item
    else:
        data[kind].pop(slot, None)
    _write(scope, storage_path, data, parish_id=pid)
    with _lock:
        _cache[scope] = (time.monotonic(), data)
    return data


def merged_links(parish_id: str, user_id: str = "") -> dict[str, dict[str, Any]]:
    """Defaults overlaid by the parish's own links, each tagged with its source."""
    defaults = load_defaults()
    own = load_parish(parish_id, user_id)
    out: dict[str, dict[str, Any]] = _blank()
    for kind in _KINDS:
        for slot, ref in (defaults.get(kind) or {}).items():
            out[kind][slot] = {**ref, "link_scope": "default"}
        for slot, ref in (own.get(kind) or {}).items():
            out[kind][slot] = {**ref, "link_scope": "parish"}
    return out
