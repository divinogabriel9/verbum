"""Liturgical fitness engine — Advent / clash / Gospel overlap."""

from __future__ import annotations

from services.gospel_mood import infer_gospel_mood_key_from_preview
from services.liturgical_song_fit import liturgical_fit_score, rank_songs_for_liturgy
from services.song_selection import default_song_selections_for_preview


def test_advent_mood_is_waiting_not_solemn():
    preview = {
        "season": "advent",
        "title": "First Sunday of Advent",
        "gospel_reference": "Matthew 24:37-44",
        "gospel_text": "Stay awake! For you do not know on which day your Lord will come.",
        "gospel_quote": "Stay awake!",
    }
    assert infer_gospel_mood_key_from_preview(preview) == "waiting"


def test_lent_mood_stays_solemn():
    preview = {
        "season": "lent",
        "title": "First Sunday of Lent",
        "gospel_reference": "Matthew 4:1-11",
        "gospel_text": "Jesus was led by the Spirit into the desert to be tempted.",
        "gospel_quote": "",
    }
    assert infer_gospel_mood_key_from_preview(preview) == "solemn"


def test_advent_prefers_emmanuel_over_easter_clash():
    advent_song = {
        "id": "o_come",
        "title": "O Come O Come Emmanuel",
        "lyrics": "O come, O come, Emmanuel, and ransom captive Israel. Rejoice, rejoice, Emmanuel.",
        "seasons": ["all"],
        "gospel_moods": ["solemn", "waiting"],
        "language": "English",
    }
    easter_song = {
        "id": "risen",
        "title": "Jesus Christ Is Risen Today",
        "lyrics": "Jesus Christ is risen today, Alleluia! Our triumphant holy day.",
        "seasons": ["easter"],
        "gospel_moods": ["triumphant"],
        "language": "English",
    }
    christmas_song = {
        "id": "silent",
        "title": "Silent Night",
        "lyrics": "Silent night, holy night, all is calm. Born today in Bethlehem's manger.",
        "seasons": ["christmas"],
        "gospel_moods": ["reverent"],
        "language": "English",
    }
    ranked = rank_songs_for_liturgy(
        [easter_song, christmas_song, advent_song],
        season_key="advent",
        mood_key="waiting",
        gospel_text="Stay awake for the coming of the Lord Emmanuel",
        limit=3,
    )
    assert ranked[0][0]["id"] == "o_come"
    easter_fit = liturgical_fit_score(easter_song, season_key="advent", mood_key="waiting")
    assert easter_fit["total"] < 0 or easter_fit["season_lyric"] <= -35


def test_default_advent_picks_avoid_easter_christmas_titles():
    preview = {
        "ok": True,
        "season": "advent",
        "title": "Second Sunday of Advent",
        "gospel_reference": "Matthew 3:1-12",
        "gospel_text": "Prepare the way of the Lord, make straight his paths. John the Baptist in the wilderness.",
        "gospel_quote": "Prepare the way of the Lord",
    }
    picks = default_song_selections_for_preview("advent", preview)
    assert picks.get("entrance")
    banned_bits = ("risen", "easter", "silent_night", "silent night", "ashes", "born_today")
    for slot, sid in picks.items():
        low = str(sid).lower().replace("-", "_")
        title_proxy = low.replace("_", " ")
        assert not any(b in title_proxy for b in banned_bits), f"{slot}={sid} looks non-Advent"
