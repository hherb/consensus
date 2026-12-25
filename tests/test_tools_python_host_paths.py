"""What ``execute_python`` returns does not say where things live on the host (#179).

The worker's own traceback frames are dropped, and library paths are cut to
the part after their ``sys.path`` entry, in tracebacks, captured warnings and
the stderr of a crashed worker.
"""

import asyncio
import os
import sys

import pytest

from consensus import sandbox_worker
from consensus.sandbox_worker import execute_code, shorten_paths
from consensus.tools_python import create_python_provider

from .test_tools_python_failures import CTX, FakeProc, FakeSpawner

WORKER = os.path.abspath(sandbox_worker.__file__)
STDLIB = os.path.dirname(os.__file__)


async def _run(code: str) -> str:
    """Run *code* through the provider and return the failed result's text."""
    result = await create_python_provider().execute("execute_python", {"code": code}, CTX)
    assert result.is_error, result.content
    return result.content


@pytest.fixture
def fake_library(tmp_path, monkeypatch) -> str:
    """Put a whitelisted module that warns on import on ``sys.path``."""
    (tmp_path / "igraph.py").write_text(
        "import sys\nprint(__file__ + ':1: UserWarning: old', file=sys.stderr)\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "igraph", raising=False)
    yield str(tmp_path)
    sys.modules.pop("igraph", None)


# --- the worker's own frames ---


@pytest.mark.parametrize("code,expected", [
    ("import pillow", "ModuleNotFoundError: No module named 'pillow'\n"),
    ("open('/etc/passwd')", "PermissionError: File access denied"),
])
def test_the_workers_frames_are_dropped(code, expected):
    assert execute_code(code)["error"].startswith(
        'Traceback (most recent call last):\n  File "<sandbox>", line 1, in <module>\n'
        + expected)


def test_a_syntax_error_still_shows_the_line():
    error = execute_code("def f(:")["error"]
    assert "sandbox_worker" not in error
    assert 'File "<sandbox>", line 1\n    def f(:\n' in error


@pytest.mark.parametrize("code", [
    "try:\n    open('/etc/passwd')\nexcept Exception:\n    1 / 0",
    "try:\n    open('/etc/passwd')\nexcept Exception as e:\n    raise ValueError('v') from e",
    "try:\n    open('/etc/passwd')\nexcept Exception as e:\n    raise ExceptionGroup('g', [e])",
])
def test_chained_and_grouped_exceptions_lose_the_frames_too(code):
    error = execute_code(code)["error"]
    assert "File access denied" in error
    assert "sandbox_worker" not in error


def test_a_very_long_exception_chain_still_gives_a_result():
    code = ("last = None\nfor i in range(3000):\n    e = ValueError(i)\n"
            "    e.__cause__ = last\n    last = e\nraise last")
    assert "ValueError: 2999" in execute_code(code)["error"]


# --- library paths ---


def test_library_frames_are_relative_to_their_path_entry():
    error = execute_code("import json\njson.loads('{')")["error"]
    assert f'File "{os.path.join("json", "decoder.py")}", line ' in error
    assert STDLIB not in error


def test_library_warnings_are_shortened(fake_library):
    assert execute_code("import igraph")["stderr"] == "igraph.py:1: UserWarning: old\n"


def test_the_longest_path_entry_wins(monkeypatch):
    monkeypatch.setattr(sys, "path", ["", ".", os.sep, "/py/lib", "/py/lib/site-packages/"])
    text = "/py/lib/site-packages/numpy/x.py /py/lib/json/y.py /etc/passwd ./a"
    assert shorten_paths(text) == "numpy/x.py json/y.py /etc/passwd ./a"


# --- through the tool ---


async def test_the_real_worker_shows_no_host_path():
    content = await _run("import json\njson.loads('{')")
    assert "JSONDecodeError" in content
    assert "sandbox_worker" not in content
    assert STDLIB not in content


@pytest.mark.parametrize("returncode,stdout", [(1, b""), (0, b"not json")])
async def test_a_crashed_worker_shows_no_host_path(monkeypatch, caplog, returncode, stdout):
    stderr = f'File "{WORKER}", line 1, in main\nOSError: bad'.encode()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", FakeSpawner(
        FakeProc(returncode=returncode, stdout=stdout, stderr=stderr)))
    content = await _run("1")
    assert 'File "sandbox_worker.py", line 1, in main\nOSError: bad' in content
    assert os.path.dirname(WORKER) not in content
    assert WORKER in caplog.text, "the log keeps the full path"
