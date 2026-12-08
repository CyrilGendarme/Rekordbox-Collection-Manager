from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import lru_cache
import logging
from pathlib import Path

from src.services.musicbrainz_service import lookup_musicbrainz_album
from src.services.official_cover_service import official_cover_candidates
from src.services.bandcamp_service import first_result_from_bandcamp_search
from src.services.discogs_service import (
    lookup_discogs_cover_url,
    lookup_discogs_metadata,
)

logger = logging.getLogger(__name__)

# ID3 v2.3 is read by every player, Windows Explorer and Rekordbox/CDJs;
# v2.4 (mutagen's default) is not, so all ID3 writes use v2.3.
ID3_SAVE_VERSION = 3


@dataclass(frozen=True)
class CompletedMetadata:
    title: str
    artist: str
    album: str = ""
    year: int | None = None
    label: str = ""
    source: str = ""


@dataclass(frozen=True)
class CoverImage:
    data: bytes
    source: str


@lru_cache(maxsize=256)
def _download_image(url: str) -> bytes:
    import httpx

    try:
        response = httpx.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
                )
            },
            timeout=25,
            follow_redirects=True,
        )
        response.raise_for_status()
        return response.content
    except Exception:
        logger.warning("Cover image download failed | url=%s", url, exc_info=True)
        return b""


def _is_image(data: bytes) -> bool:
    import io

    from PIL import Image

    try:
        Image.open(io.BytesIO(data)).verify()
        return True
    except Exception:
        return False


def lookup_track_cover_image(
    title: str, artist: str, album: str = ""
) -> CoverImage | None:
    """Find a cover image: official artwork first, then Bandcamp, then Discogs."""
    normalized_title = (title or "").strip()
    normalized_artist = (artist or "").strip()
    normalized_album = (album or "").strip()
    if not normalized_title or not normalized_artist:
        return None

    try:
        for url, source in official_cover_candidates(
            normalized_title, normalized_artist, normalized_album
        ):
            data = _download_image(url)
            if data and _is_image(data):
                return CoverImage(data, source)
    except Exception:
        logger.exception("Official cover lookup failed")

    try:
        bandcamp_data = first_result_from_bandcamp_search(
            title=normalized_title, artist=normalized_artist
        )
        if bandcamp_data:
            encoded = getattr(bandcamp_data, "thumbnail_media_base64", None)
            if encoded:
                return CoverImage(base64.b64decode(encoded), "Bandcamp")
            thumbnail_url = getattr(bandcamp_data, "thumbnail", None)
            if thumbnail_url:
                data = _download_image(thumbnail_url)
                if data:
                    return CoverImage(data, "Bandcamp")
    except Exception:
        logger.exception("Bandcamp cover lookup failed")

    try:
        cover_url = lookup_discogs_cover_url(
            normalized_title, normalized_artist, normalized_album
        )
        if cover_url:
            data = _download_image(cover_url)
            if data:
                return CoverImage(data, "Discogs")
    except Exception:
        logger.exception("Discogs cover lookup failed")

    return None


def _metadata_is_complete(metadata: CompletedMetadata) -> bool:
    return bool(metadata.album and metadata.year is not None and metadata.label)


def _merge_sources(existing: str, new_source: str) -> str:
    existing_parts = [part.strip() for part in existing.split("+") if part.strip()]
    if new_source and new_source not in existing_parts:
        existing_parts.append(new_source)
    return " + ".join(existing_parts)


def write_metadata_to_mp3(
    file_path: str,
    title: str,
    artist: str,
    album: str = "",
    year: str = "",
    label: str = "",
    genre: str = "",
    track_tags: list[str] | None = None,
) -> None:
    """Write YouTube-import metadata to an MP3 using EasyID3."""
    try:
        from mutagen.easyid3 import EasyID3
    except ImportError as exc:
        raise RuntimeError("mutagen is not installed") from exc

    try:
        id3_tags = EasyID3(file_path)
    except Exception:
        id3_tags = EasyID3()

    id3_tags["title"] = title
    id3_tags["artist"] = artist
    if album:
        id3_tags["album"] = album
    if year:
        id3_tags["date"] = year
    if label:
        id3_tags["organization"] = label
    if genre:
        id3_tags["genre"] = genre
    if track_tags:
        id3_tags["grouping"] = ", ".join(track_tags)
    id3_tags.save(file_path, v2_version=ID3_SAVE_VERSION)


