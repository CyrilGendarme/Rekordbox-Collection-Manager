import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from src.data.models import Track
from src.data.rekrodbox_dao import RekordboxDAO


def make_row(track_id, bpm, length=180):
    return SimpleNamespace(
        ID=track_id,
        Title=f"Track {track_id}",
        ArtistName="Artist",
        GenreName=None,
        BPM=bpm,
        Rating=0,
        OrgFolderPath=f"{track_id}.mp3",
        FolderPath=f"{track_id}.mp3",
        AlbumName=None,
        ReleaseYear=0,
        Commnt=None,
        Length=length,
        KeyName=None,
        MyTagNames=[],
        DJPlayCount=0,
    )


class CollectionBpmTests(unittest.TestCase):
    def test_bpm_conversion_preserves_missing_and_zero_values(self):
        for source, expected in ((None, None), (0, 0.0), (12850, 128.5)):
            with self.subTest(bpm=source):
                self.assertEqual(Track.from_djmdContent(make_row("1", source)).bpm, expected)

    def test_length_conversion_preserves_missing_and_zero_values(self):
        for source, expected in ((None, None), (0, 0.0), (150, 2.5)):
            with self.subTest(length=source):
                self.assertEqual(
                    Track.from_djmdContent(make_row("1", None, source)).length,
                    expected,
                )

    def test_collection_loads_tracks_with_and_without_bpm(self):
        dao = object.__new__(RekordboxDAO)
        dao.getTracksLocationFromXml = Mock(return_value=["1.mp3", "2.mp3"])
        dao.get_tracks = Mock(return_value=[make_row("1", None, None), make_row("2", 12850)])

        tracks = dao.load_tracks_from_collection()

        self.assertEqual([(track.id, track.bpm) for track in tracks], [("1", None), ("2", 128.5)])
        self.assertEqual([track.length for track in tracks], [None, 3.0])


if __name__ == "__main__":
    unittest.main()
