"""How an anime or a film is laid out in a library ZIP.

A folder of its own under ``VIDEO_DIR``, named after the series, holding its
episodes' videos and subtitles under the names the library keeps them by,
``cover.jpg``, a ``watch.html`` to watch from once extracted, and
``SERIES_FILE``: the series and its episodes, which the import reads it back
from. Kept apart from the code that writes it and the code that reads it, as
each of those imports the other's neighbours.
"""

import re

VIDEO_DIR = "videos"
SERIES_FILE = "series.json"
SERIES_FORMAT = "lncrawl-video-series"

# an episode's video ("000001.mp4") or one of its subtitles ("000001.en.vtt"; yt-dlp
# keeps a site's own code, "000001.en-US.vtt")
RE_VIDEO_FILE = re.compile(r"^\d{6}(\.[a-z-]{1,8})?\.(mp4|vtt)$", re.I)
