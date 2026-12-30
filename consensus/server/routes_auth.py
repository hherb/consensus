"""``/auth/*``: password sign-in, the profile, and the OAuth flow."""

import asyncio
import html as html_mod
import logging
import os
import secrets
import time
from typing import Awaitable, Callable, TypeVar

from aiohttp import web

from ..auth import (
    AUTH_TOKEN_TTL,
    AuthManager,
    MailError,
    MailLimitError,
    User,
    build_oauth_authorize_url,
    get_available_oauth_providers,
)
from ..error_text import log_pointer
from .constants import (
    AUTH_COOKIE, LOGIN_RATE_LIMIT_MAX, LOGIN_RATE_LIMIT_WINDOW,
    MAIL_RATE_LIMIT_MAX, MAIL_RATE_LIMIT_WINDOW,
)
from .context import (
    CTX_KEY, ServerContext, client_ip, extract_auth_token, prune_stale,
)
from .request_io import non_string_field, read_json_object

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_NO_CONFIRMATION = "Email confirmation not enabled"
_NO_RESET = "Password reset not enabled"


async def _hash_off_loop(request: web.Request, fn: Callable[..., _T],
                         **kwargs: object) -> _T:
    """Run a PBKDF2-bound auth call in a worker thread (#141).

    One hash takes ~0.13 s; on the event loop a burst of logins stalled
    every other request, SSE included. ``password_slots`` bounds how many
    run at once.
    """
    async with request.app[CTX_KEY].password_slots:
        return await asyncio.to_thread(fn, **kwargs)


def _signed_in(ctx: ServerContext, user: User, token: str) -> web.Response:
    """Answer with *user*'s profile and set the auth cookie."""
    resp = web.json_response({"user": user.to_dict()})
    resp.set_cookie(
        AUTH_COOKIE, token,
        max_age=AUTH_TOKEN_TTL, httponly=True,
        samesite="Lax", secure=bool(ctx.allowed_origins),
    )
    return resp


def _may_request_mail(ctx: ServerContext, client: str) -> bool:
    """Count a mail request of *client*; False when it is over the limit."""
    now = time.time()
    window_start = now - MAIL_RATE_LIMIT_WINDOW
    prune_stale(ctx.mail_requests, window_start)
    recent = [t for t in ctx.mail_requests.get(client, []) if t > window_start]
    if len(recent) >= MAIL_RATE_LIMIT_MAX:
        return False
    ctx.mail_requests[client] = recent + [now]
    return True


async def _send_account_mail(request: web.Request,
                             send: Callable[[str], Awaitable[None]],
                             email: str, sent: str) -> web.Response:
    """Mail *email* through *send*; the reply never tells of an account.

    Args:
        request: The request, for the per-client limit.
        send: ``AuthManager.request_registration`` or
            ``request_password_reset``.
        email: The address as typed.
        sent: Key of the 202 body.
    """
    client = client_ip(request)
    if not _may_request_mail(request.app[CTX_KEY], client):
        logger.warning("Refused an account mail: client %s reached %d in "
                       "%d s", client, MAIL_RATE_LIMIT_MAX,
                       MAIL_RATE_LIMIT_WINDOW)
        return web.json_response(
            {"error": "Too many emails requested. Please try again later."},
            status=429)
    try:
        await send(email)
    except MailLimitError as e:
        logger.warning("Refused an account mail: its address reached the "
                       "hourly limit (client %s)", client)
        return web.json_response({"error": str(e)}, status=429)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    except MailError as e:
        # The mailer logged why, but not which kind of mail it was.
        logger.error("The mail behind '%s' failed (client %s)", sent, client)
        return web.json_response({"error": f"{e} ({log_pointer()})."},
                                 status=503)
    return web.json_response({sent: True}, status=202)


async def _mail_route_input(
        request: web.Request, disabled: str, *fields: str
) -> tuple[AuthManager, dict] | web.Response:
    """The manager and JSON body of a route that exists only with mail.

    Returns the 404 (*disabled*) or 400 to answer with instead when mail is
    not configured, or the body or one of its string *fields* is malformed.
    """
    mgr = request.app[CTX_KEY].auth_mgr
    if not mgr or not mgr.mail:
        return web.json_response({"error": disabled}, status=404)
    data = await read_json_object(request)
    if data is None:
        return web.json_response({"error": "Invalid JSON"}, status=400)
    return non_string_field(data, fields) or (mgr, data)


async def handle_auth_register(request: web.Request) -> web.StreamResponse:
    """Register a new user with email/password.

    With mail configured, only the email counts here: the reply is a 202 and
    ``handle_auth_register_confirm`` creates the account (#139).
    """
    ctx = request.app[CTX_KEY]
    if not ctx.auth_mgr:
        return web.json_response(
            {"error": "Authentication not enabled"}, status=404,
        )
    data = await read_json_object(request)
    if data is None:
        return web.json_response({"error": "Invalid JSON"}, status=400)
    bad = non_string_field(data, ("email", "password", "display_name"))
    if bad:
        return bad
    if ctx.auth_mgr.mail:
        return await _send_account_mail(
            request, ctx.auth_mgr.request_registration,
            data.get("email", ""), "confirmation_sent")

    try:
        user, token = await _hash_off_loop(
            request, ctx.auth_mgr.register,
            email=data.get("email", ""),
            password=data.get("password", ""),
            display_name=data.get("display_name", ""),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)

    return _signed_in(ctx, user, token)


