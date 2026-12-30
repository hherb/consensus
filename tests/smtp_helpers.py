"""A tiny local SMTP server, so the mail tests drive the real ``smtplib``."""

from __future__ import annotations

import email
import email.policy
import re
import socketserver
import threading
from collections.abc import Iterator
from email.message import EmailMessage

import pytest

from consensus.auth import AuthManager, mailer
from consensus.server.context import CTX_KEY
from tests.server_helpers import (  # noqa: F401  (fixtures)
    fast_hashing, make_client, server_home)

#: The public address the links in the mails point at.
BASE_URL = "https://consensus.example.com"


class _Session(socketserver.StreamRequestHandler):
    """One SMTP conversation: enough of RFC 5321 for ``send_message``."""

    server: "StubSMTPServer"

    def _reply(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self) -> None:
        self.server.connections += 1
        self._reply("220 stub")
        recipients: list[str] = []
        for raw in self.rfile:
            line = raw.decode().strip()
            verb = line[:4].upper()
            if verb == "RCPT":
                if self.server.refusals:
                    self._reply(self.server.refusals.pop(0))
                    continue
                recipients.append(line.partition("<")[2].rstrip(">"))
            if verb == "DATA":
                self._reply("354 go on")
                lines = []
                for data in self.rfile:
                    if data == b".\r\n":
                        break
                    lines.append(data)
                message = email.message_from_bytes(
                    b"".join(lines), policy=email.policy.default)
                self.server.mails.append((recipients, message))
                if self.server.drop_after_data:
                    return
            if verb == "QUIT":
                self._reply(self.server.quit_reply)
                return
            self._reply("250 ok")


class StubSMTPServer(socketserver.ThreadingTCPServer):
    """Records every mail.

    ``refusals`` answers the next RCPT commands, ``quit_reply`` every QUIT;
    with ``drop_after_data`` a mail is taken but never acknowledged.
    """

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Session)
        self.connections = 0
        self.refusals: list[str] = []
        self.quit_reply = "221 bye"
        self.drop_after_data = False
        self.mails: list[tuple[list[str], EmailMessage]] = []

    @property
    def port(self) -> int:
        """The port the system picked."""
        return self.server_address[1]

    def last_token(self) -> str:
        """The token of the link in the newest mail."""
        body = self.mails[-1][1].get_content()
        found = re.search(r"/#\w+=(\S+)", body)
        assert found, body
        return found.group(1)


@pytest.fixture
def smtp_server() -> Iterator[StubSMTPServer]:
    """A running stub server."""
    with StubSMTPServer() as server:
        thread = threading.Thread(target=server.serve_forever,
                                  args=(0.01,), daemon=True)
        thread.start()
        yield server
        server.shutdown()
        thread.join()


@pytest.fixture
async def mail_client(server_home, fast_hashing, smtp_server,  # noqa: F811
                      monkeypatch):
    """A ``--multi-user`` server that mails through the stub server."""
    monkeypatch.setattr(mailer, "MAIL_RETRY_BASE_DELAY", 0)
    for name, value in {
            "HOST": "127.0.0.1", "PORT": str(smtp_server.port),
            "SECURITY": "none", "FROM": "noreply@example.com"}.items():
        monkeypatch.setenv(f"CONSENSUS_SMTP_{name}", value)
    monkeypatch.setenv("CONSENSUS_BASE_URL", BASE_URL)
    client = await make_client(multi_user=True)
    yield client
    await client.close()


def auth_manager(client) -> AuthManager:
    """The manager of *client*'s server."""
    return client.app[CTX_KEY].auth_mgr