@lru_cache(maxsize=256)
def complete_track_metadata(
    title: str, artist: str, album: str = ""
) -> CompletedMetadata:
    normalized_title = (title or "").strip()
    normalized_artist = (artist or "").strip()
    normalized_album = (album or "").strip()

    if not normalized_title or not normalized_artist:
        return CompletedMetadata(
            title=normalized_title,
            artist=normalized_artist,
            album=normalized_album,
        )

    completed_album = normalized_album
    completed_year: int | None = None
    completed_label = ""
    completed_source = ""
    discogs_catno = ""

    discogs_data = lookup_discogs_metadata(
        title=normalized_title,
        artist=normalized_artist,
        album=normalized_album,
    )
    if discogs_data:
        completed_source = _merge_sources(completed_source, "Discogs")
        discogs_album = str(discogs_data.get("album") or "").strip()
        discogs_catno = str(discogs_data.get("catno") or "").strip()

        if not completed_album:
            completed_album = discogs_album
        if completed_year is None:
            completed_year = _coerce_year(discogs_data.get("year"))
        if not completed_label:
            completed_label = str(discogs_data.get("label") or "").strip()

    current_metadata = CompletedMetadata(
        title=normalized_title,
        artist=normalized_artist,
        album=append_album_ref(completed_album, discogs_catno),
        year=completed_year,
        label=completed_label,
        source=completed_source,
    )

    if not _metadata_is_complete(current_metadata):
        bandcamp_data = first_result_from_bandcamp_search(
            title=normalized_title,
            artist=normalized_artist,
        )
        if bandcamp_data:
            completed_source = _merge_sources(completed_source, "Bandcamp")
            if not completed_album and bandcamp_data.album_name:
                completed_album = bandcamp_data.album_name.strip()
            if completed_year is None:
                completed_year = _coerce_year(bandcamp_data.release_year)
            if not completed_label and bandcamp_data.label_name:
                completed_label = bandcamp_data.label_name.strip()

            current_metadata = CompletedMetadata(
                title=normalized_title,
                artist=normalized_artist,
                album=append_album_ref(completed_album, discogs_catno),
                year=completed_year,
                label=completed_label,
                source=completed_source,
            )

    if not _metadata_is_complete(current_metadata):
        mb_album = lookup_musicbrainz_album(
            query=f"{normalized_artist} - {normalized_title}",
            limit=3,
        )
        if mb_album and mb_album.get("album_title") != "":
            completed_source = _merge_sources(completed_source, "MusicBrainz")
            if not completed_album:
                completed_album = str(mb_album.get("album_title", "")).strip()
            if completed_year is None:
                completed_year = _coerce_year(
                    mb_album.get("album_release_date", "").split("-")[0]
                    if mb_album.get("album_release_date")
                    else None
                )

    return CompletedMetadata(
        title=normalized_title,
        artist=normalized_artist,
        album=append_album_ref(completed_album, discogs_catno),
        year=completed_year,
        label=completed_label,
        source=completed_source,
    )


