"""Custom psalm override: keep multi-sentence text and optional verse citation."""

from __future__ import annotations

from generators.powerpoint import _extract_psalm_response
from services.usccb_readings import _custom_psalm_slide_body, resolve_psalm_slide_text


def test_custom_psalm_keeps_multiple_sentences():
    raw = "The Lord is my shepherd; there is nothing I shall want. He makes me lie down in green pastures."
    body = _custom_psalm_slide_body(raw)
    assert body.startswith("R. ")
    assert "nothing I shall want." in body
    assert "green pastures." in body


def test_custom_psalm_keeps_paragraphs():
    raw = "Line one ends here.\nLine two is also kept."
    body = _custom_psalm_slide_body(raw)
    assert "Line one ends here." in body
    assert "Line two is also kept." in body


def test_resolve_psalm_override_skips_first_sentence_cut():
    ovr = "First sentence. Second sentence stays."
    out = resolve_psalm_slide_text(
        "R. Lectionary refrain only.",
        "Ps 23:1",
        psalm_text_override=ovr,
    )
    assert "Second sentence stays." in out
    assert out.startswith("R. ")


def test_powerpoint_extract_keeps_full_r_body():
    slide = "R. First sentence. Second sentence stays."
    out = _extract_psalm_response(slide)
    assert "FIRST SENTENCE." in out
    assert "SECOND SENTENCE STAYS." in out
