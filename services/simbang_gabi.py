"""
Simbang Gabi (Misa de Aguinaldo) — nine-night Advent novena before Christmas.

Two schedules share the same nine numbered nights:

* ``dawn``    — Dec 16–24. Night N is Dec (15 + N).
* ``evening`` — Dec 15–23. Night N is Dec (14 + N). Weekday evening Masses use the
  *next* day's readings (Manila circular practice); Saturday evening is the
  anticipated Sunday Mass and Sunday evening keeps the Sunday readings.

The first dawn Mass (Dec 16) has its own CBCP-approved readings — Friday of the
3rd week of Advent (Is 56:1-3, 6-8 / Jn 5:33-36) — instead of the weekday of the
date. Sundays inside the novena always use the Sunday formulary.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from typing import Any, Mapping, Optional

SCHEDULE_DAWN = "dawn"
SCHEDULE_EVENING = "evening"
SCHEDULES = (SCHEDULE_DAWN, SCHEDULE_EVENING)

# Friday of the 3rd week of Advent (Is 56:1-3a, 6-8 / Jn 5:33-36). Advent weekday
# readings before Dec 17 are a single cycle, so any year's Friday works as the source.
NIGHT_ONE_READINGS_DATE = "2023-12-15"

_NIGHT_ONE_SOURCE: dict[str, Any] = {
    "date": NIGHT_ONE_READINGS_DATE,
    "monthDay": "12/15",
    "season": "Advent",
    "readings": {
        "firstReading": "Isaiah 56:1-3a, 6-8",
        "psalm": "Psalm 67:2-3, 5, 7-8",
        "gospel": "John 5:33-36",
    },
    "usccbLink": "https://bible.usccb.org/bible/readings/121523.cfm",
    "psalmResponse": "O God, let all the nations praise you.",
}


def static_readings_payload(date: str) -> Optional[dict[str, Any]]:
    """Lectionary-API-shaped payload for readings the public API does not carry."""
    if (date or "").strip()[:10] == NIGHT_ONE_READINGS_DATE:
        return {**_NIGHT_ONE_SOURCE, "readings": dict(_NIGHT_ONE_SOURCE["readings"])}
    return None


_WHITE_HEX = "#F2F0E8"
_WHITE_RGB = (242, 240, 232)


@dataclass(frozen=True)
class SimbangGabiInfo:
    schedule: str
    night: int
    mass_date: str
    readings_date: str
    readings_note: str
    sunday_formulary: bool

    @property
    def title(self) -> str:
        return f"Simbang Gabi – Night {self.night} of 9"

    def as_dict(self) -> dict[str, Any]:
        return {
            "schedule": self.schedule,
            "night": self.night,
            "mass_date": self.mass_date,
            "readings_date": self.readings_date,
            "readings_note": self.readings_note,
            "sunday_formulary": self.sunday_formulary,
            "title": self.title,
        }


def normalize_schedule(value: Optional[str]) -> str:
    raw = (value or "").strip().lower()
    return raw if raw in SCHEDULES else ""


def _parse_date(date: str) -> Optional[_dt.date]:
    try:
        return _dt.datetime.strptime((date or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _readings_note(mass: _dt.date, readings_iso: str, *, sunday: bool) -> str:
    if sunday:
        return "Sunday readings"
    if readings_iso == NIGHT_ONE_READINGS_DATE:
        return "Philippine Dec 16 Simbang Gabi readings"
    rd = _parse_date(readings_iso)
    if rd is None or rd == mass:
        return "Readings of the day"
    return f"Readings of {rd.strftime('%A')}, {rd.strftime('%B')} {rd.day}"


def resolve_simbang_gabi(date: str, schedule: Optional[str]) -> Optional[SimbangGabiInfo]:
    """Return night + readings source for a Simbang Gabi Mass, or None when not applicable."""
    sched = normalize_schedule(schedule)
    mass = _parse_date(date)
    if not sched or mass is None or mass.month != 12:
        return None

    if sched == SCHEDULE_DAWN:
        if not 16 <= mass.day <= 24:
            return None
        night = mass.day - 15
        sunday = mass.weekday() == 6
        readings = mass
        if not sunday and mass.day == 16:
            readings_iso = NIGHT_ONE_READINGS_DATE
            return SimbangGabiInfo(
                schedule=sched,
                night=night,
                mass_date=mass.isoformat(),
                readings_date=readings_iso,
                readings_note=_readings_note(mass, readings_iso, sunday=False),
                sunday_formulary=False,
            )
    else:
        if not 15 <= mass.day <= 23:
            return None
        night = mass.day - 14
        readings = mass if mass.weekday() == 6 else mass + _dt.timedelta(days=1)
        # Sunday evening keeps Sunday; Saturday evening anticipates Sunday.
        sunday = readings.weekday() == 6
        if not sunday and readings.day == 16:
            readings_iso = NIGHT_ONE_READINGS_DATE
            return SimbangGabiInfo(
                schedule=sched,
                night=night,
                mass_date=mass.isoformat(),
                readings_date=readings_iso,
                readings_note=_readings_note(mass, readings_iso, sunday=False),
                sunday_formulary=False,
            )

    readings_iso = readings.isoformat()
    return SimbangGabiInfo(
        schedule=sched,
        night=night,
        mass_date=mass.isoformat(),
        readings_date=readings_iso,
        readings_note=_readings_note(mass, readings_iso, sunday=sunday),
        sunday_formulary=sunday,
    )


def apply_simbang_gabi_to_payload(
    payload: Optional[Mapping[str, Any]],
    info: SimbangGabiInfo,
) -> Optional[dict[str, Any]]:
    if not payload:
        return None
    out = dict(payload)
    existing = str(out.get("title") or "").strip()
    if existing and existing != info.title:
        out["title_generic"] = existing
    out["title"] = info.title
    out["celebration"] = info.title
    out["simbang_gabi"] = info.as_dict()
    return out


def white_liturgical_color(base: Mapping[str, Any]) -> dict[str, Any]:
    """Marian votive Mass — white vestments, keeping the Advent season key."""
    out = dict(base)
    out["color_name"] = "White"
    out["hex"] = _WHITE_HEX
    out["rgb"] = _WHITE_RGB
    return out


def liturgical_color_for_payload(
    base: Mapping[str, Any],
    payload: Optional[Mapping[str, Any]],
) -> Mapping[str, Any]:
    if payload and payload.get("simbang_gabi"):
        return white_liturgical_color(base)
    return base
