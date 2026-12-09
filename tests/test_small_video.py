"""The smaller video: a list of 6-second pieces, each made at 480 lines when asked for."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lncrawl.services import small_video
from lncrawl.services.hls import ffmpeg


class PlaylistTests(unittest.TestCase):
    def test_pieces_cover_the_whole_video(self) -> None:
        with patch.object(small_video, "length", return_value=14.0):
            text = small_video.playlist(Path("film.mp4"), "piece/{n}.ts?token=t")
        self.assertIn("#EXT-X-PLAYLIST-TYPE:VOD", text)
        self.assertEqual(
            [line for line in text.splitlines() if line.startswith("#EXTINF")],
            ["#EXTINF:6.000,", "#EXTINF:6.000,", "#EXTINF:2.000,"],
        )
        self.assertIn("piece/2.ts?token=t", text)
        self.assertTrue(text.rstrip().endswith("#EXT-X-ENDLIST"))


@unittest.skipUnless(ffmpeg(), "no ffmpeg here")
class PieceTests(unittest.TestCase):
    def test_a_piece_is_a_smaller_mpeg_ts_from_its_place_in_the_film(self) -> None:
        with TemporaryDirectory() as temp:
            film = Path(temp) / "film.mp4"
            subprocess.run(
                [str(ffmpeg()), "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=24"]
                + ["-t", "13", "-c:v", "libx264", "-preset", "ultrafast", str(film)],
                check=True,
            )
            self.assertAlmostEqual(small_video.length(film), 13.0, delta=0.2)
            data = small_video.piece(film, 1)
        self.assertEqual(data[0], 0x47)  # MPEG-TS packets start with the sync byte
        self.assertLess(len(data), 600_000)


if __name__ == "__main__":
    unittest.main()