def write_audio_metadata(
    file_path: str | Path,
    title: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    record_ref: str | None = None,
    year: int | str | None = None,
    label: str | None = None,
    genre: str | None = None,
    bpm: float | int | str | None = None,
) -> bool:
    """Write common metadata tags to common audio formats using mutagen."""
    path = Path(file_path)
    if not path.is_file():
        logger.warning("File not found, skipping metadata update: %s", path)
        return False

    suffix = path.suffix.lower()
    if suffix not in {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".mp4"}:
        logger.debug("Unsupported file format for metadata update: %s", path)
        return False

    # Normalize year: convert 0 to None (0 is not a valid year)
    if year == 0 or year == "0":
        year = None

    try:
        from mutagen.id3 import ID3, TALB, TBPM, TCON, TDRC, TIT2, TPE1, TPUB, TXXX
        from mutagen.flac import FLAC
        from mutagen.mp4 import MP4, MP4FreeForm
        from mutagen.mp3 import MP3
        from mutagen.oggvorbis import OggVorbis
        from mutagen.wave import WAVE
    except ImportError:
        logger.error("mutagen is not installed; cannot update audio metadata")
        return False

    try:
        if suffix in {".mp3", ".wav"}:
            if suffix == ".mp3":
                audio_file = MP3(str(path))
                if audio_file.tags is None:
                    audio_file.tags = ID3()
            else:
                audio_file = WAVE(str(path))
                if audio_file.tags is None:
                    audio_file.add_tags()

            if title is not None:
                audio_file.tags["TIT2"] = TIT2(encoding=3, text=[title])
            if artist is not None:
                audio_file.tags["TPE1"] = TPE1(encoding=3, text=[artist])
            if album is not None:
                audio_file.tags["TALB"] = TALB(encoding=3, text=[album])
            if year not in (None, ""):
                audio_file.tags["TDRC"] = TDRC(encoding=3, text=[str(year)])
            if label is not None:
                audio_file.tags["TPUB"] = TPUB(encoding=3, text=[label])
            if genre is not None:
                audio_file.tags["TCON"] = TCON(encoding=3, text=[genre])
            if bpm not in (None, ""):
                audio_file.tags["TBPM"] = TBPM(encoding=3, text=[str(bpm)])
            if record_ref is not None:
                audio_file.tags["TXXX:record_ref"] = TXXX(
                    encoding=3,
                    desc="record_ref",
                    text=[record_ref],
                )

            audio_file.save(v2_version=ID3_SAVE_VERSION)
            return True

        if suffix == ".flac":
            audio_file = FLAC(str(path))
            if title is not None:
                audio_file["title"] = [title]
            if artist is not None:
                audio_file["artist"] = [artist]
            if album is not None:
                audio_file["album"] = [album]
            if year not in (None, ""):
                audio_file["date"] = [str(year)]
            if label is not None:
                audio_file["label"] = [label]
            if genre is not None:
                audio_file["genre"] = [genre]
            if bpm not in (None, ""):
                audio_file["bpm"] = [str(bpm)]
            if record_ref is not None:
                audio_file["record_ref"] = [record_ref]
            audio_file.save()
            return True

        if suffix == ".ogg":
            audio_file = OggVorbis(str(path))
            if title is not None:
                audio_file["title"] = [title]
            if artist is not None:
                audio_file["artist"] = [artist]
            if album is not None:
                audio_file["album"] = [album]
            if year not in (None, ""):
                audio_file["date"] = [str(year)]
            if label is not None:
                audio_file["label"] = [label]
            if genre is not None:
                audio_file["genre"] = [genre]
            if bpm not in (None, ""):
                audio_file["bpm"] = [str(bpm)]
            if record_ref is not None:
                audio_file["record_ref"] = [record_ref]
            audio_file.save()
            return True

        if suffix in {".m4a", ".mp4"}:
            audio_file = MP4(str(path))
            if title is not None:
                audio_file["\xa9nam"] = [title]
            if artist is not None:
                audio_file["\xa9ART"] = [artist]
            if album is not None:
                audio_file["\xa9alb"] = [album]
            if year not in (None, ""):
                audio_file["\xa9day"] = [str(year)]
            if genre is not None:
                audio_file["\xa9gen"] = [genre]
            if bpm not in (None, ""):
                try:
                    audio_file["tmpo"] = [int(round(float(bpm)))]
                except (TypeError, ValueError):
                    pass
            if label is not None:
                audio_file["----:com.apple.iTunes:LABEL"] = [
                    MP4FreeForm(str(label).encode("utf-8"))
                ]
            if record_ref is not None:
                audio_file["----:com.apple.iTunes:RECORD_REF"] = [
                    MP4FreeForm(str(record_ref).encode("utf-8"))
                ]
            audio_file.save()
            return True

        if suffix == ".mp3":
            audio_file = MP3(str(path))
            if audio_file.tags is None:
                audio_file.tags = ID3()

        return False
    except Exception:
        logger.exception("Failed to update audio metadata for: %s", path)
        return False


def copy_mp3_metadata(source_path: str, target_path: str) -> bool:
    """
    Copy all ID3 metadata frames from source MP3 to target MP3.

    This includes common text tags and advanced frames such as artwork,
    comments, lyrics, custom TXXX/WXXX fields, etc.
    """
    try:
        from mutagen.id3 import ID3, ID3NoHeaderError
    except ImportError:
        logger.error("mutagen is not installed; cannot copy MP3 metadata")
        return False

    src = Path(source_path)
    dst = Path(target_path)

    if not src.is_file():
        logger.warning("Source file not found, skipping metadata copy: %s", source_path)
        return False

    if not dst.is_file():
        logger.warning("Target file not found, skipping metadata copy: %s", target_path)
        return False

    if src.suffix.lower() != ".mp3" or dst.suffix.lower() != ".mp3":
        logger.debug(
            "Metadata copy skipped because files are not both MP3: %s -> %s",
            source_path,
            target_path,
        )
        return False

    try:
        source_id3 = ID3(source_path)
    except ID3NoHeaderError:
        logger.info("Source MP3 has no ID3 metadata, nothing to copy: %s", source_path)
        return True
    except Exception:
        logger.exception("Failed to read source metadata: %s", source_path)
        return False

    try:
        try:
            target_id3 = ID3(target_path)
            target_id3.clear()
        except ID3NoHeaderError:
            target_id3 = ID3()

        for frame in source_id3.values():
            target_id3.add(frame)

        target_id3.save(target_path, v2_version=ID3_SAVE_VERSION)
        logger.info("Copied MP3 metadata: %s -> %s", source_path, target_path)
        return True
    except Exception:
        logger.exception(
            "Failed to copy MP3 metadata: %s -> %s", source_path, target_path
        )
        return False


