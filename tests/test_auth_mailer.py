"""Mail settings and sending (``consensus.auth.mailer``, #139)."""

from __future__ import annotations

import smtplib
import ssl

import pytest

from consensus.auth import MailError, MailSettings, load_mail_settings, mailer
from consensus.models import ConfigurationError
from tests.smtp_helpers import smtp_server  # noqa: F401  (fixture)

VALID = {
    "CONSENSUS_SMTP_HOST": "smtp.example.com",
    "CONSENSUS_SMTP_FROM": "noreply@example.com",
    "CONSENSUS_BASE_URL": "https://consensus.example.com/",
}
OPTIONAL = ("PORT", "SECURITY", "USERNAME", "PASSWORD")


@pytest.fixture
def smtp_env(monkeypatch):
    """Set a valid environment, changed by the overrides it is called with."""
    def set_env(**overrides: str) -> None:
        for name in OPTIONAL:
            monkeypatch.delenv(f"CONSENSUS_SMTP_{name}", raising=False)
        for name, value in (VALID | overrides).items():
            monkeypatch.setenv(name, value)
    return set_env


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(mailer, "MAIL_RETRY_BASE_DELAY", 0)


def settings(port: int = 0, **changes) -> MailSettings:
    """Settings for the local stub server."""
    return MailSettings(**({
        "host": "127.0.0.1", "port": port, "security": "none",
        "sender": "noreply@example.com",
        "base_url": "https://consensus.example.com"} | changes))


class TestLoadMailSettings:
    def test_no_host_means_no_mail(self, smtp_env):
        smtp_env(CONSENSUS_SMTP_HOST=" ")
        assert load_mail_settings() is None

    @pytest.mark.parametrize("security,port",
                             [("", 587), ("STARTTLS", 587), ("ssl", 465),
                              ("none", 25)])
    def test_port_follows_the_security(self, smtp_env, security, port):
        smtp_env(CONSENSUS_SMTP_SECURITY=security)
        loaded = load_mail_settings()
        assert loaded.port == port
        assert loaded.base_url == "https://consensus.example.com"

    @pytest.mark.parametrize("name,value", [
        ("CONSENSUS_SMTP_SECURITY", "tls"),
        ("CONSENSUS_SMTP_PORT", "smtp"),
        ("CONSENSUS_SMTP_PORT", "0"),
        ("CONSENSUS_SMTP_PORT", "65536"),
        ("CONSENSUS_SMTP_FROM", ""),
        ("CONSENSUS_SMTP_FROM", "Consensus <noreply@example.com>"),
        ("CONSENSUS_BASE_URL", ""),
        ("CONSENSUS_BASE_URL", "consensus.example.com"),
        ("CONSENSUS_SMTP_USERNAME", "only-a-name"),
        ("CONSENSUS_SMTP_PASSWORD", "only-a-password"),
    ])
    def test_a_setting_that_cannot_work_is_refused(self, smtp_env, name,
                                                   value):
        smtp_env(**{name: value})
        with pytest.raises(ConfigurationError, match=name):
            load_mail_settings()

    def test_credentials_are_never_sent_unencrypted(self, smtp_env):
        smtp_env(CONSENSUS_SMTP_USERNAME="u", CONSENSUS_SMTP_PASSWORD="p",
                 CONSENSUS_SMTP_SECURITY="none")
        with pytest.raises(ConfigurationError, match="unencrypted"):
            load_mail_settings()

    def test_repr_hides_the_password(self, smtp_env):
        smtp_env(CONSENSUS_SMTP_USERNAME="u",
                 CONSENSUS_SMTP_PASSWORD="hunter2")
        loaded = load_mail_settings()
        assert loaded.password == "hunter2"
        assert "hunter2" not in repr(loaded)


@pytest.mark.parametrize("address,ok", [
    ("a@example.com", True),
    ("a.b+tag@sub.example.com", True),
    ("", False),
    ("a", False),
    ("a@", False),
    ("a@example.com, b@example.com", False),
    ("a@example.com,b@example.com", False),
    ("a@example.com\nBcc: b@example.com", False),
    ("A <a@example.com>", False),
    ("a(comment)@example.com", False),
    ("é@example.com", False),
    ("a" * 250 + "@example.com", False),
])
def test_is_mailable(address, ok):
    assert mailer.is_mailable(address) is ok


