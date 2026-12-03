"""The streamers' other games (other_games): Clips Kitty's own finder, the game's hashtags and title."""

from gta6clips import db
from gta6clips.games import game_for, game_named, hashtag, name_from_title, other_games_allowed
from gta6clips.llm.titles import ClipBrief, ClipsKittyTitles, brief_prompt
from gta6clips.vod import NotGta6, job_options

from .test_scan import _scan, fetcher, vod_info  # noqa: F401 (fetcher is a fixture)

ROB_RUN = "🔴LIVE | ROB RUN | THE DYNASTY | JOHN X COCO | #BUNGULATE"


def test_game_from_the_stream_title(cfg):
    g = game_for(cfg, ROB_RUN)
    assert (g.name, g.gta, g.key) == ("Rob Run", False, "Rob Run")
    assert g.hashtags == ("#RobRun", "#Shorts") and "his reactions" in g.focus
    assert game_for(cfg, "🔴LIVE | HALO CUSTOM GAMES | THE CLASSICS").name == "Halo"
    other = game_for(cfg, "🔴LIVE | ELDEN RING | FIRST TRY")
    assert other.name == "Elden Ring" and other.hashtags[0] == "#EldenRing"
    gta = game_for(cfg, "🔴LIVE | GTA 6 | DAY 7")
    assert gta.gta and gta.key == "" and "#GTA6" in gta.hashtags
    assert game_for(cfg, "").gta                          # no title: the channel's main game
    assert game_named(cfg, "Rob Run").hashtags[0] == "#RobRun" and game_named(cfg, "").gta


def test_title_parsing():
    assert name_from_title("🔴LIVE | THANKSGIVING SPECIAL | ROBRUN") == "Thanksgiving Special"
    assert name_from_title("just chatting") == "just chatting" and name_from_title("") == ""
    assert hashtag("Halo: Infinite 2") == "#HaloInfinite2"


def test_only_listed_streamers(cfg):
    assert other_games_allowed(cfg, "The Burnt Peanut") and not other_games_allowed(cfg, "CaseOh")
    cfg.data["other_games"]["enabled"] = False
    assert not other_games_allowed(cfg, "The Burnt Peanut")


def test_another_game_has_no_gta_plugin(cfg, streamers):
    peanut = streamers[0]
    gta = job_options(cfg, peanut)
    assert gta["pipeline"]["id"] == "colingpt9/gta-vi-highlights" and "#GTA6" in gta["hashtags"]
    rob = job_options(cfg, peanut, game_for(cfg, ROB_RUN))
    assert "pipeline" not in rob and "#GTA6" not in rob["hashtags"]
    assert rob["hashtags"][:2] == ["#RobRun", "#Shorts"] and "#TheBurntPeanut" in rob["hashtags"]
    assert "GTA" not in rob["focus"]


def test_titles_name_the_game():
    w = ClipsKittyTitles(suffix=" | {streamer} GTA 6")
    brief = ClipBrief("The Burnt Peanut", ROB_RUN, "He gets robbed again", "", "", 30, game="Rob Run")
    assert w.write(brief).titles[0] == "He gets robbed again | The Burnt Peanut Rob Run"
    assert w.write(ClipBrief("X", "", "", "", "", 30, game="Halo")).titles[0] == "X Halo moment"
    gta = ClipBrief("The Burnt Peanut", "", "Cop chase", "", "", 30)
    assert w.write(gta).titles[0] == "Cop chase | The Burnt Peanut GTA 6"
    assert "Game: Rob Run" in brief_prompt(brief) and "Game:" not in brief_prompt(gta)


def test_scan_sends_another_game_to_clips_kittys_own_finder(ck, ck_state, conn, cfg, streamers, writer, fetcher,
                                                             workdir):
    result = _scan(ck, conn, cfg, streamers, writer, fetcher, workdir, info=vod_info(title=ROB_RUN))
    assert len(ck_state.submissions) == 2
    sent = ck_state.submissions[0]
    assert "pipeline" not in sent and "#RobRun" in sent["hashtags"] and "#GTA6" not in sent["hashtags"]
    rows = db.windows_for_stream(conn, result.stream_id)
    assert {(r["game"], r["finder"]) for r in rows} == {("Rob Run", "clipskitty")}
    tags = conn.execute("SELECT hashtags FROM clips").fetchall()
    assert tags and all("#RobRun" in r["hashtags"] and "#GTA6" not in r["hashtags"] for r in tags)


def test_another_streamers_other_game_is_still_refused(ck, conn, cfg, streamers, writer, fetcher, workdir):
    cfg.data["other_games"]["streamers"] = ["CaseOh"]
    try:
        _scan(ck, conn, cfg, streamers, writer, fetcher, workdir, info=vod_info(title=ROB_RUN))
    except NotGta6:
        pass
    else:
        raise AssertionError("scanned a non-GTA stream of a streamer not in other_games")
    assert fetcher.calls == []
