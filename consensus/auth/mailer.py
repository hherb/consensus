"""Outgoing mail for registration: settings from the environment, sending.

Optional (#139): with ``CONSENSUS_SMTP_HOST`` set, a registration is confirmed
through a mailed link, so ``/auth/register`` answers a taken address exactly
as it answers a new one.
"""

import asyncio
import logging
import os
import smtplib
import ssl
from dataclasses import dataclass, field
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Optional

from ..error_text import PublicMessageError
from ..models import ConfigurationError
from .constants import (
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


class MailError(PublicMessageError):
    """A mail could not be sent; the log says why."""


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
    a registration can only ever mail the one address it names.
    """
    if len(address) > MAX_EMAIL_LENGTH or not address.isascii():
        return False
    try:
        return Address(addr_spec=address).addr_spec == address
    except (ValueError, IndexError, MessageError):
        return False


def load_mail_settings() -> Optional[MailSettings]:
    """Read ``CONSENSUS_SMTP_*``; ``None`` when no SMTP host is set.

    Raises:
        ConfigurationError: A setting is missing or cannot work. The server
            must not start then: falling back to unconfirmed registration
            would undo what the operator asked for.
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
    """Hand *message* to the SMTP server (blocking; one attempt)."""
    context = ssl.create_default_context()
    client: smtplib.SMTP
    if settings.security == "ssl":
        client = smtplib.SMTP_SSL(settings.host, settings.port,
                                  timeout=MAIL_TIMEOUT, context=context)
    else:
        client = smtplib.SMTP(settings.host, settings.port,
                              timeout=MAIL_TIMEOUT)
    with client:
        if settings.security == "starttls":
            client.starttls(context=context)
        if settings.username:
            client.login(settings.username, settings.password)
        client.send_message(message)


def _reply_codes(exc: Exception) -> list[int]:
    """The SMTP reply codes *exc* carries; empty for a network fault."""
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return [code for code, _ in exc.recipients.values()]
    if isinstance(exc, smtplib.SMTPResponseException):
        return [exc.smtp_code]
    return []


def _is_transient(exc: Exception) -> bool:
    """Whether another attempt may succeed (network faults, 4xx replies)."""
    codes = _reply_codes(exc)
    if codes:
        return all(400 <= code < 500 for code in codes)
    return isinstance(exc, OSError) and not isinstance(
        exc, (smtplib.SMTPNotSupportedError, ssl.SSLCertVerificationError))


async def send_mail(settings: MailSettings, to: str, subject: str,
                    body: str) -> None:
    """Send one plain-text mail, retrying transient faults with backoff.

    Args:
        settings: From :func:`load_mail_settings`.
        to: The one recipient; must pass :func:`is_mailable`.
        subject: Subject line.
        body: Plain-text body.

    Raises:
        MailError: Every attempt failed, or ``MAIL_DEADLINE_SECONDS`` passed.
    """
    message = _compose(settings, to, subject, body)
    try:
        async with asyncio.timeout(MAIL_DEADLINE_SECONDS):
            for attempt in range(1, MAIL_MAX_RETRIES + 1):
                try:
                    await asyncio.to_thread(_deliver, settings, message)
                    return
                except (OSError, ValueError) as exc:
                    if attempt == MAIL_MAX_RETRIES or not _is_transient(exc):
                        raise
                    logger.warning("Mail attempt %d of %d failed: %s: %s",
                                   attempt, MAIL_MAX_RETRIES,
                                   type(exc).__name__, exc)
                await asyncio.sleep(MAIL_RETRY_BASE_DELAY * 2 ** (attempt - 1))
    except (OSError, ValueError) as exc:  # smtplib's errors are OSErrors
        logger.error("Could not send a mail: %s: %s", type(exc).__name__, exc)
        raise MailError("Could not send the confirmation email.") from exc
