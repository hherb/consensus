"""High-level authentication operations used by the web server."""

import asyncio
import logging
import sqlite3
from typing import Optional

from .constants import (
    CONFIRMATION_TTL_HOURS,
    MIN_PASSWORD_LENGTH,
    SIGN_IN_DEADLINE_SECONDS,
)
from .database import AuthDatabase
from .mailer import MailError, MailSettings, is_mailable, send_mail
from .models import User
from .oauth import _coerce_verified, exchange_oauth_code
from .passwords import burn_password_check, needs_rehash, verify_password

logger = logging.getLogger(__name__)


_CONFIRM_SUBJECT = "Confirm your Consensus registration"
_CONFIRM_BODY = """\
Someone, probably you, asked to create a Consensus account for this address.
Open this link to choose a password and finish:

{link}

The link works for {hours} hours. If you did not ask for this, ignore this
mail: no account is created unless the link is used.
"""
_TAKEN_ERROR = "This address already has an account. Please sign in."
_TAKEN_SUBJECT = "You already have a Consensus account"
_TAKEN_BODY = """\
Someone, probably you, asked to create a Consensus account for this address,
but it already has one. Sign in the way you did before:

{base_url}/

If you did not ask for this, ignore this mail: nothing has changed.
"""


class RegistrationLimitError(ValueError):
    """An address was sent too many confirmation mails recently."""


def _check_password(password: str) -> None:
    """Raise ValueError unless *password* is long enough to register with."""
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
    them, :meth:`register` creates the account at once (#139).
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
            RegistrationLimitError: It had too many mails recently.
            MailError: The mail could not be sent.
        """
        assert self.mail is not None  # the route checks
        email = email.strip().lower()
        if not is_mailable(email):
            raise ValueError("Valid email address required")
        link_token = self.db.create_pending_registration(email)
        if link_token is None:
            raise RegistrationLimitError(
                "Too many registration emails for this address. "
                "Please check your inbox, or try again later.")
        base_url = self.mail.base_url
        if self.db.get_user_by_email(email):
            subject = _TAKEN_SUBJECT
            body = _TAKEN_BODY.format(base_url=base_url)
        else:
            subject = _CONFIRM_SUBJECT
            # In the fragment, which no server or proxy log ever sees.
            body = _CONFIRM_BODY.format(
                link=f"{base_url}/#confirm={link_token}",
                hours=CONFIRMATION_TTL_HOURS)
        try:
            await send_mail(self.mail, email, subject, body)
        except MailError as exc:
            # A mail that may still arrive keeps its link and counts, or a
            # slow mail server would switch the limit off.
            if not exc.maybe_sent:
                try:
                    self.db.delete_pending_registration(link_token)
                except sqlite3.Error:
                    logger.exception("Could not drop the link of a mail "
                                     "that was not sent")
            raise

    def pending_email(self, link_token: str) -> str:
        """The address a mailed link confirms.

        Raises ValueError if the link is unknown or expired, or the address
        has an account by now, such as after the link was used.
        """
        email = self.db.pending_registration_email(link_token)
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
