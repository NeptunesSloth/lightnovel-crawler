"""Choosing the admin's password, the first time the app is opened from another machine.

Every install starts with the same sign-in (``admin`` / ``admin``). On the
computer the app runs on that harms nothing, but from anywhere else it would
let anyone on the network in. So from another machine that password opens
nothing: the app sends the visitor here to choose one, once. After that this
page is gone and the new password is the sign-in everywhere.
"""

from typing import Any, Dict

from fastapi import APIRouter, Body, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from ..context import ctx
from ..exceptions import ServerError
from .security import DEFAULT_PASSWORD

router = APIRouter(include_in_schema=False)

_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Sunken Library · Choose a password</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; padding: 24px 16px; background: #0f1115; color: #e6e6e6;
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; line-height: 1.5; }
  main { max-width: 420px; margin: 8vh auto 0; }
  h1 { font-size: 22px; margin: 0 0 8px; }
  p { color: #aab2c0; margin: 0 0 16px; }
  label { display: block; margin: 12px 0 4px; font-weight: 600; }
  input { width: 100%; box-sizing: border-box; padding: 10px 12px; font-size: 16px;
    border-radius: 8px; border: 1px solid #3a4150; background: #171a21; color: inherit; }
  button { margin-top: 18px; width: 100%; padding: 11px; font-size: 16px; font-weight: 600;
    border: 0; border-radius: 8px; background: #3b82f6; color: #fff; cursor: pointer; }
  button:disabled { opacity: .6; cursor: default; }
  #error { color: #ff8a8a; margin-top: 12px; min-height: 1.5em; }
</style>
</head>
<body>
<main>
  <h1>Choose a password</h1>
  <p>This library still has the password it was installed with. Choose your own before it is
    opened from another device. You will sign in as <strong>__EMAIL__</strong> with it.</p>
  <form id="form">
    <label for="password">New password (8 or more characters)</label>
    <input id="password" type="password" autocomplete="new-password" minlength="8" maxlength="256" required />
    <label for="again">The same password again</label>
    <input id="again" type="password" autocomplete="new-password" minlength="8" maxlength="256" required />
    <button id="save" type="submit">Save and sign in</button>
    <div id="error" role="alert"></div>
  </form>
</main>
<script>
document.getElementById("form").addEventListener("submit", function (event) {
  event.preventDefault();
  var error = document.getElementById("error");
  var password = document.getElementById("password").value;
  if (password !== document.getElementById("again").value) {
    error.textContent = "The two passwords are not the same.";
    return;
  }
  var save = document.getElementById("save");
  save.disabled = true;
  error.textContent = "";
  fetch("/set-password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: password })
  }).then(function (res) {
    if (res.ok) { location.href = "/"; return; }
    return res.json().then(function (body) { throw new Error(body.error || "HTTP " + res.status); });
  }).catch(function (e) {
    error.textContent = e.message;
    save.disabled = false;
  });
});
</script>
</body>
</html>
"""


# one the sign-in cannot take (over 4096) was saved all the same, and no start got past it
MAX_PASSWORD = 256


def set_admin_password(ctx: Any, password: str) -> None:
    """Make this the admin's password, or leave it as it was if it cannot be used."""
    before = ctx.config.app.admin_password
    ctx.config.app.admin_password = password
    try:
        ctx.users.setup_admin()  # the admin's sign-in follows the new password
    except Exception:
        ctx.config.app.admin_password = before
        raise


def _chosen() -> bool:
    return ctx.config.app.admin_password != DEFAULT_PASSWORD


@router.get("/set-password")
def page() -> Response:
    if _chosen():
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(_PAGE.replace("__EMAIL__", ctx.config.app.admin_email))


@router.post("/set-password")
def choose(request: Request, password: str = Body(embed=True)) -> Dict[str, bool]:
    # No sign-in: whoever gets here first chooses, as whoever got to the sign-in
    # page first could before. Once chosen it can only be changed signed in.
    if _chosen():
        raise ServerError(409, "A password has been chosen already. Sign in with it")
    if not 8 <= len(password) <= MAX_PASSWORD or password == DEFAULT_PASSWORD:
        raise ServerError(422, f"Choose a password of 8 to {MAX_PASSWORD} characters")
    set_admin_password(ctx, password)
    return {"ok": True}
