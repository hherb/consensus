"""``python -m consensus`` with a setting that cannot work (#139)."""

from __future__ import annotations

import sys

import pytest

from consensus import __main__ as main_module
from consensus import server
from consensus.models import ConfigurationError


def test_a_bad_setting_is_logged_and_ends_without_a_traceback(
        monkeypatch, caplog):
    async def refuse(**kwargs):
        raise ConfigurationError("CONSENSUS_SMTP_FROM is missing")

    monkeypatch.setattr(server, "launch_web", refuse)
    monkeypatch.setattr(main_module, "load_env", lambda: None)
    monkeypatch.setattr(main_module, "setup_logging", lambda: "test.log")
    monkeypatch.setattr(sys, "argv", ["consensus", "--web", "--multi-user"])
    with pytest.raises(SystemExit) as exc:
        main_module.main()
    assert "CONSENSUS_SMTP_FROM" in str(exc.value.code)
    assert "CONSENSUS_SMTP_FROM" in caplog.text
