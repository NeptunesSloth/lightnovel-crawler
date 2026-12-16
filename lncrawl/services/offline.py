"""Offline mode: one switch that stops every call to the internet.

With no connection each outside call (posters, sources, updates) would wait
until it times out. While the switch is on, looking up any name that is not on
this computer or its own network fails at once instead, in this process and in
the job workers. The switch is a marker file in the data folder, so every
process sees it without a restart.
"""

import ipaddress
from pathlib import Path
import socket
from typing import Any, Callable, Optional

MARKER = "offline-mode"
MESSAGE = "Offline mode is on: nothing is fetched from the internet"

_lookup: Optional[Callable[..., Any]] = None


def _marker() -> Path:
    from ..context import ctx

    return Path(ctx.config.app.app_dir) / MARKER


def is_on() -> bool:
    try:
        return _marker().exists()
    except Exception:
        return False


def turn(on: bool) -> None:
    marker = _marker()
    if on:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("on", encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)


def is_local(host: Any) -> bool:
    """This computer or the network it is on: never the internet."""
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    name = str(host).strip("[]").lower().rstrip(".")
    if name in ("", "localhost") or name.endswith((".localhost", ".local", ".lan")):
        return True
    if name == socket.gethostname().lower():
        return True
    try:
        ip = ipaddress.ip_address(name.split("%")[0])
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified


def _guarded(host: Any, *args: Any, **kwargs: Any) -> Any:
    assert _lookup is not None
    if not is_local(host) and is_on():
        raise socket.gaierror(socket.EAI_NONAME, MESSAGE)
    return _lookup(host, *args, **kwargs)


def guard() -> None:
    """Route name look-ups through the switch (once per process)."""
    global _lookup
    if _lookup is None:
        _lookup = socket.getaddrinfo
        socket.getaddrinfo = _guarded  # type: ignore[assignment]
