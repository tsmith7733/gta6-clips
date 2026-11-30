"""Editor step 5: what's working in other channels' GTA 6 Shorts this week.

Once a week, with the playbook (insights.py), `gather` searches the YouTube Data API (`search.list`,
100 quota units each, `trends.searches` plus "<streamer> GTA 6" for each permitted streamer) for
Shorts of the past `trends.days`, reads their details (`videos.list`, 1 unit per 50) and keeps the
GTA ones up to `max_seconds` long, fastest-growing first. Claude reads them next to the channel's own
numbers and writes a "trends" part of the playbook:
- edit_notes go into every edit brief, marked weaker than the channel's own lessons;
- title_notes go to the compilation title writer and the review page (the owner picks titles);
- moments are shown to the owner only: trends never change which moments get clipped.

The API is used through the channel's own sign-in (the youtube.readonly scope it already has). No
yt-dlp, nothing downloaded: bulk yt-dlp lookups got the PC bot-flagged before.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
MAX_SEARCHES = 12             # 100 units each: at most 1,200 of the 10,000 a day, once a week
SEARCH_UNITS = 100
NOT_ENGLISH = re.compile("[Ѐ-ӿऀ-ॿ؀-ۿ぀-ヿ一-鿿가-힯]")
GTA = re.compile(r"\bgta\s*(6|vi)\b|grand theft auto (6|vi)\b", re.I)


@dataclass(frozen=True)
class TrendSettings:
    enabled: bool = True
    searches: tuple[str, ...] = ("GTA 6 streamer", "GTA 6 stream clips", "GTA 6 funny moments")
    streamer_searches: bool = True
    days: int = 7
    per_search: int = 25
    max_seconds: int = 180       # YouTube Shorts are up to 3 minutes
    max_videos: int = 60         # the most Claude reads

    @classmethod
    def from_config(cls, cfg) -> "TrendSettings":
        g = lambda k, d: cfg.get(f"insights.trends.{k}", d)   # noqa: E731
        searches = g("searches", None)
        return cls(enabled=g("enabled", True) is True,
                   searches=tuple(str(s) for s in searches) if searches else cls.searches,
                   streamer_searches=g("streamer_searches", True) is True, days=int(g("days", 7)),
                   per_search=max(1, min(50, int(g("per_search", 25)))), max_seconds=int(g("max_seconds", 180)),
                   max_videos=int(g("max_videos", 60)))


def search_terms(settings: TrendSettings, streamers) -> list[str]:
    """The searches to run: the configured ones, then "<name> GTA 6" for each permitted streamer."""
    terms = list(settings.searches)
    if settings.streamer_searches:
        terms += [f"{s.name} GTA 6" for s in sorted(streamers, key=lambda s: s.priority) if s.permission is True]
    out, seen = [], set()
    for t in terms:
        if t.strip() and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t.strip())
    return out[:MAX_SEARCHES]


def parse_duration(iso: str) -> int | None:
    """ISO 8601 duration (PT1M5S) -> seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", iso or "")
    if not m:
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


class TrendReader:
    """The YouTube Data API's search and video details, through a DirectUploader's sign-in."""

    def __init__(self, uploader):
        self.uploader = uploader
        self.units = 0

    def _get(self, url: str, params: dict) -> dict:
        from .publish.youtube_direct import YouTubeError

        r = self.uploader.http.get(url, params=params,
                                   headers={"Authorization": f"Bearer {self.uploader._token()}"})
        if r.status_code == 403 and "quotaExceeded" in r.text:
            raise YouTubeError("The YouTube Data API's daily quota is used up; the trends wait for next week")
        if r.status_code == 403 and ("accessNotConfigured" in r.text or "has not been used" in r.text):
            raise YouTubeError("The YouTube Data API v3 is off in your Google Cloud project: APIs & Services → "
                               "Library → YouTube Data API v3 → Enable")
        if r.status_code >= 400:
            raise YouTubeError(f"YouTube refused the request ({r.status_code}): {r.text[:300]}")
        return r.json()

    def search(self, q: str, *, after: datetime, n: int) -> list[str]:
        self.units += SEARCH_UNITS
        data = self._get(SEARCH_URL, {"part": "snippet", "q": q, "type": "video", "videoDuration": "short",
                                      "order": "viewCount", "publishedAfter": after.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                      "maxResults": str(n), "relevanceLanguage": "en", "safeSearch": "none"})
        return [i["id"]["videoId"] for i in data.get("items") or [] if (i.get("id") or {}).get("videoId")]

    def videos(self, ids: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(ids), 50):
            self.units += 1
            data = self._get(VIDEOS_URL, {"part": "snippet,contentDetails,statistics", "id": ",".join(ids[i:i + 50]),
                                          "maxResults": "50"})
            out += data.get("items") or []
        return out