class TestSendMail:
    async def test_delivers_one_plain_mail(self, smtp_server):  # noqa: F811
        await mailer.send_mail(settings(smtp_server.port), "a@example.com",
                               "Hello", "Body text")
        [(recipients, message)] = smtp_server.mails
        assert recipients == ["a@example.com"]
        assert message["From"] == "Consensus <noreply@example.com>"
        assert message["To"] == "a@example.com"
        assert message["Subject"] == "Hello"
        assert message["Message-ID"].endswith("@example.com>")
        assert message.get_content().strip() == "Body text"

    async def test_a_temporary_refusal_is_retried(
            self, smtp_server, no_backoff):  # noqa: F811
        smtp_server.refusals = ["451 try later"]
        await mailer.send_mail(settings(smtp_server.port), "a@example.com",
                               "s", "b")
        assert smtp_server.connections == 2
        assert len(smtp_server.mails) == 1

    async def test_a_permanent_refusal_is_not_retried(
            self, smtp_server, no_backoff, caplog):  # noqa: F811
        smtp_server.refusals = ["550 no such user"]
        with pytest.raises(MailError) as exc:
            await mailer.send_mail(settings(smtp_server.port),
                                   "a@example.com", "s", "b")
        assert smtp_server.connections == 1
        assert "no such user" in caplog.text
        assert "no such user" not in str(exc.value)

    async def test_a_dead_server_is_retried_then_reported(
            self, monkeypatch, no_backoff):
        attempts = []

        def refuse(*args):
            attempts.append(args)
            raise ConnectionRefusedError("refused")

        monkeypatch.setattr(mailer, "_deliver", refuse)
        with pytest.raises(MailError):
            await mailer.send_mail(settings(1), "a@example.com", "s", "b")
        assert len(attempts) == mailer.MAIL_MAX_RETRIES

    async def test_the_deadline_is_a_mail_error(self, monkeypatch):
        def refuse(*args):
            raise ConnectionRefusedError("refused")

        monkeypatch.setattr(mailer, "_deliver", refuse)
        monkeypatch.setattr(mailer, "MAIL_RETRY_BASE_DELAY", 30)
        monkeypatch.setattr(mailer, "MAIL_DEADLINE_SECONDS", 0.05)
        with pytest.raises(MailError):
            await mailer.send_mail(settings(1), "a@example.com", "s", "b")

    @pytest.mark.parametrize("error", [
        smtplib.SMTPNotSupportedError("no STARTTLS"),
        ssl.SSLCertVerificationError("wrong host"),
        smtplib.SMTPAuthenticationError(535, b"bad credentials"),
    ])
    def test_a_setup_fault_is_permanent(self, error):
        assert not mailer._is_transient(error)


class _FakeSMTP:
    """Records the calls ``_deliver`` makes on the smtplib client."""

    def __init__(self, calls, host, port, timeout, context=None):
        self.calls = calls
        calls.append(("connect", context))

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return None

    def starttls(self, context):
        self.calls.append(("starttls", context))

    def login(self, username, password):
        self.calls.append(("login", username, password))

    def send_message(self, message):
        self.calls.append(("send",))


@pytest.mark.parametrize("security,cls,encrypted_by", [
    ("starttls", "SMTP", "starttls"), ("ssl", "SMTP_SSL", "connect")])
def test_the_login_follows_a_verified_tls_handshake(monkeypatch, security,
                                                    cls, encrypted_by):
    calls: list[tuple] = []
    monkeypatch.setattr(mailer.smtplib, cls,
                        lambda *a, **kw: _FakeSMTP(calls, *a, **kw))
    mailer._deliver(settings(1, security=security, username="u",
                             password="p"), None)
    names = [call[0] for call in calls]
    assert names.index(encrypted_by) < names.index("login")
    assert names.index("login") < names.index("send")
    context = dict(c for c in calls if len(c) == 2)[encrypted_by]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
