"""What a video link is: its platform, channel and title, read with yt-dlp (no download)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urlparse

log = logging.getLogger(__name__)

# The owner's YouTube sign-in for finished streams that YouTube puts behind an age check (config
# youtube_sign_in): yt-dlp reads it from a browser's cookies (Firefox; Chrome and Edge encrypt theirs
# so only they can read them) or a cookies.txt. Used for probes and downloads of finished streams only,
# never for the watcher's live checks or recordings.
_sign_in: dict = {}


def set_sign_in(cfg) -> dict:
    """Reads config youtube_sign_in (browser: firefox[:profile] | cookies_file: path) once at start."""
    global _sign_in
    browser = str(cfg.get("youtube_sign_in.browser") or "").strip()
    cookies = str(cfg.get("youtube_sign_in.cookies_file") or "").strip()
    if browser:
        name, _, profile = browser.partition(":")
        _sign_in = {"cookiesfrombrowser": (name.lower(), profile or None, None, None)}
    elif cookies:
        _sign_in = {"cookiefile": str(cfg.path("youtube_sign_in.cookies_file"))}
    else:
        _sign_in = {}
    if _sign_in:
        # Signed in, YouTube serves the full web player, whose challenges need a JavaScript runtime
        # (Deno or Node) and the yt-dlp-ejs solver (yt-dlp[default]).
        _sign_in["js_runtimes"] = {"deno": {"path": None}, "node": {"path": None}}
    return dict(_sign_in)


def ytdlp_opts(**opts) -> dict:
    """yt-dlp options for a finished stream, with the owner's sign-in when one is set."""
    return {**_sign_in, **opts}


class SourceError(Exception):
    """The link couldn't be read."""


@dataclass(frozen=True)
class SourceInfo:
    url: str
    platform: str
    video_id: str
    title: str
    description: str
    channel_name: str
    channel_values: tuple[str, ...]   # everything that identifies the channel (urls, @handle, id)
    duration: float | None
    start_utc: float | None = None   # when the stream started (UTC epoch seconds), if known
    live_status: str = ""            # yt-dlp's: is_live | was_live | not_live | is_upcoming | post_live


def platform_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("youtube.com") or host == "youtu.be":
        return "youtube"
    if host.endswith("twitch.tv"):
        return "twitch"
    if host.endswith("kick.com"):
        return "kick"
    raise SourceError(f"Not a YouTube, Twitch or Kick link: {url}")


def probe(url: str) -> SourceInfo:
    """Reads a video's metadata with yt-dlp. Downloads nothing."""
    platform = platform_of(url)
    import yt_dlp  # imported here so tests and other commands don't need it loaded

    opts = ytdlp_opts(quiet=True, no_warnings=True, skip_download=True, noplaylist=True)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # yt-dlp raises many types; report them all the same way
        raise SourceError(f"Couldn't read {url}: {exc}") from exc
    if not info:
        raise SourceError(f"yt-dlp returned nothing for {url}")
    channel_values = tuple(
        str(v) for v in (info.get("uploader_url"), info.get("channel_url"), info.get("uploader_id"),
                         info.get("channel_id"))
        if v
    )
    log.debug("Probed %s: %r by %s", url, info.get("title"), channel_values)
    return SourceInfo(
        url=url,
        platform=platform,
        video_id=str(info.get("id") or ""),
        title=str(info.get("title") or ""),
        description=str(info.get("description") or ""),
        channel_name=str(info.get("channel") or info.get("uploader") or ""),
        channel_values=channel_values,
        duration=info.get("duration"),
        start_utc=_float_or_none(info.get("release_timestamp") or info.get("timestamp")),
        live_status=str(info.get("live_status") or ""),
    )


def _float_or_none(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def looks_like_gta6(text: str, keywords: list[str]) -> bool:
    lowered = " ".join(text.lower().split())
    return any(k.lower() in lowered for k in keywords)