def _video(item: dict, *, now: datetime) -> dict | None:
    sn, st = item.get("snippet") or {}, item.get("statistics") or {}
    try:
        published = datetime.fromisoformat(str(sn.get("publishedAt", "")).replace("Z", "+00:00"))
    except ValueError:
        return None
    days = max((now - published).total_seconds() / 86400, 0.25)
    views = int(st.get("viewCount") or 0)
    return {"id": item["id"], "title": str(sn.get("title") or "")[:120], "channel": str(sn.get("channelTitle") or ""),
            "channel_id": str(sn.get("channelId") or ""),
            "seconds": parse_duration((item.get("contentDetails") or {}).get("duration", "")),
            "posted": published.strftime("%a %H:%M UTC"), "days_up": round(days, 1), "views": views,
            "views_per_day": int(views / days), "likes": int(st.get("likeCount") or 0),
            "comments": int(st.get("commentCount") or 0),
            "language": str(sn.get("defaultAudioLanguage") or sn.get("defaultLanguage") or ""),
            "_text": " ".join([str(sn.get("title") or ""), str(sn.get("description") or "")[:500],
                               " ".join(sn.get("tags") or [])])}


def gather(reader: TrendReader, terms: list[str], settings: TrendSettings, *, now: datetime,
           exclude_ids: set[str] = frozenset(), exclude_channel: str = "") -> tuple[list[dict], list[str]]:
    """(the week's GTA 6 Shorts, fastest-growing first, at most max_videos; problems)."""
    after = now - timedelta(days=settings.days)
    found: dict[str, list[str]] = {}
    problems: list[str] = []
    for q in terms:
        try:
            for vid in reader.search(q, after=after, n=settings.per_search):
                found.setdefault(vid, []).append(q)
        except Exception as exc:    # quota, sign-in, network: keep what's found so far
            problems.append(f"Trend search '{q}' failed: {exc}")
            if "quota" in str(exc).lower() or "is off" in str(exc):
                break
    ids = [v for v in found if v not in exclude_ids]
    try:
        items = reader.videos(ids) if ids else []
    except Exception as exc:
        return [], problems + [f"Reading the trend videos' details failed: {exc}"]
    videos = []
    for item in items:
        v = _video(item, now=now)
        if v is None or v["seconds"] is None or not 0 < v["seconds"] <= settings.max_seconds:
            continue
        if not GTA.search(v["_text"]) or (exclude_channel and v["channel"].lower() == exclude_channel.lower()):
            continue
        if (v["language"] and not v["language"].lower().startswith("en")) or NOT_ENGLISH.search(v["title"]):
            continue   # the channel is English: other audiences' trends don't carry over
        del v["_text"], v["language"]
        v["found_by"] = found.get(v["id"], [])
        videos.append(v)
    videos.sort(key=lambda v: v["views_per_day"], reverse=True)
    kept = fair_share(videos, terms, settings.max_videos)
    log.info("Trends: %d searches, %d videos, %d GTA 6 Shorts kept (%d quota units)", len(terms), len(items),
             len(kept), reader.units)
    return kept, problems


def fair_share(videos: list[dict], terms: list[str], n: int) -> list[dict]:
    """At most n videos, each search getting an equal share of its fastest-growing ones first (broad
    searches would otherwise crowd out the streamer ones), the rest filled by growth. Keeps the order."""
    share = max(1, n // max(1, len(terms)))
    chosen: set[str] = set()
    for q in terms:
        for v in [v for v in videos if q in v["found_by"] and v["id"] not in chosen][:share]:
            chosen.add(v["id"])
    for v in videos:
        if len(chosen) >= n:
            break
        chosen.add(v["id"])
    return [v for v in videos if v["id"] in chosen][:n]


def for_prompt(videos: list[dict]) -> list[dict]:
    """What Claude reads about each trend video."""
    return [{k: v[k] for k in ("id", "title", "channel", "seconds", "posted", "days_up", "views", "views_per_day",
                               "likes", "comments", "found_by")} for v in videos]


def cited(videos: list[dict], ids: set[str]) -> dict[str, dict]:
    """The trend videos a playbook cites, kept with it so the review page can link them."""
    return {v["id"]: {"title": v["title"], "channel": v["channel"], "views": v["views"], "seconds": v["seconds"]}
            for v in videos if v["id"] in ids}
