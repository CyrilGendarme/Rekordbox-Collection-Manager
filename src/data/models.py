from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List, Optional, Dict, Any
from pyrekordbox.db6.database import DjmdContent

from src.user_config import USER, settings

@dataclass
class Track:
    """Represents a music track with all relevant metadata."""

    id: str
    name: str
    artist: str
    genre: Optional[str] = None
    key: Optional[str] = None  # Musical key (e.g., "Am", "C#m", "1A", "8B")
    bpm: Optional[float] = None
    tags: Optional[List[str]] = None
    rating: Optional[int] = None  # 0-5 stars
    file_path: Optional[str] = None
    album: Optional[str] = None
    label: Optional[str] = None
    year: Optional[int] = None
    comment: Optional[str] = None
    length: Optional[float] = None  # Duration in minutes
    position_marks: Optional[list] = None  # List of POSITION_MARK dicts
    org_folder_path: Optional[str] = None  # Original folder path
    play_count: Optional[int] = None  # Number of times the track has been played
    date_added: Optional[str] = None
    image_path: Optional[str] = None  # Rekordbox artwork path, informational only
    has_file_cover: Optional[bool] = None  # Embedded cover in the audio file itself
    def __post_init__(self):
        """Ensure tags and position_marks are always lists."""
        if self.tags is None:
            self.tags = []
        elif isinstance(self.tags, str):
            self.tags = [tag.strip() for tag in self.tags.split(",") if tag.strip()]
        if self.position_marks is None:
            self.position_marks = []

    @property
    def has_cover(self) -> bool:
        return bool(self.has_file_cover)

    @property
    def display_name(self) -> str:
        """Return formatted track name for display."""
        return f"{self.artist} - {self.name}"

    @staticmethod
    def _resolve_file_path(row: DjmdContent) -> Optional[str]:
        # Synced tracks live in the local Dropbox folder: Rekordbox stores them
        # as "/contents_<id>/<artist>/<album>/<file>" relative to it.
        folder_path = str(getattr(row, "FolderPath", None) or "").replace("\\", "/")
        if folder_path.startswith("/contents_"):
            dropbox_file = Path(settings.REKORDBOX_DROPBOX_DIR) / folder_path.lstrip("/")
            if dropbox_file.is_file():
                return str(dropbox_file)

        candidates = [
            getattr(row, "OrgFolderPath", None),
            getattr(row, "FolderPath", None),
            getattr(row, "rb_LocalFolderPath", None),
        ]

        fallback = None
        cloud_root = (
            Path(settings.REKORDBOX_CLOUD_ROOT).expanduser()
            if settings.REKORDBOX_CLOUD_ROOT
            else Path(settings.REKORDBOX_COLLECTION_TRACKS_XML_FILE_PATH).expanduser().parent.parent
        )
        for candidate in candidates:
            path = str(candidate or "").strip()
            if not path:
                continue
            normalized = path.replace("\\", "/")

            if normalized.startswith("/contents_"):
                parts = PurePosixPath(normalized).parts[1:]
                if parts and all(part not in {".", ".."} and ":" not in part for part in parts):
                    local_path = cloud_root.joinpath(*parts)
                    if local_path.is_file():
                        return str(local_path)
                continue
            
            if fallback is None:
                fallback = path
            if Path(path).is_file():
                return path
            rewritten = normalized.replace(
                f"C:/Users/{USER}/Desktop/musique",
                f"C:/Users/{USER}/Desktop/musique/tracks",
            ).replace("tracks/tracks", "tracks")
            if rewritten != normalized and Path(rewritten).is_file():
                return rewritten

        return fallback

    @classmethod
    def from_djmdContent(cls, row: DjmdContent) -> "Track":
        """
        Build a Track from a Rekordbox djmdContent row.
        `row` can be a dict (e.g. sqlite row with keys).
        """

        bpm = row.BPM
        release_year = row.ReleaseYear
        # Convert year 0 to None (0 is not a valid year)
        if release_year == 0:
            release_year = None

        # TODO : for now, fields are set with raw values, not actual references to Artist/Album/Tags IDs

        return cls(
            id=str(row.ID),
            name=row.Title,
            artist=row.ArtistName,
            genre=row.GenreName,
            bpm=bpm / 100.0 if bpm is not None else None,
            rating=row.Rating,
            file_path=cls._resolve_file_path(row),
            org_folder_path=getattr(row, "OrgFolderPath", None) or row.FolderPath,
            album=row.AlbumName,
            label=getattr(row, "LabelName", None),
            year=release_year,
            comment=row.Commnt,
            length=row.Length / 60.0 if row.Length is not None else None,
            key=row.KeyName,
            tags=row.MyTagNames,
            play_count=row.DJPlayCount,
            date_added=getattr(row, "StockDate", None),
            image_path=getattr(row, "ImagePath", None) or None,
        )
