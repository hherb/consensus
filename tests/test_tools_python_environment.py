"""The sandbox worker starts with an allow-listed environment (issue #189).

It used to inherit the app's whole environment, provider API keys included.
"""

import asyncio

from consensus.tools_python import create_python_provider
from consensus.tools_python.environment import worker_environment

from .test_tools_python_failures import CTX, FakeProc, FakeSpawner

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
