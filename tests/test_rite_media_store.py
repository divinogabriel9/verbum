from __future__ import annotations

from pathlib import Path

import pytest

from services import rite_media_store as store


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store, "uploads_dir", lambda: tmp_path)
    monkeypatch.setattr(store, "parish_storage_ready", lambda: False)
    store._cache.clear()


def _item(name: str = "video_abc.mp4") -> dict[str, str]:
    item = store.clean_item("video", {"basename": name, "display_name": "Our Father"})
    assert item
    return item


def test_clean_slot_only_accepts_rite_options() -> None:
    assert store.clean_slot("our_father::english") == "our_father::english"
    assert store.clean_slot("our_father") is None
    assert store.clean_slot("entrance::english") is None
    assert store.clean_slot("../x::y") is None


def test_clean_item_rejects_wrong_extension_and_paths() -> None:
    assert store.clean_item("video", {"basename": "a.mp3"}) is None
    assert store.clean_item("audio", {"basename": "a.mp3"}) == {"basename": "a.mp3", "display_name": "a.mp3"}
    assert store.clean_item("video", {"basename": "../../etc/passwd.mp4"})["basename"] == "passwd.mp4"


def test_parish_link_persists_and_overrides_default() -> None:
    slot = "our_father::english"
    store.set_link(scope_kind="default", kind="video", slot=slot, item=_item("default.mp4"))
    merged = store.merged_links("p1")
    assert merged["video"][slot]["link_scope"] == "default"

    store.set_link(scope_kind="parish", kind="video", slot=slot, item=_item("mine.mp4"), parish_id="p1")
    store._cache.clear()
    merged = store.merged_links("p1")
    assert merged["video"][slot]["basename"] == "mine.mp4"
    assert merged["video"][slot]["link_scope"] == "parish"

    other = store.merged_links("p2")
    assert other["video"][slot]["basename"] == "default.mp4"


def test_clearing_parish_link_falls_back_to_default() -> None:
    slot = "kyrie::greek"
    store.set_link(scope_kind="default", kind="video", slot=slot, item=_item("default.mp4"))
    store.set_link(scope_kind="parish", kind="video", slot=slot, item=_item("mine.mp4"), parish_id="p1")
    store.set_link(scope_kind="parish", kind="video", slot=slot, item=None, parish_id="p1")
    store._cache.clear()
    assert store.merged_links("p1")["video"][slot]["basename"] == "default.mp4"
