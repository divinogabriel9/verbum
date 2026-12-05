"""Season-aware Gloria / Creed / acclamation defaults."""

from __future__ import annotations

from services.mass_language import gospel_acclamation_refrain
from services.mass_season_defaults import (
    celebration_is_elevated,
    season_rite_defaults,
)


def test_advent_sunday_omits_gloria_keeps_creed():
    d = season_rite_defaults(
        season="Advent",
        date="2025-12-07",  # Sunday
        title="Second Sunday of Advent",
    )
    assert d["gloria_choice"] == "none"
    assert d["creed_mode"] == "on"
    assert d["gospel_acclamation_style"] == "alleluia"
    assert d["is_sunday"] is True


def test_advent_weekday_omits_gloria_and_creed():
    # Avoid Dec 8 (Immaculate Conception) — use a plain Advent weekday.
    d = season_rite_defaults(
        season="advent",
        date="2025-12-09",
        title="Tuesday of the Second Week of Advent",
    )
    assert d["gloria_choice"] == "none"
    assert d["creed_mode"] == "none"


def test_immaculate_conception_keeps_gloria_in_advent():
    d = season_rite_defaults(
        season="advent",
        date="2025-12-08",
        title="Solemnity of the Immaculate Conception of the Blessed Virgin Mary",
    )
    assert d["elevated"] is True
    assert d["gloria_choice"] == "english"
    assert d["creed_mode"] == "on"


def test_lent_uses_lenten_acclamation_and_omits_gloria():
    d = season_rite_defaults(
        season="lent",
        date="2026-03-01",  # Sunday in Lent (approx)
        title="First Sunday of Lent",
    )
    assert d["gloria_choice"] == "none"
    assert d["gospel_acclamation_style"] == "lenten"
    assert d["creed_mode"] == "on"


def test_palm_sunday_has_gloria_in_lent():
    d = season_rite_defaults(
        season="lent",
        date="2026-03-29",
        title="Palm Sunday of the Passion of the Lord",
    )
    assert d["gloria_choice"] == "english"
    assert d["gospel_acclamation_style"] == "lenten"


def test_ordinary_sunday_has_gloria():
    d = season_rite_defaults(
        season="ordinary_time",
        date="2026-07-05",  # Sunday
        title="Fourteenth Sunday in Ordinary Time",
    )
    assert d["is_sunday"] is True
    assert d["gloria_choice"] == "english"
    assert d["creed_mode"] == "on"


def test_ordinary_weekday_omits_gloria_and_creed():
    d = season_rite_defaults(
        season="ordinary_time",
        date="2026-07-06",
        title="Monday of the Fourteenth Week in Ordinary Time",
    )
    assert d["gloria_choice"] == "none"
    assert d["creed_mode"] == "none"


def test_christmas_season_has_gloria():
    d = season_rite_defaults(
        season="christmas",
        date="2025-12-29",
        title="Fifth Day within the Octave of the Nativity of the Lord",
    )
    assert d["gloria_choice"] == "english"


def test_preferred_gloria_latin_preserved_when_on():
    d = season_rite_defaults(
        season="easter",
        date="2026-04-12",
        title="Easter Sunday",
        preferred_gloria="latin",
    )
    assert d["gloria_choice"] == "latin"


def test_celebration_is_elevated_helper():
    assert celebration_is_elevated("Solemnity of Saint Joseph, Spouse of the Blessed Virgin Mary")
    assert celebration_is_elevated("Feast of the Presentation of the Lord")
    assert not celebration_is_elevated("Tuesday of the Second Week of Advent")


def test_lenten_gospel_acclamation_refrain():
    assert "Praise to you" in gospel_acclamation_refrain("english", season="lent")
    assert "Aleluya" in gospel_acclamation_refrain("tagalog", season="advent")
    assert "Pinupuri" in gospel_acclamation_refrain("tagalog", style="lenten")
