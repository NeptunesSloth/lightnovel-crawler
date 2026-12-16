import ipaddress
from typing import Optional

from fastapi import Request, Security
from fastapi.security import (
    HTTPAuthorizationCredentials,
    HTTPBasic,
    HTTPBasicCredentials,
    HTTPBearer,
    SecurityScopes,
)

from ..context import ctx
from ..dao.user import User, UserRole
from ..exceptions import ServerErrors
from .models import LoginRequest

basic_auth = HTTPBasic(auto_error=False)
bearer_auth = HTTPBearer(auto_error=False)

DEFAULT_PASSWORD = "admin"


def needs_first_password(client_host: Optional[str]) -> bool:
    """The admin still has the password every install starts with, and the request
    is from another machine: there it opens nothing until one is chosen at /set-password."""
    if ctx.config.app.admin_password != DEFAULT_PASSWORD:
        return False
    try:
        return not ipaddress.ip_address(client_host or "").is_loopback
    except ValueError:
        return True


def refuse_default_admin(user: User, request: Request) -> None:
    if user.email == ctx.config.app.admin_email and needs_first_password(
        request.client.host if request.client else None
    ):
        raise ServerErrors.first_password


def ensure_user(
    request: Request,
    security_scopes: SecurityScopes,
    basic: Optional[HTTPBasicCredentials] = Security(basic_auth),
    bearer: Optional[HTTPAuthorizationCredentials] = Security(bearer_auth),
) -> User:
    if basic:
        login = LoginRequest(
            email=basic.username,
            password=basic.password,
        )
        user = ctx.users.verify(login)
    elif bearer:
        required_scopes = security_scopes.scopes
        user = ctx.users.verify_token(bearer.credentials, required_scopes)
    else:
        raise ServerErrors.unauthorized
    if not user.is_active:
        raise ServerErrors.inactive_user
    refuse_default_admin(user, request)
    return user


def ensure_admin(
    user: User = Security(ensure_user, scopes=[UserRole.ADMIN]),
) -> User:
    if user.role != UserRole.ADMIN:
        raise ServerErrors.forbidden
    return user


def ensure_local(
    user: User = Security(ensure_user, scopes=[UserRole.LOCAL]),
) -> User:
    # LOCAL scope is granted during token creation for local requests, but the
    # underlying user must have ADMIN role to access local-only endpoints.
    if user.role != UserRole.ADMIN:
        raise ServerErrors.forbidden
    return user
