"""Season-aware Mass rite defaults (Gloria, Creed, Gospel acclamation).

Roman Rite norms used here (simplified for Mass Builder):
- Gloria omitted in Advent and Lent, except solemnities/feasts and a few
  elevated days (Palm Sunday, Holy Thursday, Easter Vigil).
- Gloria expected on Sundays outside Advent/Lent, and throughout Christmas /
  Easter / Pentecost days in this product's season keys.
- Creed on Sundays and elevated celebrations; omitted on ordinary weekdays.
- Lent uses a Gospel acclamation refrain instead of Alleluia.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Mapping, Optional, TypedDict, Union

DateInput = Union[_dt.date, str]

_SEASON_ALIASES = {
    "ordinary": "ordinary_time",
    "ot": "ordinary_time",
    "xmas": "christmas",
    "nativity": "christmas",
}

# Elevated celebrations that keep / restore Gloria even inside Advent or Lent.
_GLORIA_EXCEPTION_RE = re.compile(
    r"\bsolemnity\b"
    r"|\bfeast of\b"
    r"|\bpalm sunday\b"
    r"|\bpassion of the lord\b"
    r"|\bpassion sunday\b"
    r"|\bholy thursday\b"
    r"|evening mass of the lord'?s supper"
    r"|\beaster vigil\b"
    r"|\bimmaculate conception\b"
    r"|\bannunciation\b"
    r"|\bjoseph,?\s+spouse\b"
    r"|\bst\.?\s*joseph\b"
    r"|\bsaint joseph\b"
    r"|\bpresentation of the lord\b"
    r"|\bbaptism of the lord\b"
    r"|\bepiphany\b"
    r"|\bascension\b"
    r"|\btrinity sunday\b"
    r"|\bcorpus christi\b"
    r"|\ball saints\b"
    r"|\bassumption\b"
    r"|\bsacred heart\b"
    r"|\bchrist the king\b"
    r"|\bholy family\b"
    r"|mary,?\s+mother of god"
    r"|\bour lady of\b"
    r"|\bdedication of\b"
    r"|\bnativity of\b",
    re.IGNORECASE,
)

_CREED_ELEVATED_RE = _GLORIA_EXCEPTION_RE


class SeasonRiteDefaults(TypedDict):
    season: str
    gloria_choice: str  # english | none  (latin left to user pin / prior pick)
    creed_mode: str  # on | none  (form nicene/apostles left to language / habits)
    gospel_acclamation_style: str  # alleluia | lenten
    gloria_reason: str
    creed_reason: str
    is_sunday: bool
    elevated: bool


def normalize_season_key(season: str | None) -> str:
    sk = str(season or "").strip().lower().replace(" ", "_").replace("-", "_")
    sk = _SEASON_ALIASES.get(sk, sk)
    return sk or "ordinary_time"


def _parse_date(date: DateInput | None) -> Optional[_dt.date]:
    if date is None or date == "":
        return None
    if isinstance(date, _dt.date):
        return date
    text = str(date).strip()[:10]
    if len(text) < 8:
        return None
    try:
        return _dt.datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def celebration_is_elevated(title: str | None, celebration: str | None = None) -> bool:
    blob = f"{title or ''} {celebration or ''}".strip()
    if not blob:
        return False
    return bool(_GLORIA_EXCEPTION_RE.search(blob))


def season_rite_defaults(
    *,
    season: str | None = None,
    date: DateInput | None = None,
    title: str | None = None,
    celebration: str | None = None,
    preferred_gloria: str | None = "english",
) -> SeasonRiteDefaults:
    """Return Gloria / Creed / acclamation defaults for a Mass day."""
    season_key = normalize_season_key(season)
    d = _parse_date(date)
    is_sunday = bool(d and d.weekday() == 6)
    elevated = celebration_is_elevated(title, celebration)

    gloria_pref = str(preferred_gloria or "english").strip().lower()
    if gloria_pref not in {"english", "latin"}:
        gloria_pref = "english"

    # Gospel acclamation: Alleluia except throughout Lent (incl. Palm Sunday).
    if season_key == "lent":
        acclamation = "lenten"
    else:
        acclamation = "alleluia"

    # Gloria
    if season_key in {"advent", "lent"} and not elevated:
        gloria = "none"
        gloria_reason = f"omitted_{season_key}"
    elif season_key in {"christmas", "easter", "pentecost"}:
        gloria = gloria_pref
        gloria_reason = f"season_{season_key}"
    elif elevated:
        gloria = gloria_pref
        gloria_reason = "elevated_celebration"
    elif is_sunday:
        gloria = gloria_pref
        gloria_reason = "sunday"
    else:
        gloria = "none"
        gloria_reason = "weekday"

    # Creed: Sundays + elevated days. Form (Nicene/Apostles) is not forced here.
    if is_sunday or elevated or bool(_CREED_ELEVATED_RE.search(f"{title or ''} {celebration or ''}")):
        creed_mode = "on"
        creed_reason = "sunday" if is_sunday and not elevated else "elevated_celebration"
    else:
        creed_mode = "none"
        creed_reason = "weekday"

    return SeasonRiteDefaults(
        season=season_key,
        gloria_choice=gloria,
        creed_mode=creed_mode,
        gospel_acclamation_style=acclamation,
        gloria_reason=gloria_reason,
        creed_reason=creed_reason,
        is_sunday=is_sunday,
        elevated=elevated,
    )


def season_rite_defaults_from_preview(
    preview: Mapping[str, Any] | None,
    *,
    preferred_gloria: str | None = "english",
) -> SeasonRiteDefaults:
    data = preview or {}
    season = data.get("season") or ""
    if not season and isinstance(data.get("liturgical_color"), Mapping):
        season = data["liturgical_color"].get("season") or ""
    date = data.get("__previewDate") or data.get("date") or data.get("mass_date") or ""
    return season_rite_defaults(
        season=str(season or ""),
        date=str(date or ""),
        title=str(data.get("title") or ""),
        celebration=str(data.get("celebration") or ""),
        preferred_gloria=preferred_gloria,
    )
