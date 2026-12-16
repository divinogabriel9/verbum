"""Fast readings payloads for dashboard cards (no song discovery)."""

from __future__ import annotations

import time
from typing import Any, Optional

from services.gospel_quote_extractor import (
    extract_gospel_slide_quote,
    preferred_slide_quote,
    preferred_slide_sentence_index,
    split_slide_sentences,
)
from services.liturgical_calendar import get_liturgical_color
from services.lectionary_service import get_liturgical_data, payload_complete
from services.lectionary_store import get_cached
from services.mass_language import normalize_mass_language
from services.simbang_gabi import liturgical_color_for_payload, resolve_simbang_gabi
from services.mass_text_format import synopsis_from_reading
from services.usccb_readings import (
    collect_psalm_refrain_options,
    format_psalm_text,
    repair_eaten_r_refrain,
)

# Memory keys are (date, language) tuples.
_MEMORY: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_MEMORY_TTL_S = 600.0
_MEMORY_INCOMPLETE_TTL_S = 15.0


def invalidate_readings_memory(date: str, language: str | None = None) -> None:
    d = (date or "").strip()
    lang = normalize_mass_language(language) if language else None
    for key in list(_MEMORY.keys()):
        if key[0] != d:
            continue
        if lang is None or key[1] == lang:
            _MEMORY.pop(key, None)


def _liturgical_json(lc: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not lc:
        return None
    return {
        "color_name": lc.get("color_name"),
        "hex": lc.get("hex"),
        "season": lc.get("season"),
        "rgb": list(lc.get("rgb", ())),
    }


def _build_payload(d: str, data: dict[str, Any]) -> dict[str, Any]:
    liturgical_color = liturgical_color_for_payload(get_liturgical_color(d), data)
    gospel_text = (data.get("gospel_text") or "").strip()
    # Always re-derive the slide quote from the gospel body so a stale/bad
    # cached ``gospel_slide_quote`` cannot poison the Mass Builder dropdown.
    gospel_slide_quote = (
        extract_gospel_slide_quote(gospel_text, max_chars=300) if gospel_text else ""
    ) or (data.get("gospel_slide_quote") or "").strip()
    base_quote = gospel_slide_quote or gospel_text or ""
    sentences = split_slide_sentences(base_quote)
    fr_txt = data.get("first_reading_text") or ""
    sr_txt = data.get("second_reading_text") or ""
    raw_psalm = repair_eaten_r_refrain((data.get("psalm_text") or "").split(" or ", 1)[0].strip())
    psalm_verses = (data.get("psalm_verses") or "").strip()
    psalm_ref = str(data.get("psalm") or "").strip()
    psalm_resp = repair_eaten_r_refrain((data.get("psalm_response") or "").strip())

    return {
        "ok": True,
        "date": d,
        "title": data.get("title") or "Sunday Mass Celebration",
        "gospel_reference": data.get("gospel_reference") or "N/A",
        "season": data.get("season") or "",
        "lectionary_cycle": data.get("lectionary_cycle") or "",
        "liturgical_color": _liturgical_json(liturgical_color),
        "gospel_text_length": len(gospel_text),
        "sentences": sentences,
        "sentence_count": len(sentences),
        "preferred_sentence_index": preferred_slide_sentence_index(sentences) if sentences else 0,
        "quote_attribution": data.get("quote_attribution"),
        "gospel_quote": (preferred_slide_quote(base_quote) or "").strip(),
        "gospel_synopsis": synopsis_from_reading(gospel_text, max_chars=320) if gospel_text else "",
        "first_reading_reference": str(data.get("first_reading") or "").strip(),
        "first_reading_excerpt": synopsis_from_reading(fr_txt, max_chars=720) if fr_txt else "",
        "second_reading_reference": str(data.get("second_reading") or "").strip(),
        "second_reading_excerpt": synopsis_from_reading(sr_txt, max_chars=720) if sr_txt else "",
        "psalm_text": raw_psalm,
        "psalm_verses": psalm_verses,
        "psalm_response": psalm_resp,
        "psalm_reference": psalm_ref,
        "psalm": psalm_ref,
        # Full responsorial text (R. refrain + stanzas) for calendar / viewing only.
        "psalm_full_text": format_psalm_text(psalm_resp or raw_psalm, psalm_verses),
        "psalm_refrains": collect_psalm_refrain_options(
            raw_psalm,
            psalm_ref,
            psalm_response=psalm_resp,
        ),
        "gospel_text": gospel_text,
        "gospel_acclamation": str(data.get("gospel_acclamation") or "").strip(),
        "gospel_slide_quote": gospel_slide_quote,
        "readings_complete": payload_complete(data),
        "readings_language": str(data.get("readings_language") or "english"),
        "simbang_gabi": data.get("simbang_gabi") or None,
    }


def readings_snapshot(
    date: str,
    *,
    force_refresh: bool = False,
    language: str = "english",
    simbang_gabi: str = "",
) -> tuple[dict[str, Any], bool]:
    """
    Return (payload, served_from_persistent_cache).

    ``served_from_persistent_cache`` is True when SQLite already had the date
    before any network fetch (safe for longer HTTP cache headers).
    """
    d = (date or "").strip()
    if not d:
        return {"ok": False, "error": "Date required (YYYY-MM-DD)."}, False

    lang = normalize_mass_language(language)
    sg_info = resolve_simbang_gabi(d, simbang_gabi)
    sg_key = sg_info.schedule if sg_info else ""
    mem_key = (d, lang, sg_key)

    now = time.monotonic()
    if force_refresh:
        invalidate_readings_memory(d, language=lang)
    else:
        mem = _MEMORY.get(mem_key)
        if mem:
            age = now - mem[0]
            complete = bool(mem[1].get("readings_complete"))
            ttl = _MEMORY_TTL_S if complete else _MEMORY_INCOMPLETE_TTL_S
            if age < ttl:
                return mem[1], True

    cache_date = sg_info.readings_date if sg_info else d
    had_persistent = False if lang in {"tagalog", "cebuano"} else get_cached(cache_date) is not None
    data = get_liturgical_data(
        d,
        force_refresh=force_refresh,
        language=lang,
        simbang_gabi=sg_key,
    )
    if not data:
        payload = {
            "ok": False,
            "error": "Unable to fetch liturgical data. Use a valid date (YYYY-MM-DD).",
            "readings_complete": False,
        }
        return payload, had_persistent

    payload = _build_payload(d, data)
    _MEMORY[mem_key] = (now, payload)
    return payload, had_persistent or (lang not in {"tagalog", "cebuano"} and get_cached(cache_date) is not None)


def warm_readings_for_date(date: str) -> None:
    """Pre-load readings into memory/SQLite (startup or cron)."""
    try:
        readings_snapshot(date)
    except Exception:
        pass
