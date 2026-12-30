"""Outgoing account mail: settings from the environment, sending.

Optional (#139): with ``CONSENSUS_SMTP_HOST`` set, a registration is confirmed
through a mailed link, so ``/auth/register`` answers a taken address exactly
as it answers a new one, and a forgotten password can be reset through one.
"""

import asyncio
import contextlib
import logging
import os
import smtplib
import ssl
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Optional

from ..error_text import PublicMessageError
from ..models import ConfigurationError
from .constants import (
    MAIL_CONCURRENCY,
    MAIL_DEADLINE_SECONDS,
    MAIL_MAX_RETRIES,
    MAIL_RETRY_BASE_DELAY,
    MAIL_SENDER_NAME,
    MAIL_TIMEOUT,
    MAX_EMAIL_LENGTH,
    MAX_PORT,
    SMTP_DEFAULT_PORTS,
)

logger = logging.getLogger(__name__)

# A send the deadline gave up on keeps its thread until smtplib returns, so
# only the size of the pool bounds how many are held.
_executor = ThreadPoolExecutor(MAIL_CONCURRENCY, thread_name_prefix="mail")


class MailError(PublicMessageError):
    """A mail was not confirmed as sent; the log says why.

    Attributes:
        maybe_sent: The server may have taken the mail all the same.
    """

    def __init__(self, message: str, maybe_sent: bool = False) -> None:
        super().__init__(message)
        self.maybe_sent = maybe_sent


class _ReplyLostError(smtplib.SMTPException):
    """The connection failed while a mail was being handed over."""


@dataclass(frozen=True)
class MailSettings:
    """Where and how to send mail, and the public URL its links point at.

    Attributes:
        host: SMTP server.
        port: Its port.
        security: ``starttls``, ``ssl`` or ``none`` (``SMTP_DEFAULT_PORTS``).
        sender: Address the mail comes from.
        base_url: ``CONSENSUS_BASE_URL``, without a trailing slash.
        username: SMTP login; empty for a server that needs none.
        password: Its password.
    """

    host: str
    port: int
    security: str
    sender: str
    base_url: str
    username: str = ""
    password: str = field(default="", repr=False)


def is_mailable(address: str) -> bool:
    """Whether *address* is exactly one plain ASCII ``local@domain``.

    A list of addresses, a display name, a comment or a line break fails, so
    a request can only ever mail the one address it names.
    """
    if len(address) > MAX_EMAIL_LENGTH or not address.isascii():
        return False
    # Domain literals and quoted names: nobody registers with one, and the
    # stdlib parser crashes on some and reads another recipient from others.
    if "[" in address or '"' in address:
        return False
    try:
        return Address(addr_spec=address).addr_spec == address
    except (ValueError, IndexError, MessageError):
        return False


def load_mail_settings() -> Optional[MailSettings]:
    """Read ``CONSENSUS_SMTP_*``; ``None`` when no SMTP host is set.

    Raises:
        ConfigurationError: A setting is missing, malformed or contradicts
            another. The server must not start then: falling back to
            unconfirmed registration would undo what the operator asked for.
            The SMTP server is not contacted, so a wrong host or password
            shows only when a mail is sent.
    """
    def env(name: str) -> str:
        return os.environ.get(name, "").strip()

    host = env("CONSENSUS_SMTP_HOST")
    if not host:
        return None

    security = env("CONSENSUS_SMTP_SECURITY").lower() or "starttls"
    if security not in SMTP_DEFAULT_PORTS:
        raise ConfigurationError("CONSENSUS_SMTP_SECURITY must be one of "
                                 + ", ".join(SMTP_DEFAULT_PORTS))
    port_text = env("CONSENSUS_SMTP_PORT") or str(SMTP_DEFAULT_PORTS[security])
    if not (port_text.isdecimal() and 0 < int(port_text) <= MAX_PORT):
        raise ConfigurationError(
            f"CONSENSUS_SMTP_PORT must be a number from 1 to {MAX_PORT}")
    sender = env("CONSENSUS_SMTP_FROM")
    if not is_mailable(sender):
        raise ConfigurationError(
            "CONSENSUS_SMTP_FROM must be the plain address mail is sent "
            "from, such as noreply@example.com")
    # Never the request's host: whoever registers chooses that header, and
    # the link in someone else's mail would follow it.
    base_url = env("CONSENSUS_BASE_URL").rstrip("/")
    if not base_url.startswith(("https://", "http://")):
        raise ConfigurationError(
            "CONSENSUS_SMTP_HOST needs CONSENSUS_BASE_URL, the public "
            "http(s) address the links in the mail point at")
    username = env("CONSENSUS_SMTP_USERNAME")
    # Not stripped: a password may begin or end with a space.
    password = os.environ.get("CONSENSUS_SMTP_PASSWORD", "")
    if bool(username) != bool(password):
        raise ConfigurationError("Set both CONSENSUS_SMTP_USERNAME and "
                                 "CONSENSUS_SMTP_PASSWORD, or neither")
    if not (username.isascii() and password.isascii()):
        raise ConfigurationError("CONSENSUS_SMTP_USERNAME and "
                                 "CONSENSUS_SMTP_PASSWORD must be ASCII")
    if username and security == "none":
        raise ConfigurationError(
            "CONSENSUS_SMTP_SECURITY=none would send the SMTP password "
            "unencrypted; use starttls or ssl")
    return MailSettings(host=host, port=int(port_text), security=security,
                        sender=sender, base_url=base_url,
                        username=username, password=password)