def resize_cover_jpeg(image_bytes: bytes, max_size: int) -> bytes:
    """Return a JPEG of the image fitted inside max_size x max_size (never upscaled)."""
    import io

    from PIL import Image

    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    image.thumbnail((max_size, max_size))
    output = io.BytesIO()
    image.save(output, format="JPEG", quality=90)
    return output.getvalue()


def has_embedded_cover(file_path: str | Path) -> bool:
    """True when the audio file already carries an embedded picture."""
    path = Path(file_path)
    if not path.is_file():
        logger.warning("Cannot inspect embedded cover; audio file not found: %s", path)
        return False
    suffix = path.suffix.lower()
    try:
        if suffix in {".mp3", ".wav"}:
            from mutagen.mp3 import MP3
            from mutagen.wave import WAVE

            audio = MP3(str(path)) if suffix == ".mp3" else WAVE(str(path))
            return bool(audio.tags and audio.tags.getall("APIC"))
        if suffix == ".flac":
            from mutagen.flac import FLAC

            return bool(FLAC(str(path)).pictures)
        if suffix == ".ogg":
            from mutagen.oggvorbis import OggVorbis

            return bool(OggVorbis(str(path)).get("metadata_block_picture"))
        if suffix in {".m4a", ".mp4"}:
            from mutagen.mp4 import MP4

            return bool((MP4(str(path)).tags or {}).get("covr"))
    except Exception:
        logger.exception("Could not inspect embedded cover for: %s", path)
    return False


def embed_cover_art(
    file_path: str | Path, image_bytes: bytes, overwrite: bool = False
) -> bool:
    """Embed a front-cover picture into an audio file. Returns True on success.

    An existing embedded cover is kept unless overwrite is True.
    """
    path = Path(file_path)
    suffix = path.suffix.lower()
    if not path.is_file() or suffix not in {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".mp4"}:
        return False
    if not overwrite and has_embedded_cover(path):
        return True

    try:
        jpeg = resize_cover_jpeg(image_bytes, 800)

        if suffix in {".mp3", ".wav"}:
            from mutagen.id3 import APIC, ID3
            from mutagen.mp3 import MP3
            from mutagen.wave import WAVE

            if suffix == ".mp3":
                audio = MP3(str(path))
                if audio.tags is None:
                    audio.tags = ID3()
            else:
                audio = WAVE(str(path))
                if audio.tags is None:
                    audio.add_tags()
            audio.tags.delall("APIC")
            audio.tags.add(
                APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=jpeg)
            )
            audio.save(v2_version=ID3_SAVE_VERSION)
            return True

        if suffix in {".flac", ".ogg"}:
            from mutagen.flac import FLAC, Picture

            picture = Picture()
            picture.type = 3
            picture.mime = "image/jpeg"
            picture.desc = "Cover"
            picture.data = jpeg

            if suffix == ".flac":
                audio = FLAC(str(path))
                audio.clear_pictures()
                audio.add_picture(picture)
            else:
                from mutagen.oggvorbis import OggVorbis

                audio = OggVorbis(str(path))
                audio["metadata_block_picture"] = [
                    base64.b64encode(picture.write()).decode("ascii")
                ]
            audio.save()
            return True

        from mutagen.mp4 import MP4, MP4Cover

        audio = MP4(str(path))
        audio["covr"] = [MP4Cover(jpeg, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
        return True
    except Exception:
        logger.exception("Failed to embed cover art into: %s", path)
        return False


def append_album_ref(album_name: str, album_ref: str) -> str:
    album_name = (album_name or "").strip()
    album_ref = (album_ref or "").strip()
    if not album_name:
        return ""
    if not album_ref:
        return album_name

    lowered_album = album_name.lower()
    lowered_ref = album_ref.lower()
    if lowered_ref in lowered_album:
        return album_name
    return f"{album_name} [{album_ref}]"


def _coerce_year(value: object) -> int | None:
    try:
        year = int(value) if value not in (None, "") else None
        # Convert year 0 to None (0 is not a valid year)
        return None if year == 0 else year
    except (TypeError, ValueError):
        return None
