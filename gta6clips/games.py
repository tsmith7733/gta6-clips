"""Which game a stream is, and what its clips get: GTA 6, or one of the streamer's other games.

GTA 6 is the channel's main game and keeps its own settings (the GTA plugin, `clipskitty.job.focus`,
`metadata.hashtags`, `metadata.title_suffix`). From 2026-12-03 the owner also wants clips of The
Burnt Peanut's other games (Rob Run, Halo...) on the same channel: `other_games` in config.yaml says
which streamers, and per game its hashtags and title. Those windows have no `pipeline` (the GTA
plugin only finds GTA moments), so Clips Kitty's own finder picks the moment, guided by
`other_games.focus`. GTA-only extras (driving-fail compilations, trends) leave them out.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .sources import looks_like_gta6

GTA_NAME = "GTA 6"


@dataclass(frozen=True)
class Game:
    name: str
    gta: bool = True
    hashtags: tuple[str, ...] = ()
    focus: str = ""
    title_suffix: str = ""

    @property
    def key(self) -> str:
        """Stored on windows.game: '' for GTA 6 (every older row), else the game's name."""
        return "" if self.gta else self.name


def gta6(cfg) -> Game:
    return Game(GTA_NAME, True, tuple(cfg.get("metadata.hashtags", []) or ()),
                " ".join(str(cfg.get("clipskitty.job.focus", "") or "").split()),
                str(cfg.get("metadata.title_suffix", "") or ""))


def name_from_title(title: str) -> str:
    """The game in a stream title shaped like "🔴LIVE | ROB RUN | ...": the first part after "LIVE"."""
    parts = [p.strip() for p in (title or "").split("|")]
    parts = [p for p in parts if p and "live" not in p.lower()]
    if not parts:
        return ""
    name = re.sub(r"[^\w '&:.-]", "", parts[0]).strip()
    return name.title() if name.isupper() else name


def hashtag(name: str) -> str:
    word = "".join(w[:1].upper() + w[1:] for w in re.findall(r"[A-Za-z0-9]+", name))
    return f"#{word}" if word else ""


def _known(cfg) -> list[dict]:
    return [g for g in (cfg.get("other_games.games", []) or []) if isinstance(g, dict) and g.get("name")]


def other_games_allowed(cfg, streamer_name: str) -> bool:
    if cfg.get("other_games.enabled", False) is not True:
        return False
    return streamer_name in [str(s) for s in (cfg.get("other_games.streamers", []) or [])]


def game_for(cfg, title: str) -> Game:
    """GTA 6 when the title says so (or says nothing), else the configured or guessed other game."""
    if not title or looks_like_gta6(title, cfg.get("gta6.keywords", [])):
        return gta6(cfg)
    lowered = " ".join(title.lower().split())
    known = next((g for g in _known(cfg) if any(str(k).lower() in lowered for k in g.get("keywords") or [g["name"]])),
                 None)
    name = str(known["name"]) if known else (name_from_title(title) or "stream")
    tags = [str(t) for t in (known or {}).get("hashtags") or [hashtag(name)] if t]
    focus = " ".join(str((known or {}).get("focus") or cfg.get("other_games.focus", "") or "").split())
    suffix = str(cfg.get("other_games.title_suffix", " | {streamer} {game}") or "")
    return Game(name, False, tuple([*tags, *(cfg.get("other_games.hashtags", []) or [])]), focus, suffix)


def game_named(cfg, key: str) -> Game:
    """The Game for a stored windows.game value ('' = GTA 6)."""
    if not key:
        return gta6(cfg)
    known = next((g for g in _known(cfg) if str(g["name"]) == key), None)
    return game_for(cfg, f"LIVE | {key}") if known is None else game_for(cfg, key)
