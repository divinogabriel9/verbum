from __future__ import annotations

from unittest.mock import patch

from services.simbang_gabi import (
    NIGHT_ONE_READINGS_DATE,
    apply_simbang_gabi_to_payload,
    liturgical_color_for_payload,
    resolve_simbang_gabi,
)


def _r(date: str, schedule: str):
    return resolve_simbang_gabi(date, schedule)


def test_evening_dec15_is_night_one_with_philippine_dec16_readings():
    info = _r("2026-12-15", "evening")
    assert info and info.night == 1
    assert info.readings_date == NIGHT_ONE_READINGS_DATE
    assert info.mass_date == "2026-12-15"


def test_evening_weekday_uses_next_day_readings():
    info = _r("2026-12-16", "evening")
    assert info and info.night == 2
    assert info.readings_date == "2026-12-17"
    assert not info.sunday_formulary


def test_evening_saturday_anticipates_sunday():
    info = _r("2026-12-19", "evening")
    assert info and info.night == 5
    assert info.readings_date == "2026-12-20"
    assert info.sunday_formulary


def test_evening_sunday_keeps_sunday():
    info = _r("2026-12-20", "evening")
    assert info and info.night == 6
    assert info.readings_date == "2026-12-20"
    assert info.sunday_formulary


def test_evening_last_night_uses_dec24_morning_readings():
    info = _r("2026-12-23", "evening")
    assert info and info.night == 9
    assert info.readings_date == "2026-12-24"


def test_dawn_first_mass_uses_philippine_override():
    info = _r("2026-12-16", "dawn")
    assert info and info.night == 1
    assert info.readings_date == NIGHT_ONE_READINGS_DATE


def test_dawn_weekday_and_sunday_use_own_date():
    assert _r("2026-12-17", "dawn").readings_date == "2026-12-17"
    sunday = _r("2026-12-20", "dawn")
    assert sunday.readings_date == "2026-12-20" and sunday.sunday_formulary
    assert _r("2026-12-24", "dawn").night == 9


def test_out_of_range_dates_are_not_simbang_gabi():
    assert _r("2026-12-15", "dawn") is None
    assert _r("2026-12-24", "evening") is None
    assert _r("2026-12-25", "dawn") is None
    assert _r("2026-11-20", "evening") is None
    assert _r("2026-12-16", "") is None
    assert _r("not-a-date", "dawn") is None


def test_payload_override_and_white_color():
    info = _r("2026-12-16", "evening")
    payload = apply_simbang_gabi_to_payload({"title": "Thursday", "gospel_reference": "Mt 1:1-17"}, info)
    assert payload["title"] == "Simbang Gabi – Night 2 of 9"
    assert payload["simbang_gabi"]["readings_date"] == "2026-12-17"
    assert payload["gospel_reference"] == "Mt 1:1-17"
    base = {"season": "advent", "color_name": "Purple", "hex": "#5C3D8C", "rgb": (92, 61, 140)}
    assert liturgical_color_for_payload(base, payload)["color_name"] == "White"
    assert liturgical_color_for_payload(base, {"title": "x"})["color_name"] == "Purple"


def test_get_liturgical_data_fetches_readings_date_but_keeps_mass_date_title():
    from services import lectionary_service

    calls: list[str] = []

    real = lectionary_service.get_liturgical_data

    def fake_impl(date, **kwargs):
        calls.append(date)
        if kwargs.get("simbang_gabi"):
            return real(date, **kwargs)
        return {"title": "December 17", "gospel_reference": "Matthew 1:1-17"}

    with patch.object(lectionary_service, "get_liturgical_data", fake_impl):
        out = real("2026-12-16", simbang_gabi="evening")
    assert calls == ["2026-12-17"]
    assert out["title"].startswith("Simbang Gabi")
    assert out["gospel_reference"] == "Matthew 1:1-17"
