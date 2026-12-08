import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from src.data.models import Track
from src.gui.tabs.to_33rpm_tab import To33RpmFeature, TransformedTrack
from src.gui.tabs.tracks_info_completer_tab import TracksInfoCompleterFeature
from src.user_config import settings


class CollectionPathTests(unittest.TestCase):
    def test_cloud_path_is_resolved_when_original_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "contents_123" / "artist" / "album" / "track.mp3"
            audio.parent.mkdir(parents=True)
            audio.touch()
            row = SimpleNamespace(
                OrgFolderPath=r"C:\Users\User\old\track.mp3",
                FolderPath="/contents_123/artist/album/track.mp3",
                rb_LocalFolderPath=None,
            )
            with patch.object(settings, "REKORDBOX_CLOUD_ROOT", ""), patch.object(
                settings,
                "REKORDBOX_COLLECTION_TRACKS_XML_FILE_PATH",
                str(root / "xml" / "rekordbox.xml"),
            ):
                self.assertEqual(Track._resolve_file_path(row), str(audio))

    def test_explicit_cloud_root_and_backslash_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "contents_123" / "artist" / "track.mp3"
            audio.parent.mkdir(parents=True)
            audio.touch()
            row = SimpleNamespace(
                OrgFolderPath="old.mp3",
                FolderPath=r"\contents_123\artist\track.mp3",
                rb_LocalFolderPath=None,
            )
            with patch.object(settings, "REKORDBOX_CLOUD_ROOT", str(root)):
                self.assertEqual(Track._resolve_file_path(row), str(audio))

    def test_cloud_path_cannot_escape_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "outside.mp3").touch()
            row = SimpleNamespace(
                OrgFolderPath="old.mp3",
                FolderPath="/contents_123/../outside.mp3",
                rb_LocalFolderPath=None,
            )
            with patch.object(settings, "REKORDBOX_CLOUD_ROOT", str(root)):
                self.assertEqual(Track._resolve_file_path(row), "old.mp3")

    def test_existing_original_path_takes_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "track.mp3"
            audio.touch()
            row = SimpleNamespace(
                OrgFolderPath=str(audio),
                FolderPath="/contents_123/artist/track.mp3",
                rb_LocalFolderPath=None,
            )
            self.assertEqual(Track._resolve_file_path(row), str(audio))

    def test_other_existing_candidate_beats_missing_original(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "track.mp3"
            audio.touch()
            row = SimpleNamespace(
                OrgFolderPath=r"C:\Users\User\old\track.mp3",
                FolderPath=str(audio),
                rb_LocalFolderPath=None,
            )
            self.assertEqual(Track._resolve_file_path(row), str(audio))

    def test_missing_original_is_preserved_for_display(self):
        row = SimpleNamespace(
            OrgFolderPath=r"C:\Users\User\old\track.mp3",
            FolderPath="/contents_123/artist/track.mp3",
            rb_LocalFolderPath=None,
        )
        self.assertEqual(Track._resolve_file_path(row), row.OrgFolderPath)

    def test_missing_files_are_not_probed_for_covers(self):
        feature = TracksInfoCompleterFeature.__new__(TracksInfoCompleterFeature)
        feature._file_cover_probe_generation = 0
        track = Track(id="1", name="track", artist="artist", file_path="missing.mp3")
        with patch("src.gui.tabs.tracks_info_completer_tab.threading.Thread") as thread:
            with self.assertLogs("src.gui.tabs.tracks_info_completer_tab", level="WARNING"):
                feature._queue_file_cover_probe([track])
            thread.assert_not_called()
        self.assertIsNone(track.has_file_cover)

    def test_transform_worker_reads_resolved_cloud_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "contents_123" / "artist" / "track.mp3"
            audio.parent.mkdir(parents=True)
            audio.touch()
            row = SimpleNamespace(
                OrgFolderPath="old.mp3",
                FolderPath="/contents_123/artist/track.mp3",
                rb_LocalFolderPath=None,
            )
            with patch.object(settings, "REKORDBOX_CLOUD_ROOT", str(root)):
                track = Track(
                    id="1",
                    name="track",
                    artist="artist",
                    file_path=Track._resolve_file_path(row),
                    org_folder_path=row.OrgFolderPath,
                )
            feature = To33RpmFeature.__new__(To33RpmFeature)
            feature.root = SimpleNamespace(after=lambda _delay, fn: fn())
            feature.status_var = SimpleNamespace(set=lambda _value: None)
            with (
                patch("src.gui.tabs.to_33rpm_tab.read_audio", return_value=(np.ones(10), SimpleNamespace(sample_rate=44100))) as read,
                patch("src.gui.tabs.to_33rpm_tab.write_audio"),
                patch("src.gui.tabs.to_33rpm_tab.write_audio_metadata"),
                patch(
                    "src.gui.tabs.to_33rpm_tab.call_in_ui",
                    side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs),
                ),
                patch.object(feature, "_apply_enhancer_chain", side_effect=lambda samples, _: samples),
                patch.object(feature, "_track_generated_output"),
                patch.object(feature, "_on_transform_done") as done,
            ):
                feature._transform_worker([track], str(root / "output"))
            read.assert_called_once_with(audio)
            transformed, errors = done.call_args.args
            self.assertEqual(len(transformed), 1)
            self.assertEqual(errors, [])

    def test_import_persists_selected_category_for_each_track(self):
        feature = To33RpmFeature.__new__(To33RpmFeature)
        feature.root = None
        feature._track_imported_output = lambda _path: None
        selected = [
            TransformedTrack(
                source_track=Track(id="1", name="one", artist="artist"),
                output_path="one.mp3",
                title="one",
                artist="artist",
                album="",
                year=None,
                label="",
                genre="33 rpm",
                tags=[],
                category="33 rpm newly made",
            ),
            TransformedTrack(
                source_track=Track(id="2", name="two", artist="artist"),
                output_path="two.mp3",
                title="two",
                artist="artist",
                album="",
                year=None,
                label="",
                genre="33 rpm",
                tags=[],
                category="33 rpm newly made",
            ),
        ]

        class FakeDao:
            metadata_calls = []

            def __enter__(self):
                return self

            def __exit__(self, _exc_type, _exc_value, _traceback):
                return False

            def add_audio_file_as_track(self, path):
                return SimpleNamespace(ID=path)

            def set_track_metadata_in_rekordbox(self, **kwargs):
                self.metadata_calls.append(kwargs)

        dao = FakeDao()
        with patch("src.gui.tabs.to_33rpm_tab.RekordboxDAO", return_value=dao):
            feature._import_worker(selected)

        self.assertEqual(
            [call["genre"] for call in dao.metadata_calls],
            ["33 rpm newly made", "33 rpm newly made"],
        )


if __name__ == "__main__":
    unittest.main()
