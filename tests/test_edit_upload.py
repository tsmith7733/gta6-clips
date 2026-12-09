"""Editor step 3: an approved clip with a finished Claude edit goes up as that edit, directly to
Clips Kitty's own channel (Clips Kitty only publishes its own renders), sharing its slots."""

from __future__ import annotations

import json
import time

import pytest

from gta6clips import db
from gta6clips.editing.editor import MUSIC_CREDIT
from gta6clips.publish.service import PublishService
from gta6clips.publish.youtube_direct import SCOPES, ChannelSettings, DirectUploader
from gta6clips.review.service import ReviewError, ReviewService

from .test_review import _clip
from .test_youtube_direct import NOW, OAUTH, FakeGoogle, plain_store

ROASTED = ChannelSettings("roasted_clipz", "Roasted Clipz", "@roastedclipz")


@pytest.fixture
def edits_cfg(cfg):
    cfg.data["publish"]["channels"] = {"roasted_clipz": {"title": "Roasted Clipz", "handle": "@roastedclipz"}}
    cfg.data["publish"]["clipskitty_channel"] = "roasted_clipz"
    return cfg


def _service(conn, ck, cfg, streamers, workdir, google, *, signed_in=True):
    store = plain_store(workdir / "secrets")
    if signed_in:
        store.save("roasted_clipz", {"refresh_token": "rt", "channel_id": "UCcs"})
    up = DirectUploader(ROASTED, OAUTH, store, http=google.client())
    return PublishService(conn=conn, client=ck, streamers=streamers, cfg=cfg, now=lambda: NOW,
                          uploaders={"roasted_clipz": up}, work_dir=workdir / "work")


def _edit(conn, workdir, clip_id, *, state="ready", notes=()):
    path = workdir / "data" / "edits" / f"clip{clip_id}_e1.mp4"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"edited video")
    cur = conn.execute("INSERT INTO edits (ck_clip_id, state, path, notes, created_at, updated_at) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (clip_id, state, str(path), json.dumps(list(notes)),
                                                     time.time(), time.time()))
    conn.commit()
    return cur.lastrowid, path


def _approve(conn, clip_id):
    db.set_clip_status(conn, clip_id, "approved", note="approved")


def test_the_edit_goes_up_directly_with_the_music_credit(conn, ck, ck_state, edits_cfg, streamers, workdir):
    google = FakeGoogle(handle="@roastedclipz")
    pub = _service(conn, ck, edits_cfg, streamers, workdir, google)
    _clip(ck_state, conn, 901, start=101, end=121)
    edit_id, path = _edit(conn, workdir, 901, notes=["Music: chill (lofi)", MUSIC_CREDIT + "Track by Someone (CC BY)"])
    _approve(conn, 901)
    plan = pub.plan()
    (item,) = plan.items
    assert item.version == "Claude's edit" and item.channel == "GTA Clips"     # Clips Kitty's channel, by name
    result = pub.execute([item.as_dict()])
    assert result["started"][0]["version"] == "Claude's edit"
    assert ck_state.publishes == []                                            # not through Clips Kitty
    meta = google.uploads[0]
    assert meta["status"]["privacyStatus"] == "private" and meta["status"]["publishAt"] == item.publish_at
    assert "Clip from" in meta["snippet"]["description"]                       # the streamer's credit
    assert meta["snippet"]["description"].endswith("Track by Someone (CC BY)")
    row = db.latest_publish(conn, 901)
    assert row["channel"] == "roasted_clipz" and row["edit_id"] == edit_id and row["state"] == "uploaded"
    assert db.get_clip(conn, 901)["status"] == "published"
    assert path.is_file()                                                      # the edit is kept
    assert pub.upload_for(901)["version"] == "Claude's edit" and pub.upload_for(901)["channel"] == "GTA Clips"


def test_edits_and_originals_share_the_channels_slots(conn, ck, ck_state, edits_cfg, streamers, workdir):
    pub = _service(conn, ck, edits_cfg, streamers, workdir, FakeGoogle(handle="@roastedclipz"))
    _clip(ck_state, conn, 901, start=101, end=121)
    _clip(ck_state, conn, 902, start=300, end=320)
    _edit(conn, workdir, 901)
    _approve(conn, 901)
    _approve(conn, 902)
    plan = pub.plan()
    assert len({i.publish_at for i in plan.items}) == 2                        # one clip per slot
    pub.execute([i.as_dict() for i in plan.items])
    assert ck_state.publishes == []                     # the original goes up directly too, not via Clips Kitty
    rows = {r["ck_clip_id"]: r for r in db.publishes(conn, db.LIVE_PUBLISH_STATES)}
    assert rows[902]["channel"] == "roasted_clipz" and rows[902]["edit_id"] is None
    assert rows[901]["edit_id"] is not None
    _clip(ck_state, conn, 903, start=500, end=520)
    _approve(conn, 903)
    taken = {r["publish_at"] for r in db.publishes(conn, db.LIVE_PUBLISH_STATES)}
    assert pub.plan().items[0].publish_at not in taken


def test_without_the_channel_set_up_the_edit_waits(conn, ck, ck_state, cfg, streamers, workdir):
    pub = PublishService(conn=conn, client=ck, streamers=streamers, cfg=cfg, now=lambda: NOW)
    _clip(ck_state, conn, 901)
    _edit(conn, workdir, 901)
    _approve(conn, 901)
    plan = pub.plan()
    assert not plan.items and "only publishes its own render" in plan.skipped[0]["reason"]


def test_not_signed_in_yet_says_how(conn, ck, ck_state, edits_cfg, streamers, workdir):
    pub = _service(conn, ck, edits_cfg, streamers, workdir, FakeGoogle(), signed_in=False)
    _clip(ck_state, conn, 901)
    _edit(conn, workdir, 901)
    _approve(conn, 901)
    assert "connect-youtube roasted_clipz" in pub.plan().skipped[0]["reason"]


def test_choosing_the_original_and_back(conn, ck, ck_state, edits_cfg, streamers, workdir):
    google = FakeGoogle(handle="@roastedclipz")
    pub = _service(conn, ck, edits_cfg, streamers, workdir, google)
    review = ReviewService(conn=conn, client=ck, streamers=streamers)
    _clip(ck_state, conn, 901)
    _edit(conn, workdir, 901)
    assert review.drop_edit(901).edit["state"] == "dropped"
    _approve(conn, 901)
    assert pub.plan().items[0].version == "original"
    assert review.use_edit(901).edit["state"] == "ready"
    assert pub.plan().items[0].version == "Claude's edit"
    pub.execute([i.as_dict() for i in pub.plan().items])
    with pytest.raises(ReviewError, match="YouTube"):
        review.drop_edit(901)


def test_a_clip_still_being_edited_waits_then_goes(conn, ck, ck_state, edits_cfg, streamers, workdir):
    pub = _service(conn, ck, edits_cfg, streamers, workdir, FakeGoogle(handle="@roastedclipz"))
    _clip(ck_state, conn, 901)
    edit_id, _ = _edit(conn, workdir, 901, state="working")
    _approve(conn, 901)
    assert "still editing" in pub.plan().skipped[0]["reason"]
    assert pub.held_for_live() == [901]
    conn.execute("UPDATE edits SET state = 'ready' WHERE id = ?", (edit_id,))
    conn.commit()
    result = pub.upload_held()
    assert result["started"][0]["version"] == "Claude's edit"


def test_sign_in_asks_for_read_only_analytics_too():
    assert "yt-analytics.readonly" in SCOPES and "youtube.upload" in SCOPES