def _compose(settings: MailSettings, to: str, subject: str,
             body: str) -> EmailMessage:
    """Build a plain-text mail to one address."""
    sender = Address(MAIL_SENDER_NAME, addr_spec=settings.sender)
    message = EmailMessage()
    message["From"] = sender
    message["To"] = Address(addr_spec=to)
    message["Subject"] = subject
    message["Date"] = formatdate()
    # The default domain would be this machine's own host name.
    message["Message-ID"] = make_msgid(domain=sender.domain)
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(body)
    return message


def _deliver(settings: MailSettings, message: EmailMessage) -> None:
    """Hand *message* to the SMTP server (blocking; one attempt).

    Returns once the server has accepted it; what happens to the connection
    after that is no failure.
    """
    context = ssl.create_default_context()
    client: smtplib.SMTP
    if settings.security == "ssl":
        client = smtplib.SMTP_SSL(settings.host, settings.port,
                                  timeout=MAIL_TIMEOUT, context=context)
    else:
        client = smtplib.SMTP(settings.host, settings.port,
                              timeout=MAIL_TIMEOUT)
    # Not ``with client``: it raises when the reply to QUIT is not 221.
    try:
        if settings.security == "starttls":
            client.starttls(context=context)
        if settings.username:
            client.login(settings.username, settings.password)
        try:
            client.send_message(message)
        except smtplib.SMTPServerDisconnected as exc:  # a timeout as well
            raise _ReplyLostError(f"no reply to the mail: {exc}") from exc
        with contextlib.suppress(OSError):
            client.quit()
    finally:
        client.close()


def _reply_codes(exc: Exception) -> list[int]:
    """The SMTP reply codes *exc* carries; empty for a network fault."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return [code for code, _ in exc.recipients.values()]
    if isinstance(exc, smtplib.SMTPResponseException):
        return [exc.smtp_code]
    return []


def _is_transient(exc: Exception) -> bool:
    """Whether another attempt may succeed (network faults, 4xx replies).

    A lost reply is not: the server may have the mail, and a second attempt
    would send it twice.
    """
    codes = _reply_codes(exc)
    if codes:
        return all(400 <= code < 500 for code in codes)
    # A bare SMTPException: the server offers no login method we know.
    return (isinstance(exc, OSError)
            and type(exc) is not smtplib.SMTPException
            and not isinstance(exc, (_ReplyLostError,
                                     smtplib.SMTPNotSupportedError,
                                     ssl.SSLCertVerificationError)))


async def send_mail(settings: MailSettings, to: str, subject: str,
                    body: str) -> None:
    """Send one plain-text mail, retrying transient faults with backoff.

    Args:
        settings: From :func:`load_mail_settings`.
        to: The one recipient; must pass :func:`is_mailable`.
        subject: Subject line.
        body: Plain-text body.

    Raises:
        MailError: Every attempt failed, the server's reply was lost, or
            ``MAIL_DEADLINE_SECONDS`` passed; after the last two the mail may
            still arrive (``maybe_sent``).
    """
    message = _compose(settings, to, subject, body)
    server = f"{settings.host}:{settings.port} ({settings.security})"
    loop = asyncio.get_running_loop()
    deadline = asyncio.timeout(MAIL_DEADLINE_SECONDS)
    try:
        async with deadline:
            for attempt in range(1, MAIL_MAX_RETRIES + 1):
                try:
                    await loop.run_in_executor(_executor, _deliver, settings,
                                               message)
                    return
                except (OSError, ValueError) as exc:
                    if attempt == MAIL_MAX_RETRIES or not _is_transient(exc):
                        raise
                    logger.warning(
                        "Mail attempt %d of %d via %s failed: %s: %s", attempt,
                        MAIL_MAX_RETRIES, server, type(exc).__name__, exc)
                await asyncio.sleep(MAIL_RETRY_BASE_DELAY * 2 ** (attempt - 1))
    except (OSError, ValueError) as exc:  # smtplib's errors are OSErrors
        reason = (f"gave up after {MAIL_DEADLINE_SECONDS} s"
                  if deadline.expired() else f"{type(exc).__name__}: {exc}")
        logger.error("Could not send a mail via %s: %s", server, reason)
        if deadline.expired() or isinstance(exc, _ReplyLostError):
            raise MailError(
                "The mail server did not confirm the email in time. Check "
                "your inbox before you try again", maybe_sent=True) from exc
        raise MailError("Could not send the email. Check the address, or "
                        "try again later") from exc
