"""
Liturgical fitness scoring for Mass hymn recommendations.

Ranks catalog songs by:
1. Explicit ``seasons`` tags
2. Lyric / title seasonal language (boost + hard penalties)
3. Overlap with the day's Gospel text (theme tokens)
4. Gospel-mood match (secondary)

Does not call external LLMs — deterministic and fast enough for preview/defaults.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from services.gospel_mood import GOSPEL_MOOD_KEYS, gospel_moods_for_song

_GOSPEL_MOOD_RELATED: dict[str, tuple[str, ...]] = {
    "triumphant": ("reverent",),
    "solemn": ("reverent", "mercy", "waiting"),
    "waiting": ("solemn", "journey", "reverent"),
    "mercy": ("solemn", "reverent"),
    "journey": ("reverent", "mercy", "waiting"),
    "reverent": ("solemn", "journey", "waiting"),
}

# Normalize season keys used across calendar + catalog.
_SEASON_ALIASES = {
    "ordinary": "ordinary_time",
    "ot": "ordinary_time",
    "xmas": "christmas",
    "nativity": "christmas",
}

# Soft boosts — themes that belong in a season (title + lyrics).
_SEASON_BOOST: dict[str, tuple[str, ...]] = {
    "advent": (
        "advent",
        "emmanuel",
        "immanuel",
        "o come o come",
        "maranatha",
        "prepare the way",
        "prepare ye",
        "halina",
        "balang araw",
        "come lord",
        "come, lord",
        "wait for the lord",
        "waiting",
        "watchman",
        "stay awake",
        "keep watch",
        "coming of the lord",
        "son of man",
        "hope of israel",
        "long expected",
        "promised one",
        "dawn of redeeming",
        "people look east",
        "on jordan",
        "comforter draw near",
        "ransom captive",
        "rejoice rejoice emmanuel",
        "king shall come",
        "wake awake",
        "gabriel",
        "annunciation",
        "magnificat",
        "my soul proclaims",
        "visitacion",
        "binyag ni juan",
        "john the baptist",
        "voice in the wilderness",
        "desert",
        "wilderness",
    ),
    "lent": (
        "lent",
        "ashes",
        "ash wednesday",
        "forty days",
        "repent",
        "repentance",
        "penance",
        "fast",
        "desert",
        "wilderness",
        "temptation",
        "passion",
        "via dolorosa",
        "way of the cross",
        "stations",
        "crucify",
        "cross of jesus",
        "at the cross",
        "were you there",
        "o sacred head",
        "remember me",
        "dust to dust",
        "have mercy",
        "misericordia",
        "pagbabalik-loob",
        "pagsisisi",
        "sa krus",
    ),
    "easter": (
        "easter",
        "alleluia",
        "hallelujah",
        "risen",
        "resurrection",
        "he is risen",
        "empty tomb",
        "victorious",
        "triumph",
        "jesus christ is risen",
        "christ the lord is risen",
        "easter people",
        "living hope",
        "pagkabuhay",
        "nabuhay",
        "aleluia",
    ),
    "christmas": (
        "christmas",
        "nativity",
        "born today",
        "born this day",
        "silent night",
        "o holy night",
        "o come all ye faithful",
        "adeste",
        "manger",
        "bethlehem",
        "infant holy",
        "child is born",
        "glad tidings",
        "shepherds",
        "gloria in excelsis",
        "pasko",
        "gabing walang hanggan",
        "himig ng pasko",
    ),
    "pentecost": (
        "pentecost",
        "holy spirit",
        "spirit of god",
        "come holy ghost",
        "come holy spirit",
        "espiritu santo",
        "tongues of fire",
        "wind and fire",
        "viva spirito",
        "veni creator",
        "veni sancte",
    ),
    "ordinary_time": (
        "ordinary",
        "disciples",
        "follow me",
        "kingdom",
        "parable",
        "shepherd",
        "harvest",
        "mission",
        "go make",
        "city of god",
        "here i am",
    ),
}

# Hard / soft penalties — language that clashes with the season.
# score delta is subtracted; values >= 40 effectively push songs out of the top band.
_SEASON_PENALTY: dict[str, tuple[tuple[str, int], ...]] = {
    "advent": (
        ("he is risen", 55),
        ("jesus christ is risen", 55),
        ("christ the lord is risen", 55),
        ("empty tomb", 45),
        ("resurrection day", 45),
        ("easter people", 40),
        ("silent night", 50),
        ("o holy night", 50),
        ("o come all ye faithful", 45),
        ("born today", 50),
        ("born this day", 50),
        ("away in a manger", 45),
        ("joy to the world", 35),  # often Christmas; mild — still used in Advent hope contexts
        ("manger", 30),
        ("bethlehem", 25),
        ("ashes", 45),
        ("ash wednesday", 50),
        ("forty days", 40),
        ("were you there", 40),
        ("o sacred head", 40),
        ("via dolorosa", 40),
        ("crucify", 35),
    ),
    "lent": (
        ("he is risen", 55),
        ("jesus christ is risen", 55),
        ("alleluia", 50),
        ("hallelujah", 50),
        ("aleluia", 50),
        ("silent night", 45),
        ("o holy night", 45),
        ("born today", 45),
        ("joy to the world", 40),
        ("manger", 35),
        ("emmanuel", 15),  # mild — Advent word, not forbidden in Lent but not preferred
    ),
    "easter": (
        ("ashes", 50),
        ("ash wednesday", 55),
        ("forty days", 40),
        ("were you there", 35),
        ("o sacred head", 35),
        ("silent night", 40),
        ("born today", 40),
        ("manger", 30),
        ("o come o come emmanuel", 35),
        ("wait for the lord", 25),
    ),
    "christmas": (
        ("he is risen", 50),
        ("ashes", 45),
        ("forty days", 40),
        ("crucify", 35),
        ("o come o come emmanuel", 20),  # still Advent, mild
    ),
    "pentecost": (
        ("silent night", 40),
        ("born today", 40),
        ("ashes", 35),
        ("he is risen", 15),
    ),
    "ordinary_time": (
        ("silent night", 35),
        ("born today", 35),
        ("o come o come emmanuel", 25),
        ("ashes", 25),
        ("ash wednesday", 30),
    ),
}

_STOPWORDS = frozenset(
    """
    the a an and or but of to in on for with from by as at is are was were be been being
    that this these those it its he she they them we you your our their his her
    not no nor so if then than into onto over under again further once here there when
    where why how all each few more most other some such only own same too very can will
    just don should now lord god jesus christ holy amen verse chorus refrain koro
    """.split()
)


def normalize_season_key(season_key: str) -> str:
    sk = (season_key or "").strip().lower().replace(" ", "_").replace("-", "_")
    return _SEASON_ALIASES.get(sk, sk) or "ordinary_time"


def song_blob(item: dict[str, Any], *, lyric_chars: int = 6000) -> str:
    seasons = item.get("seasons") or []
    season_text = " ".join(str(s) for s in seasons) if isinstance(seasons, list) else str(seasons or "")
    return " ".join(
        [
            str(item.get("title") or ""),
            str(item.get("author") or ""),
            str(item.get("lyrics") or "")[:lyric_chars],
            season_text.replace("_", " "),
        ]
    ).lower()


def _count_hits(blob: str, keywords: tuple[str, ...]) -> int:
    hits = 0
    for kw in keywords:
        if kw and kw in blob:
            hits += 1
    return hits


def season_tag_score(item: dict[str, Any], season_key: str) -> int:
    """Explicit catalog seasons tag priority."""
    sk = normalize_season_key(season_key)
    raw = item.get("seasons") or ["all"]
    if not isinstance(raw, list):
        raw = [raw]
    tags = {normalize_season_key(str(x)) for x in raw}
    if sk in tags:
        return 40
    if "all" in tags:
        return 12
    # Related seasons: Christmas ↔ Advent (mild), Easter ↔ Pentecost
    if sk == "advent" and "christmas" in tags:
        return 6
    if sk == "christmas" and "advent" in tags:
        return 8
    if sk == "easter" and "pentecost" in tags:
        return 10
    if sk == "pentecost" and "easter" in tags:
        return 8
    return 0


def season_lyric_score(item: dict[str, Any], season_key: str) -> tuple[int, list[str]]:
    """
    Score lyric/title language for the season.
    Returns (score, reasons). Negative scores push clashes down.
    """
    sk = normalize_season_key(season_key)
    blob = song_blob(item)
    reasons: list[str] = []
    score = 0

    boosts = _SEASON_BOOST.get(sk, ())
    hits = _count_hits(blob, boosts)
    if hits:
        # Cap so keyword spam doesn't dominate explicit tags.
        add = min(36, hits * 8)
        score += add
        reasons.append(f"season_theme+{hits}")

    for phrase, penalty in _SEASON_PENALTY.get(sk, ()):
        if phrase in blob:
            score -= penalty
            reasons.append(f"clash:{phrase}")

    # Advent: treat bare "alleluia" as soft clash only when paired with Easter triumph language.
    if sk == "advent":
        if "alleluia" in blob or "hallelujah" in blob or "aleluia" in blob:
            if any(x in blob for x in ("risen", "resurrection", "easter", "nabuhay", "pagkabuhay")):
                score -= 40
                reasons.append("clash:easter_alleluia")
            else:
                # Advent still uses Alleluia outside Lent — mild preference against loud Easter use only.
                score -= 4
                reasons.append("soft:alleluia")

    return score, reasons


def _tokenize_gospel(text: str) -> set[str]:
    words = re.findall(r"[a-zA-ZáéíóúñüÁÉÍÓÚÑÜ']{3,}", (text or "").lower())
    out: set[str] = set()
    for w in words:
        w = w.strip("'")
        if len(w) < 4 or w in _STOPWORDS:
            continue
        out.add(w)
    return out


def gospel_overlap_score(item: dict[str, Any], gospel_text: str) -> tuple[int, int]:
    """Token overlap between Gospel reading and hymn lyrics/title. Returns (score, hit_count)."""
    g_tokens = _tokenize_gospel(gospel_text)
    if not g_tokens:
        return 0, 0
    blob = song_blob(item, lyric_chars=8000)
    song_tokens = _tokenize_gospel(blob)
    if not song_tokens:
        return 0, 0
    hits = g_tokens & song_tokens
    if not hits:
        return 0, 0
    # Diminishing returns
    n = len(hits)
    score = min(28, 4 + n * 3)
    return score, n


def mood_match_score(song_moods: list[str], mood_key: str) -> int:
    mk = (mood_key or "reverent").strip().lower()
    if mk == "waiting":
        # Waiting maps to solemn/journey catalog moods until catalog gains an explicit tag.
        moods = set(song_moods or [])
        if "solemn" in moods or "journey" in moods:
            return 3
        if any(m in moods for m in ("reverent", "mercy")):
            return 2
        return 1
    if mk in (song_moods or []):
        return 3
    related = _GOSPEL_MOOD_RELATED.get(mk, ())
    if any(m in (song_moods or []) for m in related):
        return 2
    return 1


def liturgical_fit_score(
    item: dict[str, Any],
    *,
    season_key: str,
    mood_key: str = "reverent",
    gospel_text: str = "",
) -> dict[str, Any]:
    """
    Combined fitness for recommending ``item`` in this Mass context.

    ``total`` is the ranking key. Higher is better. Strong season clashes go negative.
    """
    sk = normalize_season_key(season_key)
    moods = gospel_moods_for_song(item)
    tag = season_tag_score(item, sk)
    lyric, reasons = season_lyric_score(item, sk)
    g_score, g_hits = gospel_overlap_score(item, gospel_text)
    mood = mood_match_score(moods, mood_key)
    has_lyrics = 1 if str(item.get("lyrics") or "").strip() or item.get("has_lyrics") else 0

    # Mood contributes modestly so season/gospel can overrule a wrong solemn/praise tag.
    mood_pts = {3: 18, 2: 8, 1: 0}.get(mood, 0)
    total = tag + lyric + g_score + mood_pts + (has_lyrics * 3)

    return {
        "total": total,
        "season_tag": tag,
        "season_lyric": lyric,
        "gospel_overlap": g_score,
        "gospel_hits": g_hits,
        "mood": mood,
        "mood_pts": mood_pts,
        "has_lyrics": has_lyrics,
        "reasons": reasons,
        "moods": moods,
        "season_key": sk,
    }


def is_liturgically_acceptable(fit: dict[str, Any], *, strict: bool = False) -> bool:
    """
    Soft gate used when a better-fit pool exists.
    ``strict`` rejects clear seasonal clashes even if the pool is thin.
    """
    total = int(fit.get("total") or 0)
    lyric = int(fit.get("season_lyric") or 0)
    if strict and lyric <= -35:
        return False
    if total < -20:
        return False
    return True


def rank_songs_for_liturgy(
    items: list[dict[str, Any]],
    *,
    season_key: str,
    mood_key: str = "reverent",
    gospel_text: str = "",
    limit: int = 40,
    exclude_ids: Optional[set[str]] = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Return ``(item, fit)`` pairs sorted best-first."""
    exclude = exclude_ids or set()
    scored: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        hid = str(item.get("id") or "").strip()
        if not hid or hid in exclude:
            continue
        if not str(item.get("title") or "").strip():
            continue
        fit = liturgical_fit_score(
            item,
            season_key=season_key,
            mood_key=mood_key,
            gospel_text=gospel_text,
        )
        scored.append((item, fit))

    scored.sort(key=lambda t: (t[1]["total"], t[1]["season_tag"], t[1]["gospel_overlap"]), reverse=True)

    # Prefer acceptable songs; only fall back to clashes if pool is empty.
    acceptable = [(i, f) for i, f in scored if is_liturgically_acceptable(f)]
    pool = acceptable if acceptable else scored
    # If we have a strong top band, drop harsh clashes from the soft pool.
    if acceptable:
        strong = [(i, f) for i, f in acceptable if int(f["total"]) >= 20 or int(f["season_tag"]) >= 40]
        if len(strong) >= min(3, limit):
            pool = strong if len(strong) >= limit else acceptable

    return pool[: max(1, limit)]


# Re-export mood keys including waiting for preview inference consumers.
LITURGICAL_MOOD_KEYS = GOSPEL_MOOD_KEYS + ("waiting",)
