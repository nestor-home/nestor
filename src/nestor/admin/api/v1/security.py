"""Who calls the API, and whether they may.

A browser signs in with an account: its session cookie is HttpOnly and SameSite=Strict, and every
unsafe request also carries the session's CSRF token (given by `GET /api/v1/me`) in `X-CSRF-Token`.
The local command line uses the bearer token of `admin.token` instead, on the routes that accept it
(satellite pairing); it never needs a CSRF token since a browser cannot send it. Unsafe requests with
a body must be JSON: an HTML form from another site can send neither JSON nor custom headers.
"""

import hmac
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Request

from nestor.admin.api.v1.errors import ApiError
from nestor.admin.api.v1.language import accepted, account_locale
from nestor.admin.auth import Session
from nestor.admin.presentation import Phrasebook
from nestor.admin.state import state
from nestor.core import PersonId
from nestor.core.i18n import Locale
from nestor.modules.accounts import Account, Principal, Scope

UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER = "X-CSRF-Token"
LOCAL = Principal(scopes=frozenset({Scope.SATELLITES_MANAGE, Scope.CONFIG_MANAGE}))  # the command line here


@dataclass(frozen=True, slots=True)
class Caller:
    principal: Principal
    phrasebook: Phrasebook  # what the caller reads, in their language
    account: Account | None = None  # None for the command line
    session: Session | None = None

    @property
    def locale(self) -> Locale:
        return self.phrasebook.locale

    @property
    def person(self) -> PersonId | None:
        return self.principal.person

    @property
    def account_id(self) -> str | None:
        return self.principal.account_id


# Bodies the API takes: none a form of another site can send without the browser asking first (CORS preflight).
BODIES = frozenset({"application/json", "audio/wav", "application/octet-stream"})


async def json_only(request: Request) -> None:
    """Applied to the whole API: an unsafe request with a body must declare it as JSON (or a WAV recording, or a
    file sent as it is)."""
    if request.method not in UNSAFE:
        return
    has_body = request.headers.get("content-length", "0") != "0" or "transfer-encoding" in request.headers
    media = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if has_body and media not in BODIES:
        raise ApiError(415, "unsupported_media_type")


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".casefold()


async def same_origin(request: Request) -> None:
    """For the calls made before any session exists (signing in, opening an invitation): they must come
    from the admin's own pages: `Origin`, else `Referer`, names the admin's address. Browsers send
    `Origin` on every POST; a page of another site cannot forge it."""
    expected = _origin(state(request).base_url(request))
    origin = request.headers.get("origin")
    referer = request.headers.get("referer")
    seen = origin if origin is not None else referer
    if seen is None or _origin(seen) != expected:
        raise ApiError(403, "cross_origin")


async def signed_in(request: Request) -> Caller:
    admin = state(request)
    session = admin.cookie.read(request)
    account = admin.accounts.accounts.get(session.account_id or "") if session else None
    if session is None or account is None or account.disabled:
        raise ApiError(401, "unauthenticated")
    if request.method in UNSAFE:
        given = request.headers.get(CSRF_HEADER, "")
        if not hmac.compare_digest(given.encode(), session.csrf.encode()):
            raise ApiError(403, "csrf_failed")
    await admin.accounts.touch(account.id)
    phrasebook = Phrasebook(admin.nestor.localizer, account_locale(admin, account))
    return Caller(account.principal(), phrasebook, account, session)


async def signed_in_or_local(request: Request) -> Caller:
    authorization = request.headers.get("authorization")
    if authorization is None:
        return await signed_in(request)
    admin = state(request)
    expected = admin.api_token
    scheme, _, given = authorization.partition(" ")
    if expected is None or scheme.lower() != "bearer" or not hmac.compare_digest(given.strip(), expected):
        raise ApiError(401, "bad_token", headers={"WWW-Authenticate": "Bearer"})
    locale = accepted(admin, request.headers.get("accept-language", ""))
    return Caller(LOCAL, Phrasebook(admin.nestor.localizer, locale))


def allowed(*scopes: Scope, local: bool = False) -> Callable[[Request], Awaitable[Caller]]:
    """A dependency: the caller, when they hold any of `scopes` (the route then narrows to what they reach)."""

    async def caller(request: Request) -> Caller:
        found = await (signed_in_or_local if local else signed_in)(request)
        if not any(found.principal.can(scope) for scope in scopes):
            raise ApiError(403, "forbidden")
        return found

    return caller
