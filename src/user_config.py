from pathlib import Path
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict

USER = Path.home().name


def _find_rekordbox_xml() -> str:
    """Attempt to find the Rekordbox XML export file.
    
    Checks common locations in order:
    1. User's Dropbox rekordbox folder (if exists)
    2. Desktop
    3. Documents
    Falls back to AppData if nothing found.
    """
    common_locations = [
        Path.home() / "Dropbox" / "rekordbox" / "xml" / "rekordbox.xml",
        Path.home() / "Desktop" / "rekordbox.xml",
        Path.home() / "Documents" / "rekordbox.xml",
        Path.home() / "Music" / "rekordbox.xml",
        Path.home() / "AppData" / "Roaming" / "Pioneer" / "rekordbox" / "rekordbox.xml",
    ]
    
    for location in common_locations:
        if location.exists():
            return str(location)
    
    # Default fallback if none found (user will need to configure)
    return rf"C:\Users\{USER}\Dropbox\rekordbox\xml\rekordbox.xml"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    NEXT_PHRASE_KEY: str = "]"
    MEMORY_CUE_KEY: str = "m"
    SWITCH_FOCUS_KEY: str = "tab"
    LOAD_TRACK_KEY: str = "n"
    NEXT_TRACK_IN_COLLECTION_KEY: str = "down"
    PREVIOUS_TRACK_IN_COLLECTION_KEY: str = "up"
    SET_CUE: str = "-"
    SAVE_CUE_AS_MEMORY_CUE: str = "f1"
    ADVANCE_ONE_MESURE: str = "f2"
    ADVANCE_ONE_BEAT: str = "f3"
    OPEN_SEARCH_TRACK_DIALOG: str = "*"
    PLAY_PAUSE_TRACK: str = "M"
    LAYOUT_2_DECKS_HORIZONTAL: str = ")"
    REKORDBOX_EXE_PATH: str = r"C:\Program Files\rekordbox\rekordbox.exe"
    REKORDBOX_COLLECTION_TRACKS_XML_FILE_PATH: str = _find_rekordbox_xml()
    # Local Dropbox folder holding Rekordbox's synced "/contents_<id>/..." audio files.
    REKORDBOX_DROPBOX_DIR: str = rf"C:\Users\{USER}\Dropbox\rekordbox"
    REKORDBOX_CLOUD_ROOT: str = ""

    # Value retrieve from .env file
    DISCOGS_TOKEN: str = ""

    # vars specific to samples magnifier
    DURATION_BETWEEN_TTS_CHUNKS: int = 200  # Duration between each TTS chunk in millseconds
    DURATION_BETWEEN_TTS_SEGMENT: int = 35  # in milliseconds
    DURATION_BETWEEN_MAIN_SEQUENCES: int = 800  # ex: time between Web page and captions
    SAMPLES_FOLDER: str = f"C:\\Users\\{USER}\\Desktop\\musique\\records rip\\tracks"
    MODIFIED_SAMPLES_FOLDER: str = f"C:\\Users\\{USER}\\Desktop\\temp\\Nouveau dossier"
    AUDIO_FILES_EXTENSIOINS: tuple[str, ...] = (".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac")
    TRUNCATE_SILENCE_TRESHOLD: float = -35.0  # in dBFS
    TRUNCATE_SILENCE_CHUNK_SIZE: int = 10  # in ms
    AUDIO_EXPORT_FORMAT: str = "mp3"
    TO_33RPM_OUTPUT_DIR: str = str(Path.cwd() / "to_33rpm_outputs")
    YOUTUBE_DOWNLOADS_DIR: str = str(Path.cwd() / "youtube_downloads")

    # vars specific to collection vs YouTube checks
    YOUTUBE_LIKES_PLAYLIST_URL: str = "https://www.youtube.com/playlist?list=LL"
    # Browser yt-dlp reads YouTube cookies from (firefox, chrome, edge, brave...).
    # Chrome/Edge on Windows often lock their cookie DB: firefox or a cookies.txt file is more reliable.
    YOUTUBE_COOKIES_BROWSER: str = "firefox"
    YOUTUBE_COOKIES_FILE: str = ""  # Netscape cookies.txt; takes precedence over the browser
    YOUTUBE_MATCH_THRESHOLD: float = 0.75

    # vars specific to radio (push tracks to VPS)
    RADIO_LOCAL_DIR: str = ""
    RADIO_VPS_HOST: str = ""
    RADIO_VPS_USERNAME: str = ""
    RADIO_VPS_PORT: int = 22
    RADIO_VPS_REMOTE_DIR: str = "radio_music"
    RADIO_GENRE_REGEX: str = "33"


settings = Settings()


def _serialize_env_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def persist_setting(key: str, value: Any) -> None:
    """Persist a setting to in-memory settings and local .env file."""
    setattr(settings, key, value)

    env_path = Path.cwd() / ".env"
    new_line = f"{key}={_serialize_env_value(value)}"

    lines: list[str] = []
    replaced = False

    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith(f"{key}="):
                lines[idx] = new_line
                replaced = True
                break

    if not replaced:
        lines.append(new_line)

    env_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
