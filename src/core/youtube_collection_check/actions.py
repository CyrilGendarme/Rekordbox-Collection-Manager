"""Cross-check the Rekordbox collection against YouTube.

- Search YouTube for each collection track and flag those with no convincing match.
- Fetch the user's liked videos and flag those that are not in the collection.
"""

from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable, Optional

from yt_dlp import YoutubeDL

from src.data.models import Track

YOUTUBE_AVAILABILITY_CACHE_FILE = Path.cwd() / ".youtube_availability_cache.json"

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# Words that carry no identity for matching (video decorations, mix names...).
_NOISE_WORDS = {
    "official", "video", "audio", "music", "clip", "lyrics", "lyric", "hd", "hq",
    "4k", "visualizer", "visualiser", "full", "version", "remastered", "remaster",
    "feat", "ft", "featuring", "the", "and", "with", "topic", "records", "vevo",
    "original", "mix", "edit", "extended", "radio", "premiere", "free", "download",
}

_TITLE_SEPARATORS = (" - ", " – ", " — ", " | ", " ~ ")


# ── Text normalisation ─────────────────────────────────────────────────────


def normalize_text(value: str | None) -> str:
    """Lowercase, strip accents and punctuation, collapse whitespace."""
    raw = "" if value is None else str(value)
    deaccented = "".join(
        c for c in unicodedata.normalize("NFKD", raw) if not unicodedata.combining(c)
    ).lower()
    deaccented = deaccented.replace("&", " and ")
    cleaned = re.sub(r"[^a-z0-9]+", " ", deaccented)
    return " ".join(cleaned.split())


def significant_tokens(value: str | None) -> set[str]:
    return {
        tok for tok in normalize_text(value).split() if tok not in _NOISE_WORDS
    }


def _strip_brackets(value: str) -> str:
    return re.sub(r"[\(\[\{].*?[\)\]\}]", " ", value or "")


def _coverage(needle: set[str], haystack: set[str]) -> float:
    """Fraction of `needle` tokens found in `haystack` (1.0 when needle is empty)."""
    if not needle:
        return 0.0
    return len(needle & haystack) / len(needle)


def match_score(track_name: str, track_artist: str, title: str, channel: str = "") -> float:
    """Score in [0, 1] of how well a YouTube title/channel matches a track.

    The track title is weighted more than the artist. Bracketed parts of the
    track title (e.g. "(Original Mix)") are optional: the best of the full and
    stripped titles is used.
    """
    candidate_tokens = significant_tokens(f"{title} {channel}")
    if not candidate_tokens:
        return 0.0

    name_full = significant_tokens(track_name)
    name_core = significant_tokens(_strip_brackets(track_name))
    name_cov = max(_coverage(name_full, candidate_tokens), _coverage(name_core, candidate_tokens))

    artist_tokens = significant_tokens(track_artist)
    artist_cov = _coverage(artist_tokens, candidate_tokens) if artist_tokens else 0.5

    fuzzy = SequenceMatcher(
        None,
        normalize_text(f"{track_artist} {_strip_brackets(track_name)}"),
        normalize_text(title),
    ).ratio()

    return round(0.55 * name_cov + 0.30 * artist_cov + 0.15 * fuzzy, 3)


# ── YouTube availability of collection tracks ──────────────────────────────


@dataclass
class YoutubeSearchResult:
    track_id: str
    query: str
    found: bool
    score: float = 0.0
    best_title: str = ""
    best_url: str = ""
    checked_at: float = field(default_factory=time.time)
    manual: bool = False  # set when the user overrides the automatic verdict


def build_search_query(track: Track) -> str:
    name = _strip_brackets(track.name or "").strip() or (track.name or "")
    artist = (track.artist or "").strip()
    return " ".join(part for part in (artist, name) if part).strip()


def _ydl_base_opts() -> dict:
    return {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 30,
        "http_headers": {"User-Agent": _USER_AGENT},
    }


def search_youtube(query: str, max_results: int = 5) -> list[dict]:
    """Return flat YouTube search entries (id, title, url, channel...)."""
    with YoutubeDL(_ydl_base_opts()) as ydl:
        info = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
    return [entry for entry in (info or {}).get("entries") or [] if entry]


def _entry_url(entry: dict) -> str:
    url = str(entry.get("url") or "")
    if url.startswith("http"):
        return url
    video_id = entry.get("id")
    return f"https://www.youtube.com/watch?v={video_id}" if video_id else url


def _entry_channel(entry: dict) -> str:
    return str(entry.get("channel") or entry.get("uploader") or "")


def check_track_on_youtube(
    track: Track, threshold: float = 0.75, max_results: int = 5
) -> YoutubeSearchResult:
    query = build_search_query(track)
    if not query:
        return YoutubeSearchResult(track_id=str(track.id), query=query, found=False)

    best_score, best_entry = 0.0, None
    for entry in search_youtube(query, max_results=max_results):
        score = match_score(
            track.name or "", track.artist or "",
            str(entry.get("title") or ""), _entry_channel(entry),
        )
        if score > best_score:
            best_score, best_entry = score, entry

    return YoutubeSearchResult(
        track_id=str(track.id),
        query=query,
        found=best_score >= threshold,
        score=best_score,
        best_title=str((best_entry or {}).get("title") or ""),
        best_url=_entry_url(best_entry) if best_entry else "",
    )


