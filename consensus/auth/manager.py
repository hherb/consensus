"""High-level authentication operations used by the web server."""

import asyncio
import logging
import sqlite3
from typing import Callable, Optional

from .constants import (
    CONFIRMATION_TTL_HOURS,
    MIN_PASSWORD_LENGTH,
    PASSWORD_RESET_TTL_MINUTES,
    PASSWORD_RESETS,
    PENDING_REGISTRATIONS,
    SIGN_IN_DEADLINE_SECONDS,
)
from .database import AuthDatabase
from .mailer import MailError, MailSettings, is_mailable, send_mail
from .models import User
from .oauth import _coerce_verified, exchange_oauth_code
from .passwords import burn_password_check, needs_rehash, verify_password

logger = logging.getLogger(__name__)


_CONFIRM_SUBJECT = "Confirm your Consensus registration"
_CONFIRM_BODY = f"""\
Someone, probably you, asked to create a Consensus account for this address.
Open this link to choose a password and finish:

{{link}}

The link works for {CONFIRMATION_TTL_HOURS} hours. If you did not ask for this, ignore this
mail: no account is created unless the link is used.
"""
_TAKEN_ERROR = "This address already has an account. Please sign in."
_TAKEN_SUBJECT = "You already have a Consensus account"
_TAKEN_BODY = """\
Someone, probably you, asked to create a Consensus account for this address,
but it already has one. Sign in the way you did before:

{base_url}/

If you forgot your password, choose "Forgot your password?" on that page.
If you did not ask for this, ignore this mail: nothing has changed.
"""
_RESET_SUBJECT = "Reset your Consensus password"
_RESET_BODY = f"""\
Someone, probably you, asked to reset the password of the Consensus account
with this address. Open this link to choose a new one:

{{link}}

The link works once, within {PASSWORD_RESET_TTL_MINUTES} minutes. Using it signs you out everywhere
else. If you did not ask for this, ignore this mail: nothing has changed.
"""
_RESET_LINK_ERROR = ("This link is invalid, has expired or was already used. "
                     "If you just chose a new password, sign in with it. "
                     "Otherwise, please ask for a new link.")
_NO_ACCOUNT_SUBJECT = "No Consensus account to reset"
_NO_ACCOUNT_BODY = """\
Someone, probably you, asked to reset the password of a Consensus account
with this address, but it has no active account. Perhaps you signed up with
another address:

{base_url}/

If you did not ask for this, ignore this mail: nothing has changed.
"""
#: What the frontend tells the links apart by (``static/auth.js``).
_LINK_FRAGMENTS = {PENDING_REGISTRATIONS: "confirm", PASSWORD_RESETS: "reset"}


class MailLimitError(ValueError):
    """An address was sent too many mails recently."""


