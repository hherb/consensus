"""The sandbox worker starts with an allow-listed environment (issue #189).

It used to inherit the app's whole environment, provider API keys included.
So did ``uv pip install``, which may run a package's build code (issue #196).
"""

import asyncio
import logging

from consensus.tools_python import create_python_provider
from consensus.tools_python.environment import (
    install_environment, worker_environment,
)

from .test_tools_python_failures import (
    CTX, FakeApp, FakeProc, FakeSpawner, _install,
)

SECRET = "sk-a-provider-key"


def test_only_allow_listed_variables_are_kept():
    """Names and prefixes pass, in any case; everything else is dropped."""
    env = {
        "PATH": "/usr/bin", "HOME": "/home/u", "LANG": "en_AU.UTF-8",
        "LC_ALL": "C", "PYTHONPATH": "/src", "OMP_NUM_THREADS": "4",
        "CUDA_VISIBLE_DEVICES": "0", "SystemRoot": r"C:\Windows",
        "TMPDIR": "/shared/tmp", "MPLCONFIGDIR": "/home/u/.matplotlib",
        "OPENAI_API_KEY": SECRET, "AWS_SECRET_ACCESS_KEY": SECRET,
        "HF_TOKEN": SECRET, "BRAVE_API_KEY": SECRET,
        "DATABASE_URL": f"postgres://u:{SECRET}@db/x", "PATHOLOGY": "no",
        # A provider's key variable is free text, so it can sit under a prefix.
        "PYTHON_GATEWAY_API_KEY": SECRET, "TORCH_API_KEY": SECRET,
        "CONDA_TOKEN": SECRET, "LC_SECRET": SECRET, "MPL_PASSWORD": SECRET,
        "python_gateway_api_key": SECRET,
        # uv's settings stay with uv: its proxy or index URL may hold a
        # credential, and the worker runs code a model wrote (#196).
        "HTTPS_PROXY": f"http://u:{SECRET}@proxy:3128", "NETRC": "/home/u/.netrc",
        "UV_INDEX_URL": f"https://u:{SECRET}@mirror.test/simple",
        "UV_INDEX_CORP_PASSWORD": SECRET,
    }
    before = dict(env)

    assert worker_environment(env, "/run") == {
        "PATH": "/usr/bin", "HOME": "/home/u", "LANG": "en_AU.UTF-8",
        "LC_ALL": "C", "PYTHONPATH": "/src", "OMP_NUM_THREADS": "4",
        "CUDA_VISIBLE_DEVICES": "0", "SystemRoot": r"C:\Windows",
        "TMPDIR": "/run", "MPLCONFIGDIR": "/run",
    }
    assert env == before


async def test_the_worker_is_launched_without_the_apps_secrets(monkeypatch):
    """Through the real handler: no secret name or value reaches the spawn."""
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("SOME_UNLISTED_SETTING", SECRET)
    monkeypatch.setenv("OMP_NUM_THREADS", "2")
    spawner = FakeSpawner(FakeProc(stdout=b'{"stdout": "x"}'))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawner)

    await create_python_provider().execute("execute_python", {"code": "1"}, CTX)

    env = spawner.kwargs[0]["env"]
    assert SECRET not in env.values()
    assert "OPENAI_API_KEY" not in env
    assert env["OMP_NUM_THREADS"] == "2"


def test_uv_keeps_its_network_and_index_settings_only():
    """Proxy, certificate, index and build settings pass; keys do not."""
    kept = {
        "PATH": "/usr/bin", "HOME": "/home/u", "TMPDIR": "/shared/tmp",
        "https_proxy": "http://proxy:3128", "NO_PROXY": "localhost",
        "SSL_CERT_FILE": "/etc/ca.pem", "NETRC": "/home/u/.netrc",
        "UV_INDEX_URL": "https://mirror.test/simple", "UV_CACHE_DIR": "/c",
        # uv's own names for a private index's credentials.
        "UV_INDEX_CORP_USERNAME": "u", "UV_INDEX_CORP_PASSWORD": "p",
        # Settings, though their names hold a secret word.
        "UV_KEYRING_PROVIDER": "subprocess", "UV_CREDENTIALS_DIR": "/home/u/c",
        "XDG_CACHE_HOME": "/home/u/.cache", "CC": "clang",
        "CPATH": "/opt/homebrew/include",
        # Where setuptools looks for Visual C++.
        "ProgramFiles(x86)": r"C:\Program Files (x86)",
    }
    dropped = {
        "OPENAI_API_KEY": SECRET, "BRAVE_API_KEY": SECRET, "HF_TOKEN": SECRET,
        "DATABASE_URL": f"postgres://u:{SECRET}@db/x",
        # A provider's key variable is free text, so it can sit under a prefix.
        "UV_GATEWAY_API_KEY": SECRET, "PIP_TOKEN": SECRET,
        "uv_gateway_api_key": SECRET, "UV_INDEX_CORP_PASSWORD_API_KEY": SECRET,
        # uv does not read pip's variables, so its build code need not either.
        "PIP_INDEX_URL": f"https://u:{SECRET}@mirror.test/simple",
        # uv credentials that an install does not use.
        "UV_PUBLISH_TOKEN": SECRET, "UV_PUBLISH_PASSWORD": SECRET,
    }
    env = {**kept, **dropped}
    before = dict(env)

    assert install_environment(env) == kept
    assert env == before


def test_a_withheld_uv_setting_is_named_in_the_log(caplog):
    """An install that fails for want of it must be traceable; names only."""
    with caplog.at_level(logging.DEBUG, logger="consensus.tools_python"):
        install_environment(
            {"UV_PUBLISH_TOKEN": SECRET, "OPENAI_API_KEY": SECRET, "PATH": "/bin"})

    shown = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert len(shown) == 1
    assert "UV_PUBLISH_TOKEN" in shown[0]
    assert "OPENAI_API_KEY" not in shown[0]
    assert SECRET not in caplog.text


def test_nothing_is_logged_above_debug_when_no_uv_setting_is_withheld(caplog):
    with caplog.at_level(logging.DEBUG, logger="consensus.tools_python"):
        install_environment({"OPENAI_API_KEY": SECRET, "UV_CACHE_DIR": "/c"})

    assert [r.levelno for r in caplog.records] == [logging.DEBUG]


async def test_uv_is_launched_without_the_apps_secrets(monkeypatch):
    """Through the real handler: no secret reaches ``uv pip install``."""
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    monkeypatch.setenv("SOME_UNLISTED_SETTING", SECRET)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    spawner = FakeSpawner(FakeProc(returncode=1), FakeProc(returncode=0))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawner)

    result = await _install(FakeApp("yes"))

    assert not result.is_error
    assert spawner.calls[1][:3] == ("uv", "pip", "install")
    env = spawner.kwargs[1]["env"]
    assert SECRET not in env.values()
    assert "OPENAI_API_KEY" not in env
    assert env["HTTPS_PROXY"] == "http://proxy:3128"