async def handle_auth_register_pending(
        request: web.Request) -> web.StreamResponse:
    """Tell which address a mailed link confirms (#202).

    A POST, so that the token stays out of URLs and logs.
    """
    found = await _mail_route_input(request, _NO_CONFIRMATION, "token")
    if isinstance(found, web.Response):
        return found
    mgr, data = found
    try:
        email = mgr.pending_email(data.get("token", ""))
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"email": email})


async def handle_auth_register_confirm(
        request: web.Request) -> web.StreamResponse:
    """Create the account a mailed link confirms, and sign it in (#139)."""
    found = await _mail_route_input(request, _NO_CONFIRMATION, "token",
                                    "password", "display_name")
    if isinstance(found, web.Response):
        return found
    mgr, data = found
    try:
        user, token = await _hash_off_loop(
            request, mgr.confirm_registration,
            link_token=data.get("token", ""),
            password=data.get("password", ""),
            display_name=data.get("display_name", ""),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    return _signed_in(request.app[CTX_KEY], user, token)


async def handle_auth_reset(request: web.Request) -> web.StreamResponse:
    """Mail a password reset link; the same reply for an unknown address."""
    found = await _mail_route_input(request, _NO_RESET, "email")
    if isinstance(found, web.Response):
        return found
    mgr, data = found
    return await _send_account_mail(request, mgr.request_password_reset,
                                    data.get("email", ""), "reset_sent")


async def handle_auth_reset_pending(
        request: web.Request) -> web.StreamResponse:
    """Tell which account a mailed reset link is for."""
    found = await _mail_route_input(request, _NO_RESET, "token")
    if isinstance(found, web.Response):
        return found
    mgr, data = found
    try:
        email = mgr.reset_email(data.get("token", ""))
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"email": email})