class YoutubeAvailabilityCache:
    """Persisted results so re-runs only search tracks not yet checked."""

    def __init__(self, path: Path = YOUTUBE_AVAILABILITY_CACHE_FILE):
        self.path = path
        self._lock = threading.Lock()
        self._results: dict[str, YoutubeSearchResult] = {}
        self._load()

    def _load(self) -> None:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for key, data in (payload or {}).items():
            try:
                self._results[key] = YoutubeSearchResult(**data)
            except TypeError:
                continue

    def save(self) -> None:
        with self._lock:
            payload = {key: asdict(res) for key, res in self._results.items()}
        try:
            self.path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        except OSError:
            pass

    @staticmethod
    def key_for(track: Track) -> str:
        # Keyed on id + query so an edited artist/title triggers a new search.
        return f"{track.id}|{build_search_query(track)}"

    def get(self, track: Track) -> Optional[YoutubeSearchResult]:
        with self._lock:
            return self._results.get(self.key_for(track))

    def put(self, track: Track, result: YoutubeSearchResult) -> None:
        with self._lock:
            self._results[self.key_for(track)] = result


def check_collection_on_youtube(
    tracks: Iterable[Track],
    cache: YoutubeAvailabilityCache,
    *,
    recheck: bool = False,
    threshold: float = 0.75,
    workers: int = 4,
    stop_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[int, int, Track, YoutubeSearchResult | None], None]] = None,
) -> None:
    """Search YouTube for every track not already in the cache.

    Results are written to `cache` (saved every 25 tracks and at the end).
    Manual overrides are never re-checked.
    """
    to_check: list[Track] = []
    for track in tracks:
        cached = cache.get(track)
        if cached is None or (recheck and not cached.manual):
            to_check.append(track)

    total = len(to_check)
    if on_progress:
        on_progress(0, total, None, None)
    if not total:
        return

    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {}
        for track in to_check:
            if stop_event is not None and stop_event.is_set():
                break
            futures[pool.submit(_safe_check, track, threshold, stop_event)] = track

        for future in as_completed(futures):
            track = futures[future]
            result = future.result()
            if result is not None:
                cache.put(track, result)
            done += 1
            if done % 25 == 0:
                cache.save()
            if on_progress:
                on_progress(done, total, track, result)
    cache.save()


def _safe_check(
    track: Track, threshold: float, stop_event: Optional[threading.Event]
) -> Optional[YoutubeSearchResult]:
    if stop_event is not None and stop_event.is_set():
        return None
    try:
        return check_track_on_youtube(track, threshold=threshold)
    except Exception:
        # Network/extractor errors: leave the track unchecked so a later run retries it.
        return None


# ── YouTube likes vs collection ────────────────────────────────────────────


@dataclass
class LikedVideo:
    id: str
    title: str
    channel: str
    url: str
    artist: str = ""
    name: str = ""
    duration: Optional[int] = None
    best_match: str = ""
    score: float = 0.0
    date_added: Optional[str] = None  # TracksList always shows this column


def split_artist_title(video_title: str, channel: str = "") -> tuple[str, str]:
    """Guess (artist, title) from a video title like "Artist - Track (Remix)"."""
    title = (video_title or "").strip()
    for sep in _TITLE_SEPARATORS:
        if sep in title:
            artist, name = title.split(sep, 1)
            return artist.strip(), name.strip()
    artist = re.sub(r"\s*-\s*Topic$", "", channel or "").strip()
    return artist, title


def fetch_youtube_likes(
    playlist_url: str,
    cookies_browser: str = "",
    cookies_file: str = "",
) -> list[LikedVideo]:
    """Fetch the liked-videos playlist. Needs the user's YouTube cookies."""
    opts = _ydl_base_opts()
    if cookies_file:
        opts["cookiefile"] = cookies_file
    elif cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)

    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(playlist_url, download=False)

    likes: list[LikedVideo] = []
    for entry in (info or {}).get("entries") or []:
        if not entry or not entry.get("id"):
            continue
        title = str(entry.get("title") or "")
        if title in ("[Private video]", "[Deleted video]"):
            continue
        channel = _entry_channel(entry)
        artist, name = split_artist_title(title, channel)
        likes.append(
            LikedVideo(
                id=str(entry["id"]),
                title=title,
                channel=channel,
                url=_entry_url(entry),
                artist=artist,
                name=name,
                duration=int(entry["duration"]) if entry.get("duration") else None,
            )
        )
    return likes


def find_likes_not_in_collection(
    likes: list[LikedVideo], tracks: list[Track], threshold: float = 0.75
) -> list[LikedVideo]:
    """Return likes with no collection track scoring above `threshold`.

    An inverted token index limits scoring to tracks sharing a title word.
    Each returned like carries its closest collection track for review.
    """
    index: dict[str, set[int]] = {}
    for idx, track in enumerate(tracks):
        for tok in significant_tokens(_strip_brackets(track.name or "")) or significant_tokens(track.name):
            index.setdefault(tok, set()).add(idx)

    missing: list[LikedVideo] = []
    for like in likes:
        like_tokens = significant_tokens(f"{like.title} {like.channel}")
        candidates: set[int] = set()
        for tok in like_tokens:
            candidates |= index.get(tok, set())

        best_score, best_track = 0.0, None
        for idx in candidates:
            track = tracks[idx]
            score = match_score(track.name or "", track.artist or "", like.title, like.channel)
            if score > best_score:
                best_score, best_track = score, track

        like.score = best_score
        like.best_match = best_track.display_name if best_track else ""
        if best_score < threshold:
            missing.append(like)
    return missing
