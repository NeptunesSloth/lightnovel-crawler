"""A film or an episode made smaller while it is watched (see services/small_video).

Asked for by the player itself, which cannot send a header: the token is in the
address, as for the library's own files.
"""

from pathlib import Path
import subprocess
from typing import Dict
from urllib.parse import quote

from fastapi import APIRouter, Query, Security
from fastapi.responses import Response

from ...context import ctx
from ...dao import User
from ...exceptions import ServerError, ServerErrors
from ...services import intro, small_video
from ...services.crawler import video_file
from ..security import ensure_user

router = APIRouter()


def _video(novel_id: str, serial: int, token: str) -> Path:
    if not token:
        raise ServerErrors.unauthorized
    user = ctx.users.verify_token(token, [])
    if not user.is_active:
        raise ServerErrors.inactive_user
    if not novel_id.replace("-", "").isalnum():
        raise ServerError(404, "No such title")
    video = ctx.files.resolve(video_file(novel_id, serial))
    if not video.is_file():
        raise ServerError(404, "That episode's video is not in the library")
    return video


@router.get("/{novel_id}/{serial}/index.m3u8", summary="The smaller video's list of pieces")
def small_playlist(novel_id: str, serial: int, token: str = Query(default="")) -> Response:
    video = _video(novel_id, serial, token)
    try:
        text = small_video.playlist(video, f"piece/{{n}}.ts?token={quote(token)}")
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:  # a timeout too
        raise ServerError(500, str(error)) from error
    return Response(text, media_type="application/vnd.apple.mpegurl")


@router.get("/{novel_id}/{serial}/piece/{number}.ts", summary="One piece of the smaller video")
def small_piece(
    novel_id: str, serial: int, number: int, token: str = Query(default="")
) -> Response:
    video = _video(novel_id, serial, token)
    try:
        data = small_video.piece(video, number)
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:  # a timeout too
        raise ServerError(500, str(error)) from error
    return Response(
        data, media_type="video/mp2t", headers={"Cache-Control": "private, max-age=3600"}
    )


@router.get("/{novel_id}/{serial}/intro", summary="Where the episode's intro is, to skip it")
def episode_intro(
    novel_id: str, serial: int, user: User = Security(ensure_user)
) -> Dict[str, float]:
    if not novel_id.replace("-", "").isalnum():
        raise ServerError(404, "No such title")
    folder = ctx.files.resolve(video_file(novel_id, serial)).parent
    videos = {
        int(file.stem): file
        for file in (folder.glob("*.mp4") if folder.is_dir() else [])
        if file.stem.isdigit()
    }
    found = intro.find(folder.parent, videos, serial)
    return {"start": found[0], "end": found[1]} if found else {}
