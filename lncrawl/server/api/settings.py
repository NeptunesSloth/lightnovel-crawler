import json
import socket
from typing import Any, Dict

from fastapi import APIRouter, Body, Query, Request, Security
from fastapi.responses import Response

from ...context import ctx
from ...dao import NotificationItem, User
from ...dao.user import EXTRA_LOCK
from ...exceptions import ServerError, ServerErrors
from ...server.models import PutNotificationRequest, UpdateRequest
from ...services import nsfw_pin, reader_state
from ..security import ensure_user

# The root router
router = APIRouter()


def _lan_ip() -> str:
    """Best-effort LAN IP of this machine (no packet is actually sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


@router.get("/lan", summary="LAN address of this server (read on your phone)")
def lan_info(request: Request) -> Dict[str, str]:
    port = request.url.port or (443 if request.url.scheme == "https" else 80)
    return {"url": f"http://{_lan_ip()}:{port}/reader"}


@router.get("/lan-qr", summary="QR code (SVG) of the LAN reader address")
def lan_qr(request: Request) -> Response:
    import io

    import qrcode
    import qrcode.image.svg

    url = lan_info(request)["url"]
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=16)
    buf = io.BytesIO()
    img.save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml")


@router.put(
    "/notifications",
    summary="Save user notification settings",
)
def put_notification_settings(
    user: User = Security(ensure_user), body: PutNotificationRequest = Body()
) -> bool:
    request = UpdateRequest(
        extra=dict(
            email_alerts={
                NotificationItem(int(k)): 1 if v else 0
                for k, v in body.email_alerts.items()
                if v and int(k) in list(NotificationItem)
            }
        )
    )
    ctx.users.update(user.id, request)
    return True


@router.get("/auto-update", summary="When this user's daily new-chapter check last ran")
def get_auto_update_status(user: User = Security(ensure_user)) -> Dict[str, Any]:
    with ctx.db.session() as sess:
        current = sess.get(User, user.id)
        extra = (current.extra or {}) if current else {}
    return {
        "last": int(extra.get("autoupdate_last") or 0),
        "queued": int(extra.get("autoupdate_queued") or 0),
    }


@router.get("/reader-state", summary="The Reader's saved state for this user, across devices")
def get_reader_state(
    user: User = Security(ensure_user),
    now: int = Query(default=0, description="The device's own clock, in milliseconds"),
) -> Dict[str, Any]:
    with ctx.db.session() as sess:
        current = sess.get(User, user.id)
        state = dict((current.extra or {}).get("reader_state") or {}) if current else {}
    return reader_state.shifted(state, reader_state.skew(now))


@router.put(
    "/reader-state",
    summary="Merge this device's Reader state into the saved one and return the result",
)
def put_reader_state(
    user: User = Security(ensure_user),
    body: Dict[str, Any] = Body(default={}),
    now: int = Query(default=0, description="The device's own clock, in milliseconds"),
) -> Dict[str, Any]:
    if len(json.dumps(body)) > reader_state.MAX_STATE_BYTES:
        raise ServerErrors.invalid_input.with_extra("Reader state is too large")
    skew = reader_state.skew(now)
    with EXTRA_LOCK, ctx.db.session() as sess:
        current = sess.get(User, user.id)
        if not current:
            raise ServerErrors.unauthorized
        extra = dict(current.extra or {})
        merged = reader_state.merge(
            extra.get("reader_state") or {}, reader_state.shifted(body, -skew)
        )
        extra["reader_state"] = merged
        current.extra = extra
        sess.add(current)
        sess.commit()
    return reader_state.shifted(merged, skew)


def _pin_of(user_id: str) -> Any:
    with ctx.db.session() as sess:
        current = sess.get(User, user_id)
        return (current.extra or {}).get("nsfw_pin") if current else None


def _checked(user: User, pin: str) -> None:
    if not nsfw_pin.check(user.id, _pin_of(user.id), pin):
        wait = nsfw_pin.locked_for(user.id)
        why = f"Too many wrong tries: wait {wait} seconds" if wait else "Wrong PIN"
        raise ServerError(403, why)


@router.get("/nsfw-pin", summary="Whether adult titles are kept behind a PIN")
def get_nsfw_pin(user: User = Security(ensure_user)) -> Dict[str, Any]:
    return {"set": bool(_pin_of(user.id)), "locked_for": nsfw_pin.locked_for(user.id)}


@router.post("/nsfw-pin/check", summary="Check the PIN that shows adult titles")
def check_nsfw_pin(
    user: User = Security(ensure_user), pin: str = Body(embed=True, max_length=32)
) -> bool:
    _checked(user, pin)
    return True


@router.put("/nsfw-pin", summary="Set, change or (with an empty PIN) remove the adult-titles PIN")
def put_nsfw_pin(
    user: User = Security(ensure_user),
    pin: str = Body(embed=True, max_length=32),
    old_pin: str = Body(default="", embed=True, max_length=32),
) -> Dict[str, Any]:
    if _pin_of(user.id):
        _checked(user, old_pin)
    if pin and (len(pin) < 4 or not pin.isdigit()):
        raise ServerError(422, "A PIN is 4 or more digits")
    with EXTRA_LOCK, ctx.db.session() as sess:
        current = sess.get(User, user.id)
        if not current:
            raise ServerErrors.unauthorized
        extra = dict(current.extra or {})
        if pin:
            extra["nsfw_pin"] = nsfw_pin.hashed(pin)
        else:
            extra.pop("nsfw_pin", None)
        current.extra = extra
        sess.add(current)
        sess.commit()
    return {"set": bool(pin)}
