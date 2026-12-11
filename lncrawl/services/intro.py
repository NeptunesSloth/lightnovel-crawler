"""Where a show's intro is, so the player can offer to skip it.

An intro is the same song at the start of every episode. Two neighbouring
episodes are heard (their first minutes, as loudness in quarter-second steps)
and the longest stretch where both rise and fall together is the intro. Found
once per episode and kept in ``novels/<id>/intros.json``.

Pure Python: the app's Python (3.13+) has no ``audioop`` and no numpy.
"""

from array import array
import json
import logging
import math
from pathlib import Path
import subprocess
import sys
import threading
from typing import Dict, List, Optional, Tuple

from .hls import ffmpeg

logger = logging.getLogger(__name__)

HEARD = 300  # seconds of each episode listened to
STEP = 0.25  # seconds per loudness step
RATE = 4000  # samples a second: plenty for loudness
SHORTEST = 20.0  # seconds: shorter alike stretches are chance, not an intro
LONGEST = 150.0
MISSES = 0.12  # share of steps in an intro that may disagree (noise, a sound effect)
QUIET = 2.0  # log loudness under which a step is silence (silence is alike everywhere)
FILE = "intros.json"

_lock = threading.Lock()
Intro = Optional[Tuple[float, float]]


def loudness(video: Path) -> List[float]:
    """Log loudness of the start of ``video``, a value a step."""
    tool = ffmpeg()
    if not tool:
        raise RuntimeError("ffmpeg is not available to find the intro")
    command = [tool, "-v", "error", "-t", str(HEARD), "-i", str(video), "-vn", "-sn", "-dn"]
    command += ["-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"]
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.decode(errors="replace")[-300:] or "ffmpeg failed")
    samples = array("h")
    samples.frombytes(done.stdout[: len(done.stdout) // 2 * 2])
    if sys.byteorder != "little":
        samples.byteswap()
    size = int(RATE * STEP)
    out: List[float] = []
    for start in range(0, len(samples) - size + 1, size):
        frame = samples[start : start + size]
        out.append(math.log1p(math.sqrt(sum(x * x for x in frame) / size)))
    return out


def _shape(levels: List[float]) -> List[int]:
    """Each step as rising (1), falling (-1) or silent (0): the same at any volume."""
    shape = [0]
    for before, now in zip(levels, levels[1:]):
        shape.append(0 if now < QUIET or before < QUIET else (1 if now >= before else -1))
    return shape


def match(first: List[float], second: List[float]) -> Optional[Tuple[float, float, float]]:
    """The longest stretch alike in both: (its start in the first, in the second, its length)."""
    a, b = _shape(first), _shape(second)
    shortest, longest = int(SHORTEST / STEP), int(LONGEST / STEP)
    best: Tuple[int, int, int] = (0, 0, 0)  # length, start in a, start in b
    for shift in range(-len(b) + 1, len(a)):
        # a[i] is heard beside b[i - shift]
        lo, hi = max(0, shift), min(len(a), len(b) + shift)
        start, misses = lo, 0
        for i in range(lo, hi):
            if not (a[i] and a[i] == b[i - shift]):
                misses += 1
            # keep the stretch to at most MISSES disagreeing steps
            while misses > MISSES * (i - start + 1) and start <= i:
                if not (a[start] and a[start] == b[start - shift]):
                    misses -= 1
                start += 1
            if i - start + 1 > best[0]:
                best = (i - start + 1, start, start - shift)
    length, in_a, in_b = best
    shift = in_a - in_b

    def alike(i: int) -> bool:
        return bool(a[i]) and a[i] == b[i - shift]

    # the misses allowed let a stretch run on into what follows: trim each end
    # back to where the last steps agree closely again
    edge = 12
    while (
        length > edge and sum(not alike(i) for i in range(in_a + length - edge, in_a + length)) > 1
    ):
        length -= 1
    while length > edge and sum(not alike(i) for i in range(in_a, in_a + edge)) > 1:
        in_a, in_b, length = in_a + 1, in_b + 1, length - 1
    if length < shortest:
        return None
    length = min(length, longest)
    return in_a * STEP, in_b * STEP, length * STEP


def _kept(folder: Path) -> Dict[str, Optional[List[float]]]:
    try:
        found = json.loads((folder / FILE).read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def find(folder: Path, videos: Dict[int, Path], serial: int) -> Intro:
    """The intro of episode ``serial`` of the show in ``folder``, or None.

    ``videos`` are the show's episodes by number. Heard beside the next one (or
    the one before, for the last).
    """
    with _lock:
        kept = _kept(folder)
    found = kept.get(str(serial), False)
    if found is None:
        return None  # heard before: no intro
    if isinstance(found, list) and len(found) == 2:
        try:
            return float(found[0]), float(found[1])
        except (TypeError, ValueError):
            pass  # spoilt by hand: heard again
    numbers = sorted(videos)
    if serial not in videos or len(numbers) < 2:
        return None
    at = numbers.index(serial)
    other = numbers[at + 1] if at + 1 < len(numbers) else numbers[at - 1]
    try:
        alike = match(loudness(videos[serial]), loudness(videos[other]))
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        logger.info(f"The intro of episode {serial} could not be found: {error}")
        return None
    intro: Intro = (alike[0], alike[0] + alike[2]) if alike else None
    with _lock:
        kept = _kept(folder)
        kept[str(serial)] = list(intro) if intro else None
        if alike:  # the other episode's intro is known too
            kept[str(other)] = [alike[1], alike[1] + alike[2]]
        (folder / FILE).write_text(json.dumps(kept), encoding="utf-8")
    return intro