async def handle_auth_reset_confirm(
        request: web.Request) -> web.StreamResponse:
    """Set the password a mailed reset link allows, and sign in."""
    found = await _mail_route_input(request, _NO_RESET, "token", "password")
    if isinstance(found, web.Response):
        return found
    mgr, data = found
    try:
        user, token = await _hash_off_loop(
            request, mgr.reset_password,
            link_token=data.get("token", ""),
            password=data.get("password", ""),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    return _signed_in(request.app[CTX_KEY], user, token)


async def handle_auth_login(request: web.Request) -> web.StreamResponse:
    """Authenticate with email/password."""
    ctx = request.app[CTX_KEY]
    if not ctx.auth_mgr:
        return web.json_response(
            {"error": "Authentication not enabled"}, status=404,
        )
    data = await read_json_object(request)
    if data is None:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    bad = non_string_field(data, ("email", "password"))
    if bad:
        return bad
    email = data.get("email", "").strip().lower()

    # Per-email brute-force protection
    now = time.time()
    window_start = now - LOGIN_RATE_LIMIT_WINDOW
    if now - ctx.login_attempts_last_cleanup > LOGIN_RATE_LIMIT_WINDOW:
        prune_stale(ctx.login_attempts, window_start)
        ctx.login_attempts_last_cleanup = now
    if email:
        attempts = ctx.login_attempts.get(email, [])
        attempts = [t for t in attempts if t > window_start]
        ctx.login_attempts[email] = attempts
        if len(attempts) >= LOGIN_RATE_LIMIT_MAX:
            return web.json_response(
                {"error": "Too many login attempts. Please try again later."},
                status=429,
            )
        # Count the attempt before the await below, or a concurrent burst
        # would all pass the check; a success takes it back.
        attempts.append(now)

    try:
        user, token = await _hash_off_loop(
            request, ctx.auth_mgr.login,
            email=email,
            password=data.get("password", ""),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=401)
    if email:
        # Another request may have replaced or pruned the list meanwhile.
        current = ctx.login_attempts.get(email)
        if current and now in current:
            current.remove(now)

    return _signed_in(ctx, user, token)


async def handle_auth_logout(request: web.Request) -> web.StreamResponse:
    """Revoke the current auth token and always clear the auth cookie."""
    ctx = request.app[CTX_KEY]
    if ctx.auth_mgr:
        token = extract_auth_token(request)
        if token:
            try:
                ctx.auth_mgr.logout(token)
            except Exception:
                # The cookie still goes: a 500 here left the browser signed
                # in while the UI showed it signed out.
                logger.exception("Could not revoke the auth token on logout")

    resp = web.json_response({"ok": True})
    resp.del_cookie(AUTH_COOKIE)
    return resp


async def handle_auth_status(request: web.Request) -> web.StreamResponse:
    """Check current auth status. Returns user info if authenticated."""
    ctx = request.app[CTX_KEY]
    if not ctx.auth_mgr:
        # Auth not enabled: report as not required
        return web.json_response({
            "auth_required": False,
            "authenticated": False,
            "user": None,
        })

    token = extract_auth_token(request)
    user = ctx.auth_mgr.get_current_user(token) if token else None
    return web.json_response({
        "auth_required": True,
        "authenticated": user is not None,
        "user": user.to_dict() if user else None,
        "oauth_providers": get_available_oauth_providers(),
        "email_confirmation": ctx.auth_mgr.mail is not None,
    })


async def handle_auth_me(request: web.Request) -> web.StreamResponse:
    """Get current user profile (requires auth)."""
    user = request.get("auth_user")
    if not user:
        return web.json_response({"error": "Not authenticated"}, status=401)
    return web.json_response({"user": user.to_dict()})


async def handle_auth_update_profile(request: web.Request) -> web.StreamResponse:
    """Update the current user's profile."""
    ctx = request.app[CTX_KEY]
    if not ctx.auth_mgr:
        return web.json_response({"error": "Auth not enabled"}, status=404)

    user = request.get("auth_user")
    if not user:
        return web.json_response({"error": "Not authenticated"}, status=401)

    data = await read_json_object(request)
    if data is None:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    bad = non_string_field(data, ("display_name", "avatar_url"))
    if bad:
        return bad
    update_fields = {}
    for field in ("display_name", "avatar_url"):
        if field in data:
            update_fields[field] = data[field]
    if update_fields:
        ctx.auth_mgr.db.update_user(user.id, **update_fields)
    updated = ctx.auth_mgr.db.get_user_by_id(user.id)
    return web.json_response({"user": updated.to_dict() if updated else None})


async def handle_oauth_providers(request: web.Request) -> web.StreamResponse:
    """List available OAuth providers."""
    return web.json_response({
        "providers": get_available_oauth_providers(),
    })


async def handle_oauth_authorize(request: web.Request) -> web.StreamResponse:
    """Initiate OAuth flow — redirect user to provider."""
    ctx = request.app[CTX_KEY]
    if not ctx.auth_mgr:
        return web.json_response({"error": "Auth not enabled"}, status=404)

    provider = request.match_info["provider"]

    # Build redirect URI from CONSENSUS_BASE_URL (required for OAuth)
    # to prevent host header injection attacks.
    base_url = os.environ.get("CONSENSUS_BASE_URL", "").rstrip("/")
    if not base_url:
        base_url = f"{request.scheme}://{request.host}"
        logger.warning(
            "CONSENSUS_BASE_URL not set; falling back to request host "
            "for OAuth redirect. Set CONSENSUS_BASE_URL for production."
        )
    redirect_uri = f"{base_url}/auth/oauth/callback/{provider}"

    state = secrets.token_urlsafe(32)
    url = build_oauth_authorize_url(provider, redirect_uri, state)
    if not url:
        return web.json_response(
            {"error": f"OAuth provider '{provider}' not configured"},
            status=400,
        )

    # Only persist state after confirming provider is valid
    ctx.auth_mgr.db.store_oauth_state(state, provider, redirect_uri)
    raise web.HTTPFound(location=url)


async def handle_oauth_callback(request: web.Request) -> web.StreamResponse:
    """Handle OAuth callback from provider."""
    ctx = request.app[CTX_KEY]
    if not ctx.auth_mgr:
        return web.json_response({"error": "Auth not enabled"}, status=404)

    provider = request.match_info["provider"]

    # Get code and state from query params (GET) or form body (POST, e.g. Apple)
    if request.method == "POST":
        params = await request.post()
    else:
        params = request.query
    code = str(params.get("code", ""))
    state = str(params.get("state", ""))

    if not code or not state:
        error = html_mod.escape(str(params.get("error", "unknown_error")))
        return web.Response(
            status=400,
            content_type="text/html",
            text=f"<html><body><h2>OAuth Error</h2><p>{error}</p>"
                 f"<p><a href='/'>Return to app</a></p></body></html>",
        )

    # Validate state
    state_info = ctx.auth_mgr.db.consume_oauth_state(state)
    if not state_info or state_info["provider"] != provider:
        return web.Response(
            status=400,
            content_type="text/html",
            text="<html><body><h2>Invalid OAuth State</h2>"
                 "<p>The OAuth session has expired. Please try again.</p>"
                 "<p><a href='/'>Return to app</a></p></body></html>",
        )

    redirect_uri = state_info.get("redirect_uri", "")
    try:
        user, token = await ctx.auth_mgr.oauth_callback(
            provider, code, redirect_uri,
        )
    except ValueError as e:
        safe_msg = html_mod.escape(str(e))
        return web.Response(
            status=400,
            content_type="text/html",
            text=f"<html><body><h2>OAuth Error</h2><p>{safe_msg}</p>"
                 f"<p><a href='/'>Return to app</a></p></body></html>",
        )

    # Redirect to app with auth cookie set
    resp = web.HTTPFound(location="/")
    resp.set_cookie(
        AUTH_COOKIE, token,
        max_age=AUTH_TOKEN_TTL, httponly=True,
        samesite="Lax", secure=bool(ctx.allowed_origins),
    )
    return resp