def _check_password(password: str) -> None:
    """Raise ValueError unless *password* is long enough for an account."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH}"
                         " characters")


def _lookup_failed_message(provider: str) -> str:
    """User-facing message for a provider whose email lookup failed."""
    return (f"Could not confirm your email with {provider} right now.  "
            "Please try again in a moment.")


class AuthManager:
    """High-level authentication operations.

    Used by the web server to handle login, registration, OAuth callbacks,
    and session validation.

    With *mail* settings, a registration goes through
    :meth:`request_registration` and :meth:`confirm_registration`; without
    them, :meth:`register` creates the account at once (#139). A password
    reset needs mail: :meth:`request_password_reset`, :meth:`reset_password`.
    """

    def __init__(self, db: AuthDatabase,
                 mail: Optional[MailSettings] = None) -> None:
        self.db = db
        self.mail = mail

    def register(self, email: str, password: str,
                 display_name: str = "") -> tuple[User, str]:
        """Register a new user with email/password.

        Returns (user, token) tuple.
        Raises ValueError if the email is invalid or taken, or the password
        is too short.
        """
        email = email.strip().lower()
        if not email or "@" not in email:
            raise ValueError("Valid email address required")
        _check_password(password)

        user = self.db.create_user(
            email=email, display_name=display_name, password=password,
        )
        token = self.db.create_token(user.id)
        return user, token

    async def request_registration(self, email: str) -> None:
        """Mail *email* a link to finish registering, or a notice (#139).

        A new and a taken address get the same reply, one mail each and the
        same limit, so only the owner of the inbox learns which it is.

        Raises:
            ValueError: The address is invalid.
            MailLimitError: It had too many mails recently.
            MailError: The mail could not be sent.
        """
        email = email.strip().lower()
        await self._mail_link(
            PENDING_REGISTRATIONS, email,
            link_mail=(_CONFIRM_SUBJECT, _CONFIRM_BODY),
            notice=(_TAKEN_SUBJECT, _TAKEN_BODY),
            wants_link=lambda user: user is None)

    async def request_password_reset(self, email: str) -> None:
        """Mail *email* a link to choose a new password, or a notice.

        An address without an active account gets the notice; the rest is as
        in :meth:`request_registration`, errors included.
        """
        email = email.strip().lower()
        await self._mail_link(
            PASSWORD_RESETS, email,
            link_mail=(_RESET_SUBJECT, _RESET_BODY),
            notice=(_NO_ACCOUNT_SUBJECT, _NO_ACCOUNT_BODY),
            wants_link=lambda user: user is not None and user.is_active)

    async def _mail_link(self, table: str, email: str,
                         link_mail: tuple[str, str], notice: tuple[str, str],
                         wants_link: Callable[[Optional[User]], bool]) -> None:
        """Mail *email* a link kept in *table*, or a notice without one.

        Both cost the same work, so the reply does not tell which was sent.

        Args:
            table: ``PENDING_REGISTRATIONS`` or ``PASSWORD_RESETS``.
            email: The normalised address.
            link_mail: Subject and body of the mail with the link.
            notice: Subject and body of the mail without one.
            wants_link: Whether the address's account, if any, gets the link.
        """
        assert self.mail is not None  # the route checks
        if not is_mailable(email):
            raise ValueError("Valid email address required")
        link_token = self.db.create_mail_link(table, email)
        if link_token is None:
            raise MailLimitError(
                "Too many emails for this address. "
                "Please check your inbox, or try again later.")
        subject, body = (link_mail if wants_link(
            self.db.get_user_by_email(email)) else notice)
        base_url = self.mail.base_url
        try:
            await send_mail(self.mail, email, subject, body.format(
                base_url=base_url,
                # In the fragment, which no server or proxy log ever sees.
                link=f"{base_url}/#{_LINK_FRAGMENTS[table]}={link_token}"))
        except MailError as exc:
            # A mail that may still arrive keeps its link and counts, or a
            # slow mail server would switch the limit off.
            if not exc.maybe_sent:
                try:
                    self.db.delete_mail_link(table, link_token)
                except sqlite3.Error:
                    logger.exception("Could not drop the link of a mail "
                                     "that was not sent")
            raise

    def pending_email(self, link_token: str) -> str:
        """The address a mailed link confirms.

        Raises ValueError if the link is unknown or expired, or the address
        has an account by now, such as after the link was used.
        """
        email = self.db.mail_link_email(PENDING_REGISTRATIONS, link_token)
        if not email:
            raise ValueError("This confirmation link is invalid or has "
                             "expired. Please register again.")
        if self.db.get_user_by_email(email):
            raise ValueError(_TAKEN_ERROR)
        return email

    def confirm_registration(self, link_token: str, password: str,
                             display_name: str = "") -> tuple[User, str]:
        """Create the account a mailed link confirms.

        The password is chosen here, not when the mail is requested: whoever
        requested it may not own the address, and the owner opening the link
        must not activate a stranger's password.

        Returns (user, token) tuple.
        Raises ValueError if the password is too short, the link is unknown
        or expired, or the address got an account meanwhile.
        """
        _check_password(password)
        email = self.pending_email(link_token)
        try:
            user = self.db.create_user(
                email=email, display_name=display_name, password=password,
            )
        except ValueError:  # the address was taken since the check
            raise ValueError(_TAKEN_ERROR) from None
        return user, self.db.create_token(user.id)

    def reset_email(self, link_token: str) -> str:
        """The address a mailed reset link is for.

        Raises ValueError if the link is unknown, expired or used, or the
        account is disabled.
        """
        email = self.db.mail_link_email(PASSWORD_RESETS, link_token)
        user = self.db.get_user_by_email(email) if email else None
        if not user or not user.is_active:
            raise ValueError(_RESET_LINK_ERROR)
        return user.email

    def reset_password(self, link_token: str,
                       password: str) -> tuple[User, str]:
        """Set a new password through a mailed link and sign in.

        Ends every other session: whoever knew the old password may hold
        one. OAuth identities stay linked.

        Returns (user, token) tuple.
        Raises ValueError if the password is too short or
        :meth:`reset_email` refuses the link.
        """
        _check_password(password)
        self.reset_email(link_token)  # before the cost of a hash
        done = self.db.reset_password(link_token, password)
        if done is None:  # used, expired or disabled since the check
            raise ValueError(_RESET_LINK_ERROR)
        return done

    def login(self, email: str, password: str) -> tuple[User, str]:
        """Authenticate with email/password.

        Returns (user, token) tuple.
        Raises ValueError on invalid credentials. An unknown or
        password-less email costs one current-cost PBKDF2, as a wrong
        password on an up-to-date hash does, so timing does not reveal
        which emails have a password (#131). A hash below the current cost
        is re-hashed after a successful login of an active user (#127).
        """
        email = email.strip().lower()
        user = self.db.get_user_by_email(email)
        if not user or not user.password_hash:
            burn_password_check(password)  # cost of a wrong password
            raise ValueError("Invalid email or password")
        if not verify_password(password, user.password_hash):
            raise ValueError("Invalid email or password")
        if not user.is_active:
            raise ValueError("Account is disabled")
        # Conditional on the hash just verified: a lock-out or disable
        # during the verify (which runs off the loop, #141) wins.
        token = self.db.create_token(user.id,
                                     password_hash=user.password_hash)
        self.db.update_last_login(user.id)
        if needs_rehash(user.password_hash):
            self._rehash(user, password)
        return user, token

    def _rehash(self, user: User, password: str) -> None:
        """Upgrade *user*'s hash to the current cost; never fails a login.

        Compare-and-swap on the hash just verified, so a concurrent
        lock-out or password change wins. A failed write is logged and
        retried at the next login.
        """
        try:
            self.db.change_password(user.id, password,
                                    expected=user.password_hash)
        except sqlite3.Error:
            logger.exception("Password rehash failed for user %s; "
                             "will retry at the next login", user.id)

    def logout(self, token: str) -> None:
        """Revoke a single auth token."""
        self.db.revoke_token(token)

    def get_current_user(self, token: str) -> Optional[User]:
        """Validate a token and return the user, or None."""
        if not token:
            return None
        return self.db.validate_token(token)

    async def oauth_callback(self, provider: str, code: str,
                              redirect_uri: str) -> tuple[User, str]:
        """Handle OAuth callback: exchange code, find-or-create user.

        Returns (user, token) tuple.
        Raises ValueError on failure, including a provider exchange that
        overruns ``SIGN_IN_DEADLINE_SECONDS`` (#130).
        """
        try:
            async with asyncio.timeout(SIGN_IN_DEADLINE_SECONDS):
                userinfo = await exchange_oauth_code(provider, code,
                                                     redirect_uri)
        except TimeoutError:
            logger.warning("Sign-in with %s gave up after %s s",
                           provider, SIGN_IN_DEADLINE_SECONDS)
            raise ValueError(f"{provider} did not answer in time.  "
                             "Please try again.") from None
        # Without an id, the identity lookup would match any other account
        # stored with an empty id.
        if (not userinfo or not userinfo.get("email")
                or not userinfo.get("oauth_id")):
            if userinfo:
                logger.warning("OAuth %s returned no email or user id",
                               provider)
                if userinfo.get("email_lookup_failed"):
                    raise ValueError(_lookup_failed_message(provider))
            raise ValueError(f"Could not retrieve user info from {provider}")

        email = userinfo["email"].strip().lower()
        oauth_id = userinfo.get("oauth_id", "")

        # Try to find existing user by OAuth identity
        user = self.db.get_user_by_oauth(provider, oauth_id)
        if user:
            self.db.update_last_login(user.id)
            token = self.db.create_token(user.id)
            return user, token

        # Only an email the provider asserts is verified may open or link an
        # account: otherwise whoever holds the provider account could take
        # over an existing one, or squat the address of someone who signs up
        # later (#128).  Checked before the lookup, so the refusal does not
        # tell whether the address has an account.
        if not _coerce_verified(userinfo.get("email_verified")):
            # A failed lookup says nothing about verification.
            if userinfo.get("email_lookup_failed"):
                raise ValueError(_lookup_failed_message(provider))
            raise ValueError(
                f"{provider} did not confirm that {email} is verified.  "
                f"Verify the address with {provider} first, or use another "
                "sign-in method."
            )

        # Try to find existing user by email and link OAuth.
        user = self.db.get_user_by_email(email)
        if user:
            # Registration may not have verified the email, so a password may
            # have been set by someone who does not own it; the provider
            # just proved who does.  Lock that someone out, in the same
            # transaction as the link.
            had_password = bool(user.password_hash)
            self.db.link_oauth(
                user.id, provider, oauth_id,
                avatar_url=userinfo.get("avatar_url", ""),
                lock_out_password=had_password,
            )
            if had_password:
                logger.warning(
                    "OAuth %s verified the email of password account %d; "
                    "cleared its password and revoked its sessions",
                    provider, user.id)
            self.db.update_last_login(user.id)
            token = self.db.create_token(user.id)
            return self.db.get_user_by_id(user.id) or user, token

        # Create new user
        user = self.db.create_user(
            email=email,
            display_name=userinfo.get("name", ""),
            oauth_provider=provider,
            oauth_id=oauth_id,
            avatar_url=userinfo.get("avatar_url", ""),
        )
        token = self.db.create_token(user.id)
        return user, token
